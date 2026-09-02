# Podcast Radio

An Icecast radio station that streams a randomised, continuously-refreshed
rotation of audio files. It's built to be source-agnostic: point it at a
local directory, an RSS feed, or a JSON API endpoint, and it builds a shuffled
playlist and streams it 24/7, rebuilding the playlist (and picking up new
files) each time it plays through the full rotation.

The first deployment streams the "Into the Moss" back catalogue from the
`podcast_cms` server, but nothing in the design is specific to that project.

**Status: live.** Deployed 2026-09-01 as `Radio Moss`, streaming 235
episodes at <https://radio.intothemoss.com/stream>, with a player page at
<https://intothemoss.com/radio>. Sections below are a record of what runs,
not a plan.

## How it works

Four pieces, each replaceable on its own:

```
[Source Provider] -> [Playlist Builder] -> [Liquidsoap] -> [Icecast] -> [Nginx] -> listeners
```

1. **Source Provider** — resolves "what can we play right now" into a list
   of `(playable URI, display title)` pairs. Three implementations, selected
   by config:
   - `local_dir` — scans a directory on disk for audio files (this is how
     the Into the Moss deployment runs: it scans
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

# Status endpoint (loopback only; Nginx proxies it behind basic auth)
RADIO_HARBOR_PORT=8080

# Stream metadata (shown in players and Icecast's directory)
RADIO_STATION_NAME=Podcast Radio
RADIO_STATION_DESCRIPTION=
RADIO_STATION_GENRE=Podcast
RADIO_STATION_URL=
```

`.env.example` ships the same list with comments; copy it to `.env` to
start. Everything has a working default except `ICECAST_SOURCE_PASSWORD`.

## Deployment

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

The unit as deployed is `deploy/podcast-radio.service` — copy it to
`/etc/systemd/system/` rather than retyping it here, so this file cannot
drift from what actually runs. It adds `NoNewPrivileges`, `PrivateTmp` and
`ProtectSystem=strict` on top of the obvious `EnvironmentFile` /
`ExecStart` / `Restart=on-failure` shape.

Note that `Restart=on-failure` does **not** cover a clean exit: if
Liquidsoap ever exits 0 the stream stays down and nothing restarts it. See
"Open questions" on monitoring.

A dedicated `podcast_radio` system user (not `www-data`, not root) keeps
this isolated from the CMS process, with read access to the episode
directory and write access to `/var/lib/podcast_radio/`.

`radio.liq` ships all of this: shuffle-exhaustion detection, a safety
fallback source (silence, or `RADIO_FALLBACK_FILE`) so Icecast never sees
the source client drop, per-track ICY metadata, and the status endpoint
below. It is validated with `liquidsoap --check` as the first step of
`deploy.sh`, so a broken script fails the deploy before the service
restarts.

### 5. Public access — Nginx + subdomain

DNS record `radio.intothemoss.com` → the droplet IP, TLS via
`certbot --nginx -d radio.intothemoss.com`.

**The block does not live in its own file.** It sits inside
`/etc/nginx/sites-available/intothemoss`, the CMS's vhost — the one place
the "stay operationally independent" rule got bent, because both sites share
one certbot-managed config. Editing the radio edge means editing the CMS's
file. Reproduced here so it is recoverable:

```nginx
server {
    listen 443 ssl;
    server_name radio.intothemoss.com;

    # Icecast already sends "Access-Control-Allow-Origin: *" on both of these,
    # which is what lets the player page at intothemoss.com/radio read the
    # stream through the Web Audio API to draw the waveform. Do not add one
    # here as well: two of the header makes browsers fail the CORS check.
    location /stream {
        proxy_pass http://127.0.0.1:8000/stream;
        proxy_buffering off;
        proxy_set_header Host $host;
    }

    location = /status-json.xsl {
        proxy_pass http://127.0.0.1:8000/status-json.xsl;
        proxy_set_header Host $host;
    }

    # Liquidsoap's own view of the rotation and where it has got to. Public:
    # it carries filename stems already public under /media/episodes/, and no
    # paths, ports or versions. Icecast does not know the position — only
    # Liquidsoap tracks it.
    location = /rotation.json {
        proxy_pass http://127.0.0.1:8080/rotation.json;
        proxy_set_header Host $host;
        proxy_hide_header Server;
    }

    # Nothing else lives on this subdomain; send visitors to the player.
    location = / {
        return 301 https://intothemoss.com/radio;
    }

    # TLS via certbot, same as the main site
    ssl_certificate     /etc/letsencrypt/live/radio.intothemoss.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/radio.intothemoss.com/privkey.pem;
}
```

### 6. Status endpoint

`radio.liq` registers a Liquidsoap harbor handler on `127.0.0.1:8080`
(`RADIO_HARBOR_PORT`, loopback only) serving `GET /rotation.json`:

```json
{
  "station": "Radio Moss",
  "playing": {"position": 74, "of": 235, "title": "Nightingale",
              "file": "149_kKOm22H"},
  "rotation": [{"position": 1, "file": "088_8XrBiYn"}, ...]
}
```

Liquidsoap is the only thing that knows the playback position — Icecast does
not track it, and the playlist file does not record it. Before this endpoint
existed the position was only ever written to the log.

**It is public, and stays safe by carrying nothing privileged.** Entries are
filename stems, never paths: the same names already served publicly under
`intothemoss.com/media/episodes/`. No absolute path, port, version or
directory layout appears in the payload, and Nginx hides the upstream
`Server` header. Anything added here later must clear the same bar — a full
path in `playing.file` is exactly the sort of thing that would quietly
undo it.

The listing is cached in memory and refreshed only when the rotation is
rebuilt, so public requests never hit the disk. `GET` only; a `HEAD` gets
404 from harbor.

### 7. Firewall

No new inbound ports needed — Icecast stays bound to localhost and is only
reached through Nginx (80/443, already open). Don't open 8000 externally.

### 8. Deploy/update script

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
- **"Now playing" metadata**: *settled — and the spot-check found a bug.*
  Liquidsoap's decoder prefers the file's own ID3 tags over the `#EXTINF`
  title, and 42 of the 235 Into the Moss episodes (196-237) had no tags at
  all. A file with no title produces no metadata update, and **Icecast keeps
  displaying whatever it was last sent** — so those tracks showed the
  *previous* episode's name. Wrong information, not missing information.

  Fixed on 2026-09-02 in three places: the 42 files were backfilled from the
  CMS database; `podcast_cms` now writes ID3 tags at publish time so new
  episodes arrive tagged; and `radio.liq` gained an `ensure_title`
  `map_metadata` wrapper that synthesises a title from the filename whenever
  a file lacks one, so no future untagged upload can bring the bug back.
  That last one is the load-bearing fix — keep it.
- **Monitoring**: still open. Nothing alerts if Liquidsoap or Icecast dies,
  and `Restart=on-failure` won't catch a clean exit. `/rotation.json` is a
  reasonable thing to poll if this gets a health check.
- **Content**: since this only ever streams your own podcast catalogue,
  there's no third-party licensing concern — flagging only in case that
  assumption changes later (e.g. adding music beds/ads).
