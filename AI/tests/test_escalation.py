"""Alert escalation: policy timing, delivery, resolution and Telegram buttons."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from fallguard.api.store import SQLiteEventStore
from fallguard.config import EscalationConfig, EscalationStep
from fallguard.notifications import (
    AlertService,
    EscalationManager,
    TelegramCallbackPoller,
    TelegramNotifier,
    alert_keyboard,
    format_escalation_message,
    format_fall_alert,
    format_resolution_message,
    parse_callback_data,
)


class FakeClock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeTelegram:
    enabled = True
    chat_ids = ("100",)
    escalation_chat_ids = ("200",)

    def __init__(self) -> None:
        self.notified: list[dict[str, Any]] = []
        self.texts: list[dict[str, Any]] = []
        self.answers: list[tuple[str, str]] = []
        self.updates: list[dict[str, Any]] = []
        self.offsets: list[int | None] = []

    @property
    def all_chat_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.chat_ids, *self.escalation_chat_ids)))

    def recipients(self, target: str) -> tuple[str, ...]:
        return {
            "primary": self.chat_ids,
            "secondary": self.escalation_chat_ids,
            "all": self.all_chat_ids,
        }[target]

    def notify(self, event: Any, *, snapshot_jpeg: Any = None, reply_markup: Any = None) -> None:
        self.notified.append({"event": event, "snapshot": snapshot_jpeg, "markup": reply_markup})

    def send_text(self, text: str, *, chat_ids: Any = None, reply_markup: Any = None) -> None:
        self.texts.append({"text": text, "chat_ids": tuple(chat_ids or ()), "markup": reply_markup})

    def answer_callback_query(self, callback_id: str, text: str) -> bool:
        self.answers.append((callback_id, text))
        return True

    def get_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        self.offsets.append(offset)
        pending, self.updates = self.updates, []
        return pending


class FakeWebhook:
    enabled = True

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def notify(self, event: Any) -> bool:
        self.payloads.append(dict(event))
        return True


def confirmed_event(event_id: str = "FALL-1") -> dict[str, Any]:
    return {
        "event_id": event_id,
        "state": "CONFIRMED_FALL",
        "risk_level": "HIGH",
        "timestamp_ms": 5_000,
        "camera_id": "CAM-01",
        "person_id": "P-01",
        "fall_probability": 0.97,
        "metadata": {
            "risk_score": 88.0,
            "explanation": ["Điểm rủi ro 88/100 (cao)", "Bất động 9.0 giây (+25 điểm)"],
        },
    }


def make_service(
    clock: FakeClock,
    *,
    enabled: bool = True,
    store: SQLiteEventStore | None = None,
) -> tuple[AlertService, FakeTelegram, FakeWebhook, SQLiteEventStore]:
    telegram = FakeTelegram()
    webhook = FakeWebhook()
    event_store = store or SQLiteEventStore(":memory:")
    service = AlertService(
        store=event_store,
        telegram=telegram,
        webhook=webhook,
        escalation=EscalationConfig(
            enabled=enabled,
            steps=[
                EscalationStep(after_seconds=60, target="primary"),
                EscalationStep(after_seconds=180, target="secondary"),
            ],
        ),
        clock=clock,
    )
    return service, telegram, webhook, event_store


# --------------------------------------------------------------------------- policy


def test_config_rejects_unordered_steps() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        EscalationConfig(
            steps=[
                EscalationStep(after_seconds=120, target="primary"),
                EscalationStep(after_seconds=60, target="secondary"),
            ]
        )


def test_disabled_manager_never_tracks_or_escalates() -> None:
    clock = FakeClock()
    manager = EscalationManager(EscalationConfig(enabled=False), clock=clock)
    assert manager.register(confirmed_event()) is False
    clock.advance(10_000)
    assert manager.due_actions() == []


def test_steps_fire_once_in_order_with_growing_audience() -> None:
    clock = FakeClock()
    manager = EscalationManager(EscalationConfig(enabled=True), clock=clock)
    assert manager.register(confirmed_event()) is True
    assert manager.register(confirmed_event()) is False  # duplicate is ignored

    clock.advance(59)
    assert manager.due_actions() == []
    clock.advance(2)
    first = manager.due_actions()
    assert [(a.step, a.target) for a in first] == [(1, "primary")]
    assert manager.due_actions() == []  # a fired step never repeats

    clock.advance(130)
    second = manager.due_actions()
    assert [(a.step, a.target) for a in second] == [(2, "secondary")]
    assert second[0].elapsed_seconds == pytest.approx(191)
    assert manager.get("FALL-1").audience == {"primary", "secondary"}  # type: ignore[union-attr]

    clock.advance(10_000)
    assert manager.due_actions() == []  # nothing after the final step


def test_long_stall_emits_only_the_newest_due_step() -> None:
    clock = FakeClock()
    manager = EscalationManager(EscalationConfig(enabled=True), clock=clock)
    manager.register(confirmed_event())
    clock.advance(500)
    actions = manager.due_actions()
    assert [(a.step, a.target) for a in actions] == [(2, "secondary")]


def test_first_resolution_wins_and_stops_escalation() -> None:
    clock = FakeClock()
    manager = EscalationManager(EscalationConfig(enabled=True), clock=clock)
    manager.register(confirmed_event())
    assert manager.acknowledge("FALL-1", "acknowledged", "an") is not None
    assert manager.acknowledge("FALL-1", "false_alarm", "binh") is None
    clock.advance(1_000)
    assert manager.due_actions() == []
    assert manager.get("FALL-1").resolution == "acknowledged"  # type: ignore[union-attr]
    assert manager.active() == []


def test_active_reports_countdown_to_next_step() -> None:
    clock = FakeClock()
    manager = EscalationManager(EscalationConfig(enabled=True), clock=clock)
    manager.register(confirmed_event())
    clock.advance(20)
    row = manager.active()[0]
    assert row["next_step_in_seconds"] == 40.0
    assert row["next_target"] == "primary"
    assert row["steps_fired"] == 0 and row["steps_total"] == 2


def test_prune_forgets_old_resolved_tickets() -> None:
    clock = FakeClock()
    manager = EscalationManager(EscalationConfig(enabled=True), clock=clock)
    manager.register(confirmed_event())
    manager.acknowledge("FALL-1", "acknowledged")
    clock.advance(4_000)
    assert manager.prune() == 1
    assert manager.get("FALL-1") is None


# ------------------------------------------------------------------- alert service


def test_first_alert_goes_to_all_channels_and_offers_buttons() -> None:
    service, telegram, webhook, _ = make_service(FakeClock())
    messages: list[dict[str, Any]] = []
    service.add_listener(messages.append)

    service.notify_confirmed(confirmed_event(), snapshot=b"jpeg")

    assert len(webhook.payloads) == 1
    assert telegram.notified[0]["snapshot"] == b"jpeg"
    markup = telegram.notified[0]["markup"]
    assert markup == alert_keyboard("FALL-1")
    assert [b["callback_data"] for b in markup["inline_keyboard"][0]] == [
        "ack:FALL-1",
        "false:FALL-1",
    ]
    assert messages[0]["type"] == "alert"
    assert service.manager.get("FALL-1") is not None


def test_without_escalation_the_alert_has_no_buttons_and_no_tracking() -> None:
    service, telegram, _, _ = make_service(FakeClock(), enabled=False)
    service.notify_confirmed(confirmed_event())
    assert telegram.notified[0]["markup"] is None
    assert service.manager.get("FALL-1") is None


def test_unacknowledged_alert_reminds_then_escalates_to_secondary_contacts() -> None:
    clock = FakeClock()
    service, telegram, webhook, store = make_service(clock)
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})

    clock.advance(61)
    assert len(service.tick()) == 1
    reminder = telegram.texts[0]
    assert reminder["chat_ids"] == ("100",)
    assert "NHẮC LẠI LẦN 1" in reminder["text"]
    assert reminder["markup"] == alert_keyboard("FALL-1")

    clock.advance(130)
    service.tick()
    escalation = telegram.texts[1]
    assert escalation["chat_ids"] == ("200",)
    assert "NHẮC LẠI LẦN 2" in escalation["text"]
    assert "người liên hệ dự phòng" in escalation["text"]
    assert webhook.payloads[-1]["escalation"] == {
        "step": 2,
        "target": "secondary",
        "elapsed_seconds": 191.0,
    }
    assert store.get_event("FALL-1")["escalation_level"] == 2  # type: ignore[index]


def test_acknowledging_stops_reminders_and_informs_everyone_paged() -> None:
    clock = FakeClock()
    service, telegram, _, store = make_service(clock)
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})
    clock.advance(70)
    service.tick()  # only the primary contact has been paged so far

    stored = service.acknowledge("FALL-1", status="acknowledged", by="an")

    assert stored is not None and stored["acknowledgement"]["by"] == "an"
    assert stored["acknowledgement"]["status"] == "acknowledged"
    notice = telegram.texts[-1]
    assert notice["chat_ids"] == ("100",)
    assert "ĐÃ ĐƯỢC XÁC NHẬN" in notice["text"] and "bởi an" in notice["text"]
    count = len(telegram.texts)
    clock.advance(1_000)
    assert service.tick() == []
    assert len(telegram.texts) == count


def test_secondary_contacts_are_told_when_they_had_been_paged() -> None:
    clock = FakeClock()
    service, telegram, _, store = make_service(clock)
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})
    clock.advance(200)
    service.tick()
    service.acknowledge("FALL-1", status="false_alarm", by="binh")
    assert set(telegram.texts[-1]["chat_ids"]) == {"100", "200"}
    assert "CẢNH BÁO GIẢ" in telegram.texts[-1]["text"]


def test_acknowledging_an_unknown_event_returns_none() -> None:
    service, _, _, _ = make_service(FakeClock())
    assert service.acknowledge("NOPE", status="acknowledged") is None


def test_recovery_cancels_escalation_and_sends_a_resolved_notice() -> None:
    clock = FakeClock()
    service, telegram, _, store = make_service(clock)
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})

    service.notify_recovered("FALL-1")

    assert "TỰ ĐỨNG DẬY" in telegram.texts[-1]["text"]
    assert store.get_event("FALL-1")["acknowledgement"]["status"] == "recovered"  # type: ignore[index]
    clock.advance(1_000)
    assert service.tick() == []


def test_recovery_after_a_human_response_stays_silent() -> None:
    service, telegram, _, store = make_service(FakeClock())
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})
    service.acknowledge("FALL-1", status="acknowledged", by="an")
    sent = len(telegram.texts)
    service.notify_recovered("FALL-1")
    assert len(telegram.texts) == sent
    assert store.get_event("FALL-1")["acknowledgement"]["status"] == "acknowledged"  # type: ignore[index]


def test_restore_resumes_pending_alerts_after_restart(tmp_path: Path) -> None:
    clock = FakeClock(now=2_000_000_000.0)
    store = SQLiteEventStore(tmp_path / "alerts.db")
    store.upsert_event(confirmed_event("FALL-A"))
    store.upsert_event(confirmed_event("FALL-B"))
    store.acknowledge("FALL-B", status="acknowledged", by="an")

    # The restarted process starts shortly after both events were created.
    service, telegram, _, _ = make_service(clock, store=store)
    from datetime import datetime

    created = datetime.fromisoformat(store.get_event("FALL-A")["created_at"]).timestamp()  # type: ignore[index]
    clock.now = created + 100
    assert service.restore() == 1
    assert service.manager.get("FALL-A") is not None
    assert service.manager.get("FALL-B") is None
    actions = service.tick()
    assert [a.step for a in actions] == [1]  # 100 s in: only the first step is due
    assert telegram.texts and "NHẮC LẠI LẦN 1" in telegram.texts[0]["text"]
    store.close()


# ------------------------------------------------------------------ Telegram buttons


def callback_update(
    data: str,
    *,
    chat_id: int | str = 100,
    update_id: int = 7,
    username: str = "an",
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": "cb-1",
            "data": data,
            "from": {"username": username},
            "message": {"chat": {"id": chat_id}},
        },
    }


def test_parse_callback_data() -> None:
    assert parse_callback_data("ack:FALL-1") == ("acknowledged", "FALL-1")
    assert parse_callback_data("false:FALL-1") == ("false_alarm", "FALL-1")
    assert parse_callback_data("delete:FALL-1") is None
    assert parse_callback_data("ack:") is None
    assert parse_callback_data("garbage") is None


def test_button_press_from_a_configured_chat_resolves_the_alert() -> None:
    service, telegram, _, store = make_service(FakeClock())
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})

    assert service.handle_telegram_update(callback_update("ack:FALL-1")) is True

    assert store.get_event("FALL-1")["acknowledgement"] == {  # type: ignore[index]
        "status": "acknowledged",
        "by": "an",
        "at": store.get_event("FALL-1")["acknowledgement"]["at"],  # type: ignore[index]
    }
    assert telegram.answers == [("cb-1", "Đã ghi nhận. Ngừng nhắc lại.")]


def test_button_press_from_an_unknown_chat_is_rejected() -> None:
    service, telegram, _, store = make_service(FakeClock())
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})

    assert service.handle_telegram_update(callback_update("ack:FALL-1", chat_id=999)) is False

    assert store.get_event("FALL-1")["acknowledgement"] is None  # type: ignore[index]
    assert service.manager.get("FALL-1").pending is True  # type: ignore[union-attr]
    assert "Không có quyền" in telegram.answers[0][1]


def test_non_callback_updates_are_ignored() -> None:
    service, _, _, _ = make_service(FakeClock())
    assert service.handle_telegram_update({"update_id": 1, "message": {"text": "hi"}}) is False


def test_poller_advances_the_offset_and_forwards_presses() -> None:
    service, telegram, _, store = make_service(FakeClock())
    store.upsert_event(confirmed_event())
    service.notify_confirmed(store.get_event("FALL-1") or {})
    poller = TelegramCallbackPoller(service, telegram)

    telegram.updates = [callback_update("false:FALL-1", update_id=41)]
    assert poller.poll_once() == 1
    assert poller.poll_once() == 0
    assert telegram.offsets == [None, 42]
    assert store.get_event("FALL-1")["acknowledgement"]["status"] == "false_alarm"  # type: ignore[index]


# --------------------------------------------------------------- real notifier wiring


def telegram_ok() -> httpx.Response:
    request = httpx.Request("POST", "https://api.telegram.org/redacted")
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}, request=request)


def test_notifier_attaches_inline_keyboard_and_targets_specific_chats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append({"url": url, **kwargs})
        return telegram_ok()

    monkeypatch.setattr("fallguard.notifications.telegram.httpx.post", fake_post)
    notifier = TelegramNotifier("1:token", ["100"], escalation_chat_ids="200, 300")

    assert notifier.recipients("primary") == ("100",)
    assert notifier.recipients("secondary") == ("200", "300")
    assert notifier.recipients("all") == ("100", "200", "300")
    notifier.send_text("hi", chat_ids=notifier.recipients("secondary"), reply_markup=alert_keyboard("E1"))

    assert [call["data"]["chat_id"] for call in calls] == ["200", "300"]
    markup = json.loads(calls[0]["data"]["reply_markup"])
    assert markup["inline_keyboard"][0][0]["callback_data"] == "ack:E1"

    calls.clear()
    notifier.send_text("plain")  # unchanged default behaviour: primary only, no markup
    assert calls[0]["data"] == {"chat_id": "100", "text": "plain"}


def test_secondary_target_falls_back_to_primary_without_contacts() -> None:
    notifier = TelegramNotifier("1:token", ["100"])
    assert notifier.recipients("secondary") == ("100",)


def test_from_env_reads_escalation_contacts() -> None:
    notifier = TelegramNotifier.from_env(
        {
            "FALLGUARD_TELEGRAM_BOT_TOKEN": "1:token",
            "FALLGUARD_TELEGRAM_CHAT_ID": "100",
            "FALLGUARD_TELEGRAM_ESCALATION_CHAT_IDS": "200;300",
        }
    )
    assert notifier.escalation_chat_ids == ("200", "300")


def test_get_updates_and_answer_callback_use_the_bot_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_get(url: str, **kwargs: Any) -> httpx.Response:
        seen["get"] = (url, kwargs["params"])
        request = httpx.Request("GET", url)
        return httpx.Response(
            200, json={"ok": True, "result": [{"update_id": 5}, "junk"]}, request=request
        )

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        seen["post"] = (url, kwargs["data"])
        return telegram_ok()

    monkeypatch.setattr("fallguard.notifications.telegram.httpx.get", fake_get)
    monkeypatch.setattr("fallguard.notifications.telegram.httpx.post", fake_post)
    notifier = TelegramNotifier("1:token", ["100"])

    assert notifier.get_updates(offset=9) == [{"update_id": 5}]
    assert seen["get"][1]["offset"] == 9
    assert notifier.answer_callback_query("cb", "ok") is True
    assert seen["post"][0].endswith("/answerCallbackQuery")


def test_alert_text_includes_risk_score_and_reasons() -> None:
    text = format_fall_alert(confirmed_event())
    assert "Điểm rủi ro: 88/100" in text
    assert "Lý do:" in text and "• Bất động 9.0 giây" in text


def test_message_formatters() -> None:
    reminder = format_escalation_message(
        confirmed_event(), step=2, elapsed_seconds=125, target="secondary"
    )
    assert "LẦN 2" in reminder and "02:05" in reminder and "dự phòng" in reminder
    assert "Xử lý bởi an" in format_resolution_message("E1", "acknowledged", by="an")


# ------------------------------------------------------------------------ store


def test_old_databases_are_migrated_in_place(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY, state TEXT NOT NULL, risk_level TEXT NOT NULL,
            timestamp_ms INTEGER NOT NULL, camera_id TEXT, person_id TEXT, source TEXT,
            fall_probability REAL NOT NULL DEFAULT 0, inactive_seconds REAL NOT NULL DEFAULT 0,
            self_recovery INTEGER NOT NULL DEFAULT 0, evidence_json TEXT NOT NULL DEFAULT '[]',
            metadata_json TEXT NOT NULL DEFAULT '{}', feedback_label TEXT, feedback_notes TEXT,
            feedback_reviewer TEXT, feedback_at TEXT, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "INSERT INTO events (event_id, state, risk_level, timestamp_ms, created_at, updated_at)"
        " VALUES ('OLD-1', 'CONFIRMED_FALL', 'HIGH', 1, 'x', 'x')"
    )
    connection.commit()
    connection.close()

    store = SQLiteEventStore(path)
    old = store.get_event("OLD-1")
    assert old is not None and old["acknowledgement"] is None and old["escalation_level"] == 0
    assert store.acknowledge("OLD-1", status="acknowledged", by="an")["acknowledgement"]["by"] == "an"  # type: ignore[index]
    store.close()


def test_store_acknowledgement_is_first_wins_and_validated() -> None:
    store = SQLiteEventStore(":memory:")
    store.upsert_event(confirmed_event())
    store.acknowledge("FALL-1", status="acknowledged", by="an")
    again = store.acknowledge("FALL-1", status="false_alarm", by="binh")
    assert again["acknowledgement"]["status"] == "acknowledged"  # type: ignore[index]
    assert store.acknowledge("MISSING", status="acknowledged") is None
    with pytest.raises(ValueError):
        store.acknowledge("FALL-1", status="bogus")
    # Re-upserting an event never clears who handled it.
    store.upsert_event(confirmed_event())
    assert store.get_event("FALL-1")["acknowledgement"]["by"] == "an"  # type: ignore[index]


def test_resolution_without_escalation_still_emits_actual_stored_status() -> None:
    service, telegram, _, store = make_service(FakeClock(), enabled=False)
    store.upsert_event(confirmed_event())
    messages: list[dict[str, Any]] = []
    service.add_listener(messages.append)
    service.acknowledge("FALL-1", status="acknowledged", by="Owner")
    service.acknowledge("FALL-1", status="false_alarm", by="Other")
    assert messages[-1] == {
        "type": "resolved", "event_id": "FALL-1", "status": "acknowledged", "by": "Owner"
    }
    assert telegram.texts == []


def test_shared_bot_routes_link_updates_and_fall_buttons_to_their_own_handlers() -> None:
    service, telegram, _, store = make_service(FakeClock())
    store.upsert_event(confirmed_event())
    forwarded: list[dict[str, Any]] = []
    received_offsets: list[int | None] = []
    updates = [
        {"update_id": 1, "message": {"text": "/start account-link-code"}},
        {"update_id": 2, "callback_query": {"data": "tg-link:example"}},
        {"update_id": 3, "callback_query": {
            "id": "fall-callback", "data": "ack:FALL-1",
            "message": {"chat": {"id": "100"}}, "from": {"username": "owner"},
        }},
    ]

    def get_updates(offset: int | None = None, *, include_messages: bool = False):
        assert include_messages
        received_offsets.append(offset)
        return [update for update in updates if offset is None or update["update_id"] >= offset]

    telegram.get_updates = get_updates  # type: ignore[method-assign]
    poller = TelegramCallbackPoller(service, telegram, forward_update=forwarded.append)
    assert poller.poll_once() == 3
    assert len(forwarded) == 2
    assert store.get_event("FALL-1")["acknowledgement"]["status"] == "acknowledged"
    assert poller.poll_once() == 0
    assert received_offsets == [None, 4]


def test_shared_bot_keeps_failed_link_updates_pending() -> None:
    service, telegram, _, _ = make_service(FakeClock())

    def get_updates(offset=None, *, include_messages=False):
        return [{"update_id": 7, "message": {"text": "/start pending-code"}}]

    def fail(update):
        raise OSError("Backend temporarily unavailable")

    telegram.get_updates = get_updates  # type: ignore[method-assign]
    poller = TelegramCallbackPoller(service, telegram, forward_update=fail)
    with pytest.raises(OSError):
        poller.poll_once()
    assert poller._offset is None
