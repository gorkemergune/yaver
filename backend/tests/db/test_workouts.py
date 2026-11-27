"""log_workout (Coach): a sport block done / skipped, a workout of its own, the week's
tally, undo; the check-in marks logged sport and stops asking about it."""

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.change_log import undo_change_set
from app.db.models import Workout
from app.db.models.enums import WorkoutStatus
from app.jobs.content import Voice, build_checkin
from tests.agent_fakes import example_team
from tests.db.test_agent_tools import IST, NOW, context, tool

MONDAY = dt.date(2026, 11, 23)


async def sport_week(session: AsyncSession) -> None:
    ctx = context(session, "discipline")
    for days, start in ((["monday", "thursday"], "19:00"), (["saturday"], "10:00")):
        result = await tool(
            ctx, "add_recurring_block", kind="sport", title="Spor salonu", weekdays=days,
            start_time=start, end_time=start.replace("19", "20").replace("10:", "11:"),
        )  # fmt: skip
        assert "created" in result, result
    await session.commit()


async def test_a_sport_block_done_then_skipped(session: AsyncSession) -> None:
    await sport_week(session)
    ctx = context(session, "discipline")

    done = await tool(ctx, "log_workout", date="2026-11-23", duration_min=60, notes="bacak")
    assert done["logged"]["title"] == "Spor salonu"
    assert done["week"] == {"planned": 3, "done": 1, "skipped": 0}

    # a later answer for the same block and day replaces it
    skipped = await tool(
        context(session, "discipline"), "log_workout", date="2026-11-23", status="skipped",
        notes="dizim ağrıyor",
    )  # fmt: skip
    assert skipped["week"] == {"planned": 3, "done": 0, "skipped": 1}
    [row] = (await session.scalars(select(Workout))).all()
    assert (row.status, row.duration_min, row.notes) == (
        WorkoutStatus.SKIPPED,
        60,
        "dizim ağrıyor",
    )

    await undo_change_set(session, ctx.change_set_id, NOW)  # the first message
    assert (await session.scalars(select(Workout))).all() == []


async def test_a_workout_of_its_own_and_the_rules(session: AsyncSession) -> None:
    ctx = context(session, "discipline")
    no_block = await tool(ctx, "log_workout", date="2026-11-23")
    assert "ask what workout" in no_block["error"]
    own = await tool(ctx, "log_workout", date="2026-11-22", title="Koşu", duration_min=45)
    assert own["logged"] == {
        "workout_id": 1, "date": "2026-11-22", "title": "Koşu", "status": "done",
        "duration_min": 45,
    }  # fmt: skip
    future = await tool(ctx, "log_workout", date="2026-11-25", title="Koşu")
    assert "cancel_block_on" in future["error"]


async def test_checkin_marks_logged_sport(session: AsyncSession) -> None:
    await sport_week(session)
    voice = Voice(example_team(), sections=True)
    before = await build_checkin(session, MONDAY, IST, voice)
    assert before is not None
    assert "19:00-20:00 Spor salonu - yaptın mı? (bu hafta 0/3)" in before

    await tool(context(session, "discipline"), "log_workout", date="2026-11-23")
    after = await build_checkin(session, MONDAY, IST, voice)
    assert after is not None
    assert "19:00-20:00 Spor salonu ✓ (bu hafta 1/3)" in after
    assert "yaptın mı" not in after


def test_the_coordinator_logs_sport_on_all_done() -> None:
    prompt: Any = example_team().coordinator.system_prompt
    assert "today's sport is done" in prompt
    assert "no tool for recording a workout" not in prompt
