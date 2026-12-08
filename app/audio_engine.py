"""Real-time play + record engine (native Windows audio through WASAPI).

How sync works
--------------
Playback and recording run in ONE full-duplex stream, so both share a single
sample clock and can never drift apart. Every recorded sample k therefore maps
exactly onto the song timeline:

    song_time(k) = start_sec + k / sr - latency

where `latency` is the round trip: music leaves the laptop, reaches her ears,
she sings, and the voice comes back in through the mic. The latency comes from
the calibration test (clicks played into the mic) or, if that was never run,
from the timestamps the audio driver reports. A manual Â± nudge per take is
also stored. The raw recording is never altered: alignment happens at
mix/export time, so the offset can always be changed later.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

from . import library
from .ffmpeg_util import NO_WINDOW

SETTINGS = library.ROOT / "settings.json"
DEFAULT_SETTINGS = {
    "input_device": None,      # device name; None = Windows default
    "output_device": None,
    "samplerate": 48000,
    "calibrated_latency_ms": None,
    "calibrated_for": None,    # "<in>|<out>" the calibration belongs to
    "exclusive": False,
}


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS.exists():
        s.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
    return s


def save_settings(s: dict) -> None:
    SETTINGS.write_text(json.dumps(s, indent=2), encoding="utf-8")


def _wasapi_index() -> int:
    for i, h in enumerate(sd.query_hostapis()):
        if "WASAPI" in h["name"]:
            return i
    return sd.default.hostapi


def list_devices() -> dict:
    sd._terminate(); sd._initialize()  # re-scan so hot-plugged mics (Yeti) show up
    api = _wasapi_index()
    h = sd.query_hostapis(api)
    ins, outs = [], []
    for i, d in enumerate(sd.query_devices()):
        if d["hostapi"] != api:
            continue
        entry = {"name": d["name"], "default": False, "samplerate": int(d["default_samplerate"])}
        if d["max_input_channels"] > 0:
            ins.append({**entry, "default": i == h["default_input_device"], "channels": d["max_input_channels"]})
        if d["max_output_channels"] > 0:
            outs.append({**entry, "default": i == h["default_output_device"], "channels": d["max_output_channels"]})
    return {"inputs": ins, "outputs": outs}


def _resolve(name: str | None, kind: str) -> int:
    api = _wasapi_index()
    h = sd.query_hostapis(api)
    devs = sd.query_devices()
    if name:
        for i, d in enumerate(devs):
            if d["hostapi"] == api and d["name"] == name and d[f"max_{kind}_channels"] > 0:
                return i
    # prefer a Yeti if one is plugged in
    for i, d in enumerate(devs):
        if d["hostapi"] == api and "yeti" in d["name"].lower() and d[f"max_{kind}_channels"] > 0:
            return i
    return h["default_input_device" if kind == "input" else "default_output_device"]


def _playback_file(song_id: str, stem: str, sr: int) -> Path:
    """The stem resampled (high quality) to the device rate, cached."""
    d = library.song_dir(song_id)
    out = d / "audio" / f"{stem}_{sr}.wav"
    src = d / "stems" / f"{stem}.wav"
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                        "-af", f"aresample={sr}:filter_size=64:cutoff=0.97", "-ac", "2",
                        "-c:a", "pcm_f32le", str(out)], check=True, creationflags=NO_WINDOW)
    return out


class Engine:
    def __init__(self):
        self.lock = threading.RLock()
        self.stream: sd.Stream | None = None
        self.mode = "idle"            # idle | singing | monitor | calibrating
        self.song_id: str | None = None
        self.sr = 48000
        self.start_sec = 0.0
        self.out_pos = 0              # frames sent to the device
        self.music: np.ndarray | None = None
        self.guide: np.ndarray | None = None
        self.music_gain = 1.0
        self.guide_gain = 0.0
        self.rec_chunks: list[np.ndarray] = []
        self.driver_latency: float | None = None
        self.peak = 0.0
        self.clipped = False
        self.t_started = 0.0
        self.error: str | None = None
        self.in_name = self.out_name = ""
        self._ended = threading.Event()

    # ---------------------------------------------------------- status
    def status(self) -> dict:
        lat = self.latency_seconds()
        heard = self.start_sec + self.out_pos / self.sr - (self.driver_out_latency or 0.0)
        p, self.peak = self.peak, self.peak * 0.6
        total = (len(self.music) / self.sr) if self.music is not None else 0
        return {
            "mode": self.mode, "song_id": self.song_id,
            "position": max(0.0, heard) if self.mode == "singing" else None,
            "duration": total, "level": float(p), "clipped": self.clipped,
            "latency_ms": round(lat * 1000, 1) if lat is not None else None,
            "latency_source": self.latency_source(),
            "error": self.error, "input": self.in_name, "output": self.out_name,
            "ended": self._ended.is_set(),
        }

    driver_out_latency: float | None = None

    def latency_source(self) -> str:
        s = load_settings()
        if s["calibrated_latency_ms"] is not None and s["calibrated_for"] == f"{self.in_name}|{self.out_name}":
            return "calibrated"
        return "driver"

    def latency_seconds(self) -> float | None:
        s = load_settings()
        if s["calibrated_latency_ms"] is not None and s["calibrated_for"] == f"{self.in_name}|{self.out_name}":
            return s["calibrated_latency_ms"] / 1000
        return self.driver_latency

    # ---------------------------------------------------------- stream
    def _open(self, callback):
        s = load_settings()
        i_dev, o_dev = _resolve(s["input_device"], "input"), _resolve(s["output_device"], "output")
        self.in_name, self.out_name = sd.query_devices(i_dev)["name"], sd.query_devices(o_dev)["name"]
        in_ch = min(2, sd.query_devices(i_dev)["max_input_channels"])
        extra = sd.WasapiSettings(exclusive=bool(s["exclusive"]))
        self.sr = int(s["samplerate"])
        self.driver_latency = None
        self.driver_out_latency = None
        stream = sd.Stream(samplerate=self.sr, blocksize=256, device=(i_dev, o_dev), channels=(in_ch, 2),
                           dtype="float32", latency="low", callback=callback, extra_settings=extra)
        in_lat, out_lat = stream.latency
        self.driver_latency = in_lat + out_lat
        self.driver_out_latency = out_lat
        return stream

    def _start(self, callback, mode: str) -> None:
        """Open + start the duplex stream. Some Windows audio drivers fail to start
        now and then, so retry a few times with a fresh PortAudio before giving up."""
        last = None
        for attempt in range(4):
            stream = None
            try:
                stream = self._open(callback)
                self.stream = stream
                self.mode = mode
                stream.start()
                return
            except Exception as e:  # noqa: BLE001
                last = e
                self.mode = "idle"
                self.stream = None
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(0.3 + 0.3 * attempt)
                try:
                    sd._terminate(); sd._initialize()
                except Exception:  # noqa: BLE001
                    pass
        self.error = str(last)
        raise RuntimeError("Couldn't start the microphone/headphones. Check that the mic is plugged in and not used "
                           f"by another app (Zoom, Teams…), then try again. Details: {last}")

    def _record_input(self, indata):
        mono = indata.mean(axis=1) if indata.shape[1] > 1 else indata[:, 0]
        self.rec_chunks.append(mono.copy())
        pk = float(np.abs(mono).max()) if len(mono) else 0.0
        if pk > self.peak:
            self.peak = pk
        if pk >= 0.995:
            self.clipped = True

    def _sing_cb(self, indata, outdata, frames, t, status):
        self._record_input(indata)
        a, b = self.out_pos, self.out_pos + frames
        n = len(self.music)
        chunk = np.zeros((frames, 2), dtype=np.float32)
        if a < n:
            m = self.music[a:min(b, n)] * self.music_gain
            if self.guide is not None and self.guide_gain > 0:
                m = m + self.guide[a:min(b, n)] * self.guide_gain
            chunk[: len(m)] = m
        elif a > n + int(self.sr * 1.5):  # ran 1.5 s past the end
            self._ended.set()
        outdata[:] = chunk
        self.out_pos = b

    _cache: dict = {}

    def _load(self, song_id: str, stem: str, sr: int) -> np.ndarray:
        """Keep the current song's tracks in memory so retakes start instantly."""
        p = _playback_file(song_id, stem, sr)
        key = (str(p), p.stat().st_mtime)
        if key not in self._cache:
            self._cache = {k: v for k, v in self._cache.items() if song_id in k[0]}  # keep only this song
            self._cache[key], _ = sf.read(p, dtype="float32", always_2d=True)
        return self._cache[key]

    # ---------------------------------------------------------- singing
    def start_singing(self, song_id: str, start_sec: float = 0.0, music_gain: float = 1.0,
                      guide_gain: float = 0.0) -> dict:
        with self.lock:
            self.stop_any()
            s = load_settings()
            sr = int(s["samplerate"])
            music = self._load(song_id, "music", sr)
            guide = self._load(song_id, "vocals", sr) if guide_gain > 0 else None
            a = int(max(0.0, start_sec) * sr)
            self.music = music[a:]
            self.guide = guide[a:] if guide is not None else None
            self.music_gain, self.guide_gain = float(music_gain), float(guide_gain)
            self.song_id, self.start_sec = song_id, a / sr
            self.out_pos, self.rec_chunks, self.peak, self.clipped = 0, [], 0.0, False
            self.error, self._measured = None, False
            self._ended.clear()
            self._start(self._sing_cb, "singing")
            self.t_started = time.time()
            return self.status()

    def stop_singing(self, keep: bool = True) -> dict | None:
        with self.lock:
            if self.mode != "singing":
                return None
            self._close()
            song_id = self.song_id
            rec = np.concatenate(self.rec_chunks) if self.rec_chunks else np.zeros(0, np.float32)
            self.rec_chunks = []
            self.mode = "idle"
            if not keep or len(rec) < self.sr * 1.0:
                return None
            take_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
            path = library.song_dir(song_id) / "takes" / f"{take_id}.wav"
            sf.write(path, rec, self.sr, subtype="FLOAT")
            lat = self.latency_seconds() or 0.0
            take = {
                "id": take_id, "created": time.time(), "song_id": song_id,
                "start_sec": self.start_sec, "samplerate": self.sr,
                "duration": len(rec) / self.sr,
                "latency_ms": round(lat * 1000, 2), "latency_source": self.latency_source(),
                "nudge_ms": 0.0, "clipped": self.clipped,
                "peak_db": round(20 * np.log10(max(1e-9, float(np.abs(rec).max()))), 1),
                "input": self.in_name, "output": self.out_name, "name": "",
            }
            library.write_take(song_id, take)
            return take

    # ---------------------------------------------------------- mic test
    def start_monitor(self) -> dict:
        """Open the mic (no music) just to show the level meter."""
        with self.lock:
            if self.mode == "singing":
                return self.status()
            self.stop_any()
            self.rec_chunks, self.peak, self.clipped, self.error = [], 0.0, False, None

            def cb(indata, outdata, frames, t, status):
                self._record_input(indata)
                self.rec_chunks.clear()
                outdata[:] = 0
            self.music = None
            self._start(cb, "monitor")
            return self.status()

    # ---------------------------------------------------------- calibration
    def calibrate(self) -> dict:
        """Play 8 clicks; the headphone cup must be held against the mic.
        Measures the true round trip (DAC -> air -> mic -> ADC)."""
        with self.lock:
            self.stop_any()
            s = load_settings()
            sr = int(s["samplerate"])
            interval, n_clicks, lead = int(0.5 * sr), 8, int(0.5 * sr)
            click = np.zeros(int(0.004 * sr), np.float32)
            click[:] = np.sin(2 * np.pi * 2000 * np.arange(len(click)) / sr) * np.hanning(len(click)) * 0.9
            sig = np.zeros(lead + interval * (n_clicks + 1), np.float32)
            for k in range(n_clicks):
                p = lead + k * interval
                sig[p:p + len(click)] = click
            self.music = np.stack([sig, sig], 1)
            self.guide, self.music_gain, self.guide_gain = None, 1.0, 0.0
            self.out_pos, self.rec_chunks, self.peak, self.clipped = 0, [], 0.0, False
            self._ended.clear()
            self._start(self._sing_cb, "calibrating")
        time.sleep(len(sig) / sr + 0.6)
        with self.lock:
            self._close()
            self.mode = "idle"
            rec = np.concatenate(self.rec_chunks) if self.rec_chunks else np.zeros(0, np.float32)
            self.rec_chunks = []
        # Matched filter per click: find each click's arrival in the recording.
        # All 8 must agree (within 2 ms) or the result is rejected, so a noisy
        # room or echo-cancelling mic can never save a wrong value.
        max_lag = int(0.45 * sr)
        lags, ratios = [], []
        for k in range(n_clicks):
            p = lead + k * interval
            seg = rec[p:p + max_lag + len(click)]
            if len(seg) < len(click) + 10:
                continue
            corr = np.abs(np.correlate(seg, click, mode="valid"))
            j = int(np.argmax(corr))
            lags.append(j)
            ratios.append(float(corr[j] / (np.median(corr) + 1e-12)))
        if len(lags) >= 6:
            med = float(np.median(lags))
            good = [l for l in lags if abs(l - med) <= 0.002 * sr]
        else:
            good = []
        confidence = float(np.median(ratios)) if ratios else 0.0
        if len(good) < 6 or confidence < 6:
            return {"ok": False, "confidence": round(confidence, 1), "lags_ms": [round(l / sr * 1000, 1) for l in lags],
                    "message": "Couldn't hear the clicks clearly. Hold one headphone ear-cup right against the front of the mic, "
                               "turn the headphone volume up a bit, keep the room quiet, and try again."}
        ms = float(np.mean(good)) / sr * 1000
        s = load_settings()
        s["calibrated_latency_ms"] = round(ms, 2)
        s["calibrated_for"] = f"{self.in_name}|{self.out_name}"
        save_settings(s)
        return {"ok": True, "latency_ms": round(ms, 1), "confidence": round(confidence, 1),
                "driver_estimate_ms": round((self.driver_latency or 0) * 1000, 1)}

    # ---------------------------------------------------------- shared
    def _close(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
            self.stream = None

    def stop_any(self):
        if self.mode == "singing":
            self.stop_singing(keep=False)
        self._close()
        self.mode = "idle"


engine = Engine()
