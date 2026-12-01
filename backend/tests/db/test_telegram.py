"""Telegram against a fake Bot API: the user's chat with Yaver from the phone (text, a voice
note, the "Geri al" button), only the owner's chat answered, and every notification
mirrored there - an applicant's name never."""

import json
import uuid
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.coordinator import ChatReply
from app.campus import inbox
from app.config import Settings
from app.core.change_log import ChangeRecorder
from app.db.models import Conversation, Event
from app.db.models.enums import EventKind
from app.integrations import telegram
from app.llm.stt import Transcript
from app.services.push import Notification, send_push
from app.services.telegram_bot import NOT_YET, TelegramBot
from tests.agent_fakes import NOW

OWNER = 4242
TOKEN = "123456:SECRET-token"


def tg_settings(chat_id: int | None = OWNER) -> Settings:
    return Settings(
        _env_file=None,
        telegram_bot_token=SecretStr(TOKEN),
        telegram_chat_id=chat_id,
        vapid_public_key=None,
    )


class FakeTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.pending: list[dict[str, Any]] = []

    def sent(self) -> list[dict[str, Any]]:
        return [args for method, args in self.calls if method == "sendMessage"]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        assert path.startswith(f"/bot{TOKEN}/") or path.startswith(f"/file/bot{TOKEN}/")
        if path.startswith("/file/"):
            return httpx2.Response(200, content=b"OGG-AUDIO")
        method = path.rsplit("/", 1)[1]
        args = json.loads(request.content or b"{}")
        self.calls.append((method, args))
        if method == "getUpdates":
            offset = args.get("offset") or 0
            ready = [u for u in self.pending if u["update_id"] >= offset]
            self.pending = ready
            return httpx2.Response(200, json={"ok": True, "result": ready})
        if method == "sendMessage":
            return httpx2.Response(
                200, json={"ok": True, "result": {"message_id": len(self.calls)}}
            )
        if method == "getFile":
            return httpx2.Response(200, json={"ok": True, "result": {"file_path": "voice/1.oga"}})
        return httpx2.Response(200, json={"ok": True, "result": True})

    def message(self, text: str = "", chat_id: int = OWNER, **extra: Any) -> None:
        update_id = 100 + len(self.pending)
        body: dict[str, Any] = {"message_id": update_id, "chat": {"id": chat_id}, **extra}
        if text:
            body["text"] = text
        self.pending.append({"update_id": update_id, "message": body})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeTelegram:
    bot_api = FakeTelegram()
    monkeypatch.setattr(telegram, "TRANSPORT", httpx2.MockTransport(bot_api))
    return bot_api


class StubCoordinator:
    """Stands in for the team (tested elsewhere): records the call, adds one event."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int | None]] = []

    async def handle(
        self, session: AsyncSession, text: str, *, conversation_id: int | None = None
    ) -> ChatReply:
        self.calls.append((text, conversation_id))
        change_set = uuid.uuid4()
        recorder = ChangeRecorder(session, change_set)
        event = Event(kind=EventKind.MEETING, title="Deneme toplantısı", start_at=NOW)
        session.add(event)
        await recorder.created(event)
        await session.commit()
        changes = [{"entity": "events", "op": "create"}]
        return ChatReply(
            conversation_id or 0,
            "**Cuma** 15:00 toplantı eklendi.",
            "agenda",
            change_set,
            changes=changes,
        )


class StubStt:
    configured = True

    async def transcribe(self, audio: bytes, filename: str) -> Transcript:
        assert audio == b"OGG-AUDIO"
        return Transcript("yarın ne var", 1.5, Decimal("0.0001"), "whisper")


def make_bot(
    session: AsyncSession, settings: Settings, coordinator: StubCoordinator
) -> TelegramBot:
    client = telegram.client_for(settings)
    assert client is not None
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    return TelegramBot(settings, client, maker, lambda: coordinator, lambda: StubStt())  # type: ignore[arg-type, return-value]


def test_markdown_becomes_telegram_html_and_long_text_is_split() -> None:
    assert telegram.to_html("**Cuma** <ders> & `EE211`") == (
        "<b>Cuma</b> &lt;ders&gt; &amp; <code>EE211</code>"
    )
    parts = telegram.chunks("satır\n" * 2000, limit=100)
    assert all(len(p) <= 100 for p in parts)
    assert "".join(parts) == "satır\n" * 2000


async def test_the_owner_chats_with_yaver_and_undoes_from_telegram(
    session: AsyncSession, fake: FakeTelegram
) -> None:
    session.add(Conversation(title="Yaver"))
    await session.commit()
    conversation_id = await session.scalar(select(Conversation.id))
    coordinator = StubCoordinator()
    bot = make_bot(session, tg_settings(), coordinator)
    fake.message("cuma 15'te deneme toplantısı ekle")

    assert await bot.poll_once(wait=0) == 1

    # the web's main conversation: one chat on both
    assert coordinator.calls == [("cuma 15'te deneme toplantısı ekle", conversation_id)]
    reply = fake.sent()[-1]
    assert reply["chat_id"] == OWNER
    assert reply["text"] == "<b>Cuma</b> 15:00 toplantı eklendi."
    button = reply["reply_markup"]["inline_keyboard"][0][0]
    assert button["text"] == "↩️ Geri al"
    assert ("sendChatAction", {"chat_id": OWNER, "action": "typing"}) in fake.calls
    # the batch was confirmed before it was handled: a restart never replays it
    offsets = [a.get("offset") for m, a in fake.calls if m == "getUpdates"]
    assert offsets == [None, 101]

    fake.pending.append(
        {
            "update_id": 200,
            "callback_query": {
                "id": "cb1",
                "data": button["callback_data"],
                "message": {"message_id": 7, "chat": {"id": OWNER}},
            },
        }
    )
    await bot.poll_once(wait=0)

    session.expire_all()
    assert (await session.scalars(select(Event))).all() == []
    assert (
        "answerCallbackQuery",
        {"callback_query_id": "cb1", "text": "↩️ Geri alındı (1 değişiklik)."},
    ) in fake.calls
    assert fake.sent()[-1]["text"] == "↩️ Geri alındı (1 değişiklik)."


async def test_a_voice_note_is_transcribed_first(session: AsyncSession, fake: FakeTelegram) -> None:
    coordinator = StubCoordinator()
    bot = make_bot(session, tg_settings(), coordinator)
    fake.message(voice={"file_id": "f1", "duration": 2})

    await bot.poll_once(wait=0)

    assert fake.sent()[0]["text"] == "🎙️ yarın ne var"
    assert [text for text, _ in coordinator.calls] == ["yarın ne var"]


async def test_only_the_owner_is_answered(session: AsyncSession, fake: FakeTelegram) -> None:
    coordinator = StubCoordinator()
    # before TELEGRAM_CHAT_ID: the chat learns its id, nothing reaches Yaver
    unpaired = make_bot(session, tg_settings(chat_id=None), coordinator)
    fake.message("merhaba", chat_id=777)
    await unpaired.poll_once(wait=0)
    assert fake.sent()[-1]["text"] == telegram.to_html(NOT_YET.format(chat_id=777))
    assert coordinator.calls == []

    # after: anyone else is ignored, silently
    bot = make_bot(session, tg_settings(), coordinator)
    before = len(fake.sent())
    fake.message("yarın ne var", chat_id=777)
    await bot.poll_once(wait=0)
    assert len(fake.sent()) == before
    assert coordinator.calls == []


async def test_notifications_reach_telegram_without_an_applicants_name(
    session: AsyncSession, fake: FakeTelegram
) -> None:
    settings = tg_settings()  # no VAPID: Telegram alone still gets it
    briefing = Notification(
        title="Günaydın ☀️", body="kısa", telegram="**Günaydın ☀️**\n" + "uzun brifing " * 30
    )
    await send_push(session, settings, briefing, NOW)
    assert fake.sent()[-1]["text"].startswith("<b>Günaydın ☀️</b>\nuzun brifing")
    assert len(fake.sent()[-1]["text"]) > 180  # the whole message, not the preview

    report = inbox.InboxReport(True)
    report.new = [inbox.Applicant("m1", "fellow", "Ayşe Yılmaz", NOW)]
    notification = inbox.notification_for(report)
    assert notification is not None
    assert "Ayşe" in notification.body  # the computer's browser notification
    await send_push(session, settings, notification, NOW)
    text = fake.sent()[-1]["text"]
    assert text == "<b>Yeni başvuru 📨</b>\n1 Fellowship (ad NEXA kutusunda)"
    assert "Ayşe" not in json.dumps(fake.calls, ensure_ascii=False)

    quiet = Notification(title="x", body="y", telegram="")
    before = len(fake.sent())
    await send_push(session, settings, quiet, NOW)
    assert len(fake.sent()) == before


async def test_without_a_chat_id_nothing_is_sent(fake: FakeTelegram) -> None:
    assert await telegram.notify(tg_settings(chat_id=None), "x") is False
    assert fake.calls == []
