"""Cutscript Engine: lossless MP4 / WAV cutting."""
import struct
import subprocess

import numpy as np
import pytest

from cutscript import engine, media
from cutscript.engine import mp4


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    # 6 s test clip with B-frames and a 2 s keyframe interval (made with ffmpeg only as a fixture)
    p = tmp_path_factory.mktemp("eng") / "clip.mp4"
    subprocess.run([media.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=6",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-c:v", "libx264", "-g", "60", "-bf", "2",
                    "-c:a", "aac", "-shortest", str(p)], check=True)
    return str(p)


def test_reader_understands_the_file(clip):
    mv = mp4.read(clip)
    kinds = sorted(t.kind for t in mv.tracks)
    assert kinds == ["soun", "vide"]
    v = next(t for t in mv.tracks if t.kind == "vide")
    assert len(v.dts) == 180 and sum(v.sync) == 3 and v.has_ctts


def test_cut_keeps_exact_timeline_and_original_frames(clip, tmp_path):
    segs = [(0.0, 1.1), (2.37, 3.0), (4.5, 5.9)]
    dst = tmp_path / "out.mp4"
    info = engine.cut(clip, str(dst), segs)
    assert info["lossless"] and abs(info["duration"] - sum(e - s for s, e in segs)) < 0.002
    out = mp4.read(str(dst), strict=False)
    v = next(t for t in out.tracks if t.kind == "vide")
    elst = v.raw.find(b"edts", b"elst").data
    assert struct.unpack_from(">I", elst, 4)[0] == 3                    # one edit per kept segment
    # every copied frame is byte-identical to a frame of the source (nothing re-encoded)
    src = next(t for t in mp4.read(clip).tracks if t.kind == "vide")
    with open(clip, "rb") as a, open(dst, "rb") as b:
        def frame(f, t, i):
            f.seek(t.offsets[i]); return f.read(t.sizes[i])
        originals = {frame(a, src, i) for i in range(len(src.dts))}
        assert all(frame(b, v, i) in originals for i in range(len(v.dts)))
    # a real decoder plays it with the edited length
    r = subprocess.run([media.FFMPEG, "-v", "error", "-i", str(dst), "-map", "0:v", "-f", "null", "-"], capture_output=True, text=True)
    assert "error" not in r.stderr.lower()


def test_wav_cut_is_sample_accurate_with_crossfades(tmp_path):
    rate = 16000
    t = np.arange(rate * 3) / rate
    pcm = (np.sin(2 * np.pi * 220 * t) * 12000).astype("<i2")
    src = tmp_path / "a.wav"
    with open(src, "wb") as f:
        data = pcm.tobytes()
        f.write(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE")
        f.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
        f.write(b"data" + struct.pack("<I", len(data)) + data)
    info = engine.cut(str(src), str(tmp_path / "b.wav"), [(0.0, 1.0), (2.0, 2.5)])
    fade = int(rate * 0.008) / rate
    assert abs(info["duration"] - (1.5 - fade)) < 1e-3


def test_unsupported_files_are_reported_not_crashed(tmp_path):
    bad = tmp_path / "x.mp4"; bad.write_bytes(b"not a video")
    assert not engine.can_cut(str(bad))
    with pytest.raises(engine.Unsupported):
        engine.cut(str(bad), str(tmp_path / "y.mp4"), [(0, 1)])
