"""log_workout (Coach): a sport block done / skipped on a day, or a workout of its own;
the week's tally comes back with it."""

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.context import ToolContext
from app.agent.tools import ToolError, ToolResult, tool
from app.agent.tools.matching import matches
from app.agent.tools.schedule import ISO_DATE
from app.db.models import Workout
from app.db.models.enums import WorkoutStatus
from app.services.schedule import get_day_plan
from app.services.workouts import week_tally


class LogWorkoutArgs(BaseModel):
    date: dt.date = Field(description=ISO_DATE + "; 'dün' etc. via resolve_date (past)")
    status: Literal["done", "skipped"] = "done"
    title: str | None = Field(
        None, description="'koşu', 'spor salonu'; omit = that day's sport block"
    )
    duration_min: int | None = Field(None, ge=1, le=600)
    notes: str | None = Field(None, description="what was done, or why it was skipped")


def describe(workout: Workout) -> dict[str, Any]:
    data: dict[str, Any] = {
        "workout_id": workout.id,
        "date": workout.date.isoformat(),
        "title": workout.title,
        "status": workout.status.value,
    }
    if workout.duration_min:
        data["duration_min"] = workout.duration_min
    if workout.notes:
        data["notes"] = workout.notes
    return data


@tool(
    "log_workout",
    "Record a workout done or skipped (a sport block of that day, or one of its own: "
    "'45 dakika koştum'). Returns the week's tally.",
    LogWorkoutArgs,
    mutates=True,
)
async def log_workout(args: LogWorkoutArgs, ctx: ToolContext) -> ToolResult:
    if args.date > ctx.today:
        raise ToolError(
            "that day has not come: a sport block that will be missed is cancelled with "
            "cancel_block_on; log_workout records what happened"
        )
    plan = await get_day_plan(ctx.session, args.date, ctx.tz)
    blocks = [i for i in plan.items if i.kind == "sport" and i.source == "block"]
    if args.title:
        matching = [b for b in blocks if matches(args.title, b.title)]
        block = matching[0] if len(matching) == 1 else None
    elif len(blocks) == 1:
        block = blocks[0]
    elif blocks:
        raise ToolError(
            "several sport blocks that day; ask which one",
            candidates=[f"{b.start:%H:%M} {b.title}" for b in blocks],
        )
    else:
        raise ToolError("no sport block that day: ask what workout it was (title)")
    title = block.title if block is not None else (args.title or "Spor")
    status = WorkoutStatus(args.status)
    existing = None
    if block is not None:
        existing = await ctx.session.scalar(
            select(Workout).where(Workout.block_id == block.source_id, Workout.date == args.date)
        )
    if existing is not None:  # the latest answer for that block and day wins
        before = ctx.recorder.before_update(existing)
        existing.status = status
        existing.duration_min = args.duration_min or existing.duration_min
        existing.notes = args.notes or existing.notes
        await ctx.recorder.updated(existing, before)
        workout = existing
    else:
        workout = Workout(
            date=args.date,
            title=title[:200],
            status=status,
            duration_min=args.duration_min,
            block_id=block.source_id if block is not None else None,
            notes=args.notes,
        )
        ctx.session.add(workout)
        await ctx.recorder.created(workout)
    return {
        "logged": describe(workout),
        "week": await week_tally(ctx.session, args.date, ctx.tz),
        "note": "say the week's tally in a few words ('bu hafta 2/3')",
    }
