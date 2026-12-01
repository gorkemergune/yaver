"""The Telegram bot: the user's chat with Yaver from the phone (docs/tr/telegram.md).

A message (text, or a voice note turned into text by the STT) goes to the coordinator
exactly like the web chat's POST /api/chat, into the latest main conversation, so the web
and Telegram are one conversation. A reply that changed something carries a "Geri al"
button (the same undo as the web's). Only TELEGRAM_CHAT_ID is answered; until it is set,
/start answers with the chat's id so it can be put into .env. Runs in the live stack only
(SCHEDULER_ENABLED): two stacks polling one bot would steal each other's messages.
"""

import asyncio
import contextlib
import datetime as dt
import logging
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.coordinator import Coordinator
from app.config import Settings
from app.core.change_log import NothingToUndoError, undo_change_set
from app.db.models import Conversation
from app.db.models.enums import ConversationMode
from app.integrations.telegram import Telegram, TelegramError
from app.llm.router import LLMUnavailableError
from app.llm.stt import SpeechToText, SttUnavailableError

logger = logging.getLogger(__name__)

UNDO = "undo:"
RETRY_SECONDS = 10
CONFLICT_SECONDS = 30  # another process polls the same bot (a deploy's switch-over)
HELLO = (
    "Merhaba, ben Yaver. Bana buradan yazabilir ya da sesli mesaj atabilirsin; web'deki "
    "sohbetle aynı sohbet. Bir değişiklik yaparsam altında **Geri al** düğmesi olur."
)
NOT_YET = (
    "Bu bot özel bir asistana bağlı. Bu sohbetin kimliği: `{chat_id}`\n"
    "Sahibiysen .env'e `TELEGRAM_CHAT_ID={chat_id}` yaz ve canlıyı yeniden başlat."
)
ONLY_TEXT = "Şimdilik yazı ve sesli mesaj anlıyorum; görsel ve dosyaları web'den yükle."
FAILED = "Bir sorun oldu, mesajın işlenemedi. Biraz sonra tekrar dener misin?"
NO_MODEL = "Şu an modellere ulaşılamıyor (kota ya da bağlantı). Biraz sonra tekrar dene."
NO_STT = "Sesli mesajı yazıya çeviremedim ({why}). Yazarak gönderebilir misin?"


class TelegramBot:
    def __init__(
        self,
        settings: Settings,
        client: Telegram,
        sessionmaker: async_sessionmaker[AsyncSession],
        coordinator: Callable[[], Coordinator],
        stt: Callable[[], SpeechToText] | None = None,
    ) -> None:
        self.settings = settings
        self.client = client
        self.sessionmaker = sessionmaker
        self.coordinator = coordinator
        self.stt = stt
        self.offset: int | None = None
        self._told_unknown: set[int] = set()

    # ---- the loop ---------------------------------------------------------------------

    async def poll_once(self, wait: int | None = None) -> int:
        """One getUpdates round; the batch is confirmed before it is handled (a crash never
        replays a message the coordinator already answered). How many were handled."""
        kwargs = {} if wait is None else {"wait": wait}
        updates = await self.client.updates(self.offset, **kwargs)
        if not updates:
            return 0
        self.offset = max(int(u["update_id"]) for u in updates) + 1
        await self.client.updates(self.offset, wait=0)
        for update in updates:
            try:
                await self.handle(update)
            except Exception:  # one bad update never stops the bot
                logger.exception("Telegram update %s failed", update.get("update_id"))
        return len(updates)

    async def run(self) -> None:
        logger.info("Telegram bot polling (chat %s)", self.settings.telegram_chat_id or "unset")
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                if exc.status == 401:
                    logger.error("Telegram refused the bot token (401): the bot stops")
                    return
                wait = CONFLICT_SECONDS if exc.status == 409 else RETRY_SECONDS
                logger.warning("Telegram poll failed (%s); again in %d s", exc, wait)
                await asyncio.sleep(wait)
            except Exception:
                logger.exception("Telegram poll failed")
                await asyncio.sleep(RETRY_SECONDS)

    # ---- one update -------------------------------------------------------------------

    async def handle(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            await self._button(update["callback_query"])
            return
        message = update.get("message") or {}
        chat_id = int((message.get("chat") or {}).get("id") or 0)
        if not chat_id:
            return
        owner = self.settings.telegram_chat_id
        if owner is None:
            # pairing: whoever writes first learns their chat id; nothing else happens
            logger.info("Telegram: a message from chat %s (TELEGRAM_CHAT_ID unset)", chat_id)
            await self.client.send(chat_id, NOT_YET.format(chat_id=chat_id))
            return
        if chat_id != owner:
            if chat_id not in self._told_unknown:
                self._told_unknown.add(chat_id)
                logger.warning("Telegram: ignored a message from another chat (%s)", chat_id)
            return
        text = str(message.get("text") or "").strip()
        if text in ("/start", "/help"):
            await self.client.send(chat_id, HELLO)
            return
        if not text and message.get("voice"):
            text = await self._voice(chat_id, message["voice"])
        if not text:
            if not message.get("voice"):
                await self.client.send(chat_id, ONLY_TEXT)
            return
        await self._chat(chat_id, text)

    async def _voice(self, chat_id: int, voice: dict[str, Any]) -> str:
        stt = self.stt() if self.stt is not None else None
        if stt is None or not stt.configured:
            await self.client.send(chat_id, NO_STT.format(why="ses tanıma ayarlı değil"))
            return ""
        try:
            audio = await self.client.download(str(voice.get("file_id") or ""))
            transcript = await stt.transcribe(audio, "voice.ogg")
        except (TelegramError, SttUnavailableError) as exc:
            logger.warning("Telegram voice note not transcribed: %s", exc)
            await self.client.send(chat_id, NO_STT.format(why="servis cevap vermedi"))
            return ""
        if transcript.text:
            await self.client.send(chat_id, f"🎙️ {transcript.text}")
        return transcript.text

    async def _chat(self, chat_id: int, text: str) -> None:
        with contextlib.suppress(TelegramError):
            await self.client.typing(chat_id)
        async with self.sessionmaker() as session:
            conversation_id = await session.scalar(
                select(Conversation.id)
                .where(
                    Conversation.mode == ConversationMode.CHAT,
                    Conversation.employee_id.is_(None),
                )
                .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
                .limit(1)
            )
            try:
                reply = await self.coordinator().handle(
                    session, text, conversation_id=conversation_id
                )
            except LLMUnavailableError:
                await self.client.send(chat_id, NO_MODEL)
                return
            except Exception:
                logger.exception("Telegram message failed")
                await self.client.send(chat_id, FAILED)
                return
        buttons = None
        if reply.change_set_id is not None and reply.changes:
            data = f"{UNDO}{reply.change_set_id}"
            buttons = [[{"text": "↩️ Geri al", "callback_data": data}]]
        await self.client.send(chat_id, reply.reply or "Tamam.", buttons=buttons)

    async def _button(self, query: dict[str, Any]) -> None:
        message = query.get("message") or {}
        chat_id = int((message.get("chat") or {}).get("id") or 0)
        data = str(query.get("data") or "")
        if chat_id != self.settings.telegram_chat_id or not data.startswith(UNDO):
            await self.client.answer_button(str(query.get("id")), "Geçersiz")
            return
        try:
            change_set = uuid.UUID(data.removeprefix(UNDO))
        except ValueError:
            await self.client.answer_button(str(query.get("id")), "Geçersiz")
            return
        async with self.sessionmaker() as session:
            try:
                entries = await undo_change_set(session, change_set, dt.datetime.now(dt.UTC))
                await session.commit()
                note = f"↩️ Geri alındı ({len(entries)} değişiklik)."
            except NothingToUndoError:
                note = "Bu değişiklik zaten geri alınmış."
        await self.client.answer_button(str(query.get("id")), note)
        if message.get("message_id"):
            with contextlib.suppress(TelegramError):
                await self.client.drop_buttons(chat_id, int(message["message_id"]))
        await self.client.send(chat_id, note)


def start_bot(settings: Settings) -> asyncio.Task[None] | None:
    """The live stack's bot (lifespan); None when Telegram is not set up."""
    from app.api.chat import get_coordinator
    from app.db.session import get_sessionmaker
    from app.integrations.telegram import client_for
    from app.llm.stt import get_stt

    client = client_for(settings)
    if client is None:
        return None
    bot = TelegramBot(settings, client, get_sessionmaker(), get_coordinator, get_stt)

    async def run() -> None:
        try:
            await bot.run()
        finally:
            await client.aclose()

    return asyncio.create_task(run())
