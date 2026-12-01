"""OAuth for the user's Google accounts, desktop client type with PKCE.

Two accounts, each its own token row (`oauth_tokens.provider`): the user's own ("google":
Gmail read only + Calendar) and NEXA's inbox ("google_nexa": Gmail read only, where the
nexacampus.tech forms arrive; app.campus.inbox). Every function takes the account
(`google=`), the user's own by default.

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
GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
SCOPES = (
    GMAIL_READONLY,  # replies to follow-ups (metadata only)
    "https://www.googleapis.com/auth/calendar.events",  # events both ways
)
PENDING_MINUTES = 10
REFRESH_MARGIN = dt.timedelta(seconds=90)
PENDING_NOTE = "Google bağlı değil (scripts/google-login.ps1 ile bir kez giriş yap)."
TIMEOUT_SECONDS = 20.0
# tests swap in a fake Google (httpx2.MockTransport)
TRANSPORT: httpx2.AsyncBaseTransport | None = None


@dataclass(frozen=True, slots=True)
class GoogleAccount:
    key: str  # scripts/google-login.ps1 -Account <key>
    provider: str  # its row in oauth_tokens / oauth_pending
    scopes: tuple[str, ...]
    label: str  # Turkish, in notes ("Google", "NEXA Gmail")

    @property
    def login_command(self) -> str:
        flag = "" if self.provider == PROVIDER else f" -Account {self.key}"
        return f"scripts/google-login.ps1{flag}"


PERSONAL = GoogleAccount("google", PROVIDER, SCOPES, "Google")
# NEXA's inbox: the site's application / contact forms (Web3Forms) arrive there
NEXA = GoogleAccount("nexa", "google_nexa", (GMAIL_READONLY,), "NEXA Gmail")
ACCOUNTS = {a.key: a for a in (PERSONAL, NEXA)}


def account_of(provider: str) -> GoogleAccount | None:
    return next((a for a in ACCOUNTS.values() if a.provider == provider), None)


def _own_client(settings: Settings, google: GoogleAccount) -> bool:
    """NEXA may have an OAuth client of its own (NEXA_GOOGLE_CLIENT_ID), else the user's."""
    return google == NEXA and bool(settings.nexa_google_client_id)


def client_id(settings: Settings, google: GoogleAccount = PERSONAL) -> str | None:
    if _own_client(settings, google):
        return settings.nexa_google_client_id
    return settings.google_client_id


def _secret(settings: Settings, google: GoogleAccount = PERSONAL) -> str:
    own = _own_client(settings, google)
    secret = settings.nexa_google_client_secret if own else settings.google_client_secret
    return secret.get_secret_value() if secret else ""


def pending_note(google: GoogleAccount = PERSONAL) -> str:
    return f"{google.label} bağlı değil ({google.login_command} ile bir kez giriş yap)."


class GoogleError(Exception):
    """Google answered with an error, or the integration is not usable now."""


class NotConnectedError(GoogleError):
    pass


def missing_settings(settings: Settings, google: GoogleAccount = PERSONAL) -> list[str]:
    """The .env names the integration still needs (empty: configured)."""
    missing = []
    own = _own_client(settings, google)
    if not client_id(settings, google):
        missing.append("GOOGLE_CLIENT_ID")
    if not _secret(settings, google):
        missing.append("NEXA_GOOGLE_CLIENT_SECRET" if own else "GOOGLE_CLIENT_SECRET")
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


async def start_login(
    session: AsyncSession, settings: Settings, now: dt.datetime, google: GoogleAccount = PERSONAL
) -> str:
    """Stores a pending login; returns the consent URL to open in the browser."""
    missing = missing_settings(settings, google)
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
            provider=google.provider,
            verifier=verifier,
            redirect_uri=settings.google_redirect_uri,
            created_at=now,
        )
    )
    await session.flush()
    query = {
        "client_id": client_id(settings, google),
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(google.scopes),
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


def _token_from(
    body: dict[str, Any],
    now: dt.datetime,
    refresh: str | None = None,
    scopes: tuple[str, ...] = SCOPES,
) -> Token:
    return Token(
        access_token=str(body["access_token"]),
        refresh_token=str(body.get("refresh_token") or refresh or ""),
        expires_at=(now + dt.timedelta(seconds=int(body.get("expires_in", 3600)))).isoformat(),
        scope=str(body.get("scope", " ".join(scopes))),
    )


async def finish_login(
    session: AsyncSession, settings: Settings, state: str, code: str, now: dt.datetime
) -> tuple[Token, GoogleAccount]:
    """The callback: the code for a token, stored encrypted under the account the login was
    started for. The state is used once."""
    pending = await session.get(OAuthPending, state)
    google = account_of(pending.provider) if pending is not None else None
    if pending is None or google is None:
        raise GoogleError("bilinmeyen ya da kullanılmış giriş (state)")
    await session.delete(pending)
    await session.flush()
    if pending.created_at < now - dt.timedelta(minutes=PENDING_MINUTES):
        raise GoogleError("giriş süresi doldu, betiği yeniden çalıştır")
    body = await _token_request(
        {
            "client_id": client_id(settings, google) or "",
            "client_secret": _secret(settings, google),
            "code": code,
            "code_verifier": pending.verifier,
            "grant_type": "authorization_code",
            "redirect_uri": pending.redirect_uri,
        }
    )
    token = _token_from(body, now, scopes=google.scopes)
    if not token.refresh_token:
        raise GoogleError("Google yenileme anahtarı (refresh token) vermedi")
    granted = set(token.scope.split())
    lacking = [s.rsplit("/", 1)[-1] for s in google.scopes if s not in granted]
    if lacking:
        raise GoogleError("izin verilmedi: " + ", ".join(lacking) + " (onay ekranında işaretle)")
    await save_token(session, settings, token, google=google)
    return token, google


async def save_token(
    session: AsyncSession,
    settings: Settings,
    token: Token,
    account: str | None = None,
    google: GoogleAccount = PERSONAL,
) -> OAuthToken:
    """`account`: the Gmail address, once known (the callback asks Google for it)."""
    fernet = fernet_from(settings)
    if fernet is None:
        raise GoogleError("GOOGLE_TOKEN_KEY yok ya da geçersiz")
    ciphertext = fernet.encrypt(json.dumps(asdict(token)).encode()).decode()
    row = await session.get(OAuthToken, google.provider)
    if row is None:
        row = OAuthToken(provider=google.provider, scopes=token.scope, ciphertext=ciphertext)
        session.add(row)
    else:
        row.scopes, row.ciphertext, row.last_error = token.scope, ciphertext, None
    if account:
        row.account = account
    await session.flush()
    return row


async def load_token(
    session: AsyncSession, settings: Settings, google: GoogleAccount = PERSONAL
) -> Token | None:
    row = await session.get(OAuthToken, google.provider)
    fernet = fernet_from(settings)
    if row is None or fernet is None or row.last_error:
        return None
    try:
        data = json.loads(fernet.decrypt(row.ciphertext.encode()))
    except (InvalidToken, ValueError):
        logger.error("Google token cannot be decrypted (GOOGLE_TOKEN_KEY changed?)")
        return None
    return Token(**data)


async def access_token(
    session: AsyncSession, settings: Settings, now: dt.datetime, google: GoogleAccount = PERSONAL
) -> str:
    """A valid access token (refreshed and saved when needed)."""
    token = await load_token(session, settings, google)
    if token is None:
        raise NotConnectedError(pending_note(google))
    if not token.expired(now):
        return token.access_token
    try:
        body = await _token_request(
            {
                "client_id": client_id(settings, google) or "",
                "client_secret": _secret(settings, google),
                "refresh_token": token.refresh_token,
                "grant_type": "refresh_token",
            }
        )
    except GoogleError as exc:
        if str(exc) in ("invalid_grant", "unauthorized_client", "invalid_client"):
            row = await session.get(OAuthToken, google.provider)
            if row is not None:
                row.last_error = f"{exc}: yeniden giriş gerekli"[:300]
                await session.flush()
            logger.warning("Google refresh refused for %s (%s): log in again", google.key, exc)
            raise NotConnectedError(
                f"{google.label} bağlantısı sona erdi; {google.login_command} ile yeniden "
                "giriş yap."
            ) from exc
        raise
    fresh = _token_from(body, now, refresh=token.refresh_token, scopes=google.scopes)
    await save_token(session, settings, fresh, google=google)
    return fresh.access_token


@dataclass(frozen=True, slots=True)
class Status:
    configured: bool
    connected: bool
    account: str | None
    note: str  # Turkish, for the user / the notebook
    missing: list[str]


async def status(
    session: AsyncSession, settings: Settings, google: GoogleAccount = PERSONAL
) -> Status:
    label = google.label
    missing = missing_settings(settings, google)
    if missing:
        return Status(False, False, None, f"{label} ayarları eksik: " + ", ".join(missing), missing)
    row = await session.get(OAuthToken, google.provider)
    if row is None:
        return Status(True, False, None, pending_note(google), [])
    if row.last_error:
        return Status(True, False, row.account, f"{label} bağlantısı koptu ({row.last_error}).", [])
    if await load_token(session, settings, google) is None:
        return Status(
            True, False, row.account, f"{label} anahtarı çözülemedi (GOOGLE_TOKEN_KEY?).", []
        )
    return Status(True, True, row.account, f"{label} bağlı: {row.account or 'hesap'}", [])


async def logout(
    session: AsyncSession, settings: Settings, google: GoogleAccount = PERSONAL
) -> bool:
    """Revokes the token at Google (best effort) and forgets it."""
    token = await load_token(session, settings, google)
    row = await session.get(OAuthToken, google.provider)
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
