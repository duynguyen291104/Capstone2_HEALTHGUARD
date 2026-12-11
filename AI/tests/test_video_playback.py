import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from fallguard.api.video_playback import prepare_browser_video


def test_browser_video_is_h264_and_readable(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is not installed")
    path = tmp_path / "annotated.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 20, (64, 48))
    for _ in range(5):
        writer.write(np.zeros((48, 64, 3), dtype=np.uint8))
    writer.release()
    assert prepare_browser_video(path)
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name", "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    )
    assert result.stdout.strip() == "h264"
    capture = cv2.VideoCapture(str(path))
    assert capture.read()[0]
    capture.release()


def test_missing_ffmpeg_preserves_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "annotated.mp4"
    path.write_bytes(b"original")
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert not prepare_browser_video(path)
    assert path.read_bytes() == b"original"
