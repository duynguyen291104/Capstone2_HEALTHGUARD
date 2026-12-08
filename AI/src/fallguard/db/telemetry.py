"""Turn pipeline output into ``event_samples`` rows (telemetry around a fall)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

# Keep this much stream time before a confirmed fall and after it.
BEFORE_MS = 30_000
AFTER_MS = 60_000


def sample_from_status(status: Mapping[str, Any]) -> dict[str, Any] | None:
    """A live status message (only frames that produced a new prediction count)."""

    if not status.get("fresh", True) or status.get("smoothed_fall_probability") is None:
        return None
    return {
        "t_ms": int(status["timestamp_ms"]),
        "sampled_at": datetime.now(UTC).isoformat(),
        "fall_probability": status.get("fall_probability"),
        "smoothed_probability": status.get("smoothed_fall_probability"),
        "posture": status.get("posture"),
        "activity": status.get("activity"),
        "activity_probability": status.get("activity_probability"),
        "pose_motion": status.get("pose_motion"),
        "risk_score": status.get("risk_score"),
        "state": status.get("state"),
        "pose_quality": status.get("pose_quality"),
    }


def sample_from_timeline_point(point: Mapping[str, Any]) -> dict[str, Any] | None:
    """One entry of a video analysis timeline (``prediction`` + ``event`` dicts)."""

    prediction = point.get("prediction") or {}
    event = point.get("event") or {}
    meta = event.get("metadata") or {}
    if "timestamp_ms" not in point or not prediction:
        return None
    return {
        "t_ms": int(point["timestamp_ms"]),
        "sampled_at": None,
        "fall_probability": prediction.get("fall_probability"),
        "smoothed_probability": meta.get("smoothed_fall_probability"),
        "posture": prediction.get("posture"),
        "activity": prediction.get("activity") or meta.get("activity"),
        "activity_probability": meta.get("activity_probability"),
        "pose_motion": meta.get("pose_motion"),
        "risk_score": meta.get("risk_score"),
        "state": event.get("state"),
        "pose_quality": meta.get("pose_quality"),
    }


def window_around(
    samples: Sequence[Mapping[str, Any]],
    confirmed_ms: int,
    *,
    before_ms: int = BEFORE_MS,
    after_ms: int = AFTER_MS,
) -> list[dict[str, Any]]:
    return [
        dict(sample)
        for sample in samples
        if confirmed_ms - before_ms <= int(sample["t_ms"]) <= confirmed_ms + after_ms
    ]
