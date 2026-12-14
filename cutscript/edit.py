"""Pure editing logic: which parts of the media to keep, filler detection, subtitles.

A transcript is a list of words: {"w": str, "s": float, "e": float, "del": bool}.
Nothing here touches files or ffmpeg, so it is easy to test.
"""
from __future__ import annotations

import re
from typing import Iterable

Segment = tuple[float, float]

# Hesitation sounds only. Real words such as "like" or "so" are never auto-removed.
FILLERS = {
    "um", "umm", "uh", "uhh", "uhm", "erm", "er", "ah", "ahh", "hmm", "hm", "mm", "mmm", "eh",
    "э", "ээ", "эээ", "мм", "ммм", "эм", "ам",          # ru / uz cyrillic
    "ee", "eee", "mmm",                                   # uz latin
}
_strip = re.compile(r"[^\w']+", re.UNICODE)


def norm(word: str) -> str:
    return _strip.sub("", word.lower())


def is_filler(word: str) -> bool:
    return norm(word) in FILLERS


def keep_segments(words: list[dict], duration: float, pad: float = 0.08,
                  max_silence: float | None = None) -> list[Segment]:
    """Time ranges of the source to keep, in order.

    * A run of deleted words between two kept words is cut from the end of the first
      kept word to the start of the next one (plus ``pad`` of breathing room on each side).
    * With ``max_silence`` set, any pause longer than it between kept words is shortened too.
    """
    if duration <= 0:
        return []
    if not words:
        return [(0.0, duration)]
    kept = [i for i, w in enumerate(words) if not w.get("del")]
    if not kept:
        return []

    def long_gap(a: float, b: float) -> bool:
        return max_silence is not None and (b - a) > max_silence

    segs: list[Segment] = []
    first = words[kept[0]]
    cut_head = kept[0] > 0 or long_gap(0.0, first["s"])
    start = max(0.0, first["s"] - pad) if cut_head else 0.0

    for a, b in zip(kept, kept[1:]):
        wa, wb = words[a], words[b]
        if b - a > 1 or long_gap(wa["e"], wb["s"]):
            end, nxt = wa["e"] + pad, wb["s"] - pad
            if nxt > end:                      # only cut if something is really left out
                segs.append((start, end))
                start = nxt

    last_i = kept[-1]
    last = words[last_i]
    cut_tail = last_i < len(words) - 1 or long_gap(last["e"], duration)
    end = min(duration, last["e"] + pad) if cut_tail else duration
    segs.append((start, end))
    return [(round(max(0.0, s), 3), round(min(duration, e), 3)) for s, e in segs if e - s > 0.02]


def total(segs: Iterable[Segment]) -> float:
    return sum(e - s for s, e in segs)


def to_output_time(t: float, segs: list[Segment]) -> float | None:
    """Where source time ``t`` lands in the edited output (None if it was cut)."""
    acc = 0.0
    for s, e in segs:
        if s <= t <= e:
            return acc + (t - s)
        acc += e - s
    return None


def captions(words: list[dict], segs: list[Segment], max_chars: int = 42,
             max_gap: float = 0.7) -> list[tuple[float, float, str]]:
    """Group kept words into subtitle lines on the edited timeline."""
    out: list[tuple[float, float, str]] = []
    cur: list[str] = []
    cs = ce = 0.0
    prev_e = None
    for w in words:
        if w.get("del"):
            continue
        s, e = to_output_time(w["s"], segs), to_output_time(w["e"], segs)
        if s is None or e is None:
            continue
        text = w["w"].strip()
        too_long = len(" ".join(cur + [text])) > max_chars
        paused = prev_e is not None and s - prev_e > max_gap
        if cur and (too_long or paused):
            out.append((cs, ce, " ".join(cur)))
            cur = []
        if not cur:
            cs = s
        cur.append(text)
        ce = e
        prev_e = e
        if text[-1:] in ".?!" and len(" ".join(cur)) >= max_chars * 0.3:
            out.append((cs, ce, " ".join(cur)))
            cur = []
    if cur:
        out.append((cs, ce, " ".join(cur)))
    return out


def _ts(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def srt(caps: list[tuple[float, float, str]]) -> str:
    return "\n".join(f"{i}\n{_ts(s)} --> {_ts(e)}\n{t}\n" for i, (s, e, t) in enumerate(caps, 1))
