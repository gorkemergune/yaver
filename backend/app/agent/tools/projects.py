"""Projects from the chat: create, update, close, list, and put a task / follow-up / event
under one. Every write goes into the change log (undo)."""

import datetime as dt
import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.context import ToolContext
from app.agent.tools import ToolError, ToolResult, tool
from app.agent.tools.schedule import ISO_DATE
from app.core.time_resolver import normalize
from app.db.models import Event, Followup, Project, Task
from app.db.models.enums import (
    OPEN_PROJECT_STATUSES,
    FollowupStatus,
    ProjectArea,
    ProjectStatus,
    TaskStatus,
)
from app.services import projects as svc

AreaName = Literal["startup", "work", "research", "event", "school", "personal", "other"]
AREA_HELP = (
    "startup | work (job, internship) | research | event (an application, a hackathon) | "
    "school (besides the courses) | personal | other"
)
MAX_LINKS = 10


LINK_HELP = "URLs; a label may come first: 'Drive: https://...'"
KNOWN_SITES = {
    "github.com": "GitHub",
    "docs.google.com": "Google Docs",
    "drive.google.com": "Drive",
    "notion.so": "Notion",
    "figma.com": "Figma",
}


def parse_link(text: str) -> dict[str, str] | None:
    """'Drive: https://x' / 'https://github.com/a/b' -> {"label", "url"}; None: no URL."""
    match = re.search(r"https?://\S+", text)
    if match is None:
        return None
    url = match.group(0).rstrip(".,;)")
    label = text[: match.start()].strip().rstrip(":-").strip()
    if not label:
        site = urlparse(url).netloc.removeprefix("www.")
        label = KNOWN_SITES.get(site, site)
    return {"label": label[:60], "url": url[:500]}


def _team_names() -> dict[str, str]:
    from app.agent.team import get_team  # the team config is loaded lazily

    team = get_team()
    return {m.id: m.name for m in (team.coordinator, *team.agents)}


def owner_id_for(value: str | None, area: ProjectArea, ctx: ToolContext) -> str:
    """An employee id or name ("Venture", "startup"); none: whose the area is."""
    names = _team_names()
    if not value or not value.strip():
        coordinator = next(iter(names))
        if ctx.agent_id in names and ctx.agent_id != coordinator:
            return ctx.agent_id  # Venture adding a project in its own chat: Venture's
        default = svc.AREA_OWNERS[area]
        return default if default in names else coordinator
    key = normalize(value)
    for employee_id, name in names.items():
        if key in (normalize(employee_id), normalize(name)):
            return employee_id
    raise ToolError(f"no employee {value!r}", employees=[f"{n} ({i})" for i, n in names.items()])


def brief(project: Project, names: dict[str, str] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "project": project.name,
        "project_id": project.id,
        "status": project.status.value,
        "area": project.area.value,
        "owner": (names or {}).get(project.owner_id, project.owner_id),
    }
    if project.next_due_on:
        data["next_due"] = f"{project.next_due_on.isoformat()} {project.next_due_title or ''}"
    return data


async def require_project(ctx: ToolContext, query: str, *, open_only: bool = True) -> Project:
    """The one project the user means; never guesses between several."""
    found = await svc.find_projects(ctx.session, query, open_only=open_only)
    if not found and open_only:
        found = await svc.find_projects(ctx.session, query)
    if len(found) == 1:
        return found[0]
    if not found:
        known = (
            await ctx.session.scalars(
                select(Project.name).where(Project.status.in_(OPEN_PROJECT_STATUSES))
            )
        ).all()
        raise ToolError(
            f"no project named {query!r}; ask the user or create it with add_project",
            projects=list(known),
        )
    raise ToolError("several projects match; ask which one", candidates=[p.name for p in found])


async def project_id_for(ctx: ToolContext, query: str | None) -> int | None:
    """For add_task / add_followup / add_event's `project` argument."""
    if not query or not query.strip():
        return None
    return (await require_project(ctx, query)).id


def _clean_links(links: list[str], existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = list(existing)
    urls = {item.get("url") for item in merged}
    for text in links:
        link = parse_link(text)
        if link is None:
            raise ToolError(f"not a link: {text!r} (a URL starting with https://)")
        if link["url"] not in urls:
            merged.append(link)
            urls.add(link["url"])
    return merged[:MAX_LINKS]


# --- read ------------------------------------------------------------------------------


class GetProjectsArgs(BaseModel):
    project: str | None = Field(None, description="one project's name for its details")
    include_closed: bool = False


@tool(
    "get_projects",
    "The user's projects (startup, internship work, research, applications...): owner, "
    "next deliverable, open tasks; one project by name with its tasks, follow-ups, events.",
    GetProjectsArgs,
)
async def get_projects(args: GetProjectsArgs, ctx: ToolContext) -> ToolResult:
    names = _team_names()
    if args.project:
        project = await require_project(ctx, args.project, open_only=not args.include_closed)
        return await project_detail(ctx, project, names)
    stmt = select(Project).order_by(Project.next_due_on.asc().nulls_last(), Project.id)
    if not args.include_closed:
        stmt = stmt.where(Project.status.in_(OPEN_PROJECT_STATUSES))
    projects = (await ctx.session.scalars(stmt)).all()
    summaries = await svc.summarize(ctx.session, projects, ctx.now, ctx.tz)
    if not summaries:
        return {"projects": [], "note": "no projects yet: add_project creates one"}
    return {
        "projects": [
            {
                **brief(s.project, names),
                "open_tasks": s.open_tasks,
                "waiting_followups": s.open_followups,
                **(
                    {"next_due": f"{s.next_due.date.isoformat()} {s.next_due.title}"}
                    if s.next_due
                    else {}
                ),
                **({"stale_days": (ctx.now - s.last_activity_at).days} if s.stale else {}),
            }
            for s in summaries
        ]
    }


async def project_detail(
    ctx: ToolContext, project: Project, names: dict[str, str]
) -> dict[str, Any]:
    [summary] = await svc.summarize(ctx.session, [project], ctx.now, ctx.tz)
    tasks = (
        await ctx.session.scalars(
            select(Task)
            .where(Task.project_id == project.id, Task.status == TaskStatus.TODO)
            .order_by(Task.date.asc().nulls_last(), Task.id)
            .limit(15)
        )
    ).all()
    followups = (
        await ctx.session.scalars(
            select(Followup).where(
                Followup.project_id == project.id, Followup.status == FollowupStatus.WAITING
            )
        )
    ).all()
    events = (
        await ctx.session.scalars(
            select(Event)
            .where(Event.project_id == project.id, Event.start_at >= ctx.now)
            .order_by(Event.start_at)
            .limit(10)
        )
    ).all()
    data = brief(project, names)
    if summary.next_due:
        data["next_due"] = f"{summary.next_due.date.isoformat()} {summary.next_due.title}"
    data |= {
        "links": project.links or [],
        "notes": project.notes or "",
        "open_tasks": [
            {"task_id": t.id, "title": t.title, "date": (t.date or t.week_start or "")}
            for t in tasks
        ],
        "waiting_followups": [{"followup_id": f.id, "title": f.title} for f in followups],
        "upcoming_events": [
            {
                "event_id": e.id,
                "title": e.title,
                "date": e.start_at.astimezone(ctx.tz).date().isoformat(),
            }
            for e in events
        ],
        "last_activity": summary.last_activity_at.astimezone(ctx.tz).date().isoformat(),
    }
    return data


# --- write -----------------------------------------------------------------------------


class AddProjectArgs(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    area: AreaName = Field("other", description=AREA_HELP)
    owner: str | None = Field(None, description="employee name or id; default: by area")
    next_due_date: dt.date | None = Field(None, description="next deliverable, " + ISO_DATE)
    next_due_title: str | None = Field(None, max_length=200, description="what is due then")
    links: list[str] = Field(default_factory=list, max_length=MAX_LINKS, description=LINK_HELP)
    notes: str | None = None


@tool("add_project", "Start tracking a new project.", AddProjectArgs, mutates=True)
async def add_project(args: AddProjectArgs, ctx: ToolContext) -> ToolResult:
    existing = [
        p
        for p in await svc.find_projects(ctx.session, args.name, open_only=True)
        if svc.same_name(p.name, args.name)
    ]
    if existing:
        raise ToolError("this project exists already", project=brief(existing[0]))
    area = ProjectArea(args.area)
    project = Project(
        name=args.name.strip(),
        area=area,
        owner_id=owner_id_for(args.owner, area, ctx),
        next_due_on=args.next_due_date,
        next_due_title=args.next_due_title,
        links=_clean_links(args.links, []),
        notes=args.notes,
    )
    ctx.session.add(project)
    await ctx.recorder.created(project)
    return {"created": brief(project, _team_names())}


class UpdateProjectArgs(BaseModel):
    project: str = Field(description="its name (a word of it is enough)")
    new_name: str | None = None
    owner: str | None = Field(None, description="employee name or id")
    status: Literal["active", "paused"] | None = Field(None, description="to finish: close_project")
    next_due_date: dt.date | None = None
    next_due_title: str | None = None
    clear_next_due: bool = Field(False, description="handed in, nothing due next")
    add_links: list[str] = Field(default_factory=list, max_length=MAX_LINKS, description=LINK_HELP)
    add_note: str | None = None


@tool(
    "update_project",
    "Change a project: its next deliverable, owner, links, notes, pause / resume.",
    UpdateProjectArgs,
    mutates=True,
)
async def update_project(args: UpdateProjectArgs, ctx: ToolContext) -> ToolResult:
    project = await require_project(ctx, args.project, open_only=False)
    before = ctx.recorder.before_update(project)
    if args.new_name and args.new_name.strip():
        project.name = args.new_name.strip()
    if args.owner:
        project.owner_id = owner_id_for(args.owner, project.area, ctx)
    if args.status:
        project.status = ProjectStatus(args.status)
        project.closed_at = None
    if args.clear_next_due:
        project.next_due_on, project.next_due_title = None, None
    if args.next_due_date is not None:
        project.next_due_on = args.next_due_date
        project.next_due_title = args.next_due_title or project.next_due_title
    elif args.next_due_title:
        project.next_due_title = args.next_due_title
    if args.add_links:
        project.links = _clean_links(args.add_links, list(project.links or []))
    if args.add_note and args.add_note.strip():
        line = f"{ctx.today:%d.%m}: {args.add_note.strip()}"
        project.notes = f"{project.notes.rstrip()}\n{line}" if project.notes else line
    if before == ctx.recorder.before_update(project):
        return {"unchanged": brief(project, _team_names())}
    await ctx.recorder.updated(project, before)
    return {"updated": brief(project, _team_names())}


class CloseProjectArgs(BaseModel):
    project: str
    outcome: Literal["done", "dropped"] = Field("done", description="dropped = given up")
    note: str | None = None


@tool(
    "close_project",
    "Close a finished (done) or abandoned (dropped) project.",
    CloseProjectArgs,
    mutates=True,
)
async def close_project(args: CloseProjectArgs, ctx: ToolContext) -> ToolResult:
    project = await require_project(ctx, args.project)
    before = ctx.recorder.before_update(project)
    project.status = ProjectStatus(args.outcome)
    project.closed_at = ctx.now
    if args.note and args.note.strip():
        line = f"{ctx.today:%d.%m}: {args.note.strip()}"
        project.notes = f"{project.notes.rstrip()}\n{line}" if project.notes else line
    await ctx.recorder.updated(project, before)
    open_tasks = await ctx.session.scalar(
        select(Task.id)
        .where(Task.project_id == project.id, Task.status == TaskStatus.TODO)
        .limit(1)
    )
    result: dict[str, Any] = {"closed": brief(project, _team_names())}
    if open_tasks is not None:
        result["note"] = "it still has open tasks; they stay as they are"
    return result


class LinkArgs(BaseModel):
    project: str
    task_id: int | None = None
    followup_id: int | None = None
    event_id: int | None = Field(None, description="from get_day_plan (type=event, id)")


@tool(
    "link_to_project",
    "Put an existing task, follow-up or event under a project.",
    LinkArgs,
    mutates=True,
)
async def link_to_project(args: LinkArgs, ctx: ToolContext) -> ToolResult:
    project = await require_project(ctx, args.project)
    wanted = {"task": args.task_id, "followup": args.followup_id, "event": args.event_id}
    if all(v is None for v in wanted.values()):
        raise ToolError("give a task_id, followup_id or event_id")
    linked = []
    for kind, item_id in wanted.items():
        if item_id is None:
            continue
        item: Task | Followup | Event | None
        if kind == "task":
            item = await ctx.session.get(Task, item_id)
        elif kind == "followup":
            item = await ctx.session.get(Followup, item_id)
        else:
            item = await ctx.session.get(Event, item_id)
        if item is None:
            raise ToolError(f"no {kind} {item_id}")
        before = ctx.recorder.before_update(item)
        item.project_id = project.id
        await ctx.recorder.updated(item, before)
        linked.append({"kind": kind, "id": item_id, "title": item.title})
    return {"linked": linked, "project": project.name}
