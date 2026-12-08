"""Timed lyrics: transcribe the isolated vocal track with Whisper (offline) to get
word-level timings, or align lyrics the user pasted to those timings.

lyrics.json = {
  "language": "hi", "source": "whisper-local" | "azure" | "pasted",
  "offset": 0.0,                         # global nudge in seconds (+ = later)
  "lines": [ {"words": [ {"w": "मोह", "r": "moh", "s": 12.30, "e": 12.80}, ... ]} ]
}
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

from dotenv import load_dotenv

from . import library, translit
from .ffmpeg_util import NO_WINDOW
from .jobs import Job

load_dotenv(library.ROOT / ".env")

WHISPER_MODEL = os.getenv("WHISPER_MODEL", "large-v3")
_whisper = None

MAX_WORDS_PER_LINE = 8
LINE_GAP_MIN = 0.45  # a pause this long (seconds) between words starts a new line


def lyrics_path(song_id: str) -> Path:
    return library.song_dir(song_id) / "lyrics.json"


def load(song_id: str) -> dict | None:
    p = lyrics_path(song_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save(song_id: str, data: dict) -> None:
    for line in data["lines"]:
        for w in line["words"]:
            w["r"] = translit.to_hinglish(w["w"])
            w["s"], w["e"] = round(float(w["s"]), 3), round(float(w["e"]), 3)
    data["lines"] = [l for l in data["lines"] if l["words"]]
    lyrics_path(song_id).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- whisper

def _get_whisper():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        kw = dict(device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 8)
        try:  # already downloaded: stay fully offline, no Hugging Face calls
            _whisper = WhisperModel(WHISPER_MODEL, local_files_only=True, **kw)
        except Exception:  # noqa: BLE001  first run: download it
            _whisper = WhisperModel(WHISPER_MODEL, **kw)
    return _whisper


def _vocals_16k(song_id: str) -> Path:
    """Mono 16 kHz copy of the isolated vocals, lightly cleaned, for recognition."""
    d = library.song_dir(song_id)
    out = d / "audio" / "vocals_16k.wav"
    if not out.exists():
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(d / "stems" / "vocals.wav"),
                        "-ac", "1", "-ar", "16000", "-af", "highpass=f=80,lowpass=f=7500", str(out)],
                       check=True, creationflags=NO_WINDOW)
    return out


def _local_words(song_id: str, language: str | None, job: Job) -> tuple[list[dict], str]:
    job.progress(0.03, f"Loading Whisper {WHISPER_MODEL} (first time downloads ~3 GB)…")
    model = _get_whisper()
    audio = _vocals_16k(song_id)
    duration = library.read_meta(song_id).get("duration") or 1
    lang = None if language in (None, "auto") else language
    # The input is already an isolated vocal track, so the voice detector is set
    # very permissive: soft, breathy singing must not be thrown away.
    kwargs = dict(word_timestamps=True, vad_filter=True,
                  vad_parameters={"threshold": 0.2, "min_silence_duration_ms": 1500, "speech_pad_ms": 600},
                  condition_on_previous_text=False, beam_size=5,
                  no_speech_threshold=0.75, log_prob_threshold=-1.5,
                  hallucination_silence_threshold=2.0, temperature=[0.0, 0.2, 0.4, 0.6])
    if lang == "hi":
        kwargs["initial_prompt"] = "गाने के बोल:"
    segments, info = model.transcribe(str(audio), language=lang, **kwargs)
    detected = info.language
    if lang is None and detected == "ur":  # Hindi songs often get detected as Urdu
        segments, info = model.transcribe(str(audio), language="hi", initial_prompt="गाने के बोल:",
                                          **{k: v for k, v in kwargs.items() if k != "initial_prompt"})
        detected = "hi"
    words = []
    for seg in segments:
        job.progress(0.1 + 0.85 * min(1.0, seg.end / duration), "Listening to the lyrics…")
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                words.append({"w": text, "s": w.start, "e": w.end, "seg": seg.id})
    return words, detected


def _azure_words(song_id: str, language: str | None, job: Job) -> tuple[list[dict], str]:
    from openai import AzureOpenAI
    job.progress(0.1, "Sending vocals to Azure OpenAI…")
    client = AzureOpenAI(api_key=os.environ["AZURE_OPENAI_API_KEY"],
                         azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
                         api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-06-01"))
    d = library.song_dir(song_id)
    with tempfile.TemporaryDirectory() as tmp:
        mp3 = Path(tmp) / "vocals.mp3"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(_vocals_16k(song_id)),
                        "-b:a", "64k", str(mp3)], check=True, creationflags=NO_WINDOW)
        with open(mp3, "rb") as f:
            r = client.audio.transcriptions.create(
                model=os.environ.get("AZURE_OPENAI_WHISPER_DEPLOYMENT", "whisper"), file=f,
                response_format="verbose_json", timestamp_granularities=["word", "segment"],
                language=None if language in (None, "auto") else language)
    words = []
    seg_bounds = [(s.start, s.id) for s in (r.segments or [])]
    for w in r.words or []:
        seg = max([sid for st, sid in seg_bounds if st <= w.start] or [0])
        words.append({"w": w.word.strip(), "s": w.start, "e": w.end, "seg": seg})
    return words, (r.language or language or "hi")[:2]


def azure_available() -> bool:
    return bool(os.getenv("AZURE_OPENAI_API_KEY") and os.getenv("AZURE_OPENAI_ENDPOINT")
                and os.getenv("AZURE_OPENAI_WHISPER_DEPLOYMENT"))


def _group_lines(words: list[dict]) -> list[dict]:
    """Break into lines where the singer breathes. A long line is split at its
    biggest internal pause so lines stay readable on screen."""
    phrases, cur = [], []
    for w in words:
        if cur and w["s"] - cur[-1]["e"] > LINE_GAP_MIN:
            phrases.append(cur)
            cur = []
        cur.append({"w": w["w"], "s": w["s"], "e": w["e"]})
    if cur:
        phrases.append(cur)

    def split(p):
        if len(p) <= MAX_WORDS_PER_LINE:
            return [p]
        gaps = [(p[i + 1]["s"] - p[i]["e"], i) for i in range(2, len(p) - 3)] or [(0, len(p) // 2 - 1)]
        _, i = max(gaps)
        return split(p[: i + 1]) + split(p[i + 1:])

    lines = []
    for p in phrases:
        for part in split(p):
            # merge a lone 1-word fragment into the previous line when they're close
            if lines and len(part) == 1 and part[0]["s"] - lines[-1]["words"][-1]["e"] < 1.0 \
                    and len(lines[-1]["words"]) < MAX_WORDS_PER_LINE:
                lines[-1]["words"].extend(part)
            else:
                lines.append({"words": part})
    return lines


def regroup(song_id: str) -> None:
    """Rebuild lines from the stored recognition without re-running Whisper."""
    rec = json.loads((library.song_dir(song_id) / "audio" / "recognized_words.json").read_text(encoding="utf-8"))
    old = load(song_id) or {}
    save(song_id, {"language": old.get("language", "hi"), "source": old.get("source", "whisper-local"),
                   "offset": old.get("offset", 0.0), "lines": _group_lines(rec)})


def transcribe(song_id: str, job: Job, engine: str = "local", language: str | None = "auto") -> None:
    library.set_step(song_id, "lyrics", "running")
    if engine == "azure":
        words, lang = _azure_words(song_id, language, job)
    else:
        words, lang = _local_words(song_id, language, job)
    if lang == "ur":
        lang = "hi"
    # keep the raw recognition: pasted lyrics are aligned against it later
    (library.song_dir(song_id) / "audio" / "recognized_words.json").write_text(
        json.dumps(words, ensure_ascii=False), encoding="utf-8")
    save(song_id, {"language": lang, "source": f"whisper-{engine}", "offset": 0.0, "lines": _group_lines(words)})
    library.update_meta(song_id, language=lang, steps={"lyrics": "done"})


# ---------------------------------------------------------------- pasted lyrics

def align_pasted(song_id: str, text: str) -> dict:
    """Give each word of the pasted lyrics a time by aligning it, letter by letter,
    with what Whisper heard. Unmatched words are spread evenly between neighbours."""
    rec_path = library.song_dir(song_id) / "audio" / "recognized_words.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.exists() else []
    duration = library.read_meta(song_id).get("duration") or 240

    # recognised words -> one long letter string with a time per letter
    r_chars, r_times = [], []
    for w in rec:
        n = translit.normalize_for_match(w["w"])
        for k, ch in enumerate(n):
            r_chars.append(ch)
            r_times.append(w["s"] + (w["e"] - w["s"]) * (k + 0.5) / max(1, len(n)))
    r_str = "".join(r_chars)

    lines_words = [[w for w in re.split(r"\s+", line.strip()) if w]
                   for line in text.splitlines() if line.strip()]
    flat = [w for lw in lines_words for w in lw]
    p_chars, owner = [], []
    for i, w in enumerate(flat):
        n = translit.normalize_for_match(w)
        p_chars.extend(n)
        owner.extend([i] * len(n))
    p_str = "".join(p_chars)

    times: list[list[float]] = [[] for _ in flat]
    sm = SequenceMatcher(None, p_str, r_str, autojunk=False)
    for a, b, size in sm.get_matching_blocks():
        if size < 2:
            continue
        for k in range(size):
            times[owner[a + k]].append(r_times[b + k])

    starts: list[float | None] = [None] * len(flat)
    ends: list[float | None] = [None] * len(flat)
    last = -1.0
    for i, t in enumerate(times):
        t = sorted(x for x in t if x >= last)  # keep things moving forward in time
        if t:
            starts[i], ends[i] = t[0], t[-1]
            last = t[-1]
    _fill_gaps(starts, ends, duration)

    out_lines, i = [], 0
    for lw in lines_words:
        words = []
        for w in lw:
            s = starts[i]
            e = max(ends[i], s + 0.15)
            words.append({"w": w, "s": s, "e": e})
            i += 1
        out_lines.append({"words": words})
    # pad word ends out to the next word's start, which makes highlighting smoother
    flat_out = [w for l in out_lines for w in l["words"]]
    for a, b in zip(flat_out, flat_out[1:]):
        if b["s"] - a["e"] < 0.6:
            a["e"] = max(a["e"], b["s"] - 0.02)
    lang = "hi" if translit.is_devanagari(text) else library.read_meta(song_id).get("language", "en")
    data = {"language": lang, "source": "pasted", "offset": 0.0, "lines": out_lines}
    save(song_id, data)
    library.update_meta(song_id, steps={"lyrics": "done"})
    return data


def _fill_gaps(starts, ends, duration):
    n = len(starts)
    i = 0
    while i < n:
        if starts[i] is not None:
            i += 1
            continue
        j = i
        while j < n and starts[j] is None:
            j += 1
        left = ends[i - 1] if i > 0 else (max(0.0, starts[j] - 2.0 * (j - i)) if j < n else 0.0)
        right = starts[j] if j < n else min(duration, left + 0.5 * (j - i) + 0.5)
        step = max(0.05, (right - left) / (j - i + 1))
        for k in range(i, j):
            starts[k] = left + step * (k - i + 1) - step * 0.5
            ends[k] = starts[k] + step * 0.9
        i = j
