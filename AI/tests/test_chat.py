"""Ask FallGuard: intents, answers, links, charts, analytics and the HTTP API.

The data set is built with fixed timestamps relative to a fixed "now", and every question is asked
on SQLite and on a real PostgreSQL, so the numbers the chatbot quotes are checked against the
database it queried.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fallguard.analysis import insights
from fallguard.api.main import create_app
from fallguard.chat import ChatEngine
from fallguard.config import AppConfig
from fallguard.db import SqlStore
from fallguard.inference import DummyClassifier
from fallguard.inference.pose import NullPoseEstimator

BACKENDS = ["sqlite-memory", "postgres"]
NOW = datetime(2026, 11, 25, 15, 0).astimezone()  # a Wednesday afternoon


def at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat()


def make_event(event_id: str, hours_ago: float, level: str, score: float, **extra: Any) -> dict[str, Any]:
    event = {
        "event_id": event_id,
        "state": "CONFIRMED_FALL",
        "risk_level": level,
        "timestamp_ms": 60_000,
        "camera_id": "CAM-A",
        "fall_probability": 0.95,
        "created_at": at(hours_ago),
        "metadata": {
            "risk_score": score,
            "risk_band": level,
            "confirmed_at_ms": 60_000,
            "explanation": [f"Điểm rủi ro {score:.0f}/100", "Xác suất ngã đỉnh 100% (+50 điểm)",
                            "Nằm liên tục 1.2 giây (+25 điểm)"],
            "risk_factors": [{"key": "fall_probability", "label": "p", "points": 50.0},
                             {"key": "lying", "label": "l", "points": 25.0}],
            "peak_fall_probability": 0.99,
            "posture": "LYING",
            "activity": "LYING_STILL",
            "lying_seconds": 1.2,
        },
    }
    event.update(extra)
    return event


def motion_samples(motion: float, *, onset_ms: int = 60_000, pre_seconds: int = 12) -> list[dict[str, Any]]:
    """A calm NORMAL run, then 1.5 s of POSSIBLE/VERIFYING leading to the confirmation."""

    rows = [
        {"t_ms": onset_ms - (pre_seconds - i // 4) * 1000 + (i % 4) * 250, "state": "NORMAL",
         "pose_motion": motion, "activity": "WALKING", "posture": "UPRIGHT", "smoothed_probability": 0.02}
        for i in range(pre_seconds * 4)
    ]
    rows += [
        {"t_ms": onset_ms, "state": "POSSIBLE_FALL", "pose_motion": 0.2, "activity": "FALLING",
         "posture": "TRANSITION", "smoothed_probability": 0.8},
        {"t_ms": onset_ms + 500, "state": "VERIFYING", "pose_motion": 0.3, "activity": "FALLING",
         "posture": "LYING", "smoothed_probability": 0.9},
        {"t_ms": onset_ms + 1000, "state": "CONFIRMED_FALL", "pose_motion": 0.01, "activity": "LYING_STILL",
         "posture": "LYING", "smoothed_probability": 0.97},
    ]
    return rows


@pytest.fixture(params=BACKENDS)
def seeded(request: pytest.FixtureRequest, make_store: Any) -> SqlStore:
    store = make_store(request.param)
    store.upsert_event(make_event("FALL-0000000000001-AAAA0001", 2, "HIGH", 90.0))  # today, unhandled
    store.set_escalation_level("FALL-0000000000001-AAAA0001", 1, "primary")
    store.record_samples("FALL-0000000000001-AAAA0001", motion_samples(0.045))
    store.upsert_event(make_event("FALL-0000000000002-AAAA0002", 5, "MEDIUM", 55.0))
    store.acknowledge("FALL-0000000000002-AAAA0002", status="acknowledged", by="an")
    store.upsert_event(make_event("FALL-0000000000003-AAAA0003", 6.5, "LOW", 10.0, state="RECOVERED",
                                  self_recovery=True))
    store.acknowledge("FALL-0000000000003-AAAA0003", status="recovered")
    store.upsert_event(make_event("FALL-0000000000004-AAAA0004", 19, "HIGH", 80.0, camera_id="CAM-B"))  # yesterday
    store.acknowledge("FALL-0000000000004-AAAA0004", status="false_alarm", by="binh")
    store.add_feedback("FALL-0000000000004-AAAA0004", label="false_alarm", reviewer="binh")
    store.record_samples("FALL-0000000000004-AAAA0004", motion_samples(0.004))
    store.upsert_event(make_event("FALL-0000000000005-AAAA0005", 73, "HIGH", 70.0))  # Sunday: last week, just over 3 days ago
    store.acknowledge("FALL-0000000000005-AAAA0005", status="acknowledged", by="an")
    return store


@pytest.fixture
def engine(seeded: SqlStore) -> ChatEngine:
    return ChatEngine(seeded, now=lambda: NOW)


def ids(reply: Any) -> list[str]:
    return [card["event_id"].rsplit("-", 1)[-1] for card in reply.events]


# ---------------------------------------------------------------- the five questions


def test_show_all_high_risk_events_today(engine: ChatEngine) -> None:
    reply = engine.answer("Show me all high-risk events today.")
    assert reply.intent == "list" and reply.language == "en"
    assert ids(reply) == ["AAAA0001"]  # the only HIGH event since midnight; yesterday's is excluded
    assert "**1** high-risk event today" in reply.text
    assert reply.data["total"] == 1
    card = reply.events[0]
    assert card["url"] == "/event/FALL-0000000000001-AAAA0001" and card["risk_score"] == 90.0
    assert {"label": "Open FALL-0000000000001-AAAA0001", "url": card["url"]} in reply.links


def test_why_was_this_alert_triggered(engine: ChatEngine) -> None:
    reply = engine.answer("Why was this alert triggered?", event_id="FALL-0000000000001-AAAA0001")
    assert reply.intent == "why" and reply.context_event_id == "FALL-0000000000001-AAAA0001"
    assert "risk score of **90/100**" in reply.text
    assert "Xác suất ngã đỉnh 100% (+50 điểm)" in reply.text  # the stored reasons are quoted
    assert "Fall probability peaked at 99%" in reply.text and "lying for 1s" in reply.text
    assert reply.chart and reply.chart["type"] == "bars"
    assert {item["label"] for item in reply.chart["items"]} == {"fall_probability", "lying"}
    assert reply.links[0]["url"] == "/event/FALL-0000000000001-AAAA0001"


def test_why_without_a_selected_event_uses_the_latest_and_says_so(engine: ChatEngine) -> None:
    reply = engine.answer("Why was this alert triggered?")
    assert reply.context_event_id is not None and "I used the most recent event" in reply.text


def test_was_the_person_moving_before_the_fall(engine: ChatEngine) -> None:
    moving = engine.answer("Was the person moving before the fall?", event_id="FALL-0000000000001-AAAA0001")
    assert moving.intent == "movement" and moving.data["level"] == "active"
    assert "Yes, the person was moving" in moving.text and "WALKING" in moving.text
    assert moving.chart and moving.chart["type"] == "line" and len(moving.chart["points"]) >= 30
    assert [t["label"] for t in moving.chart["thresholds"]] == ["still", "active"]

    still = engine.answer("Was the person moving before the fall?", event_id="FALL-0000000000004-AAAA0004")
    assert still.data["level"] == "still" and "almost still" in still.text

    unknown = engine.answer("Was the person moving before the fall?", event_id="FALL-0000000000002-AAAA0002")
    assert unknown.data == {"has_data": False} and "no movement telemetry" in unknown.text


def test_which_event_has_not_been_acknowledged(engine: ChatEngine) -> None:
    for phrasing in ("Which event has not been acknowledged?", "Which alerts are unacknowledged?",
                     "show me events nobody has handled"):
        reply = engine.answer(phrasing)
        assert reply.intent == "unacknowledged", phrasing
        assert ids(reply) == ["AAAA0001"], phrasing  # handled, recovered and false-alarm events are not listed
        assert "**1** confirmed fall has not been acknowledged" in reply.text
        assert reply.events[0]["escalation_level"] == 1 and "⏰ x1" in reply.text
    none = ChatEngine(engine.store, now=lambda: NOW)
    none.store.acknowledge("FALL-0000000000001-AAAA0001", status="acknowledged", by="an")
    assert "Every confirmed fall has been handled" in none.answer("Which event has not been acknowledged?").text


def test_summarize_the_last_24_hours(engine: ChatEngine) -> None:
    reply = engine.answer("Summarize the last 24 hours.")
    data = reply.data["kpis"]
    assert reply.intent == "summary"
    assert (data["total"], data["high_risk"], data["unacknowledged"], data["false_alarms"]) == (4, 2, 1, 1)
    assert data["recovered"] == 1 and data["avg_risk_score"] == pytest.approx((90 + 55 + 10 + 80) / 4, abs=0.1)  # reported to 1 decimal
    assert "**Summary of the last 24 hours:** 4 events." in reply.text
    assert "2 high-risk, 1 still unacknowledged, 1 marked false alarm" in reply.text
    assert reply.chart["type"] == "stacked" and len(reply.chart["items"]) in (24, 25)
    assert sum(i["HIGH"] + i["MEDIUM"] + i["LOW"] for i in reply.chart["items"]) == 4  # chart == database
    assert any(link["url"].startswith("/analytics") for link in reply.links)
    assert ids(reply) == ["AAAA0001"]  # a card for every event still waiting


# ------------------------------------------------------------------------ Vietnamese


@pytest.mark.parametrize(
    ("question", "intent", "needle"),
    [
        ("Cho tôi xem tất cả sự kiện nguy cơ cao hôm nay", "list", "**1** sự kiện nguy cơ cao hôm nay"),
        ("Sự kiện nào chưa được xác nhận?", "unacknowledged", "**chưa ai xử lý**"),
        ("Tóm tắt 24 giờ qua", "summary", "**Tóm tắt 24 giờ qua:** 4 sự kiện"),
        ("Vì sao cảnh báo này được kích hoạt?", "why", "điểm rủi ro **90/100**"),
        ("Người đó có di chuyển trước khi ngã không?", "movement", "di chuyển"),
        ("Có bao nhiêu cảnh báo giả tuần này?", "count", "Có **1** sự kiện bị đánh dấu cảnh báo giả"),
    ],
)
def test_vietnamese_questions(engine: ChatEngine, question: str, intent: str, needle: str) -> None:
    reply = engine.answer(question, event_id="FALL-0000000000001-AAAA0001")
    assert reply.language == "vi" and reply.intent == intent, reply.text
    assert needle in reply.text


def test_accents_are_optional(engine: ChatEngine) -> None:
    assert engine.answer("su kien nao chua duoc xac nhan").intent == "unacknowledged"
    assert engine.answer("tom tat 24 gio qua").data["kpis"]["total"] == 4


# ------------------------------------------------------------------- filters and ranges


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("show events today", {"AAAA0001", "AAAA0002", "AAAA0003"}),
        ("show events yesterday", {"AAAA0004"}),
        ("list events in the last 6 hours", {"AAAA0001", "AAAA0002"}),
        ("list events in the last 3 days", {"AAAA0001", "AAAA0002", "AAAA0003", "AAAA0004"}),
        ("show events this week", {"AAAA0001", "AAAA0002", "AAAA0003", "AAAA0004"}),
        ("show events last week", {"AAAA0005"}),
        ("list events in the last 5 days", {"AAAA0001", "AAAA0002", "AAAA0003", "AAAA0004", "AAAA0005"}),
        ("show high risk events", {"AAAA0001", "AAAA0004", "AAAA0005"}),
        ("show medium risk events", {"AAAA0002"}),
        ("show events from CAM-B", {"AAAA0004"}),
        ("show false alarm events", {"AAAA0004"}),
        ("show unacknowledged events", {"AAAA0001"}),
        ("show high-risk events from CAM-A yesterday", set()),
    ],
)
def test_filters_and_time_ranges(engine: ChatEngine, question: str, expected: set[str]) -> None:
    reply = engine.answer(question)
    assert {card["event_id"].rsplit("-", 1)[-1] for card in reply.events} == expected, reply.text
    assert reply.data["total"] == len(expected)
    if not expected:
        assert reply.text.startswith("I found no ")


def test_counting(engine: ChatEngine) -> None:
    assert "There are **3** high-risk events" in engine.answer("How many high risk events?").text
    assert "There is **1** false-alarm event this week" in engine.answer("How many false alarms this week?").text


def test_event_detail_by_id_and_unknown_id(engine: ChatEngine) -> None:
    reply = engine.answer("tell me about FALL-0000000000002-AAAA0002")
    assert reply.intent == "detail" and "Acknowledged by an" in reply.text
    assert reply.context_event_id == "FALL-0000000000002-AAAA0002"
    missing = engine.answer("why was FALL-9999999999999-DEADBEEF triggered?")
    assert missing.text == "I cannot find event FALL-9999999999999-DEADBEEF."


def test_calls_summary(engine: ChatEngine) -> None:
    store = engine.store
    store.upsert_call({"call_id": "c1", "event_id": "FALL-0000000000001-AAAA0001", "status": "MISSED",
                       "created_at": at(1)})
    store.upsert_call({"call_id": "c2", "event_id": "FALL-0000000000001-AAAA0001", "status": "ENDED",
                       "created_at": at(0.5), "duration_seconds": 40.0})
    reply = engine.answer("any missed video calls this week?")
    assert reply.intent == "calls" and reply.data["by_status"] == {"ENDED": 1, "MISSED": 1}
    assert reply.data["total"] == 2
    assert len(reply.events) == 1
    assert len(reply.links) == 1
    assert reply.events[0]["event_id"] == "FALL-0000000000001-AAAA0001"
    assert engine.answer("Tóm tắt 24 giờ qua").data["calls"] == {"MISSED": 1, "ENDED": 1}


# ----------------------------------------------------------------------- robustness


def test_unknown_and_empty_input_get_helpful_suggestions(engine: ChatEngine) -> None:
    for message in ("asdf qwer", "", "   ", "what is the weather"):
        reply = engine.answer(message)
        assert reply.intent in {"unknown", "help"} and len(reply.suggestions) == 5
    assert engine.answer("hello").intent == "help"


def test_user_text_can_never_reach_sql(engine: ChatEngine) -> None:
    store = engine.store
    before = store.table_counts()
    attacks = [
        "'; DROP TABLE events; --",
        "show events from CAM-A'; DELETE FROM events; --",
        "why was FALL-1-A' OR '1'='1 triggered",
        "summarize " + "9" * 400 + " hours" + "'; DROP TABLE calls;--",
        "show events {{7*7}} ${jndi:ldap://x} \x00",
    ]
    for attack in attacks:
        reply = engine.answer(attack)
        assert reply.intent in {"unknown", "list", "summary", "why", "detail", "help", "count"}
    assert store.table_counts() == before  # nothing was dropped, deleted or changed
    assert store.ping()


def test_long_messages_are_truncated(engine: ChatEngine) -> None:
    assert engine.answer("summarize today " + "x" * 5000).intent == "summary"


# --------------------------------------------------------------------------- analytics


def test_overview_numbers_agree_with_the_database(seeded: SqlStore) -> None:
    data = insights.overview(seeded, since=NOW - timedelta(hours=24), until=NOW, bucket="hour")
    kpis = data["kpis"]
    assert kpis["total"] == seeded.count_events(since=NOW - timedelta(hours=24), until=NOW) == 4
    assert data["risk_distribution"] == {"HIGH": 2, "MEDIUM": 1, "LOW": 1}
    assert sum(point["total"] for point in data["series"]) == 4
    assert kpis["acknowledged"] == 3 and kpis["unacknowledged"] == 1
    # response times come from acknowledgement - alert time, never from "recovered" events
    histogram = {row["label"]: row["count"] for row in data["response_histogram"]}
    assert sum(histogram.values()) == histogram["unanswered"] + 2 and histogram["unanswered"] == 1
    assert data["verdicts"] == {"true_fall": 0, "false_alarm": 1, "uncertain": 0}
    assert [e["event_id"][-8:] for e in data["top_events"]][:2] == ["AAAA0001", "AAAA0004"]
    week = insights.overview(seeded, since=NOW - timedelta(days=7), until=NOW, bucket="day")
    assert week["kpis"]["total"] == 5 and len(week["series"]) in (7, 8)


def test_movement_window_is_anchored_to_the_start_of_the_fall(seeded: SqlStore) -> None:
    samples = seeded.get_samples("FALL-0000000000001-AAAA0001")
    result = insights.movement_before_fall(samples, 61_000)
    assert result["onset_ms"] == 60_000  # the unbroken run of non-NORMAL states ending at confirmation
    assert result["window_ms"] == 10_000 and result["samples"] == 40
    assert result["level"] == "active" and result["dominant_activity"] == "WALKING"
    assert all(point["rel_s"] < 0 for point in result["series"])  # the fall itself is not "before the fall"
    assert insights.movement_before_fall([], 1)["reason"] == "no_telemetry"
    assert insights.movement_before_fall(samples[:2], 61_000)["reason"] == "too_few_motion_samples"
    light = insights.movement_before_fall(motion_samples(0.02), 61_000)
    assert light["level"] == "light"


# -------------------------------------------------------------------------- HTTP API


@pytest.fixture
def client(seeded: SqlStore, tmp_path: Path) -> Any:
    application = create_app(
        AppConfig(),
        classifier=DummyClassifier(),
        pose_estimator=NullPoseEstimator(),
        store=seeded,
        runtime_dir=tmp_path / "runtime",
        telegram=type("Off", (), {"enabled": False})(),
        environ={},
    )
    with TestClient(application) as test_client:
        yield test_client


def test_chat_endpoint(client: TestClient) -> None:
    response = client.post("/v1/chat", json={"message": "Show me all high-risk events."})
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "list" and body["events"][0]["url"].startswith("/event/FALL-")
    json.dumps(body)  # everything is JSON serialisable
    follow = client.post("/v1/chat", json={"message": "Why was this alert triggered?",
                                           "event_id": "FALL-0000000000001-AAAA0001"})
    assert follow.json()["intent"] == "why"
    assert client.post("/v1/chat", json={"message": "x" * 501}).status_code == 422
    assert client.post("/v1/chat", json={}).status_code == 422


def test_overview_and_timeline_endpoints(client: TestClient) -> None:
    overview = client.get("/v1/analytics/overview", params={"hours": 24 * 30}).json()
    assert overview["kpis"]["total"] == 5 and overview["window"]["bucket"] == "day"
    assert client.get("/v1/analytics/overview", params={"hours": 0}).status_code == 422
    assert client.get("/v1/analytics/overview", params={"bucket": "year"}).status_code == 422

    timeline = client.get("/v1/events/FALL-0000000000001-AAAA0001/timeline").json()
    assert timeline["event"]["risk_score"] == 90.0 and len(timeline["samples"]) == 51
    assert timeline["movement"]["level"] == "active" and timeline["confirmed_ms"] == 60_000
    assert timeline["explain"]["factors"][0]["key"] == "fall_probability"
    assert client.get("/v1/events/NOPE/timeline").status_code == 404


def test_pages_are_served(client: TestClient) -> None:
    expected = {
        "/ask": "http://localhost:3000/giam-sat/hoi-dap",
        "/analytics": "http://localhost:3000/giam-sat/phan-tich",
        "/event/FALL-1": "http://localhost:3000/giam-sat/phan-tich?event=FALL-1",
    }
    for path, location in expected.items():
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 307 and response.headers["location"] == location, path
