"""Tests for Phase 1 — Context-Aware Activity Recognition.

Covers:
- ActivityLabel enum values and count
- MultiTaskTemporalModel with num_activity_classes > 0
- TemporalOutput carries activity_logits
- MultiTaskLoss with activity loss and ignore_index
- derive_activity_labels() heuristic logic
- WindowDataset accepts optional activity_labels
- TemporalPredictor.predict() returns activity fields
- Backward compat: old checkpoints (no activity head) still load
"""
from __future__ import annotations

import numpy as np
import pytest
import torch

from fallguard.data.urfd import derive_activity_labels
from fallguard.domain.enums import ActivityLabel, PostureLabel
from fallguard.domain.types import Prediction
from fallguard.models.temporal import MultiTaskTemporalModel, TemporalOutput
from fallguard.training.data import WindowDataset
from fallguard.training.losses import ACTIVITY_IGNORE_INDEX, LossOutput, MultiTaskLoss

# ---------------------------------------------------------------------------
# ActivityLabel enum
# ---------------------------------------------------------------------------

def test_activity_label_has_six_values():
    assert len(ActivityLabel) == 6


def test_activity_label_values():
    assert ActivityLabel.STANDING == 0
    assert ActivityLabel.WALKING == 1
    assert ActivityLabel.SITTING == 2
    assert ActivityLabel.BENDING == 3
    assert ActivityLabel.FALLING == 4
    assert ActivityLabel.LYING_STILL == 5


# ---------------------------------------------------------------------------
# MultiTaskTemporalModel — activity head present
# ---------------------------------------------------------------------------

@pytest.fixture()
def tiny_model_with_activity() -> MultiTaskTemporalModel:
    return MultiTaskTemporalModel(
        input_size=16,
        architecture="gru",
        hidden_size=8,
        num_layers=1,
        dropout=0.0,
        posture_classes=3,
        num_activity_classes=6,
    )


@pytest.fixture()
def tiny_model_no_activity() -> MultiTaskTemporalModel:
    return MultiTaskTemporalModel(
        input_size=16,
        architecture="gru",
        hidden_size=8,
        num_layers=1,
        dropout=0.0,
        posture_classes=3,
        num_activity_classes=0,
    )


def test_model_with_activity_has_activity_head(tiny_model_with_activity):
    assert tiny_model_with_activity.activity_head is not None
    assert tiny_model_with_activity.activity_head.out_features == 6


def test_model_without_activity_has_no_head(tiny_model_no_activity):
    assert tiny_model_no_activity.activity_head is None


def test_model_forward_returns_activity_logits(tiny_model_with_activity):
    x = torch.randn(2, 10, 16)
    output = tiny_model_with_activity(x)
    assert isinstance(output, TemporalOutput)
    assert output.activity_logits is not None
    assert output.activity_logits.shape == (2, 6)


def test_model_forward_no_activity_logits_is_none(tiny_model_no_activity):
    x = torch.randn(2, 10, 16)
    output = tiny_model_no_activity(x)
    assert isinstance(output, TemporalOutput)
    assert output.activity_logits is None


def test_model_checkpoint_spec_includes_activity(tiny_model_with_activity):
    spec = tiny_model_with_activity.checkpoint_spec()
    assert spec["num_activity_classes"] == 6


def test_backward_compat_attribute_access(tiny_model_no_activity):
    """Callers using named attributes still work after adding activity_logits field."""
    x = torch.randn(1, 5, 16)
    output = tiny_model_no_activity(x)
    # All existing code uses attribute access or unpack_temporal_output, not direct 2-unpack
    assert output.posture_logits.shape == (1, 3)
    assert output.event_logits.shape == (1,)
    assert output.fall_logits.shape == (1,)  # alias still works


# ---------------------------------------------------------------------------
# MultiTaskLoss — activity loss with ignore_index
# ---------------------------------------------------------------------------

def test_loss_output_namedtuple_fields():
    assert LossOutput._fields == ("total", "posture", "event", "activity")


def test_loss_without_activity_head_activity_none():
    loss_fn = MultiTaskLoss()
    posture_logits = torch.randn(4, 3)
    event_logits = torch.randn(4)
    posture_targets = torch.randint(0, 3, (4,))
    event_targets = torch.randint(0, 2, (4,)).float()
    # Use 4-arg style (no activity)
    result = loss_fn(posture_logits, event_logits, posture_targets, event_targets)
    assert isinstance(result, LossOutput)
    assert result.activity is None
    assert torch.isfinite(result.total)


def test_loss_with_activity_computes_activity_term():
    """Pass model output (TemporalOutput with activity_logits) + targets."""
    loss_fn = MultiTaskLoss(activity_loss_weight=0.20)
    B = 6
    posture_logits = torch.randn(B, 3)
    event_logits = torch.randn(B)
    activity_logits = torch.randn(B, 6)
    posture_targets = torch.randint(0, 3, (B,))
    event_targets = torch.randint(0, 2, (B,)).float()
    activity_targets = torch.randint(0, 6, (B,))

    mock_output = TemporalOutput(posture_logits, event_logits, activity_logits)
    result = loss_fn(mock_output, posture_targets, event_targets, activity_targets)
    assert result.activity is not None
    assert torch.isfinite(result.activity)
    assert torch.isfinite(result.total)


def test_loss_activity_ignore_index_does_not_crash():
    """Frames labelled -100 must be excluded from the activity loss."""
    loss_fn = MultiTaskLoss(activity_loss_weight=0.20)
    B = 8
    posture_logits = torch.randn(B, 3)
    event_logits = torch.randn(B)
    activity_logits = torch.randn(B, 6)
    posture_targets = torch.randint(0, 3, (B,))
    event_targets = torch.randint(0, 2, (B,)).float()
    activity_targets = torch.tensor([0, 1, ACTIVITY_IGNORE_INDEX, 2, 3, ACTIVITY_IGNORE_INDEX, 4, 5])

    mock_output = TemporalOutput(posture_logits, event_logits, activity_logits)
    result = loss_fn(mock_output, posture_targets, event_targets, activity_targets)
    assert result.activity is not None
    assert torch.isfinite(result.activity)


def test_loss_all_activity_ignored_is_stable():
    """When all activity labels are ignored, total loss must remain finite."""
    loss_fn = MultiTaskLoss(activity_loss_weight=0.20)
    B = 4
    posture_logits = torch.randn(B, 3)
    event_logits = torch.randn(B)
    activity_logits = torch.randn(B, 6)
    posture_targets = torch.randint(0, 3, (B,))
    event_targets = torch.randint(0, 2, (B,)).float()
    activity_targets = torch.full((B,), ACTIVITY_IGNORE_INDEX, dtype=torch.long)

    mock_output = TemporalOutput(posture_logits, event_logits, activity_logits)
    result = loss_fn(mock_output, posture_targets, event_targets, activity_targets)
    # Activity loss guard: when all targets are ignored, NaN is not added to total
    assert torch.isfinite(result.total)


# ---------------------------------------------------------------------------
# derive_activity_labels()
# ---------------------------------------------------------------------------

def test_derive_activity_labels_fall_transition_is_falling():
    posture = np.array([int(PostureLabel.UPRIGHT), int(PostureLabel.TRANSITION), int(PostureLabel.LYING)])
    event = np.array([0, 1, 1])
    labels = derive_activity_labels(posture, event, "fall-01")
    assert labels[1] == int(ActivityLabel.FALLING)


def test_derive_activity_labels_adl_transition_is_sitting_or_bending():
    posture = np.array([int(PostureLabel.UPRIGHT), int(PostureLabel.TRANSITION), int(PostureLabel.UPRIGHT)])
    event = np.array([0, 0, 0])
    labels = derive_activity_labels(posture, event, "adl-05")
    # Without velocity info, low speed → SITTING
    assert labels[1] == int(ActivityLabel.SITTING)


def test_derive_activity_labels_adl_transition_high_velocity_is_bending():
    posture = np.array([int(PostureLabel.UPRIGHT), int(PostureLabel.TRANSITION)])
    event = np.array([0, 0])
    velocity = np.array([0.0, 0.10])  # above 0.05 threshold
    labels = derive_activity_labels(posture, event, "adl-03", velocity_norm=velocity)
    assert labels[1] == int(ActivityLabel.BENDING)


def test_derive_activity_labels_fall_lying_is_lying_still():
    posture = np.array([int(PostureLabel.LYING)])
    event = np.array([1])
    labels = derive_activity_labels(posture, event, "fall-07")
    assert labels[0] == int(ActivityLabel.LYING_STILL)


def test_derive_activity_labels_adl_lying_is_sitting():
    posture = np.array([int(PostureLabel.LYING)])
    event = np.array([0])
    labels = derive_activity_labels(posture, event, "adl-02")
    assert labels[0] == int(ActivityLabel.SITTING)


def test_derive_activity_labels_upright_low_vel_is_standing():
    posture = np.array([int(PostureLabel.UPRIGHT)])
    event = np.array([0])
    labels = derive_activity_labels(posture, event, "adl-01")
    assert labels[0] == int(ActivityLabel.STANDING)


def test_derive_activity_labels_upright_high_vel_is_walking():
    posture = np.array([int(PostureLabel.UPRIGHT)])
    event = np.array([0])
    velocity = np.array([0.08])
    labels = derive_activity_labels(posture, event, "adl-01", velocity_norm=velocity)
    assert labels[0] == int(ActivityLabel.WALKING)


def test_derive_activity_labels_ignore_label_stays_ignore():
    posture = np.array([-100, int(PostureLabel.UPRIGHT)])
    event = np.array([0, 0])
    labels = derive_activity_labels(posture, event, "adl-01", ignore_index=-100)
    assert labels[0] == -100
    assert labels[1] == int(ActivityLabel.STANDING)


def test_derive_activity_labels_length_mismatch_raises():
    with pytest.raises(ValueError, match="same length"):
        derive_activity_labels(np.array([0, 1]), np.array([0]), "fall-01")


# ---------------------------------------------------------------------------
# WindowDataset — activity_labels optional field
# ---------------------------------------------------------------------------

def _make_dataset(n: int = 8, with_activity: bool = False) -> WindowDataset:
    features = np.random.randn(n, 5, 4).astype(np.float32)
    posture = np.zeros(n, dtype=np.int64)
    event = np.zeros(n, dtype=np.float32)
    activity = np.arange(n, dtype=np.int64) % 6 if with_activity else None
    return WindowDataset(features, posture, event, activity_labels=activity)


def test_window_dataset_without_activity_has_none():
    ds = _make_dataset(with_activity=False)
    assert ds.activity_labels is None
    item = ds[0]
    assert "activity_label" not in item


def test_window_dataset_with_activity_has_tensor():
    ds = _make_dataset(with_activity=True)
    assert ds.activity_labels is not None
    assert ds.activity_labels.dtype == torch.long
    item = ds[0]
    assert "activity_label" in item


# ---------------------------------------------------------------------------
# Prediction dataclass — backward compat
# ---------------------------------------------------------------------------

def test_prediction_defaults_no_activity():
    pred = Prediction(
        posture=PostureLabel.UPRIGHT,
        posture_probabilities=(0.9, 0.1, 0.0),
        fall_probability=0.1,
        timestamp_ms=0,
    )
    assert pred.activity is None
    assert pred.activity_probabilities is None


def test_prediction_with_activity():
    pred = Prediction(
        posture=PostureLabel.TRANSITION,
        posture_probabilities=(0.1, 0.8, 0.1),
        fall_probability=0.7,
        timestamp_ms=1000,
        activity=ActivityLabel.FALLING,
        activity_probabilities=(0.01, 0.01, 0.01, 0.01, 0.95, 0.01),
    )
    assert pred.activity == ActivityLabel.FALLING
    assert len(pred.activity_probabilities) == 6


# ---------------------------------------------------------------------------
# End-to-end: model → predict → Prediction with activity
# ---------------------------------------------------------------------------

def test_predictor_predict_with_activity_head():
    """TemporalPredictor.predict() on a model with activity head returns activity."""
    from fallguard.models.predictor import TemporalPredictor

    model = MultiTaskTemporalModel(
        input_size=16,
        architecture="gru",
        hidden_size=8,
        num_layers=1,
        dropout=0.0,
        posture_classes=3,
        num_activity_classes=6,
    )
    predictor = TemporalPredictor(model, device="cpu", model_version="test-v1")
    window = np.random.randn(10, 16).astype(np.float32)
    pred = predictor.predict(window)
    assert pred.activity is not None
    assert isinstance(pred.activity, ActivityLabel)
    assert pred.activity_probabilities is not None
    assert len(pred.activity_probabilities) == 6
    assert abs(sum(pred.activity_probabilities) - 1.0) < 1e-5


def test_predictor_predict_without_activity_head():
    """TemporalPredictor.predict() on old model returns activity=None."""
    from fallguard.models.predictor import TemporalPredictor

    model = MultiTaskTemporalModel(
        input_size=16,
        architecture="gru",
        hidden_size=8,
        num_layers=1,
        dropout=0.0,
        posture_classes=3,
        num_activity_classes=0,
    )
    predictor = TemporalPredictor(model, device="cpu", model_version="test-v0")
    window = np.random.randn(10, 16).astype(np.float32)
    pred = predictor.predict(window)
    assert pred.activity is None
    assert pred.activity_probabilities is None
