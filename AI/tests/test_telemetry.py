"""Telemetry around a fall: always-on pose motion, live capture and the answers built from it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_live import Harness, ScriptedClassifier, make_config

from fallguard.analysis import insights
from fallguard.chat import ChatEngine
from fallguard.config import EventDetectionConfig
from fallguard.db.telemetry import (
    AFTER_MS,
    BEFORE_MS,
    sample_from_status,
    sample_from_timeline_point,
    window_around,
)
from fallguard.domain import PoseFrame, PostureLabel, Prediction
from fallguard.inference import FallStateMachine


def pose(timestamp_ms: int, shift: float = 0.0, *, valid: bool = True) -> PoseFrame:
    landmarks = np.zeros((33, 4), dtype=np.float32)
    landmarks[:, 0] = np.linspace(0.3, 0.7, 33) + shift
    landmarks[:, 1] = np.linspace(0.2, 0.8, 33)
    landmarks[:, 3] = 1.0
    return PoseFrame(timestamp_ms // 250, timestamp_ms, landmarks, np.full(33, valid, dtype=bool))


def upright(timestamp_ms: int, probability: float = 0.01) -> Prediction:
    return Prediction(PostureLabel.UPRIGHT, (0.95, 0.03, 0.02), probability, timestamp_ms, "t")


# --------------------------------------------------------- state machine: pose_motion


def test_pose_motion_is_measured_even_when_nothing_is_wrong() -> None:
    machine = FallStateMachine(EventDetectionConfig())
    first = machine.update(upright(0), pose(0))
    assert first.metadata["pose_motion"] is None  # nothing to compare with yet
    moving = machine.update(upright(250), pose(250, shift=0.04))
    assert moving.state.value == "NORMAL" and moving.metadata["motion"] is None  # old metric unchanged
    assert moving.metadata["pose_motion"] == pytest.approx(0.04, abs=1e-4)
    still = machine.update(upright(500), pose(500, shift=0.04))
    assert still.metadata["pose_motion"] == pytest.approx(0.0, abs=1e-6)


def test_pose_motion_is_unknown_without_a_usable_pose_or_after_a_gap() -> None:
    machine = FallStateMachine(EventDetectionConfig(), max_pose_gap_seconds=1.0)
    machine.update(upright(0), pose(0))
    assert machine.update(upright(250), None).metadata["pose_motion"] is None
    assert machine.update(upright(500), pose(500, valid=False)).metadata["pose_motion"] is None
    machine.update(upright(750), pose(750, shift=0.01))
    assert machine.update(upright(5000), pose(5000, shift=0.2)).metadata["pose_motion"] is None  # 4 s gap


# --------------------------------------------------------------- sample builders


def test_sample_builders_skip_frames_without_a_fresh_prediction() -> None:
    status = {"type": "status", "timestamp_ms": 1000, "fresh": True, "smoothed_fall_probability": 0.4,
              "fall_probability": 0.5, "posture": "UPRIGHT", "activity": "WALKING", "activity_probability": 0.9,
              "pose_motion": 0.03, "risk_score": 12.0, "state": "NORMAL", "pose_quality": 1.0}
    sample = sample_from_status(status)
    assert sample is not None and sample["t_ms"] == 1000 and sample["pose_motion"] == 0.03
    assert sample_from_status({**status, "fresh": False}) is None  # a carried-over frame is not a new sample
    assert sample_from_status({"timestamp_ms": 5, "fresh": True}) is None  # warming up


def test_timeline_points_become_samples_and_windows_are_cut_around_the_fall() -> None:
    point = {"timestamp_ms": 2000, "prediction": {"fall_probability": 0.9, "posture": "LYING", "activity": "FALLING"},
             "event": {"state": "VERIFYING", "metadata": {"smoothed_fall_probability": 0.8, "pose_motion": 0.2,
                                                          "risk_score": 55.0, "pose_quality": 0.9,
                                                          "activity_probability": 0.95}}}
    sample = sample_from_timeline_point(point)
    assert sample is not None
    assert (sample["t_ms"], sample["state"], sample["pose_motion"], sample["activity"]) == (2000, "VERIFYING", 0.2, "FALLING")
    assert sample_from_timeline_point({"timestamp_ms": 1}) is None
    rows = [{"t_ms": t} for t in range(0, 200_000, 10_000)]
    kept = [r["t_ms"] for r in window_around(rows, 100_000)]
    assert kept[0] == 100_000 - BEFORE_MS and kept[-1] == 100_000 + AFTER_MS


# ------------------------------------------------- live capture end to end (SQLite)


@pytest.fixture
def harness(tmp_path: Path) -> Any:
    items: list[Harness] = []

    def build(**kwargs: Any) -> Harness:
        item = Harness(tmp_path, **kwargs)
        items.append(item)
        return item

    yield build
    for item in items:
        item.close()


def test_a_live_session_stores_the_samples_around_the_fall(harness: Any) -> None:
    h = harness(classifier=ScriptedClassifier(), config=make_config())
    h.run_to_end()
    event = h.store.list_events()[0]
    samples = h.store.get_samples(event["event_id"])

    assert len(samples) > 15
    states = [s["state"] for s in samples]
    assert states[0] == "NORMAL" and "CONFIRMED_FALL" in states  # before and after the confirmation
    assert [s["t_ms"] for s in samples] == sorted({s["t_ms"] for s in samples})  # ordered, no duplicates
    assert all(s["posture"] for s in samples) and all(s["risk_score"] is not None for s in samples)
    assert sum(s["pose_motion"] is not None for s in samples) >= len(samples) - 2

    timeline = insights.event_timeline(h.store, event["event_id"])
    assert timeline is not None and timeline["movement"]["has_data"] is True
    assert timeline["movement"]["level"] == "still"  # the fake pose never moves
    reply = ChatEngine(h.store).answer("Was the person moving before the fall?", event_id=event["event_id"])
    assert reply.data["has_data"] is True and "almost still" in reply.text


def test_samples_stop_being_recorded_long_after_the_event(harness: Any) -> None:
    h = harness(classifier=ScriptedClassifier(), config=make_config())
    h.run_to_end()
    event_id = h.store.list_events()[0]["event_id"]
    last = h.store.get_samples(event_id)[-1]["t_ms"]
    confirmed = h.store.get_event(event_id)["metadata"]["confirmed_at_ms"]  # type: ignore[index]
    assert last <= confirmed + AFTER_MS  # never more than the configured follow-up window


def test_no_telemetry_is_reported_as_unknown_not_invented(harness: Any) -> None:
    h = harness()
    h.store.upsert_event({"event_id": "OLD-1", "state": "CONFIRMED_FALL", "risk_level": "HIGH",
                          "timestamp_ms": 5000, "metadata": {"confirmed_at_ms": 5000}})
    movement = insights.event_timeline(h.store, "OLD-1")["movement"]  # type: ignore[index]
    assert movement == {"has_data": False, "reason": "no_telemetry"}
    reply = ChatEngine(h.store).answer("Was the person moving before the fall?", event_id="OLD-1")
    assert reply.data == {"has_data": False} and "I cannot tell" in reply.text
