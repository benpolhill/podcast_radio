"""Source providers: resolve "what can we play right now" into episodes.

Every provider module exposes a single function::

    def get_episodes() -> list[Episode]

where ``Episode.uri`` is something Liquidsoap can play directly (a local
filesystem path or an HTTP(S) URL) and ``Episode.title`` is the display
title used for ICY "now playing" metadata.

The implementation is selected by ``RADIO_SOURCE_TYPE``. Adding a fourth
source type means adding one module here plus one branch in
:func:`get_provider` — nothing else in the project should need to change.

Provider modules are imported lazily so that a deployment only needs the
dependencies of the provider it actually uses (``local_dir`` has none).
"""

from __future__ import annotations

import os
from typing import Callable, NamedTuple


class Episode(NamedTuple):
    """One playable item: a URI Liquidsoap understands, plus its title."""

    uri: str
    title: str


Provider = Callable[[], "list[Episode]"]

SOURCE_TYPES = ("local_dir", "rss_feed", "api_endpoint")


def get_provider(source_type: str | None = None) -> Provider:
    """Return the ``get_episodes`` callable for ``source_type``.

    Defaults to the ``RADIO_SOURCE_TYPE`` environment variable.
    """
    if source_type is None:
        source_type = os.environ.get("RADIO_SOURCE_TYPE", "")
    source_type = source_type.strip()

    if source_type == "local_dir":
        from . import local_dir

        return local_dir.get_episodes
    elif source_type == "rss_feed":
        from . import rss_feed

        return rss_feed.get_episodes
    elif source_type == "api_endpoint":
        from . import api_endpoint

        return api_endpoint.get_episodes

    raise ValueError(
        f"Unknown RADIO_SOURCE_TYPE {source_type!r}; "
        f"expected one of {', '.join(SOURCE_TYPES)}"
    )


def source_location() -> str:
    """Return ``RADIO_SOURCE_LOCATION``, whose meaning is provider-specific.

    A directory path for ``local_dir``, a feed URL for ``rss_feed``, an
    endpoint URL for ``api_endpoint``.
    """
    location = os.environ.get("RADIO_SOURCE_LOCATION", "").strip()
    if not location:
        raise ValueError("RADIO_SOURCE_LOCATION is not set")
    return location
