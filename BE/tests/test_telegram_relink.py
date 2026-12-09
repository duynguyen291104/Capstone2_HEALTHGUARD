"""Account transfer requires proof from the correct private chat, then explicit consent."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import CareGroupMember, GroupRole, TelegramLinkCode, User
from app.routers import integrations
from app.services.telegram import TelegramResult


@pytest.fixture
async def relink(client, db_factory, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "telegram_bot_username", "fake_relink_bot")
    monkeypatch.setattr(settings, "telegram_bot_token", "fake-token")
    monkeypatch.setattr(settings, "telegram_webhook_secret", "fake-webhook-secret")
    sent, answers = [], []

    async def send(**kwargs):
        sent.append(kwargs)
        return TelegramResult(True, "fake-message")

    async def answer(ident, text):
        answers.append((ident, text))

    monkeypatch.setattr(integrations.telegram_client, "send_message", send)
    monkeypatch.setattr(integrations.telegram_client, "answer_callback", answer)
    old = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Old owner",
            "email": "old-relink@example.com",
            "password": "old-relink-password",
        },
    )
    old_id = uuid.UUID(old.json()["user"]["id"])
    async with db_factory() as db:
        (await db.get(User, old_id)).telegram_chat_id = "12345"
        await db.commit()
    new = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "New owner",
            "email": "new-relink@example.com",
            "password": "new-relink-password",
        },
    )
    new_id = uuid.UUID(new.json()["user"]["id"])
    group = await client.post("/api/v1/care-groups", json={"name": "New owner's group"})
    headers = {"X-Care-Group-ID": group.json()["id"]}
    link = await client.post("/api/v1/auth/telegram-link")
    raw_code = link.json()["deep_link"].split("?start=")[1]
    provider = {"X-Telegram-Bot-Api-Secret-Token": "fake-webhook-secret"}

    async def start():
        return await client.post(
            "/api/v1/integrations/telegram/webhook",
            headers=provider,
            json={
                "message": {
                    "text": f"/start {raw_code}",
                    "from": {"id": 12345},
                    "chat": {"id": 12345, "type": "private"},
                }
            },
        )

    async def callback(data, *, chat_id=12345, sender_id=None, chat_type="private"):
        return await client.post(
            "/api/v1/integrations/telegram/webhook",
            headers=provider,
            json={
                "callback_query": {
                    "id": "fake-callback",
                    "data": data,
                    "from": {"id": chat_id if sender_id is None else sender_id},
                    "message": {"chat": {"id": chat_id, "type": chat_type}},
                }
            },
        )

    return old_id, new_id, sent, answers, headers, start, callback


async def test_transfer_changes_neither_account_until_confirmed_in_same_chat(
    client, db_factory, relink
):
    old_id, new_id, sent, _, _, start, callback = relink
    assert (await start()).json()["message"] == "confirmation required"
    button = sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert len(button.encode()) <= 64
    assert (await client.get("/api/v1/auth/me")).json()["user"]["telegram_linked"] is False
    async with db_factory() as db:
        assert (await db.get(User, old_id)).telegram_chat_id == "12345"
    assert (await callback(button, chat_id=99999)).json()["message"] == "invalid confirmation"
    assert (await callback(button, sender_id=99999)).json()["message"] == "ignored"
    assert (await callback(button, chat_type="group")).json()["message"] == "ignored"
    assert (await callback(button[:-1] + ("A" if button[-1] != "A" else "B"))).json()[
        "message"
    ] == "invalid confirmation"
    assert (await callback(button)).json()["message"] == "linked"
    async with db_factory() as db:
        assert (await db.get(User, old_id)).telegram_chat_id is None
        assert (await db.get(User, new_id)).telegram_chat_id == "12345"
    assert (await callback(button)).json()["message"] == "expired confirmation"
    assert (await client.get("/api/v1/auth/me")).json()["user"]["telegram_linked"] is True


@pytest.mark.parametrize("cause", ["cancel", "expired", "new_code", "disabled"])
async def test_cancel_expiry_reissue_or_disabled_target_keeps_previous_link(
    client, db_factory, relink, cause
):
    old_id, new_id, sent, _, _, start, callback = relink
    await start()
    buttons = sent[-1]["reply_markup"]["inline_keyboard"][0]
    confirm = buttons[0]["callback_data"]
    if cause == "cancel":
        assert (await callback(buttons[1]["callback_data"])).json()["message"] == "link cancelled"
    elif cause == "new_code":
        await client.post("/api/v1/auth/telegram-link")
    else:
        async with db_factory() as db:
            if cause == "disabled":
                (await db.get(User, new_id)).is_active = False
            else:
                code = await db.scalar(
                    select(TelegramLinkCode).where(TelegramLinkCode.user_id == new_id)
                )
                code.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()
    assert (await callback(confirm)).json()["message"] == "expired confirmation"
    async with db_factory() as db:
        assert (await db.get(User, old_id)).telegram_chat_id == "12345"
        assert (await db.get(User, new_id)).telegram_chat_id is None


async def test_delivery_probe_targets_authenticated_owner_and_reports_provider_failure(
    client, db_factory, relink, monkeypatch
):
    _, new_id, sent, _, headers, start, callback = relink
    assert (await client.post("/api/v1/auth/telegram-test", headers=headers)).status_code == 409
    await start()
    await callback(sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
    result = await client.post("/api/v1/auth/telegram-test", headers=headers)
    assert result.status_code == 200
    assert sent[-1]["chat_id"] == "12345" and "TIN KIỂM TRA" in sent[-1]["text"]
    assert (await client.post("/api/v1/auth/telegram-test", headers=headers)).status_code == 429
    from app.routers import auth

    auth._telegram_test_times.clear()

    async def failed(**kwargs):
        return TelegramResult(False, error="Fictional blocked bot")

    monkeypatch.setattr(integrations.telegram_client, "send_message", failed)
    result = await client.post("/api/v1/auth/telegram-test", headers=headers)
    assert (
        result.status_code == 502 and result.json()["error"]["code"] == "TELEGRAM_DELIVERY_FAILED"
    )
    async with db_factory() as db:
        member = await db.scalar(select(CareGroupMember).where(CareGroupMember.user_id == new_id))
        member.role = GroupRole.CAREGIVER
        await db.commit()
    assert (await client.post("/api/v1/auth/telegram-test", headers=headers)).status_code == 403


async def test_confirmed_transfer_routes_both_medication_and_fall_to_new_owner(
    client,
    db_factory,
    relink,
    monkeypatch,
):
    from app.services import fallguard, scheduler
    from test_shared_telegram import KEY, link_for, queue

    _, _, sent, _, headers, start, callback = relink
    monkeypatch.setattr(get_settings(), "fallguard_service_key", KEY)
    await start()
    await callback(sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
    sent.clear()
    elder = await client.post(
        "/api/v1/elders",
        headers=headers,
        json={"date_of_birth": "1960-01-01", "sex": "FEMALE", "height_cm": 160, "weight_kg": 60, "mobility_level": "INDEPENDENT", "sleep_habits": "Sleep 22:00-06:00", 
            "full_name": "Test elder",
            "emergency_contact_name": "Test contact",
            "emergency_contact_phone": "0900000000",
        },
    )
    assert elder.status_code == 201
    elder_id = elder.json()["id"]
    schedule = await client.post(
        f"/api/v1/elders/{elder_id}/medication-schedules",
        headers=headers,
        json={
            "medication_name": "Fictional medicine",
            "dose_amount": 1,
            "dose_unit": "viên",
            "start_date": "2026-10-05",
            "time_of_day": "08:00:00",
            "days_of_week": [0],
            "timezone": "Asia/Ho_Chi_Minh",
            "reminder_offsets_minutes": [0, 15],
            "escalation_after_minutes": 60,
        },
    )
    assert schedule.status_code == 201, schedule.text
    grant = await link_for(client, elder_id, headers)
    assert (await queue(client, grant, event="FALL-AFTER-RELINK")).status_code == 200
    async with db_factory() as db:
        await scheduler.ensure_occurrences(db, datetime(2026, 10, 5, 0, 50, tzinfo=UTC))
        await scheduler.process_due_occurrences(db, datetime(2026, 10, 5, 1, 1, tzinfo=UTC))
        await scheduler.dispatch_notifications(db, datetime(2026, 10, 5, 1, 1, tzinfo=UTC))
        await fallguard.dispatch_fallguard_notifications(
            db, datetime.now(UTC) + timedelta(seconds=1)
        )
    assert len(sent) == 2
    assert {message["chat_id"] for message in sent} == {"12345"}
    assert "nhắc lịch thuốc" in sent[0]["text"]
    assert "Fictional fall alert" in sent[1]["text"]
