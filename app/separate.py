"""Split the song into vocals + music with Demucs (runs on CPU, offline).

Models:
  htdemucs_ft  best quality (4 fine-tuned models, ~4x slower)   <- default
  htdemucs     good quality, fast
"""
from __future__ import annotations

import os

import numpy as np
import soundfile as sf

from . import library
from .jobs import Job

_models: dict = {}


def _get_model(name: str):
    if name not in _models:
        from demucs.pretrained import get_model
        m = get_model(name)
        m.eval()
        _models[name] = m
    return _models[name]


def separate(song_id: str, job: Job, model_name: str = "htdemucs_ft") -> None:
    import torch
    from demucs.apply import apply_model

    torch.set_num_threads(os.cpu_count() or 8)
    library.set_step(song_id, "separate", "running")
    d = library.song_dir(song_id)

    job.progress(0.02, "Loading separation model (first time downloads it)…")
    model = _get_model(model_name)

    audio, sr = sf.read(d / "audio" / "original.wav", dtype="float32", always_2d=True)
    if sr != model.samplerate:
        raise RuntimeError(f"expected {model.samplerate} Hz audio, got {sr}")
    wav = torch.from_numpy(audio.T.copy())  # (channels, samples)
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    wav_n = (wav - mean) / std

    # Demucs reports progress through tqdm; wrap it so the UI sees it.
    import demucs.apply as dap
    n_models = len(getattr(model, "models", [model]))
    state = {"model": 0}

    class _Tqdm:
        def __init__(self, iterable, **kw):
            self.it = list(iterable)

        def __iter__(self):
            total = len(self.it)
            for i, x in enumerate(self.it):
                frac = (state["model"] + i / max(1, total)) / n_models
                job.progress(0.05 + 0.9 * frac, f"Separating voice and music… (part {state['model'] + 1}/{n_models})")
                yield x
            state["model"] += 1

    orig_tqdm = dap.tqdm.tqdm
    dap.tqdm.tqdm = _Tqdm
    try:
        with torch.inference_mode():
            sources = apply_model(model, wav_n[None], device="cpu", shifts=1, split=True,
                                  overlap=0.25, progress=True, num_workers=0)[0]
    finally:
        dap.tqdm.tqdm = orig_tqdm

    sources = sources * std + mean
    names = model.sources  # e.g. drums, bass, other, vocals
    vocals = sources[names.index("vocals")]
    music = sum(sources[i] for i, n in enumerate(names) if n != "vocals")

    job.progress(0.97, "Saving tracks…")
    sf.write(d / "stems" / "vocals.wav", vocals.numpy().T, sr, subtype="FLOAT")
    sf.write(d / "stems" / "music.wav", music.numpy().T, sr, subtype="FLOAT")
    library.update_meta(song_id, separation_model=model_name, steps={"separate": "done"})
