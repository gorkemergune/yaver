"""Workouts: a sport block done or skipped on a day, or a workout of its own ("45 dakika
koştum"). Coach's log_workout writes them; the check-in and the briefing read them."""

import datetime as dt

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.db.models.enums import WorkoutStatus
from app.db.types import str_enum


class Workout(TimestampMixin, Base):
    __tablename__ = "workouts"
    __table_args__ = (
        # a sport block is done or skipped once a day (the latest answer replaces it)
        UniqueConstraint("block_id", "date", name="uq_workouts_block_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[dt.date] = mapped_column(index=True)  # local day
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[WorkoutStatus] = mapped_column(str_enum(WorkoutStatus, "workout_status"))
    duration_min: Mapped[int | None]
    block_id: Mapped[int | None] = mapped_column(
        ForeignKey("recurring_blocks.id", ondelete="SET NULL"), index=True
    )
    notes: Mapped[str | None] = mapped_column(Text)  # what was done, or why it was skipped
