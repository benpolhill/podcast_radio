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

# ------------------------------------------------------- playlist rebuild

def rebuild() =
  log(label="radio", "Rebuilding playlist: #{builder_cmd}")
  result = process.run(builder_cmd)
  if result.stdout != "" then log(label="radio", "builder: #{result.stdout}") end
  if result.stderr != "" then log(label="radio", "builder: #{result.stderr}") end
end

# Number of playable entries in the playlist: every non-blank line that
# isn't an #EXTM3U/#EXTINF comment.
def playlist_length() =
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
    list.length(entries)
  else
    log(label="radio", "Playlist #{playlist_file} does not exist yet")
    0
  end
end

# Build once before the playlist source first reads the file.
rebuild()

tracks_in_rotation = ref(playlist_length())
tracks_played = ref(0)

log(label="radio", "Starting with #{!tracks_in_rotation} track(s) in rotation")

# ---------------------------------------------------------------- sources

rotation =
  playlist(
    id="rotation",
    mode="normal",       # builder.py already shuffled; don't reshuffle on top
    reload_mode="never", # we reload explicitly, after re-running the builder
    loop=true,
    mime_type="audio/x-mpegurl",
    playlist_file
  )

def refresh_rotation() =
  rebuild()
  rotation.reload()
  tracks_in_rotation := playlist_length()
  tracks_played := 0
  log(label="radio", "Reloaded rotation: #{!tracks_in_rotation} track(s)")
end

def on_new_track(_) =
  tracks_played := !tracks_played + 1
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
