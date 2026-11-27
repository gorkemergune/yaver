"""Calls to outside services that have a quota (web search): counted per local day so a
daily limit (WEB_SEARCH_DAILY_LIMIT) holds across the chat, shift jobs and restarts."""

import datetime as dt

from sqlalchemy import Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class IntegrationCall(Base):
    __tablename__ = "integration_calls"
    __table_args__ = (Index("ix_integration_calls_integration_at", "integration", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    integration: Mapped[str] = mapped_column(String(30))  # "web_search"
    provider: Mapped[str] = mapped_column(String(30))  # "tavily", "brave"
    agent_id: Mapped[str | None] = mapped_column(String(50))
    purpose: Mapped[str] = mapped_column(String(40))  # "tool", "web_scan", "content_calendar"
    status: Mapped[str] = mapped_column(String(20))  # ok | error | limited
    results: Mapped[int] = mapped_column(default=0, server_default="0")
    at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
