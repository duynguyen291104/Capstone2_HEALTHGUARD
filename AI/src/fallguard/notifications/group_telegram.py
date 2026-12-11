"""Resolve recipients from the current group membership, never from global chat IDs."""
from __future__ import annotations

import httpx

from fallguard.notifications.telegram import TelegramNotifier


class GroupTelegramNotifier:
    def __init__(self, group_id: str, backend_url: str, environ, *, enabled: bool) -> None:
        self.group_id = group_id
        self.backend_url = backend_url.rstrip("/")
        self.environ = environ
        self.enabled = bool(enabled and environ.get("FALLGUARD_TELEGRAM_BOT_TOKEN"))

    @property
    def chat_ids(self) -> tuple[str, ...]:
        if not self.enabled:
            return ()
        secret = self.environ.get("TELEGRAM_WEBHOOK_SECRET")
        if not secret:
            return ()
        try:
            with httpx.Client(timeout=5, trust_env=False) as client:
                response = client.get(
                    f"{self.backend_url}/api/v1/integrations/telegram/group-recipients/{self.group_id}",
                    headers={"X-Telegram-Bot-Api-Secret-Token": secret},
                )
            response.raise_for_status()
            return tuple(response.json()["chat_ids"])
        except (httpx.HTTPError, ValueError, KeyError):
            return ()

    @property
    def all_chat_ids(self):
        return self.chat_ids

    @property
    def escalation_chat_ids(self):
        return self.chat_ids

    def recipients(self, target):
        return self.chat_ids

    def _notifier(self):
        return TelegramNotifier(self.environ.get("FALLGUARD_TELEGRAM_BOT_TOKEN"),
                                self.chat_ids, enabled=self.enabled)

    def notify(self, event, *, snapshot_jpeg=None, reply_markup=None):
        return self._notifier().notify(event, snapshot_jpeg=snapshot_jpeg, reply_markup=reply_markup)

    def send_text(self, text, *, chat_ids=None, reply_markup=None):
        notifier = self._notifier()
        recipients = notifier.chat_ids if chat_ids is None else tuple(
            chat_id for chat_id in chat_ids if chat_id in notifier.chat_ids
        )
        return notifier.send_text(text, chat_ids=recipients, reply_markup=reply_markup)

    def answer_callback_query(self, callback_id, text):
        return self._notifier().answer_callback_query(callback_id, text)
