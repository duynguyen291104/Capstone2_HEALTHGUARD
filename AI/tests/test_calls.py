"""One-tap video call: tokens, lifecycle, access control, signalling and alert hooks."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fallguard.api.main import create_app
from fallguard.api.store import SQLiteEventStore
from fallguard.calls import (
    ACTIVE,
    CANCELLED,
    DECLINED,
    ENDED,
    FAILED,
    MISSED,
    RINGING,
    CallBusy,
    CallManager,
    InvalidTransition,
    Member,
    TokenError,
    TokenSigner,
    UnknownCall,
)
from fallguard.config import AppConfig, CallsConfig
from fallguard.inference import DummyClassifier
from fallguard.inference.pose import NullPoseEstimator
from fallguard.notifications import AlertService, alert_keyboard

LOOPBACK = ("127.0.0.1", 50000)
REMOTE = ("203.0.113.9", 50000)


class Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# ------------------------------------------------------------------------- tokens


def test_token_roundtrip_and_binding() -> None:
    clock = Clock()
    signer = TokenSigner("secret", clock=clock)
    token = signer.sign("join", "call-1", role="home", ttl=60)
    claims = signer.verify(token, kind="join", subject="call-1", roles=("home",))
    assert (claims.kind, claims.subject, claims.role) == ("join", "call-1", "home")

    for kwargs in (
        {"kind": "start"},
        {"kind": "join", "subject": "call-2"},
        {"kind": "join", "subject": "call-1", "roles": ("caregiver",)},
    ):
        with pytest.raises(TokenError):
            signer.verify(token, **kwargs)  # type: ignore[arg-type]


def test_token_expiry_tampering_and_foreign_keys() -> None:
    clock = Clock()
    signer = TokenSigner("secret", clock=clock)
    token = signer.sign("join", "c", role="home", ttl=10)
    clock.now += 11
    with pytest.raises(TokenError, match="expired"):
        signer.verify(token, kind="join")

    fresh = TokenSigner("secret", clock=Clock()).sign("join", "c", role="home", ttl=10)
    body, _, signature = fresh.partition(".")
    for forged in (f"{body}.{signature[:-2]}AA", f"AAAA.{signature}", body, "", "a.b.c", "💥"):
        with pytest.raises(TokenError):
            TokenSigner("secret", clock=Clock()).verify(forged, kind="join")
    with pytest.raises(TokenError, match="signature"):
        TokenSigner("another-secret", clock=Clock()).verify(fresh, kind="join")


def test_unconfigured_secret_is_random_per_process() -> None:
    first, second = TokenSigner(), TokenSigner()
    assert first.persistent is False
    with pytest.raises(TokenError):
        second.verify(first.sign("join", "c", role="home"), kind="join")


# ------------------------------------------------------------------------ manager


def make_manager(**overrides: Any) -> tuple[CallManager, Clock, SQLiteEventStore]:
    clock = Clock()
    store = SQLiteEventStore(":memory:")
    config = CallsConfig(enabled=True, ring_timeout_seconds=30, max_call_seconds=600, **overrides)
    return CallManager(config, TokenSigner("s", clock=clock), store=store, clock=clock), clock, store


def test_happy_path_and_audit_trail() -> None:
    manager, clock, store = make_manager()
    events: list[tuple[str, str]] = []
    manager.add_listener(lambda kind, call: events.append((kind, call["status"])))

    call, reused = manager.create("FALL-1")
    assert (call.status, reused) == (RINGING, False)
    clock.now += 5
    manager.accept(call.call_id)
    manager.mark_media_connected(call.call_id)
    clock.now += 42
    ended = manager.hangup(call.call_id, "caregiver")

    assert ended.status == ENDED and ended.end_reason == "hangup:caregiver"
    assert ended.duration_seconds == 42.0
    assert events == [
        ("created", RINGING), ("accepted", ACTIVE), ("media", ACTIVE), ("ended", ENDED),
    ]
    row = store.get_call(call.call_id)
    assert row is not None
    assert (row["status"], row["media_connected"], row["duration_seconds"]) == (ENDED, True, 42.0)
    assert [r["call_id"] for r in manager.history()] == [call.call_id]


def test_same_event_reuses_the_open_call_and_other_events_are_busy() -> None:
    manager, _, _ = make_manager()
    first, _ = manager.create("FALL-1")
    again, reused = manager.create("FALL-1")
    assert again is first and reused is True
    with pytest.raises(CallBusy):
        manager.create("FALL-2")
    manager.cancel(first.call_id)
    assert manager.create("FALL-2")[0].event_id == "FALL-2"  # free again once finished


def test_hanging_up_while_ringing_cancels_or_declines() -> None:
    manager, _, _ = make_manager()
    call, _ = manager.create("E")
    assert manager.hangup(call.call_id, "caregiver").status == CANCELLED
    call, _ = manager.create("E")
    assert manager.hangup(call.call_id, "home").status == DECLINED
    call, _ = manager.create("E")
    assert manager.decline(call.call_id).end_reason == "declined"


def test_invalid_transitions_are_rejected() -> None:
    manager, _, _ = make_manager()
    call, _ = manager.create("E")
    with pytest.raises(InvalidTransition):
        manager.fail(call.call_id, "x")  # only an active call can fail
    manager.accept(call.call_id)
    for action in (manager.accept, manager.decline, manager.cancel):
        with pytest.raises(InvalidTransition):
            action(call.call_id)
    manager.hangup(call.call_id, "home")
    with pytest.raises(InvalidTransition):
        manager.hangup(call.call_id, "home")  # terminal states are final
    with pytest.raises(UnknownCall):
        manager.accept("nope")
    assert manager.mark_media_connected("nope") is None


def test_unanswered_calls_become_missed_and_long_calls_end() -> None:
    manager, clock, _ = make_manager()
    call, _ = manager.create("E")
    clock.now += 29
    assert manager.expire() == []
    clock.now += 2
    changed = manager.expire()
    assert [(c.call_id, c.status, c.end_reason) for c in changed] == [(call.call_id, MISSED, "ring_timeout")]
    assert manager.expire() == []  # reported once

    second, _ = manager.create("E2")
    manager.accept(second.call_id)
    clock.now += 601
    assert [c.end_reason for c in manager.expire()] == ["max_duration"]
    assert manager.get(second.call_id).status == ENDED  # type: ignore[union-attr]


def test_fail_marks_an_active_call_failed() -> None:
    manager, _, _ = make_manager()
    call, _ = manager.create("E")
    manager.accept(call.call_id)
    assert manager.fail(call.call_id, "disconnected").status == FAILED


# ------------------------------------------------------------------------- app


class RecordingTelegram:
    enabled = True
    chat_ids = ("100",)
    escalation_chat_ids = ("200",)
    all_chat_ids = ("100", "200")

    def __init__(self) -> None:
        self.notifications: list[dict[str, Any]] = []
        self.texts: list[dict[str, Any]] = []

    def recipients(self, target: str) -> tuple[str, ...]:
        return self.escalation_chat_ids if target == "secondary" else self.chat_ids

    def notify(self, event: Any, *, snapshot_jpeg: Any = None, reply_markup: Any = None) -> None:
        self.notifications.append({"event": event, "markup": reply_markup})

    def send_text(self, text: str, *, chat_ids: Any = None, reply_markup: Any = None) -> None:
        self.texts.append({"text": text, "markup": reply_markup})

    def answer_callback_query(self, *_: Any) -> bool:
        return True


def make_config(*, enabled: bool = True, escalation: bool = True, **calls: Any) -> AppConfig:
    return AppConfig.model_validate(
        {
            "calls": {"enabled": enabled, "ring_timeout_seconds": 30, **calls},
            "escalation": {
                "enabled": escalation,
                "steps": [{"after_seconds": 60, "target": "primary"}],
            },
        }
    )


class Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        environ: dict[str, str] | None = None,
        config: AppConfig | None = None,
        client: tuple[str, int] = LOOPBACK,
        telegram: Any | None = None,
    ) -> None:
        self.store = SQLiteEventStore(":memory:")
        self.store.upsert_event(
            {"event_id": "FALL-1", "state": "CONFIRMED_FALL", "risk_level": "HIGH",
             "timestamp_ms": 1, "camera_id": "CAM-1", "metadata": {}}
        )
        self.store.upsert_event(
            {"event_id": "FALL-2", "state": "CONFIRMED_FALL", "risk_level": "HIGH",
             "timestamp_ms": 2, "camera_id": "CAM-1", "metadata": {}}
        )
        self.telegram = telegram if telegram is not None else RecordingTelegram()
        self.application = create_app(
            config or make_config(),
            classifier=DummyClassifier(),
            pose_estimator=NullPoseEstimator(),
            store=self.store,
            telegram=self.telegram,
            runtime_dir=tmp_path / "runtime",
            environ={"FALLGUARD_CALLS_SECRET": "test-secret", **(environ or {})},
        )
        self.client = TestClient(self.application, client=client)
        self.manager: CallManager = self.application.state.call_manager
        self.alerts: AlertService = self.application.state.alerts

    def start(self, event_id: str = "FALL-1", **headers: str) -> dict[str, Any]:
        response = self.client.post("/v1/calls", json={"event_id": event_id}, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    def token(self, call_id: str, role: str) -> str:
        return self.manager.join_token(call_id, role)

    def accept(self, call_id: str) -> None:
        response = self.client.post(
            f"/v1/calls/{call_id}/accept", headers={"X-Call-Token": self.token(call_id, "home")}
        )
        assert response.status_code == 200, response.text

    def flush(self) -> None:
        """Wait until queued Telegram notices (sent off the request thread) went out."""

        self.application.state.call_notify_executor.submit(lambda: None).result(timeout=10)

    def close(self) -> None:
        self.client.close()


@pytest.fixture
def env(tmp_path: Path) -> Any:
    created: list[Env] = []

    def build(**kwargs: Any) -> Env:
        item = Env(tmp_path / f"e{len(created)}", **kwargs)
        created.append(item)
        return item

    yield build
    for item in created:
        item.close()


# ------------------------------------------------------------------ access control


def test_disabled_calls_expose_nothing(env: Any) -> None:
    e = env(config=make_config(enabled=False))
    assert e.client.post("/v1/calls", json={"event_id": "FALL-1"}).status_code == 503
    assert e.client.get("/v1/calls/status").status_code == 503
    assert_rejected(e.client, "/v1/calls/device/ws")


def test_creating_a_call_is_limited_to_loopback_by_default(env: Any) -> None:
    assert env().client.post("/v1/calls", json={"event_id": "FALL-1"}).status_code == 200
    remote = env(client=REMOTE)
    response = remote.client.post("/v1/calls", json={"event_id": "FALL-1"})
    assert response.status_code == 403
    assert remote.client.get("/v1/calls/history").status_code == 403
    assert remote.client.get("/v1/calls/status").status_code == 403


def test_api_key_replaces_the_loopback_rule(env: Any) -> None:
    e = env(environ={"FALLGUARD_API_KEY": "k3y"})  # even loopback needs the key now
    assert e.client.post("/v1/calls", json={"event_id": "FALL-1"}).status_code == 403
    assert e.client.post(
        "/v1/calls", json={"event_id": "FALL-1"}, headers={"X-API-Key": "wrong"}
    ).status_code == 403
    assert e.start(**{"X-API-Key": "k3y"})["call"]["status"] == RINGING

    remote = env(client=REMOTE, environ={"FALLGUARD_API_KEY": "k3y"})  # a remote operator with the key
    assert remote.start(**{"X-API-Key": "k3y"})["call"]["event_id"] == "FALL-1"
    assert remote.client.get("/v1/calls/history", headers={"X-API-Key": "k3y"}).status_code == 200


def test_start_token_lets_a_remote_caregiver_call_for_one_event_only(env: Any) -> None:
    e = env(client=REMOTE)
    token = e.manager.start_token("FALL-1")

    ok = e.client.post("/v1/calls", json={"event_id": "FALL-1", "start_token": token})
    assert ok.status_code == 200 and ok.json()["caregiver_url"].startswith("/call/")

    other = e.client.post("/v1/calls", json={"event_id": "FALL-2", "start_token": token})
    assert other.status_code == 401  # bound to FALL-1
    forged = e.client.post("/v1/calls", json={"event_id": "FALL-1", "start_token": token[:-3] + "xyz"})
    assert forged.status_code == 401
    # a participant (join) token is not a start token
    join = e.token(ok.json()["call"]["call_id"], "caregiver")
    assert e.client.post("/v1/calls", json={"event_id": "FALL-1", "start_token": join}).status_code == 401


def test_unknown_event_busy_and_reuse(env: Any) -> None:
    e = env()
    assert e.client.post("/v1/calls", json={"event_id": "NOPE"}).status_code == 404
    first = e.start("FALL-1")
    assert e.start("FALL-1")["call"]["call_id"] == first["call"]["call_id"]
    assert e.start("FALL-1")["reused"] is True
    assert e.client.post("/v1/calls", json={"event_id": "FALL-2"}).status_code == 409
    assert e.client.post("/v1/calls", json={"event_id": ""}).status_code == 422


def test_actions_need_the_matching_role_and_call(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    caregiver = {"X-Call-Token": e.token(call_id, "caregiver")}
    home = {"X-Call-Token": e.token(call_id, "home")}

    assert e.client.post(f"/v1/calls/{call_id}/accept").status_code == 401
    assert e.client.post(f"/v1/calls/{call_id}/accept", headers=caregiver).status_code == 401  # only home answers
    assert e.client.post(f"/v1/calls/{call_id}/accept", headers={"X-Call-Token": "junk"}).status_code == 401
    other = e.manager.join_token("another-call", "home")
    assert e.client.post(f"/v1/calls/{call_id}/accept", headers={"X-Call-Token": other}).status_code == 401

    assert e.client.post(f"/v1/calls/{call_id}/accept", headers=home).json()["status"] == ACTIVE
    assert e.client.post(f"/v1/calls/{call_id}/accept", headers=home).status_code == 409
    assert e.client.get(f"/v1/calls/{call_id}", headers=caregiver).json()["status"] == ACTIVE
    assert e.client.post(f"/v1/calls/{call_id}/decline", headers=caregiver).status_code == 401
    assert e.client.post(f"/v1/calls/{call_id}/hangup", headers=caregiver).json()["status"] == ENDED
    assert e.client.post(f"/v1/calls/{call_id}/hangup", headers=home).status_code == 409
    assert e.client.get("/v1/calls/ghost", headers={"X-Call-Token": e.token("ghost", "home")}).status_code == 404


def test_decline_by_home_is_recorded(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    response = e.client.post(
        f"/v1/calls/{call_id}/decline", headers={"X-Call-Token": e.token(call_id, "home")}
    )
    assert response.json()["status"] == DECLINED
    assert e.client.get("/v1/calls/history").json()["items"][0]["status"] == DECLINED


def test_ice_servers_use_configured_stun_and_env_turn(env: Any) -> None:
    e = env(
        config=make_config(stun_urls=["stun:stun.example.org:3478"]),
        environ={
            "FALLGUARD_TURN_URL": "turn:turn.example.org:3478, turns:turn.example.org:5349",
            "FALLGUARD_TURN_USERNAME": "user",
            "FALLGUARD_TURN_CREDENTIAL": "pass",
        },
    )
    call_id = e.start()["call"]["call_id"]
    ice = e.client.get(f"/v1/calls/{call_id}/ice", headers={"X-Call-Token": e.token(call_id, "home")})
    assert ice.json()["iceServers"] == [
        {"urls": ["stun:stun.example.org:3478"]},
        {"urls": ["turn:turn.example.org:3478", "turns:turn.example.org:5349"],
         "username": "user", "credential": "pass"},
    ]
    assert e.client.get(f"/v1/calls/{call_id}/ice").status_code == 401  # credentials never public


def test_default_ice_config_contacts_no_third_party(env: Any) -> None:
    e = env()  # no STUN urls in the config, no TURN in the environment
    call_id = e.start()["call"]["call_id"]
    ice = e.client.get(f"/v1/calls/{call_id}/ice", headers={"X-Call-Token": e.token(call_id, "home")})
    assert ice.json() == {"iceServers": []}


def test_legacy_pages_redirect_to_healthguard(env: Any) -> None:
    e = env(client=REMOTE)
    home = e.client.get("/home", follow_redirects=False)
    page = e.client.get("/call/abc123", follow_redirects=False)
    assert home.status_code == page.status_code == 307
    assert home.headers["location"] == "http://localhost:3000/giam-sat/thiet-bi-tai-nha"
    assert page.headers["location"] == "http://localhost:3000/giam-sat/thiet-bi-tai-nha?call=abc123"
    assert e.client.get("/static/call.js").status_code == 404


# --------------------------------------------------------------- WebSocket signalling


def assert_rejected(client: TestClient, url: str, code: int = 4401) -> None:
    """The server accepts the socket, then closes it with an application close code."""

    with client.websocket_connect(url) as socket, pytest.raises(WebSocketDisconnect) as closed:
        socket.receive_json()
    assert closed.value.code == code


def recv_state(socket: Any, status: str, limit: int = 20) -> dict[str, Any]:
    """Skip state updates (e.g. media-connected) until the call reaches ``status``."""

    for _ in range(limit):
        message = socket.receive_json()
        if message["type"] == "state" and message["call"]["status"] == status:
            return message
    raise AssertionError(f"call never reached {status}")


def recv_until(socket: Any, kind: str, limit: int = 20) -> dict[str, Any]:
    for _ in range(limit):
        message = socket.receive_json()
        if message["type"] == kind:
            return message
    raise AssertionError(f"no {kind!r} message within {limit}")


def ws_url(call_id: str, token: str) -> str:
    return f"/v1/calls/ws?call_id={call_id}&token={token}"


def test_socket_rejects_bad_tokens_and_finished_calls(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    for url in (
        ws_url(call_id, "junk"),
        ws_url(call_id, e.manager.join_token("other-call", "home")),
        "/v1/calls/ws",
    ):
        assert_rejected(e.client, url)

    e.manager.cancel(call_id)
    with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "caregiver"))) as socket:
        assert socket.receive_json()["call"]["status"] == CANCELLED
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4404


def test_offer_answer_and_ice_are_relayed_only_after_the_call_is_answered(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "caregiver"))) as caregiver:
        joined = caregiver.receive_json()
        assert joined["type"] == "joined" and joined["role"] == "caregiver"
        assert joined["call"]["status"] == RINGING and joined["peers"] == ["caregiver"]

        caregiver.send_json({"type": "offer", "sdp": {"type": "offer", "sdp": "x"}})
        assert caregiver.receive_json() == {"type": "error", "code": "not_active"}  # nobody answered yet

        with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "home"))) as home:
            assert recv_until(home, "joined")["peers"] == ["caregiver", "home"]
            assert recv_until(caregiver, "peer_joined")["role"] == "home"

            e.accept(call_id)
            assert recv_until(caregiver, "state")["call"]["status"] == ACTIVE
            assert recv_until(home, "state")["call"]["status"] == ACTIVE

            home.send_json({"type": "ready"})
            assert recv_until(caregiver, "ready")["from"] == "home"
            caregiver.send_json({"type": "offer", "sdp": {"type": "offer", "sdp": "v=0"}})
            offer = recv_until(home, "offer")
            assert offer["sdp"]["sdp"] == "v=0" and offer["from"] == "caregiver"
            home.send_json({"type": "answer", "sdp": {"type": "answer", "sdp": "a"}})
            assert recv_until(caregiver, "answer")["from"] == "home"
            home.send_json({"type": "ice", "candidate": {"candidate": "candidate:1"}})
            assert recv_until(caregiver, "ice")["candidate"]["candidate"] == "candidate:1"

            caregiver.send_json({"type": "connected"})
            caregiver.send_json({"type": "bye"})
            assert recv_state(home, ENDED)["call"]["end_reason"] == "hangup:caregiver"
            assert recv_state(caregiver, ENDED)["call"]["status"] == ENDED
    row = e.store.get_call(call_id)
    assert row is not None and row["media_connected"] is True and row["status"] == ENDED


def test_unknown_message_types_are_not_relayed(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    e.accept(call_id)
    with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "caregiver"))) as caregiver:
        recv_until(caregiver, "joined")
        with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "home"))) as home:
            recv_until(home, "joined")
            caregiver.send_json({"type": "execute", "cmd": "boom"})  # silently ignored
            caregiver.send_text("not json")
            assert recv_until(caregiver, "error")["code"] == "bad_message"
            caregiver.send_json({"type": "ice", "candidate": {"candidate": "c"}})
            assert recv_until(home, "ice")["from"] == "caregiver"  # nothing else arrived before it


def test_reconnecting_replaces_the_previous_socket_of_that_role(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    token = e.token(call_id, "caregiver")
    with e.client.websocket_connect(ws_url(call_id, token)) as first:
        recv_until(first, "joined")
        with e.client.websocket_connect(ws_url(call_id, token)) as second:
            recv_until(second, "joined")
            assert recv_until(first, "replaced")["type"] == "replaced"


def test_losing_everyone_only_fails_an_active_call_after_the_grace_period(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    e.accept(call_id)
    with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "caregiver"))) as caregiver:
        recv_until(caregiver, "joined")
        with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "home"))) as home:
            recv_until(home, "joined")
        assert recv_until(caregiver, "peer_left")["role"] == "home"
        assert e.manager.get(call_id).orphaned_at is None  # one side is still there  # type: ignore[union-attr]
    deadline = time.time() + 5
    while time.time() < deadline and e.manager.get(call_id).orphaned_at is None:  # type: ignore[union-attr]
        time.sleep(0.02)
    call = e.manager.get(call_id)
    assert call.status == ACTIVE and call.orphaned_at is not None  # type: ignore[union-attr]

    assert e.manager.expire(now=time.time() + 5) == []  # still inside the 15 s grace
    failed = e.manager.expire(now=time.time() + 16)
    assert [(c.status, c.end_reason) for c in failed] == [(FAILED, "disconnected")]


def test_rejoining_within_the_grace_period_keeps_the_call_alive(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    e.accept(call_id)
    token = e.token(call_id, "caregiver")
    with e.client.websocket_connect(ws_url(call_id, token)) as first:
        recv_until(first, "joined")
    deadline = time.time() + 5
    while time.time() < deadline and e.manager.get(call_id).orphaned_at is None:  # type: ignore[union-attr]
        time.sleep(0.02)
    assert e.manager.get(call_id).orphaned_at is not None  # type: ignore[union-attr]

    with e.client.websocket_connect(ws_url(call_id, token)) as again:  # the page reconnected
        recv_until(again, "joined")
        assert e.manager.get(call_id).orphaned_at is None  # type: ignore[union-attr]
        assert e.manager.expire(now=time.time() + 600) == []  # grace no longer applies


def test_grace_applies_only_to_active_calls() -> None:
    manager, clock, _ = make_manager(reconnect_grace_seconds=5)
    call, _ = manager.create("E")
    manager.orphan(call.call_id)  # ringing: ignored, the ring timeout governs it
    assert manager.get(call.call_id).orphaned_at is None  # type: ignore[union-attr]
    manager.accept(call.call_id)
    manager.orphan(call.call_id)
    first_stamp = manager.get(call.call_id).orphaned_at  # type: ignore[union-attr]
    clock.now += 3
    manager.orphan(call.call_id)  # asking again must not restart the countdown
    assert manager.get(call.call_id).orphaned_at == first_stamp  # type: ignore[union-attr]
    clock.now += 3
    assert [c.end_reason for c in manager.expire()] == ["disconnected"]


# ---------------------------------------------------------------- home device channel


def test_device_receives_incoming_calls_with_its_own_token(env: Any) -> None:
    e = env()
    with e.client.websocket_connect("/v1/calls/device/ws") as device:
        assert device.receive_json() == {"type": "hello", "ringing": [], "missed": []}
        assert e.client.get("/v1/calls/status").json()["devices_online"] == 1

        started = e.start()
        incoming = recv_until(device, "incoming")
        call_id = started["call"]["call_id"]
        assert incoming["call"]["event_id"] == "FALL-1" and started["device_online"] is True
        # the device gets a *home* token: it can answer, but cannot act as the caregiver
        e.manager.signer.verify(incoming["join_token"], kind="join", subject=call_id, roles=("home",))
        assert e.client.post(
            f"/v1/calls/{call_id}/accept", headers={"X-Call-Token": incoming["join_token"]}
        ).status_code == 200
        closed = recv_until(device, "call_closed")
        assert (closed["call_id"], closed["status"]) == (call_id, ACTIVE)
    assert e.client.get("/v1/calls/status").json()["devices_online"] == 0


def test_a_device_that_connects_later_still_rings(env: Any) -> None:
    e = env()
    started = e.start()
    assert started["device_online"] is False  # nobody home yet; it keeps ringing until timeout
    with e.client.websocket_connect("/v1/calls/device/ws") as device:
        hello = device.receive_json()
        assert [r["call"]["call_id"] for r in hello["ringing"]] == [started["call"]["call_id"]]
        assert hello["ringing"][0]["join_token"]


def test_device_authentication(env: Any) -> None:
    remote = env(client=REMOTE)  # no device token configured: loopback only
    assert_rejected(remote.client, "/v1/calls/device/ws")

    guarded = env(client=REMOTE, environ={"FALLGUARD_HOME_DEVICE_TOKEN": "tablet-secret"})
    assert_rejected(guarded.client, "/v1/calls/device/ws?token=wrong")
    with guarded.client.websocket_connect("/v1/calls/device/ws?token=tablet-secret") as device:
        assert device.receive_json()["type"] == "hello"


def test_dashboard_hub_sees_call_state_and_device_presence(env: Any) -> None:
    e = env()
    seen: list[dict[str, Any]] = []
    e.application.state.event_hub.publish = seen.append  # type: ignore[method-assign]
    call_id = e.start()["call"]["call_id"]
    e.manager.cancel(call_id)
    assert [m["call"]["status"] for m in seen if m["type"] == "call"] == [RINGING, CANCELLED]


# ------------------------------------------------- unanswered calls keep escalating


def test_a_missed_call_tells_caregivers_and_escalation_continues(env: Any) -> None:
    e = env()
    event = e.store.get_event("FALL-1")
    e.alerts.notify_confirmed(event or {})  # starts escalation tracking, like a real alert
    call_id = e.start()["call"]["call_id"]

    changed = e.manager.expire(now=time.time() + 31)
    e.flush()

    assert [c.status for c in changed] == [MISSED]
    assert "không trả lời" in e.telegram.texts[-1]["text"]
    assert e.telegram.texts[-1]["markup"] == alert_keyboard("FALL-1")  # ack buttons still offered
    assert e.alerts.manager.get("FALL-1").pending is True  # type: ignore[union-attr]
    assert e.manager.get(call_id).status == MISSED  # type: ignore[union-attr]
    assert [a.step for a in e.alerts.tick(now=time.time() + 61)] == [1]  # reminders keep coming


def test_a_declined_call_is_reported_too(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    e.client.post(f"/v1/calls/{call_id}/decline", headers={"X-Call-Token": e.token(call_id, "home")})
    e.flush()
    assert "từ chối" in e.telegram.texts[-1]["text"]


def test_quiet_when_telegram_is_off(env: Any) -> None:
    class Off:
        enabled = False

    e = env(telegram=Off())
    e.start()
    assert e.manager.expire(now=time.time() + 100)[0].status == MISSED  # no crash, nothing sent
    e.flush()


# ------------------------------------------------------------------ Telegram button


def test_keyboard_defaults_are_unchanged_and_the_call_row_is_a_url_button() -> None:
    assert alert_keyboard("E1") == {
        "inline_keyboard": [[
            {"text": "✅ Đã kiểm tra", "callback_data": "ack:E1"},
            {"text": "❌ Cảnh báo giả", "callback_data": "false:E1"},
        ]]
    }
    rows = alert_keyboard("E1", "https://fg.example.org/call/start#e=E1")["inline_keyboard"]
    assert rows[0] == [{"text": "📹 Gọi video", "url": "https://fg.example.org/call/start#e=E1"}]
    assert len(rows) == 2
    assert alert_keyboard("E1", "https://x", with_ack=False)["inline_keyboard"] == [
        [{"text": "📹 Gọi video", "url": "https://x"}]
    ]


def test_first_alert_carries_a_signed_call_link_when_a_public_https_url_is_set(env: Any) -> None:
    e = env(environ={"FALLGUARD_PUBLIC_URL": "https://fg.example.org/"})
    event = e.store.get_event("FALL-1") or {}
    e.alerts.notify_confirmed(event)

    rows = e.telegram.notifications[0]["markup"]["inline_keyboard"]
    url = rows[0][0]["url"]
    assert url.startswith("https://fg.example.org/call/start#e=FALL-1&t=")
    token = url.split("&t=")[1]
    e.manager.signer.verify(token, kind="start", subject="FALL-1")  # valid for this event only
    with pytest.raises(TokenError):
        e.manager.signer.verify(token, kind="start", subject="FALL-2")
    assert rows[1][0]["callback_data"] == "ack:FALL-1"  # escalation buttons are kept


def test_call_button_alone_when_escalation_is_off(env: Any) -> None:
    e = env(config=make_config(escalation=False), environ={"FALLGUARD_PUBLIC_URL": "https://fg.example.org"})
    e.alerts.notify_confirmed(e.store.get_event("FALL-1") or {})
    rows = e.telegram.notifications[0]["markup"]["inline_keyboard"]
    assert len(rows) == 1 and rows[0][0]["text"] == "📹 Gọi video"


@pytest.mark.parametrize("url", [None, "http://fg.example.org", "http://192.168.1.5:8000", ""])
def test_no_call_button_without_a_public_https_url(env: Any, url: str | None) -> None:
    environ = {"FALLGUARD_PUBLIC_URL": url} if url is not None else {}
    e = env(config=make_config(escalation=False), environ=environ)
    e.alerts.notify_confirmed(e.store.get_event("FALL-1") or {})
    assert e.telegram.notifications[0]["markup"] is None  # Telegram rejects local URLs


def test_no_call_button_when_calls_are_disabled(env: Any) -> None:
    e = env(config=make_config(enabled=False, escalation=False),
            environ={"FALLGUARD_PUBLIC_URL": "https://fg.example.org"})
    e.alerts.notify_confirmed(e.store.get_event("FALL-1") or {})
    assert e.telegram.notifications[0]["markup"] is None


def test_remote_caregiver_can_follow_the_telegram_link_end_to_end(env: Any) -> None:
    e = env(client=REMOTE, environ={"FALLGUARD_PUBLIC_URL": "https://fg.example.org"})
    e.alerts.notify_confirmed(e.store.get_event("FALL-1") or {})
    token = e.telegram.notifications[0]["markup"]["inline_keyboard"][0][0]["url"].split("&t=")[1]

    created = e.client.post("/v1/calls", json={"event_id": "FALL-1", "start_token": token}).json()
    call_id = created["call"]["call_id"]
    path, _, fragment = created["caregiver_url"].partition("#t=")
    assert path == f"/call/{call_id}"
    page = e.client.get(path, follow_redirects=False)
    assert page.status_code == 307  # the join token remains in the browser fragment
    assert page.headers["location"].endswith(f"/giam-sat/thiet-bi-tai-nha?call={call_id}")
    e.manager.signer.verify(fragment, kind="join", subject=call_id, roles=("caregiver",))


# ---------------------------------------------------------------------- persistence


def test_call_history_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "calls.db"
    store = SQLiteEventStore(path)
    manager = CallManager(CallsConfig(enabled=True), TokenSigner("s"), store=store)
    call, _ = manager.create("FALL-9")
    manager.accept(call.call_id)
    manager.hangup(call.call_id, "home")
    store.close()

    reopened = SQLiteEventStore(path)
    history = reopened.list_calls()
    assert [(c["event_id"], c["status"]) for c in history] == [("FALL-9", ENDED)]
    assert reopened.list_calls(event_id="OTHER") == []
    reopened.close()


# ------------------------------------------------------------------- stability fixes


def test_rooms_leave_reports_whether_the_socket_was_still_current() -> None:
    import asyncio

    from fallguard.calls import CallRooms

    rooms = CallRooms()
    loop = asyncio.new_event_loop()
    try:
        old, new = Member(loop), Member(loop)
        rooms.join("c", "home", old)
        assert rooms.join("c", "home", new) is old  # the newer socket replaces it
        assert rooms.leave("c", "home", old) == (False, False)  # stale socket: nothing removed
        assert rooms.peers("c") == ["home"]
        assert rooms.leave("c", "home", new) == (True, True)
        assert rooms.peers("c") == []
    finally:
        loop.close()


def test_replacing_a_socket_does_not_announce_a_false_peer_left(env: Any) -> None:
    e = env()
    call_id = e.start()["call"]["call_id"]
    e.accept(call_id)
    with e.client.websocket_connect(ws_url(call_id, e.token(call_id, "caregiver"))) as caregiver:
        recv_until(caregiver, "joined")
        token = e.token(call_id, "home")
        with e.client.websocket_connect(ws_url(call_id, token)) as first:
            recv_until(first, "joined")
            assert recv_until(caregiver, "peer_joined")["role"] == "home"
            with e.client.websocket_connect(ws_url(call_id, token)) as second:  # e.g. page reload
                recv_until(second, "joined")
                assert recv_until(first, "replaced")["type"] == "replaced"
                assert recv_until(caregiver, "peer_joined")["role"] == "home"
                second.send_json({"type": "ice", "candidate": {"candidate": "c"}})
                # the very next thing the caregiver sees is the new peer's data, not "peer_left"
                assert recv_until(caregiver, "ice")["from"] == "home"


def test_calls_left_open_by_a_previous_run_are_closed_at_startup(tmp_path: Path) -> None:
    path = tmp_path / "restart.db"
    store = SQLiteEventStore(path)
    clock = Clock(now=2_000_000_000.0)

    def manager_for(db: SQLiteEventStore) -> CallManager:
        return CallManager(CallsConfig(enabled=True), TokenSigner("s"), store=db, clock=clock)

    done_run = manager_for(store)  # a call that finished normally
    done, _ = done_run.create("FALL-0")
    done_run.cancel(done.call_id)
    ringing, _ = manager_for(store).create("FALL-1")  # process 2 dies while it rings
    active_run = manager_for(store)
    active, _ = active_run.create("FALL-2")  # process 3 dies mid-call
    active_run.accept(active.call_id)
    store.close()

    reopened = SQLiteEventStore(path)
    clock.now += 90
    fresh = manager_for(reopened)
    assert fresh.recover_stale() == 2
    rows = {c: reopened.get_call(c) for c in (done.call_id, ringing.call_id, active.call_id)}
    assert rows[done.call_id]["status"] == CANCELLED  # type: ignore[index]
    assert (rows[ringing.call_id]["status"], rows[ringing.call_id]["end_reason"]) == (  # type: ignore[index]
        FAILED, "server_restart")
    assert (rows[active.call_id]["status"], rows[active.call_id]["duration_seconds"]) == (  # type: ignore[index]
        FAILED, 90.0)
    assert fresh.recover_stale() == 0  # idempotent
    assert fresh.create("FALL-4")[1] is False  # the room is free for a new call
    reopened.close()


def test_finished_calls_are_dropped_from_memory_but_kept_in_history() -> None:
    manager, clock, store = make_manager()
    call, _ = manager.create("E")
    manager.cancel(call.call_id)
    clock.now += 3599
    manager.expire()
    assert manager.get(call.call_id) is not None
    clock.now += 2
    manager.expire()
    assert manager.get(call.call_id) is None
    assert store.get_call(call.call_id)["status"] == CANCELLED  # type: ignore[index]
    assert manager.history()[0]["call_id"] == call.call_id


def test_a_slow_telegram_never_delays_the_decline_response(env: Any) -> None:
    class SlowTelegram(RecordingTelegram):
        def send_text(self, text: str, *, chat_ids: Any = None, reply_markup: Any = None) -> None:
            time.sleep(1.0)
            super().send_text(text, chat_ids=chat_ids, reply_markup=reply_markup)

    e = env(telegram=SlowTelegram())
    call_id = e.start()["call"]["call_id"]
    started = time.perf_counter()
    response = e.client.post(
        f"/v1/calls/{call_id}/decline", headers={"X-Call-Token": e.token(call_id, "home")}
    )
    elapsed = time.perf_counter() - started
    assert response.status_code == 200 and elapsed < 0.8, elapsed
    e.flush()
    assert "từ chối" in e.telegram.texts[-1]["text"]  # still delivered, just not on the request


def test_a_failing_notifier_does_not_break_the_call_state_machine(env: Any) -> None:
    class Broken(RecordingTelegram):
        def send_text(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("telegram is down")

    e = env(telegram=Broken())
    call_id = e.start()["call"]["call_id"]
    response = e.client.post(
        f"/v1/calls/{call_id}/decline", headers={"X-Call-Token": e.token(call_id, "home")}
    )
    e.flush()
    assert response.status_code == 200
    assert e.manager.get(call_id).status == DECLINED  # type: ignore[union-attr]
    assert e.start()["call"]["call_id"] != call_id  # and a new call can be placed


def test_sixty_second_deadline_rejects_late_answer_and_persists_missed() -> None:
    clock = Clock()
    store = SQLiteEventStore(":memory:")
    manager = CallManager(CallsConfig(enabled=True), TokenSigner("deadline", clock=clock),
                          store=store, clock=clock)
    call, _ = manager.create("DEADLINE-TEST")
    assert manager.config.ring_timeout_seconds == 60
    assert call.ring_deadline_at == call.created_at + 60
    assert call.public()["ring_deadline_at"] is not None
    clock.now += 59.999
    assert manager.expire() == []
    clock.now += 0.001
    with pytest.raises(InvalidTransition):
        manager.accept(call.call_id)
    assert manager.get(call.call_id).status == MISSED
    assert store.get_call(call.call_id)["status"] == MISSED
    assert manager.expire() == []
    store.close()
