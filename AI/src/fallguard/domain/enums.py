from __future__ import annotations

from enum import IntEnum, StrEnum


class PostureLabel(IntEnum):
    """Posture labels present in URFD's public depth-derived annotations."""

    UPRIGHT = 0
    TRANSITION = 1
    LYING = 2


class ActivityLabel(IntEnum):
    """Fine-grained activity categories for context-aware fall detection.

    These labels distinguish deliberate ADL posture changes (SITTING, BENDING,
    KNEELING) from genuine fall trajectories (FALLING, LYING_AFTER_FALL).
    Pseudo-labels are derived from URFD sequence type + posture transitions.
    """

    STANDING = 0   # upright, low hip velocity
    WALKING = 1    # upright, significant foot displacement
    SITTING = 2    # ADL transition → lying / low height
    BENDING = 3    # ADL transition → upright (temporary)
    FALLING = 4    # fall-sequence transition → lying, high velocity
    LYING_STILL = 5  # lying with very low body motion


class SystemState(StrEnum):
    NORMAL = "NORMAL"
    POSSIBLE_FALL = "POSSIBLE_FALL"
    VERIFYING = "VERIFYING"
    CONFIRMED_FALL = "CONFIRMED_FALL"
    RECOVERED = "RECOVERED"


class RiskLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
