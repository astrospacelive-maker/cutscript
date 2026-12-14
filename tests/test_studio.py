"""Studio Sound: noise removal + voice enhancement, and how the server and export use it."""
import json
import os
import tempfile
import time

if "cutscript.server" not in __import__("sys").modules:
    _home = tempfile.mkdtemp()
    os.environ["HOME"] = os.environ["USERPROFILE"] = _home      # isolate ~/.cutscript

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from cutscript import media, server  # noqa: E402
from cutscript.engine import studio  # noqa: E402

LOCAL = dict(base_url="http://127.0.0.1:7777", client=("127.0.0.1", 50000))
R = studio.RATE


def _speechy(seconds=8.0, seed=1):
    """Voice-like bursts (harmonics with a moving pitch) separated by pauses, plus steady hiss + hum."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * R)) / R
    words, voice = [], np.zeros_like(t)
    s = 0.4
    while s < seconds - 0.6:
        e = s + rng.uniform(0.25, 0.6)
        m = (t >= s) & (t < e)
        f0 = 140 + 30 * np.sin(2 * np.pi * 3 * t[m])
        ph = 2 * np.pi * np.cumsum(f0) / R
        voice[m] = sum(np.sin(k * ph) / k for k in range(1, 8)) * 0.25 * np.hanning(m.sum())
        words.append({"w": "x", "s": float(s), "e": float(e), "del": False})
        s = e + rng.uniform(0.25, 0.7)
    noise = 0.02 * rng.standard_normal(len(t)) + 0.015 * np.sin(2 * np.pi * 50 * t)
    return voice.astype(np.float32), (voice + noise).astype(np.float32), words


def _gap_level(x, words):
    """RMS in the pauses (where only noise is), after matching overall loudness of speech."""
    t = np.arange(len(x)) / R
    talk = np.zeros(len(x), bool)
    for w in words:
        talk |= (t >= w["s"] - 0.05) & (t < w["e"] + 0.05)
    return np.sqrt(np.mean(x[~talk] ** 2)) / np.sqrt(np.mean(x[talk] ** 2))


def test_noise_drops_in_pauses_and_length_is_kept():
    clean, noisy, words = _speechy()
    before = _gap_level(noisy, words)
    levels = {}
    for strength in ("light", "medium", "strong"):
        y, info = studio.enhance(noisy, words, strength)
        assert y.shape == noisy.shape and y.dtype == np.float32
        assert info["noise"] == "learned from pauses"
        assert np.max(np.abs(y)) <= 1.0
        levels[strength] = _gap_level(y, words)
    gain_db = {k: 20 * np.log10(before / v) for k, v in levels.items()}
    assert gain_db["light"] > 4 and gain_db["light"] < gain_db["medium"] < gain_db["strong"]


def test_voice_survives():
    clean, noisy, words = _speechy(seed=2)
    y, _ = studio.enhance(noisy, words, "medium")
    # the enhanced voice still correlates strongly with the clean one (it was cleaned, not destroyed)
    c = np.corrcoef(y, clean)[0, 1]
    assert c > 0.8


def test_stereo_and_no_transcript():
    _, noisy, _ = _speechy(seconds=4)
    x = np.stack([noisy, noisy * 0.8], 1)
    y, info = studio.enhance(x, None, "medium")
    assert y.shape == x.shape and info["noise"] == "estimated"


@pytest.fixture()
def project(tmp_path):
    _, noisy, words = _speechy(seed=3)
    src = tmp_path / "talk.wav"
    studio.write_wav(str(src), noisy)
    pid = server.create_project(src, "talk.wav")
    d = server.load(pid); d["words"] = words; server.save(pid, d)
    yield pid
    import shutil
    shutil.rmtree(server.PROJECTS / pid, ignore_errors=True)


def _wait(c, job):
    for _ in range(300):
        j = c.get(f"/api/job/{job}").json()
        if j["status"] != "running":
            assert j["status"] == "done", j
            return j["result"]
        time.sleep(0.1)
    raise AssertionError("job timed out")


def test_server_studio_preview_and_export(project):
    server.app.state.network = False
    c = TestClient(server.app, **LOCAL)
    assert c.post(f"/api/project/{project}/studio", json={"strength": "loud"}).status_code == 400
    st = _wait(c, c.post(f"/api/project/{project}/studio", json={"strength": "medium"}).json()["job"])
    assert st["strength"] == "medium" and st["noise"] == "learned from pauses"
    assert c.get(f"/api/project/{project}").json()["settings"]["studio"]["strength"] == "medium"
    r = c.get(f"/media/{project}/studio")
    assert r.status_code == 200 and r.content[:4] == b"RIFF"

    # WAV export: cut losslessly from the clean track
    res = _wait(c, c.post(f"/api/project/{project}/export", json={"format": "wav"}).json()["job"])
    assert res["lossless"]
    out = media.decode_audio(str(server.pdir(project) / "exports" / res["file"]))[:, 0]
    clean_src = media.decode_audio(str(server.pdir(project) / "studio.wav"))[:, 0]
    # nothing was deleted, so the export is the clean track itself (not the noisy original)
    assert abs(len(out) / R - res["duration"]) < 0.05
    n = min(len(out), len(clean_src))
    assert np.corrcoef(out[:n], clean_src[:n])[0, 1] > 0.99

    # MP3 export goes through ffmpeg with the clean track as the sound source
    res = _wait(c, c.post(f"/api/project/{project}/export", json={"format": "mp3"}).json()["job"])
    assert not res["lossless"]
    a = media.decode_audio(str(server.pdir(project) / "exports" / res["file"]))[:, 0]
    assert abs(len(a) / R - res["duration"]) < 0.1

    # turning it off removes the clean track
    assert c.post(f"/api/project/{project}/studio", json={"strength": None}).json()["studio"] is None
    assert c.get(f"/media/{project}/studio").status_code == 404
    assert "studio" not in json.loads((server.pdir(project) / "project.json").read_text("utf-8"))["settings"]
