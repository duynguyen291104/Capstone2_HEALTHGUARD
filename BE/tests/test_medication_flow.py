import uuid
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import func, select

from app.models import (
    AuditLog,
    DoseOccurrence,
    DoseResponse,
    DoseStatus,
    MedicationSchedule,
    NotificationAttempt,
    NotificationKind,
    User,
)
from app.services.scheduler import dispatch_notifications, ensure_occurrences, process_due_occurrences
from app.services.telegram import TelegramResult
from app.routers import medication_schedules


async def login(client, email: str, password: str):
    result = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert result.status_code == 200, result.text
    return result.json()


async def test_invitation_assignment_schedule_and_idempotent_response(client, db_factory, monkeypatch):
    owner_password = "owner-secure-password"
    owner = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Chu nha",
            "email": "owner@care.example.com",
            "password": owner_password,
        },
    )
    assert owner.status_code == 201, owner.text
    group = await client.post(
        "/api/v1/care-groups", json={"name": "Gia dinh test"}
    )
    assert group.status_code == 201, group.text
    group_id = group.json()["id"]
    headers = {"X-Care-Group-ID": group_id}
    elder = await client.post(
        "/api/v1/elders",
        headers=headers,
        json={"sex": "FEMALE", "height_cm": 160, "weight_kg": 60, "mobility_level": "INDEPENDENT", "sleep_habits": "Sleep 22:00-06:00",
            "emergency_contact_name": "Test contact", "emergency_contact_phone": "0900000000", "full_name": "Cu Ong",
            "date_of_birth": "1940-01-01",
            "diagnosed_conditions": ["Tang huyet ap"],
            "current_medications_note": "Theo don bac si",
        },
    )
    elder_id = elder.json()["id"]
    invalid_elder_update = await client.patch(
        f"/api/v1/elders/{elder_id}",
        headers=headers,
        json={"full_name": None},
    )
    assert invalid_elder_update.status_code == 422
    from conftest import register_test_account
    caregiver_id = await register_test_account("helper@care.example.com", name="Co Lan")
    invitation = await client.post(
        "/api/v1/care-groups/current/invitations",
        headers=headers,
        json={"email": "helper@care.example.com", "expires_in_hours": 24},
    )
    assert invitation.status_code == 201, invitation.text
    token = invitation.json()["invitation_token"]

    await client.post("/api/v1/auth/logout")
    wrong_email = await client.post(
        "/api/v1/auth/register-caregiver",
        json={
            "full_name": "Sai email",
            "email": "wrong@care.example.com",
            "password": "caregiver-password",
            "invitation_token": token,
        },
    )
    assert wrong_email.status_code == 403
    await login(client, "helper@care.example.com", "caregiver-password")
    caregiver = await client.post(f"/api/v1/invitations/{token}/accept")
    assert caregiver.status_code == 200, caregiver.text

    assert (await client.get(f"/api/v1/elders/{elder_id}", headers=headers)).status_code == 404
    cannot_create = await client.post(
        "/api/v1/elders", headers=headers, json={"full_name": "Khong duoc tao"}
    )
    assert cannot_create.status_code == 403

    await client.post("/api/v1/auth/logout")
    await login(client, "owner@care.example.com", owner_password)
    invalid_assignment = await client.put(
        f"/api/v1/elders/{elder_id}/caregivers/{caregiver_id}",
        headers=headers,
        json={
            "can_view_medications": False,
            "can_confirm_doses": True,
            "can_view_diagnoses": False,
        },
    )
    assert invalid_assignment.status_code == 422
    assignment = await client.put(
        f"/api/v1/elders/{elder_id}/caregivers/{caregiver_id}",
        headers=headers,
        json={
            "can_view_medications": True,
            "can_confirm_doses": True,
            "can_view_diagnoses": False,
        },
    )
    assert assignment.status_code == 200, assignment.text
    async with db_factory() as db:
        assignment_audit = await db.scalar(
            select(AuditLog).where(AuditLog.action == "CAREGIVER_ASSIGNED")
        )
        assert assignment_audit is not None
        assert assignment_audit.entity_id != "None"

    schedule = await client.post(
        f"/api/v1/elders/{elder_id}/medication-schedules",
        headers=headers,
        json={
            "medication_name": "Thuoc A",
            "dose_amount": "1",
            "dose_unit": "vien",
            "start_date": "2026-09-20",
            "time_of_day": "08:00:00",
            "days_of_week": [6],
            "timezone": "Asia/Ho_Chi_Minh",
            "reminder_offsets_minutes": [0, 15, 30, 45],
            "escalation_after_minutes": 60,
            "assigned_caregiver_user_id": caregiver_id,
        },
    )
    assert schedule.status_code == 201, schedule.text
    schedule_id = schedule.json()["id"]

    # Future occurrences are derived from the schedule. Editing the schedule
    # must remove them so the worker can recreate the correct times, while a
    # historic occurrence must stay attached to the old schedule version.
    async with db_factory() as db:
        db.add_all(
            [
                DoseOccurrence(
                    schedule_id=uuid.UUID(schedule_id),
                    scheduled_for=datetime.now(UTC) - timedelta(days=2),
                    status=DoseStatus.UNCONFIRMED,
                    next_action_at=None,
                ),
                DoseOccurrence(
                schedule_id=uuid.UUID(schedule_id),
                scheduled_for=datetime.now(UTC) + timedelta(days=2),
                status=DoseStatus.SCHEDULED,
                next_action_at=datetime.now(UTC) + timedelta(days=2),
                ),
            ]
        )
        await db.commit()
    class EditClock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime(2026, 9, 20, 0, 30, tzinfo=UTC)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    # The edit precedes the worker's simulated day. Real wall-clock time must
    # not make a September fixture effective only in October.
    with monkeypatch.context() as scoped:
        scoped.setattr(medication_schedules, "datetime", EditClock)
        changed = await client.patch(
            f"/api/v1/medication-schedules/{schedule_id}",
            headers=headers,
            json={"time_of_day": "08:05:00"},
        )
    assert changed.status_code == 200, changed.text
    assert changed.json()["id"] != schedule_id
    assert changed.json()["time_of_day"] == "08:05:00"
    invalid_schedule_update = await client.patch(
        f"/api/v1/medication-schedules/{schedule_id}",
        headers=headers,
        json={"time_of_day": None},
    )
    assert invalid_schedule_update.status_code == 422
    async with db_factory() as db:
        remaining = (await db.scalars(select(DoseOccurrence))).all()
        assert len(remaining) == 1
        assert remaining[0].schedule_id == uuid.UUID(schedule_id)
        old_schedule = await db.get(MedicationSchedule, uuid.UUID(schedule_id))
        new_schedule = await db.get(
            MedicationSchedule, uuid.UUID(changed.json()["id"])
        )
        assert old_schedule is not None and old_schedule.is_active is False
        assert new_schedule is not None and new_schedule.is_active is True
        assert new_schedule.time_of_day == time(8, 5)

    async with db_factory() as db:
        created = await ensure_occurrences(db, datetime(2026, 9, 20, 0, 30, tzinfo=UTC))
        assert created >= 1
        processed = await process_due_occurrences(
            db, datetime(2026, 9, 20, 1, 6, tzinfo=UTC)
        )
        assert processed == 1

    await client.post("/api/v1/auth/logout")
    await login(client, "helper@care.example.com", "caregiver-password")
    visible_elder = await client.get(f"/api/v1/elders/{elder_id}", headers=headers)
    assert visible_elder.status_code == 200
    assert visible_elder.json()["diagnosed_conditions"] is None

    caregiver_schedule_create = await client.post(
        f"/api/v1/elders/{elder_id}/medication-schedules",
        headers=headers,
        json={
            "medication_name": "Khong duoc tao",
            "dose_amount": "1",
            "dose_unit": "vien",
            "start_date": "2026-09-20",
            "time_of_day": "09:00:00",
        },
    )
    assert caregiver_schedule_create.status_code == 403

    doses = await client.get(
        "/api/v1/dose-occurrences?date=2026-09-20", headers=headers
    )
    assert doses.status_code == 200, doses.text
    dose = doses.json()[0]
    assert dose["can_respond"] is True
    payload = {"status": "ADMINISTERED", "note": "Da cho uong"}
    first_response = await client.post(
        f"/api/v1/dose-occurrences/{dose['id']}/responses", headers=headers, json=payload
    )
    assert first_response.status_code == 200, first_response.text
    assert first_response.json()["status"] == "ADMINISTERED"
    assert first_response.json()["response"]["responded_by_name"] == "Co Lan"
    assert first_response.json()["response"]["responded_by_user_id"] == caregiver_id
    retry = await client.post(
        f"/api/v1/dose-occurrences/{dose['id']}/responses", headers=headers, json=payload
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["response"]["responded_by_name"] == "Co Lan"

    async with db_factory() as db:
        count = await db.scalar(select(func.count()).select_from(DoseResponse))
        assert count == 1
        attempt = await db.scalar(select(NotificationAttempt).where(NotificationAttempt.kind == NotificationKind.REMINDER))
        assert attempt is not None
        assert attempt.delivery_attempt_count == 3
        assert attempt.next_attempt_at is None
        receipts = (await db.scalars(select(NotificationAttempt).where(NotificationAttempt.kind == NotificationKind.DOSE_CONFIRMED))).all()
        assert len(receipts) == 1
        receipt = receipts[0]
        assert receipt.recipient_user_id == uuid.UUID(owner.json()["user"]["id"])
        (await db.get(User, receipt.recipient_user_id)).telegram_chat_id = "12345"
        (await db.get(User, uuid.UUID(caregiver_id))).telegram_chat_id = "56789"
        await db.commit()

    from app.services import scheduler
    delivered = []

    async def fake_send(**kwargs):
        delivered.append(kwargs)
        return TelegramResult(True, message_id="fictional-receipt")

    monkeypatch.setattr(scheduler.telegram_client, "send_message", fake_send)
    async with db_factory() as db:
        assert await dispatch_notifications(db) == 1
        assert await dispatch_notifications(db) == 0
    assert len(delivered) == 1
    assert delivered[0]["chat_id"] == "12345"
    assert "ĐÃ CHO UỐNG" in delivered[0]["text"]
    assert "Co Lan" in delivered[0]["text"]
    assert "Thuoc A" in delivered[0]["text"]
    assert f"group={headers['X-Care-Group-ID']}" in delivered[0]["action_url"]

    # Leaving a group clears current access without erasing confirmations.
    left = await client.delete(f"/api/v1/care-groups/{headers['X-Care-Group-ID']}/membership")
    assert left.status_code == 204, left.text
    assert (await client.get("/api/v1/elders", headers=headers)).status_code == 403
    async with db_factory() as db:
        remaining = await db.get(MedicationSchedule, uuid.UUID(schedule_id))
        assert remaining.assigned_caregiver_user_id is None
    await client.post("/api/v1/auth/logout")
    await login(client, "owner@care.example.com", owner_password)
    history = await client.get("/api/v1/dose-occurrences?date=2026-09-20", headers=headers)
    assert history.status_code == 200, history.text
    historic_dose = next(item for item in history.json() if item["id"] == dose["id"])
    assert historic_dose["response"]["responded_by_name"] == "Co Lan"
    assert historic_dose["response"]["responded_by_user_id"] == caregiver_id
