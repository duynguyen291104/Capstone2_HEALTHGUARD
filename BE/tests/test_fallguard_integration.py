import base64
import uuid
from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient
import pytest

from app.config import get_settings
from app.main import app
from app.models import User
from app.routers import fallguard
from app.services.telegram import TelegramResult, telegram_client
from conftest import register_test_account


async def household(client):
    owner = await client.post("/api/v1/auth/register", json={
        "full_name": "Test owner", "email": "fall-owner@example.com", "password": "test-password",
    })
    assert owner.status_code == 201
    assert (await client.post("/api/v1/care-groups", json={"name": "Fall testing"})).status_code == 201
    elder = await client.post("/api/v1/elders", json={
        "full_name": "Test elder", "emergency_contact_name": "Test contact", "emergency_contact_phone": "0900000000",
    })
    assert elder.status_code == 201
    return owner.json()["user"]["id"], elder.json()["id"]


async def test_camera_alert_routes_only_to_linked_owner(client, db_factory, monkeypatch):
    import uuid

    owner_id, elder_id = await household(client)
    caregiver_id = await register_test_account("fall-caregiver@example.com")
    outsider_id = await register_test_account("fall-outsider@example.com")
    invitation = await client.post("/api/v1/care-groups/current/invitations", json={"email": "fall-caregiver@example.com"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as caregiver:
        await caregiver.post("/api/v1/auth/login", json={"email": "fall-caregiver@example.com", "password": "caregiver-password"})
        assert (await caregiver.post(f"/api/v1/invitations/{invitation.json()['invitation_token']}/accept")).status_code == 200
        assert (await caregiver.get(f"/api/v1/elders/{elder_id}/fallguard/events")).status_code == 404
        assert (await client.put(f"/api/v1/elders/{elder_id}/caregivers/{caregiver_id}", json={})).status_code == 200
        async with db_factory() as db:
            for user_id, chat in [(owner_id, "101"), (caregiver_id, "102"), (outsider_id, "103")]:
                (await db.get(User, uuid.UUID(user_id))).telegram_chat_id = chat
            await db.commit()
        key = "fake-service-key-for-automated-testing"
        monkeypatch.setattr(get_settings(), "fallguard_service_key", key)
        monkeypatch.setattr(telegram_client.settings, "telegram_bot_token", "fake-test-only")
        sent = []
        async def send_message(**kwargs):
            sent.append(kwargs)
            return TelegramResult(True)
        monkeypatch.setattr(telegram_client, "send_message", send_message)
        jpeg = b"\xff\xd8camera\xff\xd9"
        payload = {"elder_id": elder_id, "user_id": owner_id, "event_id": "FALL-0000000000010-ABCD1234", "notify": True,
                   "camera_name": "Phòng khách", "snapshot": base64.b64encode(jpeg).decode()}
        path = "/api/v1/fallguard/internal/events"
        assert (await client.post(path, json=payload)).status_code == 403
        headers = {"X-FallGuard-Key": key}
        assert (await client.post(path, json={**payload, "user_id": outsider_id}, headers=headers)).status_code == 404
        assert (await client.post(path, json=payload, headers=headers)).json() == {"telegram_status": "sent"}
        assert (await client.post(path, json=payload, headers=headers)).json() == {"telegram_status": "sent"}
        assert [msg["chat_id"] for msg in sent] == ["101"]
        assert all("TÉ NGÃ" in msg["text"] for msg in sent)
        history = await caregiver.get(f"/api/v1/elders/{elder_id}/fallguard/events")
        assert history.status_code == 200
        assert len(history.json()) == 1 and history.json()[0]["sent"] == 1
        assert history.json()[0]["camera_name"] == "Phòng khách" and history.json()[0]["has_snapshot"]
        photo = f"/api/v1/elders/{elder_id}/fallguard/events/{payload['event_id']}/snapshot"
        assert (await caregiver.get(photo)).content == jpeg
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as outsider:
            await outsider.post("/api/v1/auth/login", json={"email": "fall-outsider@example.com", "password": "caregiver-password"})
            assert (await outsider.get(photo)).status_code == 404
        async with db_factory() as db:
            (await db.get(User, uuid.UUID(owner_id))).telegram_chat_id = None
            await db.commit()
        assert (await client.post(path, json={**payload, "event_id": "FALL-0000000000020-ABCD1234"}, headers=headers)).json() == {"telegram_status": "no_recipients"}
        assert [msg["chat_id"] for msg in sent] == ["101"]


@pytest.mark.parametrize(("profile", "notify"), [("auto", True), ("urfd", False)])
async def test_demo_delivery_and_private_evidence(client, db_factory, monkeypatch, profile, notify):
    owner_id, elder_id = await household(client)
    async with db_factory() as db:
        (await db.get(User, uuid.UUID(owner_id))).telegram_chat_id = "101"
        await db.commit()
    monkeypatch.setattr(telegram_client.settings, "telegram_bot_token", "fake-test-only")
    send = AsyncMock(return_value=TelegramResult(True))
    monkeypatch.setattr(telegram_client, "send_message", send)
    jpeg = b"\xff\xd8test\xff\xd9"
    monkeypatch.setattr(get_settings(), "fallguard_service_key", "fake-service-key-for-automated-testing")
    async def analyze(method, path, **kwargs):
        assert method == "POST" and path == "/video"
        assert kwargs["params"] == {"suffix": ".mp4", "profile": profile}
        assert b"".join([chunk async for chunk in kwargs["content"]]) == b"test"
        return {"event_ids": [], "profile": "urfd", "result_id": "01f20937-3129-450b-bbab-17e12cce4816",
                "evidence": [{"event_id": "SUS-test", "outcome": "suspected", "clip_ms": 1950,
                              "snapshot": base64.b64encode(jpeg).decode()}]}
    monkeypatch.setattr(fallguard, "call_ai", analyze)
    path = f"/api/v1/elders/{elder_id}/fallguard/video"
    reply = await client.post(path + f"?suffix=.mp4&profile={profile}&notify={notify}", content=b"test")
    assert reply.status_code == 200, reply.text
    history = await client.get(f"/api/v1/elders/{elder_id}/fallguard/events")
    item = history.json()[0]
    assert item["telegram_status"] == ("sent" if notify else "suppressed")
    assert item["has_snapshot"] and item["outcome"] == "suspected" and item["clip_ms"] == 1950
    assert item["created_at"] and reply.json()["deliveries"] == [item["telegram_status"]]
    if notify:
        assert send.await_count == 1 and send.await_args.kwargs["chat_id"] == "101"
        assert "VIDEO MẪU" in send.await_args.kwargs["text"] and "NGHI NGỜ" in send.await_args.kwargs["text"]
    else:
        send.assert_not_awaited()
    photo = f"/api/v1/elders/{elder_id}/fallguard/events/SUS-test/snapshot"
    image = await client.get(photo)
    assert image.content == jpeg and image.headers["cache-control"] == "private, no-store"
    valid_path = reply.json()["video_path"]
    bad_path = valid_path[:-1] + ("0" if valid_path[-1] != "0" else "1")
    assert (await client.get("/api/v1" + bad_path)).status_code == 404
    other = await client.post("/api/v1/elders", json={
        "full_name": "Other elder", "emergency_contact_name": "Contact", "emergency_contact_phone": "0900000000",
    })
    assert (await client.get("/api/v1" + valid_path.replace(elder_id, other.json()["id"]))).status_code == 404
    assert (await client.get(photo.replace(elder_id, other.json()["id"]))).status_code == 404
    await client.post("/api/v1/auth/logout")
    assert (await client.get("/api/v1" + valid_path)).status_code == 401
    assert (await client.get(photo)).status_code == 401


async def test_camera_requires_local_device_code(client, monkeypatch):
    _, elder_id = await household(client)
    monkeypatch.setattr(get_settings(), "fallguard_service_key", "fake-service-key-for-automated-testing")
    monkeypatch.setattr(get_settings(), "fallguard_camera_code", "fictional-device-code")
    calls = []
    async def start(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"session_id": "test"}
    monkeypatch.setattr(fallguard, "call_ai", start)
    path = f"/api/v1/elders/{elder_id}/fallguard/camera"
    assert (await client.post(path, json={"device_code": "wrong-code"})).status_code == 403
    assert not calls
    assert (await client.post(path, json={"device_code": "fictional-device-code"})).status_code == 200
    assert "device_code" not in calls[0][2]["json"]
