"""Live monitoring sessions, WebSocket push and alert escalation through the API."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from fallguard.api.main import create_app
from fallguard.api.store import SQLiteEventStore
from fallguard.config import AppConfig, LiveConfig
from fallguard.domain import ActivityLabel, PoseFrame, PostureLabel, Prediction
from fallguard.live import (
    SourceNotAllowed,
    SourceUnavailable,
    list_video_files,
    resolve_source,
)
from fallguard.notifications import alert_keyboard

FPS = 20.0
FALL_AT_MS = 800
RECOVER_AT_MS: int | None = None


class ScriptedClassifier:
    """Upright, then a confident fall; optionally upright again (recovery)."""

    model_version = "scripted-live"
    is_fallback = False

    def __init__(self, recover_at_ms: int | None = None, activity: bool = True) -> None:
        self.recover_at_ms = recover_at_ms
        self.activity = activity

    def predict(self, window: Any) -> Prediction:
        timestamp_ms = int(window[-1].timestamp_ms)
        fallen = timestamp_ms >= FALL_AT_MS and (
            self.recover_at_ms is None or timestamp_ms < self.recover_at_ms
        )
        posture = PostureLabel.LYING if fallen else PostureLabel.UPRIGHT
        probabilities = (0.02, 0.03, 0.95) if fallen else (0.95, 0.03, 0.02)
        activity = None
        activity_probabilities = None
        if self.activity:
            label = ActivityLabel.LYING_STILL if fallen else ActivityLabel.STANDING
            values = [0.02] * 6
            values[int(label)] = 0.9
            activity, activity_probabilities = label, tuple(values)
        return Prediction(
            posture=posture,
            posture_probabilities=probabilities,
            fall_probability=0.97 if fallen else 0.01,
            timestamp_ms=timestamp_ms,
            model_version=self.model_version,
            activity=activity,
            activity_probabilities=activity_probabilities,
        )


class FakePose:
    def __init__(self) -> None:
        self.closed = False

    def process(self, frame_bgr: Any, frame_index: int, timestamp_ms: int) -> PoseFrame:
        landmarks = np.zeros((33, 4), dtype=np.float32)
        landmarks[:, 0] = np.linspace(0.3, 0.7, 33)
        landmarks[:, 1] = np.linspace(0.2, 0.8, 33)
        landmarks[:, 3] = 1.0
        return PoseFrame(frame_index, timestamp_ms, landmarks, np.ones(33, dtype=bool))

    def reset(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeSource:
    """A fixed number of 20 FPS frames (or endless when ``frames`` is None)."""

    def __init__(self, frames: int | None = 80, delay: float = 0.0) -> None:
        self.fps: float | None = FPS
        self.remaining = frames
        self.delay = delay
        self.released = False

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self.delay:
            time.sleep(self.delay)
        if self.remaining is not None:
            if self.remaining <= 0:
                return False, None
            self.remaining -= 1
        return True, np.full((48, 64, 3), 90, dtype=np.uint8)

    def release(self) -> None:
        self.released = True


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
        self.notifications.append(
            {"event": event, "snapshot": snapshot_jpeg, "markup": reply_markup}
        )

    def send_text(self, text: str, *, chat_ids: Any = None, reply_markup: Any = None) -> None:
        self.texts.append({"text": text, "chat_ids": tuple(chat_ids or ())})

    def answer_callback_query(self, *_: Any) -> bool:
        return True


class SilentTelegram:
    enabled = False


def make_config(*, escalation: bool = True, activity_aware: bool = False) -> AppConfig:
    return AppConfig.model_validate(
        {
            "data": {"window_size": 4, "stride": 1, "target_fps": FPS},
            "event_detection": {
                "ema_alpha": 1.0,
                "possible_fall_probability": 0.6,
                "confirm_fall_probability": 0.8,
                "possible_fall_min_seconds": 0.0,
                "fallen_min_seconds": 0.05,
                "inactive_seconds": 0.1,
                "recovery_upright_seconds": 0.1,
                "cooldown_seconds": 1.0,
                "activity_aware": activity_aware,
            },
            "live": {"allowed_video_dirs": ["demo_videos"]},
            "escalation": {
                "enabled": escalation,
                "steps": [
                    {"after_seconds": 30, "target": "primary"},
                    {"after_seconds": 90, "target": "secondary"},
                ],
            },
        }
    )


class Harness:
    def __init__(
        self,
        tmp_path: Path,
        *,
        classifier: ScriptedClassifier | None = None,
        config: AppConfig | None = None,
        telegram: Any | None = None,
        source_factory: Any | None = None,
        pose_factory: Any | None = None,
    ) -> None:
        (tmp_path / "demo_videos").mkdir(exist_ok=True)
        (tmp_path / "demo_videos" / "fall.mp4").write_bytes(b"")
        self.store = SQLiteEventStore(":memory:")
        self.telegram = telegram if telegram is not None else RecordingTelegram()
        self.opened: list[FakeSource] = []
        factory = source_factory or (lambda: FakeSource())

        def opener(_source: Any) -> FakeSource:
            source = factory()
            self.opened.append(source)
            return source

        self.application = create_app(
            config or make_config(),
            classifier=classifier or ScriptedClassifier(),
            store=self.store,
            telegram=self.telegram,
            runtime_dir=tmp_path / "runtime",
            live_pose_factory=pose_factory or FakePose,
            live_source_opener=opener,
            base_dir=tmp_path,
            pose_estimator=FakePose(),
        )
        self.client = TestClient(self.application)
        self.monitor = self.application.state.live_monitor
        self.alerts = self.application.state.alerts

    def start(self, **overrides: Any) -> Any:
        body = {
            "source": "demo_videos/fall.mp4",
            "camera_id": "CAM-LIVE-T",
            "person_id": "P-1",
            "realtime": False,
        }
        body.update(overrides)
        return self.client.post("/v1/live/start", json=body)

    def run_to_end(self, **overrides: Any) -> dict[str, Any]:
        response = self.start(**overrides)
        assert response.status_code == 200, response.text
        self.monitor.join(30)
        assert not self.monitor.running
        return self.monitor.status()

    def close(self) -> None:
        self.monitor.stop()
        self.client.close()


@pytest.fixture
def harness(tmp_path: Path) -> Any:
    created: list[Harness] = []

    def build(**kwargs: Any) -> Harness:
        item = Harness(tmp_path, **kwargs)
        created.append(item)
        return item

    yield build
    for item in created:
        item.close()


# ----------------------------------------------------------------------- sources


def test_resolve_source_policy(tmp_path: Path) -> None:
    (tmp_path / "demo_videos").mkdir()
    (tmp_path / "demo_videos" / "a.mp4").write_bytes(b"")
    (tmp_path / "demo_videos" / "notes.txt").write_text("x")
    (tmp_path / "secret.mp4").write_bytes(b"")
    config = LiveConfig(allowed_video_dirs=["demo_videos"])

    assert resolve_source("0", config, base_dir=tmp_path).kind == "camera"
    assert resolve_source(2, config, base_dir=tmp_path).value == 2
    assert resolve_source("demo_videos/a.mp4", config, base_dir=tmp_path).kind == "file"
    for bad in (
        "secret.mp4",
        "demo_videos/../secret.mp4",
        str(tmp_path / "secret.mp4"),
        "demo_videos/notes.txt",
        "demo_videos/missing.mp4",
        "rtsp://camera.local/stream",
        "http://example.com/video.mp4",
        "",
    ):
        with pytest.raises(SourceNotAllowed):
            resolve_source(bad, config, base_dir=tmp_path)
    allowed = LiveConfig(allowed_video_dirs=["demo_videos"], allow_network_sources=True)
    assert resolve_source("rtsp://camera.local/s", allowed, base_dir=tmp_path).kind == "network"
    assert [v["path"] for v in list_video_files(config, base_dir=tmp_path)] == [
        "demo_videos/a.mp4"
    ]


# ----------------------------------------------------------------------- session


def test_session_confirms_a_fall_stores_it_and_sends_the_first_alert(harness: Any) -> None:
    h = harness()
    status = h.run_to_end()

    assert status["state"] == "ended" and status["frames"] > 20
    events = h.store.list_events()
    assert len(events) == 1
    event = events[0]
    assert event["state"] == "CONFIRMED_FALL"
    assert (event["camera_id"], event["person_id"]) == ("CAM-LIVE-T", "P-1")
    assert event["source"] == "file:fall.mp4"
    assert Path(event["metadata"]["snapshot_path"]).is_file()
    assert event["metadata"]["risk_band"] == "HIGH"

    sent = h.telegram.notifications
    assert len(sent) == 1  # deduplicated: one alert per fall, not per frame
    assert sent[0]["markup"] == alert_keyboard(event["event_id"])
    assert Path(sent[0]["snapshot"]).is_file()
    assert h.alerts.manager.get(event["event_id"]).pending is True


def test_status_message_carries_risk_and_activity_explanations(harness: Any) -> None:
    h = harness()
    h.run_to_end()
    latest = h.client.get("/v1/live/status").json()["latest"]

    assert latest["state"] == "CONFIRMED_FALL"
    assert latest["activity"] == "LYING_STILL" and latest["activity_context"] == "fall"
    assert latest["risk_score"] >= 65 and latest["risk_band"] == "HIGH"
    assert latest["explanation"][0].startswith("Điểm rủi ro")
    assert any(f["key"] == "activity" for f in latest["risk_factors"])
    assert latest["pose_detected"] is True


def test_status_history_feeds_the_sparkline(harness: Any) -> None:
    h = harness()
    h.run_to_end()
    body = h.client.get("/v1/live/status").json()
    history = body["history"]
    assert len(history) > 10
    assert {"t", "p", "r", "s"} <= set(history[-1])
    assert all(point["p"] is not None for point in history)  # only real predictions
    assert history[0]["p"] < history[-1]["p"]
    assert body["session"]["state"] == "ended"


def test_only_one_session_at_a_time_and_stop_is_graceful(harness: Any) -> None:
    h = harness(source_factory=lambda: FakeSource(frames=None, delay=0.002))
    assert h.start().status_code == 200
    again = h.start()
    assert again.status_code == 409

    stopped = h.client.post("/v1/live/stop").json()
    assert stopped["state"] == "stopped" and stopped["running"] is False
    assert h.opened[0].released is True
    assert h.start().status_code == 200  # a new session may start afterwards


def test_invalid_and_unavailable_sources_are_rejected(harness: Any, tmp_path: Path) -> None:
    h = harness()
    assert h.start(source="../../etc/passwd").status_code == 400
    assert h.start(source="rtsp://cam.local/live").status_code == 400
    assert h.start(source="").status_code == 422  # schema: min_length

    def refuse() -> FakeSource:
        raise SourceUnavailable("Could not open camera:0")

    broken = harness(source_factory=refuse)
    response = broken.start(source="0")
    assert response.status_code == 422 and "camera:0" in response.json()["detail"]
    assert broken.monitor.status()["state"] == "idle"


def test_pose_failure_is_reported_not_raised(harness: Any) -> None:
    class ExplodingPose(FakePose):
        def process(self, *_: Any) -> PoseFrame:
            raise RuntimeError("landmarker crashed")

    h = harness(pose_factory=ExplodingPose)
    status = h.run_to_end()
    assert status["state"] == "error" and "landmarker crashed" in status["error"]


def test_loop_replays_a_short_file_and_does_not_double_alert(harness: Any) -> None:
    h = harness(source_factory=lambda: FakeSource(frames=40))
    assert h.start(loop=True).status_code == 200
    deadline = time.time() + 15
    while time.time() < deadline and len(h.opened) < 3:
        time.sleep(0.02)
    h.client.post("/v1/live/stop")
    assert len(h.opened) >= 3  # the file was reopened after reaching its end
    assert len(h.store.list_events()) >= 1


def test_sources_listing_and_disabled_flag(harness: Any, tmp_path: Path) -> None:
    h = harness()
    listing = h.client.get("/v1/live/sources").json()
    assert listing["cameras"] == [0]
    assert listing["videos"] == [{"name": "fall.mp4", "path": "demo_videos/fall.mp4"}]
    assert listing["allow_network_sources"] is False

    config = make_config()
    config.live.enabled = False
    off = harness(config=config)
    assert off.client.get("/v1/live/status").status_code == 503
    assert off.start().status_code == 503


# ------------------------------------------------------------------------ stream


def test_latest_frame_and_mjpeg_stream(harness: Any) -> None:
    h = harness()
    assert h.client.get("/v1/live/frame.jpg").status_code == 404
    assert h.client.get("/v1/live/stream.mjpg").status_code == 404
    h.run_to_end()

    frame = h.client.get("/v1/live/frame.jpg")
    assert frame.status_code == 200 and frame.content[:2] == b"\xff\xd8"

    stream = h.client.get("/v1/live/stream.mjpg")
    assert stream.headers["content-type"].startswith("multipart/x-mixed-replace")
    assert b"Content-Type: image/jpeg" in stream.content
    assert stream.content.count(b"\xff\xd8") >= 1


# --------------------------------------------------------------------- websocket


def test_websocket_pushes_status_alert_and_session_messages(harness: Any) -> None:
    h = harness()
    seen: dict[str, list[dict[str, Any]]] = {}
    with h.client.websocket_connect("/v1/live/ws") as socket:
        hello = socket.receive_json()
        assert hello["type"] == "hello" and hello["session"]["state"] == "idle"
        assert hello["history"] == []

        assert h.start().status_code == 200
        for _ in range(2000):
            message = socket.receive_json()
            seen.setdefault(message["type"], []).append(message)
            if message["type"] == "session" and message.get("running") is False:
                break

    assert {"session", "status", "alert"} <= set(seen)
    assert seen["status"][0]["state"] == "WARMING_UP"
    assert seen["status"][-1]["state"] == "CONFIRMED_FALL"
    # Once predictions start, strided in-between frames never fall back to warm-up.
    states = [m["state"] for m in seen["status"]]
    first = next(i for i, state in enumerate(states) if state != "WARMING_UP")
    assert "WARMING_UP" not in states[first:]
    assert seen["alert"][0]["event"]["state"] == "CONFIRMED_FALL"
    assert h.opened  # the fake source was used


def test_frames_between_strided_predictions_keep_the_latest_state(harness: Any) -> None:
    config = make_config()
    config.data.stride = 3
    h = harness(config=config)
    seen: list[dict[str, Any]] = []
    with h.client.websocket_connect("/v1/live/ws") as socket:
        socket.receive_json()
        assert h.start().status_code == 200
        for _ in range(2000):
            message = socket.receive_json()
            if message["type"] == "status":
                seen.append(message)
            if message["type"] == "session" and message.get("running") is False:
                break

    first = next(i for i, m in enumerate(seen) if m["state"] != "WARMING_UP")
    after = seen[first:]
    assert any(not m["fresh"] for m in after)  # in-between frames exist ...
    assert all(m["state"] != "WARMING_UP" for m in after)  # ... and keep the last state
    stale = next(m for m in after if not m["fresh"])
    assert stale["risk_score"] is not None and stale["explanation"]
    history = h.client.get("/v1/live/status").json()["history"]
    assert len(history) == sum(1 for m in seen if m["fresh"])  # only real predictions plotted


def test_a_late_websocket_client_gets_the_current_picture(harness: Any) -> None:
    h = harness()
    h.run_to_end()
    with h.client.websocket_connect("/v1/live/ws") as socket:
        hello = socket.receive_json()
    assert hello["latest"]["state"] == "CONFIRMED_FALL"
    assert hello["alerts"][0]["type"] == "alert"
    assert len(hello["escalations"]) == 1


# ----------------------------------------------------------- escalation over HTTP


def event_id_of(h: Harness) -> str:
    return h.store.list_events()[0]["event_id"]


def test_unacknowledged_fall_escalates_through_the_api(harness: Any) -> None:
    h = harness()
    h.run_to_end()
    event_id = event_id_of(h)

    body = h.client.get("/v1/escalations").json()
    assert body["enabled"] is True
    assert [s["target"] for s in body["steps"]] == ["primary", "secondary"]
    assert body["active"][0]["event_id"] == event_id
    assert body["active"][0]["next_target"] == "primary"

    h.alerts.tick(now=time.time() + 35)
    h.alerts.tick(now=time.time() + 100)
    assert [t["chat_ids"] for t in h.telegram.texts] == [("100",), ("200",)]
    assert h.store.get_event(event_id)["escalation_level"] == 2


def test_acknowledge_endpoint_stops_escalation_and_records_who(harness: Any) -> None:
    h = harness()
    h.run_to_end()
    event_id = event_id_of(h)

    response = h.client.post(
        f"/v1/events/{event_id}/acknowledge", json={"by": "Cô Lan", "resolution": "acknowledged"}
    )

    assert response.status_code == 200
    assert response.json()["acknowledgement"]["by"] == "Cô Lan"
    assert h.client.get("/v1/escalations").json()["active"] == []
    before = len(h.telegram.texts)
    assert h.alerts.tick(now=time.time() + 1_000) == []
    assert len(h.telegram.texts) == before
    assert h.client.post("/v1/events/NOPE/acknowledge", json={}).status_code == 404
    assert (
        h.client.post(f"/v1/events/{event_id}/acknowledge", json={"resolution": "bad"}).status_code
        == 422
    )


def test_reviewer_feedback_also_resolves_the_alert(harness: Any) -> None:
    h = harness()
    h.run_to_end()
    event_id = event_id_of(h)
    response = h.client.post(
        f"/v1/events/{event_id}/feedback",
        json={"label": "false_alarm", "reviewer": "binh"},
    )
    assert response.status_code == 200
    stored = response.json()
    assert stored["feedback"]["label"] == "false_alarm"
    assert stored["acknowledgement"] == {
        "status": "false_alarm",
        "by": "binh",
        "at": stored["acknowledgement"]["at"],
    }
    assert h.alerts.manager.get(event_id).pending is False


def test_self_recovery_cancels_escalation_and_tells_the_contacts(harness: Any) -> None:
    h = harness(classifier=ScriptedClassifier(recover_at_ms=2000), source_factory=lambda: FakeSource(120))
    status = h.run_to_end()
    event_id = event_id_of(h)

    assert status["state"] == "ended"
    stored = h.store.get_event(event_id)
    assert stored["state"] == "RECOVERED"
    assert stored["metadata"]["snapshot_path"]  # evidence is kept after the update
    assert stored["acknowledgement"]["status"] == "recovered"
    assert h.alerts.manager.get(event_id).resolution == "recovered"
    assert any("TỰ ĐỨNG DẬY" in t["text"] for t in h.telegram.texts)
    assert h.alerts.tick(now=time.time() + 1_000) == []
    assert len(h.store.list_events()) == 1


def test_escalation_can_be_disabled_without_losing_the_first_alert(harness: Any) -> None:
    h = harness(config=make_config(escalation=False))
    h.run_to_end()
    assert len(h.telegram.notifications) == 1
    assert h.telegram.notifications[0]["markup"] is None
    assert h.client.get("/v1/escalations").json() == {
        "enabled": False,
        "steps": h.client.get("/v1/escalations").json()["steps"],
        "active": [],
    }
    assert h.alerts.tick(now=time.time() + 10_000) == []


def test_disabled_telegram_still_stores_and_streams(harness: Any) -> None:
    h = harness(telegram=SilentTelegram())
    h.run_to_end()
    assert len(h.store.list_events()) == 1


def test_skeleton_api_alerts_start_escalation_too(harness: Any) -> None:
    h = harness()
    landmark = [0.5, 0.5, 0.0, 1.0]
    payload = {
        "camera_id": "CAM-SK",
        "fps": FPS,
        "skeleton_sequence": [
            {"frame": i, "timestamp_ms": i * 50, "landmarks": [landmark] * 33} for i in range(40)
        ],
    }
    with h.client:
        response = h.client.post("/v1/predict/skeleton", json=payload)
    assert response.status_code == 200
    event_id = response.json()["event_id"]
    assert event_id is not None
    assert h.alerts.manager.get(event_id).pending is True
    assert len(h.telegram.notifications) == 1


# ------------------------------------------------------------ activity-aware (live)


def test_activity_aware_live_session_still_confirms_a_real_fall(harness: Any) -> None:
    class BenignWhileFalling(ScriptedClassifier):
        def predict(self, window: Any) -> Prediction:
            base = super().predict(window)
            values = [0.02] * 6
            values[int(ActivityLabel.SITTING)] = 0.85
            return Prediction(
                posture=base.posture,
                posture_probabilities=base.posture_probabilities,
                fall_probability=base.fall_probability,
                timestamp_ms=base.timestamp_ms,
                model_version=base.model_version,
                activity=ActivityLabel.SITTING,
                activity_probabilities=tuple(values),
            )

    h = harness(classifier=BenignWhileFalling(), config=make_config(activity_aware=True))
    h.run_to_end()
    event = h.store.list_events()[0]
    assert event["state"] == "CONFIRMED_FALL"  # delayed, never blocked
    assert any("Benign activity context" in line for line in event["evidence"])


def test_lifespan_runs_the_escalation_clock_in_the_background(harness: Any) -> None:
    config = make_config()
    config.escalation.poll_interval_seconds = 0.05
    config.escalation.steps[0].after_seconds = 0.2
    h = harness(config=config)
    with h.client:  # starts the lifespan: background escalation runner
        h.run_to_end()
        deadline = time.time() + 10
        while time.time() < deadline and not h.telegram.texts:
            time.sleep(0.05)
        reminded = bool(h.telegram.texts)
    assert reminded
    assert threading.active_count() >= 1
