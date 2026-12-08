"""Explainable risk scoring and activity context for post-fall verification.

The score is a transparent sum of signed *points*, each tied to a human readable
reason. It complements (and never replaces) the state machine: ``risk_level``
still follows the verified state, while ``risk_score`` expresses how much
evidence has accumulated and ``factors``/``explanation`` say why.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from fallguard.config import EventDetectionConfig
from fallguard.domain import ActivityLabel, PoseFrame, Prediction, SystemState

BENIGN_ACTIVITIES = frozenset(
    {
        ActivityLabel.STANDING,
        ActivityLabel.WALKING,
        ActivityLabel.SITTING,
        ActivityLabel.BENDING,
    }
)
FALL_ACTIVITIES = frozenset({ActivityLabel.FALLING, ActivityLabel.LYING_STILL})

ACTIVITY_VI: dict[ActivityLabel, str] = {
    ActivityLabel.STANDING: "đứng",
    ActivityLabel.WALKING: "đi bộ",
    ActivityLabel.SITTING: "ngồi",
    ActivityLabel.BENDING: "cúi người",
    ActivityLabel.FALLING: "đang ngã",
    ActivityLabel.LYING_STILL: "nằm bất động",
}

# Maximum points per evidence channel. Probability + lying + inactivity sum to 100,
# so a fully evidenced fall without an activity head can still reach 100.
POINTS_PROBABILITY = 50.0
POINTS_LYING = 25.0
POINTS_INACTIVITY = 25.0
POINTS_ACTIVITY_SUPPORT = 10.0
POINTS_ACTIVITY_BENIGN = 15.0
POINTS_RECOVERY = 40.0
LOW_POSE_QUALITY = 0.5

BAND_MEDIUM = 35.0
BAND_HIGH = 65.0


@dataclass(frozen=True, slots=True)
class ActivityContext:
    """How the activity head relates to a fall hypothesis."""

    kind: str  # "fall" | "benign" | "uncertain" | "unavailable"
    label: ActivityLabel | None = None
    probability: float = 0.0


@dataclass(frozen=True, slots=True)
class RiskFactor:
    key: str
    label: str
    points: float

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "points": round(self.points, 1)}


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    score: float
    band: str
    factors: tuple[RiskFactor, ...]
    explanation: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "risk_score": self.score,
            "risk_band": self.band,
            "risk_factors": [factor.to_dict() for factor in self.factors],
            "explanation": list(self.explanation),
        }


def activity_context(
    prediction: Prediction,
    *,
    min_probability: float,
) -> ActivityContext:
    """Classify the activity head output relative to a fall hypothesis."""

    activity = prediction.activity
    probabilities = prediction.activity_probabilities
    if activity is None or probabilities is None:
        return ActivityContext("unavailable")
    index = int(activity)
    probability = float(probabilities[index]) if index < len(probabilities) else 0.0
    if probability < min_probability:
        return ActivityContext("uncertain", activity, probability)
    if activity in FALL_ACTIVITIES:
        return ActivityContext("fall", activity, probability)
    if activity in BENIGN_ACTIVITIES:
        return ActivityContext("benign", activity, probability)
    return ActivityContext("uncertain", activity, probability)


def pose_quality(pose: PoseFrame | Sequence[Any] | None) -> float:
    """Fraction of the 33 landmarks that are valid in the latest pose."""

    if pose is None:
        return 0.0
    valid = np.asarray(pose.valid, dtype=bool)  # type: ignore[union-attr]
    return float(valid.mean()) if valid.size else 0.0


def risk_band(score: float) -> str:
    if score >= BAND_HIGH:
        return "HIGH"
    if score >= BAND_MEDIUM:
        return "MEDIUM"
    return "LOW"


def assess_risk(
    *,
    state: SystemState,
    fall_probability: float,
    lying_seconds: float,
    inactive_seconds: float,
    context: ActivityContext,
    quality: float,
    config: EventDetectionConfig,
    candidate_active: bool,
) -> RiskAssessment:
    """Combine verification evidence into a 0-100 score with reasons.

    ``fall_probability`` should be the smoothed probability while no candidate is
    open and the candidate's peak while one is, so a confirmed fall does not look
    harmless once the classifier calms down.
    """

    factors: list[RiskFactor] = []

    probability = float(np.clip(fall_probability, 0.0, 1.0))
    if probability > 0.0:
        name = "Xác suất ngã đỉnh" if candidate_active else "Xác suất ngã (làm mịn)"
        factors.append(
            RiskFactor("fall_probability", f"{name} {probability:.0%}", POINTS_PROBABILITY * probability)
        )

    # Lying evidence is complete once the configured confirmation time is reached.
    lying_reference = max(config.fallen_min_seconds, 0.1)
    lying_fraction = min(max(lying_seconds, 0.0) / lying_reference, 1.0)
    if lying_fraction > 0.0:
        factors.append(
            RiskFactor(
                "lying",
                f"Nằm liên tục {lying_seconds:.1f} giây sau tín hiệu ngã",
                POINTS_LYING * lying_fraction,
            )
        )

    inactive_reference = max(config.inactive_seconds, 3.0)
    inactive_fraction = min(max(inactive_seconds, 0.0) / inactive_reference, 1.0)
    if inactive_fraction > 0.0:
        factors.append(
            RiskFactor(
                "inactivity",
                f"Bất động {inactive_seconds:.1f} giây",
                POINTS_INACTIVITY * inactive_fraction,
            )
        )

    if context.kind == "fall" and context.label is not None:
        factors.append(
            RiskFactor(
                "activity",
                f"Hoạt động nhận diện: {ACTIVITY_VI[context.label]} "
                f"({context.probability:.0%}) — củng cố nghi ngờ ngã",
                POINTS_ACTIVITY_SUPPORT * context.probability,
            )
        )
    elif context.kind == "benign" and context.label is not None:
        factors.append(
            RiskFactor(
                "activity",
                f"Hoạt động nhận diện: {ACTIVITY_VI[context.label]} "
                f"({context.probability:.0%}) — giảm nghi ngờ ngã",
                -POINTS_ACTIVITY_BENIGN * context.probability,
            )
        )

    if state is SystemState.RECOVERED:
        factors.append(
            RiskFactor("recovery", "Đã đứng dậy trở lại (tự phục hồi)", -POINTS_RECOVERY)
        )

    if quality < LOW_POSE_QUALITY:
        factors.append(
            RiskFactor(
                "pose_quality",
                f"Chất lượng khung xương thấp ({round(quality * 33)}/33 khớp) — kết quả kém tin cậy",
                0.0,
            )
        )

    score = round(float(np.clip(sum(factor.points for factor in factors), 0.0, 100.0)), 1)
    band = risk_band(score)
    ordered = sorted(factors, key=lambda factor: abs(factor.points), reverse=True)
    explanation = [f"Điểm rủi ro {score:.0f}/100 ({_BAND_VI[band]})"]
    explanation.extend(
        f"{factor.label} ({factor.points:+.0f} điểm)" if factor.points else factor.label
        for factor in ordered
    )
    return RiskAssessment(score, band, tuple(ordered), tuple(explanation))


_BAND_VI = {"LOW": "thấp", "MEDIUM": "trung bình", "HIGH": "cao"}
