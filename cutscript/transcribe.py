"""Local speech-to-text with word timestamps (faster-whisper). Nothing leaves the machine."""
from __future__ import annotations

import os
from typing import Callable

# Whisper tends to silently drop "um"/"uh". A disfluent prompt makes it write them down,
# which is exactly what we need to be able to remove them.
FILLER_PROMPT = "Umm, so, uh, I was like, hmm... Okay. Ee, mm, haligi, ну, э-э."

_models: dict = {}


os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


def _load(name: str, device: str):
    from faster_whisper import WhisperModel
    key = (name, device)
    if key not in _models:
        compute = "float16" if device == "cuda" else "int8"
        try:      # already downloaded? then never touch the network (privacy + no hangs when offline)
            _models[key] = WhisperModel(name, device=device, compute_type=compute, local_files_only=True)
        except Exception:
            _models[key] = WhisperModel(name, device=device, compute_type=compute)   # first run: download once
    return _models[key]


def _devices() -> list[str]:
    forced = os.environ.get("CUTSCRIPT_DEVICE")
    if forced:
        return [forced]
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return ["cuda", "cpu"]
    except Exception:
        pass
    return ["cpu"]


def load_audio(path: str, sr: int = 16000):
    """Decode any audio/video to 16 kHz mono float32 with the bundled ffmpeg
    (avoids PyAV version issues and works for every container ffmpeg knows)."""
    import subprocess
    import numpy as np
    from .media import FFMPEG, _NOWIN
    out = subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-i", path, "-vn", "-ac", "1",
                          "-ar", str(sr), "-f", "f32le", "-"], capture_output=True, creationflags=_NOWIN)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode(errors="replace")[-500:])
    return np.frombuffer(out.stdout, np.float32)


def transcribe(path: str, model: str = "small", language: str | None = None,
               progress: Callable[[float], None] = lambda p: None) -> dict:
    last_err = None
    audio = load_audio(path)
    for device in _devices():
        try:
            m = _load(model, device)
            segments, info = m.transcribe(
                audio, language=language, word_timestamps=True, vad_filter=False,
                initial_prompt=FILLER_PROMPT, condition_on_previous_text=False)
            words = []
            for seg in segments:                       # generator: decoding happens here
                for w in seg.words or []:
                    text = w.word.strip()
                    if text:
                        words.append({"w": text, "s": round(w.start, 3), "e": round(w.end, 3),
                                      "p": round(w.probability, 3), "del": False})
                progress(min(seg.end / max(info.duration, 0.01), 1.0))
            progress(1.0)
            return {"language": info.language, "duration": info.duration, "words": words,
                    "device": device, "model": model}
        except Exception as e:                         # e.g. CUDA libs missing -> try CPU
            last_err = e
            _models.pop((model, device), None)
    raise RuntimeError(f"transcription failed: {last_err}")


def run_isolated(path: str, model: str, language: str | None, progress: Callable[[float], None]) -> dict:
    """Transcribe in a child process. Native thread pools (CTranslate2/OpenMP/BLAS) can deadlock
    inside a multithreaded web server on some systems; a separate process can't, and can be killed."""
    import json
    import subprocess
    import sys
    import tempfile
    out = tempfile.NamedTemporaryFile(suffix=".json", delete=False).name
    cmd = [sys.executable, "-m", "cutscript.transcribe", path, model, language or "", out]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            text=True, creationflags=flags)
    for line in proc.stdout:
        if line.startswith("P "):
            progress(float(line[2:]))
    err = proc.stderr.read()
    if proc.wait() != 0:
        raise RuntimeError(err.strip().splitlines()[-1] if err.strip() else "transcription failed")
    from pathlib import Path
    p = Path(out)
    res = json.loads(p.read_text("utf-8"))
    p.unlink(missing_ok=True)
    return res


if __name__ == "__main__":                              # child-process entry point
    import json
    import sys
    src, mdl, lang, dst = sys.argv[1:5]
    r = transcribe(src, mdl, lang or None, progress=lambda p: print(f"P {p:.4f}", flush=True))
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False)
