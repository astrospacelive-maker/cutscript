"""Studio Sound: background-noise removal and voice enhancement, pure numpy.

What makes it work well on speech recordings: Cutscript knows *where nobody is talking*
(the gaps between transcribed words), so the noise fingerprint is learned from real
silence instead of being guessed. Steps, all in one STFT pass:

1. Noise removal  - spectral gating against the learned noise profile, smoothed over
                    time and frequency (no "musical noise"), with a strength-dependent floor.
2. Voice EQ       - rumble high-pass (<80 Hz), small cut of "boxy" 250-400 Hz,
                    gentle presence lift at 2.5-6 kHz for clarity.
3. Leveling       - rides quiet and loud passages toward an even speaking level.
4. Loudness       - about -16 LUFS for speech, with a peak ceiling at -1 dBFS.
"""
from __future__ import annotations

import struct
from typing import Callable

import numpy as np

RATE = 48000
N = 2048                  # 43 ms frames at 48 kHz
HOP = N // 4
STRENGTH = {              # gain floor (how much noise may remain) and over-subtraction
    "light":  (10 ** (-8 / 20), 1.0),
    "medium": (10 ** (-14 / 20), 1.4),
    "strong": (10 ** (-22 / 20), 1.9),
}


def _box(a: np.ndarray, k: int, axis: int) -> np.ndarray:
    """Moving average of width 2k+1 along an axis (edges padded)."""
    if k <= 0:
        return a
    pad = [(0, 0)] * a.ndim; pad[axis] = (k, k)
    c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float64)
    c = np.concatenate([np.zeros_like(np.take(c, [0], axis=axis)), c], axis=axis)
    n = a.shape[axis]
    return ((np.take(c, np.arange(2 * k + 1, 2 * k + 1 + n), axis=axis) -
             np.take(c, np.arange(0, n), axis=axis)) / (2 * k + 1)).astype(np.float32)


def _padded(x: np.ndarray) -> tuple[np.ndarray, int]:
    pad = np.pad(x.astype(np.float32), (N, N + HOP))
    return pad, (len(pad) - N) // HOP + 1


def _block(pad: np.ndarray, b: int, e: int) -> np.ndarray:
    """Frames b..e-1 only (a strided view, no copy of the whole signal)."""
    return np.lib.stride_tricks.sliding_window_view(pad, N)[b * HOP:e * HOP:HOP]


def _eq_curve() -> np.ndarray:
    f = np.fft.rfftfreq(N, 1 / RATE)
    g = np.ones_like(f, dtype=np.float32)
    g *= np.clip((f - 45) / (95 - 45), 0, 1) ** 2                       # rumble high-pass
    g *= 1 - 0.2 * np.exp(-0.5 * ((f - 320) / 90) ** 2)                  # -2 dB "boxiness"
    g *= 1 + 0.33 * np.exp(-0.5 * ((np.log2(np.maximum(f, 1) / 4000)) / 0.6) ** 2)   # +2.5 dB presence
    return g.astype(np.float32)


def noise_profile(mag2: np.ndarray, frame_times: np.ndarray, words: list[dict] | None) -> tuple[np.ndarray, str]:
    """Mean noise power per frequency bin, learned from the silences between words."""
    if words:
        speech = np.zeros(len(frame_times), bool)
        for w in words:
            speech |= (frame_times > w["s"] - 0.12) & (frame_times < w["e"] + 0.12)
        quiet = ~speech
        if quiet.sum() * HOP / RATE >= 0.6:                              # at least 0.6 s of real silence
            return mag2[quiet].mean(axis=0), "learned from pauses"
    # fallback: the quietest 10 % of frames
    energy = mag2.sum(axis=1)
    sel = energy <= np.percentile(energy, 10)
    return mag2[sel].mean(axis=0), "estimated"


def enhance(x: np.ndarray, words: list[dict] | None = None, strength: str = "medium",
            progress: Callable[[float], None] = lambda p: None) -> tuple[np.ndarray, dict]:
    """x: float32 array (samples,) or (samples, channels) at 48 kHz. Returns the enhanced audio."""
    floor, over = STRENGTH.get(strength, STRENGTH["medium"])
    stereo = x.ndim == 2
    chans = [x[:, c] for c in range(x.shape[1])] if stereo else [x]
    mid = np.mean(chans, axis=0).astype(np.float32)
    win = np.sqrt(np.hanning(N + 1)[:N]).astype(np.float32)           # sqrt-Hann analysis + synthesis
    eq = _eq_curve()

    # pass 1: gain mask computed on the mid signal, block by block (bounded memory)
    pad, count = _padded(mid)
    times = (np.arange(count) * HOP - N + N / 2) / RATE
    BLOCK = 2048
    mag2 = np.empty((count, N // 2 + 1), np.float32)
    for b in range(0, count, BLOCK):
        e = min(count, b + BLOCK)
        mag2[b:e] = np.abs(np.fft.rfft(_block(pad, b, e) * win, axis=1)) ** 2
    progress(0.25)
    noise, source = noise_profile(mag2, times, words)
    snr = mag2 / (over * noise[None, :] + 1e-12)
    gain = np.clip(1 - 1 / np.maximum(snr, 1e-6), 0, 1) ** 0.8          # soft spectral gate
    gain = _box(_box(gain, 2, 1), 2, 0)                                  # smooth over frequency and time
    gain = np.maximum(gain, floor) * eq[None, :]
    del mag2, snr
    progress(0.5)

    # pass 2: apply the same mask to every channel, overlap-add back to audio
    outs = []
    for c, ch in enumerate(chans):
        pc, cnt = _padded(ch)
        y = np.zeros(cnt * HOP + N, np.float32)
        for b in range(0, cnt, BLOCK):
            e = min(cnt, b + BLOCK)
            Y = (np.fft.irfft(np.fft.rfft(_block(pc, b, e) * win, axis=1) * gain[b:e], n=N, axis=1) * win).astype(np.float32)
            for q in range(4):                     # frames 4 hops apart never overlap: add them as one strip
                strip = Y[q::4].reshape(-1)
                s0 = (b + q) * HOP
                y[s0:s0 + len(strip)] += strip
        y /= 1.5                                                         # sqrt-Hann^2 at 75 % overlap sums to 1.5
        outs.append(y[N:N + len(ch)])
        progress(0.5 + 0.35 * (c + 1) / len(chans))
    out = np.stack(outs, 1) if stereo else outs[0]

    # leveling: even out speaking level in 50 ms steps, at most +10 / -6 dB
    m = np.abs(out).mean(axis=1) if stereo else np.abs(out)
    step = RATE // 20
    nb = len(m) // step
    if nb > 4:
        rms = np.sqrt(np.mean((m[: nb * step].reshape(nb, step)) ** 2, axis=1) + 1e-12)
        loud = _box(rms[:, None], 8, 0)[:, 0]                            # ~0.85 s window
        speech = loud > np.percentile(loud, 35)
        target = np.median(loud[speech]) if speech.any() else np.median(loud)
        g = np.where(speech, np.clip(target / np.maximum(loud, 1e-6), 10 ** (-6 / 20), 10 ** (10 / 20)), 1.0)
        g = _box(g[:, None].astype(np.float32), 4, 0)[:, 0]
        env = np.interp(np.arange(len(m)), np.arange(nb) * step + step / 2, g).astype(np.float32)
        out = out * (env[:, None] if stereo else env)

    # loudness to about -16 LUFS (speech), then a soft peak ceiling at -1 dBFS
    m = out.mean(axis=1) if stereo else out
    active = np.abs(m) > np.percentile(np.abs(m), 40)
    level = 20 * np.log10(np.sqrt(np.mean(m[active] ** 2)) + 1e-9) - 0.7   # rough K-weighting offset
    out = out * 10 ** ((-16 - level) / 20)
    ceiling, knee = 10 ** (-1 / 20), 0.7 * 10 ** (-1 / 20)            # soft ceiling at -1 dBFS
    a = np.abs(out)
    out = np.where(a <= knee, out, np.sign(out) * (knee + (ceiling - knee) * np.tanh((a - knee) / (ceiling - knee))))
    progress(1.0)
    return np.clip(out, -1, 1).astype(np.float32), {"noise": source, "strength": strength}


def write_wav(path: str, x: np.ndarray, rate: int = RATE) -> None:
    ch = 1 if x.ndim == 1 else x.shape[1]
    data = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE")
        f.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, ch, rate, rate * ch * 2, ch * 2, 16))
        f.write(b"data" + struct.pack("<I", len(data)) + data)
