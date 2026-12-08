"""The only getUpdates consumer for the shared medication/fall bot."""

import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import logging
import os
from pathlib import Path
import tempfile

import httpx

from app.config import get_settings
from app.database import SessionFactory
from app.routers.integrations import process_telegram_update

LOGGER = logging.getLogger(__name__)


@contextmanager
def bot_lease(token: str):
    # OS releases the lock on crash; a stale lock file cannot block a later run.
    name = hashlib.sha256(token.encode()).hexdigest()[:24]
    with (Path(tempfile.gettempdir()) / f"healthguard-telegram-{name}.lock").open("a+b") as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(
                "Bot đang được một HealthGuard polling khác sử dụng. Hãy dừng cửa sổ chạy cũ."
            ) from None
        yield


async def initialise(client, token: str, username: str | None):
    base = f"https://api.telegram.org/bot{token}"
    response = await client.post(f"{base}/getMe")
    response.raise_for_status()
    body = response.json()
    if not body.get("ok"):
        raise RuntimeError("Telegram từ chối bot token.")
    actual = body.get("result", {}).get("username", "")
    if username and actual.lower() != username.lstrip("@").lower():
        raise RuntimeError("TELEGRAM_BOT_USERNAME không khớp bot token. Sửa BE/.env rồi chạy lại.")
    response = await client.post(f"{base}/deleteWebhook", json={"drop_pending_updates": False})
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Không chuyển được bot sang polling.")


async def poll_once(
    client, token: str, offset: int | None, session_factory=SessionFactory
) -> int | None:
    response = await client.post(
        f"https://api.telegram.org/bot{token}/getUpdates",
        json={
            "offset": offset,
            "timeout": 25,
            "limit": 1,
            "allowed_updates": ["message", "callback_query"],
        },
    )
    if response.status_code == 409:
        raise RuntimeError(
            "Telegram 409: bot đang có webhook hoặc polling khác. Dừng phiên AI/HealthGuard cũ rồi chạy lại một launcher duy nhất."
        )
    response.raise_for_status()
    body = response.json()
    if not body.get("ok") or not isinstance(body.get("result"), list):
        raise ValueError("Invalid Telegram response")
    for update in body["result"]:
        if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
            continue
        async with session_factory() as db:
            await process_telegram_update(update, db)
        # Advance only after DB commit / successful callback dispatch. No pending updates dropped.
        offset = update["update_id"] + 1
    return offset


async def run(ready_file: Path):
    settings = get_settings()
    token = settings.telegram_bot_token
    if not token:
        raise RuntimeError("Chưa cấu hình TELEGRAM_BOT_TOKEN trong BE/.env.")
    with bot_lease(token):
        async with httpx.AsyncClient(timeout=35) as client:
            await initialise(client, token, settings.telegram_bot_username)
            ready_file.write_text("ready", encoding="ascii")
            LOGGER.info("Telegram receiver ready: shared bot, message + callback_query")
            offset, failures = None, 0
            while True:
                try:
                    offset = await poll_once(client, token, offset)
                    failures = 0
                except RuntimeError:
                    raise
                except Exception as error:
                    failures += 1
                    LOGGER.warning(
                        "Telegram receiver retry (%s); update remains pending", type(error).__name__
                    )
                    await asyncio.sleep(min(30, 2 ** min(failures, 5)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready-file", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(run(args.ready_file))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        # Provider URLs contain a secret. Print only our own known-safe errors.
        print(
            str(error)
            if isinstance(error, RuntimeError)
            else f"Telegram startup failed ({type(error).__name__})"
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
