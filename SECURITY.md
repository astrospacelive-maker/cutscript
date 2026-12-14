# Security

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository. You will get an answer within a few days.
Please include steps to reproduce and the version (`Settings → About`).

## Supported versions

Only the latest release gets security fixes.

## Security model

Cutscript is a local web app. The server ([`server.py`](cutscript/server.py), [`security.py`](cutscript/security.py)):

- **Listens on 127.0.0.1 by default.** Requests from this computer get the superadmin role.
- **Host allow-list** against DNS rebinding, and **cross-site write blocking** (Origin / Sec-Fetch-Site checks),
  so a web page you visit cannot drive Cutscript.
- **Strict Content-Security-Policy** (`script-src 'self'`, no inline scripts), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`.
- **Network mode** (`--host 0.0.0.0`) requires a personal access code. The code is exchanged once for a
  signed, HttpOnly, SameSite=Strict session cookie bound to that code, so revoking it signs the person out
  immediately. Codes are never stored in the browser.
- **Two-factor authentication** (TOTP, RFC 6238) with replay protection; sign-in attempts are rate-limited per IP.
- **Users are isolated**: each person sees only their own projects; project ids are validated; server paths are never returned.
- **MCP server** (`cutscript mcp`) talks only to `127.0.0.1` over stdio and opens no port.

## Out of scope

- Anyone who can already run programs as you on your computer (they can read `~/.cutscript` directly).
- Sharing your superadmin link or access codes.
