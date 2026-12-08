"""Frame sources for live monitoring, with safe source resolution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from fallguard.config import LiveConfig

VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v"}
NETWORK_PREFIXES = ("rtsp://", "http://", "https://")


class SourceNotAllowed(ValueError):
    """The requested source is outside what the server is configured to open."""


class SourceUnavailable(RuntimeError):
    """The source is allowed but could not be opened."""


@dataclass(frozen=True, slots=True)
class ResolvedSource:
    kind: str  # camera | file | network
    value: int | str

    @property
    def label(self) -> str:
        if self.kind == "camera":
            return f"camera:{self.value}"
        if self.kind == "file":
            return f"file:{Path(str(self.value)).name}"
        return "network-stream"


class FrameSource(Protocol):
    fps: float | None

    def read(self) -> tuple[bool, np.ndarray | None]: ...

    def release(self) -> None: ...


class OpenCVSource:
    def __init__(self, source: ResolvedSource) -> None:
        import cv2

        self._capture = cv2.VideoCapture(source.value)
        if not self._capture.isOpened():
            self._capture.release()
            raise SourceUnavailable(f"Could not open {source.label}")
        fps = float(self._capture.get(cv2.CAP_PROP_FPS))
        self.fps: float | None = fps if np.isfinite(fps) and fps > 0 else None

    def read(self) -> tuple[bool, np.ndarray | None]:
        ok, frame = self._capture.read()
        return bool(ok), frame if ok else None

    def release(self) -> None:
        self._capture.release()


def open_source(source: ResolvedSource) -> FrameSource:
    return OpenCVSource(source)


def resolve_source(
    spec: str | int,
    config: LiveConfig,
    *,
    base_dir: Path | None = None,
) -> ResolvedSource:
    """Validate a user-provided source against the live-monitoring policy.

    * a non-negative integer selects a local camera;
    * a video file must live under one of ``allowed_video_dirs`` (no traversal);
    * network streams are refused unless ``allow_network_sources`` is enabled.
    """

    text = str(spec).strip()
    if not text:
        raise SourceNotAllowed("A source is required")
    if text.isdigit():
        return ResolvedSource("camera", int(text))
    if text.lower().startswith(NETWORK_PREFIXES):
        if not config.allow_network_sources:
            raise SourceNotAllowed("Network sources are disabled (live.allow_network_sources)")
        return ResolvedSource("network", text)

    root = base_dir or Path.cwd()
    candidate = Path(text)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    allowed = [(root / directory).resolve() for directory in config.allowed_video_dirs]
    if not any(resolved.is_relative_to(directory) for directory in allowed):
        raise SourceNotAllowed("Video file is outside the allowed directories")
    if resolved.suffix.lower() not in VIDEO_SUFFIXES:
        raise SourceNotAllowed("Unsupported video type")
    if not resolved.is_file():
        raise SourceNotAllowed("Video file not found")
    return ResolvedSource("file", str(resolved))


def list_video_files(config: LiveConfig, *, base_dir: Path | None = None) -> list[dict[str, Any]]:
    """Files that ``resolve_source`` would accept, for the dashboard picker."""

    root = base_dir or Path.cwd()
    videos: list[dict[str, Any]] = []
    for directory in config.allowed_video_dirs:
        folder = (root / directory).resolve()
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES:
                relative = path.resolve().relative_to(root.resolve()).as_posix()
                videos.append({"name": path.name, "path": relative})
    return videos
