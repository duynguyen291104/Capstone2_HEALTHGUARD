"""Calendar regressions with real SQLite queries and immediate async DB stubs.

No sockets, worker process, provider requests or event loop are needed here.
Existing ASGI tests cover HTTP authentication and request validation separately.
"""
import uuid
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import Base
from app.models import (
    AuditLog, CareGroup, CareGroupMember, CaregiverAssignment, DoseOccurrence,
    DoseStatus, ElderProfile, GroupRole, Medication, MedicationSchedule,
    NotificationAttempt, NotificationKind, User,
)
from app.services import scheduler, telegram


NOW = datetime(2026, 11, 27, 4, 48, tzinfo=UTC)  # Friday, 11:48 Vietnam


def complete(coroutine):
    """All awaited I/O in these unit tests is replaced by immediate stubs."""
    try:
        coroutine.send(None)
    except StopIteration as result:
        return result.value
    finally:
        coroutine.close()
    pytest.fail("An I/O stub unexpectedly yielded")


@pytest.fixture
def calendar(monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(scheduler, "datetime", FixedClock)
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False, autoflush=False) as session:
        owner = User(email="owner@calendar.example.com", full_name="Owner", password_hash="test-only")
        session.add(owner)
        session.flush()
        group = CareGroup(name="Calendar tests", created_by_user_id=owner.id)
        session.add(group)
        session.flush()
        member = CareGroupMember(group_id=group.id, user_id=owner.id, role=GroupRole.OWNER)
        elder = ElderProfile(group_id=group.id, full_name="Fictional elder")
        session.add_all([member, elder])
        session.flush()
        medicine = Medication(elder_id=elder.id, name="Fictional medicine", dose_amount=1,
                              dose_unit="vien", start_date=date(2026, 11, 27),
                              end_date=date(2026, 11, 30), created_by_user_id=owner.id)
        session.add(medicine)
        session.flush()
        schedule = MedicationSchedule(medication_id=medicine.id, time_of_day=time(11, 48), days_of_week=[5])
        session.add(schedule)
        session.commit()
        db = SimpleNamespace(bind=session.bind, **{
            name: AsyncMock(side_effect=getattr(session, name))
            for name in ("scalars", "scalar", "execute", "commit")
        })
        yield SimpleNamespace(session=session, db=db, owner=owner, group=group, elder=elder,
                              medicine=medicine, schedule=schedule, clock=FixedClock,
                              context=SimpleNamespace(group_id=group.id, role=GroupRole.OWNER))
    engine.dispose()


def test_saturday_schedule_does_not_appear_friday_and_generation_is_idempotent(calendar):
    c = calendar
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 27))) == 0
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 28))) == 1
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 28))) == 0
    occurrence = c.session.scalar(select(DoseOccurrence))
    assert occurrence.scheduled_for == datetime(2026, 11, 28, 4, 48)
    assert occurrence.status == DoseStatus.SCHEDULED
    assert c.session.scalar(select(NotificationAttempt)) is None


def test_calendar_populates_without_worker_and_keeps_caregiver_permissions(calendar, monkeypatch):
    from app.dependencies import GroupContext
    from app.routers import doses

    c = calendar
    monkeypatch.setattr(doses, "datetime", c.clock)
    c.schedule.days_of_week = [4]
    c.session.commit()
    listed = complete(doses.list_occurrences(c.context, c.owner, c.db, date(2026, 11, 27)))
    assert len(listed) == 1 and listed[0].can_respond
    assert complete(doses.list_occurrences(c.context, c.owner, c.db, date(2026, 11, 27)))[0].id == listed[0].id
    caregiver = User(email="helper@calendar.example.com", full_name="Helper", password_hash="test-only")
    c.session.add(caregiver)
    c.session.flush()
    member = CareGroupMember(group_id=c.group.id, user_id=caregiver.id, role=GroupRole.CAREGIVER)
    c.session.add(member)
    c.session.commit()
    context = GroupContext(member)
    assert complete(doses.list_occurrences(context, caregiver, c.db, date(2026, 11, 27))) == []
    assignment = CaregiverAssignment(elder_id=c.elder.id, caregiver_user_id=caregiver.id,
                                    assigned_by_user_id=c.owner.id,
                                    can_view_medications=True, can_confirm_doses=False)
    c.session.add(assignment)
    c.session.commit()
    listed = complete(doses.list_occurrences(context, caregiver, c.db, date(2026, 11, 27)))
    assert len(listed) == 1 and not listed[0].can_respond


def test_future_selected_day_is_not_limited_by_worker_horizon_or_backfilled_history(calendar):
    c = calendar
    c.medicine.start_date = date(2026, 1, 1)
    c.medicine.end_date = None
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 21))) == 0
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 12, 26))) == 1
    occurrence = c.session.scalar(select(DoseOccurrence))
    assert occurrence.scheduled_for == datetime(2026, 12, 26, 4, 48)


def test_calendar_includes_midnight_once_and_respects_schedule_timezone(calendar):
    c = calendar
    c.schedule.days_of_week = list(range(7))
    c.schedule.time_of_day = time(0, 0)
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, target_date=date(2026, 11, 28))) == 1
    assert c.session.scalar(select(DoseOccurrence)).scheduled_for == datetime(2026, 11, 27, 17)
    c.schedule.timezone = "UTC"
    c.schedule.time_of_day = time(18, 0)
    c.schedule.days_of_week = [4]  # Friday UTC is early Saturday in Vietnam.
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, target_date=date(2026, 11, 28))) == 1
    assert len(c.session.scalars(select(DoseOccurrence)).all()) == 2


def test_worker_still_generates_and_escalates_due_doses_without_calendar_visit(calendar):
    c = calendar
    c.schedule.days_of_week = [4]
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, NOW)) == 1
    assert complete(scheduler.process_due_occurrences(c.db, NOW)) == 1
    assert complete(scheduler.process_due_occurrences(c.db, NOW + timedelta(hours=1))) == 1
    occurrence = c.session.scalar(select(DoseOccurrence))
    assert occurrence.status == DoseStatus.UNCONFIRMED
    assert occurrence.next_action_at is None
    attempts = c.session.scalars(select(NotificationAttempt)).all()
    assert {attempt.kind for attempt in attempts} == {NotificationKind.REMINDER, NotificationKind.ESCALATION}


@pytest.mark.parametrize("inactive", ["schedule", "medicine", "elder"])
def test_inactive_profiles_or_schedules_do_not_generate(calendar, inactive):
    c = calendar
    getattr(c, inactive).is_active = False
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 28))) == 0


def test_calendar_respects_group_date_range_and_version_boundary(calendar):
    c = calendar
    assert complete(scheduler.ensure_occurrences(c.db, group_id=uuid.uuid4(), target_date=date(2026, 11, 28))) == 0
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 12, 5))) == 0
    c.session.add(AuditLog(group_id=c.group.id, actor_user_id=c.owner.id,
                           action="MEDICATION_SCHEDULE_UPDATED", entity_type="medication_schedule",
                           entity_id=str(c.schedule.id), details={"effective_from": "2026-11-29T00:00:00+00:00"}))
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 28))) == 0


def test_missing_telegram_configuration_preserves_retry_budget_then_sends_once(calendar, monkeypatch):
    c = calendar
    c.schedule.days_of_week = [4]
    c.session.commit()
    assert complete(scheduler.ensure_occurrences(c.db, group_id=c.group.id, target_date=date(2026, 11, 27))) == 1
    assert complete(scheduler.process_due_occurrences(c.db, NOW)) == 1
    send = AsyncMock(return_value=telegram.TelegramResult(False, error="Not configured", attempted=False))
    monkeypatch.setattr(scheduler.telegram_client, "send_message", send)
    assert complete(scheduler.dispatch_notifications(c.db, NOW)) == 1
    attempt = c.session.scalar(select(NotificationAttempt))
    assert attempt.kind == NotificationKind.REMINDER
    assert attempt.delivery_attempt_count == 0 and not attempt.delivered
    assert scheduler.as_utc(attempt.next_attempt_at) == NOW + timedelta(minutes=5)
    c.owner.telegram_chat_id = "111222333"
    c.session.commit()
    send.return_value = telegram.TelegramResult(True, message_id="fake-delivery")
    assert complete(scheduler.dispatch_notifications(c.db, NOW + timedelta(minutes=5))) == 1
    assert attempt.delivered and attempt.delivery_attempt_count == 1
    assert complete(scheduler.dispatch_notifications(c.db, NOW + timedelta(minutes=6))) == 0
    assert send.await_count == 2


def test_no_configuration_or_unlinked_user_is_not_a_provider_attempt(monkeypatch):
    settings = get_settings()
    for field in ("telegram_bot_token", "telegram_bot_username", "telegram_webhook_secret"):
        monkeypatch.setattr(settings, field, None)
    result = complete(telegram.TelegramClient().send_message(chat_id="111", text="Not sent"))
    assert not result.delivered and not result.attempted
    monkeypatch.setattr(settings, "telegram_bot_token", "FAKE-TEST-TOKEN")
    result = complete(telegram.TelegramClient().send_message(chat_id=None, text="Not sent"))
    assert not result.delivered and not result.attempted


def test_telegram_status_never_exposes_tokens(calendar, monkeypatch):
    from app.routers import auth

    settings = get_settings()
    for field in ("telegram_bot_token", "telegram_bot_username", "telegram_webhook_secret"):
        monkeypatch.setattr(settings, field, None)
    out = auth.user_out(calendar.owner)
    assert not out.telegram_delivery_configured and not out.telegram_link_configured
    monkeypatch.setattr(settings, "telegram_bot_token", "FAKE-TEST-TOKEN")
    out = auth.user_out(calendar.owner)
    assert out.telegram_delivery_configured and not out.telegram_link_configured
    assert "FAKE-TEST-TOKEN" not in out.model_dump_json()


def test_bare_start_explains_linking_and_only_a_valid_code_binds_the_account(calendar, monkeypatch):
    from app.models import TelegramLinkCode
    from app.routers import integrations
    from app.security import hash_invitation_token
    from app.services import telegram_link

    c = calendar
    monkeypatch.setattr(telegram_link, "datetime", c.clock)
    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "fake-webhook-secret")
    send = AsyncMock(return_value=telegram.TelegramResult(True))
    monkeypatch.setattr(integrations.telegram_client, "send_message", send)
    update = {"message": {"text": "/start", "chat": {"type": "private", "id": 12345}, "from": {"id": 12345}}}
    result = complete(integrations.telegram_webhook(update, c.db, "fake-webhook-secret"))
    assert result.message == "link code required" and c.owner.telegram_chat_id is None
    assert "Kết nối thông báo" in send.await_args.kwargs["text"]
    raw_code = "fictional-link-code-for-calendar-test"
    code = TelegramLinkCode(user_id=c.owner.id, code_hash=hash_invitation_token(raw_code), expires_at=NOW + timedelta(minutes=15))
    c.session.add(code)
    c.session.commit()
    update["message"]["text"] = f"/start {raw_code}"
    assert complete(integrations.telegram_webhook(update, c.db, "fake-webhook-secret")).message == "linked"
    assert c.owner.telegram_chat_id == "12345" and code.used_at is not None
    assert f"Đã liên kết Telegram với tài khoản HealthGuard: {c.owner.full_name}." in send.await_args.kwargs["text"]
    update["message"]["text"] = "/start"
    assert complete(integrations.telegram_webhook(update, c.db, "fake-webhook-secret")).message == "already linked"
    assert c.owner.telegram_chat_id == "12345" and send.await_count == 3


@pytest.mark.parametrize("chat_type,sender", [("group", 12345), ("private", 99999)])
def test_bare_start_rejects_group_chats_and_mismatched_senders(calendar, monkeypatch, chat_type, sender):
    from app.routers import integrations

    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "fake-webhook-secret")
    send = AsyncMock()
    monkeypatch.setattr(integrations.telegram_client, "send_message", send)
    update = {"message": {"text": "/start", "chat": {"type": chat_type, "id": 12345}, "from": {"id": sender}}}
    result = complete(integrations.telegram_webhook(update, calendar.db, "fake-webhook-secret"))
    assert result.message == "ignored"
    send.assert_not_awaited()
    assert calendar.owner.telegram_chat_id is None
