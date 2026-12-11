"""Managed FallGuard permissions: owner calls, caregiver answers, groups stay separate."""
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fallguard.api.main import create_app
from fallguard.config import AppConfig, CallsConfig
from fallguard.db import SQLiteEventStore
from fallguard.inference import DummyClassifier
from fallguard.inference.pose import NullPoseEstimator
from fallguard.notifications import TelegramNotifier


@pytest.fixture
def managed(monkeypatch, tmp_path):
    original = httpx.AsyncClient

    def membership(request):
        cookie = request.headers.get("cookie", "")
        users = {"owner": ("OWNER", "a"), "receiver": ("CAREGIVER", "a"),
                 "foreign": ("CAREGIVER", "b"), "new_owner": ("OWNER", "new")}
        identity = cookie.removeprefix("test_user=")
        if identity not in users:
            return httpx.Response(401)
        role, group = users[identity]
        return httpx.Response(200, json={"user_id": identity, "role": role, "group_id": group})

    monkeypatch.setattr("fallguard.api.access.httpx.AsyncClient",
                        lambda **kwargs: original(transport=httpx.MockTransport(membership), **kwargs))
    store = SQLiteEventStore(":memory:")
    store.upsert_event({"event_id": "ROLE-TEST", "state": "CONFIRMED_FALL", "risk_level": "HIGH"})
    def video_processor(input_path, *, output_video, events_json, **kwargs):
        import json

        event = {"event_id": "UPLOAD-TEST", "state": "RECOVERED", "risk_level": "LOW"}
        output_video.write_bytes(b"test video")
        events_json.write_text(json.dumps({"events": [event]}))
        return {"events": [event], "timeline": [], "prediction_count": 1}

    app = create_app(AppConfig(calls=CallsConfig(enabled=True)), store=store,
                     video_processor=video_processor,
                     classifier=DummyClassifier(), pose_estimator=NullPoseEstimator(),
                     telegram=TelegramNotifier(None, None, enabled=False),
                     runtime_dir=tmp_path,
                     environ={"FALLGUARD_HEALTHGUARD_API_URL": "http://healthguard.test"})
    with TestClient(app) as client:
        client.cookies.set("test_user", "owner")
        assert client.get("/v1/events").status_code == 200
        tenant = app.state.group_apps.apps["a"]
        tenant.state.event_store.upsert_event({"event_id": "ROLE-TEST", "state": "CONFIRMED_FALL", "risk_level": "HIGH"})
        client.cookies.set("test_user", "foreign")
        assert client.get("/v1/calls/history").status_code == 200
        other = app.state.group_apps.apps["b"]
        other.state.event_store.upsert_event({"event_id": "ROLE-TEST", "state": "CONFIRMED_FALL", "risk_level": "HIGH"})
        tenant.state.other_group_store = other.state.event_store
        client.cookies.clear()
        yield client, tenant
    app.state.call_notify_executor.shutdown(wait=True)
    store.close()


def as_user(client, identity):
    client.cookies.clear()
    client.cookies.set("test_user", identity)


def test_caregiver_cannot_manage_ai_or_create_calls_even_with_start_token(managed):
    client, app = managed
    assert client.get("/v1/model").status_code == 401
    as_user(client, "receiver")
    for path in ["/v1/model", "/v1/events", "/v1/live/status", "/v1/calls/status"]:
        assert client.get(path).status_code == 403
    for path in ["/v1/live/start", "/v1/live/stop", "/v1/chat"]:
        assert client.post(path, json={}).status_code == 403
    signed_start = app.state.call_manager.start_token("ROLE-TEST")
    assert client.post("/v1/calls", json={"event_id": "ROLE-TEST", "start_token": signed_start}).status_code == 403
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/v1/live/ws"):
        pass


def test_owner_calls_receiver_answers_and_cannot_use_caller_token(managed):
    client, app = managed
    as_user(client, "receiver")
    with client.websocket_connect("/v1/calls/device/ws") as device:
        assert device.receive_json()["type"] == "hello"
        as_user(client, "owner")
        assert client.get("/v1/model").status_code == 200
        response = client.post("/v1/calls", json={"event_id": "ROLE-TEST"})
        assert response.status_code == 200
        created = response.json()
        assert created["device_online"]
        incoming = device.receive_json()
        assert incoming["type"] == "incoming"
        call_id = created["call"]["call_id"]
        caller = {"X-Call-Token": created["join_token"]}
        receiver = {"X-Call-Token": incoming["join_token"]}
        assert client.post(f"/v1/calls/{call_id}/accept", headers=receiver).status_code == 403
        as_user(client, "receiver")
        assert client.get(f"/v1/calls/{call_id}", headers=caller).status_code == 403
        assert client.post(f"/v1/calls/{call_id}/accept", headers=receiver).status_code == 200
        assert client.post(f"/v1/calls/{call_id}/hangup", headers=receiver).status_code == 200


def test_foreign_group_cannot_receive_join_or_read_call(managed):
    client, app = managed
    as_user(client, "owner")
    created = client.post("/v1/calls", json={"event_id": "ROLE-TEST"}).json()
    call_id = created["call"]["call_id"]
    home_token = app.state.call_manager.join_token(call_id, "home")
    as_user(client, "foreign")
    with client.websocket_connect("/v1/calls/device/ws") as device:
        assert device.receive_json()["ringing"] == []
    assert client.get(f"/v1/calls/{call_id}", headers={"X-Call-Token": home_token}).status_code == 403
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/v1/calls/ws?call_id={call_id}&token={home_token}"):
        pass
    as_user(client, "owner")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/v1/calls/device/ws"):
        pass


def test_deadline_and_missed_call_are_delivered_and_recovered_for_same_group(managed):
    from datetime import datetime

    client, app = managed
    as_user(client, "receiver")
    with client.websocket_connect("/v1/calls/device/ws") as device:
        assert device.receive_json()["missed"] == []
        as_user(client, "owner")
        created = client.post("/v1/calls", json={"event_id": "ROLE-TEST"}).json()
        incoming = device.receive_json()
        call = incoming["call"]
        seconds = (datetime.fromisoformat(call["ring_deadline_at"]) - datetime.fromisoformat(call["created_at"])).total_seconds()
        assert seconds == 60
        manager = app.state.call_manager
        manager.expire(now=manager.get(call["call_id"]).created_at + 60)
        closed = device.receive_json()
        assert closed["status"] == "MISSED"
        assert closed["call"]["call_id"] == created["call"]["call_id"]
    as_user(client, "receiver")
    with client.websocket_connect("/v1/calls/device/ws") as device:
        hello = device.receive_json()
        assert hello["ringing"] == []
        assert [call["call_id"] for call in hello["missed"]] == [created["call"]["call_id"]]
    as_user(client, "foreign")
    with client.websocket_connect("/v1/calls/device/ws") as device:
        assert device.receive_json()["missed"] == []


def test_caregiver_can_read_all_call_statuses_only_in_own_group(managed):
    client, app = managed
    store = app.state.event_store
    statuses = ["ENDED", "MISSED", "DECLINED", "CANCELLED"]
    for index, status in enumerate(statuses):
        store.upsert_call({"call_id": f"a-{index}", "event_id": "ROLE-TEST", "caller": "a:owner",
                           "status": status, "created_at": f"2026-12-11T00:00:0{index}+00:00"})
    for index in range(3):
        app.state.other_group_store.upsert_call({"call_id": f"b-{index}", "event_id": "ROLE-TEST", "caller": "b:owner",
                           "status": "ENDED", "created_at": f"2026-12-11T01:00:0{index}+00:00"})
    as_user(client, "receiver")
    response = client.get("/v1/calls/history")
    assert response.status_code == 200
    assert {c["status"] for c in response.json()["items"]} == set(statuses)
    assert [c["call_id"] for c in client.get("/v1/calls/history?limit=2").json()["items"]] == ["a-3", "a-2"]
    assert client.post("/v1/calls", json={"event_id": "ROLE-TEST"}).status_code == 403
    assert client.post("/v1/calls/history").status_code == 403
    as_user(client, "foreign")
    assert all(c["caller"] == "b:owner" for c in client.get("/v1/calls/history").json()["items"])


def test_new_owner_cannot_read_old_group_events_analytics_chat_or_artifacts(managed):
    client, app = managed
    artifact = app.state.runtime_dir / "results" / "private.mp4"
    artifact.write_bytes(b"private video")
    as_user(client, "owner")
    assert client.get("/v1/events").json()["total"] == 1
    assert client.get("/artifacts/private.mp4").status_code == 200
    app.state.event_hub.publish({"type": "status", "state": "CONFIRMED_FALL", "risk_score": 99})
    as_user(client, "new_owner")
    assert client.get("/v1/events").json()["items"] == []
    assert client.get("/v1/metrics/summary").json()["total_events"] == 0
    assert client.get("/v1/analytics/overview").json()["kpis"]["total"] == 0
    assert client.get("/v1/events/ROLE-TEST").status_code == 404
    assert client.get("/v1/events/ROLE-TEST/timeline").status_code == 404
    assert client.post("/v1/events/ROLE-TEST/acknowledge", json={}).status_code == 404
    assert client.post("/v1/events/ROLE-TEST/feedback", json={"label": "false_alarm"}).status_code == 404
    assert client.get("/artifacts/private.mp4").status_code == 404
    assert client.get("/v1/live/status").json()["latest"] is None
    assert client.get("/v1/live/frame.jpg").status_code == 404
    assert client.get("/v1/calls/history").json()["items"] == []
    reply = client.post("/v1/chat", json={"message": "How many events?"}).json()
    assert reply["data"]["total"] == 0
    assert client.post("/v1/calls", json={"event_id": "ROLE-TEST"}).status_code == 404
    # Client-supplied group IDs cannot replace the membership verified by the backend.
    assert client.get("/v1/events", headers={"X-Care-Group-ID": "a"}).json()["total"] == 0
    with client.websocket_connect("/v1/live/ws") as socket:
        assert socket.receive_json()["latest"] is None
    as_user(client, "owner")
    assert client.get("/v1/events").json()["total"] == 1
    assert client.get("/artifacts/private.mp4").status_code == 200


def test_uploaded_videos_and_results_are_stored_only_in_the_uploading_group(managed):
    client, app = managed
    as_user(client, "owner")
    response = client.post("/v1/predict/video", files={"file": ("source.mp4", b"input", "video/mp4")})
    assert response.status_code == 200
    result = response.json()
    assert client.get(result["output_video_url"]).status_code == 200
    assert client.get(result["events_json_url"]).status_code == 200
    as_user(client, "new_owner")
    assert client.get(result["output_video_url"]).status_code == 404
    assert client.get(result["events_json_url"]).status_code == 404
    assert client.get("/v1/events/UPLOAD-TEST").status_code == 404
    assert client.get("/v1/metrics/summary").json()["total_events"] == 0
    as_user(client, "owner")
    assert client.get("/v1/events/UPLOAD-TEST").status_code == 200
