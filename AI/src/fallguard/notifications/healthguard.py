"""One-bot integration: AI has no Telegram credentials and never calls getUpdates.

Each event retains its own signed care context; changing the selected profile can
never redirect an older queued alert, escalation, recovery or callback.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

from fallguard.notifications.telegram import (
    TelegramDeliveryResult,
    TelegramNotificationResult,
    format_fall_alert,
)

LOGGER = logging.getLogger(__name__)


class HealthGuardNotifier:
    centralized = True
    all_chat_ids: tuple[str, ...] = ()

    def __init__(self, url: str, key: str, outbox: Path, *, event=None, stage="initial"):
        self.url, self._key, self.outbox = url.rstrip("/"), key, outbox
        self.event, self.stage = event or {}, stage
        self.outbox.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )

    def _db(self):
        return sqlite3.connect(self.outbox, timeout=15)

    @property
    def enabled(self):
        return bool(self.url and self._key)

    def _post(self, route, body):
        response = httpx.post(
            f"{self.url}/api/v1/integrations/fallguard/{route}",
            headers={"X-HealthGuard-Service-Key": self._key},
            json=body,
            timeout=10,
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()

    def validate_context(self, token: str) -> dict:
        if not token:
            raise ValueError("Hãy chọn hồ sơ và mở AI từ trang Kết nối thông báo của HealthGuard.")
        try:
            return self._post("context", {"context_token": token})
        except (httpx.HTTPError, ValueError) as error:
            raise ValueError("Không xác minh được hồ sơ. Hãy mở lại AI từ HealthGuard.") from error

    def for_event(self, event, stage="initial"):
        return type(self)(self.url, self._key, self.outbox, event=event, stage=stage)

    def recipients(self, target):
        # The backend resolves ONLY the authenticated group owner, including escalation.
        return ()

    def is_authorized(self, event, chat_id):
        token = (event.get("metadata") or {}).get("healthguard_context", "")
        try:
            return (
                self._post("context", {"context_token": token, "chat_id": chat_id}).get(
                    "authorized"
                )
                is True
            )
        except (httpx.HTTPError, ValueError):
            return False

    def answer_callback_query(self, callback_id, text):
        # Only the central HealthGuard receiver answers Telegram callback queries.
        return False

    def notify(self, event: Mapping[str, Any], *, snapshot_jpeg=None, reply_markup=None):
        return self.for_event(event)._enqueue(format_fall_alert(event), snapshot_jpeg, reply_markup)

    def send_text(self, text, *, chat_ids=None, reply_markup=None):
        return self._enqueue(text, None, reply_markup)

    def _enqueue(self, text, snapshot, markup):
        token = (self.event.get("metadata") or {}).get("healthguard_context")
        event_id = self.event.get("event_id")
        if not token or not event_id:
            LOGGER.error("Fall alert has no authenticated care context; refusing global recipients")
            return TelegramNotificationResult(enabled=True, skipped_reason="missing_care_context")
        payload = {
            "context_token": token,
            "event_id": str(event_id),
            "stage": self.stage,
            "text": str(text)[:4096],
            "reply_markup": markup,
        }
        if snapshot is not None:
            try:
                photo = snapshot.read_bytes() if isinstance(snapshot, Path) else bytes(snapshot)
                if len(photo) <= 5 * 1024 * 1024:
                    payload["photo_base64"] = base64.b64encode(photo).decode("ascii")
            except (OSError, TypeError, ValueError):
                LOGGER.warning("Snapshot unavailable; keeping the text alert")
        ident = hashlib.sha256(f"{token}:{event_id}:{self.stage}".encode()).hexdigest()
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO pending VALUES (?, ?)", (ident, json.dumps(payload)))
        # A separate retry runner forwards the queue. Provider/network delays must
        # never block inference, video responses or stopping a camera session.
        # Accepted into a durable local queue, not a claim of Telegram delivery.
        return TelegramNotificationResult(
            enabled=True,
            deliveries=(
                TelegramDeliveryResult(
                    chat_id="healthguard-owner-outbox", method="queued", success=True
                ),
            ),
        )

    def flush(self):
        with self._db() as db:
            rows = db.execute("SELECT id, payload FROM pending ORDER BY rowid LIMIT 20").fetchall()
        for ident, payload in rows:
            try:
                if self._post("notify", json.loads(payload)).get("ok") is not True:
                    continue
            except (httpx.HTTPError, ValueError) as error:
                LOGGER.warning("Fall alert retained for retry (%s)", type(error).__name__)
                continue
            with self._db() as db:
                db.execute("DELETE FROM pending WHERE id = ?", (ident,))


def attach_context(record: dict, token: str | None):
    if token:
        record["metadata"] = {**(record.get("metadata") or {}), "healthguard_context": token}
    return record


def public_event(event: dict):
    """A routing grant must never leak through event history or WebSocket messages."""
    return {
        **event,
        "metadata": {
            k: v for k, v in (event.get("metadata") or {}).items() if k != "healthguard_context"
        },
    }
