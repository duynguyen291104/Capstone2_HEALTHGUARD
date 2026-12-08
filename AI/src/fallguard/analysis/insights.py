"""Read-only analytics over the event database: charts, event timelines and explanations.

Everything here is a parameterised read through :class:`fallguard.db.SqlStore`; nothing builds SQL
from user text. The dashboard charts and the "Ask FallGuard" chatbot share these functions, so the
numbers a chart shows and the numbers the chatbot quotes always agree.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from statistics import mean, median
from typing import Any

from fallguard.db.store import SqlStore

# The state machine calls a person "inactive" when the median landmark moves less than this per
# prediction step (about 0.25 s). The movement analysis reuses the same line.
STILL_THRESHOLD = 0.012
ACTIVE_THRESHOLD = 0.03
PRE_FALL_WINDOW_MS = 10_000
RESPONSE_BUCKETS = (
    ("<1m", 0, 60),
    ("1-5m", 60, 300),
    ("5-15m", 300, 900),
    (">15m", 900, float("inf")),
)


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _bucket_start(moment: datetime, bucket: str) -> datetime:
    moment = moment.astimezone()
    if bucket == "day":
        return moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return moment.replace(minute=0, second=0, microsecond=0)


def overview(
    store: SqlStore,
    *,
    since: datetime,
    until: datetime | None = None,
    bucket: str = "hour",
) -> dict[str, Any]:
    """Everything the analytics page and the chatbot summary need for one time window."""

    until = until or datetime.now(UTC)
    events = store.query_events(since=since, until=until, order="oldest")
    acked = [e for e in events if e["acknowledgement"]]
    open_events = [e for e in events if not e["acknowledgement"] and e["state"] == "CONFIRMED_FALL"]

    responses: list[float] = []
    for event in acked:
        if event["acknowledgement"]["status"] == "recovered":
            continue  # the person stood up on their own; nobody "responded"
        created, handled = _parse(event["created_at"]), _parse(event["acknowledgement"]["at"])
        if created and handled:
            responses.append(max(0.0, (handled - created).total_seconds()))

    step = timedelta(days=1) if bucket == "day" else timedelta(hours=1)
    cursor = _bucket_start(since, bucket)
    last = _bucket_start(until, bucket)
    series: dict[datetime, Counter[str]] = {}
    while cursor <= last:
        series[cursor] = Counter()
        cursor += step
    for event in events:
        key = _bucket_start(_parse(event["created_at"]) or since, bucket)
        series.setdefault(key, Counter())[event["risk_level"]] += 1

    verdicts = Counter(e["feedback"]["label"] for e in events if e["feedback"])
    risk = Counter(e["risk_level"] for e in events)
    histogram = Counter()
    for seconds in responses:
        for label, low, high in RESPONSE_BUCKETS:
            if low <= seconds < high:
                histogram[label] += 1
                break
    scored = sorted((e for e in events if e["risk_score"] is not None), key=lambda e: -e["risk_score"])
    calls = Counter(c["status"] for c in store.list_calls(limit=500, since=since))
    busiest = max(series.items(), key=lambda item: sum(item[1].values()), default=None)

    return {
        "window": {
            "since": since.isoformat(),
            "until": until.isoformat(),
            "bucket": bucket,
            "hours": round((until - since).total_seconds() / 3600, 1),
        },
        "kpis": {
            "total": len(events),
            "high_risk": risk.get("HIGH", 0),
            "unacknowledged": len(open_events),
            "acknowledged": len(acked),
            "false_alarms": verdicts.get("false_alarm", 0),
            "true_falls": verdicts.get("true_fall", 0),
            "recovered": sum(1 for e in events if e["state"] == "RECOVERED" or e["self_recovery"]),
            "avg_response_seconds": round(mean(responses), 1) if responses else None,
            "median_response_seconds": round(median(responses), 1) if responses else None,
            "avg_risk_score": round(mean(e["risk_score"] for e in scored), 1) if scored else None,
        },
        "series": [
            {
                "start": start.isoformat(),
                "label": start.strftime("%d/%m" if bucket == "day" else "%H:%M"),
                "total": sum(counts.values()),
                "HIGH": counts.get("HIGH", 0),
                "MEDIUM": counts.get("MEDIUM", 0),
                "LOW": counts.get("LOW", 0),
            }
            for start, counts in sorted(series.items())
        ],
        "risk_distribution": {level: risk.get(level, 0) for level in ("HIGH", "MEDIUM", "LOW")},
        "response_histogram": [
            {"label": label, "count": histogram.get(label, 0)} for label, _, _ in RESPONSE_BUCKETS
        ]
        + [{"label": "unanswered", "count": len(open_events)}],
        "verdicts": {key: verdicts.get(key, 0) for key in ("true_fall", "false_alarm", "uncertain")},
        "calls": dict(calls),
        "top_events": [
            {"event_id": e["event_id"], "risk_score": e["risk_score"], "risk_level": e["risk_level"],
             "created_at": e["created_at"], "camera_id": e["camera_id"]}
            for e in scored[:8]
        ],
        "busiest_bucket": (
            {"label": busiest[0].strftime("%d/%m" if bucket == "day" else "%H:%M"),
             "count": sum(busiest[1].values())}
            if busiest and sum(busiest[1].values()) else None
        ),
        "unacknowledged_events": [e["event_id"] for e in open_events[-10:]],
    }


# ----------------------------------------------------------------------- movement


def movement_before_fall(
    samples: list[dict[str, Any]],
    confirmed_ms: int,
    *,
    window_ms: int = PRE_FALL_WINDOW_MS,
) -> dict[str, Any]:
    """Was the person moving in the seconds before the fall began?

    The fall "begins" at the first sample of the unbroken run of non-NORMAL states that ends at the
    confirmation. The analysed window is the ``window_ms`` before that moment.
    """

    ordered = sorted((s for s in samples if s.get("t_ms") is not None), key=lambda s: s["t_ms"])
    if not ordered:
        return {"has_data": False, "reason": "no_telemetry"}
    onset = confirmed_ms
    for sample in reversed([s for s in ordered if s["t_ms"] <= confirmed_ms]):
        if sample.get("state") == "NORMAL":
            break
        onset = sample["t_ms"]
    window = [s for s in ordered if onset - window_ms <= s["t_ms"] < onset]
    motions = [float(s["pose_motion"]) for s in window if s.get("pose_motion") is not None]
    if len(motions) < 3:
        return {
            "has_data": False,
            "reason": "too_few_motion_samples",
            "onset_ms": onset,
            "samples_in_window": len(window),
        }
    average = mean(motions)
    level = "still" if average < STILL_THRESHOLD else "active" if average >= ACTIVE_THRESHOLD else "light"
    activities = Counter(s["activity"] for s in window if s.get("activity"))
    postures = Counter(s["posture"] for s in window if s.get("posture"))
    return {
        "has_data": True,
        "onset_ms": onset,
        "window_ms": window_ms,
        "samples": len(motions),
        "mean_motion": round(average, 4),
        "max_motion": round(max(motions), 4),
        "moving_fraction": round(sum(1 for m in motions if m >= STILL_THRESHOLD) / len(motions), 2),
        "level": level,
        "still_threshold": STILL_THRESHOLD,
        "active_threshold": ACTIVE_THRESHOLD,
        "dominant_activity": activities.most_common(1)[0][0] if activities else None,
        "dominant_posture": postures.most_common(1)[0][0] if postures else None,
        "series": [
            {"t_ms": s["t_ms"], "rel_s": round((s["t_ms"] - onset) / 1000, 2), "motion": s["pose_motion"]}
            for s in window
            if s.get("pose_motion") is not None
        ],
    }


def explain_event(event: dict[str, Any]) -> dict[str, Any]:
    """Why an alert was raised, from what the pipeline stored with it."""

    meta = event.get("metadata") or {}
    return {
        "explanation": list(meta.get("explanation") or []),
        "factors": list(meta.get("risk_factors") or []),
        "evidence": list(event.get("evidence") or []),
        "risk_score": event.get("risk_score"),
        "risk_band": meta.get("risk_band"),
        "fall_probability": event.get("fall_probability"),
        "peak_probability": meta.get("peak_fall_probability"),
        "posture": meta.get("posture"),
        "activity": meta.get("activity"),
        "activity_context": meta.get("activity_context"),
        "inactive_seconds": event.get("inactive_seconds"),
        "lying_seconds": meta.get("lying_seconds"),
        "pose_quality": meta.get("pose_quality"),
    }


def event_timeline(store: SqlStore, event_id: str) -> dict[str, Any] | None:
    event = store.get_event(event_id)
    if event is None:
        return None
    samples = store.get_samples(event_id)
    confirmed = (event.get("metadata") or {}).get("confirmed_at_ms")
    confirmed_ms = int(confirmed) if confirmed is not None else int(event["timestamp_ms"])
    return {
        "event": event,
        "explain": explain_event(event),
        "samples": samples,
        "confirmed_ms": confirmed_ms,
        "movement": movement_before_fall(samples, confirmed_ms),
        "calls": store.list_calls(event_id=event_id, limit=20),
    }
