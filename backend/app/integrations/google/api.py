"""The Gmail and Calendar REST calls Yaver makes. Gmail: only list + metadata (sender,
subject, date, Google's short snippet) - the message body is never requested. Nothing here
logs a query, an address, a subject or a snippet: errors carry the HTTP status only."""

import datetime as dt
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx2

from app.integrations.google import auth

logger = logging.getLogger(__name__)


class _NoGoogleRequests(logging.Filter):
    """httpx2 logs every request line at INFO; a Gmail search URL names the contact
    (q=from:(...)). Those lines never reach a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
        except Exception:
            return True
        return "googleapis.com" not in text and "accounts.google.com" not in text


for _name in ("httpx2", "httpx", "httpcore", "httpcore2"):
    _log = logging.getLogger(_name)
    if not any(isinstance(f, _NoGoogleRequests) for f in _log.filters):
        _log.addFilter(_NoGoogleRequests())

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3/calendars"
MAX_PAGES = 10


class GoogleApi:
    """One client for a sync / a check; `token()` gives a valid access token."""

    def __init__(self, token: Callable[[], Awaitable[str]]) -> None:
        self._token = token
        self._client = auth.http_client()

    async def __aenter__(self) -> "GoogleApi":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()

    async def _call(
        self, method: str, url: str, *, ok_missing: bool = False, **kwargs: Any
    ) -> dict[str, Any] | None:
        headers = {"Authorization": f"Bearer {await self._token()}"}
        try:
            response = await self._client.request(method, url, headers=headers, **kwargs)
        except httpx2.HTTPError as exc:
            raise auth.GoogleError(f"Google'a ulaşılamadı ({exc.__class__.__name__})") from exc
        if ok_missing and response.status_code in (404, 410):
            return None
        if response.status_code == 401:
            raise auth.GoogleError("Google isteği reddetti (HTTP 401)")
        if response.status_code == 403:
            raise auth.GoogleError("Google izin vermedi (HTTP 403: API açık mı, izin verildi mi?)")
        if response.status_code >= 400:
            raise auth.GoogleError(f"Google hatası (HTTP {response.status_code})")
        if response.status_code == 204 or not response.content:
            return {}
        data: dict[str, Any] = response.json()
        return data

    # --- Gmail -------------------------------------------------------------------------

    async def profile_email(self) -> str | None:
        data = await self._call("GET", f"{GMAIL}/profile")
        return str(data.get("emailAddress")) if data and data.get("emailAddress") else None

    async def mail_ids(self, query: str, max_results: int = 5) -> list[str]:
        data = await self._call(
            "GET", f"{GMAIL}/messages", params={"q": query, "maxResults": max_results}
        )
        return [str(m["id"]) for m in (data or {}).get("messages", [])]

    async def mail_meta(self, message_id: str) -> dict[str, Any] | None:
        """Headers From / Subject / Date, the snippet and the time; never the body."""
        data = await self._call(
            "GET",
            f"{GMAIL}/messages/{quote(message_id, safe='')}",
            params=[
                ("format", "metadata"),
                ("metadataHeaders", "From"),
                ("metadataHeaders", "Subject"),
                ("metadataHeaders", "Date"),
            ],
            ok_missing=True,
        )
        if not data:
            return None
        headers = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in data.get("payload", {}).get("headers", [])
        }
        millis = int(data.get("internalDate") or 0)
        return {
            "id": str(data.get("id", message_id)),
            "from": headers.get("from", ""),
            "subject": headers.get("subject", ""),
            "at": dt.datetime.fromtimestamp(millis / 1000, dt.UTC),
            "snippet": str(data.get("snippet", "")),
        }

    # --- Calendar ------------------------------------------------------------------------

    def _events(self, calendar_id: str) -> str:
        return f"{CALENDAR}/{quote(calendar_id, safe='')}/events"

    async def list_events(
        self, calendar_id: str, time_min: dt.datetime, time_max: dt.datetime
    ) -> list[dict[str, Any]]:
        """Every event in the window, single occurrences, deleted ones too."""
        events: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "timeMin": time_min.isoformat(),
            "timeMax": time_max.isoformat(),
            "singleEvents": "true",
            "showDeleted": "true",
            "maxResults": 250,
        }
        for _ in range(MAX_PAGES):
            data = await self._call("GET", self._events(calendar_id), params=params) or {}
            events += data.get("items", [])
            if not data.get("nextPageToken"):
                break
            params["pageToken"] = data["nextPageToken"]
        return events

    async def get_event(self, calendar_id: str, event_id: str) -> dict[str, Any] | None:
        """None when it is gone (404 / 410)."""
        return await self._call(
            "GET", f"{self._events(calendar_id)}/{quote(event_id, safe='')}", ok_missing=True
        )

    async def insert_event(self, calendar_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", self._events(calendar_id), json=body) or {}

    async def patch_event(
        self, calendar_id: str, event_id: str, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        return await self._call(
            "PATCH",
            f"{self._events(calendar_id)}/{quote(event_id, safe='')}",
            json=body,
            ok_missing=True,
        )

    async def delete_event(self, calendar_id: str, event_id: str) -> None:
        await self._call(
            "DELETE", f"{self._events(calendar_id)}/{quote(event_id, safe='')}", ok_missing=True
        )


def api_for(
    session: Any, settings: Any, now: dt.datetime, google: auth.GoogleAccount = auth.PERSONAL
) -> GoogleApi:
    """A client whose token comes from the database (refreshed and saved when needed)."""

    async def token() -> str:
        return await auth.access_token(session, settings, now, google)

    return GoogleApi(token)
