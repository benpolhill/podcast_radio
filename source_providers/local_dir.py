"""Local directory source provider.

``RADIO_SOURCE_LOCATION`` is a directory path. Audio files are matched by
extension; the scan is deliberately non-recursive, matching how the Into
the Moss episode directory (``/var/www/intothemoss_cms/media/episodes/``)
is laid out today.

Titles come from the filename stem, since a bare directory carries no
other metadata. Liquidsoap will read the file's own tags at decode time,
which take precedence where they exist.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from . import Episode, source_location

log = logging.getLogger(__name__)

AUDIO_EXTENSIONS = frozenset(
    {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav"}
)


def get_episodes() -> list[Episode]:
    directory = Path(source_location())
    if not directory.is_dir():
        log.warning("Source directory %s does not exist or is not a directory", directory)
        return []

    episodes: list[Episode] = []
    for entry in sorted(directory.iterdir()):
        if entry.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        if not entry.is_file():
            continue
        if not os.access(entry, os.R_OK):
            log.warning("Skipping unreadable file %s", entry)
            continue
        episodes.append(Episode(uri=str(entry.resolve()), title=entry.stem))

    log.info("Found %d audio file(s) in %s", len(episodes), directory)
    return episodes
