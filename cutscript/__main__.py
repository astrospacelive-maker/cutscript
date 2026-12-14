"""cutscript [video] | cutscript mcp

cutscript [video] [--port 7777] [--host 127.0.0.1] [--no-browser] [--autostart on|off]"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path


def autostart(enable: bool, port: int) -> None:
    """Start Cutscript silently when you log in, so the local server is always there."""
    if os.name == "nt":
        startup = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
        vbs = startup / "cutscript.vbs"
        if enable:
            exe = Path(sys.executable).with_name("pythonw.exe")
            exe = exe if exe.exists() else Path(sys.executable)
            vbs.write_text('CreateObject("WScript.Shell").Run """{}"" -m cutscript --no-browser --port {}", 0\n'
                           .format(exe, port), encoding="utf-8")
            print(f"autostart on: {vbs}")
        else:
            vbs.unlink(missing_ok=True)
            print("autostart off")
    else:
        d = Path.home() / ".config/autostart"
        f = d / "cutscript.desktop"
        if enable:
            d.mkdir(parents=True, exist_ok=True)
            f.write_text(f"[Desktop Entry]\nType=Application\nName=Cutscript\n"
                         f"Exec={sys.executable} -m cutscript --no-browser --port {port}\n")
            print(f"autostart on: {f}")
        else:
            f.unlink(missing_ok=True)
            print("autostart off")


def main() -> None:
    if sys.argv[1:2] == ["mcp"]:                     # cutscript mcp: MCP server for Claude (stdio)
        from .mcpserver import main as mcp_main
        return mcp_main()
    ap = argparse.ArgumentParser(prog="cutscript", description="Edit video by editing text. 100% local.")
    ap.add_argument("video", nargs="?", help="open this file right away")
    ap.add_argument("--port", type=int, default=7777)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to use it from other devices on your network")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--autostart", choices=["on", "off"], help="start with the computer")
    a = ap.parse_args()

    if a.autostart:
        autostart(a.autostart == "on", a.port)
        return

    import socket
    url = f"http://127.0.0.1:{a.port}/"
    with socket.socket() as s:                       # already running (e.g. autostart)? just open it
        if s.connect_ex(("127.0.0.1", a.port)) == 0:
            if a.video:
                import json, urllib.request
                req = urllib.request.Request(url + "api/open", json.dumps({"path": a.video}).encode(),
                                             {"Content-Type": "application/json"})
                pid = json.load(urllib.request.urlopen(req))["id"]
                url += f"#{pid}"
            if not a.no_browser:
                webbrowser.open(url)
            print(f"Cutscript is already running at {url}")
            return

    from .server import app, open_path
    from . import security
    app.state.network = a.host not in ("127.0.0.1", "localhost", "::1")
    app.state.port = a.port
    if a.video:
        url += f"#{open_path(a.video)}"
    if not a.no_browser:
        threading.Timer(1.2, webbrowser.open, (url,)).start()
    print(f"Cutscript running at {url}  (Ctrl+C to stop)")
    if app.state.network:
        ip = socket.gethostbyname(socket.gethostname())
        tok = security.load_config()["admin_token"]
        print(f"Shared on your network. Superadmin link (keep it secret): http://{ip}:{a.port}/?token={tok}")
        print("Create invite links for other people in Settings > People.")
    import uvicorn
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
