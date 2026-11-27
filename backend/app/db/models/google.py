"""Google (Gmail read only, Calendar both ways): the OAuth token (encrypted), a login in
progress, and which Yaver event is which Google event."""

import datetime as dt

from sqlalchemy import ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class OAuthToken(TimestampMixin, Base):
    """One row per provider ("google"). `ciphertext` is the token JSON encrypted with
    GOOGLE_TOKEN_KEY (Fernet): the database alone does not give the account away."""

    __tablename__ = "oauth_tokens"

    provider: Mapped[str] = mapped_column(String(20), primary_key=True)
    account: Mapped[str | None] = mapped_column(String(200))  # the Gmail address
    scopes: Mapped[str] = mapped_column(Text)
    ciphertext: Mapped[str] = mapped_column(Text)
    # the last refresh failure ("invalid_grant": log in again); None = fine
    last_error: Mapped[str | None] = mapped_column(String(300))


class OAuthPending(Base):
    """A login started by scripts/google-login.ps1, until Google sends the browser back
    (state + PKCE verifier; 10 minutes)."""

    __tablename__ = "oauth_pending"

    state: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))
    verifier: Mapped[str] = mapped_column(String(200))
    redirect_uri: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())


class GoogleEventLink(Base):
    """A Yaver event and its Google twin. `origin` owns it: on a conflict (both sides
    changed since the last sync) the owner's version wins. `yaver_hash` / `google_updated`
    are both sides as of the last sync."""

    __tablename__ = "google_event_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), unique=True
    )
    google_event_id: Mapped[str] = mapped_column(String(1024), unique=True)
    calendar_id: Mapped[str] = mapped_column(String(300))
    origin: Mapped[str] = mapped_column(String(10))  # "yaver" | "google"
    yaver_hash: Mapped[str] = mapped_column(String(64))
    google_updated: Mapped[str] = mapped_column(String(40))
    synced_at: Mapped[dt.datetime]
