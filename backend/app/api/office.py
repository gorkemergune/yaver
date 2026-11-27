"""The office's live state: a snapshot for the first load, then server-sent events.

GET /api/office/stream sends, in order:
  retry: 3000                      EventSource reconnect delay
  data: {"type": "snapshot", ...}  every employee with its state (same as /snapshot)
  data: {"type": "state", "employee_id", "activity", "task", "tool", "meeting_with",
         "needs_user", "needs_user_reason", "since", "ts"}       on every change
  data: {"type": "note", "employee_id", "note": {id, content, created_at}, "ts"}
  data: {"type": "hours", "open_at", "close_at", "off_hours", "ts"}  the office opened / closed
  data: {"type": "message", "message_id", "kind", "ts"}  a chat message nobody asked for
                                   (briefing, exam review plan): the chat reloads at once
  data: {"type": "ping", "ts"}     every 15 s: keeps proxies from closing the stream and lets
                                   the browser notice a dead one (comments never reach
                                   EventSource; a proxy may keep a stream open after the API died)
"""

import asyncio
import datetime as dt
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.team import load_team_config
from app.api.chat import SSE_HEADERS, sse
from app.config import get_settings
from app.db.session import get_session
from app.office.board import board
from app.office.state import Office, get_office

router = APIRouter(tags=["office"])
PING_SECONDS = 15.0


@router.get("/office/board")
async def task_board(
    session: AsyncSession = Depends(get_session),
    office: Office | None = Depends(get_office),
) -> dict[str, Any]:
    """The görev panosu: waiting / running / approval / done cards (app.office.board)."""
    now = dt.datetime.now(dt.UTC)
    return await board(session, load_team_config(), get_settings(), office, now)


@router.get("/office/snapshot")
async def snapshot(office: Office = Depends(get_office)) -> dict[str, Any]:
    return await office.snapshot()


async def office_events(office: Office, ping_seconds: float = PING_SECONDS) -> AsyncGenerator[str]:
    # Subscribed before the snapshot is read: no change can fall between the two.
    async with office.hub.subscribe() as queue:
        yield "retry: 3000\n\n"
        yield sse({"type": "snapshot", **await office.snapshot()})
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), ping_seconds)
            except TimeoutError:
                await office.refresh_hours()  # closing time: idle employees go home
                yield sse({"type": "ping", "ts": office.clock().isoformat()})
                continue
            yield sse(event)


@router.get("/office/stream")
async def stream(office: Office = Depends(get_office)) -> StreamingResponse:
    return StreamingResponse(
        office_events(office), media_type="text/event-stream", headers=SSE_HEADERS
    )
