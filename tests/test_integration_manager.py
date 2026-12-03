"""Tests for integration_manager.py — optional integrations, failures."""
import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock, patch
from integration_manager import (
    IntegrationManager,
    RadarrIntegration,
    SonarrIntegration,
    ProwlarrIntegration,
    SeerrIntegration,
    BazarrIntegration,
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


class TestSeerrIntegration:
    async def test_check_status_success(self):
        """Seerr should use /api/v1/status endpoint."""
        s = SeerrIntegration("http://seerr:5055", "key")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"version": "1.9.0"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(s._client, "get", new=AsyncMock(return_value=mock_resp)):
            status = await s.check_status()
        assert status.available is True
        assert status.version == "1.9.0"

    async def test_check_status_unauthorized(self):
        """Seerr should report unauthorized separately from unavailable."""
        s = SeerrIntegration("http://seerr:5055", "bad-key")
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        with patch.object(s._client, "get", new=AsyncMock(return_value=mock_resp)):
            status = await s.check_status()
        assert status.available is False
        assert "Unauthorized" in (status.error or "")

    async def test_check_status_timeout(self):
        """Seerr should handle timeouts gracefully."""
        s = SeerrIntegration("http://seerr:5055", "key")
        with patch.object(
            s._client, "get",
            new=AsyncMock(side_effect=httpx.ReadTimeout("timeout")),
        ):
            status = await s.check_status()
        assert status.available is False
        assert "Timeout" in (status.error or "")

    async def test_disabled_reports_unavailable(self):
        """Disabled Seerr should not be reported as healthy."""
        s = SeerrIntegration(None, None)
        status = await s.check_status()
        assert status.available is False


class TestBazarrIntegration:
    async def test_check_status_success(self):
        """Bazarr should use /api/system/status endpoint."""
        b = BazarrIntegration("http://bazarr:6767", "key")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": {"bazarr_version": "1.4.3"}}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(b._client, "get", new=AsyncMock(return_value=mock_resp)):
            status = await b.check_status()
        assert status.available is True
        assert status.version == "1.4.3"

    async def test_check_status_unauthorized(self):
        b = BazarrIntegration("http://bazarr:6767", "bad-key")
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        with patch.object(b._client, "get", new=AsyncMock(return_value=mock_resp)):
            status = await b.check_status()
        assert status.available is False
        assert "Unauthorized" in (status.error or "")

    async def test_disabled_reports_unavailable(self):
        b = BazarrIntegration(None, None)
        status = await b.check_status()
        assert status.available is False


class TestNtfyCheckStatus:
    async def test_check_status_available(self):
        """ntfy should actually check reachability, not just report True."""
        n = NtfyIntegration("https://ntfy.sh", "mytopic", None)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        with patch.object(n._client, "get", new=AsyncMock(return_value=mock_resp)):
            status = await n.check_status()
        assert status.available is True

    async def test_check_status_unavailable(self):
        """ntfy should report unavailable when server is unreachable."""
        n = NtfyIntegration("https://ntfy.sh", "mytopic", None)
        with patch.object(
            n._client, "get",
            new=AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            status = await n.check_status()
        assert status.available is False
        assert "Cannot reach" in (status.error or "")

    async def test_check_status_timeout(self):
        n = NtfyIntegration("https://ntfy.sh", "mytopic", None)
        with patch.object(
            n._client, "get",
            new=AsyncMock(side_effect=httpx.ReadTimeout("timeout")),
        ):
            status = await n.check_status()
        assert status.available is False
        assert "Timeout" in (status.error or "")

    async def test_disabled_reports_unavailable(self):
        n = NtfyIntegration(None, None)
        status = await n.check_status()
        assert status.available is False


class TestProwlarrIntegration:
    async def test_check_status_uses_v1_endpoint(self):
        """Prowlarr exposes /api/v1/system/status, not the v3 *arr path."""
        p = ProwlarrIntegration("http://prowlarr:9696", "key")
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"version": "1.10.0"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(p._client, "get", new=AsyncMock(return_value=mock_resp)) as get:
            status = await p.check_status()
        assert get.await_args.args[0] == "/api/v1/system/status"
        assert status.available is True
        assert status.version == "1.10.0"

    async def test_check_status_unauthorized(self):
        p = ProwlarrIntegration("http://prowlarr:9696", "key")
        resp = MagicMock(status_code=401)
        with patch.object(p._client, "get", new=AsyncMock(return_value=resp)):
            status = await p.check_status()
        assert status.available is False
        assert "Unauthorized" in status.error

    async def test_check_status_timeout(self):
        p = ProwlarrIntegration("http://prowlarr:9696", "key")
        with patch.object(
            p._client, "get", new=AsyncMock(side_effect=httpx.TimeoutException("slow"))
        ):
            status = await p.check_status()
        assert status.available is False
        assert status.error is not None

    async def test_check_status_invalid_json(self):
        p = ProwlarrIntegration("http://prowlarr:9696", "key")
        resp = MagicMock(status_code=200)
        resp.json.side_effect = ValueError("not json")
        resp.raise_for_status = MagicMock()
        with patch.object(p._client, "get", new=AsyncMock(return_value=resp)):
            status = await p.check_status()
        assert status.available is False

    async def test_disabled_reports_unavailable(self):
        p = ProwlarrIntegration(None, None)
        status = await p.check_status()
        assert status.available is False


class TestDisabledVsUnhealthy:
    """Ensure disabled integrations are never reported as healthy."""

    async def test_all_disabled_not_healthy(self):
        with patch.dict("os.environ", {}, clear=True):
            m = IntegrationManager()
        statuses = await m.check_all()
        for s in statuses:
            assert s.available is False
            assert s.error is None or s.error != ""  # No false "healthy" state

    async def test_enabled_but_unreachable(self):
        """Enabled integrations that can't connect should report unavailable."""
        with patch.dict("os.environ", {
            "RADARR_URL": "http://radarr:7878",
            "RADARR_API_KEY": "key",
        }):
            m = IntegrationManager()
        with patch.object(
            m.radarr._client, "get",
            new=AsyncMock(side_effect=httpx.ConnectError("refused")),
        ):
            status = await m.radarr.check_status()
        assert status.available is False
        assert status.error is not None
