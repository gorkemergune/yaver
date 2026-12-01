"""NEXA's inbox: a push notification for every new application from nexacampus.tech.

The site's application form goes through Web3Forms to NEXA's Gmail with the subject
"<term> · <program> başvurusu — <Ad Soyad>" (the e-mail fallback: "<program> başvurusu",
from the applicant). Only the metadata is read (sender, subject, date; never the body) and
the subject is parsed here, in code. No model ever sees an application: the site's privacy
notice says the data reaches no one but NEXA, so the name goes into the push notification
and nowhere else - not the chat (its history goes to the model), not the notebook (only
counts), not the database (only the Gmail id, the program and the time, for six months).
"""

import datetime as dt
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from email.utils import parseaddr

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import CampusApplication, EmployeeNote
from app.integrations.google import auth
from app.integrations.google.api import GoogleApi, api_for
from app.office.notebook import write_note
from app.services.push import Notification, push_enabled, send_push

logger = logging.getLogger(__name__)

EMPLOYEE_ID = "campus"
RETENTION_DAYS = 183  # the site's privacy notice: "en fazla 6 ay saklanır"
FIRST_DAYS = 30  # the first look (nothing seen yet) goes this far back
SINCE_DAYS = 3  # later looks: a mail Gmail files late is still caught
MAX_MAILS = 50
NAME_CHARS = 80
PROGRAMS = {"fellow": "Fellowship", "stajyer": "Staj", "other": "Diğer"}
SKIP = "skip"  # a mail that matched the search but is no application (kept: not read again)
# Gmail search (spam and trash are left out by Gmail): the subject word, not our own mails
QUERY = "subject:başvurusu -from:me"
# the dash before the name: an em dash (the site), an en dash or a hyphen
_SUBJECT = re.compile(
    r"(?:^|·\s*)(?P<program>[^·\u2014]*?)\s*başvurusu\b\s*(?:[\u2014\u2013-]+\s*(?P<name>.+))?$",
    re.I,
)
_REPLY = re.compile(r"^\s*(?:re|fwd?|ynt|ilt)\s*:", re.I)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass(frozen=True, slots=True)
class Applicant:
    gmail_id: str
    program: str  # fellow | stajyer | other
    name: str
    at: dt.datetime

    @property
    def line(self) -> str:
        return f"{self.name} · {PROGRAMS[self.program]}"


def parse(subject: str, sender: str) -> tuple[str, str] | None:
    """(program, name) of an application mail; None for anything else (a reply, another
    subject). The name: after the dash, else the sender's display name, else the address."""
    if not subject or _REPLY.match(subject):
        return None
    match = _SUBJECT.search(subject.strip())
    if match is None:
        return None
    label = match.group("program").lower()
    program = "fellow" if "fellow" in label else "stajyer" if "staj" in label else "other"
    display, address = parseaddr(sender)
    name = (match.group("name") or display or address or "").strip()
    name = _CONTROL.sub(" ", name).strip()[:NAME_CHARS]
    return program, name or "(isimsiz)"


@dataclass(slots=True)
class InboxReport:
    connected: bool
    note: str = ""  # why nothing was checked (not connected), Turkish
    new: list[Applicant] = field(default_factory=list)
    first: bool = False  # the first look: a summary without names, not one push per person
    total: Counter[str] = field(default_factory=Counter)  # last FIRST_DAYS days, by program
    error: str | None = None
    notification: Notification | None = None


def _counts(counter: Counter[str]) -> str:
    return ", ".join(f"{counter[p]} {label}" for p, label in PROGRAMS.items() if counter[p])


def notification_for(report: InboxReport) -> Notification | None:
    """One notification per check: the names (the only place they go) or, on the first
    look, how many there are."""
    if not report.new:
        return None
    first_id = report.new[0].gmail_id
    if report.first:
        found = Counter(a.program for a in report.new)
        return Notification(
            title="NEXA kutusu bağlandı 📨",
            body=f"Son {FIRST_DAYS} günde {len(report.new)} başvuru ({_counts(found)}). "
            "Yenileri isimleriyle bildirilecek.",
            url="/#/office",
            tag=f"campus:{first_id}",
        )
    title = "Yeni başvuru 📨" if len(report.new) == 1 else f"{len(report.new)} yeni başvuru 📨"
    body = " | ".join(a.line for a in report.new)
    found = Counter(a.program for a in report.new)
    return Notification(
        title=title,
        body=body[:180],
        url="/#/office",
        tag=f"campus:{first_id}",
        # Telegram keeps messages on its servers: the program, never the name
        telegram=f"**{title}**\n{_counts(found)} (ad NEXA kutusunda)",
    )


def notebook_line(report: InboxReport) -> str | None:
    """The notebook's line: counts only, never a name."""
    if not report.new:
        return None
    found = Counter(a.program for a in report.new)
    head = (
        f"NEXA kutusu bağlandı: son {FIRST_DAYS} günde {len(report.new)} başvuru"
        if report.first
        else f"📨 {len(report.new)} yeni başvuru"
    )
    total = sum(report.total.values())
    return f"{head} ({_counts(found)}). Son {FIRST_DAYS} günde toplam {total} başvuru."


async def application_counts(
    session: AsyncSession, since: dt.datetime, until: dt.datetime | None = None
) -> Counter[str]:
    query = select(CampusApplication.program, func.count()).where(
        CampusApplication.received_at >= since, CampusApplication.program != SKIP
    )
    if until is not None:
        query = query.where(CampusApplication.received_at < until)
    rows = await session.execute(query.group_by(CampusApplication.program))
    return Counter({program: int(n) for program, n in rows.all()})


async def check_inbox(
    session: AsyncSession, settings: Settings, now: dt.datetime, api: GoogleApi | None = None
) -> InboxReport:
    """New applications since the last look, stored (id, program, time). The caller commits,
    then sends `report.notification`."""
    state = await auth.status(session, settings, auth.NEXA)
    if not state.connected:
        return InboxReport(False, note=state.note)
    await session.execute(
        delete(CampusApplication).where(
            CampusApplication.received_at < now - dt.timedelta(days=RETENTION_DAYS)
        )
    )
    first = await session.scalar(select(CampusApplication.id).limit(1)) is None
    days = FIRST_DAYS if first else SINCE_DAYS
    report = InboxReport(True, first=first)
    gmail = api or api_for(session, settings, now, auth.NEXA)
    try:
        ids = await gmail.mail_ids(f"{QUERY} newer_than:{days}d", MAX_MAILS)
        known = set(
            (
                await session.scalars(
                    select(CampusApplication.gmail_id).where(CampusApplication.gmail_id.in_(ids))
                )
            ).all()
        )
        for gmail_id in ids:
            if gmail_id in known:
                continue
            meta = await gmail.mail_meta(gmail_id)
            if meta is None:
                continue
            parsed = parse(meta["subject"], meta["from"])
            program = parsed[0] if parsed else SKIP
            session.add(
                CampusApplication(gmail_id=gmail_id, program=program, received_at=meta["at"])
            )
            if parsed:
                report.new.append(Applicant(gmail_id, parsed[0], parsed[1], meta["at"]))
    except auth.GoogleError as exc:
        logger.warning("NEXA inbox not checked: %s", exc)
        report.error = str(exc)
    finally:
        if api is None:  # made here: closed here
            await gmail.__aexit__()
    await session.flush()
    report.new.sort(key=lambda a: a.at)
    report.total = await application_counts(session, now - dt.timedelta(days=FIRST_DAYS))
    report.notification = notification_for(report)
    if report.new:
        logger.info("NEXA inbox: %d new application(s)", len(report.new))  # never a name
    return report


async def record(
    session: AsyncSession, settings: Settings, report: InboxReport, now: dt.datetime
) -> EmployeeNote | None:
    """The notebook line (counts) and the time the notification went out."""
    line = notebook_line(report)
    if line is None:
        return None
    if not push_enabled(settings):
        line += " (Bildirim kapalı: VAPID anahtarları yok, isimler için NEXA kutusuna bak.)"
    note = await write_note(session, EMPLOYEE_ID, line, now, settings.tz, source="shift")
    ids = [a.gmail_id for a in report.new]
    rows = await session.scalars(
        select(CampusApplication).where(CampusApplication.gmail_id.in_(ids))
    )
    for row in rows.all():
        row.notified_at = now
    await session.flush()
    return note


async def run_inbox(
    session: AsyncSession, settings: Settings, now: dt.datetime, api: GoogleApi | None = None
) -> tuple[InboxReport, EmployeeNote | None]:
    """One look: stored and committed first, then the push (a failed push changes nothing
    and is not retried: the notebook still has the count)."""
    report = await check_inbox(session, settings, now, api)
    note = await record(session, settings, report, now)
    await session.commit()
    if report.notification is not None:
        try:
            await send_push(session, settings, report.notification, now)
            await session.commit()
        except Exception:
            logger.exception("Web Push for the NEXA inbox failed")
            await session.rollback()
    return report, note
