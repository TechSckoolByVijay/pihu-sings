from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Callable

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", creationflags=NO_WINDOW, check=True,
    ).stdout
    return json.loads(out)


def duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def has_video_stream(path: Path) -> bool:
    for s in probe(path).get("streams", []):
        if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic", 0) == 0:
            return True
    return False


_TIME_RE = re.compile(r"out_time_us=(\d+)")


def run(args: list[str], total_seconds: float | None = None,
        on_progress: Callable[[float], None] | None = None) -> None:
    """Run ffmpeg, reporting progress (0..1) when total duration is known."""
    cmd = ["ffmpeg", "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-loglevel", "error", *args]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    assert proc.stdout
    for line in proc.stdout:
        m = _TIME_RE.match(line.strip())
        if m and total_seconds and on_progress:
            on_progress(min(1.0, int(m.group(1)) / 1e6 / total_seconds))
    err = proc.stderr.read() if proc.stderr else ""
    if proc.wait() != 0:
        out = Path(args[-1])
        if out.suffix and out.exists():
            out.unlink()  # never leave a broken half-written file behind
        raise RuntimeError(f"ffmpeg failed: {err.strip()[-800:]}")
