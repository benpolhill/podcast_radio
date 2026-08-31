# Podcast Radio

An Icecast radio station that streams a randomised, continuously-refreshed
rotation of audio files. It's built to be source-agnostic: point it at a
local directory, an RSS feed, or a JSON API endpoint, and it builds a shuffled
playlist and streams it 24/7, rebuilding the playlist (and picking up new
files) each time it plays through the full rotation.

The first deployment streams the "Into the Moss" back catalogue from the
`podcast_cms` server, but nothing in the design is specific to that project.

## How it works

Four pieces, each replaceable on its own:

```
[Source Provider] -> [Playlist Builder] -> [Liquidsoap] -> [Icecast] -> [Nginx] -> listeners
```

1. **Source Provider** — resolves "what can we play right now" into a list
   of `(playable URI, display title)` pairs. Three implementations, selected
   by config:
   - `local_dir` — scans a directory on disk for audio files (this is how
     the Into the Moss deployment will run: it scans
     `/var/www/intothemoss_cms/media/episodes/` directly, since that's
     where episode audio actually lives today — see [Note on Spaces](#note-on-spaces) below).
   - `rss_feed` — fetches and parses a podcast RSS/XML feed URL, using each
     `<enclosure>`'s URL and the episode `<title>` as the pair.
   - `api_endpoint` — fetches a JSON endpoint, expecting a list of objects
     with (at minimum) a URL and a title field.
2. **Playlist Builder** — calls the configured Source Provider, shuffles the
   result, and writes it to a playlist file that Liquidsoap reads
   (`/var/lib/podcast_radio/playlist.m3u` or similar). Runs once at service
   startup, and again every time Liquidsoap signals that it has played
   through the whole list.
3. **Liquidsoap** — the actual streaming engine. Reads the playlist file,
   plays it in order (the Builder already randomised it), encodes to a
   consistent output format, and pushes that stream to Icecast as its
   source client. Counts tracks played; when the count reaches the playlist
   length, it shells out to re-run the Builder and reloads the (now
   fresh — and possibly longer, if new files/episodes appeared) playlist.
4. **Icecast** — receives the stream from Liquidsoap on localhost and serves
   it to listeners on a mount point (e.g. `/stream`).
5. **Nginx** — reverse-proxies a public subdomain to Icecast, so the stream
   gets TLS and sits behind the same edge as everything else on the box.

### Note on Spaces

`podcast_cms`'s `CLAUDE.md` describes a DigitalOcean Spaces backend for
media storage, but that isn't actually wired up in the current deployment —
episode audio lives on local disk on the VM (`~6GB` currently), which is
small enough that streaming straight from disk is fine for now. If/when
`podcast_cms` moves audio to Spaces, this project's `local_dir` provider
stops applying and the `podcast_cms` deployment would switch to `rss_feed`
(pointing at the existing public RSS feed) or a small purpose-built
`api_endpoint`. That's a future change, not part of this plan.

## Configuration

Everything is env-driven, following the same pattern as `podcast_cms`
(`django-environ`-style `.env` file):

```bash
# Source
RADIO_SOURCE_TYPE=local_dir            # local_dir | rss_feed | api_endpoint
RADIO_SOURCE_LOCATION=/var/www/intothemoss_cms/media/episodes/

# Icecast (Liquidsoap connects to this as a source client)
ICECAST_HOST=127.0.0.1
ICECAST_PORT=8000
ICECAST_SOURCE_PASSWORD=<secret>
ICECAST_MOUNT=/stream

# Stream encoding
RADIO_BITRATE=128k

# Paths
RADIO_PLAYLIST_PATH=/var/lib/podcast_radio/playlist.m3u
RADIO_BUILDER_CMD=/var/www/podcast_radio/venv/bin/python /var/www/podcast_radio/builder.py

# Optional audio file looped if the rotation is ever empty (silence if unset)
RADIO_FALLBACK_FILE=

# Stream metadata (shown in players and Icecast's directory)
RADIO_STATION_NAME=Podcast Radio
RADIO_STATION_DESCRIPTION=
RADIO_STATION_GENRE=Podcast
RADIO_STATION_URL=
```

`.env.example` ships the same list with comments; copy it to `.env` to
start. Everything has a working default except `ICECAST_SOURCE_PASSWORD`.

## Deployment plan

Target: the same VM/droplet that already runs `podcast_cms` (Gunicorn +
Nginx), since the source audio lives there and the box has spare capacity
for now. Icecast and Liquidsoap are lightweight compared to re-encoding
video, so co-locating is reasonable to start.

### 1. Packages

```bash
sudo apt update
sudo apt install icecast2 liquidsoap
```

`apt install icecast2` prompts for an admin/source password during install —
set it, then move real secrets into config rather than relying on the
Debian defaults.

### 2. Icecast config (`/etc/icecast2/icecast.xml`)

- Set `<source-password>`, `<admin-password>`, `<relay-password>` from a
  secrets file, not left as package defaults.
- `<hostname>` set to the public subdomain (see step 5).
- Single `<mount>` for `/stream` is enough to start; bitrate/format limits
  set to match `RADIO_BITRATE`.
- Bind Icecast to `127.0.0.1` only — it should never be reachable directly
  from the internet, only via the Nginx proxy.

Enable and start via systemd (the package installs a unit, but ships
disabled by default on Debian/Ubuntu):

```bash
sudo systemctl enable --now icecast2
```

### 3. Application code layout

```
/var/www/podcast_radio/
├── venv/
├── source_providers/        # local_dir.py, rss_feed.py, api_endpoint.py
├── builder.py                # shuffles, writes playlist.m3u
├── radio.liq                  # Liquidsoap script
├── tests/                      # unit tests for the builder + local_dir
├── deploy/                      # podcast-radio.service
├── deploy.sh                     # git pull, deps, check, restart
└── .env
/var/lib/podcast_radio/
└── playlist.m3u               # generated, not checked into git
```

`pip install -r requirements.txt` in the venv (needs at minimum
`feedparser` for the `rss_feed` provider and `requests` for
`api_endpoint`; `local_dir` has no extra deps).

### 4. Liquidsoap service

`radio.liq` reads `playlist.m3u`, tracks playback position against list
length, calls `builder.py` and reloads the playlist once exhausted, and
outputs to Icecast. Run it as its own systemd unit:

```ini
# /etc/systemd/system/podcast-radio.service
[Unit]
Description=Podcast Radio Liquidsoap stream
After=network.target icecast2.service
Requires=icecast2.service

[Service]
Type=simple
EnvironmentFile=/var/www/podcast_radio/.env
ExecStart=/usr/bin/liquidsoap /var/www/podcast_radio/radio.liq
Restart=on-failure
RestartSec=5
User=podcast_radio

[Install]
WantedBy=multi-user.target
```

A dedicated `podcast_radio` system user (not `www-data`, not root) keeps
this isolated from the CMS process, with read access to the episode
directory and write access to `/var/lib/podcast_radio/`.

The exact Liquidsoap script (shuffle-exhaustion detection, safety
fallback source so Icecast doesn't drop if the playlist is momentarily
empty, ICY metadata per track) will be written and tested locally before
this goes on the server — this plan covers the deployment shape, not the
finished script.

### 5. Public access — Nginx + subdomain

New DNS record: `radio.<domain>` → same droplet IP. Nginx vhost proxies to
Icecast, with buffering off so audio isn't held up waiting to fill a
buffer:

```nginx
server {
    listen 443 ssl;
    server_name radio.example.com;

    location /stream {
        proxy_pass http://127.0.0.1:8000/stream;
        proxy_buffering off;
        proxy_set_header Host $host;
    }

    # TLS via certbot, same as the main site
}
```

```bash
sudo certbot --nginx -d radio.example.com
```

### 6. Firewall

No new inbound ports needed — Icecast stays bound to localhost and is only
reached through Nginx (80/443, already open). Don't open 8000 externally.

### 7. Deploy/update script

Mirror `podcast_cms/deploy.sh`'s shape: `git pull`, reinstall Python deps
if changed, `systemctl restart podcast-radio`, verify `is-active`. Icecast
itself rarely needs restarting on deploy (config changes only).

## Local development

Run Icecast and Liquidsoap locally (`brew install icecast liquidsoap` on
macOS) against a small local test directory before touching the server, and
confirm the stream plays in VLC/browser and that exhaustion correctly
triggers a rescan+reshuffle picking up a file dropped in mid-stream.

The playlist builder has unit tests that need no audio, no network and no
third-party packages:

```bash
python -m unittest discover tests
```

The Liquidsoap script is checked separately (this is also the first step of
`deploy.sh`, so a broken script fails the deploy before the service
restarts):

```bash
liquidsoap --check radio.liq
```

To watch a rotation rebuild without waiting for a full playthrough, build
the playlist by hand:

```bash
RADIO_SOURCE_TYPE=local_dir RADIO_SOURCE_LOCATION=./testaudio \
  python builder.py --playlist-path ./playlist.m3u --dry-run
```

## Open questions / concerns

- **Bandwidth cost**: a 24/7 audio stream is a very different traffic
  profile from the CMS's occasional page/RSS requests. Worth sanity-checking
  the droplet's bandwidth allowance against expected listener counts before
  going live — Icecast fans one encoded stream out to all listeners (no
  per-listener transcode cost), but egress is egress.
- **CPU**: Liquidsoap has to transcode to a consistent output format/bitrate
  since source episode files won't all share identical encoding — this
  is a single ongoing transcode regardless of listener count, so should be
  cheap, but worth confirming on the actual droplet spec.
- **"Now playing" metadata**: *partly settled.* The builder writes extended
  M3U (`#EXTINF` titles) rather than bare paths, so per-track titles cost
  essentially nothing — the provider already carries a title alongside every
  URI. For remote URIs (`rss_feed`, `api_endpoint`) that title is what
  reaches players. For `local_dir` the title is the filename stem, but
  Liquidsoap's decoder prefers the file's own ID3 tags where they exist, so
  what listeners see depends on how well-tagged the episode files are —
  worth spot-checking against the real Into the Moss files, and worth
  deciding whether to force the playlist title to win (via `annotate:` URIs
  instead of `#EXTINF`) if the tags turn out to be messy.
- **Monitoring**: nothing currently alerts if Liquidsoap or Icecast dies;
  worth deciding whether that's a manual-check-in situation for now or
  needs a health check.
- **Content**: since this only ever streams your own podcast catalogue,
  there's no third-party licensing concern — flagging only in case that
  assumption changes later (e.g. adding music beds/ads).
