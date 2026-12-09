import uuid
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.main import app
from app.models import (
    AuditLog,
    CareGroupMember,
    CaregiverAssignment,
    DoseOccurrence,
    DoseResponse,
    DoseResponseType,
    DoseStatus,
    GroupRole,
    MedicationSchedule,
    NotificationAttempt,
    NotificationKind,
)
from test_medication_regressions import setup_schedule
from test_elder_profile_validation import VALID as ELDER


BODY = {
    "medication_name": "Fictional second medicine",
    "dose_amount": "1",
    "dose_unit": "viên",
    "start_date": "2026-10-01",
    "time_of_day": "09:00:00",
    "days_of_week": list(range(7)),
}


def endpoint(elder_id):
    return f"/api/v1/elders/{elder_id}/medication-schedules/archive"


async def stop(client, headers, schedule):
    result = await client.delete(f"/api/v1/medication-schedules/{schedule['id']}", headers=headers)
    assert result.status_code == 204


async def test_archive_keeps_dose_response_notification_history_and_calendar(client, db_factory):
    headers, schedule, owner_id = await setup_schedule(client)
    now = datetime.now(UTC)
    async with db_factory() as db:
        occurrence = DoseOccurrence(
            schedule_id=uuid.UUID(schedule["id"]), scheduled_for=now, status=DoseStatus.ADMINISTERED
        )
        db.add(occurrence)
        await db.flush()
        response = DoseResponse(
            occurrence_id=occurrence.id,
            responded_by_user_id=uuid.UUID(owner_id),
            response_type=DoseResponseType.ADMINISTERED,
        )
        notification = NotificationAttempt(
            occurrence_id=occurrence.id,
            recipient_user_id=uuid.UUID(owner_id),
            kind=NotificationKind.REMINDER,
            ordinal=1,
            delivered=True,
        )
        db.add_all([response, notification])
        await db.commit()
        dose_id, response_id, notification_id = occurrence.id, response.id, notification.id
    await stop(client, headers, schedule)
    deleted = await client.post(
        endpoint(schedule["elder_id"]), headers=headers, json={"schedule_ids": [schedule["id"]]}
    )
    assert deleted.status_code == 204
    assert (
        await client.get(
            f"/api/v1/elders/{schedule['elder_id']}/medication-schedules", headers=headers
        )
    ).json() == []
    async with db_factory() as db:
        assert (await db.get(MedicationSchedule, uuid.UUID(schedule["id"]))).archived_at is not None
        assert (await db.get(DoseOccurrence, dose_id)).status == DoseStatus.ADMINISTERED
        assert (await db.get(DoseResponse, response_id)).responded_by_user_id == uuid.UUID(owner_id)
        assert (await db.get(NotificationAttempt, notification_id)).delivered is True
        assert (
            await db.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "MEDICATION_SCHEDULE_ARCHIVED")
            )
            == 1
        )
    from zoneinfo import ZoneInfo

    day = now.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
    calendar = await client.get(f"/api/v1/dose-occurrences?date={day}", headers=headers)
    assert calendar.status_code == 200
    assert any(item["id"] == str(dose_id) for item in calendar.json())


async def test_bulk_archive_is_deduplicated_idempotent_and_keeps_active_schedules(
    client, db_factory
):
    headers, first, _ = await setup_schedule(client)
    second = (
        await client.post(
            f"/api/v1/elders/{first['elder_id']}/medication-schedules", headers=headers, json=BODY
        )
    ).json()
    active = (
        await client.post(
            f"/api/v1/elders/{first['elder_id']}/medication-schedules",
            headers=headers,
            json={**BODY, "time_of_day": "10:00:00"},
        )
    ).json()
    for schedule in (first, second):
        await stop(client, headers, schedule)
    ids = [first["id"], second["id"], first["id"]]
    for _ in range(2):
        assert (
            await client.post(
                endpoint(first["elder_id"]), headers=headers, json={"schedule_ids": ids}
            )
        ).status_code == 204
    listed = await client.get(
        f"/api/v1/elders/{first['elder_id']}/medication-schedules", headers=headers
    )
    assert [item["id"] for item in listed.json()] == [active["id"]]
    async with db_factory() as db:
        assert await db.scalar(select(func.count()).select_from(MedicationSchedule)) == 3
        assert (
            await db.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == "MEDICATION_SCHEDULE_ARCHIVED")
            )
            == 2
        )


async def test_batch_with_active_or_missing_id_rejects_every_change(client, db_factory):
    headers, stopped, _ = await setup_schedule(client)
    active = (
        await client.post(
            f"/api/v1/elders/{stopped['elder_id']}/medication-schedules", headers=headers, json=BODY
        )
    ).json()
    await stop(client, headers, stopped)
    for bad_id, status in ((active["id"], 409), (str(uuid.uuid4()), 404)):
        result = await client.post(
            endpoint(stopped["elder_id"]),
            headers=headers,
            json={"schedule_ids": [stopped["id"], bad_id]},
        )
        assert result.status_code == status
        async with db_factory() as db:
            assert (await db.get(MedicationSchedule, uuid.UUID(stopped["id"]))).archived_at is None


async def test_foreign_profile_and_household_ids_cannot_be_archived(client, db_factory):
    headers, first, _ = await setup_schedule(client)
    await stop(client, headers, first)
    other_elder = (await client.post("/api/v1/elders", headers=headers, json=ELDER)).json()
    other = (
        await client.post(
            f"/api/v1/elders/{other_elder['id']}/medication-schedules", headers=headers, json=BODY
        )
    ).json()
    await stop(client, headers, other)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as foreign:
        await foreign.post(
            "/api/v1/auth/register",
            json={
                "full_name": "Other owner",
                "email": "archive-other@example.com",
                "password": "archive-other-password",
            },
        )
        await foreign.post("/api/v1/care-groups", json={"name": "Other group"})
        elder = (await foreign.post("/api/v1/elders", json=ELDER)).json()
        foreign_schedule = (
            await foreign.post(f"/api/v1/elders/{elder['id']}/medication-schedules", json=BODY)
        ).json()
        await stop(foreign, {}, foreign_schedule)
    for other_id in (other["id"], foreign_schedule["id"]):
        assert (
            await client.post(
                endpoint(first["elder_id"]),
                headers=headers,
                json={"schedule_ids": [first["id"], other_id]},
            )
        ).status_code == 404
    async with db_factory() as db:
        assert (await db.get(MedicationSchedule, uuid.UUID(first["id"]))).archived_at is None


async def test_caregiver_and_signed_out_user_cannot_archive(client, db_factory):
    headers, schedule, owner_id = await setup_schedule(client)
    await stop(client, headers, schedule)
    async with db_factory() as db:
        member = await db.scalar(
            select(CareGroupMember).where(CareGroupMember.user_id == uuid.UUID(owner_id))
        )
        member.role = GroupRole.CAREGIVER
        db.add(
            CaregiverAssignment(
                elder_id=uuid.UUID(schedule["elder_id"]),
                caregiver_user_id=uuid.UUID(owner_id),
                assigned_by_user_id=uuid.UUID(owner_id),
            )
        )
        await db.commit()
    assert (
        await client.post(
            endpoint(schedule["elder_id"]), headers=headers, json={"schedule_ids": [schedule["id"]]}
        )
    ).status_code == 403
    await client.post("/api/v1/auth/logout")
    assert (
        await client.post(
            endpoint(schedule["elder_id"]), headers=headers, json={"schedule_ids": [schedule["id"]]}
        )
    ).status_code == 401
    async with db_factory() as db:
        assert (await db.get(MedicationSchedule, uuid.UUID(schedule["id"]))).archived_at is None


@pytest.mark.parametrize("ids", [[], ["bad-uuid"], [str(uuid.uuid4()) for _ in range(101)]])
async def test_invalid_selection_is_rejected(client, ids):
    headers, schedule, _ = await setup_schedule(client)
    assert (
        await client.post(
            endpoint(schedule["elder_id"]), headers=headers, json={"schedule_ids": ids}
        )
    ).status_code == 422


async def test_retrying_original_import_cannot_resurrect_archived_schedule(client, db_factory):
    headers, schedule, _ = await setup_schedule(client)
    keyed = {**headers, "Idempotency-Key": str(uuid.uuid4())}
    created = await client.post(
        f"/api/v1/elders/{schedule['elder_id']}/medication-schedules", headers=keyed, json=BODY
    )
    assert created.status_code == 201
    saved = created.json()
    await stop(client, headers, saved)
    assert (
        await client.post(
            endpoint(schedule["elder_id"]), headers=headers, json={"schedule_ids": [saved["id"]]}
        )
    ).status_code == 204
    retry = await client.post(
        f"/api/v1/elders/{schedule['elder_id']}/medication-schedules", headers=keyed, json=BODY
    )
    assert retry.status_code == 409 and retry.json()["error"]["code"] == "SCHEDULE_ARCHIVED"
    async with db_factory() as db:
        assert await db.scalar(select(func.count()).select_from(MedicationSchedule)) == 2
