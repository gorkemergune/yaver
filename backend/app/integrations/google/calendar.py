"""Two-way calendar sync between Yaver's one-off events and one Google calendar
(GOOGLE_CALENDAR_ID, default the primary one), 7 days back to GOOGLE_SYNC_DAYS ahead.

Each pair is a `GoogleEventLink`; `origin` says whose the event is (where it was made).
Per pair, as of the last sync: did Yaver change it (its fields' hash), did Google
(its `updated` stamp)? One side changed -> copied to the other (a delete too). Both changed
-> a conflict: the owner (origin) wins. A new Yaver event goes to Google, a new Google event
comes to Yaver. Weekly blocks (classes) stay in Yaver; only `events` sync.

Changes Google makes in Yaver are change-logged under one change set per sync (agent
"google"). Nothing of an event is logged, only counts.
"""

import datetime as dt
import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.change_log import ChangeRecorder
from app.core.localtime import local_datetime
from app.db.models import Event, GoogleEventLink
from app.db.models.enums import EventKind
from app.integrations.google import auth
from app.integrations.google.api import GoogleApi, api_for

logger = logging.getLogger(__name__)
PAST_DAYS = 7
YAVER = "yaver"
GOOGLE = "google"
NOTES_CHARS = 2000
MARK = "yaver_event_id"  # extendedProperties.private on the events Yaver made


@dataclass(slots=True)
class SyncReport:
    pushed: int = 0  # created in Google
    updated_google: int = 0
    deleted_google: int = 0
    pulled: int = 0  # created in Yaver
    updated_yaver: int = 0
    deleted_yaver: int = 0
    conflicts: list[str] = field(default_factory=list)  # "title: Yaver'in sürümü kaldı"
    error: str | None = None

    def changed(self) -> bool:
        return any(
            (
                self.pushed,
                self.updated_google,
                self.deleted_google,
                self.pulled,
                self.updated_yaver,
                self.deleted_yaver,
            )
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "pushed": self.pushed,
            "updated_google": self.updated_google,
            "deleted_google": self.deleted_google,
            "pulled": self.pulled,
            "updated_yaver": self.updated_yaver,
            "deleted_yaver": self.deleted_yaver,
            "conflicts": self.conflicts,
            "error": self.error,
        }


def event_hash(event: Event) -> str:
    """The fields that travel to Google; a change in any of them is a Yaver change."""
    parts = [
        event.title,
        event.start_at.isoformat(),
        event.end_at.isoformat() if event.end_at else "",
        str(event.all_day),
        event.location or "",
        event.notes or "",
    ]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def to_google(event: Event, tz: ZoneInfo) -> dict[str, Any]:
    body: dict[str, Any] = {
        "summary": event.title,
        "location": event.location or "",
        "description": event.notes or "",
        "extendedProperties": {"private": {MARK: str(event.id)}},
    }
    if event.all_day:
        first = event.start_at.astimezone(tz).date()
        after = event.end_at.astimezone(tz).date() if event.end_at else first
        if after <= first:
            after = first + dt.timedelta(days=1)  # Google: the end date is exclusive
        body["start"] = {"date": first.isoformat()}
        body["end"] = {"date": after.isoformat()}
    else:
        end = event.end_at or event.start_at  # a point in time: zero length
        body["start"] = {"dateTime": event.start_at.isoformat(), "timeZone": tz.key}
        body["end"] = {"dateTime": end.isoformat(), "timeZone": tz.key}
    return body


def _instant(part: dict[str, Any], tz: ZoneInfo) -> tuple[dt.datetime, bool]:
    """(UTC instant, all day?) of a Google start / end."""
    if "date" in part:
        day = dt.date.fromisoformat(str(part["date"]))
        return local_datetime(day, dt.time(), tz), True
    return dt.datetime.fromisoformat(str(part["dateTime"])).astimezone(dt.UTC), False


def apply_google(event: Event, item: dict[str, Any], tz: ZoneInfo) -> None:
    """Google's fields onto a Yaver event (all-day: Google's exclusive end is Yaver's
    'day after the last day 00:00' too)."""
    start, all_day = _instant(item.get("start", {}), tz)
    end, _ = _instant(item.get("end", item.get("start", {})), tz)
    event.title = (str(item.get("summary") or "").strip() or "(başlıksız)")[:200]
    event.start_at = start
    event.all_day = all_day
    event.end_at = end if (all_day or end > start) else None
    event.location = str(item.get("location") or "").strip()[:200] or None
    description = str(item.get("description") or "").strip()
    event.notes = description[:NOTES_CHARS] or None


def _cancelled(item: dict[str, Any] | None) -> bool:
    return item is None or item.get("status") == "cancelled"


def _updated(item: dict[str, Any]) -> str:
    return str(item.get("updated") or item.get("etag") or "")[:40]


async def sync_calendar(
    session: AsyncSession,
    settings: Settings,
    now: dt.datetime,
    *,
    api: GoogleApi | None = None,
) -> SyncReport:
    """One sync; the caller commits. Not connected: an empty report with `error`."""
    report = SyncReport()
    state = await auth.status(session, settings)
    if not state.connected:
        report.error = state.note
        return report
    own = api is None
    client = api or api_for(session, settings, now)
    try:
        await _sync(session, settings, now, client, report)
    except auth.GoogleError as exc:
        report.error = str(exc)
        logger.warning("Calendar sync stopped: %s", exc)
    finally:
        if own:
            await client.__aexit__()
    logger.info("Calendar sync: %s", {k: v for k, v in report.as_dict().items() if v})
    return report


async def _sync(
    session: AsyncSession, settings: Settings, now: dt.datetime, api: GoogleApi, report: SyncReport
) -> None:
    tz = settings.tz
    calendar = settings.google_calendar_id
    today = now.astimezone(tz).date()
    window_start = local_datetime(today - dt.timedelta(days=PAST_DAYS), dt.time(), tz)
    window_end = local_datetime(today + dt.timedelta(days=settings.google_sync_days), dt.time(), tz)
    recorder = ChangeRecorder(session, uuid.uuid4())
    recorder.agent_id = GOOGLE

    items = await api.list_events(calendar, window_start, window_end)
    by_gid = {str(i["id"]): i for i in items if i.get("id")}
    links = (
        await session.scalars(
            select(GoogleEventLink).where(GoogleEventLink.calendar_id == calendar)
        )
    ).all()
    linked_gids = {link.google_event_id for link in links}

    # 1. pairs synced before
    for link in links:
        event = await session.get(Event, link.event_id) if link.event_id else None
        item: dict[str, Any] | None = by_gid.get(link.google_event_id)
        if item is None:  # outside the window, or deleted long ago: ask for it
            item = await api.get_event(calendar, link.google_event_id)
        yaver_changed = event is None or event_hash(event) != link.yaver_hash
        google_gone = _cancelled(item)
        google_changed = google_gone or (item is not None and _updated(item) != link.google_updated)
        if not yaver_changed and not google_changed:
            continue
        if yaver_changed and google_changed:
            winner = link.origin
            title = event.title if event else (item or {}).get("summary", "?")
            side = "Yaver'in" if winner == YAVER else "Google'ın"
            report.conflicts.append(f"{title}: {side} sürümü kaldı")
        else:
            winner = YAVER if yaver_changed else GOOGLE

        if winner == YAVER:
            if event is None:  # deleted in Yaver
                if not google_gone:
                    await api.delete_event(calendar, link.google_event_id)
                    report.deleted_google += 1
                await session.delete(link)
                continue
            if google_gone:  # the owner kept it: back in Google
                created = await api.insert_event(calendar, to_google(event, tz))
                link.google_event_id = str(created["id"])
                link.google_updated = _updated(created)
                report.pushed += 1
            else:
                patched = await api.patch_event(
                    calendar, link.google_event_id, to_google(event, tz)
                )
                link.google_updated = _updated(patched or {}) or link.google_updated
                report.updated_google += 1
            link.yaver_hash = event_hash(event)
            link.synced_at = now
        else:  # Google wins
            if google_gone:
                if event is not None:
                    await recorder.deleted(event)
                    report.deleted_yaver += 1
                await session.delete(link)
                continue
            assert item is not None
            if event is None:  # deleted in Yaver, but Google's (the owner's) changed
                event = Event(kind=EventKind.OTHER, title="", start_at=now)
                apply_google(event, item, tz)
                session.add(event)
                await recorder.created(event)
                link.event_id = event.id
                report.pulled += 1
            else:
                before = recorder.before_update(event)
                apply_google(event, item, tz)
                await recorder.updated(event, before)
                report.updated_yaver += 1
            link.yaver_hash = event_hash(event)
            link.google_updated = _updated(item)
            link.synced_at = now
    await session.flush()

    # 2. Yaver events Google has not seen (in the window, not made from Google)
    linked_events = set(
        (
            await session.scalars(
                select(GoogleEventLink.event_id).where(GoogleEventLink.event_id.is_not(None))
            )
        ).all()
    )
    fresh = (
        await session.scalars(
            select(Event)
            .where(Event.start_at >= window_start, Event.start_at < window_end)
            .order_by(Event.id)
        )
    ).all()
    # Yaver's own events already in Google whose link was lost (an undo brought the event
    # back): taken up again instead of a second copy
    marked = {
        str(i.get("extendedProperties", {}).get("private", {}).get(MARK)): gid
        for gid, i in by_gid.items()
        if gid not in linked_gids and not _cancelled(i)
    }
    for event in fresh:
        if event.id in linked_events:
            continue
        adopted = marked.get(str(event.id))
        if adopted is not None:
            done = await api.patch_event(calendar, adopted, to_google(event, tz))
            gid, updated = adopted, _updated(done or by_gid[adopted])
            report.updated_google += 1
        else:
            created = await api.insert_event(calendar, to_google(event, tz))
            gid, updated = str(created["id"]), _updated(created)
            report.pushed += 1
        session.add(
            GoogleEventLink(
                event_id=event.id,
                google_event_id=gid,
                calendar_id=calendar,
                origin=YAVER,
                yaver_hash=event_hash(event),
                google_updated=updated,
                synced_at=now,
            )
        )
        linked_gids.add(gid)
    await session.flush()

    # 3. Google events Yaver has not seen
    for gid, item in by_gid.items():
        if gid in linked_gids or _cancelled(item):
            continue
        private = item.get("extendedProperties", {}).get("private", {})
        if private.get(MARK):  # made by Yaver, its link lost (an undo): not a new one
            continue
        event = Event(kind=EventKind.OTHER, title="", start_at=now)
        apply_google(event, item, tz)
        session.add(event)
        await recorder.created(event)
        session.add(
            GoogleEventLink(
                event_id=event.id,
                google_event_id=gid,
                calendar_id=calendar,
                origin=GOOGLE,
                yaver_hash=event_hash(event),
                google_updated=_updated(item),
                synced_at=now,
            )
        )
        report.pulled += 1
    await session.flush()
