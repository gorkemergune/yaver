"""Live: projects from the chat with the real model (test database).

docker compose exec api pytest -m live -k live_projects -s
"""

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.coordinator import Coordinator
from app.agent.team import get_team, load_team_config
from app.config import Settings
from app.db.models import Project, Task
from app.db.models.enums import ProjectStatus
from app.llm.router import LLMRouter
from app.office.sync import sync_employees
from tests.db.test_agent_tools import context
from tests.db.test_live_regression import NOW, fresh_state, router  # noqa: F401 (fixture)

pytestmark = pytest.mark.live


async def test_live_projects(session: AsyncSession, router: LLMRouter, tmp_path: Path) -> None:  # noqa: F811
    team = get_team()
    coordinator = Coordinator(router, team, Settings(upload_dir=tmp_path, app_password=None))
    await fresh_state(session)
    await sync_employees(session, load_team_config(), NOW)
    from app.agent.tools import run_tool

    await run_tool(
        "add_project",
        {"name": "Nexa Lab", "area": "startup", "next_due_date": "2026-12-04"},
        context(session, "yaver"),
    )
    await session.commit()
    cost = Decimal(0)
    misses: list[str] = []

    async def say(text: str) -> str:
        nonlocal cost
        reply = await coordinator.handle(session, text, now=NOW)
        await session.commit()
        cost += reply.cost_usd
        print(f"\n> {text}\n< {reply.reply}\n  tools: {[s['tool'] for s in reply.trace]}")
        return reply.reply

    await say("Yeni proje: Medipol MRgFUS model çalışması, araştırma projesi, sahibi Mentor")
    medipol = (await session.scalars(select(Project).where(Project.name.ilike("%mrgfus%")))).first()
    if medipol is None or medipol.owner_id != "career":
        misses.append(f"medipol: {medipol and medipol.owner_id}")

    await say("Nexa Lab için perşembe pitch deck hazırlama görevi ekle")
    task = (await session.scalars(select(Task).where(Task.title.ilike("%pitch%")))).first()
    nexa = (await session.scalars(select(Project).where(Project.name == "Nexa Lab"))).one()
    if task is None or task.project_id != nexa.id:
        misses.append(f"pitch task: {task and task.project_id}")

    answer = await say("projelerim neler")
    if "Nexa" not in answer:
        misses.append("list")

    await say("Medipol projesini kapat, bitti")
    if medipol is not None:
        await session.refresh(medipol)
    if medipol is None or medipol.status is not ProjectStatus.DONE:
        misses.append("close")

    print(f"\nmisses: {misses}")
    assert not misses
