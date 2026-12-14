"""Who may talk to the local server, and as whom.

Threat model (see PRIVACY.md):
* Other websites open in your browser must not be able to use this server
  (CSRF / DNS rebinding) -> Host allow-list + Origin / Sec-Fetch-Site checks.
* By default the server only listens on 127.0.0.1: nothing on the network can reach it.
* If you share it on your network (--host 0.0.0.0), every remote request needs a token.
  The person sitting at the computer is the superadmin; they create and revoke invite links.
"""
from __future__ import annotations

import base64
import hmac
import json
import secrets
import struct
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import Request

HOME = Path.home() / ".cutscript"
CONFIG = HOME / "config.json"
COOKIE = "cs_token"
LOCAL_IPS = {"127.0.0.1", "::1", "localhost"}
_lock = threading.Lock()


def load_config() -> dict:
    with _lock:
        HOME.mkdir(parents=True, exist_ok=True)
        cfg = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}
        changed = False
        if "admin_token" not in cfg:
            cfg["admin_token"] = secrets.token_urlsafe(24); changed = True
        cfg.setdefault("users", [])
        cfg.setdefault("defaults", {"model": "small", "language": ""})
        if changed:
            _write(cfg)
        return cfg


def _write(cfg: dict) -> None:
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), "utf-8")
    tmp.replace(CONFIG)
    try:
        CONFIG.chmod(0o600)          # token file readable only by you (no-op on Windows)
    except OSError:
        pass


def save_config(cfg: dict) -> None:
    with _lock:
        _write(cfg)


def add_user(name: str) -> dict:
    cfg = load_config()
    u = {"id": secrets.token_hex(4), "name": name[:60] or "Guest",
         "token": secrets.token_urlsafe(24), "created": time.time()}
    cfg["users"].append(u)
    save_config(cfg)
    return u


def remove_user(uid: str) -> bool:
    cfg = load_config()
    n = len(cfg["users"])
    cfg["users"] = [u for u in cfg["users"] if u["id"] != uid]
    save_config(cfg)
    return len(cfg["users"]) != n


def _host_only(h: str) -> str:
    h = (h or "").strip().lower()
    if h.startswith("["):                       # [::1]:7777
        return h[1:h.find("]")]
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def is_local(request: Request) -> bool:
    client = request.client.host if request.client else ""
    return client in LOCAL_IPS and _host_only(request.headers.get("host", "")) in LOCAL_IPS


def bearer_of(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def account_for_token(tok: str, cfg: dict | None = None) -> dict | None:
    """The account (admin or invited user) an access code belongs to."""
    cfg = cfg or load_config()
    if not tok:
        return None
    if hmac.compare_digest(tok, cfg["admin_token"]):
        return {"role": "admin", "id": "local", "name": cfg.get("admin_name") or "Owner", "totp": cfg.get("admin_totp")}
    for u in cfg["users"]:
        if hmac.compare_digest(tok, u["token"]):
            return {"role": "user", "id": u["id"], "name": u["name"], "totp": u.get("totp")}
    return None


def account_by_id(acct: str, cfg: dict | None = None) -> dict | None:
    cfg = cfg or load_config()
    if acct == "local":
        return {"role": "admin", "id": "local", "name": cfg.get("admin_name") or "Owner", "totp": cfg.get("admin_totp")}
    for u in cfg["users"]:
        if u["id"] == acct:
            return {"role": "user", "id": u["id"], "name": u["name"], "totp": u.get("totp")}
    return None


def _public(a: dict) -> dict:
    return {"role": a["role"], "id": a["id"], "name": a["name"], "two_factor": bool(a.get("totp"))}


def principal(request: Request) -> dict | None:
    """{'role': 'admin'|'user', 'id': ..., 'name': ...} or None (not allowed).

    * The person at this computer is always the superadmin.
    * Browsers carry a signed session cookie, issued only after the access code
      (and, if turned on, the authenticator code) was checked.
    * Scripts may send `Authorization: Bearer <access code>`, but only for
      accounts without two-factor: with 2FA on, a leaked code alone is useless.
    """
    cfg = load_config()
    if is_local(request):
        return {"role": "admin", "id": "local", "name": cfg.get("admin_name") or "Owner", "two_factor": bool(cfg.get("admin_totp")),
                "here": True}
    sess = read_session(request.cookies.get(COOKIE, ""), cfg)
    if sess and sess.get("stage") == "full":
        a = account_by_id(sess["acct"], cfg)
        return _public(a) if a else None
    a = account_for_token(bearer_of(request) or "", cfg)
    if a and not a.get("totp"):
        return _public(a)
    return None


# ---------------- signed sessions ----------------
SESSION_DAYS = 30
PENDING_SECONDS = 300


def _session_key(cfg: dict) -> bytes:
    if "session_key" not in cfg:
        cfg["session_key"] = secrets.token_hex(32)
        save_config(cfg)
    return bytes.fromhex(cfg["session_key"])


def _account_secret(acct: str, cfg: dict) -> str:
    """Binds a session to the current access code: revoking or re-issuing it logs the session out."""
    if acct == "local":
        return cfg["admin_token"]
    return next((u["token"] for u in cfg["users"] if u["id"] == acct), "")


def make_session(acct: str, stage: str, cfg: dict | None = None) -> tuple[str, int]:
    cfg = cfg or load_config()
    life = SESSION_DAYS * 86400 if stage == "full" else PENDING_SECONDS
    exp = int(time.time()) + life
    body = f"{acct}.{stage}.{exp}"
    sig = hmac.new(_session_key(cfg), (body + "." + _account_secret(acct, cfg)).encode(), "sha256").hexdigest()
    return f"{body}.{sig}", life


def read_session(value: str, cfg: dict | None = None) -> dict | None:
    try:
        acct, stage, exp, sig = value.split(".")
    except ValueError:
        return None
    cfg = cfg or load_config()
    secret = _account_secret(acct, cfg)
    if not secret or int(exp) < time.time():
        return None
    want = hmac.new(_session_key(cfg), f"{acct}.{stage}.{exp}.{secret}".encode(), "sha256").hexdigest()
    return {"acct": acct, "stage": stage} if hmac.compare_digest(sig, want) else None


# ---------------- two-factor (TOTP, RFC 6238: Google Authenticator, 1Password, Authy…) ----------------
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    h = hmac.new(key, struct.pack(">Q", counter), "sha1").digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_check(secret: str, code: str, last_step: int = -1, now: float | None = None) -> int | None:
    """Returns the matched time step (store it to block replays) or None."""
    code = "".join(c for c in str(code) if c.isdigit())
    if len(code) != 6 or not secret:
        return None
    step = int((now or time.time()) // 30)
    for s in (step - 1, step, step + 1):                 # ±30 s for clock drift
        if s > last_step and hmac.compare_digest(_hotp(secret, s), code):
            return s
    return None


def totp_uri(secret: str, account: str) -> str:
    return f"otpauth://totp/Cutscript:{quote(account)}?secret={secret}&issuer=Cutscript&digits=6&period=30"


def set_totp(acct: str, secret: str | None) -> None:
    cfg = load_config()
    if acct == "local":
        cfg["admin_totp"] = secret; cfg["admin_totp_step"] = -1
    else:
        for u in cfg["users"]:
            if u["id"] == acct:
                u["totp"] = secret; u["totp_step"] = -1
    save_config(cfg)


def verify_account_code(acct: str, code: str) -> bool:
    """Checks an authenticator code for an account and burns it (no replay)."""
    cfg = load_config()
    holder = cfg if acct == "local" else next((u for u in cfg["users"] if u["id"] == acct), None)
    if holder is None:
        return False
    k = "admin_totp" if acct == "local" else "totp"
    step = totp_check(holder.get(k) or "", code, holder.get(k + "_step", -1))
    if step is None:
        return False
    holder[k + "_step"] = step
    save_config(cfg)
    return True


# ---------------- brute-force brake ----------------
_fails: dict[str, list[float]] = {}


def too_many_attempts(key: str, limit: int = 6, window: int = 300) -> bool:
    now = time.time()
    _fails[key] = [t for t in _fails.get(key, []) if now - t < window]
    return len(_fails[key]) >= limit


def note_failure(key: str) -> None:
    _fails.setdefault(key, []).append(time.time())


def cross_site(request: Request) -> bool:
    """True if a state-changing request comes from another website."""
    site = request.headers.get("sec-fetch-site")
    if site and site not in ("same-origin", "none"):
        return True
    origin = request.headers.get("origin")
    if origin and origin != "null":
        return urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()
    return False


def host_allowed(request: Request, network: bool) -> bool:
    """DNS-rebinding guard: in local mode only accept Host: localhost / 127.0.0.1."""
    return network or _host_only(request.headers.get("host", "")) in LOCAL_IPS


def rename(acct: str, name: str) -> str:
    name = " ".join(name.split())[:60] or "Owner"
    cfg = load_config()
    if acct == "local":
        cfg["admin_name"] = name
    else:
        for u in cfg["users"]:
            if u["id"] == acct:
                u["name"] = name
    save_config(cfg)
    return name
