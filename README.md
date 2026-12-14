<div align="center">

<img src="cutscript/static/icon.svg" width="88" alt="Cutscript">

# Cutscript

**Edit video by editing text.** Delete a word in the transcript and it is gone from the video.<br>
Remove every "um" and awkward pause in one click, clean up the sound, export in seconds.

**Runs on your computer · free and open source · no account · no upload · works offline**

[![CI](https://github.com/astrospacelive-maker/cutscript/actions/workflows/ci.yml/badge.svg)](https://github.com/astrospacelive-maker/cutscript/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)
![Platforms](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

<img src="docs/screenshots/editor-light.jpg" width="860" alt="The Cutscript editor: transcript in the middle, player and clean-up tools on the right, timeline below">

</div>

## Why

Text-based video editing is the fastest way to cut talking-head videos, podcasts, lessons and interviews.
The popular tools are subscriptions that upload your footage to their cloud. Cutscript does the job
**on your own computer**: your recordings never leave it.

## Features

- **Word-level transcript** in 90+ languages, made locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (uses your GPU if you have one)
- **Delete text, cut video.** Select words, press <kbd>Delete</kbd>. Fix misheard words with a double-click.
- **Filler sounds** (um, uh, ee, mm, э…) removed in one click; real words are never touched
- **Long pauses** shortened with a slider
- **Studio sound**: removes background noise and makes the voice clearer. The noise is learned from the pauses between your words, so it removes the real hum and hiss of your room, not a guess.
- **Instant, lossless export** with the Cutscript Engine: MP4/MOV/M4A and WAV are cut without re-encoding, word-accurate, in seconds even for long recordings
- **Vertical 9:16** for Shorts, Reels and TikTok, **burned-in captions**, **SRT** subtitles, MP3, WAV, TXT
- **Works with Claude** over [MCP](docs/MCP.md): *"cut the part about pricing, clean up the sound and export it for Reels"*. Edits appear live in the editor, with Undo.
- Find and cut all (<kbd>Ctrl</kbd>+<kbd>F</kbd>), unlimited undo, autosave, keyboard-first
- Light and dark mode, installable as a desktop app (PWA), works on phones and tablets
- Optional sharing on your network with personal invite links and two-factor sign-in (Google Authenticator)

<table>
<tr>
<td><img src="docs/screenshots/studio-sound-dark.jpg" alt="Studio sound in dark mode"></td>
<td><img src="docs/screenshots/export-light.jpg" alt="Export sheet"></td>
</tr>
<tr>
<td><img src="docs/screenshots/claude-mcp-dark.jpg" alt="Connect Claude in Settings"></td>
<td><img src="docs/screenshots/home-light.jpg" alt="Projects"></td>
</tr>
</table>

## Install

Requires Python 3.10 or newer. Nothing else: ffmpeg is bundled.

```bash
pip install "git+https://github.com/astrospacelive-maker/cutscript"
cutscript
```

Your browser opens at `http://127.0.0.1:7777`. In Chrome or Edge, click **Install app** to use it like a regular desktop app.

```bash
cutscript my-video.mp4        # open a file directly (edited in place, never copied)
cutscript --autostart on      # start the local server when you log in
cutscript --host 0.0.0.0      # use it from your phone or laptop on the same network (invite links + 2FA)
cutscript mcp                 # MCP server for Claude, see docs/MCP.md
```

The first transcription downloads the open-source speech model once (about 460 MB for *Balanced*). After that, Cutscript works fully offline.

## Privacy

- Videos, audio, transcripts and exports stay in `~/.cutscript` on your computer.
- No analytics, no telemetry, no account. The server listens on `127.0.0.1` only and blocks other websites from talking to it.
- If you connect Claude, only text that Claude asks for (such as the transcript) becomes part of your conversation with it. Media files are never sent.

Details: [PRIVACY.md](PRIVACY.md) · Security model and reporting: [SECURITY.md](SECURITY.md)

## Keyboard

| Key | Action |
| --- | --- |
| <kbd>Space</kbd> | Play / pause |
| <kbd>Delete</kbd> / <kbd>Backspace</kbd> | Cut selected words (again to restore) |
| Double-click a word | Fix its spelling |
| <kbd>Ctrl</kbd>+<kbd>F</kbd> | Find, then cut every match |
| <kbd>Ctrl</kbd>+<kbd>Z</kbd> / <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> | Undo / redo |
| <kbd>Ctrl</kbd>+<kbd>E</kbd> | Export |
| <kbd>Ctrl</kbd>+<kbd>,</kbd> | Settings |
| <kbd>?</kbd> | All shortcuts |

## How it works

1. **Transcription**: faster-whisper with word timestamps, in a separate process so the app stays responsive.
2. **Edit model**: your cuts become a list of time ranges to keep ([`edit.py`](cutscript/edit.py), pure Python, unit-tested).
3. **Cutscript Engine** ([`engine/`](cutscript/engine)): a pure-Python MP4 reader/writer. It copies the original compressed frames, starting from the keyframe before each cut, and writes one MP4 edit-list entry per kept range, so the player shows exactly the words you kept with no re-encoding. WAV is cut sample-accurately with short equal-power crossfades.
4. **Studio sound** ([`engine/studio.py`](cutscript/engine/studio.py)): spectral noise gating against a profile learned from the transcript's pauses, voice EQ, leveling and loudness to about −16 LUFS, all in numpy.
5. When the picture has to change (vertical crop, burned captions, MP3), ffmpeg renders the kept ranges with `select`/`aselect`, so audio never drifts.

## Roadmap

- One-file installers (.exe / .dmg)
- Interface in more languages (Uzbek, Russian, …)
- Speaker labels
- Translated subtitles
- Auto-generated short clips from the best moments (local model)

Ideas and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
