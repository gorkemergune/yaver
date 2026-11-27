"""research_summary: a sourced summary on a topic (web + uploaded materials), saved, and
linked to a project when one is named (Scholar, Venture)."""

from typing import Any

from pydantic import BaseModel, Field

from app.agent.context import ToolContext
from app.agent.tools import ToolError, ToolResult, tool
from app.agent.tools.matching import require_course
from app.agent.tools.projects import require_project
from app.db.models import ResearchNote
from app.integrations import web_search as websearch
from app.office.notebook import note_event, write_note
from app.services import research as svc

PREVIEW_CHARS = 900


class ResearchArgs(BaseModel):
    topic: str = Field(min_length=3, max_length=300, description="the topic in the user's words")
    queries: list[str] = Field(
        default_factory=list,
        max_length=svc.MAX_QUERIES,
        description="2-3 web searches; one for the other side / criticism",
    )
    project: str | None = Field(None, description="the project it is for, if the user named one")
    course: str | None = Field(None, description="a course whose uploaded notes to read too")


@tool(
    "research_summary",
    "A sourced research summary on a topic: web results + uploaded materials, headings, a "
    "source on every claim, a counter-views section. Saved; can belong to a project.",
    ResearchArgs,
    mutates=True,
)
async def research_summary(args: ResearchArgs, ctx: ToolContext) -> ToolResult:
    if ctx.llm is None:
        raise ToolError("no model available for the summary right now")
    project = await require_project(ctx, args.project) if args.project else None
    course = await require_course(ctx, args.course) if args.course else None
    search = websearch.metered(
        ctx.session, agent_id=ctx.agent_id, purpose="research", now=ctx.now, tz=ctx.tz
    )
    done = await svc.research(
        ctx.session,
        ctx.llm,
        args.topic,
        queries=args.queries,
        search=search,
        agent_id=ctx.agent_id,
        course_id=course.id if course else None,
    )
    if done is None:
        reason = (
            websearch.PENDING_NOTE
            if search is None
            else "no web result or uploaded material on this topic"
        )
        raise ToolError(f"nothing to summarize from: {reason}")
    # its sources are on its page (the link): no 'Kaynaklar' footer under the chat answer
    note = ResearchNote(
        topic=args.topic,
        title=done.title,
        content_md=done.markdown,
        sources=done.sources,
        project_id=project.id if project else None,
        agent_id=ctx.agent_id,
        model=done.model,
    )
    ctx.session.add(note)
    await ctx.recorder.created(note)
    line = f"Araştırma özeti: {done.title} ({len(done.sources)} kaynak)"
    if project is not None:
        line += f" · {project.name}"
    written = await write_note(
        ctx.session, ctx.agent_id, line, ctx.now, ctx.tz, recorder=ctx.recorder
    )
    if written is not None:
        ctx.notes.append(note_event(written))
    result: dict[str, Any] = {
        "research": {
            "id": note.id,
            "title": done.title,
            "link": f"[{done.title}](#/research?id={note.id})",
            "sources": len(done.sources),
            "project": project.name if project else None,
        },
        "preview": done.markdown[:PREVIEW_CHARS],
        "note": "give the link as is and 2-3 key points from the preview with their [n]; "
        "mention the counter-views section",
    }
    if done.limited:
        result["search_limit"] = done.limited
    return result
