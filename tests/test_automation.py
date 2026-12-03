"""Tests for automation.py — release detection, state persistence."""
import pytest
import json
from unittest.mock import AsyncMock, MagicMock, patch
from automation import AutomationTasks
from tests.test_torrent_search import make_torrent


def _make_item(tmdb_id="123", name="Test Movie", item_type="Movie", path=None):
    item = MagicMock()
    item.tmdb_id = tmdb_id
    item.name = name
    item.type = item_type
    item.path = path
    return item


def _make_torrent(id="t1", name="Release.2024.1080p", resolution="1080p",
                  seeders=10, freeleech="0%"):
    t = MagicMock()
    t.id = id
    t.name = name
    t.resolution = resolution
    t.seeders = seeders
    t.freeleech = freeleech
    t.is_freeleech = freeleech != "0%"
    t.details_link = "http://example.com/details/1"
    t.analysis = MagicMock()
    t.analysis.quality_score = 70
    t.analysis.has_ukrainian_audio = False
    t.analysis.hdr = "SDR"
    return t


@pytest.fixture
def automation(tmp_path):
    utp = MagicMock()
    jf = MagicMock()
    search = MagicMock()
    qb = MagicMock()
    integrations = MagicMock()
    integrations.ntfy = MagicMock()
    integrations.ntfy.send = AsyncMock(return_value=True)

    with patch("automation.STATE_DIR", tmp_path):
        auto = AutomationTasks(utp, jf, search, qb, integrations)
    return auto


class TestRefreshLibrary:
    async def test_refresh_success(self, automation):
        automation.jf.get_library_items = AsyncMock(
            return_value=[_make_item()]
        )
        result = await automation.refresh_library()
        assert result.success is True
        assert result.details["library_size"] == 1

    async def test_refresh_failure(self, automation):
        automation.jf.get_library_items = AsyncMock(
            side_effect=Exception("Connection refused")
        )
        result = await automation.refresh_library()
        assert result.success is False
        assert "Connection refused" in result.error


class TestDetectNewReleases:
    async def test_first_run_no_notification(self, automation):
        """First run should not trigger notifications."""
        automation.jf.get_library_items = AsyncMock(
            return_value=[_make_item()]
        )
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[_make_torrent()]
        )
        result = await automation.detect_new_releases()
        assert result.success is True
        assert result.details["new_releases"] == 0

    async def test_new_release_detected(self, automation):
        """Second run with a new torrent should detect it."""
        t1 = _make_torrent(id="t1")
        t2 = _make_torrent(id="t2", name="New.Release.2024.2160p")

        automation.jf.get_library_items = AsyncMock(return_value=[_make_item()])
        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[[t1], [t1, t2]]
        )

        # First run (populates seen state)
        await automation.detect_new_releases()
        # Second run (should detect t2 as new)
        result = await automation.detect_new_releases()
        assert result.success is True
        assert result.details["new_releases"] == 1

    async def test_state_persistence(self, automation, tmp_path):
        """State should survive object recreation."""
        t1 = _make_torrent(id="t1")
        automation.jf.get_library_items = AsyncMock(return_value=[_make_item()])
        automation.utp.search_by_tmdb = AsyncMock(return_value=[t1])

        await automation.detect_new_releases()
        assert "123" in automation._seen_releases

        # Create new instance — should load state
        with patch("automation.STATE_DIR", tmp_path):
            new_auto = AutomationTasks(
                automation.utp, automation.jf, automation.search,
                automation.qb, automation.integrations
            )
        assert "123" in new_auto._seen_releases
        assert "t1" in new_auto._seen_releases["123"]

    async def test_error_handling(self, automation):
        """Errors for individual items should not crash the task."""
        item1 = _make_item(tmdb_id="123")
        item2 = _make_item(tmdb_id="456", name="Other Movie")
        automation.jf.get_library_items = AsyncMock(return_value=[item1, item2])
        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[Exception("API error"), [_make_torrent()]]
        )
        result = await automation.detect_new_releases()
        assert result.success is False  # Partial failures are not full success
        assert result.details["errors"] == 1
        assert result.details["partial_failure"] is True
        assert result.error is not None  # Error message preserved

    async def test_all_items_fail(self, automation):
        """When all items fail, it's still a partial failure (not total crash)."""
        item1 = _make_item(tmdb_id="123")
        item2 = _make_item(tmdb_id="456", name="Other Movie")
        automation.jf.get_library_items = AsyncMock(return_value=[item1, item2])
        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[Exception("API error"), Exception("API error")]
        )
        result = await automation.detect_new_releases()
        assert result.details["errors"] == 2


class TestCheckLibraryQuality:
    async def test_quality_check_success(self, automation):
        item = _make_item()
        item.media_streams = [{
            "Type": "Video", "Width": 1920, "Height": 1080, "VideoRange": "SDR",
        }]
        automation.jf.get_library_items = AsyncMock(return_value=[item])

        best = _make_torrent(id="best", name="Movie.2024.2160p.HDR10")
        best.analysis.quality_score = 90
        best.analysis.resolution = "2160p"
        best.analysis.hdr = "HDR10"

        automation.utp.search_by_tmdb = AsyncMock(return_value=[best])
        automation.search.get_best_release = MagicMock(return_value=best)

        result = await automation.check_library_quality()
        assert result.success is True
        assert result.details["potential_upgrades"] == 1

    async def test_quality_check_no_upgrades(self, automation):
        # Item already has 2160p in its name — no upgrade from 1080p best
        item = _make_item(name="Test Movie 2160p HDR")
        automation.jf.get_library_items = AsyncMock(return_value=[item])

        best = _make_torrent()
        best.analysis.quality_score = 50
        best.analysis.resolution = "1080p"
        best.analysis.hdr = "SDR"

        automation.utp.search_by_tmdb = AsyncMock(return_value=[best])
        automation.search.get_best_release = MagicMock(return_value=best)

        result = await automation.check_library_quality()
        assert result.success is True
        assert result.details["potential_upgrades"] == 0

    async def test_quality_check_failure(self, automation):
        automation.jf.get_library_items = AsyncMock(
            side_effect=Exception("Connection refused")
        )
        result = await automation.check_library_quality()
        assert result.success is False

    async def test_quality_check_hdr_upgrade(self, automation):
        """Same resolution but HDR upgrade should be detected."""
        item = _make_item(name="Test Movie 1080p")  # 1080p SDR
        item.media_streams = [{
            "Type": "Video", "Width": 1920, "Height": 1080, "VideoRange": "SDR",
        }]
        automation.jf.get_library_items = AsyncMock(return_value=[item])

        best = _make_torrent(id="best", name="Movie.2024.1080p.HDR10")
        best.analysis.quality_score = 75
        best.analysis.resolution = "1080p"
        best.analysis.hdr = "HDR10"

        automation.utp.search_by_tmdb = AsyncMock(return_value=[best])
        automation.search.get_best_release = MagicMock(return_value=best)

        result = await automation.check_library_quality()
        assert result.success is True
        assert result.details["potential_upgrades"] == 1

    async def test_quality_check_partial_failure(self, automation):
        """Quality check should report partial failure when some items error."""
        item1 = _make_item(tmdb_id="123")
        item2 = _make_item(tmdb_id="456", name="Other Movie")
        automation.jf.get_library_items = AsyncMock(return_value=[item1, item2])

        best = _make_torrent()
        best.analysis.quality_score = 50
        best.analysis.resolution = "1080p"
        best.analysis.hdr = "SDR"

        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[Exception("API error"), [best]]
        )
        automation.search.get_best_release = MagicMock(return_value=best)

        result = await automation.check_library_quality()
        assert result.success is False
        assert result.details["errors"] == 1
        assert result.details["partial_failure"] is True

    def test_infer_item_quality_2160p(self, automation):
        """Quality inference should detect 2160p from item name."""
        item = _make_item(name="Test Movie 2160p UHD")
        q = automation._infer_item_quality(item)
        assert q["resolution"] == "2160p"

    def test_infer_item_quality_1080p(self, automation):
        item = _make_item(name="Test Movie 1080p BluRay")
        q = automation._infer_item_quality(item)
        assert q["resolution"] == "1080p"

    def test_infer_item_quality_hdr(self, automation):
        item = _make_item(name="Test Movie 2160p HDR10")
        q = automation._infer_item_quality(item)
        assert q["hdr"] == "HDR10"

    def test_infer_item_quality_dolby_vision(self, automation):
        item = _make_item(name="Test Movie 2160p DV")
        q = automation._infer_item_quality(item)
        assert q["hdr"] == "Dolby Vision"

    def test_infer_item_quality_no_tags(self, automation):
        """Unknown metadata must stay unknown, never assumed to be SDR."""
        item = _make_item(name="Test Movie")
        q = automation._infer_item_quality(item)
        assert q["resolution"] == "unknown"
        assert q["hdr"] == "unknown"

    def test_is_quality_upgrade_resolution(self, automation):
        """Higher resolution should be an upgrade."""
        current = {"resolution": "1080p", "hdr": "SDR"}
        best = MagicMock()
        best.resolution = "2160p"
        best.hdr = "SDR"
        assert automation._is_quality_upgrade(current, best) is True

    def test_is_quality_upgrade_same_res_no_upgrade(self, automation):
        """Same resolution and same HDR should not be an upgrade."""
        current = {"resolution": "1080p", "hdr": "SDR"}
        best = MagicMock()
        best.resolution = "1080p"
        best.hdr = "SDR"
        assert automation._is_quality_upgrade(current, best) is False

    def test_is_quality_upgrade_hdr(self, automation):
        """Same resolution but HDR should be an upgrade."""
        current = {"resolution": "2160p", "hdr": "SDR"}
        best = MagicMock()
        best.resolution = "2160p"
        best.hdr = "HDR10"
        assert automation._is_quality_upgrade(current, best) is True

    def test_is_quality_upgrade_lower_res_no_upgrade(self, automation):
        """Lower resolution should not be an upgrade."""
        current = {"resolution": "2160p", "hdr": "HDR10"}
        best = MagicMock()
        best.resolution = "1080p"
        best.hdr = "SDR"
        assert automation._is_quality_upgrade(current, best) is False


class TestStatePersistence:
    """State dir is injectable, consistent and resilient to corruption."""

    def test_state_dir_injection_resolves_file_consistent(self, tmp_path):
        auto = AutomationTasks(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            state_dir=tmp_path,
        )
        assert auto.state_dir == tmp_path
        assert auto.state_file == tmp_path / "seen_releases.json"

    def test_state_survives_restart_with_injected_dir(self, tmp_path):
        kwargs = (MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock())
        first = AutomationTasks(*kwargs, state_dir=tmp_path)
        first._seen_releases = {"123": {"t1", "t2"}}
        first._save_state()
        second = AutomationTasks(*kwargs, state_dir=tmp_path)
        assert second._seen_releases == {"123": {"t1", "t2"}}

    def test_corrupted_state_does_not_break_startup(self, tmp_path, caplog):
        (tmp_path / "seen_releases.json").write_text("{not-json")
        auto = AutomationTasks(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            state_dir=tmp_path,
        )
        assert auto._seen_releases == {}
        assert "corrupt" in caplog.text.lower() or "failed" in caplog.text.lower()

    def test_invalid_state_structure_ignored(self, tmp_path):
        (tmp_path / "seen_releases.json").write_text('["not", "a", "dict"]')
        auto = AutomationTasks(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            state_dir=tmp_path,
        )
        assert auto._seen_releases == {}

    def test_atomic_save_leaves_no_temp_files(self, tmp_path):
        auto = AutomationTasks(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            state_dir=tmp_path,
        )
        auto._seen_releases = {"123": {"t1"}}
        auto._save_state()
        assert json.loads((tmp_path / "seen_releases.json").read_text()) == {"123": ["t1"]}
        assert sorted(p.name for p in tmp_path.iterdir()) == ["seen_releases.json"]


class TestMediaStreamQuality:
    """Quality comes from Jellyfin MediaStreams, not release-name guessing."""

    def _stream_item(self, streams):
        item = _make_item(name="Movie (2024)")
        item.media_streams = streams
        return item

    def _video_stream(self, **overrides):
        stream = {
            "Type": "Video", "Width": 1920, "Height": 1080,
            "Codec": "h264", "VideoRange": "SDR", "VideoRangeType": "SDR",
        }
        stream.update(overrides)
        return stream

    def test_720p_to_1080p_from_streams(self, automation):
        item = self._stream_item([self._video_stream(Width=1280, Height=720)])
        quality = automation._infer_item_quality(item)
        assert quality["resolution"] == "720p"
        best = MagicMock(resolution="1080p", hdr="SDR")
        assert automation._is_quality_upgrade(quality, best) is True

    def test_1080p_to_2160p_from_streams(self, automation):
        item = self._stream_item([self._video_stream()])
        quality = automation._infer_item_quality(item)
        assert quality["resolution"] == "1080p"
        best = MagicMock(resolution="2160p", hdr="SDR")
        assert automation._is_quality_upgrade(quality, best) is True

    def test_sdr_to_hdr_from_streams(self, automation):
        stream = self._video_stream(
            VideoRange="HDR10", VideoRangeType="HDR10", ColorTransfer="smpte2084"
        )
        quality = automation._infer_item_quality(self._stream_item([stream]))
        assert quality["hdr"] == "HDR10"
        assert quality["resolution"] == "1080p"

    def test_dolby_vision_detection_from_streams(self, automation):
        stream = self._video_stream(
            VideoRangeType="DV", DolbyVision=True,
        )
        quality = automation._infer_item_quality(self._stream_item([stream]))
        assert "Dolby Vision" in quality["hdr"]

    def test_missing_metadata_is_unknown(self, automation):
        quality = automation._infer_item_quality(self._stream_item([]))
        assert quality["resolution"] == "unknown"
        assert quality["hdr"] == "unknown"

    def test_unknown_metadata_does_not_trigger_hdr_upgrade(self, automation):
        quality = {"resolution": "1080p", "hdr": "unknown"}
        best = MagicMock(resolution="1080p", hdr="HDR10")
        assert automation._is_quality_upgrade(quality, best) is False

    def test_unknown_resolution_no_false_upgrade(self, automation):
        quality = {"resolution": "unknown", "hdr": "unknown"}
        best = MagicMock(resolution="720p", hdr="SDR")
        assert automation._is_quality_upgrade(quality, best) is False

    def test_incorrect_filename_does_not_override_streams(self, automation):
        """A misleading release name must not override real MediaStreams."""
        item = _make_item(name="Movie.2024.2160p.HDR10")
        item.media_streams = [self._video_stream(Width=1280, Height=720)]
        quality = automation._infer_item_quality(item)
        assert quality["resolution"] == "720p"
        assert quality["hdr"] == "SDR"

    def test_filename_fallback_when_no_streams(self, automation):
        item = _make_item(name="Movie.2024.2160p.HDR10")
        item.media_streams = None
        quality = automation._infer_item_quality(item)
        assert quality["resolution"] == "2160p"
        assert quality["hdr"] == "HDR10"


class TestSeriesEpisodeQuality:
    """Series quality must come from episode MediaStreams, not the container."""

    def _prepare(self, automation, episodes, best=None):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        automation.jf.get_episodes = AsyncMock(return_value=episodes)
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        automation.search.get_best_release = MagicMock(
            return_value=best or self._make_best_torrent("2160p")
        )

    def _make_best_torrent(self, resolution, hdr="SDR", name="Series.Complete.Series.2160p"):
        t = _make_torrent(resolution=resolution, name=name)
        t.analysis.resolution = resolution
        t.analysis.hdr = hdr
        return t

    @staticmethod
    def _series_torrent(resolution="1080p", name="Series.Complete.Series.2160p"):
        """A search result with explicit complete-series coverage."""
        return _make_torrent(resolution=resolution, name=name)

    def _series(self, tmdb_id="77", name="Test Series"):
        item = MagicMock()
        item.tmdb_id = tmdb_id
        item.name = name
        item.type = "Series"
        item.path = "/series/Test.Series"
        # A series container may carry misleading metadata; it must be ignored.
        item.media_streams = [{
            "Type": "Video", "Width": 3840, "Height": 2160,
            "VideoRangeType": "HDR10",
        }]
        return item

    def _episode(self, width=1920, height=1080, range_type="SDR", has_streams=True):
        ep = {
            "Id": "ep-1", "Name": "Episode 1",
            "Type": "Episode",
        }
        if has_streams:
            ep["MediaStreams"] = [{
                "Type": "Video", "Width": width, "Height": height,
                "VideoRangeType": range_type,
            }]
        return ep

    async def test_series_uses_episode_streams(self, automation):
        series = self._series()
        automation.jf.get_library_items = AsyncMock(return_value=[series])
        automation.jf.get_episodes = AsyncMock(return_value=[
            self._episode(1920, 1080, "SDR")
        ])
        # A whole-series claim requires a release that actually covers the
        # series; an episode-only release must never qualify.
        automation.utp.search_by_tmdb = AsyncMock(return_value=[
            self._series_torrent(resolution="1080p")
        ])
        automation.search.get_best_release = MagicMock(
            return_value=self._make_best_torrent(
                resolution="2160p", name="Series.Complete.Series.2160p"
            )
        )
        result = await automation.check_library_quality()
        assert result.details["items_checked"] == 1
        assert result.details["potential_upgrades"] == 1
        assert result.details["upgrades"][0]["current_resolution"] == "1080p"

    async def test_series_different_episode_resolutions(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        automation.jf.get_episodes = AsyncMock(return_value=[
            self._episode(1920, 1080, "SDR"),
            self._episode(3840, 2160, "HDR10"),
        ])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        automation.search.get_best_release = MagicMock(
            return_value=self._make_best_torrent(resolution="2160p")
        )
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0  # one episode already exceeds best

    async def test_series_hdr_at_episode_level(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        automation.jf.get_episodes = AsyncMock(return_value=[
            self._episode(1920, 1080, "HDR10")
        ])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        best = self._make_best_torrent(resolution="1080p")
        best.analysis.hdr = "HDR10"
        automation.search.get_best_release = MagicMock(return_value=best)
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0  # same HDR, no upgrade

    async def test_missing_episode_streams_no_false_upgrade(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        automation.jf.get_episodes = AsyncMock(return_value=[self._episode(has_streams=False)])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        automation.search.get_best_release = MagicMock(
            return_value=self._make_best_torrent(resolution="2160p")
        )
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0

    async def test_missing_episodes_reports_limitation(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        automation.jf.get_episodes = AsyncMock(return_value=[])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        automation.search.get_best_release = MagicMock(
            return_value=self._make_best_torrent("2160p")
        )
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert result.details["episodes_unavailable"] == 1

    async def test_episode_api_failure_is_partial_failure(self, automation):
        series = self._series()
        automation.jf.get_library_items = AsyncMock(return_value=[series, self._series("88")])
        automation.jf.get_episodes = AsyncMock(side_effect=[
            Exception("Jellyfin down"), [self._episode()],
        ])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        automation.search.get_best_release = MagicMock(
            return_value=self._make_best_torrent("2160p")
        )
        result = await automation.check_library_quality()
        assert result.success is False
        assert result.details["errors"] >= 1
        assert result.details["partial_failure"] is True

    async def test_pagination_requests_all_episodes(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        # get_episodes handles pagination internally; automation sees all episodes.
        automation.jf.get_episodes = AsyncMock(return_value=[
            self._episode(1920, 1080), self._episode(3840, 2160),
        ])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[self._series_torrent()]
        )
        automation.search.get_best_release = MagicMock(
            return_value=self._make_best_torrent("2160p")
        )
        result = await automation.check_library_quality()
        assert result.details["episodes_checked"] == 2


class TestExecutionStatus:
    """Task results must distinguish success, partial and total failure."""

    @staticmethod
    def _movie_items(count):
        return [_make_item(tmdb_id=str(i), name=f"Movie {i}") for i in range(count)]

    async def test_all_items_successful(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=self._movie_items(2))
        automation.utp.search_by_tmdb = AsyncMock(return_value=[_make_torrent()])
        result = await automation.detect_new_releases()
        assert result.details["execution_status"] == "success"
        assert result.success is True
        assert result.error is None

    async def test_one_item_fails_others_succeed(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=self._movie_items(2))
        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[Exception("API error"), [_make_torrent()]]
        )
        result = await automation.detect_new_releases()
        assert result.details["execution_status"] == "partial_failure"
        assert result.details["partial_failure"] is True
        assert result.success is False
        assert result.error is not None

    async def test_all_items_fail_is_total_failure(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=self._movie_items(2))
        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[Exception("API error"), Exception("API error")]
        )
        result = await automation.detect_new_releases()
        assert result.details["execution_status"] == "total_failure"
        assert result.details["partial_failure"] is False
        assert result.success is False
        assert "all 2" in result.error

    async def test_empty_library_is_success(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[])
        result = await automation.detect_new_releases()
        assert result.details["execution_status"] == "success"
        assert result.success is True
        assert result.error is None

    async def test_outer_library_exception_is_total_failure(self, automation):
        automation.jf.get_library_items = AsyncMock(
            side_effect=Exception("Connection refused")
        )
        result = await automation.detect_new_releases()
        assert result.details["execution_status"] == "total_failure"
        assert result.success is False
        assert "Connection refused" in result.error

    async def test_quality_check_all_items_fail(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=self._movie_items(2))
        automation.utp.search_by_tmdb = AsyncMock(
            side_effect=[Exception("Jellyfin API error"), Exception("Jellyfin API error")]
        )
        result = await automation.check_library_quality()
        assert result.details["execution_status"] == "total_failure"
        assert result.details["errors"] == 2
        assert result.success is False
        assert result.error is not None

    async def test_quality_check_outer_exception_has_description(self, automation):
        automation.jf.get_library_items = AsyncMock(
            side_effect=Exception("Connection refused")
        )
        result = await automation.check_library_quality()
        assert result.details["execution_status"] == "total_failure"
        assert "Connection refused" in result.error

    async def test_quality_check_empty_library_is_success(self, automation):
        automation.jf.get_library_items = AsyncMock(return_value=[])
        result = await automation.check_library_quality()
        assert result.details["execution_status"] == "success"
        assert result.success is True


class TestSeriesCoverage:
    """Release coverage must be established before a series-wide claim."""

    @staticmethod
    def _prepare(automation, episodes, release_name):
        series = MagicMock()
        series.tmdb_id = "77"
        series.name = "Test Series"
        series.type = "Series"
        series.path = "/series/Test.Series"
        series.media_streams = []
        automation.jf.get_library_items = AsyncMock(return_value=[series])
        automation.jf.get_episodes = AsyncMock(return_value=episodes)
        automation.utp.search_by_tmdb = AsyncMock(return_value=[_make_torrent(name=release_name)])
        best = _make_torrent(name=release_name)
        best.analysis.resolution = "2160p"
        best.analysis.hdr = "SDR"
        automation.search.get_best_release = MagicMock(return_value=best)

    @staticmethod
    def _episode(width=1920, height=1080, hdr="SDR", streams=True):
        ep = {"Id": "ep", "Name": "Ep", "Type": "Episode"}
        if streams:
            ep["MediaStreams"] = [{
                "Type": "Video", "Width": width, "Height": height,
                "VideoRangeType": hdr,
            }]
        return ep

    async def test_all_episodes_have_valid_metadata(self, automation):
        self._prepare(automation, [self._episode(), self._episode()],
                      "Series.Complete.Series.2160p")
        result = await automation.check_library_quality()
        assert result.details["episodes_checked"] == 2
        assert result.details["episodes_with_metadata"] == 2
        assert result.details["potential_upgrades"] == 1

    async def test_one_episode_missing_mediastreams(self, automation):
        self._prepare(automation, [self._episode(), self._episode(streams=False)],
                      "Series.Complete.Series.2160p")
        result = await automation.check_library_quality()
        assert result.details["episodes_checked"] == 2
        assert result.details["episodes_with_metadata"] == 1
        assert result.details["potential_upgrades"] == 0
        assert any("1 of 2 episodes" in x for x in result.details["limitations"])

    async def test_one_episode_unknown_hdr(self, automation):
        self._prepare(automation, [self._episode(), self._episode(hdr="")],
                      "Series.Complete.Series.2160p")
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert result.details["episodes_with_metadata"] == 1

    async def test_multiple_resolutions_no_unsupported_claim(self, automation):
        self._prepare(automation, [self._episode(), self._episode(3840, 2160, "HDR10")],
                      "Series.Complete.Series.2160p")
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert result.details["episodes_with_metadata"] == 2

    async def test_individual_episode_release_not_series_upgrade(self, automation):
        self._prepare(automation, [self._episode()],
                      "Series.S01E03.2160p")
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert any("no confirmed complete-series release" in x
                   for x in result.details["limitations"])

    async def test_season_release_not_series_upgrade(self, automation):
        self._prepare(automation, [self._episode()], "Series.S02.2160p")
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert any("no confirmed complete-series release" in x
                   for x in result.details["limitations"])

    async def test_unknown_coverage_reports_limitation(self, automation):
        self._prepare(automation, [self._episode()], "Release.2024.2160p")
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert any("no confirmed complete-series release" in x
                   for x in result.details["limitations"])

    async def test_empty_episode_list_reports_limitation(self, automation):
        self._prepare(automation, [], "Series.Complete.Series.2160p")
        result = await automation.check_library_quality()
        assert result.details["potential_upgrades"] == 0
        assert result.details["episodes_unavailable"] == 1

    async def test_jellyfin_api_failure_reports_error(self, automation):
        self._prepare(automation, [self._episode()], "Series.Complete.Series.2160p")
        automation.jf.get_episodes = AsyncMock(side_effect=Exception("Jellyfin down"))
        result = await automation.check_library_quality()
        assert result.details["errors"] == 1
        assert result.details["execution_status"] == "total_failure"
        assert result.error is not None


class TestReleaseCoverageClassification:
    """Coverage categories must be established from explicit markers only."""

    @staticmethod
    def _coverage(name):
        from automation import AutomationTasks
        return AutomationTasks._release_coverage(_make_torrent(name=name))

    def test_complete_series_recognized(self):
        assert self._coverage("Show.Complete.Series.2160p") == "series"

    def test_full_series_recognized(self):
        assert self._coverage("Show.Full.Series.1080p") == "series"

    def test_s_season_range_is_season_range(self):
        assert self._coverage("Show.S01-S03.2160p") == "season_range"

    def test_seasons_word_range_is_season_range(self):
        assert self._coverage("Show.Seasons.1-3.2160p") == "season_range"

    def test_episode_marker_is_episode(self):
        assert self._coverage("Show.S01E03.2160p") == "episode"

    def test_single_season_is_season(self):
        assert self._coverage("Show.S02.2160p") == "season"

    def test_ambiguous_name_is_unknown(self):
        assert self._coverage("Release.2024.2160p") == "unknown"

    def test_episode_marker_does_not_imply_complete_series(self):
        # An episode tag must never be promoted to series coverage without
        # an unambiguous complete-series marker.
        assert self._coverage("Show.S01E03.2160p") == "episode"
        assert self._coverage("Show.Episode.3.2160p") == "episode"
        assert self._coverage("Show.1x03.2160p") == "episode"

    def test_season_range_with_complete_marker_is_series(self):
        assert self._coverage("Show.S01-S03.Complete.Series.1080p") == "series"

    def test_complete_alone_is_not_a_series_marker(self):
        # "Complete" without "Series"/"Full Series" must not upgrade a
        # season range to whole-series coverage.
        assert self._coverage("Show.Complete.S01-S03.2160p") == "season_range"
        assert self._coverage("Show.Complete.2160p") == "unknown"

    def test_valid_complete_series_separators(self):
        # Spaces, dots, underscores and hyphens are all legitimate separators.
        assert self._coverage("Show Complete Series 2160p") == "series"
        assert self._coverage("Show.Complete.Series.2160p") == "series"
        assert self._coverage("Show_Complete_Series_2160p") == "series"
        assert self._coverage("Show-Complete-Series-2160p") == "series"

    def test_valid_full_series_separators(self):
        assert self._coverage("Show Full Series 1080p") == "series"
        assert self._coverage("Show.Full.Series.1080p") == "series"
        assert self._coverage("Show_Full_Series_1080p") == "series"
        assert self._coverage("Show-Full-Series-1080p") == "series"

    def test_series_before_marker_also_recognized(self):
        assert self._coverage("Show.Series.Complete.2160p") == "series"
        assert self._coverage("Show.Series_Full.2160p") == "series"

    def test_unrelated_words_between_markers_are_ambiguous(self):
        # Arbitrary words or long character runs between the markers must
        # never establish complete-series coverage.
        assert self._coverage("Show.Complete Ultimate Edition Series.2160p") == "unknown"
        assert self._coverage("Show.Complete.2024.BluRay.Series.2160p") == "unknown"
        assert self._coverage("Show.Complete.Extras.Collection.Series.2160p") == "unknown"

    def test_abbreviated_ser_marker_is_not_complete_series(self):
        # Only the full word "Series" establishes series-wide coverage;
        # the abbreviated "Ser" must fall through to the conservative rules.
        assert self._coverage("Show.Complete.Ser.2160p") == "unknown"
        assert self._coverage("Show.Ser.Complete.2160p") == "unknown"
        assert self._coverage("Show.Full.Ser.1080p") == "unknown"
        assert self._coverage("Show.Ser.Full.1080p") == "unknown"

    def test_full_series_word_and_both_orders_remain_recognized(self):
        # The full word "Series" is still accepted in both marker orders and
        # across every supported separator, including underscores.
        assert self._coverage("Show.Complete.Series.2160p") == "series"
        assert self._coverage("Show.Series.Complete.2160p") == "series"
        assert self._coverage("Show_Full_Series_1080p") == "series"
        assert self._coverage("Show-Series-Full-1080p") == "series"

    def test_marker_precedence_over_season_and_episode(self):
        assert self._coverage("Show.S01-S03.Complete.Series.2160p") == "series"
        assert self._coverage("Show.S01E03.Full.Series.2160p") == "series"


class TestSeriesCandidateSelection:
    """Only complete-series releases may enter whole-series best selection."""

    @staticmethod
    def _series(name="Show"):
        item = MagicMock()
        item.tmdb_id = "77"
        item.name = name
        item.type = "Series"
        item.path = "/series/Show"
        item.media_streams = []
        return item

    @staticmethod
    def _torrent(name, resolution="1080p", quality_score=70, seeders=1):
        t = _make_torrent(name=name, resolution=resolution, seeders=seeders)
        t.analysis.quality_score = quality_score
        t.analysis.resolution = resolution
        t.analysis.hdr = "SDR"
        return t

    def _prepare(self, automation, torrents):
        automation.jf.get_library_items = AsyncMock(return_value=[self._series()])
        automation.jf.get_episodes = AsyncMock(return_value=[{
            "Id": "ep", "Name": "Ep", "Type": "Episode",
            "MediaStreams": [{
                "Type": "Video", "Width": 1920, "Height": 1080,
                "VideoRangeType": "SDR",
            }],
        }])
        automation.utp.search_by_tmdb = AsyncMock(return_value=torrents)
        # Record exactly what the automation layer passes to the selector.
        automation.search.get_best_release = MagicMock(
            side_effect=lambda candidates: candidates[0] if candidates else None
        )
        return automation.search.get_best_release

    async def test_episode_does_not_override_complete_series(self, automation):
        episode = self._torrent("Show.S01E03.2160p", "2160p", quality_score=100)
        series = self._torrent("Show.Complete.Series.2160p", "2160p", quality_score=70)
        selector = self._prepare(automation, [episode, series])
        result = await automation.check_library_quality()
        assert selector.call_args.args[0] == [series]
        assert result.details["potential_upgrades"] == 1
        assert result.details["upgrades"][0]["best_available"] == series.name

    async def test_season_pack_not_selected_as_series_upgrade(self, automation):
        season = self._torrent("Show.S01.2160p", "2160p", quality_score=100)
        season_range = self._torrent("Show.S01-S03.2160p", "2160p", quality_score=95)
        selector = self._prepare(automation, [season, season_range])
        result = await automation.check_library_quality()
        assert selector.call_count == 0
        assert result.details["potential_upgrades"] == 0
        assert any("no confirmed complete-series release" in x
                   for x in result.details["limitations"])

    async def test_best_eligible_release_wins_over_ineligible(self, automation):
        episode = self._torrent("Show.S01E03.2160p", "2160p", quality_score=100, seeders=999)
        lower = self._torrent("Show.Complete.Series.720p", "720p", quality_score=50)
        higher = self._torrent("Show.Complete.Series.1080p", "1080p", quality_score=80)
        selector = self._prepare(automation, [episode, lower, higher])
        await automation.check_library_quality()
        # Both eligible candidates are passed; the real selector picks the
        # higher-scoring one. No ineligible release reaches it.
        assert selector.call_args.args[0] == [lower, higher]

    async def test_no_complete_series_candidate_reports_no_upgrade(self, automation):
        selector = self._prepare(automation, [self._torrent("Show.S01E03.2160p", "2160p")])
        result = await automation.check_library_quality()
        assert selector.call_count == 0
        assert result.details["potential_upgrades"] == 0
        assert result.details["execution_status"] == "success"
        assert result.success is True
        assert any("no confirmed complete-series release" in x
                   for x in result.details["limitations"])

    async def test_movie_upgrade_path_unchanged(self, automation):
        movie = _make_item(tmdb_id="9", name="Test Movie", item_type="Movie")
        movie.media_streams = [{
            "Type": "Video", "Width": 1920, "Height": 1080,
            "VideoRangeType": "SDR",
        }]
        automation.jf.get_library_items = AsyncMock(return_value=[movie])
        best = self._torrent("Movie.2160p", "2160p", quality_score=90)
        automation.utp.search_by_tmdb = AsyncMock(return_value=[best])
        selector = MagicMock(return_value=best)
        automation.search.get_best_release = selector
        result = await automation.check_library_quality()
        assert selector.call_args.args[0] == [best]
        assert result.details["potential_upgrades"] == 1


class TestRealSeriesSelectionPipeline:
    """Exercise the actual get_best_release() through the automation path."""

    @staticmethod
    def _torrent(id, name, resolution, quality_score, seeders=10):
        """Build a realistic Torrent like the application's API client does."""
        t = make_torrent(
            id=id, name=name, resolution=resolution, seeders=seeders,
            freeleech="0", size=4_000_000_000,
        )
        t.analysis.quality_score = quality_score
        t.analysis.resolution = resolution
        return t

    async def test_real_selector_ignores_high_scoring_episode(self, automation):
        from torrent_search import TorrentSearch

        episode = self._torrent(
            "ep1", "Show.S01E03.2160p", "2160p", quality_score=100, seeders=999,
        )
        lower = self._torrent(
            "s1", "Show.Complete.Series.1080p", "1080p", quality_score=70,
        )
        higher = self._torrent(
            "s2", "Show.Complete.Series.2160p", "2160p", quality_score=90,
        )

        series = MagicMock()
        series.tmdb_id = "77"
        series.name = "Show"
        series.type = "Series"
        series.path = "/series/Show"
        series.media_streams = []
        automation.jf.get_library_items = AsyncMock(return_value=[series])
        automation.jf.get_episodes = AsyncMock(return_value=[{
            "Id": "ep", "Name": "Ep", "Type": "Episode",
            "MediaStreams": [{
                "Type": "Video", "Width": 1920, "Height": 1080,
                "VideoRangeType": "SDR",
            }],
        }])
        automation.utp.search_by_tmdb = AsyncMock(
            return_value=[episode, lower, higher]
        )
        # Real selector, not a mocked return value. Spy on the call to
        # confirm the ineligible episode is excluded before selection.
        automation.search = TorrentSearch(automation.utp)
        real_selector = automation.search.get_best_release
        spy = MagicMock(side_effect=real_selector)
        automation.search.get_best_release = spy

        result = await automation.check_library_quality()

        assert spy.call_count == 1
        passed = spy.call_args.args[0]
        assert episode not in passed
        assert set(passed) == {lower, higher}

        assert result.details["potential_upgrades"] == 1
        chosen = result.details["upgrades"][0]
        assert chosen["best_available"] == higher.name
        assert chosen["quality_score"] == 90
        assert chosen["resolution"] == "2160p"
        # The ineligible episode must not appear anywhere in the result.
        assert all(u["best_available"] != episode.name
                   for u in result.details["upgrades"])
