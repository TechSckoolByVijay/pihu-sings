"""Local web server: the UI runs in the browser, all audio/AI work runs here."""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import tempfile
import webbrowser
from pathlib import Path

import psutil
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import export, ingest, jobs, library, lyrics, separate
from .audio_engine import engine, list_devices, load_settings, save_settings

WEB = library.ROOT / "web"
@contextlib.asynccontextmanager
async def _lifespan(_app):
    _quiet_disconnects()
    yield


app = FastAPI(title="Pihu Sings", lifespan=_lifespan)

# Give the whole app (audio + AI work) high CPU priority, as requested.
try:
    psutil.Process().nice(psutil.HIGH_PRIORITY_CLASS)
except Exception:  # noqa: BLE001
    pass

# Steps left "running" by a crash/close are reset so they can be retried.
for _s in library.list_songs():
    _bad = {k: "error" for k, v in _s.get("steps", {}).items() if v == "running"}
    if _bad:
        library.update_meta(_s["id"], steps=_bad)


def _quiet_disconnects():
    """Windows reports every closed browser connection (refresh, closed tab) as a
    ConnectionResetError traceback. It's harmless, so don't print it."""
    loop = asyncio.get_running_loop()
    default = loop.get_exception_handler()

    def handler(lp, ctx):
        if isinstance(ctx.get("exception"), (ConnectionResetError, ConnectionAbortedError)):
            return
        if default:
            default(lp, ctx)
        else:
            lp.default_exception_handler(ctx)

    loop.set_exception_handler(handler)


def _not_found(e: Exception):
    raise HTTPException(404, str(e))


# ------------------------------------------------------------------ pipeline

def _process(song_id: str, steps: list[str], opts: dict) -> None:
    if "separate" in steps:
        jobs.submit("separate", song_id, lambda j: _guard(song_id, "separate",
                    lambda: separate.separate(song_id, j, opts.get("model", "htdemucs_ft"))))
    if "lyrics" in steps:
        jobs.submit("lyrics", song_id, lambda j: _guard(song_id, "lyrics",
                    lambda: lyrics.transcribe(song_id, j, opts.get("engine", "local"), opts.get("language", "auto"))))


def _guard(song_id: str, step: str, fn):
    try:
        return fn()
    except Exception:
        library.set_step(song_id, step, "error")
        raise


def _import_then_process(song_id: str, importer):
    def run(j):
        _guard(song_id, "import", lambda: importer(j))
        _process(song_id, ["separate", "lyrics"], {})
    jobs.submit("import", song_id, run)


# ------------------------------------------------------------------ songs

@app.get("/api/songs")
def songs():
    return library.list_songs()


@app.post("/api/songs/url")
async def add_url(req: Request):
    body = await req.json()
    url = (body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "Please paste a full link starting with https://")
    song_id = library.create_song(body.get("title") or "Downloading…", "url", url)
    _import_then_process(song_id, lambda j: ingest.import_url(song_id, url, j))
    return {"id": song_id}


@app.post("/api/songs/upload")
async def add_upload(file: UploadFile = File(...)):
    suffix = Path(file.filename or "song.mp4").suffix.lower() or ".mp4"
    title = Path(file.filename or "Song").stem.replace("-", " ").replace("_", " ").strip()[:80]
    tmp = Path(tempfile.mkdtemp()) / f"upload{suffix}"
    with open(tmp, "wb") as f:
        while chunk := await file.read(4 * 1024 * 1024):
            f.write(chunk)
    song_id = library.create_song(title or "Song", "file", file.filename or "")
    _import_then_process(song_id, lambda j: ingest.import_file(song_id, tmp, j, move=True))
    return {"id": song_id}


@app.get("/api/songs/{song_id}")
def song(song_id: str):
    try:
        meta = library.read_meta(song_id)
    except (FileNotFoundError, ValueError) as e:
        _not_found(e)
    meta["jobs"] = jobs.recent(song_id)
    meta["takes"] = library.list_takes(song_id)
    meta["exports"] = sorted(
        [{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
         for p in (library.song_dir(song_id) / "exports").iterdir() if p.suffix in (".mp4", ".wav", ".mp3")],
        key=lambda x: x["mtime"], reverse=True)
    meta["azure_available"] = lyrics.azure_available()
    return meta


@app.patch("/api/songs/{song_id}")
async def rename(song_id: str, req: Request):
    body = await req.json()
    return library.update_meta(song_id, **{k: v for k, v in body.items() if k in ("title", "artist", "singer")})


@app.delete("/api/songs/{song_id}")
def remove(song_id: str):
    if jobs.active(song_id):
        raise HTTPException(409, "This song is still being processed")
    library.delete_song(song_id)
    return {"ok": True}


@app.post("/api/songs/{song_id}/process")
async def process(song_id: str, req: Request):
    body = await req.json()
    steps = body.get("steps") or ["separate", "lyrics"]
    _process(song_id, steps, body)
    return {"ok": True}


@app.get("/api/songs/{song_id}/media/{kind}")
def media(song_id: str, kind: str, name: str | None = None):
    d = library.song_dir(song_id)
    paths = {
        "source": library.source_file(song_id),
        "music": d / "stems" / "music.wav",
        "vocals": d / "stems" / "vocals.wav",
    }
    if kind in paths:
        p = paths[kind]
    elif kind in ("export", "take") and name and "/" not in name and "\\" not in name and ".." not in name:
        p = d / ("exports" if kind == "export" else "takes") / name
    else:
        raise HTTPException(404)
    if not p or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=p.name if kind == "export" else None)


@app.post("/api/songs/{song_id}/open-folder")
def open_folder(song_id: str):
    os.startfile(library.song_dir(song_id) / "exports")  # noqa: S606
    return {"ok": True}


# ------------------------------------------------------------------ lyrics

@app.get("/api/songs/{song_id}/lyrics")
def get_lyrics(song_id: str):
    return lyrics.load(song_id) or {"lines": [], "offset": 0}


@app.put("/api/songs/{song_id}/lyrics")
async def put_lyrics(song_id: str, req: Request):
    data = await req.json()
    lyrics.save(song_id, data)
    library.update_meta(song_id, steps={"lyrics": "done"})
    return lyrics.load(song_id)


@app.post("/api/songs/{song_id}/lyrics/paste")
async def paste_lyrics(song_id: str, req: Request):
    body = await req.json()
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "No lyrics given")
    return await asyncio.to_thread(lyrics.align_pasted, song_id, text)


# ------------------------------------------------------------------ jobs

@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404)
    return j


# ------------------------------------------------------------------ audio

@app.get("/api/audio/devices")
def devices():
    if engine.mode == "singing":
        raise HTTPException(409, "Busy recording")
    return {**list_devices(), "settings": load_settings()}


@app.put("/api/settings")
async def put_settings(req: Request):
    s = load_settings()
    body = await req.json()
    for k in ("input_device", "output_device", "samplerate", "exclusive"):
        if k in body:
            s[k] = body[k]
    save_settings(s)
    return s


@app.post("/api/audio/monitor")
async def monitor(req: Request):
    body = await req.json()
    try:
        if body.get("on"):
            return await asyncio.to_thread(engine.start_monitor)
        if engine.mode == "monitor":
            await asyncio.to_thread(engine.stop_any)
        return engine.status()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Audio device error: {e}")


@app.post("/api/audio/calibrate")
async def calibrate():
    try:
        return await asyncio.to_thread(engine.calibrate)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Audio device error: {e}")


@app.post("/api/sing/start")
async def sing_start(req: Request):
    b = await req.json()
    if library.read_meta(b["song_id"])["steps"].get("separate") != "done":
        raise HTTPException(409, "The music track isn't ready yet")
    try:
        return await asyncio.to_thread(engine.start_singing, b["song_id"], float(b.get("start_sec", 0)),
                                       float(b.get("music_gain", 1.0)), float(b.get("guide_gain", 0.0)))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Audio device error: {e}")


@app.post("/api/sing/stop")
async def sing_stop(req: Request):
    b = await req.json()
    take = await asyncio.to_thread(engine.stop_singing, bool(b.get("keep", True)))
    return {"take": take}


@app.websocket("/ws/status")
async def ws_status(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_json(engine.status())
            await asyncio.sleep(0.03)
    except (WebSocketDisconnect, RuntimeError):
        pass


# ------------------------------------------------------------------ takes

@app.patch("/api/songs/{song_id}/takes/{take_id}")
async def patch_take(song_id: str, take_id: str, req: Request):
    take = library.read_take(song_id, take_id)
    b = await req.json()
    if "nudge_ms" in b:
        take["nudge_ms"] = max(-2000.0, min(2000.0, float(b["nudge_ms"])))
    if "name" in b:
        take["name"] = str(b["name"])[:80]
    library.write_take(song_id, take)
    return take


@app.delete("/api/songs/{song_id}/takes/{take_id}")
def del_take(song_id: str, take_id: str):
    library.delete_take(song_id, take_id)
    return {"ok": True}


@app.post("/api/songs/{song_id}/takes/{take_id}/preview")
async def take_preview(song_id: str, take_id: str, req: Request):
    opts = await req.json()
    p = await asyncio.to_thread(export.preview, song_id, take_id, opts)
    return {"name": p.name, "mtime": p.stat().st_mtime}


@app.post("/api/songs/{song_id}/takes/{take_id}/export")
async def take_export(song_id: str, take_id: str, req: Request):
    opts = await req.json()
    job_id = jobs.submit("export", song_id, lambda j: export.export(song_id, take_id, opts, j))
    return {"job_id": job_id}


# ------------------------------------------------------------------ UI

@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/web", StaticFiles(directory=WEB), name="web")


def main():
    import sys
    import uvicorn
    if sys.platform == "win32":
        # avoids noisy "connection forcibly closed" tracebacks from the Proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("PORT", "8765"))
    if os.getenv("NO_BROWSER") != "1":
        import threading
        threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
