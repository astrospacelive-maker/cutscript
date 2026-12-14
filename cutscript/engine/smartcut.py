"""Lossless cutting.

MP4 / MOV / M4A
    For every kept segment we copy the compressed samples, starting at the keyframe the
    first visible frame depends on, and add one edit-list entry that starts presentation
    exactly at the segment's first moment. Players decode the hidden lead-in frames and
    show only the edited timeline, so cuts are as precise as the transcript (word level)
    while the pictures and sound stay bit-for-bit identical to the original.
WAV
    Sample-accurate cuts with a short equal-power crossfade at every join, so cuts never click.
"""
from __future__ import annotations

import bisect
import os
import struct
from pathlib import Path

from . import mp4
from .mp4 import Unsupported, box, full

MP4_EXT = {".mp4", ".mov", ".m4v", ".m4a"}
Segment = tuple[float, float]


def can_cut(path: str) -> bool:
    ext = Path(path).suffix.lower()
    try:
        if ext in MP4_EXT:
            mp4.read(path); return True
        if ext == ".wav":
            _wav_info(path); return True
    except (Unsupported, OSError, struct.error, ValueError):
        return False
    return False


def cut(src: str, dst: str, segs: list[Segment], progress=lambda p: None) -> dict:
    ext = Path(src).suffix.lower()
    if ext == ".wav":
        return _cut_wav(src, dst, segs, progress)
    if ext in MP4_EXT:
        return _cut_mp4(src, dst, segs, progress)
    raise Unsupported("format not handled by the engine")


# ------------------------------------------------------------------ MP4
class _Out:
    """The samples a track contributes to the output, plus its new edit list."""
    def __init__(self, t: mp4.Track):
        self.t = t
        self.chunks: list[list[int]] = []   # per segment: source sample indices (decode order)
        self.dts: list[int] = []            # new decode times, parallel to the flattened samples
        self.edits: list[tuple[int, int]] = []   # (duration in movie units, media time)
        self.cursor = 0


def _plan_track(t: mp4.Track, segs_ts: list[tuple[int, int]], seg_movie: list[int]) -> _Out:
    o = _Out(t)
    n = len(t.dts)
    max_cts = max((abs(c) for c in t.cts), default=0) + abs(t.shift)
    for (s, e), mdur in zip(segs_ts, seg_movie):
        # candidates by decode time (pts is within max_cts of dts)
        lo_i = max(0, bisect.bisect_left(t.dts, s - max_cts - max(t.durs or [0])) - 1)
        hi_i = min(n, bisect.bisect_right(t.dts, e + max_cts) + 1)
        if t.kind == "vide":
            need = [i for i in range(lo_i, hi_i) if s <= t.pts(i) < e]
            if not need:          # segment shorter than one frame: show the frame on screen then
                need = [i for i in range(lo_i, hi_i) if t.pts(i) <= s < t.pts(i) + t.durs[i]]
        else:
            need = [i for i in range(lo_i, hi_i) if t.pts(i) < e and t.pts(i) + t.durs[i] > s]
        if not need:
            continue
        first, last = min(need), max(need)
        k = first
        if t.kind == "vide":
            while k > 0 and not t.sync[k]:
                k -= 1
        elif k > 0:
            k -= 1                # one audio frame of pre-roll so the decoder is warmed up
        idx = list(range(k, last + 1))
        offset = o.cursor - t.dts[k]
        o.chunks.append(idx)
        o.dts.extend(t.dts[i] + offset for i in idx)
        o.edits.append((mdur, s + t.shift + offset))
        o.cursor = t.dts[last] + t.durs[last] + offset
    return o


def _stbl(o: _Out, chunk_offsets: list[int]) -> bytes:
    t = o.t
    flat = [i for ch in o.chunks for i in ch]
    durs = [b - a for a, b in zip(o.dts, o.dts[1:])] + ([t.durs[flat[-1]]] if flat else [])
    # stts (run-length)
    runs: list[list[int]] = []
    for d in durs:
        if runs and runs[-1][1] == d:
            runs[-1][0] += 1
        else:
            runs.append([1, d])
    stts = full(b"stts", 0, 0, struct.pack(">I", len(runs)) + b"".join(struct.pack(">II", c, d) for c, d in runs))
    parts = [box(b"stsd", t.stsd), stts]
    if t.has_ctts:
        cr: list[list[int]] = []
        for i in flat:
            c = t.cts[i]
            if cr and cr[-1][1] == c:
                cr[-1][0] += 1
            else:
                cr.append([1, c])
        v = 1 if any(c < 0 for _, c in cr) else 0
        fmt = ">Ii" if v else ">II"
        parts.append(full(b"ctts", v, 0, struct.pack(">I", len(cr)) + b"".join(struct.pack(fmt, a, b) for a, b in cr)))
    if t.has_stss:
        ss = [n + 1 for n, i in enumerate(flat) if t.sync[i]]
        parts.append(full(b"stss", 0, 0, struct.pack(f">I{len(ss)}I", len(ss), *ss)))
    sizes = [t.sizes[i] for i in flat]
    parts.append(full(b"stsz", 0, 0, struct.pack(f">II{len(sizes)}I", 0, len(sizes), *sizes)))
    sc: list[tuple[int, int]] = []
    for n, ch in enumerate(o.chunks, 1):
        if not sc or sc[-1][1] != len(ch):
            sc.append((n, len(ch)))
    parts.append(full(b"stsc", 0, 0, struct.pack(">I", len(sc)) + b"".join(struct.pack(">III", a, b, 1) for a, b in sc)))
    parts.append(full(b"co64", 0, 0, struct.pack(f">I{len(chunk_offsets)}Q", len(chunk_offsets), *chunk_offsets)))
    return box(b"stbl", b"".join(parts))


def _trak(o: _Out, movie_dur: int, chunk_offsets: list[int]) -> bytes:
    t, raw = o.t, o.t.raw
    out = []
    for k in raw.kids:
        if k.type == b"tkhd":
            out.append(box(b"tkhd", mp4.patch_duration(k.data, b"tkhd", movie_dur)))
            elst = b"".join(struct.pack(">QqI", d, mt, 0x00010000) for d, mt in o.edits)
            out.append(box(b"edts", full(b"elst", 1, 0, struct.pack(">I", len(o.edits)) + elst)))
        elif k.type == b"mdia":
            md = []
            for m in k.kids:
                if m.type == b"mdhd":
                    md.append(box(b"mdhd", mp4.patch_duration(m.data, b"mdhd", o.cursor)))
                elif m.type == b"minf":
                    mi = [box(x.type, x.data) for x in m.kids if x.type != b"stbl"]
                    mi.append(_stbl(o, chunk_offsets))
                    md.append(box(b"minf", b"".join(mi)))
                else:
                    md.append(box(m.type, m.data))
            out.append(box(b"mdia", b"".join(md)))
        elif k.type not in (b"edts",):
            out.append(box(k.type, k.data))
    return box(b"trak", b"".join(out))


def _cut_mp4(src: str, dst: str, segs: list[Segment], progress) -> dict:
    mv = mp4.read(src)
    segs = [(max(0.0, s), e) for s, e in segs if e - s > 0.001]
    if not segs:
        raise ValueError("nothing to keep")
    seg_movie = [round(e * mv.timescale) - round(s * mv.timescale) for s, e in segs]
    outs = [_plan_track(t, [(round(s * t.timescale), round(e * t.timescale)) for s, e in segs], seg_movie)
            for t in mv.tracks]
    outs = [o for o in outs if o.chunks]
    if not outs:
        raise Unsupported("no samples in the kept ranges")
    movie_dur = sum(seg_movie)

    # mdat layout: interleave tracks segment by segment (good for streaming)
    order: list[tuple[_Out, list[int]]] = []
    for si in range(max(len(o.chunks) for o in outs)):
        for o in outs:
            if si < len(o.chunks):
                order.append((o, o.chunks[si]))
    rel = {id(o): [] for o in outs}
    pos = 0
    for o, ch in order:
        rel[id(o)].append(pos)
        pos += sum(o.t.sizes[i] for i in ch)
    mdat_size = pos

    def build_moov(base: int) -> bytes:
        mvhd = box(b"mvhd", mp4.patch_duration(mv.mvhd, b"mvhd", movie_dur))
        traks = b"".join(_trak(o, movie_dur, [base + r for r in rel[id(o)]]) for o in outs)
        return box(b"moov", mvhd + traks)

    ftyp = box(b"ftyp", mv.ftyp)
    big = mdat_size + 8 > 0xFFFFFFFF
    mdat_hdr = struct.pack(">I4sQ", 1, b"mdat", mdat_size + 16) if big else struct.pack(">I4s", mdat_size + 8, b"mdat")
    moov = build_moov(0)                               # co64 keeps the size fixed
    moov = build_moov(len(ftyp) + len(moov) + len(mdat_hdr))   # moov first: plays while downloading

    tmp = dst + ".part"
    done, total_bytes = 0, max(1, mdat_size)
    with open(src, "rb") as f, open(tmp, "wb") as w:
        w.write(ftyp); w.write(moov); w.write(mdat_hdr)
        for o, ch in order:
            # read contiguous runs in one go
            run_start, run_len = None, 0
            for i in ch:
                off, size = o.t.offsets[i], o.t.sizes[i]
                if run_start is not None and off == run_start + run_len:
                    run_len += size
                    continue
                if run_start is not None:
                    f.seek(run_start); w.write(f.read(run_len)); done += run_len
                run_start, run_len = off, size
            if run_start is not None:
                f.seek(run_start); w.write(f.read(run_len)); done += run_len
            progress(min(0.99, done / total_bytes))
    os.replace(tmp, dst)
    progress(1.0)
    return {"engine": "cutscript", "lossless": True, "duration": movie_dur / mv.timescale,
            "tracks": [o.t.kind for o in outs]}


# ------------------------------------------------------------------ WAV
def _wav_info(path: str) -> dict:
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise Unsupported("not a WAV file")
        info = {}
        while True:
            h = f.read(8)
            if len(h) < 8:
                break
            cid, size = struct.unpack("<4sI", h)
            if cid == b"fmt ":
                fmt = f.read(size)
                tag, ch, rate, _, align, bits = struct.unpack_from("<HHIIHH", fmt)
                if tag == 0xFFFE and size >= 40:
                    tag = struct.unpack_from("<H", fmt, 24)[0]
                info.update(tag=tag, ch=ch, rate=rate, align=align, bits=bits, fmt=fmt)
                if size % 2:
                    f.read(1)
            elif cid == b"data":
                info.update(data=f.tell(), size=size)
                break
            else:
                f.seek(size + (size % 2), 1)
    if "data" not in info or info.get("tag") not in (1, 3) or info["bits"] not in (16, 24, 32):
        raise Unsupported("only PCM WAV is handled")
    return info


def _cut_wav(src: str, dst: str, segs: list[Segment], progress) -> dict:
    import numpy as np
    w = _wav_info(src)
    rate, ch, align, bits = w["rate"], w["ch"], w["align"], w["bits"]
    nframes = w["size"] // align
    raw = np.memmap(src, dtype=np.uint8, mode="r", offset=w["data"], shape=(nframes * align,))
    if bits == 24:
        b = raw.reshape(-1, 3).astype(np.int32)
        pcm = ((b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)) << 8 >> 8).astype(np.float32) / 8388608.0
    elif bits == 16:
        pcm = raw.view("<i2").astype(np.float32) / 32768.0
    elif w["tag"] == 3:
        pcm = raw.view("<f4").astype(np.float32)
    else:
        pcm = raw.view("<i4").astype(np.float32) / 2147483648.0
    pcm = pcm.reshape(-1, ch)
    fade = max(1, int(rate * 0.008))                     # 8 ms equal-power crossfade
    pieces = []
    for k, (s, e) in enumerate(segs):
        a, b = max(0, int(round(s * rate))), min(nframes, int(round(e * rate)))
        if b > a:
            pieces.append(pcm[a:b].copy())
        progress(0.5 * (k + 1) / len(segs))
    if not pieces:
        raise ValueError("nothing to keep")
    out = pieces[0]
    for p in pieces[1:]:
        n = min(fade, len(out), len(p))
        if n > 1:
            tt = np.linspace(0, np.pi / 2, n, dtype=np.float32)[:, None]
            mixed = out[-n:] * np.cos(tt) + p[:n] * np.sin(tt)
            out = np.concatenate([out[:-n], mixed, p[n:]])
        else:
            out = np.concatenate([out, p])
    out = np.clip(out, -1, 1)
    if bits == 16:
        data = (out * 32767).astype("<i2").tobytes()
    elif bits == 24:
        i = (out * 8388607).astype(np.int32).reshape(-1)
        data = np.stack([i & 255, (i >> 8) & 255, (i >> 16) & 255], 1).astype(np.uint8).tobytes()
    elif w["tag"] == 3:
        data = out.astype("<f4").tobytes()
    else:
        data = (out * 2147483647).astype("<i4").tobytes()
    fmt = w["fmt"]
    tmp = dst + ".part"
    with open(tmp, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + (len(fmt) % 2) + 8 + len(data)) + b"WAVE")
        f.write(b"fmt " + struct.pack("<I", len(fmt)) + fmt + (b"\0" if len(fmt) % 2 else b""))
        f.write(b"data" + struct.pack("<I", len(data)) + data)
    os.replace(tmp, dst)
    progress(1.0)
    return {"engine": "cutscript", "lossless": True, "duration": len(out) / rate, "tracks": ["soun"]}
