"""Sourced research summaries ("X hakkında kaynaklı araştırma özeti"): web results and the
uploaded materials, summed up with a source on every claim and a counter-views section.
A summary may belong to a project (the debate club's motion -> Münazara)."""

from typing import Any

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class ResearchNote(TimestampMixin, Base):
    __tablename__ = "research_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(300))
    content_md: Mapped[str] = mapped_column(Text)
    # [{"n": 1, "title", "url" | "pages", "kind": "web" | "material"}]
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    agent_id: Mapped[str | None] = mapped_column(String(50))
    model: Mapped[str | None] = mapped_column(String(100))
