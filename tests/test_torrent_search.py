"""Tests for torrent_search.py — filtering, sorting, comparison."""
import pytest
from unittest.mock import AsyncMock, MagicMock
from torrent_search import TorrentSearch, SearchFilters
from utp_client import Torrent


def make_torrent(
    id="1", name="Test", resolution="1080p", seeders=10, size=1000,
    freeleech="0", internal=False, created_at="2024-01-01",
) -> Torrent:
    t = MagicMock(spec=Torrent)
    t.id = id
    t.name = name
    t.resolution = resolution
    t.seeders = seeders
    t.size = size
    t.freeleech = freeleech
    t.is_freeleech = freeleech != "0"
    t.internal = internal
    t.created_at = created_at
    t.download_link = f"http://example.com/{id}"
    t.details_link = f"http://example.com/details/{id}"
    t.magnet_link = None
    t.size_human = f"{size} MB"
    t.leechers = 5
    t.category = "Movie"
    t.release_year = "2024"
    t.type = "BluRay"
    t.analysis = MagicMock()
    t.analysis.resolution = resolution
    t.analysis.resolution_rank = {"2160p": 4, "1080p": 3, "720p": 2}.get(resolution, 0)
    t.analysis.video_codec = "HEVC/H.265"
    t.analysis.hdr = "SDR"
    t.analysis.name_source = "BluRay"
    t.analysis.audio_codecs = ["DTS"]
    t.analysis.audio_languages = ["English"]
    t.analysis.subtitle_languages = []
    t.analysis.has_ukrainian_audio = False
    t.analysis.has_ukrainian_subs = False
    t.analysis.has_english_audio = True
    t.analysis.quality_score = 70
    t.analysis.edition = ""
    t.analysis.multichannel = True
    t.to_dict = MagicMock(return_value={"id": id, "name": name})
    return t


class TestSearchFilters:
    def test_default_sort(self):
        f = SearchFilters()
        assert f.sort_by == "quality_score"
        assert f.sort_dir == "desc"

    def test_custom_filters(self):
        f = SearchFilters(
            resolution="2160p",
            has_ukrainian_audio=True,
            min_seeders=5,
        )
        assert f.resolution == "2160p"
        assert f.has_ukrainian_audio is True
        assert f.min_seeders == 5


class TestSorting:
    def setup_method(self):
        self.search = TorrentSearch(MagicMock())

    def test_sort_by_seeders(self):
        t1 = make_torrent(id="1", seeders=5)
        t2 = make_torrent(id="2", seeders=20)
        t3 = make_torrent(id="3", seeders=10)
        result = self.search._sort([t1, t2, t3], "seeders", "desc")
        assert [t.id for t in result] == ["2", "3", "1"]

    def test_sort_by_size(self):
        t1 = make_torrent(id="1", size=500)
        t2 = make_torrent(id="2", size=2000)
        result = self.search._sort([t1, t2], "size", "asc")
        assert result[0].id == "1"

    def test_sort_by_quality(self):
        t1 = make_torrent(id="1")
        t1.analysis.quality_score = 60
        t2 = make_torrent(id="2")
        t2.analysis.quality_score = 90
        result = self.search._sort([t1, t2], "quality_score", "desc")
        assert result[0].id == "2"


class TestFiltering:
    def setup_method(self):
        self.search = TorrentSearch(MagicMock())

    def test_filter_resolution(self):
        t1 = make_torrent(id="1", resolution="1080p")
        t2 = make_torrent(id="2", resolution="2160p")
        f = SearchFilters(resolution="2160p")
        result = self.search._apply_filters([t1, t2], f)
        assert len(result) == 1
        assert result[0].id == "2"

    def test_filter_min_seeders(self):
        t1 = make_torrent(id="1", seeders=3)
        t2 = make_torrent(id="2", seeders=15)
        f = SearchFilters(min_seeders=5)
        result = self.search._apply_filters([t1, t2], f)
        assert len(result) == 1
        assert result[0].id == "2"

    def test_filter_ukrainian_audio(self):
        t1 = make_torrent(id="1")
        t1.analysis.has_ukrainian_audio = False
        t2 = make_torrent(id="2")
        t2.analysis.has_ukrainian_audio = True
        f = SearchFilters(has_ukrainian_audio=True)
        result = self.search._apply_filters([t1, t2], f)
        assert len(result) == 1
        assert result[0].id == "2"


class TestBestRelease:
    def setup_method(self):
        self.search = TorrentSearch(MagicMock())

    def test_best_by_quality(self):
        t1 = make_torrent(id="1", seeders=100)
        t1.analysis.quality_score = 60
        t2 = make_torrent(id="2", seeders=5)
        t2.analysis.quality_score = 95
        best = self.search.get_best_release([t1, t2])
        assert best.id == "2"

    def test_best_empty(self):
        assert self.search.get_best_release([]) is None

    def test_best_freeleech_bonus(self):
        t1 = make_torrent(id="1", seeders=10, freeleech="0")
        t1.analysis.quality_score = 80
        t2 = make_torrent(id="2", seeders=10, freeleech="100")
        t2.analysis.quality_score = 80
        best = self.search.get_best_release([t1, t2])
        assert best.id == "2"  # freeleech wins tie


class TestComparison:
    def setup_method(self):
        self.search = TorrentSearch(MagicMock())

    def test_build_comparison(self):
        t1 = make_torrent(id="1", name="Release.A")
        t2 = make_torrent(id="2", name="Release.B")
        rows = self.search.build_comparison([t1, t2])
        assert len(rows) == 2
        assert rows[0].quality_score >= rows[1].quality_score

    def test_comparison_sorted_by_score(self):
        t1 = make_torrent(id="1")
        t1.analysis.quality_score = 50
        t2 = make_torrent(id="2")
        t2.analysis.quality_score = 90
        rows = self.search.build_comparison([t1, t2])
        assert rows[0].id == "2"


class TestDuplicates:
    def setup_method(self):
        self.search = TorrentSearch(MagicMock())

    def test_detect_duplicates(self):
        t1 = make_torrent(id="1", name="Release.A", size=5000)
        t2 = make_torrent(id="2", name="Release.B", size=5000)
        t3 = make_torrent(id="3", name="Release.C", size=9000)
        groups = self.search.detect_duplicates([t1, t2, t3])
        assert len(groups) == 1
        assert len(groups[0]) == 2

    def test_no_duplicates(self):
        t1 = make_torrent(id="1", size=1000)
        t2 = make_torrent(id="2", size=2000)
        groups = self.search.detect_duplicates([t1, t2])
        assert len(groups) == 0
