#!/usr/bin/env liquidsoap
#
# Podcast Radio — streams a shuffled, auto-refreshing rotation to Icecast.
#
# The playlist file is built by builder.py (already shuffled, so this script
# plays it in order). Tracks played are counted against the playlist length;
# once the rotation is exhausted we re-run the builder and reload the now
# fresh — and possibly longer — playlist, picking up anything new that
# appeared in the source.
#
# Targets Liquidsoap 2.x. Validate before deploying:
#     liquidsoap --check radio.liq

settings.log.stdout := true
settings.log.level := 3

# ---------------------------------------------------------------- config

# Env vars come from systemd's EnvironmentFile (see .env.example).
def env(name, default) =
  value = list.assoc(default="", name, environment())
  if value == "" then default else value end
end

playlist_file = env("RADIO_PLAYLIST_PATH", "/var/lib/podcast_radio/playlist.m3u")
builder_cmd = env(
  "RADIO_BUILDER_CMD",
  "/var/www/podcast_radio/venv/bin/python /var/www/podcast_radio/builder.py"
)
fallback_file = env("RADIO_FALLBACK_FILE", "")

icecast_host = env("ICECAST_HOST", "127.0.0.1")
icecast_port = int_of_string(default=8000, env("ICECAST_PORT", "8000"))
icecast_password = env("ICECAST_SOURCE_PASSWORD", "hackme")
icecast_mount = env("ICECAST_MOUNT", "/stream")

# "128k" -> 128
bitrate = int_of_string(
  default=128,
  string.replace(pattern="[^0-9]", fun (_) -> "", env("RADIO_BITRATE", "128k"))
)

station_name = env("RADIO_STATION_NAME", "Podcast Radio")
station_description = env("RADIO_STATION_DESCRIPTION", "")
station_genre = env("RADIO_STATION_GENRE", "Podcast")
station_url = env("RADIO_STATION_URL", "")

# Local-only status endpoint. Nginx reverse-proxies it behind basic auth;
# nothing should reach this port from outside the box.
harbor_port = int_of_string(default=8080, env("RADIO_HARBOR_PORT", "8080"))
settings.harbor.bind_addrs := ["127.0.0.1"]

# ------------------------------------------------------- playlist rebuild

def rebuild() =
  log(label="radio", "Rebuilding playlist: #{builder_cmd}")
  result = process.run(builder_cmd)
  if result.stdout != "" then log(label="radio", "builder: #{result.stdout}") end
  if result.stderr != "" then log(label="radio", "builder: #{result.stderr}") end
end

# Every playable entry in the playlist, in play order: each non-blank line
# that isn't an #EXTM3U/#EXTINF comment, reduced to its filename stem.
#
# Stems, never full paths — this listing is served publicly by the status
# endpoint below, and the absolute path of the source directory is nobody
# else's business. The stems are the same names already public under
# intothemoss.com/media/episodes/.
def rotation_entries() =
  if file.exists(playlist_file) then
    lines = string.split(separator="\n", file.contents(playlist_file))
    entries =
      list.filter(
        fun (line) ->
          begin
            trimmed = string.trim(line)
            trimmed != "" and not string.match(pattern="^#", trimmed)
          end,
        lines
      )
    list.mapi(
      fun (i, line) ->
        {
          position = i + 1,
          file = path.remove_extension(path.basename(string.trim(line)))
        },
      entries
    )
  else
    log(label="radio", "Playlist #{playlist_file} does not exist yet")
    []
  end
end

# Build once before the playlist source first reads the file.
rebuild()

# Cached so the public status endpoint never re-reads the playlist from disk
# per request; refreshed only when the rotation itself is rebuilt.
rotation_listing = ref(rotation_entries())
tracks_in_rotation = ref(list.length(!rotation_listing))
tracks_played = ref(0)
current_title = ref("")
current_file = ref("")

log(label="radio", "Starting with #{!tracks_in_rotation} track(s) in rotation")

# ---------------------------------------------------------------- sources

rotation_pl =
  playlist(
    id="rotation",
    mode="normal",       # builder.py already shuffled; don't reshuffle on top
    reload_mode="never", # we reload explicitly, after re-running the builder
    loop=true,
    mime_type="audio/x-mpegurl",
    playlist_file
  )

# A file with no title tag must never inherit the previous track's metadata.
# Icecast keeps displaying whatever it was last sent, so an absent title
# shows the *wrong* episode name rather than no name at all — episodes
# 196-237 shipped untagged and did exactly that until 2026-09-02. The tags
# are backfilled now, but one untagged upload would bring it straight back,
# so synthesise a title from the filename whenever the file lacks one.
def ensure_title(m) =
  if string.trim(m["title"]) == "" then
    [("title", path.remove_extension(path.basename(m["filename"])))]
  else
    []
  end
end

rotation = map_metadata(ensure_title, rotation_pl)

def refresh_rotation() =
  rebuild()
  rotation_pl.reload()
  rotation_listing := rotation_entries()
  tracks_in_rotation := list.length(!rotation_listing)
  tracks_played := 0
  log(label="radio", "Reloaded rotation: #{!tracks_in_rotation} track(s)")
end

def on_new_track(m) =
  tracks_played := !tracks_played + 1
  current_title := m["title"]
  current_file := path.remove_extension(path.basename(m["filename"]))
  log(label="radio", "Playing track #{!tracks_played} of #{!tracks_in_rotation}")
  if !tracks_played >= !tracks_in_rotation then
    log(label="radio", "Rotation exhausted")
    refresh_rotation()
  end
end

rotation.on_track(on_new_track)

# An empty rotation never fires on_track, so nothing would ever trigger a
# rebuild — e.g. the first-ever run against a source with no files yet.
thread.run(
  every=300.,
  fun () ->
    if !tracks_in_rotation <= 0 then
      log(label="radio", "Rotation is empty; retrying build")
      refresh_rotation()
    end
)

# Safety net so Icecast never sees the source client drop: a static loop if
# one is configured, silence otherwise.
fallback_source =
  if fallback_file != "" and file.exists(fallback_file) then
    log(label="radio", "Fallback source: #{fallback_file}")
    single(fallback_file)
  else
    log(label="radio", "Fallback source: silence")
    blank()
  end

stream = fallback(track_sensitive=false, [rotation, fallback_source])
stream = mksafe(stream)

# ------------------------------------------------------------ http status

# Liquidsoap is the only thing that knows the playback position: Icecast does
# not track it and the playlist file does not record it. Everything here is
# served from memory — the listing is cached at rebuild time, so a public
# request never touches the disk.
def status_json() =
  json.stringify(
    {
      station = station_name,
      playing =
        {
          position = !tracks_played,
          of = !tracks_in_rotation,
          title = !current_title,
          file = !current_file
        },
      rotation = !rotation_listing
    }
  )
end

harbor.http.register(
  port=harbor_port,
  method="GET",
  "/rotation.json",
  fun (_, response) ->
    begin
      response.content_type("application/json")
      response.data(status_json())
    end
)

log(label="radio", "Status endpoint on 127.0.0.1:#{harbor_port}/rotation.json")

# ----------------------------------------------------------------- output

output.icecast(
  %mp3(bitrate=bitrate, samplerate=44100, stereo=true),
  host=icecast_host,
  port=icecast_port,
  password=icecast_password,
  mount=icecast_mount,
  name=station_name,
  description=station_description,
  genre=station_genre,
  url=station_url,
  encoding="UTF-8",
  stream
)
