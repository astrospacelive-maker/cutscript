"""Minimal ISO-BMFF (MP4 / MOV / M4A) reader and writer, pure Python.

Enough of the format to copy compressed samples between files without decoding them:
tracks, sample tables (stts/ctts/stss/stsz/stsc/stco/co64), edit lists and the
codec configuration (stsd), which is copied byte-for-byte.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf"}


class Unsupported(Exception):
    """The file uses MP4 features this engine does not handle; callers fall back."""


@dataclass
class Box:
    type: bytes
    start: int          # offset of the header in the file / buffer
    size: int           # whole box size
    hdr: int            # header length (8 or 16)
    data: bytes = b""   # payload (only for boxes we read)
    kids: list["Box"] = field(default_factory=list)

    def find(self, *path: bytes) -> "Box | None":
        cur = self
        for t in path:
            cur = next((k for k in cur.kids if k.type == t), None)
            if cur is None:
                return None
        return cur


def _iter_boxes(buf: bytes, start: int, end: int, base: int = 0):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from(">I4s", buf, pos)
        hdr = 8
        if size == 1:
            size = struct.unpack_from(">Q", buf, pos + 8)[0]; hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            raise Unsupported("corrupt box " + typ.decode("latin1"))
        b = Box(typ, base + pos, size, hdr, buf[pos + hdr: pos + size])
        if typ in CONTAINERS:
            b.kids = list(_iter_boxes(buf, pos + hdr, pos + size, base))
        yield b
        pos += size


def _top_level(f) -> list[tuple[bytes, int, int, int]]:
    """(type, start, size, header) of the file's top-level boxes, without reading mdat."""
    out, pos = [], 0
    f.seek(0, 2); end = f.tell()
    while pos + 8 <= end:
        f.seek(pos)
        h = f.read(16)
        size, typ = struct.unpack(">I4s", h[:8]); hdr = 8
        if size == 1:
            size = struct.unpack(">Q", h[8:16])[0]; hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            raise Unsupported("corrupt file")
        out.append((typ, pos, size, hdr))
        pos += size
    return out


def _fullbox(data: bytes) -> tuple[int, int, bytes]:
    return data[0], int.from_bytes(data[1:4], "big"), data[4:]


@dataclass
class Track:
    kind: str                     # "vide" | "soun"
    track_id: int
    timescale: int
    raw: Box                      # the trak box (for tkhd / mdhd / hdlr / minf headers)
    stsd: bytes                   # full stsd box payload (codec config, copied verbatim)
    offsets: list[int]
    sizes: list[int]
    dts: list[int]
    durs: list[int]
    cts: list[int]                # composition offsets (0 if no ctts)
    sync: list[bool]
    shift: int                    # media time shown at presentation 0 (from the edit list)
    ctts_version: int = 0
    has_ctts: bool = False
    has_stss: bool = False

    def pts(self, i: int) -> int:
        return self.dts[i] + self.cts[i] - self.shift


@dataclass
class Movie:
    path: str
    ftyp: bytes
    mvhd: bytes                   # mvhd payload
    timescale: int
    tracks: list[Track]


def _parse_track(trak: Box, movie_ts: int, strict: bool = True) -> Track | None:
    hdlr = trak.find(b"mdia", b"hdlr")
    kind = hdlr.data[8:12].decode("latin1") if hdlr else ""
    if kind not in ("vide", "soun"):
        return None
    tkhd_v, _, tk = _fullbox(trak.find(b"tkhd").data)
    track_id = struct.unpack_from(">I", tk, 16 if tkhd_v == 1 else 8)[0]
    mv, _, md = _fullbox(trak.find(b"mdia", b"mdhd").data)
    timescale = struct.unpack_from(">I", md, 16 if mv == 1 else 8)[0]
    stbl = trak.find(b"mdia", b"minf", b"stbl")
    if stbl is None:
        raise Unsupported("no sample table")
    get = lambda t: stbl.find(t)

    stsd = get(b"stsd")
    if struct.unpack_from(">I", stsd.data, 4)[0] != 1:
        raise Unsupported("several codec configurations in one track")

    # sizes
    _, _, z = _fullbox(get(b"stsz").data)
    fixed, n = struct.unpack_from(">II", z, 0)
    sizes = [fixed] * n if fixed else list(struct.unpack_from(f">{n}I", z, 8))

    # decode times
    _, _, t = _fullbox(get(b"stts").data)
    cnt = struct.unpack_from(">I", t, 0)[0]
    durs: list[int] = []
    for k in range(cnt):
        c, d = struct.unpack_from(">II", t, 4 + 8 * k)
        durs.extend([d] * c)
    if len(durs) != n:
        raise Unsupported("stts does not match stsz")
    dts, acc = [], 0
    for d in durs:
        dts.append(acc); acc += d

    # composition offsets
    cts, has_ctts, ctts_v = [0] * n, False, 0
    if get(b"ctts"):
        ctts_v, _, c = _fullbox(get(b"ctts").data)
        has_ctts = True
        cnt = struct.unpack_from(">I", c, 0)[0]
        fmt = ">Ii" if ctts_v == 1 else ">II"
        i = 0
        for k in range(cnt):
            c_n, off = struct.unpack_from(fmt, c, 4 + 8 * k)
            if off > 0x7FFFFFFF:            # some muxers write negatives in version 0
                off -= 1 << 32
            for _ in range(c_n):
                cts[i] = off; i += 1

    # sync samples
    if get(b"stss"):
        _, _, s = _fullbox(get(b"stss").data)
        cnt = struct.unpack_from(">I", s, 0)[0]
        sync = [False] * n
        for v in struct.unpack_from(f">{cnt}I", s, 4):
            if 1 <= v <= n:
                sync[v - 1] = True
        has_stss = True
    else:
        sync, has_stss = [True] * n, False

    # chunk offsets
    if get(b"stco"):
        _, _, c = _fullbox(get(b"stco").data)
        cnt = struct.unpack_from(">I", c, 0)[0]
        chunks = list(struct.unpack_from(f">{cnt}I", c, 4))
    elif get(b"co64"):
        _, _, c = _fullbox(get(b"co64").data)
        cnt = struct.unpack_from(">I", c, 0)[0]
        chunks = list(struct.unpack_from(f">{cnt}Q", c, 4))
    else:
        raise Unsupported("no chunk offsets")
    _, _, sc = _fullbox(get(b"stsc").data)
    cnt = struct.unpack_from(">I", sc, 0)[0]
    runs = [struct.unpack_from(">III", sc, 4 + 12 * k) for k in range(cnt)]
    offsets, si = [], 0
    for r, (first, per, _desc) in enumerate(runs):
        last = runs[r + 1][0] - 1 if r + 1 < len(runs) else len(chunks)
        for ch in range(first - 1, last):
            pos = chunks[ch]
            for _ in range(per):
                if si >= n:
                    break
                offsets.append(pos); pos += sizes[si]; si += 1
    if len(offsets) != n:
        raise Unsupported("stsc does not match stsz")

    # existing edit list: we understand "skip N units then play" (encoder delay / B-frame shift)
    shift = 0
    elst = trak.find(b"edts", b"elst")
    if elst:
        ev, _, e = _fullbox(elst.data)
        cnt = struct.unpack_from(">I", e, 0)[0]
        entries = []
        for k in range(cnt):
            if ev == 1:
                dur, mt, rate = struct.unpack_from(">QqI", e, 4 + 20 * k)
            else:
                dur, mt, rate = struct.unpack_from(">IiI", e, 4 + 12 * k)
            entries.append((dur, mt))
        real = [x for x in entries if x[1] != -1]
        if len(real) > 1 and strict:
            raise Unsupported("source already has a complex edit list")
        empty = sum(d for d, mt in entries if mt == -1)
        shift = (real[0][1] if real else 0) - round(empty * timescale / movie_ts)
    return Track(kind, track_id, timescale, trak, stsd.data, offsets, sizes, dts, durs, cts, sync,
                 shift, ctts_v, has_ctts, has_stss)


def read(path: str, strict: bool = True) -> Movie:
    """strict=False also opens files with several edits (e.g. our own exports) for inspection."""
    with open(path, "rb") as f:
        tops = _top_level(f)
        types = [t for t, *_ in tops]
        if b"moov" not in types:
            raise Unsupported("not an MP4/MOV file")
        if b"moof" in types:
            raise Unsupported("fragmented MP4")
        ftyp = b""
        for typ, start, size, hdr in tops:
            if typ == b"ftyp":
                f.seek(start + hdr); ftyp = f.read(size - hdr)
            if typ == b"moov":
                f.seek(start); moov_buf = f.read(size)
    moov = next(_iter_boxes(moov_buf, 0, len(moov_buf)))
    mvhd = moov.find(b"mvhd").data
    v = mvhd[0]
    movie_ts = struct.unpack_from(">I", mvhd, 4 + (16 if v == 1 else 8))[0]
    tracks = [t for t in (_parse_track(k, movie_ts, strict) for k in moov.kids if k.type == b"trak") if t]
    if not tracks:
        raise Unsupported("no audio or video track")
    return Movie(path, ftyp or b"isom\x00\x00\x02\x00isomiso2mp41", mvhd, movie_ts, tracks)


# ------------------------------------------------------------------ writing
def box(typ: bytes, payload: bytes) -> bytes:
    if len(payload) + 8 > 0xFFFFFFFF:
        return struct.pack(">I4sQ", 1, typ, len(payload) + 16) + payload
    return struct.pack(">I4s", len(payload) + 8, typ) + payload


def full(typ: bytes, version: int, flags: int, payload: bytes) -> bytes:
    return box(typ, bytes([version]) + flags.to_bytes(3, "big") + payload)


def patch_duration(payload: bytes, kind: bytes, duration: int) -> bytes:
    """Rewrite the duration field of an mvhd / tkhd / mdhd payload."""
    p = bytearray(payload)
    v = p[0]
    if kind == b"tkhd":
        off = 4 + (24 if v == 1 else 20)       # created, modified, track_id, reserved
    else:                                     # mvhd / mdhd: created, modified, timescale
        off = 4 + (20 if v == 1 else 12)
    if v == 1:
        struct.pack_into(">Q", p, off, duration)
    else:
        struct.pack_into(">I", p, off, min(duration, 0xFFFFFFFF))
    return bytes(p)
