"""The week's workouts: sport blocks planned against workouts logged (log_workout)."""

import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_resolver import week_start
from app.db.models import Workout
from app.db.models.enums import WorkoutStatus
from app.services.schedule import get_day_plan


async def week_tally(session: AsyncSession, day: dt.date, tz: ZoneInfo) -> dict[str, int]:
    """The ISO week of `day`: sport blocks planned, workouts done / skipped."""
    monday = week_start(day)
    planned = 0
    for offset in range(7):
        plan = await get_day_plan(session, monday + dt.timedelta(days=offset), tz)
        planned += sum(1 for i in plan.items if i.kind == "sport")
    counts = dict(
        (
            await session.execute(
                select(Workout.status, func.count())
                .where(Workout.date >= monday, Workout.date <= monday + dt.timedelta(days=6))
                .group_by(Workout.status)
            )
        ).all()
    )
    return {
        "planned": planned,
        "done": int(counts.get(WorkoutStatus.DONE, 0)),
        "skipped": int(counts.get(WorkoutStatus.SKIPPED, 0)),
    }
