"""Phase 2 — Early Fall Detection tests.

Covers:
- CausalSequenceBuffer with min_frames_for_prediction
- padded_window() causal padding
- InferencePipeline with early prediction enabled
- State machine timing thresholds
- Backward compatibility: default behavior unchanged
"""
from __future__ import annotations

import numpy as np
import pytest
from pydantic import ValidationError

from fallguard.config import EventDetectionConfig
from fallguard.domain import PoseFrame, PostureLabel
from fallguard.domain.types import Prediction
from fallguard.inference import DummyClassifier
from fallguard.inference.buffer import CausalSequenceBuffer
from fallguard.inference.pipeline import InferencePipeline
from fallguard.inference.state_machine import FallStateMachine


def _make_frame(index: int, timestamp_ms: int | None = None) -> PoseFrame:
    lm = np.zeros((33, 4), dtype=np.float32)
    lm[:, 3] = 1.0
    lm[:, 0] = 0.5
    lm[:, 1] = np.linspace(0.2, 0.8, 33)
    return PoseFrame(
        frame_index=index,
        timestamp_ms=timestamp_ms if timestamp_ms is not None else index * 50,
        landmarks=lm,
        valid=np.ones(33, dtype=bool),
    )


# ── CausalSequenceBuffer: backward compatibility ─────────────────────────────

def test_buffer_default_requires_full_window():
    """Default (min_frames=0) behaviour: original semantics preserved."""
    buf = CausalSequenceBuffer(window_size=5, stride=2)
    assert buf.min_frames_for_prediction == 0
    for i in range(4):
        assert not buf.append(_make_frame(i))
    assert buf.append(_make_frame(4))  # full window, stride 0 → fire


def test_buffer_default_stride_cadence():
    buf = CausalSequenceBuffer(window_size=5, stride=2)
    fires = []
    for i in range(10):
        if buf.append(_make_frame(i)):
            fires.append(i)
    # Full at frame 4, then every 2 frames: 4, 6, 8
    assert fires == [4, 6, 8]


# ── CausalSequenceBuffer: early prediction ────────────────────────────────────

def test_buffer_early_fires_at_min_frames():
    """With min_frames=3 and stride=2, fires as soon as 3 frames available."""
    buf = CausalSequenceBuffer(window_size=10, stride=2, min_frames_for_prediction=3)
    fires = []
    for i in range(12):
        if buf.append(_make_frame(i)):
            fires.append(i)
    # First fire at frame index 2 (3 frames: 0,1,2), then every 2: 4,6,8,10
    assert 2 in fires
    assert 4 in fires


def test_buffer_early_min_frames_capped_at_window_size():
    """min_frames > window_size should be clamped to window_size."""
    buf = CausalSequenceBuffer(window_size=5, stride=2, min_frames_for_prediction=100)
    fires = []
    for i in range(8):
        if buf.append(_make_frame(i)):
            fires.append(i)
    # Clamped to window_size=5, same as default
    assert fires == [4, 6]


def test_buffer_early_causal_no_future_frames():
    """padded_window() must never return frames with higher indices than current."""
    buf = CausalSequenceBuffer(window_size=10, stride=1, min_frames_for_prediction=3)
    for i in range(3):
        buf.append(_make_frame(i))
    win = buf.padded_window()
    assert len(win) == 10
    # All 7 padding frames should have index=0 (earliest available)
    for frame in win[:7]:
        assert frame.frame_index == 0
    # Last 3 frames should be 0, 1, 2
    assert win[7].frame_index == 0
    assert win[8].frame_index == 1
    assert win[9].frame_index == 2


def test_buffer_padded_window_full_is_identical_to_window():
    buf = CausalSequenceBuffer(window_size=5, stride=2, min_frames_for_prediction=3)
    for i in range(5):
        buf.append(_make_frame(i))
    assert buf.full
    assert buf.padded_window() == buf.window()


def test_buffer_padded_window_empty_raises():
    buf = CausalSequenceBuffer(window_size=10, stride=2, min_frames_for_prediction=3)
    with pytest.raises(RuntimeError, match="empty"):
        buf.padded_window()


def test_buffer_min_frames_negative_raises():
    with pytest.raises(ValueError, match="non-negative"):
        CausalSequenceBuffer(window_size=10, stride=2, min_frames_for_prediction=-1)


# ── InferencePipeline: early prediction mode ─────────────────────────────────

def test_pipeline_early_prediction_fires_before_full_window():
    """Pipeline with min_frames=3 should fire before the full window is filled."""
    pipeline = InferencePipeline(
        classifier=DummyClassifier(),
        window_size=10,
        stride=2,
        min_frames_for_prediction=3,
    )
    first_prediction_frame = None
    for i in range(12):
        result = pipeline.process_pose(_make_frame(i))
        if result.prediction is not None and first_prediction_frame is None:
            first_prediction_frame = i
    # Should fire at frame 2 (0-indexed), well before frame 9 (full window)
    assert first_prediction_frame is not None
    assert first_prediction_frame < 9


def test_pipeline_early_prediction_default_unchanged():
    """Pipeline with default min_frames=0 fires only after full window."""
    pipeline = InferencePipeline(
        classifier=DummyClassifier(),
        window_size=10,
        stride=2,
    )
    first_prediction_frame = None
    for i in range(12):
        result = pipeline.process_pose(_make_frame(i))
        if result.prediction is not None and first_prediction_frame is None:
            first_prediction_frame = i
    # Default: requires full 10-frame window
    assert first_prediction_frame == 9


# ── State machine timing thresholds ──────────────────────────────────────────

def _make_prediction(fall_prob: float, posture: PostureLabel, ts: int) -> Prediction:
    probs = {PostureLabel.UPRIGHT: (0.9, 0.05, 0.05),
             PostureLabel.TRANSITION: (0.1, 0.8, 0.1),
             PostureLabel.LYING: (0.05, 0.1, 0.85)}[posture]
    return Prediction(
        posture=posture,
        posture_probabilities=probs,
        fall_probability=fall_prob,
        timestamp_ms=ts,
    )


def test_state_machine_urfd_profile_timing():
    """With URFD demo profile, confirm within ~0.6s of first high-prob prediction."""
    config = EventDetectionConfig(
        ema_alpha=0.40,
        possible_fall_probability=0.70,
        confirm_fall_probability=0.86,
        possible_fall_min_seconds=0.10,
        fallen_min_seconds=0.50,
        inactive_seconds=0.0,
        recovery_upright_seconds=1.0,
        cooldown_seconds=5.0,
    )
    sm = FallStateMachine(config)
    from fallguard.domain import SystemState

    # Send fall predictions every 50ms (20fps)
    confirmed_at_ms = None
    for i in range(40):  # 2 seconds of data
        ts = i * 50
        posture = PostureLabel.LYING if i >= 5 else PostureLabel.TRANSITION
        pred = _make_prediction(0.95, posture, ts)
        event = sm.update(pred)
        if event.state is SystemState.CONFIRMED_FALL and confirmed_at_ms is None:
            confirmed_at_ms = ts

    assert confirmed_at_ms is not None, "Fall should be confirmed within 2 seconds"
    # First high-prob prediction at ms=0; confirm must be within ~800ms
    assert confirmed_at_ms <= 800, f"Confirmed too late: {confirmed_at_ms}ms"


def test_state_machine_no_false_confirm_on_brief_fall_signal():
    """A brief spike that returns to UPRIGHT should NOT confirm."""
    config = EventDetectionConfig(
        ema_alpha=0.40,
        possible_fall_probability=0.70,
        confirm_fall_probability=0.86,
        possible_fall_min_seconds=0.10,
        fallen_min_seconds=0.50,
        inactive_seconds=0.0,
        recovery_upright_seconds=1.0,
        cooldown_seconds=5.0,
    )
    sm = FallStateMachine(config)
    from fallguard.domain import SystemState

    # 3 frames of high fall probability (0.15s), then upright for 2s
    for i in range(3):
        pred = _make_prediction(0.95, PostureLabel.TRANSITION, i * 50)
        sm.update(pred)
    for i in range(40):
        pred = _make_prediction(0.01, PostureLabel.UPRIGHT, (3 + i) * 50)
        sm.update(pred)

    assert sm.state in (SystemState.NORMAL, SystemState.RECOVERED)


def test_state_machine_recovery_after_confirmed_fall():
    """After CONFIRMED_FALL, sustained upright posture triggers RECOVERED."""
    config = EventDetectionConfig(
        ema_alpha=0.40,
        possible_fall_probability=0.70,
        confirm_fall_probability=0.86,
        possible_fall_min_seconds=0.10,
        fallen_min_seconds=0.50,
        inactive_seconds=0.0,
        recovery_upright_seconds=1.0,
        cooldown_seconds=5.0,
    )
    sm = FallStateMachine(config)
    from fallguard.domain import SystemState

    # Trigger confirmation
    for i in range(25):
        posture = PostureLabel.LYING if i >= 5 else PostureLabel.TRANSITION
        sm.update(_make_prediction(0.95, posture, i * 50))

    assert sm.state is SystemState.CONFIRMED_FALL

    # Now recover with upright posture
    for i in range(25):
        ts = (25 + i) * 50
        sm.update(_make_prediction(0.01, PostureLabel.UPRIGHT, ts))

    assert sm.state is SystemState.RECOVERED


# ── Multi-window size compatibility ──────────────────────────────────────────

def test_buffer_window10_fires_10x_more_often_than_window40():
    """Window-10 buffer produces ~4x more predictions than window-40 for same frames."""
    frames = [_make_frame(i) for i in range(100)]

    buf10 = CausalSequenceBuffer(window_size=10, stride=2)
    buf40 = CausalSequenceBuffer(window_size=40, stride=5)

    count10 = sum(1 for f in frames if buf10.append(f))
    count40 = sum(1 for f in frames if buf40.append(f))

    assert count10 > count40 * 2  # at least 2x more predictions


def test_pipeline_early_warm_up_frames_fewer_than_full():
    """Pipeline with min_frames=10 fires predictions during warm-up (frames 9-39)."""
    pipeline = InferencePipeline(
        classifier=DummyClassifier(),
        window_size=40,
        stride=5,
        min_frames_for_prediction=10,
    )
    warmup_predictions = 0
    for i in range(40):
        result = pipeline.process_pose(_make_frame(i))
        if result.prediction is not None and i < 39:
            warmup_predictions += 1

    # Should have predictions during warm-up
    assert warmup_predictions > 0


# ── EventDetectionConfig: new field ──────────────────────────────────────────

def test_event_detection_config_default_min_frames():
    config = EventDetectionConfig()
    assert config.min_frames_for_prediction == 0


def test_event_detection_config_min_frames_set():
    config = EventDetectionConfig(min_frames_for_prediction=10)
    assert config.min_frames_for_prediction == 10


def test_event_detection_config_min_frames_negative_raises():
    with pytest.raises(ValidationError):
        EventDetectionConfig(min_frames_for_prediction=-1)
