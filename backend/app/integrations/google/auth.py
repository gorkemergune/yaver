"""OAuth for one Google account (the user's), desktop client type with PKCE.

The login (scripts/google-login.ps1 -> `login start`) stores a state + verifier and prints
Google's consent URL; Google sends the browser back to GET /api/google/callback, which
exchanges the code and stores the token encrypted (Fernet, GOOGLE_TOKEN_KEY). Access
tokens are refreshed when they are about to expire; a refused refresh (revoked, or the
7-day limit of an app in "Testing") is kept as `last_error` and the integration counts as
not connected until the next login.
"""

import base64
import datetime as dt
import hashlib
import json
import logging
import secrets
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlencode

import httpx2
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import OAuthPending, OAuthToken

logger = logging.getLogger(__name__)

PROVIDER = "google"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",  # replies to follow-ups (metadata only)
    "https://www.googleapis.com/auth/calendar.events",  # events both ways
)
PENDING_MINUTES = 10
REFRESH_MARGIN = dt.timedelta(seconds=90)
PENDING_NOTE = "Google bağlı değil (scripts/google-login.ps1 ile bir kez giriş yap)."
TIMEOUT_SECONDS = 20.0
# tests swap in a fake Google (httpx2.MockTransport)
TRANSPORT: httpx2.AsyncBaseTransport | None = None


class GoogleError(Exception):
    """Google answered with an error, or the integration is not usable now."""


class NotConnectedError(GoogleError):
    pass


def missing_settings(settings: Settings) -> list[str]:
    """The .env names the integration still needs (empty: configured)."""
    missing = []
    if not settings.google_client_id:
        missing.append("GOOGLE_CLIENT_ID")
    if settings.google_client_secret is None:
        missing.append("GOOGLE_CLIENT_SECRET")
    if settings.google_token_key is None:
        missing.append("GOOGLE_TOKEN_KEY")
    elif fernet_from(settings) is None:
        missing.append("GOOGLE_TOKEN_KEY (geçersiz: Fernet anahtarı olmalı)")
    return missing


def fernet_from(settings: Settings) -> Fernet | None:
    if settings.google_token_key is None:
        return None
    try:
        return Fernet(settings.google_token_key.get_secret_value().encode())
    except (ValueError, TypeError):
        return None


def new_key() -> str:
    """A GOOGLE_TOKEN_KEY value."""
    return Fernet.generate_key().decode()


@dataclass(slots=True)
class Token:
    access_token: str
    refresh_token: str
    expires_at: str  # ISO, UTC
    scope: str

    def expired(self, now: dt.datetime) -> bool:
        return dt.datetime.fromisoformat(self.expires_at) - REFRESH_MARGIN <= now


def http_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=TIMEOUT_SECONDS, transport=TRANSPORT)


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def start_login(session: AsyncSession, settings: Settings, now: dt.datetime) -> str:
    """Stores a pending login; returns the consent URL to open in the browser."""
    missing = missing_settings(settings)
    if missing:
        raise GoogleError(".env eksik: " + ", ".join(missing))
    await session.execute(
        delete(OAuthPending).where(
            OAuthPending.created_at < now - dt.timedelta(minutes=PENDING_MINUTES)
        )
    )
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    session.add(
        OAuthPending(
            state=state,
            provider=PROVIDER,
            verifier=verifier,
            redirect_uri=settings.google_redirect_uri,
            created_at=now,
        )
    )
    await session.flush()
    query = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",  # a refresh token
        "prompt": "consent",  # ... every time, also on a second login
        "state": state,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{AUTH_URL}?{urlencode(query)}"


async def _token_request(data: dict[str, str]) -> dict[str, Any]:
    try:
        async with http_client() as client:
            response = await client.post(TOKEN_URL, data=data)
    except httpx2.HTTPError as exc:
        raise GoogleError(f"Google'a ulaşılamadı ({exc.__class__.__name__})") from exc
    body: dict[str, Any] = response.json() if response.content else {}
    if response.status_code >= 400:
        # "invalid_grant": the refresh token is revoked / expired; never the token itself
        raise GoogleError(str(body.get("error") or f"HTTP {response.status_code}"))
    return body


def _token_from(body: dict[str, Any], now: dt.datetime, refresh: str | None = None) -> Token:
    return Token(
        access_token=str(body["access_token"]),
        refresh_token=str(body.get("refresh_token") or refresh or ""),
        expires_at=(now + dt.timedelta(seconds=int(body.get("expires_in", 3600)))).isoformat(),
        scope=str(body.get("scope", " ".join(SCOPES))),
    )


async def finish_login(
    session: AsyncSession, settings: Settings, state: str, code: str, now: dt.datetime
) -> Token:
    """The callback: the code for a token, stored encrypted. The state is used once."""
    pending = await session.get(OAuthPending, state)
    if pending is None or pending.provider != PROVIDER:
        raise GoogleError("bilinmeyen ya da kullanılmış giriş (state)")
    await session.delete(pending)
    await session.flush()
    if pending.created_at < now - dt.timedelta(minutes=PENDING_MINUTES):
        raise GoogleError("giriş süresi doldu, betiği yeniden çalıştır")
    body = await _token_request(
        {
            "client_id": settings.google_client_id or "",
            "client_secret": _secret(settings),
            "code": code,
            "code_verifier": pending.verifier,
            "grant_type": "authorization_code",
            "redirect_uri": pending.redirect_uri,
        }
    )
    token = _token_from(body, now)
    if not token.refresh_token:
        raise GoogleError("Google yenileme anahtarı (refresh token) vermedi")
    granted = set(token.scope.split())
    lacking = [s.rsplit("/", 1)[-1] for s in SCOPES if s not in granted]
    if lacking:
        raise GoogleError("izin verilmedi: " + ", ".join(lacking) + " (onay ekranında işaretle)")
    await save_token(session, settings, token)
    return token


def _secret(settings: Settings) -> str:
    return settings.google_client_secret.get_secret_value() if settings.google_client_secret else ""


async def save_token(
    session: AsyncSession, settings: Settings, token: Token, account: str | None = None
) -> OAuthToken:
    fernet = fernet_from(settings)
    if fernet is None:
        raise GoogleError("GOOGLE_TOKEN_KEY yok ya da geçersiz")
    ciphertext = fernet.encrypt(json.dumps(asdict(token)).encode()).decode()
    row = await session.get(OAuthToken, PROVIDER)
    if row is None:
        row = OAuthToken(provider=PROVIDER, scopes=token.scope, ciphertext=ciphertext)
        session.add(row)
    else:
        row.scopes, row.ciphertext, row.last_error = token.scope, ciphertext, None
    if account:
        row.account = account
    await session.flush()
    return row


async def load_token(session: AsyncSession, settings: Settings) -> Token | None:
    row = await session.get(OAuthToken, PROVIDER)
    fernet = fernet_from(settings)
    if row is None or fernet is None or row.last_error:
        return None
    try:
        data = json.loads(fernet.decrypt(row.ciphertext.encode()))
    except (InvalidToken, ValueError):
        logger.error("Google token cannot be decrypted (GOOGLE_TOKEN_KEY changed?)")
        return None
    return Token(**data)


async def access_token(session: AsyncSession, settings: Settings, now: dt.datetime) -> str:
    """A valid access token (refreshed and saved when needed)."""
    token = await load_token(session, settings)
    if token is None:
        raise NotConnectedError(PENDING_NOTE)
    if not token.expired(now):
        return token.access_token
    try:
        body = await _token_request(
            {
                "client_id": settings.google_client_id or "",
                "client_secret": _secret(settings),
                "refresh_token": token.refresh_token,
                "grant_type": "refresh_token",
            }
        )
    except GoogleError as exc:
        if str(exc) in ("invalid_grant", "unauthorized_client", "invalid_client"):
            row = await session.get(OAuthToken, PROVIDER)
            if row is not None:
                row.last_error = f"{exc}: yeniden giriş gerekli"[:300]
                await session.flush()
            logger.warning("Google refresh refused (%s): log in again", exc)
            raise NotConnectedError(
                "Google bağlantısı sona erdi; scripts/google-login.ps1 ile yeniden giriş yap."
            ) from exc
        raise
    fresh = _token_from(body, now, refresh=token.refresh_token)
    await save_token(session, settings, fresh)
    return fresh.access_token


@dataclass(frozen=True, slots=True)
class Status:
    configured: bool
    connected: bool
    account: str | None
    note: str  # Turkish, for the user / the notebook
    missing: list[str]


async def status(session: AsyncSession, settings: Settings) -> Status:
    missing = missing_settings(settings)
    if missing:
        return Status(False, False, None, "Google ayarları eksik: " + ", ".join(missing), missing)
    row = await session.get(OAuthToken, PROVIDER)
    if row is None:
        return Status(True, False, None, PENDING_NOTE, [])
    if row.last_error:
        return Status(True, False, row.account, f"Google bağlantısı koptu ({row.last_error}).", [])
    if await load_token(session, settings) is None:
        return Status(
            True, False, row.account, "Google anahtarı çözülemedi (GOOGLE_TOKEN_KEY?).", []
        )
    return Status(True, True, row.account, f"Google bağlı: {row.account or 'hesap'}", [])


async def logout(session: AsyncSession, settings: Settings) -> bool:
    """Revokes the token at Google (best effort) and forgets it."""
    token = await load_token(session, settings)
    row = await session.get(OAuthToken, PROVIDER)
    if row is None:
        return False
    if token is not None:
        try:
            async with http_client() as client:
                await client.post(REVOKE_URL, data={"token": token.refresh_token})
        except httpx2.HTTPError:
            logger.warning("Google revoke unreachable; the token is forgotten here anyway")
    await session.delete(row)
    await session.flush()
    return True
