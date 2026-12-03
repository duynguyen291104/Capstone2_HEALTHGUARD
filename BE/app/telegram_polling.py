"""Receive Telegram link commands locally when an HTTPS tunnel is unavailable."""
import asyncio
import logging

import httpx

from app.config import get_settings
from app.database import SessionFactory
from app.routers.integrations import process_telegram_update


logger = logging.getLogger("healthguard.telegram_polling")


async def telegram_request(client: httpx.AsyncClient, method: str, payload: dict):
    token = get_settings().telegram_bot_token
    if not token:
        raise RuntimeError("Telegram bot token is not configured")
    try:
        response = await client.post(f"https://api.telegram.org/bot{token}/{method}", json=payload)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        # Provider exception URLs include credentials; never print them.
        raise RuntimeError("Could not reach the Telegram Bot API") from None
    if not response.is_success or not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError(f"Telegram rejected {method} (HTTP {response.status_code})")
    return data.get("result")


async def poll_once(client: httpx.AsyncClient, offset: int | None) -> tuple[int | None, bool]:
    payload = {"timeout": 20, "limit": 100, "allowed_updates": ["message"]}
    if offset is not None:
        payload["offset"] = offset
    updates = await telegram_request(client, "getUpdates", payload)
    if not isinstance(updates, list):
        raise RuntimeError("Telegram returned invalid updates")
    for update in updates:
        if not isinstance(update, dict):
            continue
        update_id = update.get("update_id")
        if not isinstance(update_id, int) or isinstance(update_id, bool):
            continue
        if offset is not None and update_id < offset:
            continue
        try:
            async with SessionFactory() as db:
                await process_telegram_update(update, db)
        except Exception as exc:
            logger.warning("Telegram update could not be processed (%s); retrying", type(exc).__name__)
            # Acknowledge only preceding successful updates, never this one.
            return offset, True
        offset = update_id + 1
    return offset, False


async def run_forever() -> None:
    async with httpx.AsyncClient(timeout=30) as client:
        # getUpdates and webhooks are mutually exclusive. Preserve pending
        # commands so a link clicked during startup is still processed.
        await telegram_request(client, "deleteWebhook", {"drop_pending_updates": False})
        logger.info("Telegram direct reception is ready; no HTTPS tunnel is required")
        offset = None
        while True:
            try:
                offset, failed = await poll_once(client, offset)
                if failed:
                    await asyncio.sleep(5)
            except Exception as exc:
                logger.warning("Telegram reception unavailable (%s); retrying", type(exc).__name__)
                await asyncio.sleep(5)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run_forever())


if __name__ == "__main__":
    main()
