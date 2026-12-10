from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.models import (
    AuditLog,
    CareGroupMember,
    DoseOccurrence,
    DoseResponse,
    DoseStatus,
    ElderProfile,
    GroupRole,
    Medication,
    MedicationSchedule,
    NotificationAttempt,
    NotificationKind,
    User,
)
from app.services.telegram import telegram_client


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def ensure_occurrences(
    db: AsyncSession,
    now: datetime | None = None,
    *,
    group_id: uuid.UUID | None = None,
    target_date: date | None = None,
) -> int:
    now = as_utc(now or datetime.now(UTC))
    settings = get_settings()
    if target_date is not None:
        timezone = ZoneInfo(settings.default_timezone)
        # Past dates are history, not a request to invent missed doses.
        if target_date < now.astimezone(timezone).date():
            return 0
        window_start = datetime.combine(target_date, time.min, timezone).astimezone(UTC)
        window_end = datetime.combine(target_date + timedelta(days=1), time.min, timezone).astimezone(UTC)
    else:
        window_start = now - timedelta(hours=24)
        window_end = now + timedelta(hours=settings.occurrence_horizon_hours)
    statement = (
        select(MedicationSchedule)
        .options(selectinload(MedicationSchedule.medication).selectinload(Medication.elder))
        .join(Medication, Medication.id == MedicationSchedule.medication_id)
        .join(ElderProfile, ElderProfile.id == Medication.elder_id)
        .where(
            MedicationSchedule.is_active.is_(True),
            Medication.is_active.is_(True),
            ElderProfile.is_active.is_(True),
        )
    )
    if group_id is not None:
        statement = statement.where(ElderProfile.group_id == group_id)
    schedules = (
        await db.scalars(
            statement.with_for_update(of=MedicationSchedule, skip_locked=target_date is None)
        )
    ).all()
    # Updated versions become effective only after their edit boundary. The
    # original start_date remains useful history and is not a generation fence.
    version_audits = (await db.scalars(select(AuditLog).where(
        AuditLog.action == "MEDICATION_SCHEDULE_UPDATED",
        AuditLog.entity_id.in_([str(schedule.id) for schedule in schedules]),
    ))).all() if schedules else []
    effective_times = {
        audit.entity_id: as_utc(datetime.fromisoformat(audit.details["effective_from"]))
        for audit in version_audits if audit.details.get("effective_from")
    }
    values: list[dict] = []
    for schedule in schedules:
        timezone = ZoneInfo(schedule.timezone)
        first_day = window_start.astimezone(timezone).date()
        last_day = window_end.astimezone(timezone).date()
        cursor = first_day
        while cursor <= last_day:
            medication = schedule.medication
            if (
                cursor.weekday() in schedule.days_of_week
                and cursor >= medication.start_date
                and (medication.end_date is None or cursor <= medication.end_date)
            ):
                local_time = datetime.combine(cursor, schedule.time_of_day, timezone)
                scheduled_for = local_time.astimezone(UTC)
                effective_from = effective_times.get(str(schedule.id))
                if (
                    window_start <= scheduled_for <= window_end
                    and (target_date is None or scheduled_for < window_end)
                    and (effective_from is None or scheduled_for >= effective_from)
                ):
                    values.append(
                        {
                            "id": uuid.uuid4(),
                            "schedule_id": schedule.id,
                            "scheduled_for": scheduled_for,
                            "status": DoseStatus.SCHEDULED,
                            "reminder_count": 0,
                            "next_action_at": scheduled_for,
                        }
                    )
            cursor += timedelta(days=1)
    if not values:
        return 0
    dialect = db.bind.dialect.name if db.bind else "postgresql"
    insert_fn = sqlite_insert if dialect == "sqlite" else pg_insert
    statement = insert_fn(DoseOccurrence).values(values).on_conflict_do_nothing(
        index_elements=["schedule_id", "scheduled_for"]
    )
    result = await db.execute(statement)
    await db.commit()
    return max(result.rowcount or 0, 0)




async def owner_recipients(db: AsyncSession, group_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        (
            await db.scalars(
                select(CareGroupMember.user_id)
                .join(User, User.id == CareGroupMember.user_id)
                .where(
                    CareGroupMember.group_id == group_id,
                    CareGroupMember.role == GroupRole.OWNER,
                    User.is_active.is_(True),
                )
            )
        ).all()
    )


async def enqueue_attempts(
    db: AsyncSession,
    occurrence_id: uuid.UUID,
    recipients: list[uuid.UUID],
    kind: NotificationKind,
    ordinal: int,
    now: datetime,
) -> None:
    if not recipients:
        return
    values = [
        {
            "id": uuid.uuid4(),
            "occurrence_id": occurrence_id,
            "recipient_user_id": recipient_id,
            "kind": kind,
            "ordinal": ordinal,
            "delivered": False,
            "delivery_attempt_count": 0,
            "next_attempt_at": now,
        }
        for recipient_id in recipients
    ]
    dialect = db.bind.dialect.name if db.bind else "postgresql"
    insert_fn = sqlite_insert if dialect == "sqlite" else pg_insert
    await db.execute(
        insert_fn(NotificationAttempt)
        .values(values)
        .on_conflict_do_nothing(
            index_elements=["occurrence_id", "recipient_user_id", "kind", "ordinal"]
        )
    )


async def process_due_occurrences(
    db: AsyncSession, now: datetime | None = None, batch_size: int = 100
) -> int:
    now = as_utc(now or datetime.now(UTC))
    occurrences = (
        await db.scalars(
            select(DoseOccurrence)
            .options(
                selectinload(DoseOccurrence.schedule)
                .selectinload(MedicationSchedule.medication)
                .selectinload(Medication.elder)
            )
            .join(MedicationSchedule, MedicationSchedule.id == DoseOccurrence.schedule_id)
            .join(Medication, Medication.id == MedicationSchedule.medication_id)
            .join(ElderProfile, ElderProfile.id == Medication.elder_id)
            .where(
                DoseOccurrence.status.in_([DoseStatus.SCHEDULED, DoseStatus.DUE]),
                DoseOccurrence.next_action_at.is_not(None),
                DoseOccurrence.next_action_at <= now,
                ElderProfile.is_active.is_(True),
            )
            .order_by(DoseOccurrence.next_action_at)
            .limit(batch_size)
            .with_for_update(of=DoseOccurrence, skip_locked=True)
        )
    ).all()
    for occurrence in occurrences:
        schedule = occurrence.schedule
        scheduled_for = as_utc(occurrence.scheduled_for)
        escalation_at = scheduled_for + timedelta(minutes=schedule.escalation_after_minutes)
        if now >= escalation_at:
            occurrence.status = DoseStatus.UNCONFIRMED
            occurrence.next_action_at = None
            occurrence.escalated_at = now
            recipients = await owner_recipients(db, schedule.medication.elder.group_id)
            await enqueue_attempts(
                db,
                occurrence.id,
                recipients,
                NotificationKind.ESCALATION,
                1,
                now,
            )
            continue

        offsets = schedule.reminder_offsets_minutes
        applicable_ordinal = max(
            index + 1
            for index, offset in enumerate(offsets)
            if scheduled_for + timedelta(minutes=offset) <= now
        )
        ordinal = max(occurrence.reminder_count + 1, applicable_ordinal)
        ordinal = min(ordinal, len(offsets))
        recipients = await owner_recipients(db, schedule.medication.elder.group_id)
        await enqueue_attempts(
            db,
            occurrence.id,
            recipients,
            NotificationKind.REMINDER,
            ordinal,
            now,
        )
        occurrence.status = DoseStatus.DUE
        occurrence.reminder_count = ordinal
        future_offsets = [
            offset
            for offset in offsets[ordinal:]
            if scheduled_for + timedelta(minutes=offset) > now
        ]
        occurrence.next_action_at = (
            scheduled_for + timedelta(minutes=future_offsets[0])
            if future_offsets
            else escalation_at
        )
    await db.commit()
    return len(occurrences)


def notification_text(attempt: NotificationAttempt) -> tuple[str, str]:
    occurrence = attempt.occurrence
    schedule = occurrence.schedule
    medication = schedule.medication
    elder = medication.elder
    local_time = as_utc(occurrence.scheduled_for).astimezone(ZoneInfo(schedule.timezone))
    amount = format(medication.dose_amount, "f")
    if "." in amount:
        amount = amount.rstrip("0").rstrip(".")
    dose = f"{amount} {medication.dose_unit}"
    if attempt.kind == NotificationKind.DOSE_CONFIRMED:
        response = occurrence.response
        responder = response.responded_by
        who = responder.full_name if responder else "Người chăm sóc"
        confirmed_time = as_utc(response.administered_at or response.responded_at).astimezone(ZoneInfo(schedule.timezone))
        return (
            "HealthGuard • ĐÃ CHO UỐNG\n"
            f"Người được chăm sóc: {elder.full_name}\n"
            f"Thuốc: {medication.name} – {dose}\n"
            f"Người xác nhận: {who}\n"
            f"Thời điểm đã cho uống: {confirmed_time:%H:%M %d/%m/%Y}",
            "Xem kết quả",
        )
    if attempt.kind == NotificationKind.REMINDER:
        text = (
            "HealthGuard nhắc lịch thuốc\n"
            f"Người được chăm sóc: {elder.full_name}\n"
            f"Thuốc: {medication.name} – {dose}\n"
            f"Giờ dự kiến: {local_time:%H:%M %d/%m/%Y}\n"
            "Hãy mở ứng dụng để xác nhận sau khi đã thực hiện."
        )
        return text, "Mở và xác nhận"
    text = (
        "HealthGuard cần người nhà kiểm tra\n"
        f"Chưa có xác nhận cho lịch thuốc của {elder.full_name}.\n"
        f"Thuốc: {medication.name} – {dose}\n"
        f"Giờ dự kiến: {local_time:%H:%M %d/%m/%Y}\n"
        "Trạng thái này chỉ có nghĩa là chưa được xác nhận."
    )
    return text, "Mở để kiểm tra"


async def dispatch_notifications(
    db: AsyncSession, now: datetime | None = None, batch_size: int = 100
) -> int:
    now = as_utc(now or datetime.now(UTC))
    attempts = (
        await db.scalars(
            select(NotificationAttempt)
            .join(DoseOccurrence, DoseOccurrence.id == NotificationAttempt.occurrence_id)
            .options(
                selectinload(NotificationAttempt.recipient),
                selectinload(NotificationAttempt.occurrence)
                .selectinload(DoseOccurrence.schedule)
                .selectinload(MedicationSchedule.medication)
                .selectinload(Medication.elder),
                selectinload(NotificationAttempt.occurrence)
                .selectinload(DoseOccurrence.response)
                .selectinload(DoseResponse.responded_by),
            )
            .where(
                NotificationAttempt.delivered.is_(False),
                NotificationAttempt.delivery_attempt_count < 3,
                or_(
                    NotificationAttempt.next_attempt_at.is_(None),
                    NotificationAttempt.next_attempt_at <= now,
                ),
            )
            .order_by(NotificationAttempt.sent_at)
            .limit(batch_size)
            .with_for_update(of=[DoseOccurrence, NotificationAttempt], skip_locked=True)
        )
    ).all()
    settings = get_settings()
    for attempt in attempts:
        occurrence = attempt.occurrence
        expected_status = {
            NotificationKind.REMINDER: DoseStatus.DUE,
            NotificationKind.ESCALATION: DoseStatus.UNCONFIRMED,
            NotificationKind.DOSE_CONFIRMED: DoseStatus.ADMINISTERED,
        }[attempt.kind]
        if occurrence.status != expected_status or (
            attempt.kind == NotificationKind.DOSE_CONFIRMED and occurrence.response is None
        ):
            attempt.delivery_attempt_count = 3
            attempt.next_attempt_at = None
            attempt.error = "Notification no longer applies to this dose"
            continue
        if attempt.kind == NotificationKind.REMINDER and attempt.ordinal < occurrence.reminder_count:
            attempt.delivery_attempt_count = 3
            attempt.next_attempt_at = None
            attempt.error = "A newer reminder superseded this attempt"
            continue

        schedule = occurrence.schedule
        if (
            not schedule.medication.elder.is_active
        ):
            attempt.delivery_attempt_count = 3
            attempt.next_attempt_at = None
            attempt.error = "Medication schedule is inactive"
            continue
        # Recheck at dispatch so pending reminders created under the old
        # caregiver routing policy cannot be sent after this change.
        eligible_recipients = await owner_recipients(db, schedule.medication.elder.group_id)
        if attempt.recipient_user_id not in eligible_recipients:
            attempt.delivery_attempt_count = 3
            attempt.next_attempt_at = None
            attempt.error = "Telegram notifications are only sent to current household owners"
            continue

        text, label = notification_text(attempt)
        local_date = as_utc(occurrence.scheduled_for).astimezone(
            ZoneInfo(schedule.timezone)
        ).date().isoformat()
        url = (
            f"{settings.frontend_base_url.rstrip('/')}/hom-nay"
            f"?date={local_date}&occurrence={attempt.occurrence_id}&group={schedule.medication.elder.group_id}"
        )
        result = await telegram_client.send_message(
            chat_id=attempt.recipient.telegram_chat_id,
            text=text,
            action_url=url,
            action_label=label,
        )
        if not result.attempted:
            # Local-only runs and an unlinked account are not provider failures.
            # Keep the retry budget for actual requests once Telegram is ready.
            attempt.error = result.error
            attempt.next_attempt_at = now + timedelta(minutes=5)
            continue
        attempt.delivery_attempt_count += 1
        attempt.delivered = result.delivered
        attempt.provider_message_id = result.message_id
        attempt.error = result.error
        if result.delivered:
            attempt.delivered_at = now
            attempt.next_attempt_at = None
        elif attempt.delivery_attempt_count < 3:
            attempt.next_attempt_at = now + timedelta(minutes=5)
        else:
            attempt.next_attempt_at = None
    await db.commit()
    return len(attempts)
