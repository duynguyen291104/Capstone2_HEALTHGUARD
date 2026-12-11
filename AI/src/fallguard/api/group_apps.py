"""Isolated AI applications, stores and artifacts for verified HealthGuard care groups."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import threading
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool

from fallguard.db import SQLiteEventStore, SqlStore
from fallguard.notifications.telegram import parse_callback_data


class GroupApplications:
    def __init__(self, runtime: Path, legacy: SqlStore, factory: Any) -> None:
        self.runtime = runtime / "groups"
        self.legacy = legacy
        self.factory = factory
        self.apps: dict[str, Any] = {}
        self.contexts: dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._apps_lock = threading.RLock()
        self.namespace = "local"
        if legacy.dialect == "postgresql":
            from sqlalchemy import text

            with legacy.engine.connect() as connection:
                self.namespace = str(connection.execute(text("SELECT current_schema()")).scalar_one())

    async def get(self, group_id: str):
        async with self._lock:
            if group_id in self.apps:
                return self.apps[group_id]
            digest = hashlib.sha256((self.namespace + ":" + group_id).encode()).hexdigest()[:32]
            directory = self.runtime / digest
            directory.mkdir(parents=True, exist_ok=True)
            store = await run_in_threadpool(self._open_store, directory, digest)
            manifest = directory / "group.json"
            if not manifest.exists():
                await run_in_threadpool(self._import_attributed_legacy, group_id, directory, store)
            app = self.factory(group_id, directory, store)
            context = app.router.lifespan_context(app)
            try:
                await context.__aenter__()
            except BaseException:
                store.close()
                raise
            with self._apps_lock:
                self.apps[group_id] = app
                self.contexts[group_id] = context
            pending = manifest.with_suffix(".tmp")
            pending.write_text(json.dumps({"group_id": group_id}), encoding="utf-8")
            pending.replace(manifest)
            return app

    def _open_store(self, directory: Path, digest: str) -> SqlStore:
        if self.legacy.dialect == "postgresql":
            from sqlalchemy import text

            schema = f"fg_group_{digest}"
            with self.legacy.engine.begin() as connection:
                connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            # Schema names come exclusively from the digest, never from user SQL/text.
            return SqlStore(self.legacy.url, connect_args={"options": f"-csearch_path={schema}"})
        return SQLiteEventStore(directory / "fallguard.db")

    def _import_attributed_legacy(self, group_id: str, directory: Path, store: SqlStore) -> None:
        # Only authenticated callers recorded with a group prefix establish ownership.
        # Unattributed legacy rows/files stay in the original store and are never exposed.
        calls = self.legacy.list_calls(limit=100_000)
        owners: dict[str, set[str]] = {}
        for call in calls:
            caller = str(call.get("caller") or "")
            if ":" in caller:
                owners.setdefault(call["event_id"], set()).add(caller.split(":", 1)[0])
        owned = {event_id for event_id, groups in owners.items() if groups == {group_id}}
        for event_id in owned:
            event = self.legacy.get_event(event_id)
            if not event:
                continue
            # Old snapshot paths are relative to the old artifact directory.
            # Do not serve a path until it has been safely copied into this group's directory.
            metadata = dict(event.get("metadata") or {})
            metadata["snapshot_path"] = None
            snapshot = (event.get("metadata") or {}).get("snapshot_path")
            if snapshot:
                relative = str(snapshot).removeprefix("/artifacts/")
                root_results = (self.runtime.parent / "results").resolve()
                source = (root_results / relative).resolve()
                if source.is_relative_to(root_results) and source.is_file():
                    target = directory / "results" / source.relative_to(root_results)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    metadata["snapshot_path"] = "/artifacts/" + source.relative_to(root_results).as_posix()
            store.upsert_event({**event, "metadata": metadata})
            feedback = event.get("feedback")
            if feedback:
                store.add_feedback(event_id, label=feedback["label"],
                                   notes=feedback.get("notes"), reviewer=feedback.get("reviewer"))
            acknowledgement = event.get("acknowledgement")
            if acknowledgement:
                store.acknowledge(event_id, status=acknowledgement["status"],
                                  by=acknowledgement.get("by"))
            # Preserve review timestamps so response-time charts remain accurate.
            from datetime import datetime

            from sqlalchemy import update

            from fallguard.db import schema as tables

            with store.engine.begin() as connection:
                if acknowledgement and acknowledgement.get("at"):
                    connection.execute(update(tables.event_acknowledgements).where(
                        tables.event_acknowledgements.c.event_id == event_id
                    ).values(acknowledged_at=datetime.fromisoformat(acknowledgement["at"])))
                if feedback and feedback.get("created_at"):
                    connection.execute(update(tables.event_feedback).where(
                        tables.event_feedback.c.event_id == event_id
                    ).values(created_at=datetime.fromisoformat(feedback["created_at"])))
            if event.get("escalation_level"):
                store.set_escalation_level(event_id, event["escalation_level"])
            samples = self.legacy.get_samples(event_id)
            if samples:
                store.record_samples(event_id, samples)
        for call in calls:
            if call["event_id"] in owned and str(call.get("caller") or "").startswith(group_id + ":"):
                store.upsert_call(call)
        results = self.runtime.parent / "results"
        destination = directory / "results"
        destination.mkdir(exist_ok=True)
        for path in results.glob("*-events.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                ids = {event["event_id"] for event in data.get("events", []) if event.get("event_id")}
            except (ValueError, OSError, KeyError, TypeError):
                continue
            if ids and ids <= owned:
                shutil.copy2(path, destination / path.name)
                video = path.with_name(path.name.replace("-events.json", "-annotated.mp4"))
                if video.is_file():
                    shutil.copy2(video, destination / video.name)

    async def restore(self) -> None:
        for manifest in self.runtime.glob("*/group.json"):
            group_id = json.loads(manifest.read_text(encoding="utf-8"))["group_id"]
            await self.get(group_id)

    def handle_telegram_update(self, update) -> bool:
        callback = update.get("callback_query") or {}
        parsed = parse_callback_data(str(callback.get("data") or ""))
        if parsed is None:
            return False
        _, event_id = parsed
        with self._apps_lock:
            apps = list(self.apps.values())
        for app in apps:
            if app.state.event_store.get_event(event_id) is not None:
                return app.state.alerts.handle_telegram_update(update)
        return False

    async def close(self) -> None:
        for group_id, context in reversed(list(self.contexts.items())):
            await context.__aexit__(None, None, None)
            app = self.apps[group_id]
            app.state.call_notify_executor.shutdown(wait=True)
            app.state.event_store.close()
        self.contexts.clear()
        self.apps.clear()
