"""Research summaries for the web app (read only; written by research_summary)."""

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Project, ResearchNote
from app.db.session import get_session

router = APIRouter(prefix="/research", tags=["research"])


def brief(note: ResearchNote) -> dict[str, Any]:
    return {
        "id": note.id,
        "title": note.title,
        "topic": note.topic,
        "created_at": note.created_at.isoformat(),
        "sources": len(note.sources or []),
        "project_id": note.project_id,
    }


@router.get("")
async def list_research(
    project_id: int | None = None, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    stmt = select(ResearchNote).order_by(ResearchNote.id.desc()).limit(50)
    if project_id is not None:
        stmt = stmt.where(ResearchNote.project_id == project_id)
    return {"research": [brief(n) for n in (await session.scalars(stmt)).all()]}


async def _note(session: AsyncSession, note_id: int) -> ResearchNote:
    note = await session.get(ResearchNote, note_id)
    if note is None:
        raise HTTPException(404, "no such research summary")
    return note


@router.get("/{note_id}")
async def read_research(
    note_id: int, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    note = await _note(session, note_id)
    project = await session.get(Project, note.project_id) if note.project_id else None
    return {
        **brief(note),
        "content_md": note.content_md,
        "source_list": note.sources,
        "project": project.name if project else None,
        "agent_id": note.agent_id,
        "model": note.model,
    }


@router.get("/{note_id}/download.md")
async def download_research(note_id: int, session: AsyncSession = Depends(get_session)) -> Response:
    note = await _note(session, note_id)
    name = quote(f"{note.title}.md")
    return Response(
        f"# {note.title}\n\n{note.content_md}\n",
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"},
    )
