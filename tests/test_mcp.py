"""MCP server for Claude: protocol handshake and tools, driven against the real app (in-process)."""
import json
import os
import sys
import tempfile

if "cutscript.server" not in sys.modules:
    _home = tempfile.mkdtemp()
    os.environ["HOME"] = os.environ["USERPROFILE"] = _home      # isolate ~/.cutscript

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from cutscript import mcpserver, server  # noqa: E402

WORDS = [("Hello", 0.0, 0.4), ("um,", 0.6, 0.8), ("this", 0.9, 1.1), ("is", 1.2, 1.3), ("the", 1.4, 1.5),
         ("demo.", 1.6, 2.0), ("Uh,", 4.5, 4.7), ("the", 4.8, 4.9), ("end.", 5.0, 5.4)]


@pytest.fixture()
def pid(monkeypatch):
    server.app.state.network = False
    c = TestClient(server.app, base_url="http://127.0.0.1:7777", client=("127.0.0.1", 50000))

    def call(method, path, body=None):
        r = c.request(method, path, json=body, headers={"X-Cutscript-Client": "mcp"})
        if r.status_code >= 400:
            raise mcpserver.ToolError(f"{r.json().get('error') or r.json().get('detail')} (HTTP {r.status_code})")
        return r.json() if "json" in r.headers.get("content-type", "") else r.text
    monkeypatch.setattr(mcpserver, "call", call)
    p = "feed%08d" % len(list(server.PROJECTS.glob("*")))
    d = server.PROJECTS / p
    d.mkdir(parents=True)
    (d / "project.json").write_text(json.dumps({
        "id": p, "name": "mcp-talk.mp4", "source": str(d / "x.mp4"), "owner": "local", "created": 0, "duration": 6.0,
        "has_video": True, "words": [{"w": w, "s": s, "e": e, "del": False} for w, s, e in WORDS],
        "settings": {"pad": 0.08, "max_silence": None}}))
    yield p


def rpc(method, params=None, mid=1):
    return mcpserver.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def run(name, **args):
    r = rpc("tools/call", {"name": name, "arguments": args})
    return r["isError"], r["content"][0]["text"]


def dels(p):
    return [w["del"] for w in server.load(p)["words"]]


def test_handshake_and_tool_list():
    r = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r["protocolVersion"] == "2025-06-18" and "tools" in r["capabilities"]
    assert rpc("initialize", {"protocolVersion": "1999-01-01"})["protocolVersion"] == mcpserver.PROTOCOLS[0]
    assert mcpserver.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = {t["name"] for t in rpc("tools/list")["tools"]}
    assert {"list_projects", "get_transcript", "cut_text", "remove_fillers", "studio_sound", "export"} <= names
    for t in rpc("tools/list")["tools"]:
        assert t["inputSchema"]["type"] == "object" and t["description"]


def test_editing_through_claude(pid):
    err, text = run("get_transcript", project=pid)
    assert not err and "[0-5] 0:00.0  Hello um, this is the demo." in text and "[6-8] 0:04.5" in text
    err, text = run("remove_fillers", project=pid)
    assert "Removed 2 filler" in text and dels(pid) == [0, 1, 0, 0, 0, 0, 1, 0, 0]
    err, text = run("cut_text", project=pid, text="the")              # ambiguous: lists, changes nothing
    assert not err and "Found 2 times" in text and dels(pid)[4] is False
    run("cut_text", project=pid, text="THE", occurrence=2)
    assert dels(pid)[7] is True and dels(pid)[4] is False
    run("cut_text", project=pid, text="this is", restore=False)
    run("cut_text", project=pid, text="this is", restore=True)
    assert dels(pid)[2:4] == [False, False]
    err, text = run("cut_text", project=pid, text="not here")
    assert err
    run("cut_words", project=pid, start=0, end=0)
    assert dels(pid)[0] is True
    assert run("cut_words", project=pid, start=5, end=99)[0]
    run("fix_word", project=pid, index=5, text="demonstration.")
    assert server.load(pid)["words"][5]["w"] == "demonstration."
    run("shorten_pauses", project=pid, max_seconds=0.5)
    assert server.load(pid)["settings"]["max_silence"] == 0.5
    assert server.load(pid)["last_by"] == "claude"
    err, text = run("get_transcript", project=pid, mode="words")
    assert "0:~Hello~" in text and "5:demonstration." in text
    run("restore_all", project=pid)
    assert not any(dels(pid))


def test_project_lookup_and_errors(pid):
    assert "mcp-talk.mp4" in run("list_projects")[1]
    assert not run("get_project", project=pid)[0]
    assert run("get_project", project="no-such-thing")[0]
    assert run("cut_words", project=pid)[0]                           # missing arguments -> tool error, not a crash
    r = mcpserver.handle({"jsonrpc": "2.0", "id": 9, "method": "ping"})
    assert r == {}
    with pytest.raises(LookupError):
        rpc("tools/call", {"name": "nope"})
