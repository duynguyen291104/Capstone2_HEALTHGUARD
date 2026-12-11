"""Alert delivery orchestration: first alert, escalation, resolution.

``AlertService`` is the single place that knows how a confirmed fall travels to
Telegram/webhook, how escalation reminders are sent, and how a human response
(API call or Telegram button) stops them. Every collaborator is injectable, so
tests run entirely offline.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fallguard.config import EscalationConfig
from fallguard.notifications.escalation import EscalationAction, EscalationManager
from fallguard.notifications.telegram import (
    alert_keyboard,
    format_escalation_message,
    format_resolution_message,
    parse_callback_data,
)

LOGGER = logging.getLogger(__name__)

Listener = Callable[[dict[str, Any]], None]


class AlertService:
    def __init__(
        self,
        *,
        store: Any,
        telegram: Any,
        webhook: Any,
        escalation: EscalationConfig | None = None,
        clock: Callable[[], float] = time.time,
        call_link: Callable[[str], str | None] | None = None,
    ) -> None:
        self.store = store
        self.telegram = telegram
        self.webhook = webhook
        self.config = escalation or EscalationConfig()
        self.manager = EscalationManager(self.config, clock=clock)
        self._clock = clock
        self._listeners: list[Listener] = []
        self._call_link = call_link

    # -- wiring -----------------------------------------------------------------
    def add_listener(self, listener: Listener) -> None:
        """Receive ``alert``/``escalation``/``resolved`` messages (e.g. the live hub)."""

        self._listeners.append(listener)

    def _emit(self, message: dict[str, Any]) -> None:
        for listener in self._listeners:
            try:
                listener(message)
            except Exception:  # pragma: no cover - listeners must never break alerting
                LOGGER.exception("Alert listener failed")

    def _keyboard(self, event_id: str) -> dict[str, Any] | None:
        """Buttons for an alert: acknowledgement (when escalating) and the call link."""

        call_url = self._call_link(event_id) if self._call_link and event_id else None
        if not (self.manager.enabled or call_url):
            return None
        return alert_keyboard(event_id, call_url, with_ack=self.manager.enabled)

    @property
    def telegram_enabled(self) -> bool:
        return bool(getattr(self.telegram, "enabled", False))

    @property
    def webhook_enabled(self) -> bool:
        return bool(getattr(self.webhook, "enabled", False))

    # -- first alert ------------------------------------------------------------
    def notify_confirmed(
        self,
        stored_event: Mapping[str, Any],
        *,
        snapshot: Path | bytes | None = None,
    ) -> None:
        """Send the first alert on every channel and start escalation tracking."""

        event = dict(stored_event)
        event_id = str(event.get("event_id") or "")
        if self.manager.register(event):
            LOGGER.info("Escalation tracking started for %s", event_id)
        if self.webhook_enabled:
            self.webhook.notify(event)
        if self.telegram_enabled:
            options: dict[str, Any] = {"snapshot_jpeg": snapshot}
            keyboard = self._keyboard(event_id)
            if keyboard is not None:
                # Only offered when escalation or calls are on, so plain notifiers keep working.
                options["reply_markup"] = keyboard
            self.telegram.notify(event, **options)
        self._emit({"type": "alert", "event": event})

    # -- escalation -------------------------------------------------------------
    def tick(self, now: float | None = None) -> list[EscalationAction]:
        """Send every escalation step that is due; safe to call as often as desired."""

        actions = self.manager.due_actions(now)
        for action in actions:
            self._dispatch(action)
        return actions

    def _dispatch(self, action: EscalationAction) -> None:
        event = dict(action.event)
        if self.telegram_enabled:
            text = format_escalation_message(
                event,
                step=action.step,
                elapsed_seconds=action.elapsed_seconds,
                target=action.target,
            )
            self.telegram.send_text(
                text,
                chat_ids=self.telegram.recipients(action.target),
                reply_markup=self._keyboard(action.event_id),
            )
        if self.webhook_enabled:
            self.webhook.notify(
                {
                    **event,
                    "escalation": {
                        "step": action.step,
                        "target": action.target,
                        "elapsed_seconds": round(action.elapsed_seconds, 1),
                    },
                }
            )
        try:
            self.store.set_escalation_level(action.event_id, action.step)
        except Exception:  # pragma: no cover - persistence is best effort here
            LOGGER.exception("Could not persist escalation level for %s", action.event_id)
        self._emit(
            {
                "type": "escalation",
                "event_id": action.event_id,
                "step": action.step,
                "target": action.target,
                "elapsed_seconds": round(action.elapsed_seconds, 1),
            }
        )

    # -- resolution -------------------------------------------------------------
    def acknowledge(
        self,
        event_id: str,
        *,
        status: str,
        by: str | None = None,
    ) -> dict[str, Any] | None:
        """Mark an alert handled, stop escalation and tell everyone who was paged."""

        stored = self.store.acknowledge(event_id, status=status, by=by)
        if stored is None:
            return None
        acknowledgement = stored.get("acknowledgement") or {}
        actual_status = acknowledgement.get("status", status)
        actual_by = acknowledgement.get("by", by)
        ticket = self.manager.acknowledge(event_id, actual_status, actual_by)
        if ticket is not None:
            self._announce_resolution(ticket.event_id, actual_status, actual_by, ticket.audience)
        self._emit(
            {"type": "resolved", "event_id": event_id, "status": actual_status, "by": actual_by}
        )
        return stored

    def notify_recovered(self, event_id: str) -> None:
        """The person stood up on their own: stop reminders and say so."""

        if not event_id:
            return
        self.store.acknowledge(event_id, status="recovered")
        ticket = self.manager.acknowledge(event_id, "recovered")
        if ticket is None:
            return
        if self.config.notify_on_recovery:
            self._announce_resolution(event_id, "recovered", None, ticket.audience)
        self._emit({"type": "resolved", "event_id": event_id, "status": "recovered", "by": None})

    def _announce_resolution(
        self,
        event_id: str,
        status: str,
        by: str | None,
        audience: set[str],
    ) -> None:
        if not self.telegram_enabled:
            return
        recipients: list[str] = []
        for target in sorted(audience):
            recipients.extend(self.telegram.recipients(target))
        self.telegram.send_text(
            format_resolution_message(event_id, status, by=by),
            chat_ids=tuple(dict.fromkeys(recipients)),
        )

    # -- video call outcome -------------------------------------------------------
    def notify_call_unanswered(self, event_id: str, status: str) -> None:
        """A call to the monitored room went unanswered: escalation keeps running."""

        if not self.telegram_enabled:
            return
        reason = "không trả lời" if status == "MISSED" else "đã từ chối cuộc gọi"
        self.telegram.send_text(
            f"📵 Thiết bị tại nhà {reason}.\n\nMã sự kiện: {event_id}\n"
            "Cảnh báo vẫn chưa được xác nhận — hãy liên hệ hoặc kiểm tra trực tiếp.",
            reply_markup=self._keyboard(event_id),
        )

    # -- Telegram buttons -------------------------------------------------------
    def handle_telegram_update(self, update: Mapping[str, Any]) -> bool:
        """Process a button press. Only configured chats may resolve an alert."""

        callback = update.get("callback_query")
        if not isinstance(callback, Mapping):
            return False
        callback_id = str(callback.get("id") or "")
        message = callback.get("message")
        chat = message.get("chat") if isinstance(message, Mapping) else None
        chat_id = str(chat.get("id")) if isinstance(chat, Mapping) and "id" in chat else ""
        parsed = parse_callback_data(str(callback.get("data") or ""))
        if parsed is None:
            return False
        if not chat_id or chat_id not in self.telegram.all_chat_ids:
            LOGGER.warning("Ignoring Telegram button press from an unauthorised chat")
            self.telegram.answer_callback_query(callback_id, "Không có quyền xử lý cảnh báo này.")
            return False
        resolution, event_id = parsed
        sender = callback.get("from")
        by = None
        if isinstance(sender, Mapping):
            by = str(sender.get("username") or sender.get("first_name") or "") or None
        handled = self.acknowledge(event_id, status=resolution, by=by) is not None
        self.telegram.answer_callback_query(
            callback_id,
            "Đã ghi nhận. Ngừng nhắc lại." if handled else "Không tìm thấy sự kiện.",
        )
        return handled

    # -- restart safety ---------------------------------------------------------
    def restore(self) -> int:
        """Resume tracking unacknowledged falls after a server restart."""

        if not self.manager.enabled:
            return 0
        now = self._clock()
        since = datetime.fromtimestamp(now - self.config.restore_window_seconds, UTC)
        restored = 0
        for event in self.store.list_unacknowledged(since_iso=since.isoformat()):
            try:
                created = datetime.fromisoformat(str(event["created_at"])).timestamp()
            except (KeyError, ValueError):
                continue
            if self.manager.register(
                event,
                started_at=created,
                fired_steps=int(event.get("escalation_level") or 0),
            ):
                restored += 1
        return restored


class PeriodicRunner:
    """Run ``function`` every ``interval`` seconds on a daemon thread."""

    def __init__(self, name: str, interval: float, function: Callable[[], Any]) -> None:
        self.name = name
        self.interval = float(interval)
        self._function = function
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self._function()
            except Exception:  # pragma: no cover - keep the loop alive
                LOGGER.exception("Background task %s failed", self.name)


class TelegramCallbackPoller:
    """Polls Telegram for button presses and forwards them to :class:`AlertService`."""

    def __init__(
        self, service: AlertService, telegram: Any,
        forward_update: Callable[[Mapping[str, Any]], None] | None = None,
        handle_update: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> None:
        self.service = service
        self.telegram = telegram
        self.forward_update = forward_update
        self.handle_update = handle_update or service.handle_telegram_update
        self._offset: int | None = None

    def poll_once(self) -> int:
        handled = 0
        updates = (
            self.telegram.get_updates(self._offset, include_messages=True)
            if self.forward_update is not None else self.telegram.get_updates(self._offset)
        )
        for update in updates:
            callback = update.get("callback_query")
            fall_action = isinstance(callback, Mapping) and parse_callback_data(
                str(callback.get("data") or "")
            ) is not None
            if fall_action or self.forward_update is None:
                if self.handle_update(update):
                    handled += 1
            else:
                self.forward_update(update)
                handled += 1
            # Acknowledge only after the destination accepted the update, so failures retry.
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                self._offset = update_id + 1
        return handled
