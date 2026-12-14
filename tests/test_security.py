"""Security behaviour of the local server (no transcription needed)."""
import json
import os
import tempfile
from pathlib import Path

_home = tempfile.mkdtemp()
os.environ["HOME"] = os.environ["USERPROFILE"] = _home      # isolate ~/.cutscript

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from cutscript import security, server  # noqa: E402

LOCAL = dict(base_url="http://127.0.0.1:7777", client=("127.0.0.1", 50000))


def fake_project(owner="local"):
    pid = "abcdef%06d" % len(list(server.PROJECTS.glob("*")))
    d = server.PROJECTS / pid
    d.mkdir(parents=True)
    (d / "project.json").write_text(json.dumps({
        "id": pid, "name": "x.mp4", "source": str(d / "x.mp4"), "owner": owner, "created": 0, "duration": 3,
        "has_video": True, "words": [{"w": "hi", "s": 0, "e": 1, "del": False}],
        "settings": {"pad": 0.08, "max_silence": None}}))
    return pid


@pytest.fixture(autouse=True)
def mode():
    server.app.state.network = False
    yield


def test_local_user_is_superadmin():
    c = TestClient(server.app, **LOCAL)
    assert c.get("/api/me").json()["role"] == "admin"
    assert c.get("/api/admin").status_code == 200


def test_dns_rebinding_host_blocked():
    c = TestClient(server.app, base_url="http://evil.example:7777", client=("127.0.0.1", 50000))
    assert c.get("/api/projects").status_code == 403


def test_cross_site_write_blocked():
    c = TestClient(server.app, **LOCAL)
    pid = fake_project()
    r = c.put(f"/api/project/{pid}", json={"words": [True]}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = c.put(f"/api/project/{pid}", json={"words": [True]}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = c.put(f"/api/project/{pid}", json={"words": [True]}, headers={"Origin": "http://127.0.0.1:7777"})
    assert r.status_code == 200


def test_network_mode_requires_token_and_isolates_users():
    server.app.state.network = True
    remote = dict(base_url="http://192.168.1.5:7777", client=("192.168.1.9", 40000))
    anon = TestClient(server.app, **remote)
    assert anon.get("/api/projects").status_code == 401
    assert "Private Cutscript" in anon.get("/").text                 # login page, not the app

    a, b = security.add_user("A"), security.add_user("B")
    ca = TestClient(server.app, headers={"Authorization": f"Bearer {a['token']}"}, **remote)
    cb = TestClient(server.app, headers={"Authorization": f"Bearer {b['token']}"}, **remote)
    pa = fake_project(owner=a["id"])
    assert ca.get(f"/api/project/{pa}").status_code == 200
    assert cb.get(f"/api/project/{pa}").status_code == 404          # cannot see someone else's project
    assert pa not in [p["id"] for p in cb.get("/api/projects").json()]
    assert cb.get("/api/admin").status_code == 403                  # not superadmin
    assert cb.post("/api/open", json={"path": __file__}).status_code == 403

    security.remove_user(a["id"])
    assert ca.get("/api/projects").status_code == 401               # revoked immediately


def test_project_never_leaks_server_path_and_ids_are_validated():
    c = TestClient(server.app, **LOCAL)
    pid = fake_project()
    assert "source" not in c.get(f"/api/project/{pid}").json()
    assert c.get("/api/project/..%2F..%2Fetc").status_code == 404
    assert c.get(f"/api/project/{pid}/download/..%2F..%2Fproject.json").status_code == 404


def test_security_headers():
    c = TestClient(server.app, **LOCAL)
    h = c.get("/api/me").headers
    assert h["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in h["content-security-policy"]


def _code(secret, offset=0):
    import time
    return security._hotp(secret, int(time.time() // 30) + offset)


def test_totp_matches_rfc6238_vector():
    # RFC 6238 test secret "12345678901234567890", T=59s -> 94287082 (8 digits) -> last 6: 287082
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    assert security.totp_check(secret, "287082", now=59) == 1
    assert security.totp_check(secret, "287082", last_step=1, now=59) is None     # no replay


def test_invite_link_sets_signed_session_not_raw_token():
    server.app.state.network = True
    remote = dict(base_url="http://192.168.1.5:7777", client=("192.168.1.9", 40000))
    u = security.add_user("C")
    c = TestClient(server.app, follow_redirects=False, **remote)
    r = c.get(f"/?token={u['token']}")
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert u["token"] not in r.headers["set-cookie"]                 # code is never stored in the browser
    assert c.get("/api/me").json()["id"] == u["id"]
    security.remove_user(u["id"])
    assert c.get("/api/projects").status_code == 401                 # revoking ends the session


def test_two_factor_login_flow():
    server.app.state.network = True
    remote = dict(base_url="http://192.168.1.5:7777", client=("192.168.1.9", 40000))
    u = security.add_user("D")
    c = TestClient(server.app, follow_redirects=False, **remote)
    c.get(f"/?token={u['token']}")
    # turn 2FA on for this user
    s = c.post("/api/2fa/setup").json()
    secret = s["secret"].replace(" ", "")
    assert s["qr"].startswith("data:image/svg+xml") and "otpauth://totp/" in s["uri"]
    assert c.post("/api/2fa/enable", json={"code": "000000" if _code(secret) != "000000" else "111111"}).status_code == 400
    assert c.post("/api/2fa/enable", json={"code": _code(secret)}).status_code == 200

    # a bearer token alone is no longer enough
    assert TestClient(server.app, headers={"Authorization": f"Bearer {u['token']}"}, **remote).get("/api/projects").status_code == 401

    # fresh browser: code -> step 2 -> authenticator code
    d = TestClient(server.app, follow_redirects=False, **remote)
    r = d.get(f"/?token={u['token']}")
    assert r.headers["location"] == "/login.html?step=2fa"
    assert d.get("/api/projects").status_code == 401                 # half-signed-in is not signed in
    assert d.post("/api/login/2fa", json={"code": "12"}).status_code == 401
    ok = d.post("/api/login/2fa", json={"code": _code(secret, 1)})
    assert ok.status_code == 200
    assert d.get("/api/me").json()["two_factor"] is True
    # the same code cannot be used twice
    e = TestClient(server.app, follow_redirects=False, **remote)
    e.get(f"/?token={u['token']}")
    assert e.post("/api/login/2fa", json={"code": _code(secret, 1)}).status_code == 401


def test_wrong_codes_are_rate_limited():
    server.app.state.network = True
    remote = dict(base_url="http://192.168.1.5:7777", client=("192.168.1.77", 40000))
    c = TestClient(server.app, follow_redirects=False, **remote)
    for _ in range(6):
        assert c.get("/?token=nope").headers["location"] == "/login.html?e=code"
    assert c.get("/?token=nope").headers["location"] == "/login.html?e=slow"
