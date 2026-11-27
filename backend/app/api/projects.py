"""The Projects tab (read only; projects change through the chat).

GET /api/projects                cards: owner, status, next deliverable, open tasks, movement
GET /api/projects?closed=true    finished / dropped ones too
GET /api/projects/{id}           one project: links, notes, its tasks, follow-ups, events
"""

import datetime as dt
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.models import Event, Followup, Project, ResearchNote, Task
from app.db.models.enums import OPEN_PROJECT_STATUSES, FollowupStatus, TaskStatus
from app.db.session import get_session
from app.services import projects as svc

router = APIRouter(tags=["projects"])
DONE_TASKS_SHOWN = 10
PAST_EVENTS_SHOWN = 5


@router.get("/projects")
async def list_projects(
    closed: bool = False,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    stmt = select(Project).order_by(Project.next_due_on.asc().nulls_last(), Project.id)
    if not closed:
        stmt = stmt.where(Project.status.in_(OPEN_PROJECT_STATUSES))
    projects = (await session.scalars(stmt)).all()
    now = dt.datetime.now(dt.UTC)
    summaries = await svc.summarize(session, projects, now, settings.tz)
    # soonest deliverable first, then the ones without one; closed ones last
    summaries.sort(
        key=lambda s: (
            s.project.status not in OPEN_PROJECT_STATUSES,
            s.next_due is None,
            s.next_due.date if s.next_due else dt.date.max,
            s.project.id,
        )
    )
    return {
        "today": now.astimezone(settings.tz).date().isoformat(),
        "stale_days": svc.STALE_DAYS,
        "projects": [s.as_dict() for s in summaries],
    }


def _task(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "status": task.status.value,
        "date": task.date.isoformat() if task.date else None,
        "week_start": task.week_start.isoformat() if task.week_start else None,
    }


@router.get("/projects/{project_id}")
async def project_detail(
    project_id: int,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "no such project")
    tz = settings.tz
    now = dt.datetime.now(dt.UTC)
    [summary] = await svc.summarize(session, [project], now, tz)
    open_tasks = (
        await session.scalars(
            select(Task)
            .where(Task.project_id == project.id, Task.status == TaskStatus.TODO)
            .order_by(Task.date.asc().nulls_last(), Task.week_start.asc().nulls_last(), Task.id)
        )
    ).all()
    done_tasks = (
        await session.scalars(
            select(Task)
            .where(Task.project_id == project.id, Task.status != TaskStatus.TODO)
            .order_by(Task.updated_at.desc())
            .limit(DONE_TASKS_SHOWN)
        )
    ).all()
    followups = (
        await session.scalars(
            select(Followup)
            .where(Followup.project_id == project.id)
            .order_by(Followup.status != FollowupStatus.WAITING, Followup.id.desc())
        )
    ).all()
    upcoming = (
        await session.scalars(
            select(Event)
            .where(Event.project_id == project.id, Event.start_at >= now)
            .order_by(Event.start_at)
        )
    ).all()
    past = (
        await session.scalars(
            select(Event)
            .where(Event.project_id == project.id, Event.start_at < now)
            .order_by(Event.start_at.desc())
            .limit(PAST_EVENTS_SHOWN)
        )
    ).all()

    research = (
        await session.scalars(
            select(ResearchNote)
            .where(ResearchNote.project_id == project.id)
            .order_by(ResearchNote.id.desc())
        )
    ).all()

    def event(e: Event) -> dict[str, Any]:
        local = e.start_at.astimezone(tz)
        return {
            "id": e.id,
            "title": e.title,
            "kind": e.kind.value,
            "date": local.date().isoformat(),
            "time": None if e.all_day else local.strftime("%H:%M"),
            "location": e.location,
        }

    return {
        **summary.as_dict(),
        "today": now.astimezone(tz).date().isoformat(),
        "notes": project.notes,
        "created_at": project.created_at.isoformat(),
        "closed_at": project.closed_at.isoformat() if project.closed_at else None,
        "tasks": [_task(t) for t in open_tasks],
        "done_tasks": [_task(t) for t in done_tasks],
        "followups": [
            {
                "id": f.id,
                "title": f.title,
                "status": f.status.value,
                "next_check_at": f.next_check_at.isoformat() if f.next_check_at else None,
            }
            for f in followups
        ],
        "events": [event(e) for e in upcoming],
        "past_events": [event(e) for e in past],
        "research": [
            {"id": r.id, "title": r.title, "created_at": r.created_at.isoformat()} for r in research
        ],
    }
