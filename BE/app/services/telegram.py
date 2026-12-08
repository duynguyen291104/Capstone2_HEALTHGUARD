from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlparse
import logging

import httpx

from app.config import get_settings

# httpx INFO logging includes bot-token URLs. Never emit those request lines.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


@dataclass
class TelegramResult:
    delivered: bool
    message_id: str | None = None
    error: str | None = None
    attempted: bool = True


def is_public_action_url(value: str) -> bool:
    """Telegram rejects inline keyboard URLs that point to a local machine."""
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not hostname or parsed.username or parsed.password:
        return False
    hostname = hostname.lower().rstrip(".")
    if hostname == "localhost" or hostname.endswith((".localhost", ".local")):
        return False
    try:
        address = ip_address(hostname)
    except ValueError:
        return "." in hostname
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
    )


class TelegramClient:
    def __init__(self) -> None:
        self.settings = get_settings()

    async def send_message(
        self,
        *,
        chat_id: str | None,
        text: str,
        action_url: str | None = None,
        action_label: str = "Mở HealthGuard",
        reply_markup: dict | None = None,
    ) -> TelegramResult:
        if not self.settings.telegram_bot_token:
            return TelegramResult(False, error="TELEGRAM_BOT_TOKEN is not configured", attempted=False)
        if not chat_id:
            return TelegramResult(False, error="Recipient has not linked Telegram", attempted=False)
        payload: dict = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        if action_url and is_public_action_url(action_url):
            payload["reply_markup"] = {
                "inline_keyboard": [[{"text": action_label, "url": action_url}]]
            }
        endpoint = (
            f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        )
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(endpoint, json=payload)
            data = response.json()
            if not isinstance(data, dict):
                return TelegramResult(False, error="Telegram returned an invalid response")
            if response.is_success and data.get("ok"):
                return TelegramResult(True, message_id=str(data["result"]["message_id"]))
            description = str(data.get("description", "Telegram rejected the message"))
            description = description.replace(self.settings.telegram_bot_token, "[redacted]")[:500]
            return TelegramResult(False, error=description)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            # httpx exception strings can include the entire bot-token URL.
            # Never store those strings in notification history or logs.
            return TelegramResult(False, error=f"Telegram request failed ({type(exc).__name__})")

    async def send_photo(self, *, chat_id: str | None, text: str, photo: bytes, reply_markup: dict | None = None) -> TelegramResult:
        import json

        token = self.settings.telegram_bot_token
        if not token or not chat_id:
            return TelegramResult(False, error="Telegram bot or linked recipient is unavailable", attempted=False)
        payload = {"chat_id": chat_id, "caption": text[:1024]}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(
                    f"https://api.telegram.org/bot{token}/sendPhoto",
                    data=payload, files={"photo": ("fall-event.jpg", photo, "image/jpeg")},
                )
            data = response.json()
            if response.is_success and isinstance(data, dict) and data.get("ok"):
                return TelegramResult(True, message_id=str(data["result"]["message_id"]))
            return TelegramResult(False, error="Telegram rejected the fall photo")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            return TelegramResult(False, error=f"Telegram request failed ({type(exc).__name__})")

    async def answer_callback(self, callback_id: str, text: str) -> None:
        token = self.settings.telegram_bot_token
        if not token:
            return
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(f"https://api.telegram.org/bot{token}/answerCallbackQuery", json={"callback_query_id": callback_id, "text": text[:200]})
        except httpx.HTTPError:
            pass


telegram_client = TelegramClient()
