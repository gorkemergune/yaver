"""Shift jobs (mesai, docs/OFFICE.md): scheduled work of one employee, given in agents.yaml
(`shift_jobs`). Each run shows the employee working (office.shifts.run_shift: daily budget,
working -> break) and ends with a line in its notebook. No LLM: the notes are built by code
from the database or a web search, so they are free and never made up.

Job keys are "shift:<employee id>:<kind>" (job_runs keeps each to once a day).
"""

import datetime as dt
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.intent_map import followup_owner
from app.agent.team import SHIFT_JOB_KINDS, ShiftJobConfig, TeamConfig, load_team_config
from app.campus import site as campus_site
from app.config import Settings, get_settings
from app.content import calendar
from app.core.localtime import local_datetime
from app.core.time_resolver import MONTH_NAMES_TR, WEEKDAY_NAMES_TR
from app.db.models import Conversation, CourseSource, Event, Followup, JobRun, Message
from app.db.models.enums import ConversationMode, EventKind, FollowupStatus, MessageRole
from app.db.session import get_sessionmaker
from app.integrations import github as gh
from app.integrations import web_search as websearch
from app.integrations.google.mail import followup_replies
from app.integrations.meta_ads import NO_CREDENTIALS, NOT_BUILT, ads_status
from app.llm.router import get_router
from app.materials import sources as course_sources
from app.office.notebook import note_event, record_shift, write_note
from app.office.shifts import OverBudgetError, run_shift
from app.office.state import Office
from app.services.push import Notification, preview, send_push
from app.startup import repo as startup_repo

logger = logging.getLogger(__name__)
PREFIX = "shift:"
HORIZON_DAYS = 7
SOCIAL_WORDS = ("doğum gün", "dogum gun", "parti", "buluş", "bulus", "kutlama", "düğün", "nişan")
DEFAULT_TITLES = {
    "web_scan": "Web taraması yapıyor",
    "ads_report": "Reklam metriklerine bakıyor",
    "social_reminders": "Hatırlatmaları topluyor",
    "followup_watch": "Bekleyen dönüşlere bakıyor",
    "deadline_watch": "Yaklaşan teslimlere bakıyor",
    "github_watch": "Startup deposuna bakıyor",
    "content_calendar": "İçerik takvimi hazırlıyor",
    "source_watch": "Ders notlarına bakıyor",
    "site_watch": "Kampüs sitesine bakıyor",
}
# Status notes (no data source yet) are written once a day, not on every run.
STATUS_NOTES = frozenset({websearch.PENDING_NOTE, NO_CREDENTIALS, NOT_BUILT, gh.PENDING_NOTE})


@dataclass(frozen=True, slots=True)
class ShiftPlan:
    key: str
    employee_id: str
    job: ShiftJobConfig

    @property
    def title(self) -> str:
        return self.job.title or DEFAULT_TITLES[self.job.job]


def shift_plans(config: TeamConfig) -> list[ShiftPlan]:
    plans: list[ShiftPlan] = []
    for member in (config.coordinator, *config.agents):
        seen: dict[str, int] = {}
        for job in member.shift_jobs:
            n = seen[job.job] = seen.get(job.job, 0) + 1
            key = f"{PREFIX}{member.id}:{job.job}" + (f":{n}" if n > 1 else "")
            plans.append(ShiftPlan(key[:50], member.id, job))
    return plans


@dataclass(frozen=True, slots=True)
class ShiftContext:
    session: AsyncSession
    now: dt.datetime
    tz: dt.tzinfo
    job: ShiftJobConfig
    settings: Settings
    search: websearch.WebSearch | None
    employee_id: str = ""
    github: gh.GitHub | None = None
    llm: Any = None  # content_calendar, source_watch: the router (the others use no model)
    # chat messages to push once the job is committed (a failed push never undoes it)
    pushes: list[Notification] = field(default_factory=list)

    @property
    def today(self) -> dt.date:
        return self.now.astimezone(self.tz).date()

    def metered_search(self, purpose: str) -> websearch.Metered | None:
        """The provider behind the daily limit (WEB_SEARCH_DAILY_LIMIT), calls recorded."""
        if self.search is None:
            return None
        return websearch.metered(
            self.session,
            agent_id=self.employee_id,
            purpose=purpose,
            now=self.now,
            tz=self.settings.tz,
            settings=self.settings,
            provider=self.search,
        )


def _day(local: dt.datetime) -> str:
    return f"{local.day} {MONTH_NAMES_TR[local.month - 1]} {WEEKDAY_NAMES_TR[local.weekday()]}"


async def _upcoming(ctx: ShiftContext) -> list[Event]:
    start = local_datetime(ctx.today, dt.time(), ctx.tz)
    end = start + dt.timedelta(days=HORIZON_DAYS + 1)
    rows = await ctx.session.scalars(
        select(Event).where(Event.start_at >= start, Event.start_at < end).order_by(Event.start_at)
    )
    return list(rows.all())


async def web_scan(ctx: ShiftContext) -> str | None:
    """Each topic's top results with their source: 'title (site) <url>'."""
    if ctx.search is None:
        return websearch.PENDING_NOTE
    search = ctx.metered_search("web_scan")
    assert search is not None
    lines = []
    for topic in ctx.job.topics:
        try:
            results = await search.search(topic, 3)
        except websearch.SearchLimitError as exc:
            lines.append(f"{topic}: {exc}")
            break
        except websearch.SearchError as exc:
            logger.warning("web_scan %r failed: %s", topic, exc)
            lines.append(f"{topic}: arama başarısız")
            continue
        found = "; ".join(f"{r.title} ({r.site}) <{r.url}>" for r in results) or "yeni bir şey yok"
        lines.append(f"{topic}: {found}")
    return "Tarama · " + " | ".join(lines) if lines else None


async def ads_report(ctx: ShiftContext) -> str | None:
    return ads_status(ctx.settings).note


async def github_watch(ctx: ShiftContext) -> str | None:
    client = ctx.github or gh.get_github(ctx.settings)
    if client is None:
        return gh.pending_note(ctx.settings)  # names what is missing
    try:
        return await startup_repo.morning(
            ctx.session, client, ctx.employee_id, ctx.now, ctx.settings.tz
        )
    except gh.GitHubError as exc:
        logger.warning("github_watch: %s", exc)
        return f"GitHub deposuna bakılamadı: {exc}"
    finally:
        if ctx.github is None:  # made here: closed here
            await client.aclose()


async def content_calendar(ctx: ShiftContext) -> str | None:
    llm = ctx.llm if ctx.llm is not None else get_router()
    result = await calendar.draft_calendar(
        ctx.session,
        llm,
        employee_id=ctx.employee_id,
        topics=ctx.job.topics,
        now=ctx.now,
        tz=ctx.settings.tz,
        search=ctx.metered_search("content_calendar"),
    )
    return (
        result.text if result is not None else "İçerik takvimi bu hafta çıkarılamadı (model yok)."
    )


async def social_reminders(ctx: ShiftContext) -> str | None:
    social = [
        e
        for e in await _upcoming(ctx)
        if any(w in f"{e.title} {e.notes or ''}".lower() for w in SOCIAL_WORDS)
    ]
    if not social:
        return None
    items = [f"{e.title} ({_day(e.start_at.astimezone(ctx.tz))})" for e in social]
    return f"Önümüzdeki {HORIZON_DAYS} gün: " + "; ".join(items)


async def followup_watch(ctx: ShiftContext) -> str | None:
    waiting = (
        await ctx.session.scalars(
            select(Followup).where(Followup.status == FollowupStatus.WAITING).order_by(Followup.id)
        )
    ).all()
    # only this employee's own (Mentor: the applications it was given, not the hackathon)
    mine = [f for f in waiting if followup_owner(f.owner_id) == ctx.employee_id]
    if not mine:
        return None
    # Gmail: a reply from the contact is noted here; the chat tells it at FOLLOWUP_TIME
    # (the follow-ups message marks it told)
    mail = await followup_replies(ctx.session, ctx.settings, mine, ctx.now)
    items = []
    for f in mine:
        days = (ctx.now - f.created_at).days
        item = f"{f.title} ({days} gündür)" if days >= 1 else f.title
        if mail.get(f.id):
            reply = mail[f.id][0]
            item += f" · 📬 {reply.sender} yanıt verdi ({_day(reply.at.astimezone(ctx.tz))})"
        items.append(item)
    return "Dönüş bekleniyor: " + ", ".join(items)


async def deadline_watch(ctx: ShiftContext) -> str | None:
    due = [
        e
        for e in await _upcoming(ctx)
        if e.kind in (EventKind.DEADLINE, EventKind.HACKATHON) or "teslim" in e.title.lower()
    ]
    if not due:
        return None
    items = [f"{e.title} ({_day(e.start_at.astimezone(ctx.tz))})" for e in due]
    return "Yaklaşan teslimler: " + "; ".join(items)


async def _tell_user(ctx: ShiftContext, text: str, kind: str) -> None:
    """A short message from the employee into the latest main chat (a new one if none)."""
    conversation = await ctx.session.scalar(
        select(Conversation)
        .where(Conversation.mode == ConversationMode.CHAT, Conversation.employee_id.is_(None))
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .limit(1)
    )
    if conversation is None:
        conversation = Conversation(title="Yaver")
        ctx.session.add(conversation)
        await ctx.session.flush()
    ctx.session.add(
        Message(
            conversation_id=conversation.id,
            role=MessageRole.ASSISTANT,
            agent_id=ctx.employee_id,
            content=text,
            kind=kind,
        )
    )
    conversation.updated_at = ctx.now
    conversation.pending_action = None  # a newer message: an older question is not answered next
    ctx.pushes.append(
        Notification(
            title="Ders notları 📒",
            body=preview(text),
            tag=kind,
            telegram=f"**Ders notları 📒**\n{text}",
        )
    )


async def source_watch(ctx: ShiftContext) -> str | None:
    """Scholar: the courses' shared notes (app.materials.sources). An unchanged source is one
    download; a new / changed tab is read by the model (the job's only cost) and told to the
    user in the chat ("CSE 221'e yeni not: Map")."""
    rows = (await ctx.session.scalars(select(CourseSource).order_by(CourseSource.id))).all()
    if not rows:
        return None
    llm = ctx.llm if ctx.llm is not None else get_router()
    lines: list[str] = []
    news: list[str] = []
    for source in rows:
        first = source.checked_at is None
        result = await course_sources.check_source(
            ctx.session, llm, source, ctx.now, agent_id=ctx.employee_id
        )
        if result.error:
            lines.append(f"{source.title} okunamadı: {result.error}")
            continue
        text = result.message(first)
        if text:
            lines.append(text)
            news.append(text)
        if result.removed:
            lines.append(f"{source.title}: kaldırılan sekme {', '.join(result.removed)}")
    if news:
        await _tell_user(ctx, " ".join(news), "source_watch")
    return " | ".join(lines) or None


async def site_watch(ctx: ShiftContext) -> str | None:
    """Campus: the website, its repository, the application dates (-> calendar), counts."""
    return await campus_site.morning(
        ctx.session, ctx.settings, ctx.employee_id, ctx.now, github=ctx.github
    )


JOBS: dict[str, Callable[[ShiftContext], Awaitable[str | None]]] = {
    "web_scan": web_scan,
    "ads_report": ads_report,
    "social_reminders": social_reminders,
    "followup_watch": followup_watch,
    "deadline_watch": deadline_watch,
    "github_watch": github_watch,
    "content_calendar": content_calendar,
    "source_watch": source_watch,
    "site_watch": site_watch,
}
assert set(JOBS) == set(SHIFT_JOB_KINDS), "every kind agents.yaml accepts has a job"


async def run_shift_job(
    key: str,
    *,
    now: dt.datetime | None = None,
    settings: Settings | None = None,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    config: TeamConfig | None = None,
    office: Office | None = None,
    web: websearch.WebSearch | bool | None = True,
    force: bool = False,
    repo: gh.GitHub | None = None,
    llm: Any = None,
) -> str | None:
    """The note written, or None (unknown key, already ran today, nothing to say, over
    budget - not recorded then, so it can run once the budget allows). `force`: run again
    today, whatever the budget (the "run now" endpoint). `web`: True = from settings."""
    settings = settings or get_settings()
    config = config or load_team_config()
    plan = next((p for p in shift_plans(config) if p.key == key), None)
    if plan is None:
        logger.warning("Unknown shift job %s (removed from agents.yaml?)", key)
        return None
    now = now or dt.datetime.now(dt.UTC)
    today = now.astimezone(settings.tz).date()
    sessionmaker = sessionmaker or get_sessionmaker()
    provider = websearch.get_web_search() if web is True else (web or None)

    async with sessionmaker() as session:
        done = await session.scalar(
            select(JobRun.id).where(JobRun.job_id == plan.key, JobRun.run_on == today)
        )
        if done is not None and not force:
            return None
        ctx = ShiftContext(
            session, now, settings.tz, plan.job, settings, provider, plan.employee_id, repo, llm
        )

        async def work() -> str | None:
            return await JOBS[plan.job.job](ctx)

        try:
            text = await run_shift(
                office, plan.employee_id, plan.title, work, check_budget=not force
            )
        except OverBudgetError:
            return None
        note = None
        if text:
            note = await write_note(
                session,
                plan.employee_id,
                text,
                now,
                settings.tz,
                source="shift",
                once_a_day=text in STATUS_NOTES,
            )
        finished = max(now, dt.datetime.now(dt.UTC)) if office is not None else now
        await record_shift(session, plan.employee_id, plan.title, text, now, finished)
        if done is None:
            session.add(JobRun(job_id=plan.key, run_on=today, status="sent" if text else "skipped"))
        try:
            await session.commit()
        except IntegrityError:  # another process ran it first
            await session.rollback()
            return None
        for notification in ctx.pushes:  # committed: a failed push changes nothing
            try:
                await send_push(session, settings, notification, now)
            except Exception:
                logger.exception("Web Push for %s failed", plan.key)
                await session.rollback()
    if note is not None and office is not None:
        office.publish_notes([note_event(note)])
    logger.info("Shift job %s: %s", plan.key, text or "nothing to note")
    return text


def is_shift(job_id: str) -> bool:
    return job_id.startswith(PREFIX)
