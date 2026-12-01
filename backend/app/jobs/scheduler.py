"""APScheduler with its jobs in PostgreSQL: briefing, evening check-in, follow-ups.

- Cron triggers in APP_TIMEZONE at BRIEFING_TIME / CHECKIN_TIME / FOLLOWUP_TIME.
- misfire_grace_time: a run missed while the computer slept still happens on wake-up,
  within the job's window; coalesce: several missed runs become one.
- Startup catch-up: when the API starts after today's time but inside the window (the
  computer was off at 08:00), the job runs now. job_runs keeps it to once a day.
"""

import datetime as dt
import logging
from dataclasses import dataclass

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import make_url

from app.agent.team import TeamConfig, load_team_config
from app.config import Settings, get_settings
from app.core.localtime import local_datetime
from app.jobs import health, meeting_prep
from app.jobs.runner import JOB_IDS, JobId, parse_hhmm, run_job
from app.office.shift_jobs import is_shift, run_shift_job, shift_plans
from app.office.state import get_office

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Plan:
    job_id: str  # a JobId, or "shift:<employee>:<kind>" (app.office.shift_jobs)
    at: dt.time
    window: dt.timedelta  # how late it may still run (misfire / catch-up)
    weekday: int | None = None  # only on this day (0 = Monday); None = every day


SHIFT_WINDOW = dt.timedelta(hours=4)


def plans(settings: Settings, team: TeamConfig | None = None) -> list[Plan]:
    """The scheduled jobs; with `team`, also every employee's shift jobs."""
    shifts = [
        Plan(p.key, parse_hhmm(p.job.at), SHIFT_WINDOW, weekday=p.job.weekday)
        for p in (shift_plans(team) if team is not None else [])
    ]
    return _core_plans(settings) + shifts


def _core_plans(settings: Settings) -> list[Plan]:
    checkin = parse_hhmm(settings.checkin_time)
    until_midnight = dt.timedelta(hours=23 - checkin.hour, minutes=59 - checkin.minute)
    day_report = parse_hhmm(settings.day_report_time)
    day_report_window = dt.timedelta(hours=23 - day_report.hour, minutes=59 - day_report.minute)
    weekly = parse_hhmm(settings.weekly_plan_time)
    weekly_window = min(
        dt.timedelta(hours=3), dt.timedelta(hours=23 - weekly.hour, minutes=59 - weekly.minute)
    )
    return [
        Plan("weekly_plan", weekly, weekly_window, weekday=6),
        Plan("briefing", parse_hhmm(settings.briefing_time), dt.timedelta(hours=8)),
        Plan("checkin", checkin, min(dt.timedelta(hours=3), until_midnight)),
        Plan("followups", parse_hhmm(settings.followup_time), dt.timedelta(hours=8)),
        Plan("exam_prep", parse_hhmm(settings.exam_prep_time), dt.timedelta(hours=4)),
        Plan("day_report", day_report, min(dt.timedelta(hours=3), day_report_window)),
        Plan(health.JOB_ID, parse_hhmm(settings.health_check_time), dt.timedelta(hours=5)),
    ]


async def run_scheduled(job_id: str) -> None:
    """Entry point stored in the job store (importable, arguments are plain strings)."""
    try:
        if is_shift(job_id):
            await run_shift_job(job_id, office=get_office())
        elif job_id == MEETING_PREP:
            await meeting_prep.run_meeting_prep()
        elif job_id == GOOGLE_SYNC:
            await run_google_sync()
        elif job_id == CAMPUS_INBOX:
            await run_campus_inbox()
        elif job_id == health.JOB_ID:
            await health.run_health()
        elif job_id in JOB_IDS:
            known: JobId = job_id  # narrowed by the `in JOB_IDS` check
            await run_job(known, office=get_office())
        else:  # a job removed from the code, still in the job store
            logger.warning("Unknown scheduled job %s", job_id)
    except Exception:  # a failing job must not stop the scheduler
        logger.exception("Scheduled job %s failed", job_id)


MEETING_PREP = "meeting_prep"  # Venture, an hour before a startup meeting (every few minutes)
GOOGLE_SYNC = (
    "google_sync"  # the calendar both ways (every GOOGLE_SYNC_MINUTES; idle if not connected)
)


# NEXA's inbox: a push for each new nexacampus.tech application (every CAMPUS_INBOX_MINUTES;
# idle until scripts/google-login.ps1 -Account nexa)
CAMPUS_INBOX = "campus_inbox"


async def run_campus_inbox() -> None:
    from app.campus.inbox import run_inbox
    from app.db.session import get_sessionmaker
    from app.office.notebook import note_event

    settings = get_settings()
    async with get_sessionmaker()() as session:
        _, note = await run_inbox(session, settings, dt.datetime.now(dt.UTC))
    if note is not None:
        get_office().publish_notes([note_event(note)])


async def run_google_sync() -> None:
    from app.db.session import get_sessionmaker
    from app.integrations.google.calendar import sync_calendar

    settings = get_settings()
    async with get_sessionmaker()() as session:
        await sync_calendar(session, settings, dt.datetime.now(dt.UTC))
        await session.commit()


def jobstore_url(settings: Settings) -> str:
    """The job store is synchronous: same database, psycopg driver."""
    url = make_url(settings.database_url).set(drivername="postgresql+psycopg")
    return url.render_as_string(hide_password=False)


def start_scheduler(settings: Settings | None = None) -> AsyncIOScheduler:
    settings = settings or get_settings()
    scheduler = AsyncIOScheduler(
        jobstores={"default": SQLAlchemyJobStore(url=jobstore_url(settings))},
        timezone=settings.tz,
        job_defaults={"coalesce": True, "max_instances": 1},
    )
    team = load_team_config()
    for plan in plans(settings, team):
        scheduler.add_job(
            run_scheduled,
            CronTrigger(
                day_of_week="*" if plan.weekday is None else str(plan.weekday),
                hour=plan.at.hour,
                minute=plan.at.minute,
                timezone=settings.tz,
            ),
            args=[plan.job_id],
            id=plan.job_id,
            name=plan.job_id,
            replace_existing=True,  # times changed in .env take effect on restart
            misfire_grace_time=int(plan.window.total_seconds()),
        )
    scheduler.add_job(
        run_scheduled,
        IntervalTrigger(minutes=meeting_prep.CHECK_MINUTES, timezone=settings.tz),
        args=[MEETING_PREP],
        id=MEETING_PREP,
        name=MEETING_PREP,
        replace_existing=True,
        misfire_grace_time=meeting_prep.CHECK_MINUTES * 60,
    )
    sync_minutes = max(2, settings.google_sync_minutes)
    scheduler.add_job(
        run_scheduled,
        IntervalTrigger(minutes=sync_minutes, timezone=settings.tz),
        args=[GOOGLE_SYNC],
        id=GOOGLE_SYNC,
        name=GOOGLE_SYNC,
        replace_existing=True,
        misfire_grace_time=sync_minutes * 60,
    )
    inbox_minutes = max(2, settings.campus_inbox_minutes)
    scheduler.add_job(
        run_scheduled,
        IntervalTrigger(minutes=inbox_minutes, timezone=settings.tz),
        args=[CAMPUS_INBOX],
        id=CAMPUS_INBOX,
        name=CAMPUS_INBOX,
        replace_existing=True,
        misfire_grace_time=inbox_minutes * 60,
    )
    scheduler.start()
    logger.info(
        "Scheduler started: %s",
        ", ".join(f"{p.job_id} {p.at:%H:%M}" for p in plans(settings, team)),
    )
    return scheduler


def due_now(settings: Settings, now: dt.datetime, team: TeamConfig | None = None) -> list[str]:
    """Jobs whose time today has passed but whose window is still open."""
    local = now.astimezone(settings.tz)
    due = []
    for plan in plans(settings, team):
        if plan.weekday is not None and local.weekday() != plan.weekday:
            continue
        start = local_datetime(local.date(), plan.at, settings.tz)
        if start <= local <= start + plan.window:
            due.append(plan.job_id)
    return due


async def catch_up(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    for job_id in due_now(settings, dt.datetime.now(dt.UTC), load_team_config()):
        await run_scheduled(job_id)
