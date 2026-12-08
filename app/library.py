"""Song library: every song lives in its own folder under library/.

library/<song_id>/
    meta.json            title, source, status of each processing step
    source.<ext>         the original file (video or audio)
    audio/original.wav   full mix extracted from the source (44.1 kHz stereo)
    stems/vocals.wav     isolated singer
    stems/music.wav      everything except the singer (karaoke track)
    lyrics.json          timed lyrics (lines -> words with start/end)
    takes/<take_id>.wav  raw mic recordings, aligned to the song timeline
    takes/<take_id>.json take info (offset, start position, created)
    exports/             finished files
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "library"
LIBRARY.mkdir(exist_ok=True)

_lock = threading.RLock()


def slugify(text: str, max_len: int = 40) -> str:
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    text = re.sub(r"[\s_-]+", "-", text)
    return text[:max_len].strip("-") or "song"


def new_song_id(title: str) -> str:
    return f"{slugify(title)}-{uuid.uuid4().hex[:6]}"


def song_dir(song_id: str) -> Path:
    if not re.fullmatch(r"[\w-]+", song_id):
        raise ValueError("bad song id")
    d = LIBRARY / song_id
    if not d.is_dir():
        raise FileNotFoundError(song_id)
    return d


def create_song(title: str, source_kind: str, source_ref: str) -> str:
    song_id = new_song_id(title)
    d = LIBRARY / song_id
    for sub in ("audio", "stems", "takes", "exports"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    write_meta(song_id, {
        "id": song_id,
        "title": title,
        "source_kind": source_kind,
        "source_ref": source_ref,
        "created": time.time(),
        "language": "hi",
        "steps": {"import": "pending", "separate": "pending", "lyrics": "pending"},
    })
    return song_id


def read_meta(song_id: str) -> dict:
    with _lock:
        return json.loads((song_dir(song_id) / "meta.json").read_text(encoding="utf-8"))


def write_meta(song_id: str, meta: dict) -> None:
    with _lock:
        p = LIBRARY / song_id / "meta.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)


def update_meta(song_id: str, **changes) -> dict:
    with _lock:
        meta = read_meta(song_id)
        for k, v in changes.items():
            if k == "steps":
                meta.setdefault("steps", {}).update(v)
            else:
                meta[k] = v
        write_meta(song_id, meta)
        return meta


def set_step(song_id: str, step: str, status: str) -> None:
    update_meta(song_id, steps={step: status})


def source_file(song_id: str) -> Path | None:
    for p in song_dir(song_id).glob("source.*"):
        return p
    return None


def has_video(song_id: str) -> bool:
    return bool(read_meta(song_id).get("has_video"))


def list_songs() -> list[dict]:
    out = []
    for d in sorted(LIBRARY.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if (d / "meta.json").exists():
            try:
                meta = read_meta(d.name)
                meta["takes"] = len(list((d / "takes").glob("*.json")))
                out.append(meta)
            except Exception:
                continue
    return out


def delete_song(song_id: str) -> None:
    shutil.rmtree(song_dir(song_id))


# ---------- takes ----------

def list_takes(song_id: str) -> list[dict]:
    takes = []
    for p in (song_dir(song_id) / "takes").glob("*.json"):
        takes.append(json.loads(p.read_text(encoding="utf-8")))
    return sorted(takes, key=lambda t: t["created"], reverse=True)


def read_take(song_id: str, take_id: str) -> dict:
    if not re.fullmatch(r"[\w-]+", take_id):
        raise ValueError("bad take id")
    return json.loads((song_dir(song_id) / "takes" / f"{take_id}.json").read_text(encoding="utf-8"))


def write_take(song_id: str, take: dict) -> None:
    p = song_dir(song_id) / "takes" / f"{take['id']}.json"
    p.write_text(json.dumps(take, ensure_ascii=False, indent=2), encoding="utf-8")


def delete_take(song_id: str, take_id: str) -> None:
    d = song_dir(song_id) / "takes"
    for p in d.glob(f"{take_id}*"):
        p.unlink()
