from __future__ import annotations

from collections import deque
from collections.abc import Iterator, Sequence

from fallguard.domain import PoseFrame


class CausalSequenceBuffer(Sequence[PoseFrame]):
    """A fixed-size, timestamp-ordered window with stride-aware readiness.

    The window never contains a future frame relative to its target: callers
    always receive the most recent ``window_size`` observations and should
    assign a prediction to the final frame.

    When ``min_frames_for_prediction`` is set to a value smaller than
    ``window_size``, the buffer fires as soon as that many frames are available
    (still obeying the stride cadence).  ``padded_window()`` returns a full
    ``window_size``-length tuple where missing leading frames are filled by
    repeating the earliest available frame — strictly causal, no future data.
    Setting ``min_frames_for_prediction=0`` (default) requires the full window.
    """

    def __init__(
        self,
        window_size: int = 40,
        stride: int = 5,
        min_frames_for_prediction: int = 0,
    ) -> None:
        if window_size < 1:
            raise ValueError("window_size must be at least 1")
        if stride < 1:
            raise ValueError("stride must be at least 1")
        if min_frames_for_prediction < 0:
            raise ValueError("min_frames_for_prediction must be non-negative")
        self.window_size = int(window_size)
        self.stride = int(stride)
        self.min_frames_for_prediction = int(min_frames_for_prediction)
        self._frames: deque[PoseFrame] = deque(maxlen=self.window_size)
        self._frames_seen = 0
        self._last_timestamp_ms: int | None = None
        self._last_frame_index: int | None = None

    def append(self, frame: PoseFrame) -> bool:
        """Append a frame and return whether a prediction is due."""

        if self._last_timestamp_ms is not None and frame.timestamp_ms < self._last_timestamp_ms:
            raise ValueError("PoseFrame timestamps must be monotonically non-decreasing")
        if self._last_frame_index is not None and frame.frame_index <= self._last_frame_index:
            raise ValueError("PoseFrame frame_index values must be strictly increasing")
        self._frames.append(frame)
        self._frames_seen += 1
        self._last_timestamp_ms = int(frame.timestamp_ms)
        self._last_frame_index = int(frame.frame_index)
        return self.ready

    push = append
    add = append

    @property
    def _effective_min_frames(self) -> int:
        if self.min_frames_for_prediction > 0:
            return min(self.min_frames_for_prediction, self.window_size)
        return self.window_size

    @property
    def ready(self) -> bool:
        effective_min = self._effective_min_frames
        if len(self._frames) < effective_min:
            return False
        # For the full-window case, preserve original exact stride semantics.
        if effective_min == self.window_size:
            return (self._frames_seen - self.window_size) % self.stride == 0
        # Early-prediction: fire on every stride step once min_frames reached.
        # At warm-up (len < window_size), fire on every stride step.
        # After full, continue on every stride step (same cadence).
        return (self._frames_seen - effective_min) % self.stride == 0

    @property
    def full(self) -> bool:
        return len(self._frames) == self.window_size

    @property
    def frames_seen(self) -> int:
        return self._frames_seen

    @property
    def target_timestamp_ms(self) -> int | None:
        return self._last_timestamp_ms

    def window(self) -> tuple[PoseFrame, ...]:
        if not self.full:
            raise RuntimeError(
                f"Sequence window is incomplete: {len(self._frames)}/{self.window_size} frames"
            )
        return tuple(self._frames)

    def padded_window(self) -> tuple[PoseFrame, ...]:
        """Return a full ``window_size`` tuple, padding the front if needed.

        When the buffer has fewer than ``window_size`` frames, the earliest
        available frame is repeated to fill the leading positions.  This is
        strictly causal: only data available at the current moment is used.
        If the buffer is already full, returns the same result as ``window()``.
        """
        frames = tuple(self._frames)
        n = len(frames)
        if n == 0:
            raise RuntimeError("padded_window() called on an empty buffer")
        if n >= self.window_size:
            return frames[-self.window_size :]
        pad_count = self.window_size - n
        return (frames[0],) * pad_count + frames

    snapshot = window
    get_window = window

    @property
    def is_ready(self) -> bool:
        return self.ready

    def available(self) -> tuple[PoseFrame, ...]:
        """Return all currently buffered frames, even before the window is full."""

        return tuple(self._frames)

    def clear(self) -> None:
        self._frames.clear()
        self._frames_seen = 0
        self._last_timestamp_ms = None
        self._last_frame_index = None

    reset = clear

    def __len__(self) -> int:
        return len(self._frames)

    def __getitem__(self, index: int | slice) -> PoseFrame | tuple[PoseFrame, ...]:
        values = tuple(self._frames)
        return values[index]

    def __iter__(self) -> Iterator[PoseFrame]:
        return iter(tuple(self._frames))


SequenceBuffer = CausalSequenceBuffer
