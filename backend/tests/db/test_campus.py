"""Campus: NEXA's inbox (a second Google account, Gmail metadata only; a push with the
applicant's name and nothing of it anywhere else) and the website's morning check against a
fake GitHub (made-up commits, PRs, CI runs, program.ts, team.json) and a fake site."""

import base64
import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.intents import campus_signal, classify
from app.campus import inbox, site
from app.config import Settings, get_settings
from app.core.change_log import undo_change_set
from app.db.models import CampusApplication, Event, OAuthToken
from app.db.models.enums import EventKind
from app.db.session import get_session
from app.integrations.github import GitHub
from app.integrations.google import auth
from app.integrations.google.api import api_for
from app.llm.types import LLMResponse
from app.main import create_app
from app.office.shift_jobs import run_shift_job
from app.office.state import Office
from app.office.sync import sync_employees
from app.services.push import Notification
from tests.agent_fakes import NOW, route_as
from tests.db.test_agent_tools import context, tool
from tests.db.test_google import KEY
from tests.db.test_shift_jobs import example_config, notes_of, office  # noqa: F401
from tests.google_fake import GOOD_CODE, FakeGoogle

REPO = "nexa-lab-ai/nexa-campus"
SITE = "https://campus.example/"
TERM = "NEXA Lab 2. Ekip Alımı"


def settings_for(**extra: Any) -> Settings:
    values: dict[str, Any] = {
        "google_client_id": "cid.apps.googleusercontent.com",
        "google_client_secret": SecretStr("csecret"),
        "google_token_key": SecretStr(KEY),
        "google_redirect_uri": "http://127.0.0.1:8080/api/google/callback",
        "vapid_public_key": "BPublicKeyForTests",
        "vapid_private_key": SecretStr("private-key-for-tests"),
        "vapid_subject": "mailto:test@example.com",
        "app_password": None,
        **extra,
    }
    return Settings(_env_file=None, **values)


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    fake = FakeGoogle()
    monkeypatch.setattr(auth, "TRANSPORT", httpx2.MockTransport(fake))
    return fake


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[Notification]:
    sent: list[Notification] = []

    async def fake_send(
        session: AsyncSession, settings: Settings, notification: Notification, now: dt.datetime
    ) -> dict[str, int]:
        sent.append(notification)
        return {"sent": 1, "removed": 0, "failed": 0}

    monkeypatch.setattr(inbox, "send_push", fake_send)
    return sent


async def connect_nexa(session: AsyncSession, settings: Settings, fake: FakeGoogle) -> None:
    fake.access = "at-1"
    token = auth.Token(
        "at-1", "rt-1", (NOW + dt.timedelta(hours=1)).isoformat(), auth.GMAIL_READONLY
    )
    await auth.save_token(session, settings, token, account="nexa@example.com", google=auth.NEXA)


# --- subjects ------------------------------------------------------------------------------


def test_application_subjects_are_parsed_in_code() -> None:
    assert inbox.parse(
        f"{TERM} · NEXA Lab Fellowship başvurusu — Ayşe Yılmaz", "NEXA Campus <notify@x.com>"
    ) == ("fellow", "Ayşe Yılmaz")
    assert inbox.parse(
        f"{TERM} · NEXA Stajyer başvurusu — Can Demir", "NEXA Campus <notify@x.com>"
    ) == ("stajyer", "Can Demir")
    # the e-mail fallback on the site: the applicant writes from their own address
    assert inbox.parse("NEXA Lab Fellowship başvurusu", "Ece Kaya <ece@example.com>") == (
        "fellow",
        "Ece Kaya",
    )
    assert inbox.parse("NEXA Stajyer başvurusu", "deniz@example.com") == (
        "stajyer",
        "deniz@example.com",
    )
    # replies, the contact form, anything else: not an application
    assert inbox.parse("Re: NEXA Lab Fellowship başvurusu — Ayşe", "x@example.com") is None
    assert inbox.parse("NEXA · Sponsorluk — Acme", "NEXA Campus <n@x.com>") is None
    assert inbox.parse("Toplantı notları", "x@example.com") is None


# --- the second account -------------------------------------------------------------------


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings_for()

    async def _session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def test_nexa_logs_in_as_its_own_gmail_only_account(
    session: AsyncSession, client: httpx2.AsyncClient, google: FakeGoogle
) -> None:
    settings = settings_for()
    own = auth.Token("own-at", "own-rt", (NOW + dt.timedelta(hours=1)).isoformat(), "s")
    await auth.save_token(session, settings, own, account="kisi@example.com")
    url = await auth.start_login(session, settings, dt.datetime.now(dt.UTC), auth.NEXA)
    await session.commit()
    query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert query["scope"] == auth.GMAIL_READONLY  # no calendar for NEXA's inbox
    google.profile = "nexa@example.com"

    page = await client.get(
        "/api/google/callback", params={"state": query["state"], "code": GOOD_CODE}
    )

    assert page.status_code == 200, page.text
    assert "NEXA Gmail bağlandı" in page.text
    assert "nexa@example.com" in page.text
    nexa = await session.get(OAuthToken, "google_nexa")
    assert nexa is not None
    assert nexa.account == "nexa@example.com"
    personal = await session.get(OAuthToken, "google")
    assert personal is not None
    assert personal.account == "kisi@example.com"  # the user's own login is untouched
    assert (await auth.status(session, settings, auth.NEXA)).connected
    assert (await auth.status(session, settings)).note == "Google bağlı: kisi@example.com"
    status = await client.get("/api/google/status")
    assert status.json()["nexa"]["account"] == "nexa@example.com"


async def test_the_users_own_account_is_refused_as_nexa(
    session: AsyncSession, client: httpx2.AsyncClient, google: FakeGoogle
) -> None:
    settings = settings_for()
    own = auth.Token("own-at", "own-rt", (NOW + dt.timedelta(hours=1)).isoformat(), "s")
    await auth.save_token(session, settings, own, account="kisi@example.com")
    url = await auth.start_login(session, settings, dt.datetime.now(dt.UTC), auth.NEXA)
    await session.commit()
    state = parse_qs(urlparse(url).query)["state"][0]

    page = await client.get("/api/google/callback", params={"state": state, "code": GOOD_CODE})

    assert page.status_code == 400
    assert "zaten Google olarak bağlı" in page.text
    assert await session.get(OAuthToken, "google_nexa") is None


def test_nexa_may_have_its_own_oauth_client() -> None:
    shared = settings_for()
    assert auth.client_id(shared, auth.NEXA) == "cid.apps.googleusercontent.com"
    own = settings_for(nexa_google_client_id="nexa-cid", nexa_google_client_secret=None)
    assert auth.client_id(own, auth.NEXA) == "nexa-cid"
    assert auth.missing_settings(own, auth.NEXA) == ["NEXA_GOOGLE_CLIENT_SECRET"]
    assert auth.missing_settings(own) == []  # the user's own account keeps its client


# --- the inbox -----------------------------------------------------------------------------


async def look(session: AsyncSession, settings: Settings, now: dt.datetime) -> inbox.InboxReport:
    report, _ = await inbox.run_inbox(
        session, settings, now, api_for(session, settings, now, auth.NEXA)
    )
    return report


async def test_a_new_application_is_a_push_with_the_name_and_nowhere_else(
    session: AsyncSession, google: FakeGoogle, pushes: list[Notification]
) -> None:
    settings = settings_for()
    await sync_employees(session, example_config(), NOW)
    assert (await look(session, settings, NOW)).connected is False  # not logged in: idle
    assert pushes == []
    await connect_nexa(session, settings, google)
    sender = "NEXA Campus <notify@web3forms.example>"
    google.add_mail(
        sender, f"{TERM} · NEXA Lab Fellowship başvurusu — Ayşe Yılmaz", NOW, "Program: ..."
    )
    google.add_mail(sender, f"{TERM} · NEXA Stajyer başvurusu — Can Demir", NOW, "...")
    google.add_mail("x@example.com", "Re: NEXA Stajyer başvurusu — Can Demir", NOW, "...")

    first = await look(session, settings, NOW)

    # the first look: how many, no names (they were already in the inbox)
    assert len(first.new) == 2
    assert pushes[-1].title == "NEXA kutusu bağlandı 📨"
    assert "2 başvuru (1 Fellowship, 1 Staj)" in pushes[-1].body
    assert "Ayşe" not in pushes[-1].body

    later = NOW + dt.timedelta(minutes=5)
    google.add_mail(sender, f"{TERM} · NEXA Lab Fellowship başvurusu — Ece Kaya", later, "...")
    second = await look(session, settings, later)

    assert [a.name for a in second.new] == ["Ece Kaya"]
    assert pushes[-1].title == "Yeni başvuru 📨"
    assert pushes[-1].body == "Ece Kaya · Fellowship"
    assert set(google.gmail_formats) == {"metadata"}  # the body is never asked for
    assert await look(session, settings, later) is not None
    assert len(pushes) == 2  # told once

    rows = (await session.scalars(select(CampusApplication))).all()
    assert len(rows) == 4  # the reply is kept as "skip": not read again
    assert {r.program for r in rows} == {"fellow", "stajyer", inbox.SKIP}
    assert all(r.notified_at is not None for r in rows if r.program != inbox.SKIP)
    notes = await notes_of(session, "campus")
    assert notes[-1] == ("📨 1 yeni başvuru (1 Fellowship). Son 30 günde toplam 3 başvuru.")
    assert not any(name in " ".join(notes) for name in ("Ayşe", "Can", "Ece"))


async def test_applications_older_than_six_months_are_deleted(
    session: AsyncSession, google: FakeGoogle, pushes: list[Notification]
) -> None:
    settings = settings_for()
    await connect_nexa(session, settings, google)
    old = NOW - dt.timedelta(days=inbox.RETENTION_DAYS + 1)
    session.add(CampusApplication(gmail_id="old", program="fellow", received_at=old))
    session.add(CampusApplication(gmail_id="new", program="fellow", received_at=NOW))
    await session.flush()

    await look(session, settings, NOW)

    ids = set((await session.scalars(select(CampusApplication.gmail_id))).all())
    assert ids == {"new"}


# --- the website ----------------------------------------------------------------------------

PROGRAM_TS = f"""// NEXA Lab başvuru dönemi.
export type Track = 'fellow' | 'stajyer';

export const PROGRAM = {{
  title: '{TERM}',
  deadline: '2026-11-25', // son başvuru günü
  results: '2026-11-27',
  about: 'x'
}};
"""
TEAM_JSON = {
    "people": [
        {"id": "a", "name": "Ali Demir", "team": "ekip", "bio": "x", "skills": [], "consent": True},
        {"id": "b", "name": "Berk Can", "team": "ekip", "bio": "", "skills": [], "consent": False},
        {"id": "c", "name": "Cem Ak", "team": "stajyer", "bio": "", "skills": [], "consent": True},
        {
            "id": "d",
            "name": "Dila Su",
            "team": "stajyer",
            "bio": "",
            "skills": ["Go"],
            "consent": True,
        },
    ]
}


def b64(text: str) -> dict[str, str]:
    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}


class FakeCampusRepo:
    def __init__(self, *, failed_deploy: bool = False) -> None:
        base = f"/repos/{REPO}"
        deploy = "failure" if failed_deploy else "success"
        self.requests: list[tuple[str, str]] = []
        self.routes: dict[str, Any] = {
            f"{base}/commits": [
                {
                    "author": {"login": "gorkem"},
                    "commit": {"author": {"name": "G"}, "message": "feat(lab): weekly rhythm\n\nx"},
                },
                {
                    "author": {"login": "gorkem"},
                    "commit": {"author": {"name": "G"}, "message": "Merge pull request #4"},
                },
                {
                    "author": {"login": "kaan"},
                    "commit": {"author": {"name": "K"}, "message": "content(team): bio"},
                },
            ],
            f"{base}/pulls": [{"number": 5, "title": "Ekip kartı", "user": {"login": "tuana"}}],
            f"{base}/actions/runs": {
                "workflow_runs": [
                    {
                        "name": "Deploy site",
                        "head_branch": "main",
                        "status": "completed",
                        "conclusion": deploy,
                        "updated_at": "2026-11-23T06:30:00Z",
                    },
                    {
                        "name": "Deploy site",
                        "head_branch": "main",
                        "status": "completed",
                        "conclusion": "success",
                        "updated_at": "2026-11-22T06:30:00Z",
                    },
                    {
                        "name": "CI",
                        "head_branch": "feat/x",
                        "status": "completed",
                        "conclusion": "success",
                        "updated_at": "2026-11-22T05:00:00Z",
                    },
                ]
            },
            f"{base}/contents/{site.PROGRAM_FILE}": b64(PROGRAM_TS),
            f"{base}/contents/{site.TEAM_FILE}": b64(json.dumps(TEAM_JSON)),
        }

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append((request.method, request.url.path))
        found = self.routes.get(request.url.path)
        if found is None:
            return httpx2.Response(404, json={"message": "Not Found"})
        return httpx2.Response(200, content=json.dumps(found).encode())

    def client(self) -> GitHub:
        return GitHub(
            "token",
            REPO,
            base_url="https://github.test",
            transport=httpx2.MockTransport(self.handler),
        )


@pytest.fixture
def site_up(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        return httpx2.Response(200, text="<html>NEXA</html>")

    monkeypatch.setattr(site, "SITE_TRANSPORT", httpx2.MockTransport(handler))
    return asked


def test_program_and_team_files_are_read_in_code() -> None:
    program = site.parse_program(PROGRAM_TS)
    assert program == site.Program(TERM, dt.date(2026, 11, 25), dt.date(2026, 11, 27))
    assert site.program_lines(program, dt.date(2026, 11, 24)) == [
        f"{TERM}: son başvuru 25 Kasım (yarın)",
        "sonuçlar 27 Kasım (3 gün kaldı)",
    ]
    team = site.parse_team(json.dumps(TEAM_JSON))
    assert team is not None
    assert team.by_team == {"NEXA ekibi": 2, "NEXA Lab stajyer": 2}
    assert team.line() == (
        "Ekip sayfası: 4 kişi (2 NEXA ekibi, 2 NEXA Lab stajyer); sitede görünmüyor (yayın "
        "onayı yok): Berk; kartı boş: Cem."
    )
    assert site.parse_program("export const OTHER = {}") is None


async def test_the_morning_check_notes_the_site_and_fills_the_calendar_once(
    session: AsyncSession,
    office: Office,  # noqa: F811
    site_up: list[str],
) -> None:
    fake = FakeCampusRepo(failed_deploy=True)
    settings = settings_for(github_campus_repo=REPO, campus_site_url=SITE)
    session.add(CampusApplication(gmail_id="m1", program="fellow", received_at=NOW))
    session.add(CampusApplication(gmail_id="m2", program="stajyer", received_at=NOW))
    await session.commit()
    maker = async_sessionmaker(session.bind, expire_on_commit=False)

    note = await run_shift_job(
        "shift:campus:site_watch",
        now=NOW,  # Monday 23 November, 10:00 Istanbul
        settings=settings,
        sessionmaker=maker,
        config=example_config(),
        office=office,
        web=None,
        repo=fake.client(),
    )

    assert note is not None
    assert site_up == [SITE]
    assert "Site ayakta" in note
    assert f"{TERM}: son başvuru 25 Kasım (2 gün kaldı)" in note
    assert "Başvurular: son 30 günde 2 (1 Fellowship, 1 Staj), bugün 2." in note
    assert "2 commit (gorkem 1, kaan 1): feat(lab): weekly rhythm; content(team): bio" in note
    assert "Merge pull request" not in note
    assert "Açık PR: #5 Ekip kartı (tuana)" in note
    assert "⚠️ Deploy site başarısız (main" in note
    assert "sitede görünmüyor (yayın onayı yok): Berk" in note
    assert "NEXA Gmail bağlı değil" in note
    assert all(method == "GET" for method, _ in fake.requests)
    session.expire_all()
    events = (await session.scalars(select(Event).order_by(Event.start_at))).all()
    assert [(e.title, e.kind, e.owner_id) for e in events] == [
        (f"{TERM}: son başvuru günü", EventKind.DEADLINE, "campus"),
        (f"{TERM}: sonuçlar gönderilecek", EventKind.DEADLINE, "campus"),
    ]
    assert note in await notes_of(session, "campus")

    again = await run_shift_job(
        "shift:campus:site_watch",
        now=NOW + dt.timedelta(days=1),
        settings=settings,
        sessionmaker=maker,
        config=example_config(),
        office=office,
        web=None,
        repo=FakeCampusRepo().client(),
    )
    assert again is not None
    assert "Takvime eklendi" not in again
    assert "CI ve yayın yeşil" in again
    assert len((await session.scalars(select(Event))).all()) == 2

    # the calendar entries are one change set: undone together
    change_set = note.rsplit("değişiklik: ", 1)[1].rstrip(")")
    await undo_change_set(session, uuid.UUID(change_set), NOW)
    await session.commit()
    assert (await session.scalars(select(Event))).all() == []


async def test_without_settings_the_check_says_what_is_missing(session: AsyncSession) -> None:
    settings = settings_for(github_token=None)
    result = await site.status(session, settings, NOW)
    assert site.NO_SITE in result.problems
    assert result.site is None
    assert result.repo is None
    assert "GITHUB_TOKEN yok" in " ".join(result.problems)


async def test_the_campus_tool_gives_counts_and_reads_its_own_repo(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, site_up: list[str]
) -> None:
    from app.agent.tools import github as github_tools
    from app.integrations import github as gh

    fake = FakeCampusRepo()
    settings = settings_for(
        github_campus_repo=REPO, campus_site_url=SITE, github_token=SecretStr("t")
    )
    monkeypatch.setattr("app.agent.tools.campus.get_settings", lambda: settings)
    monkeypatch.setattr(github_tools, "get_settings", lambda: settings)
    monkeypatch.setattr(gh, "get_github", lambda s=None, repo=None: fake.client())
    asked: list[str | None] = []

    def factory(s: Settings, repo: str | None = None) -> GitHub:
        asked.append(repo)
        return fake.client()

    monkeypatch.setattr(github_tools, "client_factory", factory)
    session.add(CampusApplication(gmail_id="m1", program="fellow", received_at=NOW))
    await session.flush()

    result = await tool(context(session, "campus"), "campus_status")

    assert result["site"]["up"] is True
    assert result["applications"] == {"fellow": 1}
    assert result["program"]["deadline"] == "2026-11-25"
    assert "names" in result["note"]

    commits = await tool(context(session, "campus"), "github_commits")
    assert commits["repo"] == REPO
    assert asked == [REPO]  # the website's repository, not the startup's


# --- routing --------------------------------------------------------------------------------


def test_the_website_by_name_is_campus_not_the_university() -> None:
    assert campus_signal("nexa-campus reposunda ne değişti")
    assert campus_signal("nexacampus.tech ayakta mı")
    assert campus_signal("ekip sayfasında kimin kartı boş")
    assert not campus_signal("yarın kampüste dersim var")
    assert not campus_signal("startup reposunda week3")


class RouteLLM:
    def __init__(self, intent: str) -> None:
        self.intent = intent

    async def complete(self, request: Any, **_: Any) -> LLMResponse:
        text = request.messages[-1].content.removeprefix("Mesaj: ")
        return route_as((self.intent, text))


async def test_the_website_repo_goes_to_campus_even_if_the_model_said_startup() -> None:
    team = {"startup", "campus", "agenda"}
    routed = await classify(RouteLLM("startup"), "nexa-campus reposunda ne değişti", team)
    assert routed is not None
    assert [(r.intent, r.owner) for r in routed] == [("campus", "campus")]
    other = await classify(RouteLLM("question"), "startup reposunda week3'te kim ne yaptı", team)
    assert other is not None
    assert [(r.intent, r.owner) for r in other] == [("startup", "startup")]
