"""Cross-feature routing and isolation: no real bot or production database."""

import base64
import uuid
from urllib.parse import parse_qs, urlparse
from datetime import UTC, datetime, timedelta

import pytest
import httpx
from sqlalchemy import func, select

from app.config import get_settings
from app.models import CareGroupMember, CaregiverAssignment, FallGuardDelivery, GroupRole, User
from app.services import fallguard, scheduler
from app.services.telegram import TelegramResult
from test_medication_regressions import setup_schedule

KEY = "isolated-healthguard-service-key-for-tests-only"
SERVICE = {"X-HealthGuard-Service-Key": KEY}


@pytest.fixture(autouse=True)
def gateway_config(monkeypatch):
    monkeypatch.setattr(get_settings(), "fallguard_service_key", KEY)


async def link_for(client, elder, headers):
    response = await client.post(f"/api/v1/elders/{elder}/fallguard-link", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return parse_qs(urlparse(response.json()["url"]).fragment)["healthguard"][0]


async def queue(client, token, event="FALL-ISOLATED", stage="initial", **extra):
    return await client.post(
        "/api/v1/integrations/fallguard/notify",
        headers=SERVICE,
        json={
            "context_token": token,
            "event_id": event,
            "stage": stage,
            "text": "Fictional fall alert",
            **extra,
        },
    )


async def test_medication_and_fall_share_owner_even_when_caregiver_has_telegram(
    client, db_factory, monkeypatch
):
    headers, schedule, owner_id = await setup_schedule(client, days=[0])
    token = await link_for(client, schedule["elder_id"], headers)
    sent = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return TelegramResult(True, message_id="fake-provider-message")

    monkeypatch.setattr(scheduler.telegram_client, "send_message", fake_send)
    async with db_factory() as db:
        owner = await db.get(User, uuid.UUID(owner_id))
        owner.telegram_chat_id = "111111"
        caregiver = User(
            email="fictional-helper@example.com",
            full_name="Fictional helper",
            password_hash="unused",
            telegram_chat_id="222222",
        )
        db.add(caregiver)
        await db.flush()
        db.add(
            CareGroupMember(
                group_id=uuid.UUID(headers["X-Care-Group-ID"]),
                user_id=caregiver.id,
                role=GroupRole.CAREGIVER,
            )
        )
        db.add(
            CaregiverAssignment(
                elder_id=uuid.UUID(schedule["elder_id"]),
                caregiver_user_id=caregiver.id,
                assigned_by_user_id=owner.id,
            )
        )
        await db.commit()
        await scheduler.ensure_occurrences(db, datetime(2026, 10, 5, 0, 50, tzinfo=UTC))
        await scheduler.process_due_occurrences(db, datetime(2026, 10, 5, 1, 1, tzinfo=UTC))
        await scheduler.dispatch_notifications(db, datetime(2026, 10, 5, 1, 1, tzinfo=UTC))
    assert (await queue(client, token)).status_code == 200
    # Retrying an accepted notification must not create a second delivery.
    assert (await queue(client, token)).status_code == 200
    async with db_factory() as db:
        assert await db.scalar(select(func.count()).select_from(FallGuardDelivery)) == 1
        await fallguard.dispatch_fallguard_notifications(
            db, datetime.now(UTC) + timedelta(seconds=1)
        )
        await fallguard.dispatch_fallguard_notifications(
            db, datetime.now(UTC) + timedelta(seconds=60)
        )
    assert len(sent) == 2
    assert {row["chat_id"] for row in sent} == {"111111"}
    assert "Fictional fall alert" in sent[1]["text"]


async def test_two_owner_contexts_remain_distinct_and_foreign_profile_is_rejected(
    client, db_factory, monkeypatch
):
    headers_a, schedule, owner_a = await setup_schedule(client)
    token_a = await link_for(client, schedule["elder_id"], headers_a)
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Owner B",
            "email": "fictional-b@example.com",
            "password": "isolated-owner-b-password",
        },
    )
    owner_b = response.json()["user"]["id"]
    group = await client.post("/api/v1/care-groups", json={"name": "Group B"})
    headers_b = {"X-Care-Group-ID": group.json()["id"]}
    elder_b = await client.post("/api/v1/elders", headers=headers_b, json={"date_of_birth": "1960-01-01", "sex": "FEMALE", "height_cm": 160, "weight_kg": 60, "mobility_level": "INDEPENDENT", "sleep_habits": "Sleep 22:00-06:00", "full_name": "Elder B", "emergency_contact_name": "Test contact", "emergency_contact_phone": "0900000000"})
    token_b = await link_for(client, elder_b.json()["id"], headers_b)
    denied = await client.post(
        f"/api/v1/elders/{schedule['elder_id']}/fallguard-link", headers=headers_b
    )
    assert denied.status_code == 404
    sent = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return TelegramResult(True, "fake")

    monkeypatch.setattr(fallguard.telegram_client, "send_message", fake_send)
    async with db_factory() as db:
        (await db.get(User, uuid.UUID(owner_a))).telegram_chat_id = "10101"
        (await db.get(User, uuid.UUID(owner_b))).telegram_chat_id = "20202"
        await db.commit()
    for token in (token_b, token_a):
        assert (await queue(client, token, chat_id="999999")).status_code == 200
    async with db_factory() as db:
        await fallguard.dispatch_fallguard_notifications(
            db, datetime.now(UTC) + timedelta(seconds=1)
        )
    assert [x["chat_id"] for x in sent] == ["20202", "10101"]
    check = await client.post(
        "/api/v1/integrations/fallguard/context",
        headers=SERVICE,
        json={"context_token": token_a, "chat_id": "20202"},
    )
    assert check.json()["authorized"] is False
    forged = await queue(client, token_a[:-8] + "tampered")
    assert forged.status_code == 403
    no_service = await client.post(
        "/api/v1/integrations/fallguard/context", json={"context_token": token_a}
    )
    assert no_service.status_code == 403


async def test_fall_retry_rechecks_current_chat_and_revoked_ownership(
    client, db_factory, monkeypatch
):
    headers, schedule, owner_id = await setup_schedule(client)
    token = await link_for(client, schedule["elder_id"], headers)
    sent = []

    async def offline(**kwargs):
        sent.append(kwargs)
        return TelegramResult(False, error="Fictional network outage")

    monkeypatch.setattr(fallguard.telegram_client, "send_message", offline)
    await queue(client, token)
    now = datetime.now(UTC) + timedelta(seconds=1)
    async with db_factory() as db:
        owner = await db.get(User, uuid.UUID(owner_id))
        owner.telegram_chat_id = "12345"
        await db.commit()
        await fallguard.dispatch_fallguard_notifications(db, now)
        assert await fallguard.dispatch_fallguard_notifications(db, now + timedelta(seconds=2)) == 0
        owner.telegram_chat_id = "54321"
        await db.commit()
        await fallguard.dispatch_fallguard_notifications(db, now + timedelta(seconds=16))
        member = await db.scalar(select(CareGroupMember).where(CareGroupMember.user_id == owner.id))
        await db.delete(member)
        await db.commit()
        await fallguard.dispatch_fallguard_notifications(db, now + timedelta(minutes=1))
        row = await db.scalar(select(FallGuardDelivery))
        assert not row.delivered and row.attempts == 3 and "no longer" in row.error
    assert [x["chat_id"] for x in sent] == ["12345", "54321"]


async def test_caregiver_cannot_create_owner_monitoring_grant(client, db_factory):
    headers, schedule, owner_id = await setup_schedule(client)
    async with db_factory() as db:
        member = await db.scalar(
            select(CareGroupMember).where(CareGroupMember.user_id == uuid.UUID(owner_id))
        )
        member.role = GroupRole.CAREGIVER
        await db.commit()
    assert (
        await client.post(f"/api/v1/elders/{schedule['elder_id']}/fallguard-link", headers=headers)
    ).status_code == 403


async def test_fall_photo_uses_same_bot_and_linked_owner_through_real_client_payload(
    client, db_factory, monkeypatch
):
    headers, schedule, owner_id = await setup_schedule(client)
    token = await link_for(client, schedule["elder_id"], headers)
    async with db_factory() as db:
        (await db.get(User, uuid.UUID(owner_id))).telegram_chat_id = "313131"
        await db.commit()
    photo = b"\xff\xd8\xfffictional-jpeg-bytes"
    markup = {"inline_keyboard": [[{"text": "Checked", "callback_data": "ack:FALL-PHOTO"}]]}
    result = await queue(
        client,
        token,
        event="FALL-PHOTO",
        photo_base64=base64.b64encode(photo).decode(),
        reply_markup=markup,
    )
    assert result.status_code == 200
    requests = []

    def provider(request):
        requests.append(request)
        assert request.url.path == "/botFAKE_SHARED_BOT/sendPhoto"
        assert photo in request.content and b"313131" in request.content
        assert b"ack:FALL-PHOTO" in request.content
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    original = httpx.AsyncClient
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "FAKE_SHARED_BOT")
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(provider), **kw)
    )
    async with db_factory() as db:
        await fallguard.dispatch_fallguard_notifications(
            db, datetime.now(UTC) + timedelta(seconds=1)
        )
        row = await db.scalar(select(FallGuardDelivery))
        assert row.delivered and row.provider_message_id == "77"
    assert len(requests) == 1


async def test_shared_webhook_dispatches_ai_buttons_and_rejects_nonprivate_chats(
    client, monkeypatch
):
    from app.routers import integrations

    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "FAKE_WEBHOOK_SECRET")
    forwarded, answers = [], []

    class AiClient:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            forwarded.append(kwargs)
            assert url.endswith(":8010/v1/integrations/telegram/update")
            assert kwargs["headers"]["X-HealthGuard-Service-Key"] == KEY
            return httpx.Response(200, json={"handled": True}, request=httpx.Request("POST", url))

    async def answer(ident, text):
        answers.append(ident)

    monkeypatch.setattr(integrations.httpx, "AsyncClient", AiClient)
    monkeypatch.setattr(integrations.telegram_client, "answer_callback", answer)
    update = {
        "callback_query": {
            "id": "callback-1",
            "data": "ack:FALL-TEST",
            "from": {"id": 12345},
            "message": {"chat": {"id": 12345, "type": "private"}},
        }
    }
    headers = {"X-Telegram-Bot-Api-Secret-Token": "FAKE_WEBHOOK_SECRET"}
    response = await client.post(
        "/api/v1/integrations/telegram/webhook", headers=headers, json=update
    )
    assert response.status_code == 200 and response.json()["message"] == "handled"
    assert len(forwarded) == 1 and answers == ["callback-1"]
    update["callback_query"]["message"]["chat"]["type"] = "group"
    response = await client.post(
        "/api/v1/integrations/telegram/webhook", headers=headers, json=update
    )
    assert response.json()["message"] == "ignored" and len(forwarded) == 1
