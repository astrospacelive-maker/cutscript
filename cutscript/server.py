"""Local web server. Everything (files, transcription, rendering) stays on this computer.

Security model is in security.py and PRIVACY.md.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, edit, engine, media, security

HOME = security.HOME
PROJECTS = HOME / "projects"
STATIC = Path(__file__).parent / "static"
PID_RE = re.compile(r"^[0-9a-f]{12}$")
MAX_UPLOAD = 20 * 1024**3                     # 20 GB
app = FastAPI(title="Cutscript", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
app.state.network = False                     # set by __main__ when --host is not loopback
app.state.port = 7777
jobs: dict[str, dict] = {}
# Transcriptions run one at a time (each in its own child process) so the computer stays responsive.
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
STT_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stt")


# ---------------------------------------------------------------- guard every request
@app.middleware("http")
async def guard(request: Request, call_next):
    if not security.host_allowed(request, app.state.network):
        return JSONResponse({"error": "host not allowed"}, 403)
    # ?token=... from an invite link: check it once, then swap it for a signed session cookie
    # (step 1 of 2 if the account has two-factor on) and drop it from the URL.
    tok = request.query_params.get("token")
    if tok and request.method == "GET" and request.url.path == "/" and not security.is_local(request):
        ip = request.client.host if request.client else "?"
        if security.too_many_attempts("code:" + ip):
            return RedirectResponse("/login.html?e=slow", 303)
        acct = security.account_for_token(tok)
        if not acct:
            security.note_failure("code:" + ip)
            return RedirectResponse("/login.html?e=code", 303)
        stage = "2fa" if acct.get("totp") else "full"
        value, life = security.make_session(acct["id"], stage)
        r = RedirectResponse("/login.html?step=2fa" if stage == "2fa" else "/", 303)
        _set_cookie(r, value, life)
        return r
    who = security.principal(request)
    public = request.url.path in ("/", "/index.html", "/login.html", "/login.js", "/theme.js", "/api/login/2fa", "/api/logout") or \
        request.url.path.startswith(("/style.css", "/icon", "/manifest", "/sw.js"))
    if who is None and not public:
        return JSONResponse({"error": "access token required"}, 401)
    if who is None and request.url.path in ("/", "/index.html"):
        return FileResponse(STATIC / "login.html")
    if request.method not in ("GET", "HEAD", "OPTIONS") and security.cross_site(request):
        return JSONResponse({"error": "cross-site request blocked"}, 403)
    request.state.who = who
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Content-Security-Policy",
                            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
    return resp


def _set_cookie(resp: Response, value: str, life: int) -> None:
    resp.set_cookie(security.COOKIE, value, httponly=True, samesite="strict", max_age=life, path="/")


def who(request: Request) -> dict:
    return request.state.who


def require_admin(request: Request) -> None:
    if who(request)["role"] != "admin":
        raise HTTPException(403, "superadmin only")


# ---------------------------------------------------------------- projects
def pdir(pid: str) -> Path:
    if not PID_RE.match(pid or "") or not (PROJECTS / pid / "project.json").exists():
        raise HTTPException(404, "project not found")
    return PROJECTS / pid


def load(pid: str) -> dict:
    return json.loads((pdir(pid) / "project.json").read_text(encoding="utf-8"))


def own(pid: str, request: Request) -> dict:
    """Load a project the caller may access (users see only their own; superadmin sees all)."""
    d = load(pid)
    u = who(request)
    if u["role"] != "admin" and d.get("owner") != u["id"]:
        raise HTTPException(404, "project not found")
    return d


def save(pid: str, data: dict) -> None:
    p = PROJECTS / pid / "project.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def create_project(src: Path, name: str, owner: str = "local", in_place: bool = False) -> str:
    pid = uuid.uuid4().hex[:12]
    d = PROJECTS / pid
    d.mkdir(parents=True)
    info = media.probe(str(src))
    if not info["audio"]:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, "this file has no audio track")
    save(pid, {"id": pid, "name": name, "source": str(src), "in_place": in_place, "owner": owner,
               "created": time.time(), "duration": info["duration"], "has_video": info["video"],
               "words": None, "settings": {"pad": 0.08, "max_silence": None}})
    return pid


def open_path(path: str) -> str:
    """Used by the CLI: edit a file in place (no copy)."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise SystemExit(f"not a file: {p}")
    return create_project(p, p.name, in_place=True)


# ---------------------------------------------------------------- jobs
def run_job(kind: str, pid: str, owner: str, fn, worker: ThreadPoolExecutor | None = None) -> str:
    jid = uuid.uuid4().hex[:10]
    jobs[jid] = {"id": jid, "kind": kind, "project": pid, "owner": owner, "progress": 0.0, "status": "running"}

    def work():
        try:
            res = fn(lambda p: jobs[jid].__setitem__("progress", round(p, 3)))
            jobs[jid].update(status="done", progress=1.0, result=res)
        except Exception as e:  # surfaced to the UI
            jobs[jid].update(status="error", error=str(e))
    if worker:
        jobs[jid]["status"] = "running"
        worker.submit(work)                   # queued: progress stays 0 until its turn
    else:
        threading.Thread(target=work, daemon=True).start()
    return jid


@app.get("/api/job/{jid}")
def job(jid: str, request: Request):
    j = jobs.get(jid)
    if not j or (who(request)["role"] != "admin" and j["owner"] != who(request)["id"]):
        raise HTTPException(404)
    return {k: v for k, v in j.items() if k != "owner"}


# ---------------------------------------------------------------- api
@app.get("/api/me")
def me(request: Request):
    cfg = security.load_config()
    return who(request) | {"version": __version__, "network": app.state.network, "defaults": cfg["defaults"]}


@app.put("/api/me")
async def me_update(request: Request):
    body = await request.json()
    return {"name": security.rename(who(request)["id"], str(body.get("name", "")))}


@app.get("/api/projects")
def projects(request: Request):
    u, out = who(request), []
    for f in sorted(PROJECTS.glob("*/project.json"), key=lambda f: f.stat().st_mtime, reverse=True):
        d = json.loads(f.read_text(encoding="utf-8"))
        if u["role"] == "admin" or d.get("owner") == u["id"]:
            out.append({k: d.get(k) for k in ("id", "name", "duration", "created", "owner", "has_video")} |
                       {"transcribed": d["words"] is not None,
                        "edited": round(edit.total(_segments(d)), 2) if d["words"] else None})
    return out


@app.post("/api/upload")
async def upload(file: UploadFile, request: Request):
    name = Path(file.filename or "video.mp4").name[:200]
    tmpdir = PROJECTS / ("_up_" + uuid.uuid4().hex[:8])
    tmpdir.mkdir(parents=True)
    dst = tmpdir / ("source" + Path(name).suffix.lower()[:8])
    size = 0
    try:
        with dst.open("wb") as f:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "file too large")
                f.write(chunk)
        pid = create_project(dst, name, owner=who(request)["id"])
        final = PROJECTS / pid / dst.name
        shutil.move(str(dst), final)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    d = load(pid); d["source"] = str(final); save(pid, d)
    return {"id": pid}


@app.post("/api/open")
async def open_local(request: Request):
    """Open a file that is already on this computer, in place (CLI). Superadmin only."""
    require_admin(request)
    p = Path((await request.json()).get("path", "")).expanduser().resolve()
    if not p.is_file():
        raise HTTPException(400, f"not a file: {p}")
    return {"id": create_project(p, p.name, in_place=True)}


@app.get("/api/project/{pid}")
def get_project(pid: str, request: Request):
    d = own(pid, request)
    return {k: v for k, v in d.items() if k != "source"} | {"rev": _rev(pid)}   # never leak server paths


def _rev(pid: str) -> int:
    """Changes whenever the project is saved, by the app, another window or Claude (MCP)."""
    return (pdir(pid) / "project.json").stat().st_mtime_ns


@app.get("/api/project/{pid}/rev")
def project_rev(pid: str, request: Request):
    d = own(pid, request)
    return {"rev": _rev(pid), "by": d.get("last_by", "app")}


@app.put("/api/project/{pid}")
async def put_project(pid: str, request: Request):
    body = await request.json()
    d = own(pid, request)
    if "words" in body and d["words"] is not None:
        dels = body["words"]                      # list of bools, same length as words
        if not isinstance(dels, list) or len(dels) != len(d["words"]):
            raise HTTPException(400, "word count mismatch")
        for w, x in zip(d["words"], dels):
            w["del"] = bool(x)
    if isinstance(body.get("texts"), dict) and d["words"] is not None:   # typo fixes: {"12": "Tashkent"}
        for k, v in body["texts"].items():
            i = int(k)
            if 0 <= i < len(d["words"]) and isinstance(v, str) and v.strip():
                d["words"][i]["w"] = v.strip()[:80]
    if isinstance(body.get("settings"), dict):
        s = body["settings"]
        if "pad" in s:
            d["settings"]["pad"] = min(max(float(s["pad"]), 0.0), 0.5)
        if "max_silence" in s:
            d["settings"]["max_silence"] = None if s["max_silence"] is None else min(max(float(s["max_silence"]), 0.1), 10.0)
    d["last_by"] = "claude" if request.headers.get("x-cutscript-client") == "mcp" else "app"
    save(pid, d)
    return {"ok": True, "rev": _rev(pid)}


@app.delete("/api/project/{pid}")
def delete_project(pid: str, request: Request):
    own(pid, request)
    shutil.rmtree(pdir(pid), ignore_errors=True)   # a file opened in place from the CLI lives elsewhere: untouched
    return {"ok": True}


@app.post("/api/project/{pid}/transcribe")
async def start_transcribe(pid: str, request: Request):
    body = await request.json() if (await request.body()) else {}
    d = own(pid, request)
    model = body.get("model") or "small"
    if model not in ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"):
        raise HTTPException(400, "unknown model")

    def fn(progress):
        from .transcribe import run_isolated
        r = run_isolated(d["source"], model, body.get("language") or None, progress)
        dd = load(pid)
        dd.update(words=r["words"], language=r["language"], model=r["model"])
        save(pid, dd)
        return {"words": len(r["words"]), "device": r["device"]}
    return {"job": run_job("transcribe", pid, who(request)["id"], fn, STT_WORKER)}


# ---------------------------------------------------------------- Studio Sound
STUDIO_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio")


def _studio_file(pid: str, d: dict) -> Path | None:
    """The enhanced soundtrack, when Studio Sound is on and has been rendered."""
    f = pdir(pid) / "studio.wav"
    return f if d["settings"].get("studio") and f.is_file() else None


@app.post("/api/project/{pid}/studio")
async def studio_sound(pid: str, request: Request):
    """{"strength": "light" | "medium" | "strong"} renders the clean voice track; null turns it off."""
    body = await request.json() if (await request.body()) else {}
    d = own(pid, request)
    strength = body.get("strength")
    if strength is None:
        d["settings"].pop("studio", None)
        d["last_by"] = "claude" if request.headers.get("x-cutscript-client") == "mcp" else "app"
        save(pid, d)
        (pdir(pid) / "studio.wav").unlink(missing_ok=True)
        return {"ok": True, "studio": None}
    if strength not in engine.studio.STRENGTH:
        raise HTTPException(400, "strength must be light, medium or strong")
    by = "claude" if request.headers.get("x-cutscript-client") == "mcp" else "app"

    def fn(progress):
        x = media.decode_audio(d["source"], engine.studio.RATE)
        progress(0.1)
        y, info = engine.studio.enhance(x[:, 0] if x.shape[1] == 1 else x, d["words"], strength,
                                        lambda p: progress(0.1 + 0.85 * p))
        f = pdir(pid) / "studio.wav"
        tmp = f.with_suffix(".part")
        engine.studio.write_wav(str(tmp), y)
        tmp.replace(f)
        dd = load(pid)
        dd["settings"]["studio"] = {"strength": strength, "noise": info["noise"], "at": time.time()}
        dd["last_by"] = by
        save(pid, dd)
        return dd["settings"]["studio"]
    return {"job": run_job("studio", pid, who(request)["id"], fn, STUDIO_WORKER)}


def _segments(d: dict) -> list:
    s = d["settings"]
    return edit.keep_segments(d["words"] or [], d["duration"], pad=s["pad"], max_silence=s["max_silence"])


@app.get("/api/project/{pid}/srt")
def get_srt(pid: str, request: Request):
    d = own(pid, request)
    text = edit.srt(edit.captions(d["words"] or [], _segments(d)))
    name = re.sub(r'[^\w\-. ]', "_", Path(d["name"]).stem) + ".srt"
    return Response(text, media_type="application/x-subrip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/project/{pid}/txt")
def get_txt(pid: str, request: Request):
    d = own(pid, request)
    text = " ".join(w["w"] for w in d["words"] or [] if not w.get("del"))
    name = re.sub(r'[^\w\-. ]', "_", Path(d["name"]).stem) + ".txt"
    return Response(text + "\n", media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/project/{pid}/export")
async def export(pid: str, request: Request):
    body = await request.json() if (await request.body()) else {}
    d = own(pid, request)
    segs = _segments(d)
    if not segs:
        raise HTTPException(400, "everything is deleted")
    out = pdir(pid) / "exports"
    out.mkdir(exist_ok=True)
    fmt = body.get("format", "mp4")
    if fmt not in ("mp4", "mp3", "wav"):
        raise HTTPException(400, "unknown format")
    if fmt == "mp4" and not d["has_video"]:
        fmt = "mp3"
    vertical = bool(body.get("vertical")) and fmt == "mp4"
    suffix = "-vertical" if vertical else ""
    stem = re.sub(r'[^\w\-. ]', "_", Path(d["name"]).stem)
    dst = out / (stem + f"-edited{suffix}.{fmt}")
    src_ext = Path(d["source"]).suffix.lower()
    # Cutscript Engine: copy the original frames untouched when nothing has to be re-drawn or re-mixed
    studio = _studio_file(pid, d) if body.get("studio", True) else None
    # Cutscript Engine: copy the original frames untouched when nothing has to be re-drawn or re-mixed.
    # With Studio Sound on, a WAV export is cut losslessly from the clean track instead.
    cut_src = str(studio) if (studio and fmt == "wav") else d["source"]
    lossless = (not vertical and not body.get("burn_captions") and not body.get("normalize")
                and ((fmt == "mp4" and d["has_video"] and src_ext in engine.smartcut.MP4_EXT and not studio)
                     or (fmt == "wav" and Path(cut_src).suffix.lower() == ".wav")))

    def fn(progress):
        if lossless:
            ldst = out / (stem + "-edited" + (src_ext if fmt == "mp4" else ".wav"))
            try:
                info = engine.cut(cut_src, str(ldst), segs, progress)
                return {"file": ldst.name, "duration": round(info["duration"], 2), "engine": "cutscript", "lossless": True}
            except (engine.Unsupported, ValueError, OSError):
                pass                      # unusual file: fall through to the re-encoding path
        srt_path = None
        if body.get("burn_captions") and fmt == "mp4":
            srt_path = str(out / "captions.srt")
            caps = edit.captions(d["words"] or [], segs, max_chars=24 if vertical else 42)
            Path(srt_path).write_text(edit.srt(caps), encoding="utf-8")
        media.render(d["source"], str(dst), segs, d["has_video"], True, srt_path, progress,
                     vertical=vertical, normalize=bool(body.get("normalize")), fmt=fmt,
                     audio_src=str(studio) if studio else None)
        return {"file": dst.name, "duration": round(edit.total(segs), 2), "engine": "ffmpeg", "lossless": False}
    return {"job": run_job("export", pid, who(request)["id"], fn)}


@app.get("/api/project/{pid}/download/{name}")
def download(pid: str, name: str, request: Request):
    own(pid, request)
    f = pdir(pid) / "exports" / Path(name).name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, filename=f.name)


@app.get("/api/project/{pid}/thumb")
def thumb(pid: str, request: Request):
    d = own(pid, request)
    f = pdir(pid) / "thumb.jpg"
    if not f.exists():
        if not d["has_video"]:
            raise HTTPException(404)
        media.thumbnail(d["source"], str(f), at=min(1.0, d["duration"] / 3))
    return FileResponse(f, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/project/{pid}/peaks")
def get_peaks(pid: str, request: Request):
    d = own(pid, request)
    f = pdir(pid) / "peaks.json"
    if not f.exists():
        f.write_text(json.dumps(media.peaks(d["source"])), "utf-8")
    return JSONResponse(json.loads(f.read_text("utf-8")), headers={"Cache-Control": "private, max-age=86400"})


@app.get("/media/{pid}")
def source_media(pid: str, request: Request):
    return FileResponse(own(pid, request)["source"])     # Starlette handles Range (seeking)


@app.get("/media/{pid}/studio")
def studio_media(pid: str, request: Request):
    f = pdir(pid) / "studio.wav"
    own(pid, request)
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="audio/wav", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- Claude (MCP) setup
@app.get("/api/mcp")
def mcp_setup(request: Request):
    """How to connect a Claude app to Cutscript on this computer (superadmin only: it shows local paths)."""
    require_admin(request)
    import os
    import sys
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":                  # autostart runs windowless; MCP needs stdio
        exe = exe.with_name("python.exe")
    if os.name == "nt":
        cfg = r"%APPDATA%\Claude\claude_desktop_config.json"
    elif sys.platform == "darwin":
        cfg = "~/Library/Application Support/Claude/claude_desktop_config.json"
    else:
        cfg = "~/.config/Claude/claude_desktop_config.json"
    env = {} if app.state.port == 7777 else {"CUTSCRIPT_PORT": str(app.state.port)}
    return {"command": str(exe), "args": ["-m", "cutscript", "mcp"], "env": env, "desktop_config": cfg}


# ---------------------------------------------------------------- superadmin
def _du(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


@app.get("/api/admin")
def admin_info(request: Request):
    require_admin(request)
    cfg = security.load_config()
    counts: dict[str, int] = {}
    for f in PROJECTS.glob("*/project.json"):
        o = json.loads(f.read_text("utf-8")).get("owner", "local")
        counts[o] = counts.get(o, 0) + 1
    import socket
    lan = f"http://{socket.gethostbyname(socket.gethostname())}:{app.state.port}" if app.state.network else None
    return {"version": __version__, "network": app.state.network, "port": app.state.port, "lan_base": lan,
            "storage_bytes": _du(PROJECTS), "projects": sum(counts.values()), "local_projects": counts.get("local", 0),
            "data_dir": str(HOME), "defaults": cfg["defaults"], "admin_two_factor": bool(cfg.get("admin_totp")),
            "users": [{"id": u["id"], "name": u["name"], "created": u["created"], "projects": counts.get(u["id"], 0),
                       "two_factor": bool(u.get("totp"))}
                      for u in cfg["users"]]}


@app.post("/api/admin/users")
async def admin_add_user(request: Request):
    require_admin(request)
    u = security.add_user(str((await request.json()).get("name", "")).strip())
    return {"id": u["id"], "name": u["name"], "path": f"/?token={u['token']}"}


@app.delete("/api/admin/users/{uid}")
def admin_remove_user(uid: str, request: Request):
    require_admin(request)
    if not security.remove_user(uid):
        raise HTTPException(404)
    return {"ok": True}


@app.delete("/api/admin/users/{uid}/2fa")
def admin_reset_2fa(uid: str, request: Request):
    """For someone who lost their phone: turns their two-factor off so they can set it up again."""
    require_admin(request)
    if not security.account_by_id(uid) or uid == "local":
        raise HTTPException(404)
    security.set_totp(uid, None)
    return {"ok": True}


# ---------------------------------------------------------------- sign-in, step 2 + two-factor setup
@app.post("/api/login/2fa")
async def login_2fa(request: Request):
    sess = security.read_session(request.cookies.get(security.COOKIE, ""))
    if not sess or sess["stage"] != "2fa":
        raise HTTPException(401, "Your sign-in expired. Open your link again.")
    key = "2fa:" + sess["acct"]
    if security.too_many_attempts(key, limit=5):
        raise HTTPException(429, "Too many wrong codes. Wait 5 minutes and try again.")
    code = str((await request.json()).get("code", ""))
    if not security.verify_account_code(sess["acct"], code):
        security.note_failure(key)
        raise HTTPException(401, "That code didn't match. Use the newest code in your authenticator app.")
    value, life = security.make_session(sess["acct"], "full")
    r = JSONResponse({"ok": True})
    _set_cookie(r, value, life)
    return r


@app.post("/api/logout")
def logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie(security.COOKIE, path="/")
    return r


_totp_setup: dict[str, str] = {}             # account -> secret waiting for its first code


@app.post("/api/2fa/setup")
def twofa_setup(request: Request):
    import segno
    w = who(request)
    secret = _totp_setup[w["id"]] = security.new_totp_secret()
    label = "Admin" if w["id"] == "local" else w["name"]
    uri = security.totp_uri(secret, label)
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, border=2, dark="#000", light="#fff")
    return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": uri, "qr": qr}


@app.post("/api/2fa/enable")
async def twofa_enable(request: Request):
    w = who(request)
    secret = _totp_setup.get(w["id"])
    if not secret:
        raise HTTPException(400, "Start the setup again.")
    if security.too_many_attempts("setup:" + w["id"], limit=8):
        raise HTTPException(429, "Too many tries. Wait a few minutes.")
    step = security.totp_check(secret, str((await request.json()).get("code", "")))
    if step is None:
        security.note_failure("setup:" + w["id"])
        raise HTTPException(400, "That code didn't match. Check the time on your phone and try the newest code.")
    security.set_totp(w["id"], secret)
    _totp_setup.pop(w["id"], None)
    return {"ok": True}


@app.post("/api/2fa/disable")
async def twofa_disable(request: Request):
    w = who(request)
    # at the computer itself you may always turn it off; from elsewhere a current code is needed
    if not security.is_local(request):
        code = str((await request.json()).get("code", ""))
        if security.too_many_attempts("2fa:" + w["id"], limit=5) or not security.verify_account_code(w["id"], code):
            security.note_failure("2fa:" + w["id"])
            raise HTTPException(400, "That code didn't match.")
    security.set_totp(w["id"], None)
    return {"ok": True}


@app.put("/api/admin/defaults")
async def admin_defaults(request: Request):
    require_admin(request)
    body = await request.json()
    cfg = security.load_config()
    for k in ("model", "language"):
        if k in body:
            cfg["defaults"][k] = str(body[k])[:20]
    security.save_config(cfg)
    return cfg["defaults"]


@app.exception_handler(HTTPException)
async def http_err(_, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
PROJECTS.mkdir(parents=True, exist_ok=True)
