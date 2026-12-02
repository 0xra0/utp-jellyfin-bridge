"""Tests for integration_manager.py — optional integrations, failures."""
import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock, patch
from integration_manager import (
    IntegrationManager,
    RadarrIntegration,
    SonarrIntegration,
    NtfyIntegration,
    ServiceStatus,
)


class TestBaseIntegration:
    def test_disabled_when_no_config(self):
        r = RadarrIntegration(None, None)
        assert r.enabled is False
        assert r._client is None

    def test_enabled_with_config(self):
        r = RadarrIntegration("http://radarr:7878", "apikey123")
        assert r.enabled is True
        assert r._client is not None

    async def test_disabled_returns_none(self):
        r = RadarrIntegration(None, None)
        assert await r.get_movies() == []
        assert await r.check_status() == ServiceStatus(
            name="Radarr", available=False
        )

    async def test_api_error_returns_none(self):
        r = RadarrIntegration("http://radarr:7878", "key")
        with patch.object(
            r._client, "get",
            new=AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            result = await r._get("/api/v3/movie")
        assert result is None

    async def test_check_status_success(self):
        r = RadarrIntegration("http://radarr:7878", "key")
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"version": "5.0.0"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(r._client, "get", new=AsyncMock(return_value=mock_resp)):
            status = await r.check_status()
        assert status.available is True
        assert status.version == "5.0.0"


class TestRadarrIntegration:
    async def test_add_movie(self):
        r = RadarrIntegration("http://radarr:7878", "key")
        lookup_resp = MagicMock()
        lookup_resp.json.return_value = [{"title": "Movie", "tmdbId": 123}]
        lookup_resp.raise_for_status = MagicMock()

        add_resp = MagicMock()
        add_resp.json.return_value = {"id": 1, "title": "Movie"}
        add_resp.raise_for_status = MagicMock()
        add_resp.text = '{"id": 1}'

        with patch.object(
            r._client, "get", new=AsyncMock(return_value=lookup_resp)
        ):
            with patch.object(
                r._client, "post", new=AsyncMock(return_value=add_resp)
            ):
                result = await r.add_movie(123)
        assert result is not None

    async def test_add_movie_lookup_empty(self):
        r = RadarrIntegration("http://radarr:7878", "key")
        lookup_resp = MagicMock()
        lookup_resp.json.return_value = []
        lookup_resp.raise_for_status = MagicMock()
        with patch.object(r._client, "get", new=AsyncMock(return_value=lookup_resp)):
            result = await r.add_movie(123)
        assert result is None


class TestSonarrIntegration:
    async def test_add_series(self):
        s = SonarrIntegration("http://sonarr:8989", "key")
        lookup_resp = MagicMock()
        lookup_resp.json.return_value = [{"title": "Show", "tvdbId": 456}]
        lookup_resp.raise_for_status = MagicMock()

        add_resp = MagicMock()
        add_resp.json.return_value = {"id": 1}
        add_resp.raise_for_status = MagicMock()
        add_resp.text = '{"id": 1}'

        with patch.object(s._client, "get", new=AsyncMock(return_value=lookup_resp)):
            with patch.object(s._client, "post", new=AsyncMock(return_value=add_resp)):
                result = await s.add_series(456)
        assert result is not None


class TestNtfyIntegration:
    def test_disabled(self):
        n = NtfyIntegration(None, None)
        assert n.enabled is False

    def test_enabled(self):
        n = NtfyIntegration("https://ntfy.sh", "mytopic", "token123")
        assert n.enabled is True

    async def test_send_disabled(self):
        n = NtfyIntegration(None, None)
        assert await n.send("title", "msg") is False

    async def test_send_success(self):
        n = NtfyIntegration("https://ntfy.sh", "topic", "tok")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        with patch.object(n._client, "post", new=AsyncMock(return_value=mock_resp)):
            result = await n.send("Test", "Message", priority="high")
        assert result is True

    async def test_send_failure(self):
        n = NtfyIntegration("https://ntfy.sh", "topic")
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        with patch.object(n._client, "post", new=AsyncMock(return_value=mock_resp)):
            result = await n.send("Test", "Message")
        assert result is False

    async def test_send_connection_error(self):
        n = NtfyIntegration("https://ntfy.sh", "topic")
        with patch.object(
            n._client, "post",
            new=AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            result = await n.send("Test", "Message")
        assert result is False


class TestIntegrationManager:
    def test_all_disabled_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            m = IntegrationManager()
        assert m.radarr.enabled is False
        assert m.sonarr.enabled is False
        assert m.prowlarr.enabled is False
        assert m.seerr.enabled is False
        assert m.bazarr.enabled is False
        assert m.ntfy.enabled is False

    def test_status_summary(self):
        with patch.dict("os.environ", {}, clear=True):
            m = IntegrationManager()
        summary = m.status_summary()
        assert "Radarr" in summary
        assert summary["Radarr"]["enabled"] is False

    async def test_check_all(self):
        with patch.dict("os.environ", {}, clear=True):
            m = IntegrationManager()
        statuses = await m.check_all()
        assert len(statuses) == 6
        for s in statuses:
            assert s.available is False
