"""Make OpenCV's annotated MP4 output playable in web browsers."""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def prepare_browser_video(path: Path) -> bool:
    """Atomically replace MPEG-4 Part 2 with H.264, preserving the original on failure."""
    ffmpeg = shutil.which("ffmpeg")
    if not path.is_file() or ffmpeg is None:
        return False
    destination = path.with_name(path.stem + ".browser.mp4")
    try:
        subprocess.run(
            [ffmpeg, "-nostdin", "-y", "-v", "error", "-i", str(path), "-an",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", str(destination)],
            check=True, capture_output=True, timeout=180,
        )
        destination.replace(path)
        return True
    except (OSError, subprocess.SubprocessError):
        logger.warning("Could not prepare browser playback for %s", path.name)
        return False
    finally:
        destination.unlink(missing_ok=True)
