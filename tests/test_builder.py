"""Unit tests for the playlist builder and the local_dir provider.

Run with:  python -m unittest discover tests
No third-party dependencies — these cover local_dir only, since rss_feed
and api_endpoint need feedparser/requests and a network stub.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import builder
from source_providers import Episode, get_provider


class TempSourceDir(unittest.TestCase):
    """Base class giving each test a throwaway source dir and playlist path."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.source = self.root / "episodes"
        self.source.mkdir()
        self.playlist = self.root / "playlist.m3u"

        for key in ("RADIO_SOURCE_TYPE", "RADIO_SOURCE_LOCATION"):
            self.addCleanup(os.environ.pop, key, None)
        os.environ["RADIO_SOURCE_TYPE"] = "local_dir"
        os.environ["RADIO_SOURCE_LOCATION"] = str(self.source)

    def add_episode(self, name: str) -> Path:
        path = self.source / name
        path.write_bytes(b"fake audio")
        return path

    def playlist_uris(self) -> list[str]:
        return [
            line
            for line in self.playlist.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        ]


class LocalDirProviderTests(TempSourceDir):
    def test_picks_up_audio_and_ignores_other_files(self) -> None:
        self.add_episode("one.mp3")
        self.add_episode("two.MP3")  # extension match is case-insensitive
        self.add_episode("notes.txt")

        episodes = get_provider()()

        self.assertEqual({e.title for e in episodes}, {"one", "two"})

    def test_missing_directory_returns_no_episodes(self) -> None:
        os.environ["RADIO_SOURCE_LOCATION"] = str(self.root / "nope")

        self.assertEqual(get_provider()(), [])

    def test_unknown_source_type_is_rejected(self) -> None:
        os.environ["RADIO_SOURCE_TYPE"] = "carrier_pigeon"

        with self.assertRaises(ValueError):
            get_provider()


class BuildTests(TempSourceDir):
    def test_writes_every_episode_with_a_title(self) -> None:
        for n in range(5):
            self.add_episode(f"ep-{n}.mp3")

        builder.build(self.playlist)

        contents = self.playlist.read_text(encoding="utf-8")
        self.assertTrue(contents.startswith("#EXTM3U\n"))
        self.assertEqual(len(self.playlist_uris()), 5)
        self.assertEqual(contents.count("#EXTINF:-1,"), 5)

    def test_skips_files_deleted_between_provider_and_write(self) -> None:
        present = self.add_episode("present.mp3")
        missing = self.source / "missing.mp3"

        episodes = [
            Episode(uri=str(present), title="present"),
            Episode(uri=str(missing), title="missing"),
            Episode(uri="", title="empty"),
        ]
        playable = [e for e in episodes if builder.is_playable(e)]

        self.assertEqual([e.title for e in playable], ["present"])

    def test_remote_uris_are_kept_without_probing(self) -> None:
        self.assertTrue(
            builder.is_playable(Episode(uri="https://example.com/ep.mp3", title="ep"))
        )

    def test_empty_source_writes_an_empty_playlist(self) -> None:
        builder.build(self.playlist)

        self.assertEqual(self.playlist_uris(), [])
        self.assertEqual(self.playlist.read_text(encoding="utf-8"), "#EXTM3U\n")

    def test_titles_with_newlines_do_not_corrupt_the_file(self) -> None:
        path = self.add_episode("weird.mp3")
        rendered = builder.render_m3u([Episode(uri=str(path), title="two\nlines")])

        self.assertEqual(
            rendered.splitlines(), ["#EXTM3U", "#EXTINF:-1,two lines", str(path)]
        )

    def test_failed_build_leaves_the_previous_playlist_intact(self) -> None:
        self.add_episode("one.mp3")
        builder.build(self.playlist)
        before = self.playlist.read_text(encoding="utf-8")

        os.environ["RADIO_SOURCE_TYPE"] = "carrier_pigeon"
        exit_code = builder.main(["--playlist-path", str(self.playlist)])

        self.assertEqual(exit_code, 1)
        self.assertEqual(self.playlist.read_text(encoding="utf-8"), before)

    def test_write_is_atomic_and_leaves_no_temp_files(self) -> None:
        self.add_episode("one.mp3")

        builder.build(self.playlist)

        self.assertEqual(
            [p.name for p in self.playlist.parent.iterdir() if p.name.endswith(".tmp")],
            [],
        )
        self.assertEqual(self.playlist.stat().st_mode & 0o777, 0o644)

    def test_rebuild_picks_up_a_file_added_since_the_last_build(self) -> None:
        self.add_episode("one.mp3")
        builder.build(self.playlist)
        self.assertEqual(len(self.playlist_uris()), 1)

        self.add_episode("two.mp3")
        builder.build(self.playlist)

        self.assertEqual(len(self.playlist_uris()), 2)


if __name__ == "__main__":
    unittest.main()
