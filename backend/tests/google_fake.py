"""A fake Google (OAuth token endpoint, Gmail metadata, Calendar events) behind an
httpx2.MockTransport: app.integrations.google.auth.TRANSPORT = MockTransport(FakeGoogle()).
It checks the bearer token, keeps what was asked (Gmail formats: the body is never asked
for) and holds a calendar in memory."""

import datetime as dt
import json
import re
from itertools import count
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx2

GOOD_CODE = "good-code"
SCOPE = (
    "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/calendar.events"
)


class FakeGoogle:
    def __init__(self) -> None:
        self.access = "at-0"
        self.refresh_token = "rt-1"
        self.revoked = False
        self.token_requests: list[dict[str, str]] = []
        self.gmail_formats: list[str] = []
        self.requests: list[httpx2.Request] = []
        self.mails: list[dict[str, Any]] = []  # {"id", "from", "subject", "at", "snippet", "body"}
        self.events: dict[str, dict[str, Any]] = {}
        self._ids = count(1)
        self._clock = count(1)
        self.granted = SCOPE
        self.profile = "kisi@example.com"  # who logged in (NEXA's inbox: another address)

    # --- helpers for tests -------------------------------------------------------------

    def add_mail(self, sender: str, subject: str, at: dt.datetime, snippet: str) -> str:
        mail_id = f"m{next(self._ids)}"
        self.mails.append(
            {
                "id": mail_id,
                "from": sender,
                "subject": subject,
                "at": at,
                "snippet": snippet,
                "body": "GİZLİ GÖVDE",
            }
        )
        return mail_id

    def stamp(self) -> str:
        return f"2026-11-23T00:00:{next(self._clock):02d}.000Z"

    def add_event(self, summary: str, start: dt.datetime, end: dt.datetime, **extra: Any) -> str:
        event_id = f"g{next(self._ids)}"
        self.events[event_id] = {
            "id": event_id,
            "status": "confirmed",
            "summary": summary,
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
            "updated": self.stamp(),
            **extra,
        }
        return event_id

    def edit_event(self, event_id: str, **fields: Any) -> None:
        self.events[event_id].update(fields)
        self.events[event_id]["updated"] = self.stamp()

    def remove_event(self, event_id: str) -> None:
        self.edit_event(event_id, status="cancelled")

    # --- the transport -------------------------------------------------------------------

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host == "oauth2.googleapis.com" and path == "/token":
            return self._token(request)
        if host == "oauth2.googleapis.com" and path == "/revoke":
            self.revoked = True
            return httpx2.Response(200)
        if request.headers.get("authorization") != f"Bearer {self.access}":
            return httpx2.Response(401, json={"error": {"code": 401}})
        if host == "gmail.googleapis.com":
            return self._gmail(request, path)
        if host == "www.googleapis.com" and path.startswith("/calendar/v3/calendars/"):
            return self._calendar(request, path)
        return httpx2.Response(404)

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.token_requests.append(form)
        if form.get("grant_type") == "authorization_code":
            if form.get("code") != GOOD_CODE or not form.get("code_verifier"):
                return httpx2.Response(400, json={"error": "invalid_grant"})
            self.access = "at-1"
            return httpx2.Response(
                200,
                json={
                    "access_token": self.access,
                    "refresh_token": self.refresh_token,
                    "expires_in": 3599,
                    "scope": self.granted,
                    "token_type": "Bearer",
                },
            )
        if form.get("grant_type") == "refresh_token":
            if self.revoked or form.get("refresh_token") != self.refresh_token:
                return httpx2.Response(400, json={"error": "invalid_grant"})
            self.access = f"at-r{next(self._ids)}"
            return httpx2.Response(
                200, json={"access_token": self.access, "expires_in": 3599, "scope": SCOPE}
            )
        return httpx2.Response(400, json={"error": "unsupported_grant_type"})

    def _gmail(self, request: httpx2.Request, path: str) -> httpx2.Response:
        if path.endswith("/profile"):
            return httpx2.Response(200, json={"emailAddress": self.profile})
        if path.endswith("/messages"):
            query = request.url.params.get("q", "")
            who = re.search(r"from:\((.*?)\)", query)
            subject = re.search(r"subject:(\S+)", query)
            word = subject.group(1).lower() if subject else ""
            after = re.search(r"after:(\d+)", query)
            since = dt.datetime.fromtimestamp(int(after.group(1)), dt.UTC) if after else None
            term = (who.group(1) if who else "").lower()
            found = [
                m
                for m in sorted(self.mails, key=lambda m: m["at"], reverse=True)
                if term in m["from"].lower()
                and word in m["subject"].lower()
                and (since is None or m["at"] > since)
            ]
            limit = int(request.url.params.get("maxResults", 100))
            return httpx2.Response(200, json={"messages": [{"id": m["id"]} for m in found[:limit]]})
        mail_id = unquote(path.rsplit("/", 1)[-1])
        self.gmail_formats.append(request.url.params.get("format", "full"))
        mail = next((m for m in self.mails if m["id"] == mail_id), None)
        if mail is None:
            return httpx2.Response(404)
        data: dict[str, Any] = {
            "id": mail["id"],
            "snippet": mail["snippet"],
            "internalDate": str(int(mail["at"].timestamp() * 1000)),
            "payload": {
                "headers": [
                    {"name": "From", "value": mail["from"]},
                    {"name": "Subject", "value": mail["subject"]},
                    {"name": "Date", "value": mail["at"].isoformat()},
                ]
            },
        }
        if request.url.params.get("format") != "metadata":
            data["payload"]["body"] = {"data": mail["body"]}
        return httpx2.Response(200, json=data)

    def _calendar(self, request: httpx2.Request, path: str) -> httpx2.Response:
        rest = path.split("/events", 1)[1].strip("/")
        if not rest:
            if request.method == "GET":
                return httpx2.Response(200, json={"items": list(self.events.values())})
            body = json.loads(request.content)
            event_id = f"g{next(self._ids)}"
            self.events[event_id] = {
                **body,
                "id": event_id,
                "status": "confirmed",
                "updated": self.stamp(),
            }
            return httpx2.Response(200, json=self.events[event_id])
        event_id = unquote(rest)
        event = self.events.get(event_id)
        if event is None:
            return httpx2.Response(404)
        if request.method == "GET":
            return httpx2.Response(200, json=event)
        if request.method == "PATCH":
            event.update(json.loads(request.content))
            event["updated"] = self.stamp()
            return httpx2.Response(200, json=event)
        if request.method == "DELETE":
            if event["status"] == "cancelled":
                return httpx2.Response(410)
            event["status"] = "cancelled"
            event["updated"] = self.stamp()
            return httpx2.Response(204)
        return httpx2.Response(405)
