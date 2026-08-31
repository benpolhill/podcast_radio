"""RSS/Atom podcast feed source provider.

``RADIO_SOURCE_LOCATION`` is the feed URL. Each item contributes one
episode: the first audio ``<enclosure>``'s URL as the playable URI and the
item ``<title>`` as the display title. Items with no usable enclosure are
skipped with a log line.

Requires ``feedparser``.
"""

from __future__ import annotations

import logging

import feedparser

from . import Episode, source_location

log = logging.getLogger(__name__)


def _enclosure_url(entry) -> str | None:
    """Return the URL of the first audio enclosure on ``entry``, if any."""
    audio = None
    for link in getattr(entry, "links", []) or []:
        if link.get("rel") != "enclosure":
            continue
        href = (link.get("href") or "").strip()
        if not href:
            continue
        # Prefer a declared audio type, but fall back to any enclosure —
        # feeds are inconsistent about the type attribute.
        if (link.get("type") or "").startswith("audio/"):
            return href
        audio = audio or href
    return audio


def get_episodes() -> list[Episode]:
    url = source_location()
    feed = feedparser.parse(url)

    if getattr(feed, "bozo", False) and not feed.entries:
        log.warning("Could not parse feed %s: %s", url, getattr(feed, "bozo_exception", ""))
        return []

    episodes: list[Episode] = []
    for entry in feed.entries:
        href = _enclosure_url(entry)
        if not href:
            log.warning("Skipping feed item with no audio enclosure: %r", getattr(entry, "title", "<untitled>"))
            continue
        title = (getattr(entry, "title", "") or "").strip() or href.rsplit("/", 1)[-1]
        episodes.append(Episode(uri=href, title=title))

    log.info("Found %d episode(s) in feed %s", len(episodes), url)
    return episodes
