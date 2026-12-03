"""Tests for automation.py — release detection, state persistence."""
import pytest
import json
from unittest.mock import AsyncMock, MagicMock, patch
from automation import AutomationTasks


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
        assert result.success is True  # Partial failure still reports success
        assert result.details["errors"] == 1
        assert result.details["partial_failure"] is True
        assert result.error is not None  # Error message present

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
        item = _make_item(name="Test Movie")
        q = automation._infer_item_quality(item)
        assert q["resolution"] is None
        assert q["hdr"] == "SDR"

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
