import asyncio
import json

import pytest
from sqlalchemy import text

from fallguard.api.group_apps import GroupApplications
from fallguard.api.main import create_app
from fallguard.api.webhook import WebhookNotifier
from fallguard.config import AppConfig
from fallguard.inference import DummyClassifier
from fallguard.inference.pose import NullPoseEstimator
from fallguard.notifications import TelegramNotifier


@pytest.mark.parametrize("backend", ["sqlite-memory", "postgres"])
def test_group_storage_isolates_and_restores_without_claiming_unowned_legacy_data(
    backend, make_store, tmp_path,
):
    legacy = make_store(backend)
    for event_id in ["OWN", "FOREIGN", "UNATTRIBUTED"]:
        legacy.upsert_event({"event_id": event_id, "state": "CONFIRMED_FALL", "risk_level": "HIGH"})
    legacy.upsert_call({"call_id": "old-a", "event_id": "OWN", "caller": "a:owner", "status": "ENDED"})
    legacy.upsert_call({"call_id": "old-b", "event_id": "FOREIGN", "caller": "b:owner", "status": "ENDED"})
    legacy.acknowledge("OWN", status="acknowledged", by="owner")
    original_ack = legacy.get_event("OWN")["acknowledgement"]["at"]
    results = tmp_path / "results"
    results.mkdir()
    (results / "old-events.json").write_text(json.dumps({"events": [{"event_id": "OWN"}]}))
    (results / "old-annotated.mp4").write_bytes(b"private video")

    def factory(group_id, directory, store):
        return create_app(AppConfig(), classifier=DummyClassifier(), pose_estimator=NullPoseEstimator(),
                          store=store, telegram=TelegramNotifier(None, None, enabled=False),
                          webhook=WebhookNotifier(None), runtime_dir=directory, environ={})

    async def exercise():
        groups = GroupApplications(tmp_path, legacy, factory)
        schemas = set()
        try:
            a = await groups.get("a")
            b = await groups.get("b")
            fresh = await groups.get("new")
            assert a.state.event_store.count_events() == 1
            assert b.state.event_store.get_event("OWN") is None
            assert fresh.state.event_store.count_events() == 0
            assert a.state.event_store.get_event("OWN")["acknowledgement"]["at"] == original_ack
            assert (a.state.runtime_dir / "results" / "old-annotated.mp4").is_file()
            assert not (b.state.runtime_dir / "results" / "old-annotated.mp4").exists()
            a.state.event_store.upsert_event({"event_id": "NEW-A"})
            if backend == "postgres":
                for app in groups.apps.values():
                    with app.state.event_store.engine.connect() as connection:
                        schemas.add(connection.execute(text("SELECT current_schema()")).scalar_one())
            await groups.close()
            await groups.restore()
            assert groups.apps["a"].state.event_store.get_event("NEW-A") is not None
            assert groups.apps["b"].state.event_store.get_event("NEW-A") is None
            assert legacy.count_events() == 3
            assert legacy.get_event("UNATTRIBUTED") is not None
        finally:
            await groups.close()
            for schema in schemas:
                assert schema.startswith("fg_group_") and schema.replace("_", "").isalnum()
                with legacy.engine.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

    asyncio.run(exercise())
