"""Care management runs independently of the removed monitoring integration."""

import pytest

from app import worker
from app.routers.integrations import process_telegram_update


@pytest.mark.parametrize("path", [
    "/api/v1/fallguard-link",
    "/api/v1/elders/00000000-0000-0000-0000-000000000001/fallguard-link",
    "/api/v1/integrations/fallguard/context",
    "/api/v1/integrations/fallguard/notify",
])
async def test_removed_integration_endpoints_are_unavailable(client, path):
    assert (await client.post(path, json={})).status_code == 404


@pytest.mark.parametrize("data", ["ack:OLD-EVENT", "false:OLD-EVENT", "unrelated-action"])
async def test_unrelated_bot_callbacks_are_ignored_without_forwarding(data):
    update = {"callback_query": {
        "id": "old-callback", "data": data, "from": {"id": 12345},
        "message": {"chat": {"id": 12345, "type": "private"}},
    }}
    # No database/session or external service is needed to ignore these updates.
    assert (await process_telegram_update(update, None)).message == "ignored"


async def test_worker_cycle_only_generates_processes_and_dispatches_medication_doses(db_factory, monkeypatch):
    calls = []

    def stage(name):
        async def run(db):
            calls.append(name)
            return 0
        return run

    monkeypatch.setattr(worker, "SessionFactory", db_factory)
    for name in ("ensure_occurrences", "process_due_occurrences", "dispatch_notifications"):
        monkeypatch.setattr(worker, name, stage(name))
    await worker.run_cycle()
    assert calls == ["ensure_occurrences", "process_due_occurrences", "dispatch_notifications"]
