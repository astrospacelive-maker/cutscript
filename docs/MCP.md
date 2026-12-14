# Cutscript for Claude (MCP)

Cutscript includes a [Model Context Protocol](https://modelcontextprotocol.io) server. Any MCP app
(Claude Desktop, Claude Code and other Claude apps that support MCP servers) can then edit your
videos by talking to you:

> "Cut the filler words and the part about pricing, clean up the sound, then export it for Reels."

The easiest setup: **Settings → Claude** in Cutscript shows the exact config for your computer with a Copy button.

## Setup

**Claude Desktop**: Settings → Developer → Edit Config, add this, then restart:

```json
{
  "mcpServers": {
    "cutscript": { "command": "cutscript", "args": ["mcp"] }
  }
}
```

(If `cutscript` is not on PATH, use the full path to Python: `"command": "C:\\path\\to\\python.exe", "args": ["-m", "cutscript", "mcp"]`.)

**Claude Code**:

```
claude mcp add cutscript --scope user -- cutscript mcp
```

**Other apps**: a stdio server, command `cutscript mcp`. If Cutscript runs on a port other than 7777,
set the environment variable `CUTSCRIPT_PORT`.

If Cutscript is not running yet, the MCP server starts it in the background.

## Tools

| Tool | What it does |
|---|---|
| `list_projects` | Projects on this computer |
| `open_file` | Open a local video/audio file as a project (edited in place, never uploaded) |
| `transcribe` | Local Whisper transcription with word timestamps (reports progress) |
| `get_project` | Lengths, words cut, filler sounds left, pauses, studio sound |
| `get_transcript` | Transcript as lines with word-index ranges, or `index:word` for exact work |
| `cut_text` | Cut or restore a phrase; if it appears more than once, lists the matches and changes nothing |
| `cut_words` | Cut or restore a word-index range |
| `restore_all` | Bring every word back |
| `fix_word` | Fix a word's spelling (subtitles and transcript) |
| `remove_fillers` | Cut um, uh, ee, mm, э… (real words are never touched) |
| `shorten_pauses` | Limit every silence to N seconds |
| `studio_sound` | Remove background noise and enhance the voice: light / medium / strong / off |
| `export` | mp4, vertical (9:16), mp3, wav, srt, txt; returns the file path |

## Live editing

If the project is open in the Cutscript window, Claude's edits show up within about two seconds,
with a toast saying "Claude edited this project" and an **Undo** button. Cuts never change the original file.

## Privacy

- Cutscript never sends your video or audio anywhere, with or without MCP.
- But whatever a tool **returns** (the transcript text, project names, lengths) becomes part of your
  conversation with Claude, which runs in the cloud. For recordings that must stay fully offline, don't connect Claude.
- The MCP server talks only to Cutscript at `127.0.0.1` on this computer. It has no network port of its own.
