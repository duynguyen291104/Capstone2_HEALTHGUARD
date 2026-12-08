from __future__ import annotations

from typing import Any, NamedTuple

import numpy as np
import torch
from torch import Tensor, nn
from torch.nn import functional as F

from fallguard.models.predictor import unpack_temporal_output

# Frames whose activity label is unknown use this sentinel (matches PyTorch default).
ACTIVITY_IGNORE_INDEX = -100


class LossOutput(NamedTuple):
    total: Tensor
    posture: Tensor
    event: Tensor
    activity: Tensor | None = None


class MultiTaskLoss(nn.Module):
    """Weighted posture CE, fall-event BCE-with-logits, and optional activity CE."""

    def __init__(
        self,
        *,
        posture_loss_weight: float = 0.30,
        posture_class_weights: Tensor | np.ndarray | None = None,
        event_pos_weight: Tensor | float | None = None,
        activity_loss_weight: float = 0.20,
        activity_class_weights: Tensor | np.ndarray | None = None,
    ) -> None:
        super().__init__()
        if posture_loss_weight < 0:
            raise ValueError("posture_loss_weight must be non-negative")
        if activity_loss_weight < 0:
            raise ValueError("activity_loss_weight must be non-negative")
        self.posture_loss_weight = float(posture_loss_weight)
        self.activity_loss_weight = float(activity_loss_weight)
        posture_weights = (
            torch.as_tensor(posture_class_weights, dtype=torch.float32)
            if posture_class_weights is not None
            else None
        )
        positive_weight = (
            torch.as_tensor(event_pos_weight, dtype=torch.float32).reshape(1)
            if event_pos_weight is not None
            else None
        )
        activity_weights = (
            torch.as_tensor(activity_class_weights, dtype=torch.float32)
            if activity_class_weights is not None
            else None
        )
        self.register_buffer("posture_class_weights", posture_weights)
        self.register_buffer("event_pos_weight", positive_weight)
        self.register_buffer("activity_class_weights", activity_weights)

    def forward(self, *args: Any) -> LossOutput:
        """Compute multi-task loss.

        Accepted call signatures:
          - (output, posture_y, event_y)             — model output, no activity
          - (output, posture_y, event_y, activity_y) — model output with activity targets
          - (posture_logits, event_logits, posture_y, event_y) — raw tensors, no activity

        When ``output`` is a ``TemporalOutput`` with ``activity_logits`` and
        ``activity_y`` is provided, the activity cross-entropy loss is added.
        """

        activity_targets: Tensor | None = None
        if len(args) == 3:
            output, posture_targets, event_targets = args
            posture_logits, event_logits, activity_logits = _unpack_output(output)
        elif len(args) == 4:
            # Disambiguate: first arg is a model output object vs. a plain tensor.
            if _is_model_output(args[0]):
                output, posture_targets, event_targets, activity_targets = args
                posture_logits, event_logits, activity_logits = _unpack_output(output)
            else:
                posture_logits, event_logits, posture_targets, event_targets = args
                activity_logits = None
        else:
            raise TypeError(
                "MultiTaskLoss expects (output, posture_y, event_y[, activity_y]) "
                "or (posture_logits, event_logits, posture_y, event_y)"
            )

        posture_targets = torch.as_tensor(
            posture_targets,
            dtype=torch.long,
            device=posture_logits.device,
        ).reshape(-1)
        event_targets = torch.as_tensor(
            event_targets,
            dtype=event_logits.dtype,
            device=event_logits.device,
        ).reshape(-1)
        event_logits = event_logits.reshape(-1)
        if posture_logits.ndim != 2 or posture_logits.shape[0] != posture_targets.shape[0]:
            raise ValueError("posture logits/targets have incompatible shapes")
        if event_logits.shape != event_targets.shape:
            raise ValueError("event logits/targets have incompatible shapes")

        posture_loss = F.cross_entropy(
            posture_logits,
            posture_targets,
            weight=self.posture_class_weights,
        )
        event_loss = F.binary_cross_entropy_with_logits(
            event_logits,
            event_targets,
            pos_weight=self.event_pos_weight,
        )
        total_loss = event_loss + self.posture_loss_weight * posture_loss

        activity_loss: Tensor | None = None
        if activity_logits is not None and activity_targets is not None:
            act_targets = torch.as_tensor(
                activity_targets,
                dtype=torch.long,
                device=activity_logits.device,
            ).reshape(-1)
            if activity_logits.ndim != 2 or activity_logits.shape[0] != act_targets.shape[0]:
                raise ValueError("activity logits/targets have incompatible shapes")
            # ignore_index=-100 masks frames with unknown activity pseudo-labels
            activity_loss = F.cross_entropy(
                activity_logits,
                act_targets,
                weight=self.activity_class_weights,
                ignore_index=ACTIVITY_IGNORE_INDEX,
            )
            # Guard: when all targets are ignored, cross_entropy returns NaN.
            # Skip the contribution so total_loss remains finite.
            if not torch.isnan(activity_loss):
                total_loss = total_loss + self.activity_loss_weight * activity_loss

        return LossOutput(total_loss, posture_loss, event_loss, activity_loss)


def _is_model_output(value: Any) -> bool:
    """True if value looks like a TemporalOutput or similar model output."""
    return hasattr(value, "posture_logits") or (
        isinstance(value, (tuple, list))
        and len(value) >= 2
        and hasattr(value[0], "shape")
    )


def _unpack_output(output: Any) -> tuple[Tensor, Tensor, Tensor | None]:
    """Unpack posture_logits, event_logits, and optional activity_logits."""
    posture_logits, event_logits = unpack_temporal_output(output)
    activity_logits: Tensor | None = None
    if hasattr(output, "activity_logits"):
        activity_logits = output.activity_logits
    elif isinstance(output, (tuple, list)) and len(output) >= 3:
        activity_logits = output[2]
    return posture_logits, event_logits, activity_logits


def balanced_class_weights(
    labels: np.ndarray | Tensor,
    num_classes: int | None = None,
) -> Tensor:
    """Inverse-frequency weights normalized to mean one over present classes."""

    values = torch.as_tensor(labels, dtype=torch.long).reshape(-1)
    if values.numel() == 0:
        raise ValueError("Cannot compute class weights from an empty label array")
    if torch.any(values < 0):
        raise ValueError("Class labels must be non-negative")
    if num_classes is None:
        num_classes = int(values.max().item()) + 1
    if num_classes < 1 or torch.any(values >= num_classes):
        raise ValueError("num_classes does not cover all observed labels")

    counts = torch.bincount(values, minlength=num_classes).to(torch.float32)
    present = counts > 0
    weights = torch.zeros(num_classes, dtype=torch.float32)
    weights[present] = values.numel() / (present.sum() * counts[present])
    weights[present] /= weights[present].mean()
    return weights


def event_positive_weight(labels: np.ndarray | Tensor) -> Tensor:
    """Return the BCE positive-class multiplier (negative/positive count)."""

    values = torch.as_tensor(labels, dtype=torch.float32).reshape(-1)
    if values.numel() == 0:
        raise ValueError("Cannot compute event weight from an empty label array")
    if not torch.all((values == 0) | (values == 1)):
        raise ValueError("Event labels must be binary")
    positives = int((values == 1).sum())
    negatives = int((values == 0).sum())
    if positives == 0 or negatives == 0:
        # Weighting cannot recover a class absent from the data. A neutral
        # multiplier is stable and metadata still records the class counts.
        return torch.tensor(1.0, dtype=torch.float32)
    return torch.tensor(negatives / positives, dtype=torch.float32)


compute_class_weights = balanced_class_weights
