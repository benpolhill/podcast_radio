"""JSON API source provider.

``RADIO_SOURCE_LOCATION`` is an endpoint URL returning a JSON list of
objects, each with a ``url`` and a ``title`` key::

    [
      {"url": "https://example.com/media/episodes/ep-01.mp3", "title": "Episode 1"},
      {"url": "https://example.com/media/episodes/ep-02.mp3", "title": "Episode 2"}
    ]

PROVISIONAL: this shape is the one documented in ``README.md``, but the
serving side (a ``podcast_cms`` endpoint, most likely) has not been built
or agreed yet. Treat the contract above as a placeholder to be confirmed
before anything depends on it — objects missing either key are skipped
with a log line rather than guessed at.

Requires ``requests``.
"""

from __future__ import annotations

import logging

import requests

from . import Episode, source_location

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30


def get_episodes() -> list[Episode]:
    url = source_location()
    response = requests.get(url, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    payload = response.json()

    if not isinstance(payload, list):
        log.warning(
            "Expected a JSON list from %s, got %s; returning no episodes",
            url,
            type(payload).__name__,
        )
        return []

    episodes: list[Episode] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            log.warning("Skipping non-object entry at index %d from %s", index, url)
            continue
        href = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not href:
            log.warning("Skipping entry at index %d with no 'url' key", index)
            continue
        episodes.append(Episode(uri=href, title=title or href.rsplit("/", 1)[-1]))

    log.info("Found %d episode(s) at %s", len(episodes), url)
    return episodes
