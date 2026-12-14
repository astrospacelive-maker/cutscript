# Contributing

Thanks for helping. Bug reports, ideas and pull requests are all welcome.

## Run it from source

```bash
git clone https://github.com/astrospacelive-maker/cutscript && cd cutscript
python -m venv .venv
.venv/bin/pip install -e ".[dev]"        # Windows: .venv\Scripts\pip install -e ".[dev]"
pytest
python -m cutscript
```

## Where things are

| Path | What |
|---|---|
| `cutscript/edit.py` | Pure editing logic (what to keep, fillers, subtitles) |
| `cutscript/engine/` | Lossless MP4/WAV cutting and Studio Sound (pure Python + numpy) |
| `cutscript/server.py`, `security.py` | Local FastAPI server and its security model |
| `cutscript/mcpserver.py` | MCP server for Claude (stdio, no dependencies) |
| `cutscript/static/` | Front end: plain HTML/CSS/JS, no build step |
| `tests/` | pytest; no network and no speech model needed |

## Rules of the house

- **Privacy first.** Everything must work offline and must never send user media anywhere. No analytics, no CDNs.
- **Tests.** Changes to `edit.py`, `engine/`, `security.py` or `mcpserver.py` need a test.
- **Front end.** No framework, no build step, no inline scripts (the CSP forbids them). iOS-style, minimal, light and dark.
- **No emoji in the UI.** Icons are drawn assets in `cutscript/static/icons/` or SVG symbols.
- Keep pull requests focused; describe what you changed and how you tested it.

By contributing you agree that your contribution is licensed under the MIT License.
