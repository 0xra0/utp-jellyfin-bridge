"""Tests for server.py — authentication, authorization, security."""
import pytest
import time
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient


@pytest.fixture
def app_client():
    """Create a test client with mocked dependencies."""
    # We need to set up the app with mocked globals
    import server

    # Save original state
    original_admin_key = server.ADMIN_API_KEY
    original_admin_pass = server.ADMIN_PASSWORD
    original_sessions = server._sessions.copy()

    # Set a known admin key
    server.ADMIN_API_KEY = "test-secret-key"
    server.ADMIN_PASSWORD = ""
    server._sessions.clear()

    # Mock the globals that lifespan would set
    server.utp = MagicMock()
    server.utp.stats = MagicMock(return_value={"request_count": 0, "error_count": 0, "last_request_at": None})
    server.jf = MagicMock()
    server.jf.stats = MagicMock(return_value={"request_count": 0, "error_count": 0, "authenticated": True})
    server.cache = MagicMock()
    server.cache.stats = MagicMock(return_value={"total_entries": 0, "active": 0, "expired": 0, "max_entries": 1000})
    server.cache.clear = AsyncMock()
    server.qb = MagicMock()
    server.qb.stats = MagicMock(return_value={"enabled": True, "url": "http://qb:8082", "authenticated": False})
    server.qb.get_version = AsyncMock(return_value="v4.6.0")
    server.integrations = MagicMock()
    server.integrations.status_summary = MagicMock(return_value={})
    server.integrations.check_all = AsyncMock(return_value=[])
    server.scheduler = MagicMock()
    server.scheduler.list_tasks = MagicMock(return_value=[])
    server.scheduler.get_history = MagicMock(return_value=[])
    server.scheduler.run_now = AsyncMock(return_value=None)
    server.scheduler.get_task = MagicMock(return_value=None)
    server.scheduler.toggle_task = AsyncMock(return_value=True)

    client = TestClient(server.app, raise_server_exceptions=False)

    yield client, server

    # Restore
    server.ADMIN_API_KEY = original_admin_key
    server.ADMIN_API_KEY = original_admin_pass
    server._sessions.clear()
    server._sessions.update(original_sessions)


class TestAuthentication:
    """Test the authentication mechanism for admin endpoints."""

    def test_health_endpoint_no_auth_required(self, app_client):
        """Health endpoint should be accessible without authentication."""
        client, _ = app_client
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_stats_requires_auth(self, app_client):
        """Stats endpoint should require authentication."""
        client, _ = app_client
        resp = client.get("/api/stats")
        assert resp.status_code == 401

    def test_stats_with_api_key(self, app_client):
        """Stats endpoint should accept valid API key."""
        client, _ = app_client
        resp = client.get("/api/stats", headers={"X-API-Key": "test-secret-key"})
        assert resp.status_code == 200

    def test_stats_with_invalid_api_key(self, app_client):
        """Stats endpoint should reject invalid API key."""
        client, _ = app_client
        resp = client.get("/api/stats", headers={"X-API-Key": "wrong-key"})
        assert resp.status_code == 401

    def test_stats_with_empty_api_key(self, app_client):
        """Stats endpoint should reject empty API key."""
        client, _ = app_client
        resp = client.get("/api/stats", headers={"X-API-Key": ""})
        assert resp.status_code == 401

    def test_tasks_requires_auth(self, app_client):
        """Tasks endpoint should require authentication."""
        client, _ = app_client
        resp = client.get("/api/tasks")
        assert resp.status_code == 401

    def test_tasks_history_requires_auth(self, app_client):
        """Task history endpoint should require authentication."""
        client, _ = app_client
        resp = client.get("/api/tasks/history")
        assert resp.status_code == 401

    def test_qbittorrent_status_requires_auth(self, app_client):
        """qBittorrent status should require authentication."""
        client, _ = app_client
        resp = client.get("/api/qbittorrent/status")
        assert resp.status_code == 401

    def test_integrations_requires_auth(self, app_client):
        """Integrations endpoint should require authentication."""
        client, _ = app_client
        resp = client.get("/api/integrations")
        assert resp.status_code == 401


class TestMutationEndpoints:
    """Test that all mutation endpoints require authentication."""

    def test_cache_clear_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/cache/clear")
        assert resp.status_code == 401

    def test_cache_clear_with_api_key(self, app_client):
        client, _ = app_client
        resp = client.post("/api/cache/clear", headers={"X-API-Key": "test-secret-key"})
        assert resp.status_code == 200

    def test_task_run_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/tasks/refresh_library/run")
        assert resp.status_code == 401

    def test_task_toggle_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/tasks/refresh_library/toggle?enabled=true")
        assert resp.status_code == 401

    def test_qbittorrent_download_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/qbittorrent/download?torrent_id=123")
        assert resp.status_code == 401

    def test_notify_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/notify?title=test&message=test")
        assert resp.status_code == 401

    def test_radarr_add_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/integrations/radarr/add?tmdb_id=123")
        assert resp.status_code == 401

    def test_sonarr_add_requires_auth(self, app_client):
        client, _ = app_client
        resp = client.post("/api/integrations/sonarr/add?tvdb_id=123")
        assert resp.status_code == 401


class TestSessionAuth:
    """Test session-based authentication for the web admin panel."""

    def test_login_with_api_key(self, app_client):
        """Login should work with ADMIN_API_KEY as credential."""
        client, server = app_client
        resp = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        # Session cookie should be set
        cookies = resp.headers.get("set-cookie", "")
        assert "utp_admin_session" in cookies
        assert "HttpOnly" in cookies
        assert "SameSite=strict" in cookies

    def test_login_with_wrong_password(self, app_client):
        client, _ = app_client
        resp = client.post("/api/auth/login", json={"password": "wrong"})
        assert resp.status_code == 401

    def test_login_with_empty_password(self, app_client):
        client, _ = app_client
        resp = client.post("/api/auth/login", json={"password": ""})
        assert resp.status_code == 401

    def test_logout_destroys_session(self, app_client):
        """Logout should destroy the session and clear the cookie."""
        client, server = app_client
        # Login
        resp = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert resp.status_code == 200
        session_cookie = resp.cookies.get("utp_admin_session")
        assert session_cookie is not None
        # Verify session exists
        assert session_cookie in server._sessions
        # Logout
        resp = client.post("/api/auth/logout")
        assert resp.status_code == 200
        # Session should be destroyed
        assert session_cookie not in server._sessions

    def test_session_expiration(self, app_client):
        """Expired sessions should be rejected."""
        client, server = app_client
        # Create an expired session
        expired_token = "expired-token"
        server._sessions[expired_token] = time.time() - 1  # Expired 1 second ago
        # Try to access a protected endpoint
        resp = client.get("/api/stats", cookies={"utp_admin_session": expired_token})
        assert resp.status_code == 401
        # Expired session should be cleaned up
        assert expired_token not in server._sessions

    def test_session_cookie_is_httponly(self, app_client):
        """Session cookie must be HttpOnly to prevent JS access."""
        client, _ = app_client
        resp = client.post("/api/auth/login", json={"password": "test-secret-key"})
        cookie_header = resp.headers.get("set-cookie", "")
        assert "HttpOnly" in cookie_header

    def test_session_cookie_samesite_strict(self, app_client):
        """Session cookie must have SameSite=Strict for CSRF protection."""
        client, _ = app_client
        resp = client.post("/api/auth/login", json={"password": "test-secret-key"})
        cookie_header = resp.headers.get("set-cookie", "")
        assert "SameSite=strict" in cookie_header

    def test_auth_status_unauthenticated(self, app_client):
        """Auth status should report unauthenticated without credentials."""
        client, _ = app_client
        resp = client.get("/api/auth/status")
        assert resp.status_code == 200
        assert resp.json()["authenticated"] is False

    def test_auth_status_with_api_key(self, app_client):
        """Auth status should report authenticated with valid API key."""
        client, _ = app_client
        resp = client.get(
            "/api/auth/status",
            headers={"X-API-Key": "test-secret-key"},
        )
        assert resp.status_code == 200
        assert resp.json()["authenticated"] is True
        assert resp.json()["method"] == "api_key"

    def test_auth_status_with_session(self, app_client):
        """Auth status should report authenticated with valid session."""
        client, _ = app_client
        # Login first
        resp = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert resp.status_code == 200
        # Check auth status with session cookie
        resp = client.get("/api/auth/status")
        assert resp.status_code == 200
        assert resp.json()["authenticated"] is True
        assert resp.json()["method"] == "session"

    def test_stats_accessible_with_session(self, app_client):
        """Protected endpoints should accept session cookies."""
        client, _ = app_client
        # Login
        resp = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert resp.status_code == 200
        # Access protected endpoint with session cookie
        resp = client.get("/api/stats")
        assert resp.status_code == 200


class TestFailSecure:
    """Test that authentication fails securely."""

    def test_no_key_remote_request_rejected(self):
        """Without ADMIN_API_KEY, remote requests should be rejected."""
        import server
        original_key = server.ADMIN_API_KEY
        original_pass = server.ADMIN_PASSWORD
        server.ADMIN_API_KEY = ""
        server.ADMIN_PASSWORD = ""
        server._sessions.clear()

        try:
            client = TestClient(server.app, raise_server_exceptions=False)
            # Simulate remote request (non-loopback)
            with patch.object(server, "_is_loopback", return_value=False):
                resp = client.get("/api/stats")
            assert resp.status_code == 401
        finally:
            server.ADMIN_API_KEY = original_key
            server.ADMIN_PASSWORD = original_pass

    def test_loopback_allowed_without_key(self):
        """Without ADMIN_API_KEY, loopback requests should be allowed."""
        import server
        original_key = server.ADMIN_API_KEY
        original_pass = server.ADMIN_PASSWORD
        server.ADMIN_API_KEY = ""
        server.ADMIN_PASSWORD = ""
        server._sessions.clear()

        # Mock globals
        server.utp = MagicMock()
        server.utp.stats = MagicMock(return_value={"request_count": 0, "error_count": 0, "last_request_at": None})
        server.jf = MagicMock()
        server.jf.stats = MagicMock(return_value={"request_count": 0, "error_count": 0, "authenticated": True})
        server.cache = MagicMock()
        server.cache.stats = MagicMock(return_value={"total_entries": 0, "active": 0, "expired": 0, "max_entries": 1000})
        server.qb = MagicMock()
        server.qb.stats = MagicMock(return_value={"enabled": True, "url": "http://qb:8082", "authenticated": False})
        server.integrations = MagicMock()
        server.integrations.status_summary = MagicMock(return_value={})

        try:
            client = TestClient(server.app, raise_server_exceptions=False)
            # TestClient uses "testclient" as host, so patch _is_loopback
            with patch.object(server, "_is_loopback", return_value=True):
                resp = client.get("/api/stats")
            assert resp.status_code == 200
        finally:
            server.ADMIN_API_KEY = original_key
            server.ADMIN_PASSWORD = original_pass
