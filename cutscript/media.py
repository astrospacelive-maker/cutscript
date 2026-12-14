"""ffmpeg helpers: probing and rendering the edit. Uses the ffmpeg bundled with imageio-ffmpeg,
so users do not need to install anything."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

import imageio_ffmpeg

from .edit import Segment

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _script_flag() -> list[str]:
    """ffmpeg 7 replaced -filter_complex_script with the -/filter_complex file syntax."""
    v = subprocess.run([FFMPEG, "-version"], capture_output=True, text=True, creationflags=_NOWIN).stdout
    m = re.search(r"version n?(\d+)", v)
    return ["-/filter_complex"] if m and int(m[1]) >= 7 else ["-filter_complex_script"]


SCRIPT_FLAG = _script_flag()


def probe(path: str) -> dict:
    out = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", creationflags=_NOWIN).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0
    return {"duration": dur, "video": bool(re.search(r"Stream .*Video:", out)),
            "audio": bool(re.search(r"Stream .*Audio:", out))}


def thumbnail(src: str, dst: str, at: float = 1.0) -> None:
    subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", src,
                    "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", dst],
                   check=True, creationflags=_NOWIN)


def peaks(src: str, n: int = 1600) -> list[float]:
    """Waveform overview: n peak values in 0..1 (decoded at 8 kHz mono, it is only for drawing)."""
    import numpy as np
    out = subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "f32le", "-"], capture_output=True, creationflags=_NOWIN).stdout
    a = np.abs(np.frombuffer(out, np.float32))
    if not a.size:
        return [0.0] * n
    a = a[: a.size - a.size % n] if a.size >= n else np.pad(a, (0, n - a.size))
    p = a.reshape(n, -1).max(axis=1)
    p = p / max(float(np.percentile(p, 99.5)), 1e-4)
    return [round(float(min(x, 1.0)), 3) for x in p]


def decode_audio(src: str, rate: int = 48000, max_channels: int = 2):
    """Whole audio track as float32 (samples, channels) at ``rate`` (mono/stereo kept)."""
    import numpy as np
    ch = 1 if probe_channels(src) == 1 else max_channels
    out = subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-i", src, "-vn", "-ac", str(ch), "-ar", str(rate),
                          "-f", "f32le", "-"], capture_output=True, creationflags=_NOWIN)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode("utf-8", "replace")[-800:])
    a = np.frombuffer(out.stdout, np.float32)
    return a[: a.size - a.size % ch].reshape(-1, ch)


def probe_channels(src: str) -> int:
    err = subprocess.run([FFMPEG, "-hide_banner", "-i", src], capture_output=True, creationflags=_NOWIN).stderr
    m = re.search(r"Audio:.*?, \d+ Hz, (mono|stereo|[\d.]+)", err.decode("utf-8", "replace"))
    return 1 if m and m.group(1) == "mono" else 2


def _between(segs: list[Segment]) -> str:
    return "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in segs)


def render(src: str, dst: str, segs: list[Segment], has_video: bool, has_audio: bool,
           srt_path: str | None = None, progress: Callable[[float], None] = lambda p: None, *,
           vertical: bool = False, normalize: bool = False, fmt: str = "mp4",
           audio_src: str | None = None) -> None:
    """Keep only ``segs`` of ``src``. select/aselect keeps audio and video frame-exactly in sync
    and scales to thousands of cuts (the graph goes through a script file, no command-line limit).

    fmt: mp4 (video) | mp3 | wav (audio only).  vertical: 9:16 centre crop for Shorts/Reels/TikTok.
    normalize: loudness to -14 LUFS (YouTube / Spotify level).
    audio_src: take the sound from this file instead (Studio Sound), on the same timeline as src."""
    expr = _between(segs)
    video = has_video and fmt == "mp4"
    parts = []
    if video:
        v = f"[0:v]select='{expr}',setpts=N/FRAME_RATE/TB"
        if vertical:
            v += ",crop='min(iw,ih*9/16)':ih,scale=1080:1920:flags=lanczos,setsar=1"
        if srt_path:
            p = Path(srt_path).as_posix().replace(":", r"\:")
            style = ("FontName=Arial,FontSize=13,Bold=1,Outline=2,MarginV=70,Alignment=2" if vertical
                     else "FontName=Arial,FontSize=18,Outline=2,MarginV=28")
            v += f",subtitles='{p}':force_style='{style}'"
        parts.append(v + "[v]")
    if has_audio:
        a = f"[{1 if audio_src else 0}:a]aselect='{expr}',asetpts=N/SR/TB"
        if normalize:
            a += ",loudnorm=I=-14:TP=-1.5:LRA=11"
        parts.append(a + ",aresample=48000[a]")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(";\n".join(parts))
        script = f.name
    cmd = [FFMPEG, "-hide_banner", "-y", "-i", src, *(["-i", audio_src] if audio_src else []), *SCRIPT_FLAG, script]
    if video:
        cmd += ["-map", "[v]", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    if has_audio:
        codec = {"mp4": ["-c:a", "aac", "-b:a", "192k"], "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
                 "wav": ["-c:a", "pcm_s16le"]}[fmt]
        cmd += ["-map", "[a]", *codec]
    if fmt == "mp4":
        cmd += ["-movflags", "+faststart"]
    cmd += ["-progress", "pipe:1", "-nostats", dst]
    total = sum(e - s for s, e in segs) or 1.0
    # stderr goes to a file: reading only stdout while stderr's pipe fills up would deadlock ffmpeg
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as errf:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, stdin=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace", creationflags=_NOWIN)
        for line in proc.stdout:                       # out_time_us=... lines from -progress
            if line.startswith("out_time_us="):
                try:
                    progress(min(int(line.split("=")[1]) / 1e6 / total, 0.99))
                except ValueError:
                    pass
        code = proc.wait()
        Path(script).unlink(missing_ok=True)
        if code != 0:
            errf.seek(0)
            raise RuntimeError(errf.read()[-1500:])
    progress(1.0)
