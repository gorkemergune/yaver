"""What Yaver says on its own: the morning briefing, the evening check-in, follow-up
questions. Built from the plan with templates (no LLM call: free, instant, works offline
and is never rate-limited). Each section speaks for the yaver of its area."""

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.intent_map import followup_owner
from app.agent.team import Team
from app.core.localtime import local_datetime
from app.core.time_resolver import MONTH_NAMES_TR, WEEKDAY_NAMES_TR
from app.db.models import Course, Event, Followup
from app.db.models.enums import EventKind, FollowupStatus, TaskStatus
from app.integrations.google.mail import Reply
from app.services.attendance import course_summary
from app.services.schedule import DayPlan, PlanItem, get_day_plan
from app.services.screen_time import checkin_line, day_summary

# Which yaver speaks for which kind of item (ids of the default / example team).
ACADEMIC_KINDS = frozenset({"class", "lab", "exam", "quiz", "makeup"})
SPORT_KINDS = frozenset({"sport"})
EXAM_KINDS = frozenset({EventKind.EXAM, EventKind.QUIZ})
EXAM_HORIZON_DAYS = 14
FOLLOWUP_TOPICS = {"career": "Başvurular", "startup": "Startup"}  # else "Takip"
ABSENCE_WARNING_HOURS = 2  # "limitine 2 saat kaldı"
# standup lines that say nothing (app.office.rituals QUIET / OVER_BUDGET)
QUIET_STANDUP = frozenset(
    {
        "Yeni bir şey yok; bugün planlı bir işim de yok.",
        "Günlük bütçem doldu; bugün mesai işi yapmıyorum.",
    }
)


def day_name(day: dt.date) -> str:
    return f"{day.day} {MONTH_NAMES_TR[day.month - 1]} {WEEKDAY_NAMES_TR[day.weekday()]}"


def _time(item: PlanItem) -> str:
    if item.all_day:
        return "tüm gün"
    end = f"-{item.end:%H:%M}" if item.end else ""
    return f"{item.start:%H:%M}{end}"


def _item(item: PlanItem) -> str:
    place = f" ({item.location})" if item.location else ""
    return f"{_time(item)} {item.title}{place}"


@dataclass(slots=True)
class Voice:
    """Section labels: the yaver's name ("Friday · Dersler") or none (single voice)."""

    team: Team
    sections: bool

    def label(self, agent_id: str, topic: str) -> str:
        member = self.team.get(agent_id)
        if self.sections and member is not None:
            return f"**{member.name}** · {topic}"
        return f"**{topic}**"


def _split(plan: DayPlan) -> tuple[list[PlanItem], list[PlanItem], list[PlanItem]]:
    classes = [i for i in plan.items if i.kind in ACADEMIC_KINDS]
    sport = [i for i in plan.items if i.kind in SPORT_KINDS]
    agenda = [i for i in plan.items if i.kind not in ACADEMIC_KINDS | SPORT_KINDS]
    return classes, agenda, sport


MAX_BRIEFING_LINES = 12  # the greeting included; what does not fit is counted in one line
PROJECT_DAYS = 7  # "bu hafta teslimi olanlar"
STANDUP_LINES = 3  # employees with something to say; the quiet ones are left out
REPO_CHARS = 160


@dataclass(frozen=True, slots=True)
class Line:
    priority: int  # lower = more important = higher in the message
    text: str


# priorities (the order of the message)
ALERT, URGENT, CLASSES, AGENDA, DUE_SOON, EXAMS, PROJECTS = 0, 1, 2, 3, 4, 5, 6
FOLLOWUPS, SPORT, TASKS, REPO, QUIET_PROJECTS, CANCELLED, ABSENCE, STANDUP = range(7, 15)


async def build_briefing(
    session: AsyncSession,
    today: dt.date,
    tz: ZoneInfo,
    voice: Voice,
    user_name: str,
    unanswered_checkin: bool = False,
    *,
    now: dt.datetime | None = None,
    alerts: Sequence[str] = (),
    standup: Sequence[tuple[str, str]] = (),
) -> str:
    """One message, at most MAX_BRIEFING_LINES lines, the most important first: red alerts
    (live health), exams today / tomorrow, today's classes and agenda, project deliverables
    this week, other exams, open follow-ups, sport, tasks, Venture's repo note, quiet
    projects, the standup of employees with news. What does not fit is counted."""
    now = now or local_datetime(today, dt.time(9), tz)
    plan = await get_day_plan(session, today, tz)
    classes, agenda, sport = _split(plan)
    items: list[Line] = [Line(ALERT, f"🔴 {alert}") for alert in alerts]
    if plan.holidays:
        items.append(Line(CLASSES, f"Tatil: {', '.join(plan.holidays)} 🎉"))
    if classes:
        items.append(
            Line(
                CLASSES,
                f"{voice.label('academic', 'Dersler')}: " + "; ".join(_item(i) for i in classes),
            )
        )
    for days, line in await _exam_countdown(session, today, tz, voice):
        items.append(Line(URGENT if days <= 1 else EXAMS, line))
    for over, line in await _absence_warnings(session, voice):
        items.append(Line(URGENT if over else ABSENCE, line))
    if agenda:
        items.append(
            Line(
                AGENDA, f"{voice.label('agenda', 'Ajanda')}: " + "; ".join(_item(i) for i in agenda)
            )
        )
    items += await _project_lines(session, now, today, tz)
    items += await _followup_lines(session, voice)
    if sport:
        items.append(
            Line(
                SPORT, f"{voice.label('discipline', 'Spor')}: " + "; ".join(_item(i) for i in sport)
            )
        )
    todo = [t.title for t in [*plan.tasks, *plan.week_tasks] if t.status is TaskStatus.TODO]
    if todo:
        items.append(Line(TASKS, "**Görevler**: " + ", ".join(todo)))
    repo = await _repo_note(session, now, tz)
    if repo:
        items.append(Line(REPO, f"{voice.label('startup', 'Repo')}: {repo}"))
    if plan.cancelled:
        items.append(
            Line(
                CANCELLED,
                "İptal: " + ", ".join(f"{c.title} ({c.start:%H:%M})" for c in plan.cancelled),
            )
        )
    talking = [(name, line) for name, line in standup if line not in QUIET_STANDUP]
    items += [Line(STANDUP, f"**{name}**: {line}") for name, line in talking[:STANDUP_LINES]]

    hello = f"Günaydın{', ' + user_name if user_name else ''}! Bugün {day_name(today)}."
    lines = [hello]
    ordered = sorted(items, key=lambda line: line.priority)  # stable: same rank keeps order
    room = MAX_BRIEFING_LINES - 1 - (1 if unanswered_checkin else 0)
    if len(ordered) > room:
        shown, hidden = ordered[: room - 1], len(ordered) - (room - 1)
        lines += [f"- {line.text}" for line in shown]
        lines.append(f"- … ve {hidden} madde daha (Takvim / Projeler sekmesinde)")
    else:
        lines += [f"- {line.text}" for line in ordered]
    if len(lines) == 1:
        lines.append("Bugün için planında bir şey yok; güzel bir gün geçir.")
    if unanswered_checkin:
        lines.append(
            "Dünkü akşam check-in'ine cevap vermedin; istersen şimdi yaz (ör. \"dün spor hariç "
            'hepsi tamam").'
        )
    return "\n".join(lines)


async def _project_lines(
    session: AsyncSession, now: dt.datetime, today: dt.date, tz: ZoneInfo
) -> list[Line]:
    from app.services.projects import open_projects, short_day, summarize

    summaries = await summarize(session, await open_projects(session), now, tz)
    due = sorted(
        (s for s in summaries if s.next_due and (s.next_due.date - today).days <= PROJECT_DAYS),
        key=lambda s: s.next_due.date if s.next_due else today,
    )
    lines: list[Line] = []
    soon = [s for s in due if s.next_due and (s.next_due.date - today).days <= 1]
    later = [s for s in due if s not in soon]
    for s in soon:
        assert s.next_due is not None
        when = "bugün" if s.next_due.date == today else "yarın"
        lines.append(Line(DUE_SOON, f"**Teslim {when}**: {s.project.name} - {s.next_due.title}"))
    if later:
        lines.append(
            Line(
                PROJECTS,
                "**Bu hafta teslim**: "
                + "; ".join(
                    f"{s.project.name} - {s.next_due.title} ({short_day(s.next_due.date)})"
                    for s in later
                    if s.next_due
                ),
            )
        )
    quiet = [s for s in summaries if s.stale]
    if quiet:
        names = ", ".join(s.project.name for s in quiet)
        lines.append(Line(QUIET_PROJECTS, f"**7 gündür hareketsiz**: {names}"))
    return lines


async def _followup_lines(session: AsyncSession, voice: Voice) -> list[Line]:
    waiting = (
        await session.scalars(
            select(Followup).where(Followup.status == FollowupStatus.WAITING).order_by(Followup.id)
        )
    ).all()
    if not waiting:
        return []
    titles = ", ".join(f.title for f in waiting[:4])
    more = f" +{len(waiting) - 4}" if len(waiting) > 4 else ""
    return [Line(FOLLOWUPS, f"**Açık takipler ({len(waiting)})**: {titles}{more}")]


async def _repo_note(session: AsyncSession, now: dt.datetime, tz: ZoneInfo) -> str | None:
    """Venture's GitHub check of this morning (its notebook), cut to one line."""
    from app.db.models import EmployeeNote

    since = local_datetime(now.astimezone(tz).date(), dt.time(), tz)
    notes = (
        await session.scalars(
            select(EmployeeNote.content)
            .where(
                EmployeeNote.employee_id == "startup",
                EmployeeNote.source == "shift",
                EmployeeNote.created_at >= since,
            )
            .order_by(EmployeeNote.id.desc())
        )
    ).all()
    for content in notes:
        if content.startswith(("Tarama", "Web arama")) or "bekleniyor" in content:
            continue  # web scans and "integration pending" are not the repo
        line = " ".join(content.split())
        return line if len(line) <= REPO_CHARS else line[: REPO_CHARS - 1].rstrip() + "…"
    return None


async def _exam_countdown(
    session: AsyncSession, today: dt.date, tz: ZoneInfo, voice: Voice
) -> list[tuple[int, str]]:
    """(days left, line) for exams and quizzes of the next two weeks."""
    start = local_datetime(today, dt.time(), tz)
    end = start + dt.timedelta(days=EXAM_HORIZON_DAYS + 1)
    exams = (
        await session.scalars(
            select(Event)
            .where(Event.kind.in_(EXAM_KINDS), Event.start_at >= start, Event.start_at < end)
            .order_by(Event.start_at)
        )
    ).all()
    lines = []
    for exam in exams:
        local = exam.start_at.astimezone(tz)
        days = (local.date() - today).days
        when = "bugün" if days == 0 else "yarın" if days == 1 else f"{days} gün sonra"
        lines.append(
            (
                days,
                f"{voice.label('academic', 'Sınav')}: {exam.title} {when} "
                f"({day_name(local.date())}{'' if exam.all_day else f' {local:%H:%M}'})",
            )
        )
    return lines


async def _absence_warnings(session: AsyncSession, voice: Voice) -> list[tuple[bool, str]]:
    """(limit exceeded?, line)"""
    lines = []
    for course in (await session.scalars(select(Course).order_by(Course.code))).all():
        summary = await course_summary(session, course)
        remaining = summary.get("remaining_hours")
        if remaining is None or summary["absent_hours"] == 0:
            continue
        if remaining < 0:
            lines.append(
                (True, f"{voice.label('academic', 'Devamsızlık')}: {course.code} limiti aşıldı")
            )
        elif remaining <= ABSENCE_WARNING_HOURS:
            lines.append(
                (
                    False,
                    f"{voice.label('academic', 'Devamsızlık')}: {course.code} için "
                    f"{remaining} saat hakkın kaldı",
                )
            )
    return lines


async def build_checkin(
    session: AsyncSession, today: dt.date, tz: ZoneInfo, voice: Voice
) -> str | None:
    """None when there is nothing to check (no class, sport or task today)."""
    plan = await get_day_plan(session, today, tz)
    classes, _, sport = _split(plan)
    classes = [i for i in classes if i.kind in ("class", "lab", "makeup")]
    tasks = [t.title for t in plan.tasks if t.status is TaskStatus.TODO]
    if not (classes or sport or tasks):
        return None
    lines = [f"Akşam check-in 🌙 Bugün ({day_name(today)}):"]
    if classes:
        lines.append(
            f"- {voice.label('academic', 'Dersler')}: "
            + "; ".join(_item(i) for i in classes)
            + " - katıldı sayıyorum, gitmediğin varsa yaz."
        )
    if sport:
        lines.append(
            f"- {voice.label('discipline', 'Spor')}: "
            + await _sport_line(session, today, tz, sport)
        )
    if tasks:
        lines.append("- **Görevler**: " + ", ".join(tasks) + " - bitti mi?")
    prep = await tomorrow_prep(session, today, tz)
    if prep:
        lines.append(f"- **Yarın için hazırlık**: {prep}")
    screen = await day_summary(session, today)
    screen_text = checkin_line(screen) if screen else None
    if screen_text:
        lines.append(f"- {voice.label('discipline', 'Ekran')}: {screen_text}.")
    lines.append(
        'Hepsi tamamsa "✓ Hepsi tamam" demen yeter; değilse tek cümleyle yaz '
        '("spor hariç hepsi tamam").'
    )
    return "\n".join(lines)


async def _sport_line(
    session: AsyncSession, today: dt.date, tz: ZoneInfo, sport: list[PlanItem]
) -> str:
    """Today's sport blocks: the ones already logged with ✓ / ✗, a question for the rest,
    and the week's tally ("bu hafta 2/3")."""
    from app.db.models import Workout
    from app.db.models.enums import WorkoutStatus
    from app.services.workouts import week_tally

    logged = {
        w.block_id: w.status
        for w in (await session.scalars(select(Workout).where(Workout.date == today))).all()
    }
    parts = []
    for item in sport:
        status = logged.get(item.source_id) if item.source == "block" else None
        mark = "" if status is None else " ✓" if status is WorkoutStatus.DONE else " ✗"
        parts.append(_item(item) + mark)
    text = "; ".join(parts)
    if any(i.source != "block" or i.source_id not in logged for i in sport):
        text += " - yaptın mı?"
    tally = await week_tally(session, today, tz)
    if tally["planned"]:
        text += f" (bu hafta {tally['done']}/{tally['planned']})"
    return text


async def tomorrow_prep(session: AsyncSession, today: dt.date, tz: ZoneInfo) -> str | None:
    """One line for the evening: tomorrow's exams first, the first class (when to leave),
    meetings / deadlines, project deliverables. None: tomorrow is empty."""
    from app.services.projects import open_projects

    tomorrow = today + dt.timedelta(days=1)
    plan = await get_day_plan(session, tomorrow, tz)
    classes, agenda, _ = _split(plan)
    parts: list[str] = []
    exams = [i for i in plan.items if i.kind in ("exam", "quiz")]
    parts += [f"{i.title} sınavı {_time(i)}" for i in exams]
    lessons = [i for i in classes if i.kind in ("class", "lab", "makeup")]
    if lessons:
        first = lessons[0]
        place = f" ({first.location})" if first.location else ""
        parts.append(f"ilk ders {_time(first).split('-')[0]} {first.title}{place}")
    parts += [_item(i) for i in agenda if i.kind not in ("exam", "quiz")][:3]
    due = [p for p in await open_projects(session) if p.next_due_on == tomorrow]
    parts += [f"{p.name} teslimi ({p.next_due_title or 'teslim'})" for p in due]
    if not parts:
        return None
    return "; ".join(parts)


def followup_due(followup: Followup, now: dt.datetime, today: dt.date) -> bool:
    if followup.status is not FollowupStatus.WAITING:
        return False
    if followup.next_check_at is not None and followup.next_check_at > now:
        return False
    if followup.check_on is not None and followup.check_rule.value == "on_date":
        return today >= followup.check_on
    return True


def next_check(followup: Followup, today: dt.date, at: dt.time, tz: ZoneInfo) -> dt.datetime:
    """When to ask again: tomorrow (daily, and every day after an on_date), or in N days."""
    days = followup.every_n_days if followup.check_rule.value == "every_n_days" else 1
    return local_datetime(today + dt.timedelta(days=days or 1), at, tz)


async def build_followups(
    session: AsyncSession,
    now: dt.datetime,
    today: dt.date,
    at: dt.time,
    tz: ZoneInfo,
    voice: Voice,
    mail: Mapping[int, Sequence[Reply]] | None = None,
) -> str | None:
    """Asks about due follow-ups and moves their next check; None when nothing is due.
    `mail`: replies Gmail found (app.integrations.google.mail) - told under their
    follow-up, due today or not."""
    mail = mail or {}
    rows = (
        await session.scalars(
            select(Followup).where(Followup.status == FollowupStatus.WAITING).order_by(Followup.id)
        )
    ).all()
    due = [f for f in rows if followup_due(f, now, today) or f.id in mail]
    if not due:
        return None
    for followup in due:
        followup.next_check_at = next_check(followup, today, at, tz)
    # each owner asks about its own: Mentor the applications, Chrono the rest
    by_owner: dict[str, list[Followup]] = {}
    for followup in due:
        by_owner.setdefault(followup_owner(followup.owner_id), []).append(followup)
    lines: list[str] = []
    for owner, items in by_owner.items():
        lines.append(f"{voice.label(owner, FOLLOWUP_TOPICS.get(owner, 'Takip'))}: haber var mı?")
        for f in items:
            replies = mail.get(f.id, ())
            if not replies:
                lines.append(f"- {f.title}")
                continue
            more = f" (+{len(replies) - 1} mail daha)" if len(replies) > 1 else ""
            lines.append(f"- {f.title} · 📬 yanıt geldi: {replies[0].line(tz)}{more}")
    lines.append('Cevap verirsen işlerim ("hackathon kabul geldi", "henüz yok").')
    return "\n".join(lines)
