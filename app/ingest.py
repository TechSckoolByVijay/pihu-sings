"""Bring a song into the library: from a URL (yt-dlp) or a local file."""
from __future__ import annotations

import shutil
from pathlib import Path

from . import ffmpeg_util, library
from .jobs import Job


def _extract_audio(song_id: str, src: Path, job: Job) -> None:
    d = library.song_dir(song_id)
    dur = ffmpeg_util.duration(src)
    job.progress(0.9, "Extracting audio…")
    ffmpeg_util.run(["-i", str(src), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le",
                     str(d / "audio" / "original.wav")])
    library.update_meta(song_id, duration=dur, has_video=ffmpeg_util.has_video_stream(src),
                        steps={"import": "done"})


def import_file(song_id: str, path: Path, job: Job, move: bool = False) -> None:
    library.set_step(song_id, "import", "running")
    d = library.song_dir(song_id)
    dest = d / f"source{path.suffix.lower()}"
    job.progress(0.1, "Copying file…")
    (shutil.move if move else shutil.copy2)(str(path), dest)
    _extract_audio(song_id, dest, job)


def import_url(song_id: str, url: str, job: Job) -> None:
    import yt_dlp

    library.set_step(song_id, "import", "running")
    d = library.song_dir(song_id)

    def hook(s):
        if s.get("status") == "downloading":
            total = s.get("total_bytes") or s.get("total_bytes_estimate") or 0
            if total:
                job.progress(0.85 * s.get("downloaded_bytes", 0) / total, "Downloading…")
        elif s.get("status") == "finished":
            job.progress(0.86, "Download finished, merging…")

    opts = {
        # best video up to 1080p + best audio; fall back to best single file
        "format": "bv*[height<=1080]+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(d / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    title = info.get("title") or "Song"
    library.update_meta(song_id, title=title, source_url=url)
    src = library.source_file(song_id)
    if not src:
        raise RuntimeError("Download finished but no file was found")
    _extract_audio(song_id, src, job)
