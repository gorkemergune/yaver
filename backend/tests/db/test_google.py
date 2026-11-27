"""Google against a fake Google API: the login (PKCE, the encrypted token, refresh, a
refused refresh), Gmail replies to follow-ups (metadata only, told once, nothing logged)
and the two-way calendar sync (the owner of an event wins a conflict)."""

import datetime as dt
import logging
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core.log_filters import mask_url
from app.db.models import Event, Followup, GoogleEventLink, Message, OAuthToken
from app.db.session import get_session
from app.integrations.google import auth
from app.integrations.google.calendar import event_hash, sync_calendar
from app.integrations.google.mail import followup_replies, gmail_query
from app.jobs.runner import run_job
from app.main import create_app
from tests.agent_fakes import NOW, example_team
from tests.db.test_agent_tools import IST, context, tool
from tests.google_fake import GOOD_CODE, FakeGoogle

KEY = auth.new_key()


def google_settings(database_url: str = "", **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "google_client_id": "cid.apps.googleusercontent.com",
        "google_client_secret": SecretStr("csecret"),
        "google_token_key": SecretStr(KEY),
        "google_redirect_uri": "http://127.0.0.1:8080/api/google/callback",
        "app_password": None,
        **extra,
    }
    if database_url:
        values["database_url"] = database_url
    return Settings(_env_file=None, **values)


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    fake = FakeGoogle()
    monkeypatch.setattr(auth, "TRANSPORT", httpx2.MockTransport(fake))
    return fake


async def connect(session: AsyncSession, settings: Settings, fake: FakeGoogle) -> None:
    fake.access = "at-1"
    token = auth.Token("at-1", "rt-1", (NOW + dt.timedelta(hours=1)).isoformat(), auth.SCOPES[0])
    await auth.save_token(session, settings, token, account="kisi@example.com")


# --- login -------------------------------------------------------------------------------


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: google_settings()

    async def _session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def test_settings_missing_are_named() -> None:
    assert auth.missing_settings(Settings(_env_file=None)) == [
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_TOKEN_KEY",
    ]
    bad_key = google_settings(google_token_key=SecretStr("not-a-key"))
    assert auth.missing_settings(bad_key) == ["GOOGLE_TOKEN_KEY (geçersiz: Fernet anahtarı olmalı)"]
    assert auth.missing_settings(google_settings()) == []


async def test_login_stores_an_encrypted_token(
    session: AsyncSession, client: httpx2.AsyncClient, google: FakeGoogle
) -> None:
    settings = google_settings()
    url = await auth.start_login(session, settings, dt.datetime.now(dt.UTC))
    await session.commit()
    query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["code_challenge_method"] == "S256"
    assert query["access_type"] == "offline"
    assert query["redirect_uri"] == settings.google_redirect_uri
    assert set(query["scope"].split()) == set(auth.SCOPES)

    page = await client.get(
        "/api/google/callback", params={"state": query["state"], "code": GOOD_CODE}
    )

    assert page.status_code == 200, page.text
    assert "kisi@example.com bağlandı" in page.text
    exchange = google.token_requests[0]
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["code_verifier"]  # PKCE
    row = await session.get(OAuthToken, "google")
    assert row is not None
    assert row.account == "kisi@example.com"
    assert "rt-1" not in row.ciphertext
    assert "at-1" not in row.ciphertext
    assert (await auth.status(session, settings)).connected

    again = await client.get(
        "/api/google/callback", params={"state": query["state"], "code": GOOD_CODE}
    )
    assert again.status_code == 400  # a state is used once
    denied = await client.get("/api/google/callback", params={"error": "access_denied"})
    assert denied.status_code == 400
    assert "access_denied" in denied.text


def test_the_callback_secrets_stay_out_of_the_access_log() -> None:
    assert mask_url("/api/google/callback?state=abc&code=4/0Ab&scope=x") == (
        "/api/google/callback?state=***&code=***&scope=x"
    )


async def test_refresh_and_a_refused_refresh(session: AsyncSession, google: FakeGoogle) -> None:
    settings = google_settings()
    expired = auth.Token("at-old", "rt-1", (NOW - dt.timedelta(minutes=1)).isoformat(), "s")
    await auth.save_token(session, settings, expired)

    fresh = await auth.access_token(session, settings, NOW)

    assert fresh == google.access
    assert fresh.startswith("at-r")
    assert google.token_requests[-1]["grant_type"] == "refresh_token"
    stored = await auth.load_token(session, settings)
    assert stored is not None
    assert stored.refresh_token == "rt-1"

    google.revoked = True  # e.g. the 7 days of an app in "Testing" are over
    await auth.save_token(session, settings, expired)
    with pytest.raises(auth.NotConnectedError, match="yeniden giriş"):
        await auth.access_token(session, settings, NOW)
    state = await auth.status(session, settings)
    assert not state.connected
    assert "invalid_grant" in state.note


# --- Gmail -------------------------------------------------------------------------------


async def iceberg_followup(session: AsyncSession, contact: str = "iceberg.com") -> Followup:
    result = await tool(
        context(session, "career"),
        "add_followup",
        title="Iceberg staj başvurusu",
        contact=contact,
    )
    assert result["created"]["contact"] == contact
    followup = await session.get(Followup, result["created"]["followup_id"])
    assert followup is not None
    followup.created_at = NOW - dt.timedelta(days=3)
    return followup


def test_the_gmail_query() -> None:
    since = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)
    assert gmail_query('ik@iceberg.com") OR (x', since) == (
        f"from:(ik@iceberg.com   OR  x) after:{int(since.timestamp())} -in:sent -in:chats"
    )


async def test_a_reply_is_told_once_from_metadata_only(
    session: AsyncSession,
    google: FakeGoogle,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = google_settings(database_url)
    await connect(session, settings, google)
    followup = await iceberg_followup(session)
    google.add_mail(
        "Iceberg İK <ik@iceberg.com>",
        "Başvurunuz hakkında",
        NOW - dt.timedelta(hours=5),
        "Merhaba, başvurunuz için teşekkürler. Sizi mülakata davet etmek isteriz " * 4,
    )
    google.add_mail("Old <ik@iceberg.com>", "Eski", NOW - dt.timedelta(days=10), "eski")
    google.add_mail("Başka <x@other.com>", "Başka", NOW - dt.timedelta(hours=1), "başka")
    await session.commit()

    caplog.set_level(logging.DEBUG)
    found = await followup_replies(session, settings, [followup], NOW)
    [reply] = found[followup.id]  # the 10-day-old one is before the follow-up
    assert reply.sender == "Iceberg İK"
    assert len(reply.snippet) == 160
    assert google.gmail_formats == ["metadata"]  # never the body
    logged = " | ".join(r.getMessage() for r in caplog.records)
    assert "Başvurunuz" not in logged
    assert "mülakat" not in logged
    assert "iceberg" not in logged

    at = dt.datetime(2026, 11, 23, 12, 0, tzinfo=IST)  # FOLLOWUP_TIME
    message_id = await run_job(
        "followups",
        now=at,
        settings=settings,
        sessionmaker=async_sessionmaker(session.bind, expire_on_commit=False),
        team=example_team(),
    )
    message = await session.get(Message, message_id)
    assert message is not None
    assert (
        '- Iceberg staj başvurusu · 📬 yanıt geldi: Iceberg İK, 23 Kasım 05:00: "Başvurunuz '
        'hakkında" - Merhaba' in message.content
    )
    await session.refresh(followup)
    assert followup.mail_seen_id is not None

    # the next day: the same reply is not told again
    again = await followup_replies(session, settings, [followup], at + dt.timedelta(days=1))
    assert again == {}


async def test_check_mail_tool(
    session: AsyncSession, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = google_settings()
    monkeypatch.setattr("app.agent.tools.integrations.get_settings", lambda: settings)
    ctx = context(session, "career")
    pending = await tool(ctx, "check_mail", followup="iceberg")
    assert pending["status"] == "integration_pending"

    await connect(session, settings, google)
    no_contact = await tool(
        ctx, "add_followup", title="Hackathon sonucu"
    )  # no contact: the tool asks for one
    assert "created" in no_contact
    missing = await tool(ctx, "check_mail", followup="hackathon")
    assert "no contact" in missing["error"]

    await iceberg_followup(session)
    google.add_mail("ik@iceberg.com", "Mülakat", NOW - dt.timedelta(hours=2), "Yarın 10'da?")
    result = await tool(ctx, "check_mail", followup="iceberg")
    assert result["replies"] == [
        {
            "from": "ik@iceberg.com",
            "subject": "Mülakat",
            "date": "2026-11-23 08:00",
            "snippet": "Yarın 10'da?",
        }
    ]


# --- calendar ---------------------------------------------------------------------------


async def yaver_event(session: AsyncSession, title: str, day: str, start: str = "14:00") -> int:
    result = await tool(
        context(session, "agenda"),
        "add_event",
        kind="meeting",
        title=title,
        date=day,
        start_time=start,
        end_time="15:00",
    )
    return int(result["created"]["event_id"])


async def link_of(session: AsyncSession, event_id: int) -> GoogleEventLink:
    link = await session.scalar(select(GoogleEventLink).where(GoogleEventLink.event_id == event_id))
    assert link is not None
    return link


async def test_calendar_both_ways(session: AsyncSession, google: FakeGoogle) -> None:
    settings = google_settings()
    await connect(session, settings, google)
    meeting = await yaver_event(session, "Iceberg toplantısı", "2026-11-24")
    start = dt.datetime(2026, 11, 25, 9, 0, tzinfo=IST)
    dentist = google.add_event("Dişçi", start, start + dt.timedelta(hours=1), location="Kadıköy")
    google.add_event("Tüm gün", start, start)  # replaced below with an all-day one
    allday_id = list(google.events)[-1]
    google.events[allday_id].update(
        {"start": {"date": "2026-11-26"}, "end": {"date": "2026-11-28"}}
    )

    report = await sync_calendar(session, settings, NOW)

    assert (report.pushed, report.pulled, report.error) == (1, 2, None)
    pushed = await link_of(session, meeting)
    body = google.events[pushed.google_event_id]
    assert body["summary"] == "Iceberg toplantısı"
    assert body["start"] == {"dateTime": "2026-11-24T11:00:00+00:00", "timeZone": "Europe/Istanbul"}
    assert body["extendedProperties"]["private"]["yaver_event_id"] == str(meeting)
    pulled = (await session.scalars(select(Event).where(Event.title == "Dişçi"))).one()
    assert pulled.location == "Kadıköy"
    assert pulled.start_at == start.astimezone(dt.UTC)
    two_days = (await session.scalars(select(Event).where(Event.title == "Tüm gün"))).one()
    assert two_days.all_day
    assert two_days.start_at.astimezone(IST).date() == dt.date(2026, 11, 26)
    assert two_days.end_at is not None
    assert two_days.end_at.astimezone(IST).date() == dt.date(2026, 11, 28)  # exclusive end

    # nothing changed: nothing travels
    quiet = await sync_calendar(session, settings, NOW)
    assert not quiet.changed()

    # one side changes -> the other follows
    google.edit_event(dentist, summary="Dişçi (ertelendi)")
    event = await session.get(Event, meeting)
    assert event is not None
    event.location = "Levent"
    await session.flush()
    report = await sync_calendar(session, settings, NOW)
    assert (report.updated_yaver, report.updated_google) == (1, 1)
    await session.refresh(pulled)
    assert pulled.title == "Dişçi (ertelendi)"
    assert google.events[pushed.google_event_id]["location"] == "Levent"

    # deletes travel too
    google.remove_event(dentist)
    await tool(context(session, "agenda"), "delete_event", event_id=meeting)
    report = await sync_calendar(session, settings, NOW)
    assert (report.deleted_yaver, report.deleted_google) == (1, 1)
    assert google.events[pushed.google_event_id]["status"] == "cancelled"
    assert await session.get(Event, pulled.id) is None


async def test_a_conflict_is_won_by_the_owner(session: AsyncSession, google: FakeGoogle) -> None:
    settings = google_settings()
    await connect(session, settings, google)
    mine = await yaver_event(session, "Benim toplantım", "2026-11-24")
    start = dt.datetime(2026, 11, 25, 9, 0, tzinfo=IST)
    theirs = google.add_event("Google'ın", start, start + dt.timedelta(hours=1))
    await sync_calendar(session, settings, NOW)
    theirs_event = (await session.scalars(select(Event).where(Event.title == "Google'ın"))).one()
    mine_gid = (await link_of(session, mine)).google_event_id

    # both sides change both events
    google.edit_event(mine_gid, summary="Google'da değişti")
    google.edit_event(theirs, summary="Google'da değişti 2")
    mine_event = await session.get(Event, mine)
    assert mine_event is not None
    mine_event.title = "Yaver'de değişti"
    theirs_event.title = "Yaver'de değişti 2"
    await session.flush()

    report = await sync_calendar(session, settings, NOW)

    assert sorted(report.conflicts) == [
        "Yaver'de değişti 2: Google'ın sürümü kaldı",
        "Yaver'de değişti: Yaver'in sürümü kaldı",
    ]
    assert google.events[mine_gid]["summary"] == "Yaver'de değişti"  # Yaver made it
    await session.refresh(theirs_event)
    assert theirs_event.title == "Google'da değişti 2"  # Google made it
    link = await link_of(session, theirs_event.id)
    assert link.yaver_hash == event_hash(theirs_event)


async def test_not_connected_sync_does_nothing(session: AsyncSession, google: FakeGoogle) -> None:
    report = await sync_calendar(session, google_settings(), NOW)
    assert report.error == auth.PENDING_NOTE
    assert google.requests == []
