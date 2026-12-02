import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.audit import add_audit
from app.config import get_settings
from app.dependencies import CurrentUser, DbSession, GroupCtx
from app.errors import AppError, not_found
from app.models import (
    CareGroupMember,
    CaregiverAssignment,
    DoseOccurrence,
    DoseResponse,
    DoseResponseType,
    DoseStatus,
    ElderProfile,
    GroupRole,
    Medication,
    MedicationSchedule,
    NotificationAttempt,
    NotificationKind,
)
from app.schemas import DoseOccurrenceOut, DoseResponseCreate, DoseResponseOut
from app.services.scheduler import enqueue_attempts, ensure_occurrences, owner_recipients


router = APIRouter(prefix="/dose-occurrences", tags=["dose-occurrences"])


def occurrence_out(occurrence: DoseOccurrence, *, can_respond: bool) -> DoseOccurrenceOut:
    schedule = occurrence.schedule
    medication = schedule.medication
    elder = medication.elder
    response_out = None
    if occurrence.response:
        response_out = DoseResponseOut.model_validate(occurrence.response)
        responder = occurrence.response.responded_by
        response_out.responded_by_name = responder.full_name if responder else None
    return DoseOccurrenceOut(
        id=occurrence.id,
        elder_id=elder.id,
        elder_name=elder.full_name,
        schedule_id=schedule.id,
        medication_name=medication.name,
        dose_amount=medication.dose_amount,
        dose_unit=medication.dose_unit,
        instructions=medication.instructions,
        scheduled_for=occurrence.scheduled_for,
        status=occurrence.status,
        reminder_count=occurrence.reminder_count,
        can_respond=bool(
            can_respond
            and elder.is_active
            and occurrence.response is None
            and occurrence.status in {DoseStatus.SCHEDULED, DoseStatus.DUE, DoseStatus.UNCONFIRMED}
            and aware_utc(occurrence.scheduled_for) <= datetime.now(UTC)
        ),
        response=response_out,
    )


def occurrence_load_options():
    return (
        selectinload(DoseOccurrence.schedule)
        .selectinload(MedicationSchedule.medication)
        .selectinload(Medication.elder),
        selectinload(DoseOccurrence.response).selectinload(DoseResponse.responded_by),
    )


def aware_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def same_response(response: DoseResponse, payload: DoseResponseCreate, user_id: uuid.UUID) -> bool:
    return bool(
        response.responded_by_user_id == user_id
        and response.response_type == payload.status
        and response.reason == payload.reason_code
        and response.notes == payload.note
        and (
            payload.administered_at is None
            or response.administered_at is not None
            and aware_utc(response.administered_at) == aware_utc(payload.administered_at)
        )
    )


@router.get("", response_model=list[DoseOccurrenceOut])
async def list_occurrences(
    context: GroupCtx,
    user: CurrentUser,
    db: DbSession,
    target_date: date | None = Query(default=None, alias="date"),
) -> list[DoseOccurrenceOut]:
    timezone = ZoneInfo(get_settings().default_timezone)
    day = target_date or datetime.now(timezone).date()
    # Viewing today's/future calendar must not depend on the worker's next poll.
    # This only creates unique dose rows; delivery remains the worker's job.
    await ensure_occurrences(db, group_id=context.group_id, target_date=day)
    start = datetime.combine(day, time.min, timezone).astimezone(UTC)
    end = datetime.combine(day, time.max, timezone).astimezone(UTC)

    statement = (
        select(DoseOccurrence)
        .options(*occurrence_load_options())
        .join(MedicationSchedule, MedicationSchedule.id == DoseOccurrence.schedule_id)
        .join(Medication, Medication.id == MedicationSchedule.medication_id)
        .join(ElderProfile, ElderProfile.id == Medication.elder_id)
        .where(
            ElderProfile.group_id == context.group_id,
            DoseOccurrence.scheduled_for >= start,
            DoseOccurrence.scheduled_for <= end,
        )
    )
    if context.role == GroupRole.CAREGIVER:
        statement = statement.join(
            CaregiverAssignment,
            CaregiverAssignment.elder_id == ElderProfile.id,
        ).where(
            CaregiverAssignment.caregiver_user_id == user.id,
            CaregiverAssignment.can_view_medications.is_(True),
        )
    occurrences = (await db.scalars(statement.order_by(DoseOccurrence.scheduled_for))).unique().all()
    if context.role == GroupRole.OWNER:
        return [occurrence_out(item, can_respond=True) for item in occurrences]

    elder_ids = {item.schedule.medication.elder_id for item in occurrences}
    assignments = (
        await db.scalars(
            select(CaregiverAssignment).where(
                CaregiverAssignment.elder_id.in_(elder_ids),
                CaregiverAssignment.caregiver_user_id == user.id,
            )
        )
    ).all() if elder_ids else []
    permissions = {item.elder_id: item for item in assignments}
    return [
        occurrence_out(
            item,
            can_respond=bool(
                permissions.get(item.schedule.medication.elder_id)
                and permissions[item.schedule.medication.elder_id].can_view_medications
                and permissions[item.schedule.medication.elder_id].can_confirm_doses
                and (
                    item.schedule.assigned_caregiver_user_id is None
                    or item.schedule.assigned_caregiver_user_id == user.id
                )
            ),
        )
        for item in occurrences
    ]


async def get_occurrence_for_group(
    occurrence_id: uuid.UUID,
    group_id: uuid.UUID,
    db: DbSession,
) -> DoseOccurrence:
    occurrence = await db.scalar(
        select(DoseOccurrence)
        .options(*occurrence_load_options())
        .join(MedicationSchedule, MedicationSchedule.id == DoseOccurrence.schedule_id)
        .join(Medication, Medication.id == MedicationSchedule.medication_id)
        .join(ElderProfile, ElderProfile.id == Medication.elder_id)
        .where(DoseOccurrence.id == occurrence_id, ElderProfile.group_id == group_id)
        .with_for_update(of=DoseOccurrence)
    )
    if not occurrence:
        raise not_found("Lần uống thuốc")
    return occurrence


@router.post("/{occurrence_id}/responses", response_model=DoseOccurrenceOut)
async def respond_to_occurrence(
    occurrence_id: uuid.UUID,
    payload: DoseResponseCreate,
    context: GroupCtx,
    user: CurrentUser,
    db: DbSession,
) -> DoseOccurrenceOut:
    if context.role == GroupRole.CAREGIVER:
        membership = await db.scalar(select(CareGroupMember.id).where(
            CareGroupMember.group_id == context.group_id,
            CareGroupMember.user_id == user.id,
            CareGroupMember.role == GroupRole.CAREGIVER,
        ).with_for_update())
        if not membership:
            raise AppError(403, "DOSE_CONFIRMATION_DENIED", "Bạn không còn thuộc nhóm chăm sóc")
    occurrence = await get_occurrence_for_group(occurrence_id, context.group_id, db)
    schedule = occurrence.schedule
    elder = schedule.medication.elder

    if not elder.is_active:
        raise AppError(409, "ELDER_INACTIVE", "Hồ sơ đã ngừng theo dõi")

    if context.role == GroupRole.CAREGIVER:
        assignment = await db.scalar(
            select(CaregiverAssignment).where(
                CaregiverAssignment.elder_id == elder.id,
                CaregiverAssignment.caregiver_user_id == user.id,
                CaregiverAssignment.can_view_medications.is_(True),
                CaregiverAssignment.can_confirm_doses.is_(True),
            )
        )
        if not assignment:
            raise AppError(403, "DOSE_CONFIRMATION_DENIED", "Bạn không có quyền xác nhận lần uống này")
        if (
            schedule.assigned_caregiver_user_id
            and schedule.assigned_caregiver_user_id != user.id
        ):
            raise AppError(403, "DOSE_ASSIGNED_TO_ANOTHER", "Lần uống này được giao cho người khác")

    if occurrence.status == DoseStatus.CANCELLED:
        raise AppError(409, "DOSE_CANCELLED", "Lần uống này đã bị hủy")
    if occurrence.response:
        existing = occurrence.response
        if same_response(existing, payload, user.id):
            return occurrence_out(occurrence, can_respond=True)
        raise AppError(409, "DOSE_ALREADY_RESPONDED", "Lần uống này đã được phản hồi")

    now = datetime.now(UTC)
    scheduled_for = aware_utc(occurrence.scheduled_for)
    if scheduled_for > now:
        raise AppError(409, "DOSE_NOT_DUE", "Chưa đến giờ thực hiện lần uống này")
    if occurrence.status not in {
        DoseStatus.SCHEDULED,
        DoseStatus.DUE,
        DoseStatus.UNCONFIRMED,
    }:
        raise AppError(409, "DOSE_NOT_ACTIONABLE", "Lần uống này không còn chờ phản hồi")

    if payload.administered_at is not None:
        administered_at = aware_utc(payload.administered_at)
        # Allow a small device-clock skew, but never an invented future dose
        # or a timestamp before the scheduled occurrence being confirmed.
        if administered_at < scheduled_for or administered_at > now + timedelta(seconds=60):
            raise AppError(422, "INVALID_ADMINISTERED_TIME", "Thời điểm thực hiện phải từ giờ dự kiến đến hiện tại")

    response = DoseResponse(
        occurrence_id=occurrence.id,
        responded_by_user_id=user.id,
        response_type=payload.status,
        administered_at=(payload.administered_at or now)
        if payload.status == DoseResponseType.ADMINISTERED
        else None,
        reason=payload.reason_code,
        notes=payload.note,
    )
    db.add(response)
    occurrence.response = response
    occurrence.status = (
        DoseStatus.ADMINISTERED
        if payload.status == DoseResponseType.ADMINISTERED
        else DoseStatus.CANNOT_ADMINISTER
    )
    occurrence.next_action_at = None
    await db.execute(
        update(NotificationAttempt)
        .where(
            NotificationAttempt.occurrence_id == occurrence.id,
            NotificationAttempt.delivered.is_(False),
        )
        .values(
            delivery_attempt_count=3,
            next_attempt_at=None,
            error="Dose already responded",
        )
    )
    if context.role == GroupRole.CAREGIVER and payload.status == DoseResponseType.ADMINISTERED:
        # Save the receipt and its notification in the same transaction.
        # An idempotent repeat returns above without enqueueing another message.
        await enqueue_attempts(
            db, occurrence.id, await owner_recipients(db, context.group_id),
            NotificationKind.DOSE_CONFIRMED, 1, now,
        )
    add_audit(
        db,
        group_id=context.group_id,
        actor_user_id=user.id,
        action="DOSE_RESPONSE_RECORDED",
        entity_type="dose_occurrence",
        entity_id=occurrence.id,
        details={"status": payload.status.value, "reason_code": payload.reason_code},
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        current = await get_occurrence_for_group(occurrence_id, context.group_id, db)
        if current.response and same_response(current.response, payload, user.id):
            return occurrence_out(current, can_respond=True)
        raise AppError(409, "DOSE_ALREADY_RESPONDED", "Lần uống này đã được phản hồi") from None
    await db.refresh(response)
    # The authenticated account is already loaded; attach it explicitly after
    # refresh so serialization never triggers implicit async relationship SQL.
    response.responded_by = user
    return occurrence_out(occurrence, can_respond=True)
