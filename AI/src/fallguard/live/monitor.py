"""Background live-monitoring session: frames -> pose -> model -> alerts -> dashboard."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from fallguard.config import AppConfig
from fallguard.db.telemetry import AFTER_MS, sample_from_status
from fallguard.inference.evidence import save_snapshot
from fallguard.inference.pipeline import (
    FrameInference,
    InferencePipeline,
    event_to_dict,
)
from fallguard.inference.state_machine import FallStateMachine
from fallguard.live.hub import EventHub
from fallguard.live.sources import FrameSource, ResolvedSource, open_source
from fallguard.notifications.healthguard import attach_context

LOGGER = logging.getLogger(__name__)

IDLE, RUNNING, ENDED, STOPPED, ERROR = "idle", "running", "ended", "stopped", "error"


class SessionBusy(RuntimeError):
    """A live session is already running."""


class LiveMonitor:
    """Runs one live session at a time on a background thread."""

    def __init__(
        self,
        *,
        config: AppConfig,
        classifier: Any,
        pose_factory: Callable[[], Any],
        window_adapter: Callable[..., Any] | None,
        store: Any,
        alerts: Any,
        hub: EventHub,
        snapshot_dir: Path,
        source_opener: Callable[[ResolvedSource], FrameSource] = open_source,
    ) -> None:
        self.config = config
        self.classifier = classifier
        self.pose_factory = pose_factory
        self.window_adapter = window_adapter
        self.store = store
        self.alerts = alerts
        self.hub = hub
        self.snapshot_dir = snapshot_dir
        self._open_source = source_opener
        self._lock = threading.Lock()
        self._frame_ready = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._executor: ThreadPoolExecutor | None = None
        self._jpeg: bytes | None = None
        self._frame_seq = 0
        self._info: dict[str, Any] = {"state": IDLE}

    # -- public API ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict[str, Any]:
        with self._lock:
            info = dict(self._info)
        info["running"] = self.running
        return info

    def latest_jpeg(self) -> bytes | None:
        return self._jpeg

    def start(
        self,
        source: ResolvedSource,
        *,
        camera_id: str,
        person_id: str | None = None,
        crop_right_half: bool = False,
        loop: bool = False,
        realtime: bool = True,
        notification_context: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self.running:
                raise SessionBusy("A live session is already running")
            capture = self._open_source(source)  # raises SourceUnavailable
            self._stop_event.clear()
            self.hub.reset()
            self._jpeg = None
            self._info = {
                "state": RUNNING,
                "source": source.label,
                "kind": source.kind,
                "camera_id": camera_id,
                "person_id": person_id,
                "urfd_preview": crop_right_half,
                "loop": loop,
                "frames": 0,
                "started_at": datetime.now(UTC).isoformat(),
                "error": None,
            }
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fg-alert")
            self._thread = threading.Thread(
                target=self._run,
                args=(capture, source, camera_id, person_id, crop_right_half, loop, realtime, notification_context),
                name="fg-live-monitor",
                daemon=True,
            )
            self._thread.start()
        self.hub.publish({"type": "session", **self.status()})
        return self.status()

    def stop(self, timeout: float = 10.0) -> dict[str, Any]:
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return self.status()

    def join(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def wait_for_frame(self, last_seq: int, timeout: float = 1.0) -> tuple[int, bytes | None]:
        """Block until a frame newer than ``last_seq`` exists (or the session ends)."""

        with self._frame_ready:
            self._frame_ready.wait_for(
                lambda: self._frame_seq > last_seq or not self.running, timeout
            )
            return self._frame_seq, self._jpeg

    # -- worker ---------------------------------------------------------------------
    def _run(
        self,
        capture: FrameSource,
        source: ResolvedSource,
        camera_id: str,
        person_id: str | None,
        crop_right_half: bool,
        loop: bool,
        realtime: bool,
        notification_context: str | None = None,
    ) -> None:
        import cv2

        settings = self.config
        pose = self.pose_factory()
        pipeline = InferencePipeline(
            classifier=self.classifier,
            pose_estimator=pose,
            state_machine=FallStateMachine(settings.event_detection),
            window_size=settings.data.window_size,
            stride=settings.data.stride,
            min_frames_for_prediction=settings.event_detection.min_frames_for_prediction,
            window_adapter=self.window_adapter,
        )
        target_fps = float(settings.data.target_fps)
        sample_interval_ms = 1000.0 / target_fps
        encode_params = [cv2.IMWRITE_JPEG_QUALITY, settings.live.jpeg_quality]
        min_stream_gap = 1.0 / settings.live.stream_max_fps
        last_stream = 0.0
        handled: set[str] = set()
        telemetry = _Telemetry()
        final_state = ENDED
        error: str | None = None
        try:
            fps = capture.fps or target_fps
            frame_index = 0
            sampled = 0
            origin = time.perf_counter()
            next_sample_ms = 0.0
            last_timestamp_ms: int | None = None
            while not self._stop_event.is_set():
                ok, frame = capture.read()
                if not ok or frame is None:
                    if loop and source.kind == "file":
                        capture.release()
                        capture = self._open_source(source)
                        pipeline.reset()
                        handled.clear()
                        frame_index, next_sample_ms = 0, 0.0
                        last_timestamp_ms = None
                        origin = time.perf_counter()
                        continue
                    break
                if source.kind == "file":
                    timestamp_ms = int(round(frame_index * 1000.0 / fps))
                    if realtime:
                        delay = origin + frame_index / fps - time.perf_counter()
                        if delay > 0 and self._stop_event.wait(delay):
                            break
                else:
                    timestamp_ms = int((time.perf_counter() - origin) * 1000)
                frame_index += 1
                if timestamp_ms < next_sample_ms:
                    continue
                next_sample_ms += sample_interval_ms
                if next_sample_ms <= timestamp_ms:
                    next_sample_ms = timestamp_ms + 1.0
                if last_timestamp_ms is not None and timestamp_ms <= last_timestamp_ms:
                    timestamp_ms = last_timestamp_ms + 1
                last_timestamp_ms = timestamp_ms
                if crop_right_half:
                    frame = np.ascontiguousarray(frame[:, frame.shape[1] // 2 :])
                result = pipeline.process_frame(frame, sampled, timestamp_ms)
                sampled += 1
                canvas = pipeline.annotate_frame(frame, result)
                status = self._status_message(result, pipeline, camera_id, person_id, sampled)
                self._handle_events(result, canvas, camera_id, person_id, source, handled, telemetry, notification_context)
                self._record_telemetry(status, telemetry)
                self.hub.publish(status)
                now = time.perf_counter()
                if now - last_stream >= min_stream_gap or sampled == 1:
                    ok_jpeg, encoded = cv2.imencode(".jpg", canvas, encode_params)
                    if ok_jpeg:
                        last_stream = now
                        with self._frame_ready:
                            self._jpeg = encoded.tobytes()
                            self._frame_seq += 1
                            self._frame_ready.notify_all()
                with self._lock:
                    self._info["frames"] = sampled
            if self._stop_event.is_set():
                final_state = STOPPED
        except Exception as exc:  # noqa: BLE001 - surfaced to the dashboard, never raised
            LOGGER.exception("Live session failed")
            final_state, error = ERROR, str(exc)
        finally:
            capture.release()
            close = getattr(pose, "close", None)
            if callable(close):
                close()
            if self._executor is not None:
                self._executor.shutdown(wait=True)
            with self._lock:
                self._info["state"] = final_state
                self._info["error"] = error
            self.hub.publish({"type": "session", **self.status(), "running": False})
            with self._frame_ready:
                self._frame_ready.notify_all()

    # -- helpers --------------------------------------------------------------------
    def _status_message(
        self,
        result: FrameInference,
        pipeline: InferencePipeline,
        camera_id: str,
        person_id: str | None,
        frames: int,
    ) -> dict[str, Any]:
        message: dict[str, Any] = {
            "type": "status",
            "timestamp_ms": int(result.timestamp_ms),
            "frame_index": int(result.frame_index),
            "frames": frames,
            "camera_id": camera_id,
            "person_id": person_id,
            "pose_detected": result.pose is not None,
            "state": "WARMING_UP",
            "risk_level": "LOW",
            # Only frames that produced a new prediction feed the history chart.
            "fresh": result.prediction is not None,
        }
        # Between strided predictions keep showing the latest verified state
        # instead of flickering back to "warming up".
        prediction = result.prediction or pipeline.latest_prediction
        event = result.event or pipeline.latest_event
        if prediction is not None and event is not None:
            meta = event.metadata
            message.update(
                {
                    "state": event.state.value,
                    "risk_level": event.risk_level.value,
                    "event_id": event.event_id,
                    "fall_probability": float(prediction.fall_probability),
                    "smoothed_fall_probability": float(meta.get("smoothed_fall_probability", 0.0)),
                    "posture": prediction.posture.name,
                    "activity": meta.get("activity"),
                    "activity_probability": meta.get("activity_probability"),
                    "activity_context": meta.get("activity_context"),
                    "inactive_seconds": float(event.inactive_seconds),
                    "pose_quality": meta.get("pose_quality"),
                    "pose_motion": meta.get("pose_motion"),
                    "risk_score": meta.get("risk_score"),
                    "risk_band": meta.get("risk_band"),
                    "risk_factors": meta.get("risk_factors", []),
                    "explanation": meta.get("explanation", []),
                    "model_version": prediction.model_version,
                    "latency_ms": float(prediction.latency_ms),
                }
            )
        return message

    def _handle_events(
        self,
        result: FrameInference,
        canvas: np.ndarray,
        camera_id: str,
        person_id: str | None,
        source: ResolvedSource,
        handled: set[str],
        telemetry: _Telemetry,
        notification_context: str | None = None,
    ) -> None:
        event = result.event
        if event is None or event.event_id is None or result.prediction is None:
            return
        if not event.metadata.get("state_changed"):
            return
        record = event_to_dict(event)
        attach_context(record, notification_context)
        record.update(
            {
                "camera_id": camera_id,
                "person_id": person_id,
                "source": source.label,
                "fall_probability": float(result.prediction.fall_probability),
            }
        )
        if event.metadata.get("just_confirmed") and event.event_id not in handled:
            handled.add(event.event_id)
            snapshot: Path | None = None
            try:
                snapshot = save_snapshot(
                    canvas, self.snapshot_dir / f"{_safe_name(event.event_id)}.jpg"
                )
                record["metadata"] = {**record["metadata"], "snapshot_path": str(snapshot)}
            except (OSError, RuntimeError, ValueError):
                LOGGER.warning("Could not save live snapshot for %s", event.event_id)
            stored = self.store.upsert_event(record)
            telemetry.start(event.event_id, int(event.timestamp_ms))
            if self._executor is not None:
                self._executor.submit(self._persist_samples, event.event_id, telemetry.before_snapshot())
                self._executor.submit(self._deliver, stored, snapshot)
        elif event.state.value == "RECOVERED" and event.event_id in handled:
            previous = self.store.get_event(event.event_id) or {}
            record["metadata"] = {
                **record["metadata"],
                **({"snapshot_path": previous["metadata"]["snapshot_path"]}
                   if previous.get("metadata", {}).get("snapshot_path") else {}),
            }
            self.store.upsert_event(record)
            if self._executor is not None:
                self._executor.submit(self.alerts.notify_recovered, event.event_id)

    def _record_telemetry(self, status: dict[str, Any], telemetry: _Telemetry) -> None:
        """Keep a rolling window of samples and stream them to the active event's rows."""

        sample = sample_from_status(status)
        if sample is None:
            return
        telemetry.add(sample)
        event_id = telemetry.active_event_for(sample["t_ms"])
        if event_id is not None and self._executor is not None:
            self._executor.submit(self._persist_samples, event_id, [sample])

    def _persist_samples(self, event_id: str, samples: list[dict[str, Any]]) -> None:
        recorder = getattr(self.store, "record_samples", None)
        if recorder is None or not samples:
            return
        try:
            recorder(event_id, samples)
        except Exception:  # noqa: BLE001 - telemetry must never stop monitoring
            LOGGER.exception("Could not store telemetry for %s", event_id)

    def _deliver(self, stored: dict[str, Any], snapshot: Path | None) -> None:
        try:
            self.alerts.notify_confirmed(stored, snapshot=snapshot)
        except Exception:  # noqa: BLE001 - delivery must never stop monitoring
            LOGGER.exception("Alert delivery failed for %s", stored.get("event_id"))


class _Telemetry:
    """Rolling buffer of recent samples plus the event that is currently being recorded."""

    BUFFER = 400  # about 100 s at the usual 4 predictions per second

    def __init__(self) -> None:
        self._samples: list[dict[str, Any]] = []
        self._event_id: str | None = None
        self._until_ms = 0

    def add(self, sample: dict[str, Any]) -> None:
        self._samples.append(sample)
        if len(self._samples) > self.BUFFER:
            del self._samples[: len(self._samples) - self.BUFFER]

    def start(self, event_id: str, confirmed_ms: int) -> None:
        self._event_id = event_id
        self._until_ms = confirmed_ms + AFTER_MS

    def before_snapshot(self) -> list[dict[str, Any]]:
        return list(self._samples)

    def active_event_for(self, t_ms: int) -> str | None:
        if self._event_id is not None and t_ms > self._until_ms:
            self._event_id = None
        return self._event_id


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in value)[:120] or "event"
