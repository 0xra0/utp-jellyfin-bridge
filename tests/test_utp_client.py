"""Tests for utp_client.py — API failures, retries, caching, parsing."""
import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock, patch
from utp_client import UtpClient, Torrent, _human_size


def _make_api_item(
    id="1", name="Movie.2024.1080p.BluRay", size=1000000000,
    seeders=10, freeleech="0%",
):
    return {
        "id": id,
        "attributes": {
            "id": id,
            "name": name,
            "category": "Movie",
            "type": "BluRay",
            "resolution": "1080p",
            "size": size,
            "seeders": seeders,
            "leechers": 2,
            "times_completed": 5,
            "freeleech": freeleech,
            "internal": False,
            "personal_release": False,
            "uploader": "user",
            "created_at": "2024-01-01T00:00:00",
            "download_link": "http://example.com/download/1",
            "details_link": "http://example.com/details/1",
            "tmdb_id": 123,
            "release_year": "2024",
            "meta": {"poster": "https://image.tmdb.org/t/p/w92/abc.jpg"},
        },
    }


class TestTorrentParsing:
    def test_from_api_basic(self):
        item = _make_api_item()
        t = Torrent.from_api(item)
        assert t.id == "1"
        assert t.name == "Movie.2024.1080p.BluRay"
        assert t.size == 1000000000
        assert t.seeders == 10
        assert t.tmdb_id == 123

    def test_from_api_missing_fields(self):
        """Torrent should handle missing/empty fields gracefully."""
        t = Torrent.from_api({"id": "1", "attributes": {}})
        assert t.id == "1"
        assert t.size == 0
        assert t.seeders == 0
        assert t.freeleech == "0%"

    def test_is_freeleech(self):
        t = Torrent.from_api(_make_api_item(freeleech="100%"))
        assert t.is_freeleech is True
        t2 = Torrent.from_api(_make_api_item(freeleech="0%"))
        assert t2.is_freeleech is False

    def test_analysis_lazy(self):
        """Analysis should be parsed lazily and cached."""
        t = Torrent.from_api(_make_api_item(name="Movie.2024.2160p.BluRay.HEVC"))
        a1 = t.analysis
        a2 = t.analysis
        assert a1 is a2  # Same object — lazy cached
        assert a1.resolution == "2160p"

    def test_to_dict(self):
        t = Torrent.from_api(_make_api_item())
        d = t.to_dict()
        assert d["id"] == "1"
        assert d["name"] == "Movie.2024.1080p.BluRay"
        assert "download_link" in d
        assert "seeders" in d


class TestHumanSize:
    def test_bytes(self):
        assert _human_size(500) == "500.0 B"

    def test_kib(self):
        assert _human_size(1024) == "1.0 KiB"

    def test_mib(self):
        assert _human_size(1048576) == "1.0 MiB"

    def test_gib(self):
        assert _human_size(1073741824) == "1.0 GiB"

    def test_zero(self):
        assert _human_size(0) == "0.0 B"


class TestUtpClientFailures:
    @pytest.fixture
    def client(self):
        return UtpClient("test-token", "https://utp.to", max_retries=2)

    async def test_search_by_tmdb_success(self, client):
        """Successful search returns Torrent list."""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"data": [_make_api_item()]}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(client._client, "get", new=AsyncMock(return_value=mock_resp)):
            result = await client.search_by_tmdb(123, "movie")
        assert len(result) == 1
        assert result[0].id == "1"

    async def test_search_404_raises(self, client):
        """Non-retryable HTTP errors should raise immediately."""
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found", request=MagicMock(), response=mock_resp
        )
        with patch.object(client._client, "get", new=AsyncMock(return_value=mock_resp)):
            with pytest.raises(httpx.HTTPStatusError):
                await client.search_by_tmdb(999, "movie")

    async def test_search_500_retries(self, client):
        """500 errors should trigger retries."""
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Server Error", request=MagicMock(), response=mock_resp
        )
        with patch.object(client._client, "get", new=AsyncMock(return_value=mock_resp)):
            with patch("asyncio.sleep", new=AsyncMock()):
                with pytest.raises(httpx.HTTPStatusError):
                    await client.search_by_tmdb(123, "movie")
        # Should have retried (max_retries=2)
        assert client.error_count >= 2

    async def test_request_error_retries(self, client):
        """Network errors should trigger retries."""
        with patch.object(
            client._client, "get",
            new=AsyncMock(side_effect=httpx.ConnectError("Connection refused")),
        ):
            with patch("asyncio.sleep", new=AsyncMock()):
                with pytest.raises(httpx.ConnectError):
                    await client.search_by_tmdb(123, "movie")
        assert client.error_count >= 2

    async def test_get_torrent_404_returns_none(self, client):
        """404 on single torrent should return None, not raise."""
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found", request=MagicMock(), response=mock_resp
        )
        with patch.object(client._client, "get", new=AsyncMock(return_value=mock_resp)):
            result = await client.get_torrent(999)
        assert result is None

    async def test_stats_tracking(self, client):
        """Stats should track request count and last_request_at."""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"data": []}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(client._client, "get", new=AsyncMock(return_value=mock_resp)):
            await client.search_by_tmdb(123, "movie")
        assert client.request_count == 1
        assert client.last_request_at is not None

    async def test_caching(self, client):
        """Results should be cached and returned on second call."""
        cache = MagicMock()
        cache.get = MagicMock(return_value=None)
        cache.set = MagicMock()
        client.cache = cache

        mock_resp = MagicMock()
        mock_resp.json.return_value = {"data": [_make_api_item()]}
        mock_resp.raise_for_status = MagicMock()

        with patch.object(client._client, "get", new=AsyncMock(return_value=mock_resp)):
            await client.search_by_tmdb(123, "movie")
            # Second call should use cache
            cache.get = MagicMock(return_value=[Torrent.from_api(_make_api_item())])
            await client.search_by_tmdb(123, "movie")

        # Only one HTTP request should have been made
        assert client.request_count == 1
