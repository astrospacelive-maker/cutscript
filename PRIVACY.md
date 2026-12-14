# Privacy

Cutscript is built so that your recordings never leave your computer.

## What stays on your computer

Everything: the videos and audio you open, transcripts, edits, the studio-sound track, and exports.
They are stored in `~/.cutscript` (on Windows `C:\Users\<you>\.cutscript`). Files opened from the
command line are edited in place and never copied.

## Network requests Cutscript makes

| When | To | What |
|---|---|---|
| First transcription with a given model | Hugging Face (`huggingface.co`) | Downloads the open-source Whisper model once. Nothing about you or your files is sent. |
| Never otherwise | — | No analytics, telemetry, crash reports, update checks, fonts or CDNs. |

After the model download, Cutscript works with the network cable unplugged.

## Who can reach Cutscript

- By default the server listens on `127.0.0.1`: only programs on this computer can connect.
- Requests from other websites (cross-site requests, DNS rebinding) are blocked.
- Network sharing is opt-in (`--host 0.0.0.0`). Other people need a personal invite link, can be
  required to use two-factor authentication, and only see their own projects.

## Claude (MCP), only if you connect it

Cutscript never talks to Claude by itself. If you add Cutscript to a Claude app (Settings → Claude),
Claude can call Cutscript's tools. Whatever a tool returns — for example the transcript text,
project names or lengths — becomes part of your conversation with Claude, which runs in the cloud
under Anthropic's terms. **Video and audio files are never sent.** For recordings that must stay
fully offline, don't connect Claude.

## Deleting data

Removing a project deletes its copy, transcript and exports. Deleting `~/.cutscript` removes everything,
including settings and access codes.
