"""Has the one a follow-up waits for answered? Gmail, read only, for follow-ups with a
`contact` (an address, a domain or a name). Only metadata is read: sender, subject, date
and Google's short snippet (cut to SNIPPET_CHARS); the body never leaves Gmail. Nothing of
a mail is logged - only how many follow-ups were checked and how many replies were found.
"""

import datetime as dt
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from email.utils import parseaddr
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.time_resolver import MONTH_NAMES_TR
from app.db.models import Followup
from app.integrations.google import auth
from app.integrations.google.api import GoogleApi, api_for

logger = logging.getLogger(__name__)
SNIPPET_CHARS = 160
PER_FOLLOWUP = 3
_UNSAFE = re.compile(r"[\"(){}\[\]]")


@dataclass(frozen=True, slots=True)
class Reply:
    message_id: str
    sender: str  # display name, else the address
    subject: str
    at: dt.datetime
    snippet: str

    def line(self, tz: ZoneInfo) -> str:
        local = self.at.astimezone(tz)
        day = f"{local.day} {MONTH_NAMES_TR[local.month - 1]} {local:%H:%M}"
        subject = f'"{self.subject}"' if self.subject else "(konusuz)"
        return f"{self.sender}, {day}: {subject} - {self.snippet}"

    def as_dict(self, tz: ZoneInfo) -> dict[str, str]:
        return {
            "from": self.sender,
            "subject": self.subject,
            "date": self.at.astimezone(tz).strftime("%Y-%m-%d %H:%M"),
            "snippet": self.snippet,
        }


def gmail_query(contact: str, since: dt.datetime) -> str:
    """'from:(iceberg.com) after:1764100000 -in:sent -in:chats'"""
    who = _UNSAFE.sub(" ", contact).strip()
    return f"from:({who}) after:{int(since.timestamp())} -in:sent -in:chats"


def _reply(meta: dict[str, object]) -> Reply:
    name, address = parseaddr(str(meta.get("from", "")))
    snippet = " ".join(str(meta.get("snippet", "")).split())
    if len(snippet) > SNIPPET_CHARS:
        snippet = snippet[: SNIPPET_CHARS - 1].rstrip() + "…"
    at = meta.get("at")
    return Reply(
        message_id=str(meta.get("id", "")),
        sender=name or address or "?",
        subject=" ".join(str(meta.get("subject", "")).split())[:150],
        at=at if isinstance(at, dt.datetime) else dt.datetime.now(dt.UTC),
        snippet=snippet,
    )


async def replies_from(
    api: GoogleApi, contact: str, since: dt.datetime, limit: int = PER_FOLLOWUP
) -> list[Reply]:
    """Newest first: mails from `contact` after `since`."""
    ids = await api.mail_ids(gmail_query(contact, since), limit)
    replies = []
    for message_id in ids:
        meta = await api.mail_meta(message_id)
        if meta is not None:
            replies.append(_reply(meta))
    replies.sort(key=lambda r: r.at, reverse=True)
    return replies


async def followup_replies(
    session: AsyncSession,
    settings: Settings,
    followups: Sequence[Followup],
    now: dt.datetime,
    *,
    new_only: bool = True,
    api: GoogleApi | None = None,
) -> dict[int, list[Reply]]:
    """{followup id: replies} for the follow-ups with a contact; `new_only` drops what was
    told before (up to `mail_seen_id`). Empty when Google is not connected."""
    checked = [f for f in followups if f.contact and f.contact.strip()]
    if not checked:
        return {}
    if not (await auth.status(session, settings)).connected:
        return {}
    found: dict[int, list[Reply]] = {}
    own = api is None
    client = api or api_for(session, settings, now)
    try:
        for followup in checked:
            assert followup.contact is not None
            replies = await replies_from(client, followup.contact, followup.created_at)
            if new_only and followup.mail_seen_id:
                seen = [r.message_id for r in replies]
                if followup.mail_seen_id in seen:
                    replies = replies[: seen.index(followup.mail_seen_id)]
            if replies:
                found[followup.id] = replies
    except auth.GoogleError as exc:
        logger.warning("Gmail check stopped: %s", exc)  # the status text, never mail data
    finally:
        if own:
            await client.__aexit__()
    logger.info("Gmail: %d follow-ups checked, %d with a reply", len(checked), len(found))
    return found


def mark_told(followup: Followup, replies: Sequence[Reply]) -> None:
    """The chat told these: not again tomorrow."""
    if replies:
        followup.mail_seen_id = replies[0].message_id
