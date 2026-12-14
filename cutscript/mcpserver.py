"""Cutscript for Claude: a Model Context Protocol (MCP) server.

Lets any MCP client (Claude Desktop, Claude Code, and other Claude apps that support MCP)
edit your videos through Cutscript. Run with:  cutscript mcp

It speaks MCP over stdio (JSON-RPC 2.0, one message per line) and drives the Cutscript server
running on this computer at 127.0.0.1. No extra packages needed.

What leaves the computer: nothing from Cutscript itself. But whatever a tool *returns* (for
example the transcript text) becomes part of your conversation with Claude, which runs in the
cloud. Your video and audio files are never sent: Claude only gets text and numbers.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, edit

PORT = int(os.environ.get("CUTSCRIPT_PORT", "7777"))
BASE = f"http://127.0.0.1:{PORT}"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_progress_token = None


# ---------------------------------------------------------------- talking to the local Cutscript server
class ToolError(Exception):
    pass


def _up() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def ensure_server() -> None:
    """Start Cutscript in the background if it is not running yet (no window, no browser)."""
    if _up():
        return
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen([sys.executable, "-m", "cutscript", "--no-browser", "--port", str(PORT)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, start_new_session=os.name != "nt")
    for _ in range(120):
        time.sleep(0.25)
        if _up():
            return
    raise ToolError(f"Could not start Cutscript on port {PORT}. Start it with: cutscript --no-browser")


def call(method: str, path: str, body=None):
    ensure_server()
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-Cutscript-Client": "mcp"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if "json" in r.headers.get("Content-Type", "") else raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or e.reason
        except Exception:
            msg = e.reason
        raise ToolError(f"{msg} (HTTP {e.code})") from None


def wait(job: str, label: str) -> dict:
    last = -1.0
    while True:
        j = call("GET", f"/api/job/{job}")
        if j["status"] == "done":
            return j.get("result") or {}
        if j["status"] == "error":
            raise ToolError(f"{label} failed: {j.get('error')}")
        if _progress_token is not None and j["progress"] - last >= 0.02:
            last = j["progress"]
            notify("notifications/progress", {"progressToken": _progress_token, "progress": round(last * 100),
                                               "total": 100, "message": label})
        time.sleep(0.5)


# ---------------------------------------------------------------- helpers
def fmt(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def project(ref: str) -> dict:
    """A project by id, or by (part of) its file name when that is unambiguous."""
    ref = (ref or "").strip()
    items = call("GET", "/api/projects")
    exact = [p for p in items if p["id"] == ref] or [p for p in items if p["name"].lower() == ref.lower()]
    found = exact or [p for p in items if ref.lower() in p["name"].lower()]
    if not found:
        raise ToolError(f"No project matches {ref!r}. Use list_projects.")
    if len(found) > 1 and not exact:
        raise ToolError("Several projects match; use the id:\n" +
                        "\n".join(f"{p['id']}  {p['name']}" for p in found[:20]))
    d = call("GET", f"/api/project/{found[0]['id']}")
    return d


def need_words(d: dict) -> list:
    if not d.get("words"):
        raise ToolError(f"Project {d['id']} is not transcribed yet. Call transcribe first.")
    return d["words"]


def save_dels(d: dict, dels: list[bool]) -> None:
    call("PUT", f"/api/project/{d['id']}", {"words": dels})


def summary(d: dict) -> str:
    words = d.get("words") or []
    s = d["settings"]
    segs = edit.keep_segments(words, d["duration"], pad=s["pad"], max_silence=s["max_silence"])
    final = edit.total(segs)
    cut = sum(1 for w in words if w.get("del"))
    fillers = sum(1 for w in words if not w.get("del") and edit.is_filler(w["w"]))
    st = s.get("studio")
    return (f"{d['name']} (id {d['id']}): original {fmt(d['duration'])}, final {fmt(final)}, "
            f"{cut} of {len(words)} words cut, {fillers} filler sounds left, "
            f"pauses {'limited to ' + str(s['max_silence']) + ' s' if s['max_silence'] else 'kept'}, "
            f"studio sound {st['strength'] if st else 'off'}.")


def find_phrase(words: list, phrase: str) -> list[tuple[int, int]]:
    """Every place the phrase appears, as (first, last) word indexes; punctuation and case ignored."""
    want = [edit.norm(t) for t in phrase.split() if edit.norm(t)]
    if not want:
        return []
    have = [edit.norm(w["w"]) for w in words]
    n = len(want)
    return [(i, i + n - 1) for i in range(len(have) - n + 1) if have[i:i + n] == want]


def transcript_text(words: list, mode: str, start: int, end: int | None) -> str:
    end = len(words) if end is None else min(end + 1, len(words))
    if mode == "words":
        return " ".join(f"{i}:{'~' + w['w'] + '~' if w.get('del') else w['w']}" for i, w in enumerate(words[start:end], start))
    lines, line, first = [], [], start
    for i in range(start, end):
        w = words[i]
        brk = line and (w["s"] - words[i - 1]["e"] > 1.2 or (len(line) >= 30 and words[i - 1]["w"][-1:] in ".?!"))
        if brk:
            lines.append(f"[{first}-{i - 1}] {fmt(words[first]['s'])}  " + " ".join(line))
            line, first = [], i
        line.append(f"~~{w['w']}~~" if w.get("del") else w["w"])
    if line:
        lines.append(f"[{first}-{end - 1}] {fmt(words[first]['s'])}  " + " ".join(line))
    return "\n".join(lines)


# ---------------------------------------------------------------- tools
P = {"type": "string", "description": "Project id or file name (see list_projects)"}
TOOLS: dict[str, dict] = {}


def tool(name: str, description: str, props: dict | None = None, required: list | None = None,
         read_only: bool = False, destructive: bool = False):
    def deco(fn):
        TOOLS[name] = {"fn": fn, "spec": {
            "name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props or {}, "required": required or []},
            "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive, "openWorldHint": False}}}
        return fn
    return deco


@tool("list_projects", "List the video/audio projects in Cutscript on this computer, newest first.", read_only=True)
def t_list(a):
    items = call("GET", "/api/projects")
    if not items:
        return "No projects yet. Use open_file with a path to a video or audio file."
    return "\n".join(f"{p['id']}  {p['name']}  {fmt(p['duration'] or 0)}"
                     + (f" -> {fmt(p['edited'])}" if p["edited"] is not None else "")
                     + ("" if p["transcribed"] else "  (not transcribed)") for p in items)


@tool("open_file", "Open a video or audio file from this computer as a new project (the file is edited in place, never uploaded).",
      {"path": {"type": "string", "description": "Absolute path to the file"}}, ["path"])
def t_open(a):
    pid = call("POST", "/api/open", {"path": a["path"]})["id"]
    return f"Opened as project {pid}. Next: transcribe."


@tool("transcribe", "Transcribe a project with word timestamps, on this computer (Whisper). Needed before text editing. Can take a few minutes for long files.",
      {"project": P, "model": {"type": "string", "enum": ["tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"],
                               "description": "Bigger is more accurate and slower. Default small."},
       "language": {"type": "string", "description": "Language code such as en, uz, ru. Empty = detect."}}, ["project"])
def t_transcribe(a):
    d = project(a["project"])
    job = call("POST", f"/api/project/{d['id']}/transcribe", {"model": a.get("model") or "small", "language": a.get("language") or None})["job"]
    r = wait(job, "Transcribing")
    return f"Transcribed {r.get('words')} words on {r.get('device', 'this computer')}.\n" + summary(project(d["id"]))


@tool("get_project", "Status of one project: lengths, how much is cut, filler sounds left, pauses, studio sound.", {"project": P}, ["project"], read_only=True)
def t_get(a):
    return summary(project(a["project"]))


@tool("get_transcript",
      "Read the transcript. mode 'text' (default): lines like '[120-151] 1:02.4  words...', cut words in ~~strikethrough~~. "
      "mode 'words': every word as 'index:word' (cut ones as ~word~) for exact index work. Use start/end to page long transcripts.",
      {"project": P, "mode": {"type": "string", "enum": ["text", "words"]},
       "start": {"type": "integer", "minimum": 0}, "end": {"type": "integer", "minimum": 0}}, ["project"], read_only=True)
def t_transcript(a):
    d = project(a["project"])
    words = need_words(d)
    return summary(d) + "\n\n" + transcript_text(words, a.get("mode") or "text", int(a.get("start") or 0), a.get("end"))


@tool("cut_text",
      "Cut (or restore) an exact phrase from the video by its words. If the phrase appears more than once, say which "
      "occurrence (1, 2, ...) or 'all'; otherwise the matches are listed and nothing changes.",
      {"project": P, "text": {"type": "string", "description": "The words to cut, as they appear in the transcript"},
       "occurrence": {"type": ["integer", "string"], "description": "1-based number of the match, or 'all'"},
       "restore": {"type": "boolean", "description": "true = bring these words back instead"}}, ["project", "text"], destructive=True)
def t_cut_text(a):
    d = project(a["project"])
    words = need_words(d)
    hits = find_phrase(words, a["text"])
    if not hits:
        raise ToolError(f"{a['text']!r} is not in the transcript. Check get_transcript (spelling there may differ).")
    occ = a.get("occurrence")
    if len(hits) > 1 and occ is None:
        ctx = [f"{n}. words {s}-{e} at {fmt(words[s]['s'])}: ...{' '.join(w['w'] for w in words[max(0, s - 5):e + 6])}..."
               for n, (s, e) in enumerate(hits, 1)]
        return f"Found {len(hits)} times, nothing changed. Call again with occurrence (1-{len(hits)}) or 'all':\n" + "\n".join(ctx)
    if occ not in (None, "all"):
        k = int(occ)
        if not 1 <= k <= len(hits):
            raise ToolError(f"occurrence must be 1-{len(hits)}")
        hits = [hits[k - 1]]
    dels = [bool(w.get("del")) for w in words]
    for s, e in hits:
        for i in range(s, e + 1):
            dels[i] = not a.get("restore")
    save_dels(d, dels)
    return f"{'Restored' if a.get('restore') else 'Cut'} {len(hits)} match(es).\n" + summary(project(d["id"]))


@tool("cut_words", "Cut (or restore) words by index range, inclusive (indexes from get_transcript).",
      {"project": P, "start": {"type": "integer", "minimum": 0}, "end": {"type": "integer", "minimum": 0},
       "restore": {"type": "boolean"}}, ["project", "start", "end"], destructive=True)
def t_cut_words(a):
    d = project(a["project"])
    words = need_words(d)
    s, e = int(a["start"]), int(a["end"])
    if not 0 <= s <= e < len(words):
        raise ToolError(f"range must be within 0-{len(words) - 1}")
    dels = [bool(w.get("del")) for w in words]
    for i in range(s, e + 1):
        dels[i] = not a.get("restore")
    save_dels(d, dels)
    return (f"{'Restored' if a.get('restore') else 'Cut'} words {s}-{e}: \"{' '.join(w['w'] for w in words[s:e + 1])}\"\n"
            + summary(project(d["id"])))


@tool("restore_all", "Undo every cut in a project (all words come back).", {"project": P}, ["project"])
def t_restore(a):
    d = project(a["project"])
    save_dels(d, [False] * len(need_words(d)))
    return "All words restored.\n" + summary(project(d["id"]))


@tool("fix_word", "Correct the spelling of one transcript word (affects subtitles and the transcript, not the audio).",
      {"project": P, "index": {"type": "integer", "minimum": 0}, "text": {"type": "string"}}, ["project", "index", "text"])
def t_fix(a):
    d = project(a["project"])
    words = need_words(d)
    i = int(a["index"])
    if not 0 <= i < len(words):
        raise ToolError(f"index must be within 0-{len(words) - 1}")
    call("PUT", f"/api/project/{d['id']}", {"texts": {str(i): a["text"]}})
    return f"Word {i}: {words[i]['w']!r} -> {a['text'].strip()!r}"


@tool("remove_fillers", "Cut every hesitation sound (um, uh, ee, mm, э...). Real words like 'like' or 'so' are never touched.",
      {"project": P}, ["project"], destructive=True)
def t_fillers(a):
    d = project(a["project"])
    words = need_words(d)
    dels = [bool(w.get("del")) or edit.is_filler(w["w"]) for w in words]
    n = sum(1 for w, x in zip(words, dels) if x and not w.get("del"))
    save_dels(d, dels)
    return f"Removed {n} filler sounds.\n" + summary(project(d["id"]))


@tool("shorten_pauses", "Shorten every silence longer than max_seconds down to that length. Pass null to keep pauses as they are.",
      {"project": P, "max_seconds": {"type": ["number", "null"], "minimum": 0.1, "maximum": 10}}, ["project", "max_seconds"])
def t_pauses(a):
    d = project(a["project"])
    call("PUT", f"/api/project/{d['id']}", {"settings": {"max_silence": a.get("max_seconds")}})
    return summary(project(d["id"]))


@tool("studio_sound", "Remove background noise and make the voice clearer (noise is learned from the pauses between words). "
      "strength light | medium | strong, or off.",
      {"project": P, "strength": {"type": "string", "enum": ["light", "medium", "strong", "off"]}}, ["project", "strength"])
def t_studio(a):
    d = project(a["project"])
    if a["strength"] == "off":
        call("POST", f"/api/project/{d['id']}/studio", {"strength": None})
        return "Studio sound off."
    r = wait(call("POST", f"/api/project/{d['id']}/studio", {"strength": a["strength"]})["job"], "Studio sound")
    return f"Studio sound {r['strength']} on (noise {r['noise']}). Exports will use the clean voice."


@tool("export", "Render the edited result to a file on this computer and return its path. mp4 and wav are cut losslessly "
      "and instantly when nothing needs re-drawing; vertical = 9:16 for Shorts/Reels/TikTok; srt = subtitles; txt = transcript.",
      {"project": P, "format": {"type": "string", "enum": ["mp4", "vertical", "mp3", "wav", "srt", "txt"]},
       "captions": {"type": "boolean", "description": "Burn subtitles into the video"},
       "normalize": {"type": "boolean", "description": "Even out loudness to -14 LUFS"},
       "studio": {"type": "boolean", "description": "Use the studio-sound track if it is on (default true)"}},
      ["project", "format"])
def t_export(a):
    from .security import HOME
    d = project(a["project"])
    f = a["format"]
    out = HOME / "projects" / d["id"] / "exports"
    if f in ("srt", "txt"):
        text = call("GET", f"/api/project/{d['id']}/{f}")
        out.mkdir(parents=True, exist_ok=True)
        p = out / (Path(d["name"]).stem + "." + f)
        p.write_text(text, encoding="utf-8")
        return f"Saved {p}"
    body = {"format": "mp4" if f == "vertical" else f, "vertical": f == "vertical",
            "burn_captions": bool(a.get("captions")), "normalize": bool(a.get("normalize")),
            "studio": a.get("studio", True)}
    t0 = time.time()
    r = wait(call("POST", f"/api/project/{d['id']}/export", body)["job"], "Exporting")
    how = "without re-encoding (original quality)" if r.get("lossless") else "re-encoded"
    return f"Exported {fmt(r['duration'])} in {time.time() - t0:.1f}s, {how}:\n{out / r['file']}"


# ---------------------------------------------------------------- MCP over stdio
def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def notify(method: str, params: dict) -> None:
    send({"jsonrpc": "2.0", "method": method, "params": params})


INSTRUCTIONS = (
    "Cutscript edits video and audio by editing the transcript, entirely on this computer. "
    "Typical flow: list_projects (or open_file) -> transcribe if needed -> get_transcript -> cut_text / cut_words / "
    "remove_fillers / shorten_pauses / studio_sound -> export. Cuts are non-destructive: restore brings words back. "
    "If the project is open in the Cutscript window, the user sees your edits live and can press Undo."
)


def handle(msg: dict) -> dict | None:
    global _progress_token
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None                                    # notifications (initialized, cancelled): nothing to answer
    if method == "initialize":
        want = params.get("protocolVersion")
        return {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "cutscript", "title": "Cutscript", "version": __version__},
                "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [t["spec"] for t in TOOLS.values()]}
    if method == "tools/call":
        t = TOOLS.get(params.get("name"))
        if not t:
            raise LookupError(f"unknown tool {params.get('name')}")
        _progress_token = (params.get("_meta") or {}).get("progressToken")
        try:
            text = t["fn"](params.get("arguments") or {})
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except (ToolError, KeyError, ValueError, TypeError) as e:
            return {"content": [{"type": "text", "text": str(e) if isinstance(e, ToolError) else f"Bad arguments: {e}"}],
                    "isError": True}
        finally:
            _progress_token = None
    if method in ("resources/list", "prompts/list"):
        return {method.split("/")[0]: []}
    raise NotImplementedError(method)


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    print(f"cutscript mcp {__version__} -> {BASE}", file=sys.stderr)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        try:
            res = handle(msg)
            if res is not None:
                send({"jsonrpc": "2.0", "id": msg["id"], "result": res})
        except NotImplementedError as e:
            send({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32601, "message": f"method not found: {e}"}})
        except LookupError as e:
            send({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32602, "message": str(e)}})
        except Exception as e:                          # keep the server alive whatever happens
            send({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": str(e)}})


if __name__ == "__main__":
    main()
