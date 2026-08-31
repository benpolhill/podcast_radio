#!/usr/bin/env python3
"""Playlist builder.

Calls the configured source provider, shuffles the result, and writes it to
the playlist file Liquidsoap reads. Run once at stream startup and again
each time Liquidsoap reports the playlist fully played through.

The playlist is written to a temp file in the same directory and then
atomically renamed into place, so Liquidsoap never reads a half-written
file. Unplayable entries (a file deleted between builds, say) are skipped
with a log line rather than failing the build. If the build fails outright
the previous playlist is left untouched.

Usage:
    python builder.py [--playlist-path PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import logging
import os
import random
import sys
import tempfile
from pathlib import Path

from source_providers import Episode, get_provider

DEFAULT_PLAYLIST_PATH = "/var/lib/podcast_radio/playlist.m3u"

log = logging.getLogger("builder")


def load_dotenv(path: Path) -> None:
    """Load ``KEY=value`` lines from ``path`` without overriding real env vars.

    Under systemd the environment comes from ``EnvironmentFile``; this is
    only so that running ``builder.py`` by hand picks up the same ``.env``.
    """
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def playlist_path() -> Path:
    return Path(os.environ.get("RADIO_PLAYLIST_PATH", DEFAULT_PLAYLIST_PATH))


def is_playable(episode: Episode) -> bool:
    """Whether ``episode`` can be handed to Liquidsoap as-is."""
    uri = episode.uri.strip()
    if not uri:
        log.warning("Skipping episode %r with an empty URI", episode.title)
        return False
    if uri.startswith(("http://", "https://")):
        # Remote URIs are taken on trust — probing every one on each build
        # would be slow, and Liquidsoap skips a request it cannot resolve.
        return True

    path = Path(uri)
    if not path.is_file():
        log.warning("Skipping missing file %s", uri)
        return False
    if not os.access(path, os.R_OK):
        log.warning("Skipping unreadable file %s", uri)
        return False
    return True


def render_m3u(episodes: list[Episode]) -> str:
    """Render episodes as extended M3U.

    The ``#EXTINF`` titles are what Liquidsoap passes through to Icecast as
    ICY "now playing" metadata for remote URIs; for local files its decoder
    prefers the file's own tags where those exist.
    """
    lines = ["#EXTM3U"]
    for episode in episodes:
        # Collapse whitespace: a newline in a title would corrupt the file.
        title = " ".join(episode.title.split()) or Path(episode.uri).stem
        lines.append(f"#EXTINF:-1,{title}")
        lines.append(episode.uri.strip())
    return "\n".join(lines) + "\n"


def write_atomic(path: Path, contents: str) -> None:
    """Write ``contents`` to ``path`` via a temp file and an atomic rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=".playlist-", suffix=".m3u.tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        # mkstemp creates 0600; Liquidsoap may run as a different user.
        tmp_path.chmod(0o644)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def build(path: Path, dry_run: bool = False) -> list[Episode]:
    """Fetch, filter and shuffle episodes, then write the playlist."""
    provider = get_provider()
    episodes = list(provider())

    playable = [episode for episode in episodes if is_playable(episode)]
    skipped = len(episodes) - len(playable)
    if skipped:
        log.warning("Skipped %d unplayable episode(s)", skipped)
    if not playable:
        log.warning("No playable episodes; writing an empty playlist")

    random.shuffle(playable)

    if dry_run:
        sys.stdout.write(render_m3u(playable))
    else:
        write_atomic(path, render_m3u(playable))
        log.info("Wrote %d episode(s) to %s", len(playable), path)
    return playable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--playlist-path",
        type=Path,
        default=None,
        help=f"where to write the playlist (default: $RADIO_PLAYLIST_PATH or {DEFAULT_PLAYLIST_PATH})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the playlist to stdout instead of writing it",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    load_dotenv(Path(__file__).resolve().parent / ".env")

    path = args.playlist_path or playlist_path()
    try:
        build(path, dry_run=args.dry_run)
    except Exception:
        # Leave the existing playlist in place; Liquidsoap keeps streaming
        # the old rotation rather than falling off the air.
        log.exception("Playlist build failed; leaving %s untouched", path)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
