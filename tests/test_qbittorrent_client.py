"""Tests for qbittorrent_client.py — auth, add torrents, failures."""
import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock, patch
from qbittorrent_client import QBittorrentClient, QBittorrentTorrent


class TestQBittorrentAuth:
    @pytest.fixture
    def client(self):
        return QBittorrentClient("http://qb:8082", "admin", "pass")

    async def test_login_success(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.cookies = MagicMock()
        mock_resp.cookies.get = MagicMock(return_value="sid123")
        with patch.object(client._client, "post", new=AsyncMock(return_value=mock_resp)):
            result = await client._login()
        assert result is True
        assert client._sid == "sid123"

    async def test_login_failure(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 403
        mock_resp.cookies = MagicMock()
        mock_resp.cookies.get = MagicMock(return_value=None)
        with patch.object(client._client, "post", new=AsyncMock(return_value=mock_resp)):
            result = await client._login()
        assert result is False
        assert client._sid is None

    async def test_login_connection_error(self, client):
        with patch.object(
            client._client, "post",
            new=AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            result = await client._login()
        assert result is False

    async def test_request_relogin_on_403(self, client):
        """403 should trigger re-login and retry."""
        client._sid = "old_sid"

        first_resp = MagicMock()
        first_resp.status_code = 403

        login_resp = MagicMock()
        login_resp.status_code = 200
        login_resp.cookies = MagicMock()
        login_resp.cookies.get = MagicMock(return_value="new_sid")

        retry_resp = MagicMock()
        retry_resp.status_code = 200
        retry_resp.text = "Ok"
        retry_resp.json.return_value = []

        with patch.object(
            client._client, "request",
            new=AsyncMock(side_effect=[first_resp, retry_resp]),
        ):
            with patch.object(
                client._client, "post",
                new=AsyncMock(return_value=login_resp),
            ):
                resp = await client._request("GET", "/api/v2/torrents/info")

        assert resp.status_code == 200
        assert client._sid == "new_sid"


class TestQBittorrentOperations:
    @pytest.fixture
    def client(self):
        c = QBittorrentClient("http://qb:8082", "admin", "pass")
        c._sid = "sid"
        return c

    async def test_get_version(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "v4.6.0"
        with patch.object(client._client, "request", new=AsyncMock(return_value=mock_resp)):
            version = await client.get_version()
        assert version == "v4.6.0"

    async def test_get_version_unavailable(self, client):
        with patch.object(
            client._client, "request",
            new=AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            version = await client.get_version()
        assert version is None

    async def test_get_torrents(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [
            {"hash": "abc", "name": "Movie", "state": "downloading",
             "progress": 0.5, "size": 1000, "dlspeed": 500, "upspeed": 100,
             "eta": 60, "save_path": "/data", "category": "utp"},
        ]
        mock_resp.raise_for_status = MagicMock()
        with patch.object(client._client, "request", new=AsyncMock(return_value=mock_resp)):
            torrents = await client.get_torrents()
        assert len(torrents) == 1
        assert torrents[0].hash == "abc"
        assert torrents[0].progress == 0.5

    async def test_add_torrent_url(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "Ok."
        with patch.object(client._client, "request", new=AsyncMock(return_value=mock_resp)):
            result = await client.add_torrent_from_url("http://example.com/t.torrent")
        assert result is True

    async def test_add_torrent_failure(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.text = "Bad request"
        with patch.object(client._client, "request", new=AsyncMock(return_value=mock_resp)):
            result = await client.add_torrent_from_url("http://example.com/t.torrent")
        assert result is False

    async def test_add_torrent_no_input(self, client):
        result = await client.add_torrent()
        assert result is False

    async def test_is_available(self, client):
        with patch.object(client, "get_version", new=AsyncMock(return_value="v4.6.0")):
            assert await client.is_available() is True
        with patch.object(client, "get_version", new=AsyncMock(return_value=None)):
            assert await client.is_available() is False

    def test_stats(self, client):
        s = client.stats()
        assert s["enabled"] is True
        assert s["url"] == "http://qb:8082"
        assert s["authenticated"] is True


class TestQBittorrentTorrentParsing:
    def test_from_api(self):
        t = QBittorrentTorrent.from_api({
            "hash": "abc123",
            "name": "Test",
            "state": "paused",
            "progress": 1.0,
            "size": 2000,
            "downloaded": 2000,
            "uploaded": 100,
            "ratio": 0.05,
            "dlspeed": 0,
            "upspeed": 0,
            "eta": 0,
            "save_path": "/data/Movies",
            "category": "utp-bridge",
            "added_on": 1700000000,
            "completion_on": 1700001000,
        })
        assert t.hash == "abc123"
        assert t.progress == 1.0
        assert t.completion_on == 1700001000
