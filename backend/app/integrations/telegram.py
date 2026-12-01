"""Telegram Bot API: the phone's way into Yaver when the computer can't be reached from
outside (a dorm network behind a firewall). The computer asks Telegram for new messages
(long polling, outbound HTTPS only); nothing listens for incoming connections.

Only TELEGRAM_CHAT_ID is answered (the user's own chat). The bot token is part of every
URL, so httpx's request lines for api.telegram.org never reach a log handler.
docs/tr/telegram.md
"""

import html
import logging
import re
from typing import Any

import httpx2

from app.config import Settings

logger = logging.getLogger(__name__)

API = "https://api.telegram.org"
MAX_CHARS = 4096  # one Telegram message
POLL_SECONDS = 50  # getUpdates long poll
# tests swap in a fake Telegram (httpx2.MockTransport)
TRANSPORT: httpx2.AsyncBaseTransport | None = None


class _NoTelegramRequests(logging.Filter):
    """httpx2 logs every request line at INFO; the URL carries the bot token."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            return "api.telegram.org" not in record.getMessage()
        except Exception:
            return True


for _name in ("httpx2", "httpx", "httpcore", "httpcore2"):
    _log = logging.getLogger(_name)
    if not any(isinstance(f, _NoTelegramRequests) for f in _log.filters):
        _log.addFilter(_NoTelegramRequests())


class TelegramError(Exception):
    """Telegram refused or could not be reached; the message never holds the token."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def configured(settings: Settings) -> bool:
    return bool(settings.telegram_bot_token and settings.telegram_bot_token.get_secret_value())


def to_html(text: str) -> str:
    """Chat markdown -> Telegram HTML: **bold**, `code`, everything else escaped."""
    escaped = html.escape(text, quote=False)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped, flags=re.S)
    return re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)


def chunks(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split at line ends so no message is longer than Telegram allows."""
    parts: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            parts.append(current)
            current = ""
        current += line
    if current.strip():
        parts.append(current)
    return parts or [""]


class Telegram:
    def __init__(self, token: str) -> None:
        self._token = token
        self._client = httpx2.AsyncClient(timeout=POLL_SECONDS + 15, transport=TRANSPORT)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "Telegram":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def call(self, method: str, **params: Any) -> Any:
        try:
            response = await self._client.post(
                f"{API}/bot{self._token}/{method}",
                json={k: v for k, v in params.items() if v is not None},
            )
        except httpx2.HTTPError as exc:
            raise TelegramError(f"Telegram'a ulaşılamadı ({type(exc).__name__})") from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400 or not body.get("ok"):
            description = str(body.get("description") or f"HTTP {response.status_code}")
            raise TelegramError(description.replace(self._token, "***"), response.status_code)
        return body.get("result")

    async def updates(self, offset: int | None, wait: int = POLL_SECONDS) -> list[dict[str, Any]]:
        result = await self.call(
            "getUpdates",
            offset=offset,
            timeout=wait,  # seconds Telegram holds the request open
            allowed_updates=["message", "callback_query"],
        )
        return list(result or [])

    async def send(
        self, chat_id: int, text: str, *, buttons: list[list[dict[str, str]]] | None = None
    ) -> list[int]:
        """Markdown text, split when long; the buttons go under the last part. Message ids."""
        ids = []
        parts = chunks(text)
        for n, part in enumerate(parts):
            markup = {"inline_keyboard": buttons} if buttons and n == len(parts) - 1 else None
            sent = await self.call(
                "sendMessage",
                chat_id=chat_id,
                text=to_html(part),
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=markup,
            )
            ids.append(int(sent["message_id"]))
        return ids

    async def typing(self, chat_id: int) -> None:
        await self.call("sendChatAction", chat_id=chat_id, action="typing")

    async def answer_button(self, callback_id: str, text: str) -> None:
        await self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    async def drop_buttons(self, chat_id: int, message_id: int) -> None:
        await self.call(
            "editMessageReplyMarkup",
            chat_id=chat_id,
            message_id=message_id,
            reply_markup={"inline_keyboard": []},
        )

    async def download(self, file_id: str) -> bytes:
        info = await self.call("getFile", file_id=file_id)
        path = str((info or {}).get("file_path") or "")
        if not path:
            raise TelegramError("dosya bulunamadı")
        try:
            response = await self._client.get(f"{API}/file/bot{self._token}/{path}")
        except httpx2.HTTPError as exc:
            raise TelegramError(f"Telegram'a ulaşılamadı ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            raise TelegramError(f"dosya indirilemedi (HTTP {response.status_code})")
        return response.content


def client_for(settings: Settings) -> Telegram | None:
    if not configured(settings):
        return None
    assert settings.telegram_bot_token is not None
    return Telegram(settings.telegram_bot_token.get_secret_value())


async def notify(settings: Settings, text: str) -> bool:
    """A notification to the user's chat (briefing, check-in, an application...). False when
    Telegram is not set up or refused; never raises."""
    if settings.telegram_chat_id is None:
        return False
    client = client_for(settings)
    if client is None:
        return False
    try:
        async with client:
            await client.send(settings.telegram_chat_id, text)
    except TelegramError as exc:
        logger.warning("Telegram notification failed: %s", exc)
        return False
    return True


# ---- setup from the command line (docs/tr/telegram.md) ----------------------------------
#   python -m app.integrations.telegram check   the token works? the bot's @name
#   python -m app.integrations.telegram chats   chats that wrote to the bot (their ids), for
#                                               TELEGRAM_CHAT_ID; messages are left unread


async def _cli(command: str) -> int:
    from app.config import get_settings

    client = client_for(get_settings())
    if client is None:
        print("EKSIK: TELEGRAM_BOT_TOKEN (.env)")
        return 1
    async with client:
        try:
            if command == "check":
                me = await client.call("getMe")
                print(f"tamam: @{me.get('username')} ({me.get('first_name')})")
                return 0
            found: dict[int, str] = {}
            for update in await client.call("getUpdates", timeout=0):
                chat = (update.get("message") or {}).get("chat") or {}
                if chat.get("id"):
                    who = chat.get("username") or chat.get("first_name") or ""
                    found[int(chat["id"])] = str(who)
        except TelegramError as exc:
            print(f"HATA: {exc}")
            return 1
    if not found:
        print(
            "Henüz mesaj yok: Telegram'da bota bir mesaj yaz (ör. merhaba), sonra tekrar çalıştır."
        )
        return 3
    for chat_id, who in found.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}  ({who})")
    return 0


def main() -> None:
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="Telegram bot setup")
    parser.add_argument("command", choices=["check", "chats"])
    raise SystemExit(asyncio.run(_cli(parser.parse_args().command)))


if __name__ == "__main__":
    main()
