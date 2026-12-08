"""Tiny background job runner. One worker thread so heavy AI steps never fight
each other for the CPU; the UI polls job progress."""
from __future__ import annotations

import queue
import threading
import time
import traceback
import uuid
from typing import Callable

_jobs: dict[str, dict] = {}
_queue: "queue.Queue[tuple[str, Callable]]" = queue.Queue()
_lock = threading.Lock()


class Job:
    def __init__(self, job_id: str):
        self.id = job_id

    def progress(self, fraction: float | None = None, message: str | None = None):
        with _lock:
            j = _jobs[self.id]
            if fraction is not None:
                j["progress"] = max(0.0, min(1.0, fraction))
            if message is not None:
                j["message"] = message


def submit(kind: str, song_id: str | None, fn: Callable[[Job], object]) -> str:
    job_id = uuid.uuid4().hex[:10]
    with _lock:
        _jobs[job_id] = {
            "id": job_id, "kind": kind, "song_id": song_id, "status": "queued",
            "progress": 0.0, "message": "Waiting…", "error": None,
            "result": None, "created": time.time(),
        }
    _queue.put((job_id, fn))
    return job_id


def get(job_id: str) -> dict | None:
    with _lock:
        j = _jobs.get(job_id)
        return dict(j) if j else None


def active(song_id: str | None = None) -> list[dict]:
    with _lock:
        return [dict(j) for j in _jobs.values()
                if j["status"] in ("queued", "running") and (song_id is None or j["song_id"] == song_id)]


def recent(song_id: str) -> list[dict]:
    with _lock:
        js = [dict(j) for j in _jobs.values() if j["song_id"] == song_id]
    return sorted(js, key=lambda j: j["created"], reverse=True)[:10]


def _worker():
    while True:
        job_id, fn = _queue.get()
        with _lock:
            _jobs[job_id]["status"] = "running"
        try:
            result = fn(Job(job_id))
            with _lock:
                _jobs[job_id].update(status="done", progress=1.0, result=result,
                                     message=_jobs[job_id]["message"] if _jobs[job_id]["message"] != "Waiting…" else "Done")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            with _lock:
                _jobs[job_id].update(status="error", error=f"{type(e).__name__}: {e}", message="Failed")


threading.Thread(target=_worker, daemon=True, name="job-worker").start()
