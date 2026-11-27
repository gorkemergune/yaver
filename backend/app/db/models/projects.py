"""Projects: a startup, an internship's mission, a research study, an application... Tasks,
follow-ups and events can belong to one (`project_id`); the Projects tab and the Sunday
meeting read them from here."""

import datetime as dt
from typing import Any

from sqlalchemy import JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.db.models.enums import ProjectArea, ProjectStatus
from app.db.types import str_enum


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    area: Mapped[ProjectArea] = mapped_column(
        str_enum(ProjectArea, "project_area"),
        default=ProjectArea.OTHER,
        server_default=ProjectArea.OTHER.value,
    )
    # the employee whose project it is (agents.yaml id: "startup", "career", "yaver"...)
    owner_id: Mapped[str] = mapped_column(String(50))
    status: Mapped[ProjectStatus] = mapped_column(
        str_enum(ProjectStatus, "project_status"),
        default=ProjectStatus.ACTIVE,
        server_default=ProjectStatus.ACTIVE.value,
        index=True,
    )
    # the next deliverable: a local date and what is due then
    next_due_on: Mapped[dt.date | None]
    next_due_title: Mapped[str | None] = mapped_column(String(200))
    # [{"label": "GitHub", "url": "https://github.com/acme/app"}]
    links: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, server_default="[]")
    notes: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[dt.datetime | None]
