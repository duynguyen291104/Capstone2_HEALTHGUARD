r"""Fill a FallGuard database with realistic DEMO data so the dashboard, charts and chatbot have something to show.

Deterministic (same seed -> same data). Events are marked ``FALL-DEMO-...`` / source ``demo-seed`` so they are
easy to spot and to delete. It refuses to run without an explicit --url so it can never touch your real database
by accident.

    .venv\Scripts\python scripts\seed_demo_data.py --url postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard
    .venv\Scripts\python scripts\seed_demo_data.py --url sqlite+pysqlite:///runtime/demo.db --events 30
    .venv\Scripts\python scripts\seed_demo_data.py --url <url> --clear      (delete previous demo rows first)
"""

from __future__ import annotations

import argparse
import math
import random
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from fallguard.db import SqlStore
from fallguard.db import schema as t

CAMERAS = [("CAM-LIVING", "Living room"), ("CAM-BEDROOM", "Bedroom"), ("CAM-KITCHEN", "Kitchen")]
PERSONS = [("P-GRANDMA", "Grandma"), ("P-GRANDPA", "Grandpa")]
SCENARIOS = {  # (pre-fall motion, activity before, share)
    "walking": (0.050, "WALKING", 0.40),
    "standing": (0.022, "STANDING", 0.25),
    "sitting": (0.006, "SITTING", 0.25),
    "bending": (0.034, "BENDING", 0.10),
}


def samples_for(rng: random.Random, scenario: str, risk: float, confirmed_ms: int, start: datetime) -> list[dict]:
    base, activity, _ = SCENARIOS[scenario]
    onset = confirmed_ms - 1500
    rows = []
    for t_ms in range(confirmed_ms - 30_000, confirmed_ms + 25_000, 250):
        if t_ms < onset:
            state, posture, act, motion = "NORMAL", "UPRIGHT", activity, max(0.0, rng.gauss(base, base * 0.35))
            prob = abs(rng.gauss(0.03, 0.02))
        elif t_ms < onset + 500:
            state, posture, act, motion, prob = "POSSIBLE_FALL", "TRANSITION", "FALLING", rng.uniform(0.15, 0.35), 0.78
        elif t_ms < confirmed_ms:
            state, posture, act, motion, prob = "VERIFYING", "LYING", "FALLING", rng.uniform(0.05, 0.2), 0.92
        else:
            state, posture, act, motion, prob = "CONFIRMED_FALL", "LYING", "LYING_STILL", abs(rng.gauss(0.004, 0.002)), 0.97
        progress = min(1.0, max(0.0, (t_ms - onset) / 2500))
        rows.append(
            {
                "t_ms": t_ms,
                "sampled_at": (start + timedelta(milliseconds=t_ms - confirmed_ms)).isoformat(),
                "fall_probability": min(1.0, prob + rng.uniform(-0.02, 0.02)),
                "smoothed_probability": min(1.0, prob),
                "posture": posture,
                "activity": act,
                "activity_probability": rng.uniform(0.7, 0.99),
                "pose_motion": round(motion, 5),
                "risk_score": round(risk * progress * 0.9 if t_ms >= onset else prob * 20, 1),
                "state": state,
                "pose_quality": round(rng.uniform(0.85, 1.0), 2),
            }
        )
    return rows


def explanation(risk: float, activity: str) -> tuple[list[str], list[dict]]:
    band = "cao" if risk >= 65 else "trung bình" if risk >= 35 else "thấp"
    factors = [
        {"key": "fall_probability", "label": "Xác suất ngã đỉnh", "points": round(risk * 0.5, 1)},
        {"key": "lying", "label": "Nằm liên tục", "points": round(min(25.0, risk * 0.28), 1)},
    ]
    if risk > 50:
        factors.append({"key": "inactivity", "label": "Bất động", "points": round(min(25.0, risk * 0.2), 1)})
    factors.append({"key": "activity", "label": "Hoạt động nhận diện", "points": 9.0 if activity == "LYING_STILL" else -8.0})
    lines = [f"Điểm rủi ro {risk:.0f}/100 ({band})"] + [f"{f['label']} ({f['points']:+.0f} điểm)" for f in factors]
    return lines, factors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="Target database URL (required: no default on purpose)")
    parser.add_argument("--events", type=int, default=24)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--clear", action="store_true", help="Delete earlier FALL-DEMO-* events first")
    args = parser.parse_args()

    store = SqlStore(args.url)
    rng = random.Random(args.seed)
    now = datetime.now(UTC)
    if args.clear:
        with store.engine.begin() as connection:
            connection.execute(sa.delete(t.events).where(t.events.c.event_id.like("FALL-DEMO-%")))
        print("Cleared earlier demo events.")

    names = list(SCENARIOS)
    weights = [SCENARIOS[n][2] for n in names]
    created = 0
    for index in range(args.events):
        newest = index < 2  # two recent events stay unacknowledged so the "waiting" views have content
        hours_ago = rng.uniform(0.2, 3.0) if newest else rng.uniform(1, args.days * 24)
        # more falls in the morning and the evening than at night
        when = now - timedelta(hours=hours_ago)
        if not newest and 0 <= when.astimezone().hour < 6 and rng.random() < 0.7:
            when -= timedelta(hours=8)
        risk = rng.choices([rng.uniform(70, 96), rng.uniform(40, 64), rng.uniform(8, 34)], [0.5, 0.3, 0.2])[0]
        level = "HIGH" if risk >= 65 else "MEDIUM" if risk >= 35 else "LOW"
        scenario = rng.choices(names, weights)[0]
        confirmed_ms = 60_000
        camera, location = CAMERAS[index % len(CAMERAS)]
        person, person_name = PERSONS[index % len(PERSONS)]
        recovered = level == "LOW"
        event_id = f"FALL-DEMO-{index:04d}-{rng.randrange(16**6):06X}"
        lines, factors = explanation(risk, "LYING_STILL")
        store.upsert_event(
            {
                "event_id": event_id,
                "state": "RECOVERED" if recovered else "CONFIRMED_FALL",
                "risk_level": level,
                "timestamp_ms": confirmed_ms,
                "camera_id": camera,
                "person_id": person,
                "source": "demo-seed",
                "fall_probability": round(min(0.99, risk / 100 + 0.1), 3),
                "inactive_seconds": round(rng.uniform(0, 12), 1),
                "self_recovery": recovered,
                "evidence": ["Lying posture persisted after the fall signal"],
                "created_at": when.isoformat(),
                "metadata": {
                    "risk_score": round(risk, 1), "risk_band": level, "risk_factors": factors, "explanation": lines,
                    "confirmed_at_ms": confirmed_ms, "peak_fall_probability": round(min(0.999, risk / 100 + 0.12), 3),
                    "posture": "LYING", "activity": "LYING_STILL", "activity_context": "fall",
                    "lying_seconds": round(rng.uniform(0.6, 4.0), 1), "pose_quality": round(rng.uniform(0.8, 1.0), 2),
                    "location": location, "demo": True, "person_name": person_name,
                },
            }
        )
        store.record_samples(event_id, samples_for(rng, scenario, risk, confirmed_ms, when))
        created += 1
        if newest:
            store.set_escalation_level(event_id, 1, "primary") if index == 0 else None
            continue
        response = timedelta(seconds=min(3600, math.exp(rng.gauss(4.8, 0.9))))
        status = "recovered" if recovered else "false_alarm" if rng.random() < 0.18 else "acknowledged"
        store.acknowledge(event_id, status=status, by=None if recovered else rng.choice(["Lan", "Minh", "Dashboard"]))
        with store.engine.begin() as connection:
            connection.execute(
                sa.update(t.event_acknowledgements)
                .where(t.event_acknowledgements.c.event_id == event_id)
                .values(acknowledged_at=when + response)
            )
        if status == "false_alarm":
            store.add_feedback(event_id, label="false_alarm", reviewer="Lan")
        elif rng.random() < 0.35 and not recovered:
            store.add_feedback(event_id, label="true_fall", reviewer="Minh")
        if response.total_seconds() > 240:
            store.set_escalation_level(event_id, 1, "primary")
        if rng.random() < 0.3 and not recovered:
            outcome = rng.choice(["ENDED", "ENDED", "MISSED", "DECLINED"])
            answered = outcome == "ENDED"
            store.upsert_call(
                {
                    "call_id": f"demo-{index:04d}", "event_id": event_id, "status": outcome, "caller": "caregiver",
                    "created_at": (when + response / 2).isoformat(),
                    "answered_at": (when + response / 2 + timedelta(seconds=4)).isoformat() if answered else None,
                    "ended_at": (when + response / 2 + timedelta(seconds=70)).isoformat() if answered else None,
                    "duration_seconds": 66.0 if answered else None, "media_connected": answered,
                }
            )
    print(f"Seeded {created} demo events into {store.url.render_as_string(hide_password=True)}")
    for table, count in store.table_counts().items():
        print(f"  {table:<24} {count:>6}")
    store.close()


if __name__ == "__main__":
    main()
