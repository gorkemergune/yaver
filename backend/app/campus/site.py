"""Campus: the team's website (nexacampus.tech) and its repository, read only.

Everything here is code, no model: is the site up, what changed in the repository (commits,
open pull requests, the last CI / Pages deploy), the application period written in the
repository (`src/content/program.ts`: deadline and results day -> the calendar, once), the
team page (`src/content/team.json`: who has not filled in their card or not agreed to be
shown) and how many applications came in (app.campus.inbox; counts, never names).

`status()` gathers it for the `campus_status` tool; `morning()` is the shift job's note.
"""

import datetime as dt
import json
import logging
import re
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.campus.inbox import FIRST_DAYS, PROGRAMS, application_counts
from app.config import Settings
from app.core.change_log import ChangeRecorder
from app.core.localtime import local_datetime
from app.core.time_resolver import MONTH_NAMES_TR
from app.db.models import Event
from app.db.models.enums import EventKind
from app.integrations import github as gh
from app.integrations.google import auth

logger = logging.getLogger(__name__)

PROGRAM_FILE = "src/content/program.ts"
TEAM_FILE = "src/content/team.json"
SITE_TIMEOUT = 15.0
RECENT_HOURS = 24
# tests swap in a fake site (httpx2.MockTransport)
SITE_TRANSPORT: httpx2.AsyncBaseTransport | None = None
NO_REPO = "GITHUB_CAMPUS_REPO ayarlı değil (.env, owner/name, ör. nexa-lab-ai/nexa-campus)."
NO_SITE = "CAMPUS_SITE_URL ayarlı değil (.env, ör. https://nexacampus.tech/)."
# team.json "team" -> how the note names the group
TEAMS = {"ekip": "NEXA ekibi", "stajyer": "NEXA Lab stajyer", "fellow": "NEXA Lab fellow"}


def _day(day: dt.date) -> str:
    return f"{day.day} {MONTH_NAMES_TR[day.month - 1]}"


def _left(day: dt.date, today: dt.date) -> str:
    days = (day - today).days
    if days < 0:
        return "geçti"
    return {0: "bugün", 1: "yarın"}.get(days, f"{days} gün kaldı")


# ---- the site ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SiteCheck:
    url: str
    up: bool
    status: int | None = None
    ms: int | None = None
    error: str | None = None

    def line(self) -> str:
        if self.up:
            return f"Site ayakta ({self.url}, {self.ms} ms)."
        why = f"HTTP {self.status}" if self.status else (self.error or "yanıt yok")
        return f"⚠️ Site açılmıyor: {self.url} ({why})."


async def check_site(url: str) -> SiteCheck:
    start = time.monotonic()
    try:
        async with httpx2.AsyncClient(
            timeout=SITE_TIMEOUT,
            follow_redirects=True,
            transport=SITE_TRANSPORT,
            headers={"User-Agent": "yaver-assistant"},
        ) as client:
            response = await client.get(url)
    except httpx2.HTTPError as exc:
        return SiteCheck(url, False, error=type(exc).__name__)
    ms = int((time.monotonic() - start) * 1000)
    return SiteCheck(url, response.status_code < 400, response.status_code, ms)


# ---- the application period (program.ts) --------------------------------------------------


@dataclass(frozen=True, slots=True)
class Program:
    title: str
    deadline: dt.date | None
    results: dt.date | None


def _field(name: str, text: str) -> str | None:
    match = re.search(rf"\b{name}\s*:\s*(['\"`])(.*?)\1", text)
    return match.group(2).strip() if match else None


def _date(value: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value) if value else None
    except ValueError:
        return None


def parse_program(text: str) -> Program | None:
    """The PROGRAM object's title, deadline and results day (ISO dates in the file)."""
    block = text.split("export const PROGRAM", 1)
    if len(block) < 2:
        return None
    body = block[1]
    title = _field("title", body) or "NEXA Lab başvuruları"
    return Program(title, _date(_field("deadline", body)), _date(_field("results", body)))


def program_lines(program: Program, today: dt.date) -> list[str]:
    lines = []
    if program.deadline:
        if program.deadline >= today:
            lines.append(
                f"{program.title}: son başvuru {_day(program.deadline)} "
                f"({_left(program.deadline, today)})"
            )
        else:
            lines.append(f"{program.title}: başvurular {_day(program.deadline)}'de kapandı")
    if program.results and program.results >= today:
        lines.append(f"sonuçlar {_day(program.results)} ({_left(program.results, today)})")
    return lines


def _marker(kind: str, day: dt.date) -> str:
    return f"[campus:{kind}:{day.isoformat()}]"


async def sync_program(
    session: AsyncSession,
    program: Program,
    today: dt.date,
    tz: ZoneInfo,
    recorder: ChangeRecorder,
) -> list[str]:
    """The deadline and the results day on the calendar, once each (the marker in the notes:
    a new period with new dates is new events; a deleted one is not added again)."""
    added = []
    wanted = [
        ("deadline", program.deadline, f"{program.title}: son başvuru günü"),
        ("results", program.results, f"{program.title}: sonuçlar gönderilecek"),
    ]
    for kind, day, title in wanted:
        if day is None or day < today:
            continue
        tag = _marker(kind, day)
        exists = await session.scalar(select(Event.id).where(Event.notes.contains(tag)))
        if exists is not None:
            continue
        start = local_datetime(day, dt.time(), tz)
        event = Event(
            kind=EventKind.DEADLINE,
            title=title[:200],
            start_at=start,
            end_at=start + dt.timedelta(days=1),
            all_day=True,
            notes=f"nexacampus.tech ({PROGRAM_FILE}) {tag}",
            owner_id=recorder.agent_id,
        )
        session.add(event)
        await recorder.created(event)
        added.append(f"{title} ({_day(day)})")
    return added


# ---- the team page (team.json) ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TeamSummary:
    by_team: dict[str, int]
    not_shown: list[str]  # no consent: the site hides them
    empty_card: list[str]  # shown, but no bio and no skills

    def line(self) -> str:
        total = sum(self.by_team.values())
        teams = ", ".join(f"{n} {t}" for t, n in self.by_team.items())
        parts = [f"Ekip sayfası: {total} kişi ({teams})"]
        if self.not_shown:
            parts.append(f"sitede görünmüyor (yayın onayı yok): {', '.join(self.not_shown)}")
        if self.empty_card:
            parts.append(f"kartı boş: {', '.join(self.empty_card)}")
        return "; ".join(parts) + "."


def parse_team(text: str) -> TeamSummary | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    people = [p for p in data.get("people", []) if isinstance(p, dict)]
    by_team = Counter(TEAMS.get(str(p.get("team")), "diğer") for p in people)

    def name(p: dict[str, Any]) -> str:
        return str(p.get("name") or p.get("id") or "?").split()[0]

    not_shown = [name(p) for p in people if not p.get("consent")]
    empty = [
        name(p) for p in people if p.get("consent") and not p.get("bio") and not p.get("skills")
    ]
    order = [*TEAMS.values(), "diğer"]  # the NEXA team first, then the lab
    return TeamSummary({t: by_team[t] for t in order if by_team[t]}, not_shown, empty)


# ---- the repository ---------------------------------------------------------------------


@dataclass(slots=True)
class RepoActivity:
    repo: str
    commits: list[dict[str, str]] = field(default_factory=list)  # last RECENT_HOURS
    open_pulls: list[dict[str, Any]] = field(default_factory=list)
    runs: list[dict[str, str]] = field(default_factory=list)  # newest first, one per workflow
    error: str | None = None

    def lines(self) -> list[str]:
        if self.error:
            return [f"{self.repo} okunamadı: {self.error}"]
        out = []
        if self.commits:
            authors = Counter(c["author"] for c in self.commits)
            who = ", ".join(f"{a} {n}" for a, n in authors.most_common())
            last = "; ".join(c["message"] for c in self.commits[:3])
            out.append(f"Son {RECENT_HOURS} saatte {len(self.commits)} commit ({who}): {last}")
        else:
            out.append(f"Son {RECENT_HOURS} saatte commit yok")
        if self.open_pulls:
            items = ", ".join(
                f"#{p['number']} {p['title']} ({p['author']})" for p in self.open_pulls
            )
            out.append(f"Açık PR: {items}")
        failed = [r for r in self.runs if r["conclusion"] not in ("success", "", "skipped")]
        for run in failed:
            out.append(f"⚠️ {run['workflow']} başarısız ({run['branch']}, {run['when']})")
        if self.runs and not failed:
            out.append("CI ve yayın yeşil")
        return out


def _run(run: dict[str, Any], tz: ZoneInfo) -> dict[str, str]:
    raw = str(run.get("updated_at") or run.get("created_at") or "")
    try:
        when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(tz)
        stamp = f"{_day(when.date())} {when:%H:%M}"
    except ValueError:
        stamp = raw
    return {
        "workflow": str(run.get("name") or "?"),
        "branch": str(run.get("head_branch") or "?"),
        "status": str(run.get("status") or ""),
        "conclusion": str(run.get("conclusion") or ""),
        "title": str(run.get("display_title") or "")[:120],
        "when": stamp,
    }


async def repo_activity(github: gh.GitHub, now: dt.datetime, tz: ZoneInfo) -> RepoActivity:
    activity = RepoActivity(github.repo)
    try:
        since = now - dt.timedelta(hours=RECENT_HOURS)
        for commit in await github.commits(since=since):
            message = str((commit.get("commit") or {}).get("message") or "").strip()
            if message.startswith("Merge pull request"):
                continue
            activity.commits.append(
                {
                    "author": gh.commit_author(commit),
                    "message": (message.splitlines() or [""])[0][:100],
                }
            )
        activity.open_pulls = [
            {
                "number": p.get("number"),
                "title": str(p.get("title") or "")[:100],
                "author": str((p.get("user") or {}).get("login") or "?"),
            }
            for p in await github.pulls(state="open")
        ]
        seen: set[str] = set()
        for run in await github.runs(limit=20):
            if run.get("status") != "completed":
                continue
            row = _run(run, tz)
            if row["workflow"] in seen:
                continue
            seen.add(row["workflow"])
            activity.runs.append(row)
    except gh.GitHubError as exc:
        activity.error = str(exc)
    return activity


# ---- all of it ----------------------------------------------------------------------------


@dataclass(slots=True)
class CampusStatus:
    today: dt.date
    site: SiteCheck | None = None
    repo: RepoActivity | None = None
    program: Program | None = None
    team: TeamSummary | None = None
    applications: dict[str, int] = field(default_factory=dict)  # by program, last 30 days
    applications_today: int = 0
    inbox: str = ""  # NEXA Gmail connected? (Turkish)
    problems: list[str] = field(default_factory=list)  # what is not set up
    calendar_added: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["today"] = self.today.isoformat()
        if self.program is not None:
            data["program"] = {
                "title": self.program.title,
                "deadline": self.program.deadline.isoformat() if self.program.deadline else None,
                "results": self.program.results.isoformat() if self.program.results else None,
                "summary": program_lines(self.program, self.today),
            }
        return data

    def note(self) -> str:
        lines: list[str] = []
        if self.site is not None:
            lines.append(self.site.line())
        if self.program is not None:
            summary = program_lines(self.program, self.today)
            if summary:
                lines.append(", ".join(summary) + ".")
        if self.calendar_added:
            lines.append(f"Takvime eklendi: {'; '.join(self.calendar_added)}.")
        if self.applications or self.applications_today:
            total = sum(self.applications.values())
            by = ", ".join(f"{n} {PROGRAMS.get(p, p)}" for p, n in self.applications.items())
            today = self.applications_today
            lines.append(f"Başvurular: son {FIRST_DAYS} günde {total} ({by}), bugün {today}.")
        if self.inbox:
            lines.append(self.inbox)
        if self.repo is not None:
            lines.extend(line + "." for line in self.repo.lines())
        if self.team is not None:
            lines.append(self.team.line())
        lines.extend(self.problems)
        return "Kampüs sabah kontrolü:\n" + "\n".join(lines)


async def status(
    session: AsyncSession,
    settings: Settings,
    now: dt.datetime,
    github: gh.GitHub | None = None,
    *,
    recorder: ChangeRecorder | None = None,
) -> CampusStatus:
    """The whole picture. With a recorder the application dates go on the calendar (the
    morning job; the chat tool only reads). `github`: a client for the campus repository
    (made from settings when None)."""
    tz = settings.tz
    today = now.astimezone(tz).date()
    result = CampusStatus(today)
    if settings.campus_site_url:
        result.site = await check_site(settings.campus_site_url)
    else:
        result.problems.append(NO_SITE)

    counts = await application_counts(session, now - dt.timedelta(days=FIRST_DAYS))
    result.applications = {p: counts[p] for p in PROGRAMS if counts[p]}  # a fixed order
    midnight = local_datetime(today, dt.time(), tz)
    result.applications_today = sum((await application_counts(session, midnight)).values())
    inbox = await auth.status(session, settings, auth.NEXA)
    if not inbox.connected:
        result.inbox = inbox.note

    repo = settings.github_campus_repo
    client = github
    if client is None and repo:
        client = gh.get_github(settings, repo)
    if client is None:
        result.problems.append(gh.setup_problem(settings, repo) or NO_REPO)
        return result
    try:
        result.repo = await repo_activity(client, now, tz)
        try:
            program_text = await client.text(PROGRAM_FILE)
            team_text = await client.text(TEAM_FILE)
        except gh.GitHubError as exc:
            logger.warning("campus files: %s", exc)
            program_text = team_text = None
        result.program = parse_program(program_text) if program_text else None
        result.team = parse_team(team_text) if team_text else None
    finally:
        if github is None:  # made here: closed here
            await client.aclose()
    if result.program is not None and recorder is not None:
        result.calendar_added = await sync_program(session, result.program, today, tz, recorder)
    return result


async def morning(
    session: AsyncSession,
    settings: Settings,
    employee_id: str,
    now: dt.datetime,
    github: gh.GitHub | None = None,
) -> str:
    recorder = ChangeRecorder(session, uuid.uuid4())
    recorder.agent_id = employee_id
    result = await status(session, settings, now, github, recorder=recorder)
    note = result.note()
    if recorder.entries:
        note += f"\n(Geri almak için değişiklik: {recorder.change_set_id})"
    return note
