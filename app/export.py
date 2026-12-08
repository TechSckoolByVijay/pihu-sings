"""Mixing and exporting.

Audio exports: mix (voice + music), voice only, music only, as WAV (lossless,
24-bit) or MP3 (320 kbps).
Video exports (MP4, H.264 + AAC 320k, 1080p30, +faststart: what YouTube
recommends): background = big karaoke lyrics on a plain colour, or the original
video; audio = mix, voice only or music only.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import ffmpeg_util, library, lyrics
from .jobs import Job

W, H = 1920, 1080

VOICE_FX = {
    "raw": "",
    # clean-up + gentle compression + presence; no reverb
    "clean": "highpass=f=75,afftdn=nr=8:nf=-55:tn=1,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2,"
             "equalizer=f=250:t=q:w=1:g=-2,equalizer=f=3500:t=q:w=1.2:g=2",
    # clean + a light room reverb
    "studio": "highpass=f=75,afftdn=nr=8:nf=-55:tn=1,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2,"
              "equalizer=f=250:t=q:w=1:g=-2,equalizer=f=3500:t=q:w=1.2:g=2,"
              "aecho=0.9:0.6:45|79|113:0.22|0.15|0.10",
    # clean + a bigger hall
    "hall": "highpass=f=75,afftdn=nr=8:nf=-55:tn=1,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2,"
            "equalizer=f=250:t=q:w=1:g=-2,equalizer=f=3500:t=q:w=1.2:g=2,"
            "aecho=0.9:0.7:60|113|167|229:0.28|0.20|0.14|0.09",
}


def _range(song_id: str, take: dict) -> tuple[float, float]:
    """Part of the song timeline the take covers."""
    dur = library.read_meta(song_id).get("duration") or 0
    lat = take["latency_ms"] / 1000
    a = take["start_sec"]
    b = min(dur, take["start_sec"] + take["duration"] - lat)
    return a, max(a + 1, b)


def _voice_chain(take: dict, fx: str, gain_db: float, a: float) -> str:
    """Trim/delay the raw recording so sample 0 sits at song time `a`."""
    shift = take["start_sec"] - take["latency_ms"] / 1000 + take.get("nudge_ms", 0) / 1000 - a
    parts = []
    if shift < 0:
        parts.append(f"atrim=start={-shift:.5f},asetpts=PTS-STARTPTS")
    elif shift > 0:
        parts.append(f"adelay={shift * 1000:.2f}:all=1")
    parts.append("aresample=48000:filter_size=64:cutoff=0.97")
    if VOICE_FX.get(fx):
        parts.append(VOICE_FX[fx])
    parts.append(f"volume={gain_db:.1f}dB")
    return ",".join(parts)


def _audio_graph(song_id: str, take: dict, content: str, opts: dict, vi: int, mi: int) -> tuple[str, float]:
    """Returns (filter graph ending in [aout], output duration)."""
    a, b = _range(song_id, take)
    length = b - a
    music = (f"[{mi}:a]atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS,"
             f"aresample=48000:filter_size=64:cutoff=0.97,volume={opts.get('music_db', 0):.1f}dB")
    voice = f"[{vi}:a]" + _voice_chain(take, opts.get("fx", "studio"), opts.get("voice_db", 0), a)
    master = f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,atrim=end={length:.4f}"
    if content == "voice":
        g = f"{voice},pan=stereo|c0=c0|c1=c0,{master}[aout]"
    elif content == "music":
        g = f"{music},{master}[aout]"
    else:
        g = (f"{voice},pan=stereo|c0=c0|c1=c0[v];{music}[m];"
             f"[m][v]amix=inputs=2:normalize=0:duration=first,{master}[aout]")
    return g, length


# ------------------------------------------------------------ lyrics video (ASS)

def _ass_time(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(t: str) -> str:
    return t.replace("\\", "").replace("{", "(").replace("}", ")")


def _karaoke_text(words: list[dict], show_from: float, key: str) -> str:
    out, cursor = [], show_from
    for i, w in enumerate(words):
        if w["s"] > cursor:
            out.append(f"{{\\k{round((w['s'] - cursor) * 100)}}}")
            cursor = w["s"]
        end = words[i + 1]["s"] if i + 1 < len(words) else w["e"]
        end = max(end, w["s"] + 0.05)
        out.append(f"{{\\kf{round((end - cursor) * 100)}}}{_esc(w[key])} ")
        cursor = end
    return "".join(out).rstrip()


def build_ass(song_id: str, a: float, b: float, title: str, credit: str) -> str:
    data = lyrics.load(song_id) or {"lines": [], "offset": 0}
    off = data.get("offset", 0.0)
    hindi = any(any("ऀ" <= ch <= "ॿ" for w in l["words"] for ch in w["w"]) for l in data["lines"])
    lines = []
    for l in data["lines"]:
        ws = [{**w, "s": w["s"] + off - a, "e": w["e"] + off - a} for w in l["words"]]
        if ws and ws[-1]["e"] > 0 and ws[0]["s"] < b - a:
            lines.append(ws)

    # colours are &HAABBGGRR
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,Nirmala UI,92,&H0040D8FF,&H00FFFFFF,&H00301A10,&H80000000,1,0,0,0,100,100,0,0,1,4,2,5,80,80,0,1
Style: Roman,Segoe UI,62,&H0040D8FF,&H00E8E8E8,&H00301A10,&H80000000,1,0,0,0,100,100,0,0,1,3,2,5,80,80,0,1
Style: Next,Nirmala UI,56,&H00B4A8A0,&H00B4A8A0,&H00301A10,&H80000000,0,0,0,0,100,100,0,0,1,2,0,5,80,80,0,1
Style: NextRoman,Segoe UI,42,&H00968A84,&H00968A84,&H00301A10,&H80000000,0,1,0,0,100,100,0,0,1,2,0,5,80,80,0,1
Style: Title,Segoe UI,70,&H00FFFFFF,&H00FFFFFF,&H00301A10,&H80000000,1,0,0,0,100,100,0,0,1,3,2,5,80,80,0,1
Style: Credit,Segoe UI,34,&H00D0D0D0,&H00D0D0D0,&H00301A10,&H80000000,0,1,0,0,100,100,0,0,1,2,0,3,60,60,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    cx = W // 2
    two = hindi  # Devanagari line + Hinglish line
    y_main, y_roman = (400, 510) if two else (450, 0)
    y_next, y_next_roman = (680, 760) if two else (650, 0)
    first = lines[0][0]["s"] if lines else (b - a)
    if title and first > 3:
        ev.append(f"Dialogue: 1,{_ass_time(0.3)},{_ass_time(min(first - 1.0, 9))},Title,,0,0,0,,"
                  f"{{\\pos({cx},470)\\fad(600,600)}}{_esc(title)}")
    if credit:
        ev.append(f"Dialogue: 0,{_ass_time(0)},{_ass_time(b - a)},Credit,,0,0,0,,{_esc(credit)}")
    for i, ws in enumerate(lines):
        prev_end = lines[i - 1][-1]["e"] if i > 0 else max(0.0, ws[0]["s"] - 4.0)
        show = max(prev_end, ws[0]["s"] - 2.5, 0.0)
        nxt_start = lines[i + 1][0]["s"] if i + 1 < len(lines) else ws[-1]["e"] + 2.0
        hide = max(ws[-1]["e"] + 0.25, min(nxt_start, ws[-1]["e"] + 2.5))
        if i + 1 < len(lines):
            hide = min(hide, max(nxt_start, ws[-1]["e"] + 0.1))
        st, en = _ass_time(show), _ass_time(hide)
        if two:
            ev.append(f"Dialogue: 2,{st},{en},Main,,0,0,0,,{{\\pos({cx},{y_main})}}{_karaoke_text(ws, show, 'w')}")
            ev.append(f"Dialogue: 2,{st},{en},Roman,,0,0,0,,{{\\pos({cx},{y_roman})}}{_karaoke_text(ws, show, 'r')}")
        else:
            ev.append(f"Dialogue: 2,{st},{en},Main,,0,0,0,,{{\\pos({cx},{y_main})}}{_karaoke_text(ws, show, 'w')}")
        if i + 1 < len(lines):
            n = lines[i + 1]
            ev.append(f"Dialogue: 1,{st},{en},Next,,0,0,0,,{{\\pos({cx},{y_next})}}{_esc(' '.join(w['w'] for w in n))}")
            if two:
                ev.append(f"Dialogue: 1,{st},{en},NextRoman,,0,0,0,,{{\\pos({cx},{y_next_roman})}}"
                          f"{_esc(' '.join(w['r'] for w in n))}")
    return head + "\n".join(ev) + "\n"


def _ff_path(p: Path) -> str:
    """Escape a Windows path for use inside an ffmpeg filter argument."""
    return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


# ------------------------------------------------------------ main entry

def export(song_id: str, take_id: str, opts: dict, job: Job) -> dict:
    """opts: kind=audio|video, content=mix|voice|music, fmt=wav|mp3 (audio),
    background=lyrics|original (video), show_lyrics, fx, voice_db, music_db, title, credit"""
    d = library.song_dir(song_id)
    meta = library.read_meta(song_id)
    take = library.read_take(song_id, take_id)
    content = opts.get("content", "mix")
    kind = opts.get("kind", "video")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = f"{library.slugify(meta['title'], 30)}_{content}_{stamp}"
    take_wav, music_wav = d / "takes" / f"{take_id}.wav", d / "stems" / "music.wav"

    job.progress(0.01, "Preparing…")
    if kind == "audio":
        g, length = _audio_graph(song_id, take, content, opts, 0, 1)
        fmt = opts.get("fmt", "wav")
        out = d / "exports" / f"{base}.{fmt}"
        codec = ["-c:a", "pcm_s24le"] if fmt == "wav" else ["-c:a", "libmp3lame", "-b:a", "320k"]
        ffmpeg_util.run(["-i", str(take_wav), "-i", str(music_wav), "-filter_complex", g, "-map", "[aout]",
                         *codec, str(out)], length, lambda f: job.progress(0.02 + 0.97 * f, "Mixing audio…"))
    else:
        a, b = _range(song_id, take)
        length = b - a
        bg = opts.get("background", "lyrics")
        show_lyrics = opts.get("show_lyrics", True) if bg == "original" else True
        inputs = ["-i", str(take_wav), "-i", str(music_wav)]
        if bg == "original" and meta.get("has_video"):
            src = library.source_file(song_id)
            inputs += ["-ss", f"{a:.3f}", "-t", f"{length:.3f}", "-i", str(src)]
            v = (f"[2:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,"
                 f"setsar=1,fps=30")
            if show_lyrics:
                v += ",eq=brightness=-0.18:saturation=0.85"
        else:
            color = opts.get("bg_color", "0x1a1030")
            inputs += ["-f", "lavfi", "-t", f"{length:.3f}", "-i", f"color=c={color}:s={W}x{H}:r=30"]
            v = "[2:v]format=yuv420p,vignette=PI/4"  # soft dark edges
        if show_lyrics:
            ass = d / "exports" / f"{base}.ass"
            ass.write_text(build_ass(song_id, a, b, opts.get("title", meta["title"]), opts.get("credit", "")),
                           encoding="utf-8")
            v += f",ass='{_ff_path(ass)}':fontsdir='C\\:/Windows/Fonts'"
        v += ",format=yuv420p[vout]"
        ag, _ = _audio_graph(song_id, take, content, opts, 0, 1)
        out = d / "exports" / f"{base}.mp4"
        ffmpeg_util.run([*inputs, "-filter_complex", f"{v};{ag}", "-map", "[vout]", "-map", "[aout]",
                         "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-profile:v", "high",
                         "-r", "30", "-g", "60", "-bf", "2", "-pix_fmt", "yuv420p",
                         "-c:a", "aac", "-b:a", "320k", "-ar", "48000",
                         "-movflags", "+faststart", "-t", f"{length:.3f}", str(out)],
                        length, lambda f: job.progress(0.02 + 0.97 * f, "Rendering video…"))
        if show_lyrics:
            ass.unlink(missing_ok=True)
    job.progress(1.0, "Exported")
    return {"file": out.name, "size": out.stat().st_size}


def preview(song_id: str, take_id: str, opts: dict) -> Path:
    """Quick MP3 of the mix, so the take can be checked in the browser."""
    d = library.song_dir(song_id)
    take = library.read_take(song_id, take_id)
    g, _ = _audio_graph(song_id, take, opts.get("content", "mix"), opts, 0, 1)
    g = g.replace("loudnorm=I=-14:TP=-1.5:LRA=11", "alimiter=limit=0.89")  # fast, no 2nd pass
    out = d / "takes" / f"{take_id}.preview.mp3"
    ffmpeg_util.run(["-i", str(d / "takes" / f"{take_id}.wav"), "-i", str(d / "stems" / "music.wav"),
                     "-filter_complex", g, "-map", "[aout]", "-c:a", "libmp3lame", "-q:a", "2", str(out)])
    return out
