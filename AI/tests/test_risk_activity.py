"""Context-aware verification and explainable risk scoring."""

from __future__ import annotations

import json

import numpy as np
import pytest

from fallguard.config import EventDetectionConfig
from fallguard.domain import (
    ActivityLabel,
    PoseFrame,
    PostureLabel,
    Prediction,
    SystemState,
)
from fallguard.inference import FallStateMachine
from fallguard.inference.pipeline import prediction_to_dict
from fallguard.inference.risk import (
    ActivityContext,
    activity_context,
    assess_risk,
    pose_quality,
    risk_band,
)


def make_pose(timestamp_ms: int, *, valid: bool = True) -> PoseFrame:
    landmarks = np.zeros((33, 4), dtype=np.float32)
    landmarks[:, 0] = np.linspace(0.3, 0.7, 33)
    landmarks[:, 1] = np.linspace(0.2, 0.8, 33)
    landmarks[:, 3] = 1.0
    return PoseFrame(
        frame_index=timestamp_ms // 100,
        timestamp_ms=timestamp_ms,
        landmarks=landmarks,
        valid=np.full(33, valid, dtype=bool),
    )


def make_prediction(
    timestamp_ms: int,
    *,
    probability: float = 0.95,
    posture: PostureLabel = PostureLabel.LYING,
    activity: ActivityLabel | None = None,
    activity_probability: float = 0.9,
) -> Prediction:
    posture_probabilities = {
        PostureLabel.UPRIGHT: (0.95, 0.03, 0.02),
        PostureLabel.TRANSITION: (0.03, 0.95, 0.02),
        PostureLabel.LYING: (0.02, 0.03, 0.95),
    }[posture]
    activity_probabilities = None
    if activity is not None:
        rest = (1.0 - activity_probability) / 5
        values = [rest] * 6
        values[int(activity)] = activity_probability
        activity_probabilities = tuple(values)
    return Prediction(
        posture=posture,
        posture_probabilities=posture_probabilities,
        fall_probability=probability,
        timestamp_ms=timestamp_ms,
        model_version="test",
        activity=activity,
        activity_probabilities=activity_probabilities,
    )


def make_config(**overrides: object) -> EventDetectionConfig:
    values: dict[str, object] = {
        "ema_alpha": 1.0,
        "possible_fall_probability": 0.6,
        "confirm_fall_probability": 0.8,
        "possible_fall_min_seconds": 0.1,
        "fallen_min_seconds": 0.2,
        "inactive_seconds": 0.0,
        "recovery_upright_seconds": 5.0,
        "cooldown_seconds": 0.5,
        "activity_aware": True,
        "activity_extra_lying_seconds": 0.6,
    }
    values.update(overrides)
    return EventDetectionConfig(**values)


def first_confirmation_ms(
    config: EventDetectionConfig,
    activity: ActivityLabel | None,
    *,
    steps: int = 30,
    activity_probability: float = 0.9,
) -> int | None:
    machine = FallStateMachine(config)
    for step in range(steps):
        timestamp = step * 100
        update = machine.update(
            make_prediction(
                timestamp, activity=activity, activity_probability=activity_probability
            ),
            make_pose(timestamp),
        )
        if update.state is SystemState.CONFIRMED_FALL:
            return timestamp
    return None


def test_defaults_ignore_activity_for_backward_compatibility() -> None:
    config = make_config(activity_aware=False)
    assert first_confirmation_ms(config, ActivityLabel.SITTING) == first_confirmation_ms(
        config, None
    )
    assert EventDetectionConfig().activity_aware is False


def test_fall_context_confirms_on_time_but_benign_context_is_delayed() -> None:
    config = make_config()
    baseline = first_confirmation_ms(config, None)
    supported = first_confirmation_ms(config, ActivityLabel.LYING_STILL)
    benign = first_confirmation_ms(config, ActivityLabel.SITTING)

    assert baseline is not None and supported == baseline
    assert benign is not None
    assert benign - baseline == pytest.approx(600, abs=100)


def test_benign_context_never_blocks_confirmation() -> None:
    for activity in (
        ActivityLabel.STANDING,
        ActivityLabel.WALKING,
        ActivityLabel.SITTING,
        ActivityLabel.BENDING,
    ):
        assert first_confirmation_ms(make_config(), activity, steps=60) is not None


def test_uncertain_activity_does_not_change_timing() -> None:
    config = make_config()
    baseline = first_confirmation_ms(config, None)
    # 0.4 < activity_min_probability (0.6): the head is not trusted either way.
    assert (
        first_confirmation_ms(config, ActivityLabel.SITTING, activity_probability=0.4)
        == baseline
    )


def test_benign_context_raises_confirmation_probability_bar() -> None:
    config = make_config(confirm_fall_probability=0.9, activity_confirm_penalty=0.08)
    machine = FallStateMachine(config)
    for step in range(15):
        timestamp = step * 100
        update = machine.update(
            make_prediction(timestamp, probability=0.95, activity=ActivityLabel.SITTING),
            make_pose(timestamp),
        )
    # 0.95 clears 0.90 but not 0.98, and the latch never trips -> still verifying.
    assert update.state is SystemState.VERIFYING

    fall_machine = FallStateMachine(config)
    for step in range(15):
        timestamp = step * 100
        update = fall_machine.update(
            make_prediction(timestamp, probability=0.95, activity=ActivityLabel.FALLING),
            make_pose(timestamp),
        )
    assert update.state is SystemState.CONFIRMED_FALL


def test_delay_is_explained_in_evidence() -> None:
    machine = FallStateMachine(make_config())
    evidence: list[str] = []
    for step in range(30):
        timestamp = step * 100
        update = machine.update(
            make_prediction(timestamp, activity=ActivityLabel.BENDING),
            make_pose(timestamp),
        )
        evidence = update.evidence
    assert any("Benign activity context" in line for line in evidence)


def test_activity_context_classification() -> None:
    fall = make_prediction(0, activity=ActivityLabel.FALLING)
    benign = make_prediction(0, activity=ActivityLabel.WALKING)
    weak = make_prediction(0, activity=ActivityLabel.WALKING, activity_probability=0.3)
    none = make_prediction(0)
    assert activity_context(fall, min_probability=0.6).kind == "fall"
    assert activity_context(benign, min_probability=0.6).kind == "benign"
    assert activity_context(weak, min_probability=0.6).kind == "uncertain"
    assert activity_context(none, min_probability=0.6).kind == "unavailable"


def test_risk_score_orders_factors_and_stays_in_range() -> None:
    config = make_config()
    high = assess_risk(
        state=SystemState.CONFIRMED_FALL,
        fall_probability=1.0,
        lying_seconds=5.0,
        inactive_seconds=30.0,
        context=ActivityContext("fall", ActivityLabel.LYING_STILL, 1.0),
        quality=1.0,
        config=config,
        candidate_active=True,
    )
    low = assess_risk(
        state=SystemState.NORMAL,
        fall_probability=0.02,
        lying_seconds=0.0,
        inactive_seconds=0.0,
        context=ActivityContext("benign", ActivityLabel.WALKING, 0.9),
        quality=1.0,
        config=config,
        candidate_active=False,
    )
    assert high.score == 100.0 and high.band == "HIGH"
    assert low.score == 0.0 and low.band == "LOW"
    points = [abs(factor.points) for factor in high.factors]
    assert points == sorted(points, reverse=True)
    assert high.explanation[0].startswith("Điểm rủi ro 100/100")


def test_each_factor_has_a_reason_and_signed_points() -> None:
    assessment = assess_risk(
        state=SystemState.VERIFYING,
        fall_probability=0.9,
        lying_seconds=1.0,
        inactive_seconds=0.0,
        context=ActivityContext("benign", ActivityLabel.SITTING, 0.8),
        quality=0.2,
        config=make_config(),
        candidate_active=True,
    )
    by_key = {factor.key: factor for factor in assessment.factors}
    assert by_key["fall_probability"].points == pytest.approx(45.0)
    assert by_key["activity"].points < 0
    assert "giảm nghi ngờ" in by_key["activity"].label
    assert by_key["pose_quality"].points == 0.0
    assert "inactivity" not in by_key


def test_recovery_lowers_the_score() -> None:
    common = {
        "fall_probability": 0.9,
        "lying_seconds": 2.0,
        "inactive_seconds": 0.0,
        "context": ActivityContext("unavailable"),
        "quality": 1.0,
        "config": make_config(),
        "candidate_active": True,
    }
    confirmed = assess_risk(state=SystemState.CONFIRMED_FALL, **common)
    recovered = assess_risk(state=SystemState.RECOVERED, **common)
    assert recovered.score == pytest.approx(confirmed.score - 40.0)
    assert any(factor.key == "recovery" for factor in recovered.factors)


def test_risk_bands() -> None:
    assert risk_band(0) == "LOW"
    assert risk_band(34.9) == "LOW"
    assert risk_band(35) == "MEDIUM"
    assert risk_band(65) == "HIGH"


def test_state_machine_metadata_carries_json_safe_risk_and_activity() -> None:
    machine = FallStateMachine(make_config())
    update = None
    for step in range(10):
        timestamp = step * 100
        update = machine.update(
            make_prediction(timestamp, activity=ActivityLabel.FALLING),
            make_pose(timestamp),
        )
    assert update is not None
    metadata = update.metadata
    assert update.state is SystemState.CONFIRMED_FALL
    assert metadata["risk_band"] == "HIGH"
    assert metadata["activity"] == "FALLING"
    assert metadata["activity_context"] == "fall"
    assert metadata["explanation"][0].startswith("Điểm rủi ro")
    assert metadata["pose_quality"] == 1.0
    json.dumps(metadata, ensure_ascii=False)
    # Legacy risk_level stays tied to the verified state.
    assert update.risk_level.value == "HIGH"


def test_confirmed_fall_keeps_high_score_after_probability_collapses() -> None:
    machine = FallStateMachine(make_config(ema_alpha=1.0))
    for step in range(8):
        machine.update(make_prediction(step * 100), make_pose(step * 100))
    update = machine.update(make_prediction(900, probability=0.0), make_pose(900))
    assert update.state is SystemState.CONFIRMED_FALL
    assert update.metadata["risk_score"] >= 65.0


def test_missing_pose_reports_zero_quality() -> None:
    assert pose_quality(None) == 0.0
    assert pose_quality(make_pose(0, valid=False)) == 0.0
    assert pose_quality(make_pose(0)) == 1.0
    machine = FallStateMachine(make_config())
    update = machine.update(make_prediction(0, probability=0.1), make_pose(0, valid=False))
    assert update.metadata["pose_quality"] == 0.0
    assert any(f["key"] == "pose_quality" for f in update.metadata["risk_factors"])


def test_prediction_serialization_includes_activity_when_available() -> None:
    with_activity = prediction_to_dict(make_prediction(0, activity=ActivityLabel.WALKING))
    assert with_activity["activity"] == "WALKING"
    assert set(with_activity["activity_probabilities"]) == {a.name for a in ActivityLabel}
    assert "activity" not in prediction_to_dict(make_prediction(0))
