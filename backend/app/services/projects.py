"""Projects read side: finding one by name, the card numbers of the Projects tab (open
tasks, the next deliverable, the last movement) and the Sunday meeting's project review.

"Movement" is any change on the project or on what belongs to it (a task, a follow-up, an
event): the newest `updated_at` among them. A project that has not moved for a week comes
up in the Sunday meeting."""

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.localtime import local_datetime
from app.core.time_resolver import MONTH_NAMES_TR, WEEKDAY_NAMES_TR, normalize
from app.db.models import Event, Followup, Project, Task
from app.db.models.enums import (
    OPEN_PROJECT_STATUSES,
    FollowupStatus,
    ProjectArea,
    ProjectStatus,
    TaskStatus,
)

STALE_DAYS = 7  # no movement for this long: brought up on Sunday
REVIEW_DAYS = 14  # deliverables this close are listed on Sunday

# Whose a new project is when nobody is named: by its area (agents.yaml ids).
AREA_OWNERS: dict[ProjectArea, str] = {
    ProjectArea.STARTUP: "startup",
    ProjectArea.WORK: "career",
    ProjectArea.RESEARCH: "academic",
    ProjectArea.EVENT: "agenda",
    ProjectArea.SCHOOL: "academic",
    ProjectArea.PERSONAL: "yaver",
    ProjectArea.OTHER: "yaver",
}
AREA_NAMES_TR: dict[ProjectArea, str] = {
    ProjectArea.STARTUP: "startup",
    ProjectArea.WORK: "iş / staj",
    ProjectArea.RESEARCH: "araştırma",
    ProjectArea.EVENT: "etkinlik",
    ProjectArea.SCHOOL: "okul",
    ProjectArea.PERSONAL: "kişisel",
    ProjectArea.OTHER: "diğer",
}


def short_day(day: dt.date) -> str:
    """'2 Aralık Çarşamba'"""
    return f"{day.day} {MONTH_NAMES_TR[day.month - 1]} {WEEKDAY_NAMES_TR[day.weekday()]}"


def _words(text: str) -> list[str]:
    return normalize(text).replace("-", " ").replace(":", " ").replace("/", " ").split()


def name_matches(query: str, name: str) -> bool:
    """Every word of the query starts a word of the name ("nexa" -> "Nexa Lab",
    "tübitak dudak" -> "TÜBİTAK 2209-A: dudak okuma / VSR")."""
    wanted = _words(query)
    words = _words(name)
    return bool(wanted) and all(any(w.startswith(q) for w in words) for q in wanted)


def same_name(a: str, b: str) -> bool:
    return _words(a) == _words(b)


async def find_projects(
    session: AsyncSession, query: str, *, open_only: bool = False
) -> list[Project]:
    """The projects the query names; an exact name wins over partial matches."""
    stmt = select(Project).order_by(Project.id)
    if open_only:
        stmt = stmt.where(Project.status.in_(OPEN_PROJECT_STATUSES))
    projects = (await session.scalars(stmt)).all()
    exact = [p for p in projects if same_name(query, p.name)]
    if exact:
        return exact
    found = [p for p in projects if name_matches(query, p.name)]
    if len(found) > 1:  # "nexa" with an open and a closed Nexa: the open one
        open_ = [p for p in found if p.status in OPEN_PROJECT_STATUSES]
        if len(open_) == 1:
            return open_
    return found


@dataclass(frozen=True, slots=True)
class NextDue:
    date: dt.date
    title: str
    source: str  # "project" (its next deliverable) | "event" (a linked event)
    event_id: int | None = None


@dataclass(frozen=True, slots=True)
class ProjectSummary:
    project: Project
    open_tasks: int
    open_followups: int
    next_due: NextDue | None
    last_activity_at: dt.datetime
    stale: bool

    def as_dict(self) -> dict[str, object]:
        p = self.project
        return {
            "id": p.id,
            "name": p.name,
            "area": p.area.value,
            "owner_id": p.owner_id,
            "status": p.status.value,
            "next_due": None
            if self.next_due is None
            else {
                "date": self.next_due.date.isoformat(),
                "title": self.next_due.title,
                "source": self.next_due.source,
                "event_id": self.next_due.event_id,
            },
            "open_tasks": self.open_tasks,
            "open_followups": self.open_followups,
            "last_activity_at": self.last_activity_at.isoformat(),
            "stale": self.stale,
            "links": list(p.links or []),
        }


async def _latest(
    session: AsyncSession, model: type[Task] | type[Followup] | type[Event], ids: list[int]
) -> dict[int, dt.datetime]:
    rows = await session.execute(
        select(model.project_id, func.max(model.updated_at))
        .where(model.project_id.in_(ids))
        .group_by(model.project_id)
    )
    return {pid: at for pid, at in rows.all() if pid is not None}


async def summarize(
    session: AsyncSession, projects: Sequence[Project], now: dt.datetime, tz: ZoneInfo
) -> list[ProjectSummary]:
    """Card numbers for each project, in a handful of queries."""
    ids = [p.id for p in projects]
    if not ids:
        return []
    today = now.astimezone(tz).date()
    open_tasks = dict(
        (
            await session.execute(
                select(Task.project_id, func.count())
                .where(Task.project_id.in_(ids), Task.status == TaskStatus.TODO)
                .group_by(Task.project_id)
            )
        ).all()
    )
    open_followups = dict(
        (
            await session.execute(
                select(Followup.project_id, func.count())
                .where(Followup.project_id.in_(ids), Followup.status == FollowupStatus.WAITING)
                .group_by(Followup.project_id)
            )
        ).all()
    )
    upcoming = (
        await session.scalars(
            select(Event)
            .where(
                Event.project_id.in_(ids),
                Event.start_at >= local_datetime(today, dt.time(), tz),
            )
            .order_by(Event.start_at)
        )
    ).all()
    first_event: dict[int, Event] = {}
    for event in upcoming:
        if event.project_id is not None:
            first_event.setdefault(event.project_id, event)
    latest = [await _latest(session, model, ids) for model in (Task, Followup, Event)]
    summaries = []
    for project in projects:
        candidates: list[NextDue] = []
        if project.next_due_on is not None and project.next_due_on >= today:
            candidates.append(
                NextDue(project.next_due_on, project.next_due_title or "teslim", "project")
            )
        linked = first_event.get(project.id)
        if linked is not None:
            candidates.append(
                NextDue(linked.start_at.astimezone(tz).date(), linked.title, "event", linked.id)
            )
        moved = max([project.updated_at, *(m[project.id] for m in latest if project.id in m)])
        summaries.append(
            ProjectSummary(
                project=project,
                open_tasks=int(open_tasks.get(project.id, 0)),
                open_followups=int(open_followups.get(project.id, 0)),
                next_due=min(candidates, key=lambda d: d.date) if candidates else None,
                last_activity_at=moved,
                stale=project.status is ProjectStatus.ACTIVE
                and now - moved >= dt.timedelta(days=STALE_DAYS),
            )
        )
    return summaries


async def open_projects(session: AsyncSession) -> list[Project]:
    return list(
        (
            await session.scalars(
                select(Project)
                .where(Project.status.in_(OPEN_PROJECT_STATUSES))
                .order_by(Project.next_due_on.asc().nulls_last(), Project.id)
            )
        ).all()
    )


async def weekly_review(
    session: AsyncSession, now: dt.datetime, tz: ZoneInfo, names: Mapping[str, str]
) -> tuple[str, list[str]] | None:
    """The Sunday meeting's project part: deliverables of the next two weeks and active
    projects without movement for a week (code only, no model). (text, owners to invite)
    or None when there is nothing to say."""
    summaries = await summarize(session, await open_projects(session), now, tz)
    today = now.astimezone(tz).date()
    horizon = today + dt.timedelta(days=REVIEW_DAYS)
    due = sorted(
        (s for s in summaries if s.next_due is not None and s.next_due.date <= horizon),
        key=lambda s: (s.next_due.date if s.next_due else today, s.project.id),
    )
    stale = [s for s in summaries if s.stale]
    if not due and not stale:
        return None

    def owner(s: ProjectSummary) -> str:
        return names.get(s.project.owner_id, s.project.owner_id)

    lines = ["**Projeler** · haftalık gözden geçirme"]
    if due:
        lines.append("Yaklaşan teslimler:")
        for s in due:
            assert s.next_due is not None
            days = (s.next_due.date - today).days
            when = "bugün" if days == 0 else "yarın" if days == 1 else f"{days} gün sonra"
            lines.append(
                f"- {short_day(s.next_due.date)} ({when}) · **{s.project.name}**: "
                f"{s.next_due.title} ({owner(s)})"
            )
    if stale:
        lines.append(f"{STALE_DAYS} gündür hareket olmayanlar:")
        for s in stale:
            last = s.last_activity_at.astimezone(tz).date()
            open_part = f", {s.open_tasks} açık görev" if s.open_tasks else ""
            lines.append(
                f"- **{s.project.name}** ({owner(s)}) · son hareket {short_day(last)}{open_part}"
            )
    invited = list(dict.fromkeys(s.project.owner_id for s in (*due, *stale)))
    return "\n".join(lines), invited
