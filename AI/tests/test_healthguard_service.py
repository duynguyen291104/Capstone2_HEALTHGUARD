import base64
from pathlib import Path
import threading
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import numpy as np
import pytest

import healthguard_service
from healthguard_service import create_app

KEY = "fake-service-key-for-automated-testing"
HEADERS = {"X-FallGuard-Key": KEY}


def test_service_rejects_untrusted_clients():
    with TestClient(create_app(KEY)) as client:
        assert client.get("/health").status_code == 403
        assert client.get("/health", headers=HEADERS).status_code == 200


@pytest.mark.parametrize(("poses", "predictions"), [(0, 10), (1, 10), (15, 0)])
def test_missing_pose_evidence_is_inconclusive(poses, predictions):
    result = SimpleNamespace(pose_frame_count=poses, sampled_frame_count=100,
                             prediction_count=predictions, timeline=[], events=[])
    assert healthguard_service.video_assessment(result) == {
        "outcome": "insufficient", "signal_ms": None, "event_ids": []
    }


def test_camera_session_is_bound_to_requester(monkeypatch):
    # Exercise ownership and stop protocol without opening a real webcam.
    api = create_app(KEY)
    with TestClient(api) as client:
        start_thread = threading.Thread.start
        monkeypatch.setattr(threading.Thread, "start", lambda thread: None if thread.name.startswith("healthguard-camera") else start_thread(thread))
        spec = {"elder_id": str(uuid4()), "user_id": str(uuid4()), "index": 0}
        started = client.post("/camera/start", json=spec, headers=HEADERS)
        assert started.status_code == 200
        access = {"elder_id": spec["elder_id"], "user_id": spec["user_id"], **started.json()}
        assert client.post("/camera/status", json={**access, "user_id": str(uuid4())}, headers=HEADERS).status_code == 404
        assert client.post("/camera/start", json=spec, headers=HEADERS).status_code == 409
        assert client.post("/camera/stop", json=access, headers=HEADERS).json()["status"] == "stopped"


@pytest.mark.parametrize(("filename", "outcome"), [
    ("01_FALL_CONFIRMED_URFD_fall-19.mp4", "confirmed"),
    ("03_FALL_EDGE_VERIFYING_URFD_fall-06.mp4", "suspected"),
    ("05_ADL_NORMAL_URFD_adl-07.mp4", "no_signal"),
])
def test_real_urfd_clip_assessment(filename, outcome):
    sample = Path(__file__).resolve().parents[1] / "demo_videos" / filename
    with TestClient(create_app(KEY)) as client:
        result = client.post("/video?suffix=.mp4&profile=auto", headers=HEADERS, content=sample.read_bytes())
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["profile"] == "urfd" and body["outcome"] == outcome
        assert bool(body["event_ids"]) == (outcome == "confirmed")
        evidence = body["evidence"]
        if outcome == "no_signal":
            assert evidence == []
        else:
            assert evidence[0]["clip_ms"] == body["signal_ms"] and evidence[0]["outcome"] == outcome
            encoded = np.frombuffer(base64.b64decode(evidence[0]["snapshot"]), dtype=np.uint8)
            photo = healthguard_service.cv2.imdecode(encoded, 1)
            assert photo.shape == (240, 320, 3)
        assert (body["signal_ms"] is None) == (outcome == "no_signal")
        assert 0 < body["pose_frames"] <= body["sampled_frames"]
        video = client.get(f"/video/{body['result_id']}", headers={**HEADERS, "Range": "bytes=0-99"})
        assert video.status_code == 206 and len(video.content) == 100


def test_live_pipeline_publishes_frame_and_forwards_confirmed_event(monkeypatch):
    delivered = threading.Event()
    released = threading.Event()
    rendered = threading.Event()
    posted = []
    state = SimpleNamespace(value="CONFIRMED_FALL")
    event = SimpleNamespace(event_id="FALL-0000000000001-ABCDEF01", metadata={"just_confirmed": True}, state=state)
    frame = np.zeros((48, 64, 3), dtype=np.uint8)

    class Capture:
        def isOpened(self): return True
        def set(self, *_): return True
        def read(self): return True, frame
        def release(self): released.set()

    def forward(*args, **kwargs):
        posted.append(kwargs["json"])
        delivered.set()
        return SimpleNamespace(is_success=True)

    def encode(*args):
        rendered.set()
        return True, b"fake-jpeg"

    pipeline = SimpleNamespace(
        process_frame=lambda *_: SimpleNamespace(event=event),
        annotate_frame=lambda *_, **kwargs: frame,
        latest_prediction=None,
        pose_estimator=SimpleNamespace(close=lambda: None),
        latest_event=event,
    )
    monkeypatch.setattr(healthguard_service, "build_pipeline", lambda _: pipeline)
    monkeypatch.setattr(healthguard_service.cv2, "VideoCapture", lambda _: Capture())
    monkeypatch.setattr(healthguard_service.cv2, "imencode", encode)
    monkeypatch.setattr(healthguard_service.httpx, "post", forward)
    with TestClient(create_app(KEY)) as client:
        spec = {"elder_id": str(uuid4()), "user_id": str(uuid4()), "index": 0, "notify": True}
        started = client.post("/camera/start", json=spec, headers=HEADERS)
        assert started.status_code == 200
        access = {**spec, **started.json()}
        assert delivered.wait(2) and rendered.wait(2)
        status = client.post("/camera/status", json=access, headers=HEADERS).json()
        assert status["status"] == "running" and status["state"] == "CONFIRMED_FALL" and status["jpeg"]
        assert client.post("/camera/stop", json=access, headers=HEADERS).json()["status"] == "stopped"
        assert released.wait(2)
        snapshot = posted[0].pop("snapshot")
        assert snapshot and posted == [{key: spec[key] for key in ("elder_id", "user_id", "notify")} | {"event_id": event.event_id}]
