from datetime import UTC, datetime, timedelta
import uuid

from sqlalchemy import select

from app import worker
from app.models import FallGuardDelivery, User
from app.services import fallguard
from app.services.telegram import TelegramResult
from test_medication_regressions import setup_schedule
from test_shared_telegram import link_for, queue


async def test_unlinked_owner_does_not_exhaust_fall_delivery_budget(
    client, db_factory, monkeypatch
):
    monkeypatch.setattr(
        fallguard.get_settings(),
        "fallguard_service_key",
        "isolated-healthguard-service-key-for-tests-only",
    )
    headers, schedule, owner_id = await setup_schedule(client)
    token = await link_for(client, schedule["elder_id"], headers)
    assert (await queue(client, token)).status_code == 200
    deliveries = []

    async def send(**kwargs):
        if not kwargs["chat_id"]:
            return TelegramResult(False, error="Recipient has not linked Telegram", attempted=False)
        deliveries.append(kwargs)
        return TelegramResult(True, "fake-delivery")

    monkeypatch.setattr(fallguard.telegram_client, "send_message", send)
    now = datetime.now(UTC) + timedelta(seconds=1)
    async with db_factory() as db:
        for step in range(4):
            await fallguard.dispatch_fallguard_notifications(db, now + timedelta(seconds=31 * step))
        row = await db.scalar(select(FallGuardDelivery))
        assert row.attempts == 0 and row.delivered is False and deliveries == []
        (await db.get(User, uuid.UUID(owner_id))).telegram_chat_id = "12345"
        await db.commit()
        await fallguard.dispatch_fallguard_notifications(db, now + timedelta(minutes=3))
        assert row.delivered and row.attempts == 1
    assert len(deliveries) == 1 and deliveries[0]["chat_id"] == "12345"


async def test_fall_dispatch_error_cannot_prevent_medication_processing(
    db_factory, monkeypatch
):
    processed = []

    async def broken_falls(db):
        raise RuntimeError("Fictional fall-only failure")

    async def medications(db):
        processed.append(True)
        return 0

    monkeypatch.setattr(worker, "SessionFactory", db_factory)
    monkeypatch.setattr(worker, "dispatch_fallguard_notifications", broken_falls)
    for name in ("ensure_occurrences", "process_due_occurrences", "dispatch_notifications"):
        monkeypatch.setattr(worker, name, medications)
    await worker.run_cycle()
    assert processed == [True, True, True]
