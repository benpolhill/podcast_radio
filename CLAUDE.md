# CLAUDE.md

This file provides guidance to Claude Code when working with this repository.

## Status

**Built and deployed.** Streaming live since 2026-09-01 as `Radio Moss`, the
Into the Moss back catalogue on a shuffled 24/7 rotation. `README.md` holds
the *why* and the full deployment record; this file is the working contract
and the accumulated operational knowledge.

## What this project is

An Icecast radio station that streams a shuffled, auto-refreshing rotation
of audio files, sourced from one of three pluggable providers (local
directory, RSS feed, or JSON API). It runs on the same VM as the "Into the
Moss" `podcast_cms` Django/Wagtail site and reads that site's episode
directory — but **the source-provider abstraction must stay generic**. Adding
a fourth source type should mean one new file plus one `elif`, nothing else.
Nothing in `builder.py` or `radio.liq` may assume the Into the Moss layout.

## Repo layout

```
source_providers/
  __init__.py       # get_provider(source_type) -> callable
  local_dir.py      # RADIO_SOURCE_LOCATION is a directory; scans for .mp3
  rss_feed.py       # ...is a feed URL; feedparser, <enclosure url> + <title>
  api_endpoint.py   # ...is a JSON endpoint; list of {url, title} objects
builder.py          # shuffles provider output, writes the playlist file
radio.liq           # Liquidsoap: plays playlist, detects exhaustion, re-runs
                    # builder.py, reloads, streams to Icecast, serves status
deploy/             # podcast-radio.service
deploy.sh           # git pull, deps, --check, restart
tests/              # builder + local_dir unit tests (no audio/network/deps)
```

## Source Provider contract

Every provider module exposes `get_episodes() -> list[Episode]`, where
`Episode` is `(uri: str, title: str)`. `uri` is anything Liquidsoap can play
directly — a filesystem path (`local_dir`) or an HTTP(S) URL (`rss_feed`,
`api_endpoint`). `source_providers/__init__.py` selects the implementation
from `RADIO_SOURCE_TYPE` at import time.

## Playlist Builder

Runs at Liquidsoap startup and again whenever the rotation is exhausted.
Calls the provider, shuffles, writes the playlist via temp file + atomic
rename so Liquidsoap never reads a half-written file. Missing or unreadable
files are skipped with a log line, never a crash.

## Status endpoint

`radio.liq` registers a Liquidsoap harbor handler on `127.0.0.1:8080`
(`RADIO_HARBOR_PORT`) serving `GET /rotation.json`: station name, the
current `{position, of, title, file}`, and the full ordered rotation. Nginx
proxies it publicly at `radio.intothemoss.com/rotation.json`.

**It is public, so it must never carry anything privileged.** Entries are
filename stems, never paths — the same names already public under
`intothemoss.com/media/episodes/`. `rotation_entries()` does that reduction,
and `on_new_track` reduces `m["filename"]` the same way before storing it.
Putting a raw path back into `playing.file` would leak the source directory
layout to anyone who loads the URL.

The listing is cached in `rotation_listing` and refreshed only in
`refresh_rotation()`, so a public request never reads the playlist from
disk.

**Liquidsoap is the only thing that knows the playback position.** Icecast
does not track it and the playlist file does not record it. Before this
endpoint existed the position was only ever written to the log.

## Config

Env-driven, loaded by systemd as an `EnvironmentFile`. `README.md#configuration`
is the single source of truth for the key list — keep this file from
drifting out of step with it, and keep `.env.example` documenting every key.

## Deployment specifics

- Reads: `/var/www/intothemoss_cms/media/episodes/` (235 files)
- Owns: `/var/www/podcast_radio/` (code + venv),
  `/var/lib/podcast_radio/` (generated playlist)
- Runs as the dedicated `podcast_radio` system user under
  `podcast-radio.service` — not `www-data`, not root, not the `podcast_cms`
  deploy user
- Icecast binds `127.0.0.1:8000` only; public access is via Nginx
- **Don't touch `podcast_cms`'s services or config.** The two projects share
  a VM and stay operationally independent: separate units, separate deploy
  script, separate user. The one existing exception is noted below.

## Things that will waste your time

- **The Nginx radio block is not its own vhost.** It lives inside
  `/etc/nginx/sites-available/intothemoss`, the CMS's file — the one place
  the independence rule got bent. Editing the radio edge means editing the
  CMS's config file. The exact block is reproduced in `README.md`.
- **Restarting drops listeners for 10-20s** while Liquidsoap reconnects to
  Icecast. Batch changes to `.env` and `radio.liq` into a single restart.
- **`.env` is read by systemd, not a shell.** The unit does not run a login
  shell and runs as `podcast_radio`, not root. Setting these variables in a
  shell profile does nothing.
- **Liquidsoap refuses to run as root** ("security exit, root euid & guid").
  The service runs as `podcast_radio` so this only bites ad-hoc test scripts;
  add `settings.init.allow_root := true` to a throwaway script, never to
  `radio.liq`.
- **`#{...}` interpolation cannot contain double quotes.** `"#{m["title"]}"`
  is a syntax error. Bind it first: `t = m["title"]` then `"#{t}"`.
- **The `!x` deprecation warnings from `--check` are pre-existing style.**
  The whole script uses `!ref` rather than `ref()`. Match it; don't half
  convert.
- **`Restart=on-failure` does not cover a clean exit.** If Liquidsoap ever
  exits 0 the stream stays down and nothing intervenes. Monitoring is still
  an open decision.
- **An empty title does not clear Icecast's — it freezes it.** See below.

## Never let a track's title go stale

Icecast keeps displaying whatever title it was last sent. A file with no
title tag produces no metadata update, so it inherits the *previous* track's
name — listeners see the wrong episode, which is worse than seeing none.

Episodes 196-237 shipped with no ID3 tags at all and did exactly this for
18% of the rotation. The tags were backfilled on 2026-09-02, and
`podcast_cms` now writes them at publish time, but `radio.liq` no longer
depends on that: `ensure_title` in the `map_metadata` wrapper synthesises a
title from the filename whenever a file lacks one. **Keep that wrapper.** It
is the only thing standing between one untagged upload and the bug coming
back.

Note the ordering constraint it introduces: `rotation_pl` is the raw
`playlist()` source and owns `.reload()`; `rotation` is the wrapped source
everything else consumes. Calling `reload()` on the wrapper will not work.

## Testing expectations

- `liquidsoap --check radio.liq` passes (warnings about `!x` are expected)
- `python -m unittest discover tests` passes
- Stream plays in VLC/browser against a small test directory
- A file dropped into the source mid-stream is picked up on the next
  rebuild, without restarting the service
- A file removed between builds doesn't crash playback
- `systemctl restart podcast-radio` recovers cleanly

## Open decisions

- **Monitoring/alerting** — still nothing watches either service. The
  `/rotation.json` endpoint is a reasonable thing to poll.
- **Bandwidth** on the shared droplet — Icecast fans one encoded stream out
  to all listeners, but egress is egress, and the box has ~284Mi RAM free.
