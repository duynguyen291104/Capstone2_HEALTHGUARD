"""Share the existing AI bot with medication reminders without copying credentials to disk."""
from collections.abc import MutableMapping
import secrets

import httpx


def configure_shared_telegram(environ: MutableMapping[str, str]) -> bool:
    token = environ.get("FALLGUARD_TELEGRAM_BOT_TOKEN")
    if not token:
        return False
    try:
        with httpx.Client(timeout=15, trust_env=False) as client:
            result = client.get(f"https://api.telegram.org/bot{token}/getMe").json()
        username = result.get("result", {}).get("username")
        if not result.get("ok") or not username:
            raise ValueError("Invalid bot")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise RuntimeError("Không xác thực được bot Telegram dùng chung. Kiểm tra kết nối và bot token.") from None
    secret = secrets.token_urlsafe(32)
    environ.update({
        "TELEGRAM_BOT_TOKEN": token,
        "TELEGRAM_BOT_USERNAME": username,
        "TELEGRAM_WEBHOOK_SECRET": secret,
        "FALLGUARD_TELEGRAM_SHARED_RECEIVER": "ai",
        "FALLGUARD_TELEGRAM_LINK_WEBHOOK_URL": "http://127.0.0.1:8000/api/v1/integrations/telegram/webhook",
        "FALLGUARD_TELEGRAM_LINK_WEBHOOK_SECRET": secret,
        "FALLGUARD_TELEGRAM_POLLING": "true",
    })
    return True
