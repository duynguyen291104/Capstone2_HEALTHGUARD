"""Central Telegram gateway: per-event routing, durable retry and fail-closed access."""

import httpx
import pytest

from fallguard.notifications.healthguard import HealthGuardNotifier, public_event


def event(ident="FALL-A", token="signed-owner-A"):
    return {
        "event_id": ident,
        "camera_id": "CAM-A",
        "person_id": "ELDER-A",
        "state": "CONFIRMED_FALL",
        "metadata": {"healthguard_context": token},
    }


def notifier(tmp_path):
    return HealthGuardNotifier("http://127.0.0.1:8000", "fake-service-key", tmp_path / "outbox.db")


def test_durable_retry_never_changes_the_recipient_context(tmp_path, monkeypatch):
    gateway = notifier(tmp_path)
    received = []
    unavailable = [True]

    def post(url, **kwargs):
        assert url.startswith("http://127.0.0.1:8000/")
        assert "api.telegram.org" not in url
        if unavailable[0]:
            raise httpx.ConnectError("Fictional backend outage")
        received.append(kwargs["json"])
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    gateway.notify(event())
    # Switching profiles after an outage must not route A's event to B.
    gateway.notify(event("FALL-B", "signed-owner-B"))
    gateway.flush()
    with gateway._db() as db:
        assert db.execute("SELECT COUNT(*) FROM pending").fetchone()[0] == 2
    unavailable[0] = False
    restarted = notifier(tmp_path)
    restarted.flush()
    assert [(row["event_id"], row["context_token"]) for row in received] == [
        ("FALL-A", "signed-owner-A"),
        ("FALL-B", "signed-owner-B"),
    ]
    with gateway._db() as db:
        assert db.execute("SELECT COUNT(*) FROM pending").fetchone()[0] == 0


def test_missing_context_never_falls_back_to_standalone_chats(tmp_path, monkeypatch):
    monkeypatch.setenv("FALLGUARD_TELEGRAM_CHAT_ID", "wrong-chat")
    monkeypatch.setenv("FALLGUARD_TELEGRAM_BOT_TOKEN", "wrong-bot")
    gateway = notifier(tmp_path)
    monkeypatch.setattr(
        httpx, "post", lambda *a, **kw: pytest.fail("No network without a care context")
    )
    result = gateway.notify({"event_id": "FALL-NO-OWNER"})
    assert not result.success and result.skipped_reason == "missing_care_context"
    assert not gateway.all_chat_ids


def test_escalation_recovery_and_photo_keep_event_binding(tmp_path, monkeypatch):
    payloads = []

    def post(url, **kwargs):
        payloads.append(kwargs["json"])
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    gateway = notifier(tmp_path)
    snapshot = tmp_path / "snapshot.jpg"
    snapshot.write_bytes(b"\xff\xd8\xfffake-image")
    gateway.notify(event(), snapshot_jpeg=snapshot)
    gateway.for_event(event(), "escalation:1").send_text(
        "Reminder", chat_ids=["ignored-global-chat"]
    )
    gateway.for_event(event(), "resolution:recovered").send_text("Recovered")
    gateway.flush()
    assert [p["stage"] for p in payloads] == ["initial", "escalation:1", "resolution:recovered"]
    assert all(p["context_token"] == "signed-owner-A" for p in payloads)
    assert payloads[0]["photo_base64"]
    assert all("chat_id" not in p for p in payloads)


def test_context_is_never_returned_in_public_events():
    original = event()
    assert "healthguard_context" not in public_event(original)["metadata"]
    assert original["metadata"]["healthguard_context"] == "signed-owner-A"


def test_callback_authorization_uses_current_linked_owner(tmp_path, monkeypatch):
    def post(url, **kwargs):
        body = kwargs["json"]
        assert body["context_token"] == "signed-owner-A"
        return httpx.Response(
            200,
            json={"authorized": body["chat_id"] == "owner-A-chat"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", post)
    gateway = notifier(tmp_path)
    assert gateway.is_authorized(event(), "owner-A-chat")
    assert not gateway.is_authorized(event(), "owner-B-chat")


def test_integrated_app_blocks_inference_without_profile_and_starts_no_ai_poller(
    tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    from fallguard.api.main import create_app
    from fallguard.api.store import SQLiteEventStore
    from fallguard.config import AppConfig
    from fallguard.inference import DummyClassifier
    from fallguard.inference.pose import NullPoseEstimator

    monkeypatch.setenv("HEALTHGUARD_INTEGRATED", "1")
    monkeypatch.setenv("HEALTHGUARD_SERVICE_KEY", "fictional-service-key")
    monkeypatch.setenv("FALLGUARD_TELEGRAM_POLLING", "true")
    config = AppConfig()
    config.live.enabled = True
    config.escalation.enabled = True
    app = create_app(
        config,
        classifier=DummyClassifier(),
        pose_estimator=NullPoseEstimator(),
        store=SQLiteEventStore(":memory:"),
        runtime_dir=tmp_path,
    )
    from fallguard.notifications.alerts import TelegramCallbackPoller

    monkeypatch.setattr(
        TelegramCallbackPoller,
        "poll_once",
        lambda self: pytest.fail("AI cannot poll the shared bot"),
    )
    with TestClient(app) as client:
        assert client.post("/v1/live/start", json={"source": "0"}).status_code == 403
        assert (
            client.post(
                "/v1/predict/video", files={"file": ("demo.mp4", b"fake", "video/mp4")}
            ).status_code
            == 403
        )
        assert client.post("/v1/integrations/telegram/update", json={}).status_code == 403


@pytest.mark.parametrize("group_workspace", [False, True])
def test_video_inference_binds_authenticated_profile_and_does_not_expose_grant(
    tmp_path, monkeypatch, group_workspace
):
    from fastapi.testclient import TestClient
    from test_api import FakeVideoProcessor

    from fallguard.api.main import create_app
    from fallguard.api.store import SQLiteEventStore
    from fallguard.config import AppConfig
    from fallguard.inference import DummyClassifier
    from fallguard.inference.pose import NullPoseEstimator

    monkeypatch.setenv("HEALTHGUARD_INTEGRATED", "1")
    monkeypatch.setenv("HEALTHGUARD_SERVICE_KEY", "fake-key")
    payloads = []

    def post(url, **kwargs):
        payload = kwargs["json"]
        payloads.append(payload)
        result = (
            {"elder_id": None if group_workspace else "bound-elder-A", "group_id": "family-A", "elder_name": "Elder A", "authorized": True}
            if url.endswith("/context")
            else {"ok": True}
        )
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    store = SQLiteEventStore(":memory:")
    app = create_app(
        AppConfig(),
        classifier=DummyClassifier(),
        pose_estimator=NullPoseEstimator(),
        store=store,
        video_processor=FakeVideoProcessor(),
        runtime_dir=tmp_path,
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/predict/video?person_id=wrong-owner&urfd_preview=true",
            headers={"X-HealthGuard-Context": "signed-owner-A"},
            files={"file": ("clip.mp4", b"fake", "video/mp4")},
        )
        assert response.status_code == 200, response.text
        assert response.json()["person_id"] == ("group:family-A" if group_workspace else "bound-elder-A")
        stored = store.get_event("FALL-VIDEO-001")
        assert stored["metadata"]["healthguard_context"] == "signed-owner-A"
        app.state.telegram.flush()
        assert any(
            row.get("event_id") == "FALL-VIDEO-001" and row["context_token"] == "signed-owner-A"
            for row in payloads
        )
        for route in ("/v1/events", "/v1/events/FALL-VIDEO-001"):
            assert "signed-owner-A" not in client.get(route).text
        feedback = client.post("/v1/events/FALL-VIDEO-001/feedback", json={"label": "false_alarm"})
        assert feedback.status_code == 200 and "signed-owner-A" not in feedback.text


@pytest.mark.parametrize("group_workspace", [False, True])
def test_live_confirmation_escalation_and_callback_keep_original_owner(tmp_path, monkeypatch, group_workspace):
    from test_live import Harness

    monkeypatch.setenv("HEALTHGUARD_INTEGRATED", "1")
    monkeypatch.setenv("HEALTHGUARD_SERVICE_KEY", "fake-key")
    payloads = []

    def post(url, **kwargs):
        payload = kwargs["json"]
        payloads.append(payload)
        result = (
            {
                "elder_id": None if group_workspace else "bound-elder-A",
                "group_id": "family-A",
                "elder_name": "Elder A",
                "authorized": payload.get("chat_id") in (None, "10101"),
            }
            if url.endswith("/context")
            else {"ok": True}
        )
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    harness = Harness(tmp_path, telegram=notifier(tmp_path))
    with harness.client as client:
        response = client.post(
            "/v1/live/start",
            headers={"X-HealthGuard-Context": "signed-owner-A"},
            json={"source": "demo_videos/fall.mp4", "person_id": "wrong-owner", "realtime": False},
        )
        assert response.status_code == 200, response.text
        harness.monitor.join(10)
        events = harness.store.list_events()
        assert events and events[0]["person_id"] == ("group:family-A" if group_workspace else "bound-elder-A")
        assert events[0]["metadata"]["healthguard_context"] == "signed-owner-A"
        event_id = events[0]["event_id"]
        harness.alerts.tick(harness.alerts._clock() + 31)
        harness.telegram.flush()

        def callback(chat):
            return {
                "callback_query": {
                    "id": "fake-callback",
                    "data": f"ack:{event_id}",
                    "from": {"id": chat},
                    "message": {"chat": {"id": chat, "type": "private"}},
                }
            }

        hdr = {"X-HealthGuard-Service-Key": "fake-key"}
        assert (
            client.post(
                "/v1/integrations/telegram/update", headers=hdr, json=callback(20202)
            ).json()["handled"]
            is False
        )
        assert (
            client.post(
                "/v1/integrations/telegram/update", headers=hdr, json=callback(10101)
            ).json()["handled"]
            is True
        )
        harness.telegram.flush()
        stages = [row["stage"] for row in payloads if "stage" in row]
        assert (
            "initial" in stages and "escalation:1" in stages and "resolution:acknowledged" in stages
        )
        assert all(row["context_token"] == "signed-owner-A" for row in payloads)
