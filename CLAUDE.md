# CLAUDE.md

This file provides guidance to Claude Code when implementing this repository.

## Status

This repo currently has no code — `README.md` documents the target
architecture and the deployment plan for the VM. This file is the
implementation contract: read `README.md` first for the *why*, then use
this for the concrete *what to build*.

## What this project is

An Icecast radio station that streams a shuffled, auto-refreshing rotation
of audio files, sourced from one of three pluggable providers (local
directory, RSS feed, or JSON API). First deployment target: the "Into the
Moss" podcast's episode directory, on the same VM as its `podcast_cms`
Django/Wagtail site — but the source-provider abstraction must stay generic,
not hardcoded to that project.

## Target repo layout

```
source_providers/
  __init__.py       # get_provider(source_type) -> callable
  local_dir.py
  rss_feed.py
  api_endpoint.py
builder.py           # shuffles provider output, writes the playlist file
radio.liq             # Liquidsoap script: plays playlist, detects
                       # exhaustion, re-runs builder.py, reloads, streams
                       # to Icecast
requirements.txt
.env.example
```

## Source Provider contract

Every provider module exposes one function:

```python
def get_episodes() -> list[Episode]
```

where `Episode` is a small `(uri: str, title: str)` structure. `uri` is
anything Liquidsoap can play directly — a local filesystem path (`local_dir`)
or an HTTP(S) URL (`rss_feed` enclosure URL, `api_endpoint` URL field).
`source_providers/__init__.py` selects the implementation from
`RADIO_SOURCE_TYPE` at import time — adding a fourth source type later
should mean adding one file plus one `elif`, nothing else.

Provider-specific config:
- `local_dir` — `RADIO_SOURCE_LOCATION` is a directory path; scan for audio
  files by extension (`.mp3` at minimum), no recursion assumed unless that
  becomes necessary.
- `rss_feed` — `RADIO_SOURCE_LOCATION` is the feed URL; use `feedparser`,
  pull `<enclosure url>` and `<title>` per item.
- `api_endpoint` — `RADIO_SOURCE_LOCATION` is the endpoint URL; expect a
  JSON list of objects, each with a `url` and a `title` key (document the
  exact shape in that module's docstring once decided — don't guess a
  contract on the "server" side of `podcast_cms` until this is nailed down).

## Playlist Builder (`builder.py`)

Runs as: (a) once at Liquidsoap startup, (b) again every time Liquidsoap
reports the playlist fully played through. Each run: call the configured
provider, shuffle, write the result to the path Liquidsoap watches (e.g.
`/var/lib/podcast_radio/playlist.m3u`, path from env/config, not
hardcoded). Write via a temp file + atomic rename so Liquidsoap never reads
a half-written playlist. Missing/unreadable files from the provider should
be skipped with a log line, not crash the build.

## Liquidsoap script (`radio.liq`)

Responsibilities: read the playlist file, play sequentially (the file is
already shuffled — don't let Liquidsoap re-shuffle on top of that), count
tracks played against playlist length, and once exhausted: shell out to
`builder.py`, then reload the now-fresh (possibly longer) playlist and
reset the counter. Output to Icecast using `ICECAST_HOST` / `ICECAST_PORT`
/ `ICECAST_SOURCE_PASSWORD` / `ICECAST_MOUNT` / `RADIO_BITRATE` from env.
Include a safety fallback source (e.g. silence or a static loop) so
Icecast's connection never drops if the playlist is transiently empty
(e.g. first-ever run against an empty source).

Write and test this against a local Icecast+Liquidsoap install
(`brew install icecast liquidsoap` on macOS) before touching the VM — see
README's "Local development" section.

## Config

Env-driven (`.env`, same pattern `podcast_cms` uses via `django-environ`).
Ship `.env.example` with every key documented. Full list is in
`README.md#configuration` — keep that the single source of truth, don't
let this file's description of config drift from it.

## Deployment specifics (see README for the full plan)

- Existing path this reads from on the VM:
  `/var/www/intothemoss_cms/media/episodes/`
- New paths this owns: `/var/www/podcast_radio/` (code + venv),
  `/var/lib/podcast_radio/` (generated playlist)
- Runs as its own systemd unit (`podcast-radio.service`) under a dedicated
  `podcast_radio` system user — not `www-data`, not root, not the
  `podcast_cms` deploy user
- Icecast binds `127.0.0.1` only; public access is via a new Nginx vhost
  (`radio.<domain>`) reverse-proxying to it — no new firewall ports
- Don't touch `podcast_cms`'s own services/config as part of this work;
  the two projects share a VM but should stay operationally independent
  (separate systemd units, separate deploy script, separate user)

## Testing expectations before calling this done

- Local stream plays in VLC/browser against a small test directory of a
  few short audio files
- Dropping a new file into the source mid-stream gets picked up on the
  next rebuild (i.e. after the current playlist is exhausted), without
  restarting the service
- A file removed from the source between builds doesn't crash playback
- Restarting `podcast-radio.service` recovers cleanly (systemd `Restart=on-failure`)

## Open decisions (see README "Open questions / concerns")

ICY "now playing" metadata, monitoring/alerting, and bandwidth sanity
checks on the shared droplet are flagged but not decided — surface these
rather than silently picking an answer if they affect implementation
choices.
