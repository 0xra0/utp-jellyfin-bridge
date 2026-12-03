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
    original_attempts = server._login_attempts.copy()

    # Set a known admin key
    server.ADMIN_API_KEY = "test-secret-key"
    server.ADMIN_PASSWORD = ""
    server._sessions.clear()
    server._login_attempts.clear()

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
    server.ADMIN_PASSWORD = original_admin_pass
    server._sessions.clear()
    server._sessions.update(original_sessions)
    server._login_attempts.clear()
    server._login_attempts.update(original_attempts)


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
        # Session-authenticated state changes require an explicit same-origin
        # Origin header, including logout.
        resp = client.post("/api/auth/logout", headers={"Origin": "http://testserver"})
        assert resp.status_code == 200
        # Session should be destroyed
        assert session_cookie not in server._sessions

    def test_session_expiration(self, app_client):
        """Expired sessions should be rejected."""
        client, server = app_client
        # Create an expired session
        expired_token = "expired-token"
        server._sessions[expired_token] = time.time() - 1  # Expired 1 second ago
        # Set the cookie on the client instance (per-request cookies are
        # deprecated in Starlette). Delete it again to keep tests isolated.
        client.cookies.set("utp_admin_session", expired_token)
        try:
            resp = client.get("/api/stats")
        finally:
            client.cookies.delete("utp_admin_session")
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

    def test_loopback_without_key_rejected_by_default(self):
        """Implicit loopback access must be disabled by default (fail secure)."""
        import server
        original_key = server.ADMIN_API_KEY
        original_pass = server.ADMIN_PASSWORD
        original_dev = server.DEV_ALLOW_LOOPBACK
        server.ADMIN_API_KEY = ""
        server.ADMIN_PASSWORD = ""
        server.DEV_ALLOW_LOOPBACK = False
        server._sessions.clear()

        try:
            client = TestClient(server.app, raise_server_exceptions=False)
            with patch.object(server, "_is_loopback", return_value=True):
                resp = client.get("/api/stats")
            assert resp.status_code == 401
        finally:
            server.ADMIN_API_KEY = original_key
            server.ADMIN_PASSWORD = original_pass
            server.DEV_ALLOW_LOOPBACK = original_dev

    def test_explicit_dev_loopback_allowed(self):
        """Opt-in dev mode still allows local access when no credentials exist."""
        import server
        original_key = server.ADMIN_API_KEY
        original_pass = server.ADMIN_PASSWORD
        original_dev = server.DEV_ALLOW_LOOPBACK
        server.ADMIN_API_KEY = ""
        server.ADMIN_PASSWORD = ""
        server.DEV_ALLOW_LOOPBACK = True
        server._sessions.clear()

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
            with patch.object(server, "_is_loopback", return_value=True):
                resp = client.get("/api/stats")
            assert resp.status_code == 200
        finally:
            server.ADMIN_API_KEY = original_key
            server.ADMIN_PASSWORD = original_pass
            server.DEV_ALLOW_LOOPBACK = original_dev


class TestReverseProxyAndSensitiveEndpoints:
    """Forwarded headers must never create an authentication bypass."""

    @pytest.mark.parametrize("path", [
        "/api/user",
        "/api/integrations/radarr/movies",
        "/api/integrations/sonarr/series",
        "/api/integrations/prowlarr/search?query=test",
        "/api/integrations/seerr/requests",
        "/api/integrations/bazarr/missing",
        "/api/qbittorrent/torrents",
        "/api/stats",
        "/api/tasks",
        "/admin",
    ])
    def test_sensitive_endpoints_require_auth(self, app_client, path):
        client, _ = app_client
        resp = client.get(path)
        assert resp.status_code == 401, path

    def test_forwarded_for_does_not_bypass_auth(self, app_client):
        """A local reverse proxy must not make remote users appear trusted."""
        client, server = app_client
        original_key = server.ADMIN_API_KEY
        server.ADMIN_API_KEY = ""
        try:
            # Simulate the proxy's connection coming from loopback, but the
            # real client sending spoofed forwarded headers.
            with patch.object(server, "_is_loopback", return_value=True):
                resp = client.get(
                    "/api/stats",
                    headers={
                        "X-Forwarded-For": "127.0.0.1",
                        "X-Real-IP": "127.0.0.1",
                        "X-Forwarded-Proto": "https",
                    },
                )
            assert resp.status_code == 401
        finally:
            server.ADMIN_API_KEY = original_key

    def test_forwarded_proto_not_used_for_cookie_secure_without_trusted_proxy(self, app_client):
        """Arbitrary X-Forwarded-Proto must not toggle Secure on cookies."""
        client, server = app_client
        original_key = server.ADMIN_API_KEY
        try:
            resp = client.post(
                "/api/auth/login",
                json={"password": "test-secret-key"},
                headers={"X-Forwarded-Proto": "https"},
            )
            assert resp.status_code == 200
            assert "Secure" not in resp.headers.get("set-cookie", "")
        finally:
            server.ADMIN_API_KEY = original_key

    def test_trusted_proxy_proto_enables_secure_cookie(self, app_client):
        """Explicitly configured trusted proxies may supply forwarded proto."""
        client, server = app_client
        original_proxies = server.TRUSTED_PROXY_HOSTS
        server.TRUSTED_PROXY_HOSTS = {"testclient"}
        try:
            resp = client.post(
                "/api/auth/login",
                json={"password": "test-secret-key"},
                headers={"X-Forwarded-Proto": "https"},
            )
            assert resp.status_code == 200
            assert "Secure" in resp.headers.get("set-cookie", "")
        finally:
            server.TRUSTED_PROXY_HOSTS = original_proxies


class TestLoginHardening:
    """Credentials in query strings, rate limits and CSRF."""

    def test_password_in_query_string_rejected(self, app_client):
        client, _ = app_client
        resp = client.post("/api/auth/login?password=test-secret-key")
        assert resp.status_code == 401

    def test_api_key_in_query_string_rejected(self, app_client):
        client, _ = app_client
        resp = client.post("/api/auth/login?api_key=test-secret-key")
        assert resp.status_code == 401

    def test_login_without_body_is_not_server_error(self, app_client):
        """A body-less login must be a clean 401, never a 500."""
        client, _ = app_client
        resp = client.post("/api/auth/login")
        assert resp.status_code == 401

    def test_login_rate_limit(self, app_client):
        client, server = app_client
        original_limit = server.LOGIN_RATE_LIMIT
        server.LOGIN_RATE_LIMIT = 3
        try:
            for _ in range(3):
                assert client.post(
                    "/api/auth/login", json={"password": "wrong"}
                ).status_code == 401
            locked = client.post(
                "/api/auth/login", json={"password": "test-secret-key"}
            )
            assert locked.status_code == 429
        finally:
            server.LOGIN_RATE_LIMIT = original_limit

    def test_cross_origin_session_post_rejected(self, app_client):
        client, _ = app_client
        login = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert login.status_code == 200
        resp = client.post(
            "/api/cache/clear",
            headers={"Origin": "https://evil.example"},
        )
        assert resp.status_code == 403

    def test_same_origin_session_post_allowed(self, app_client):
        client, _ = app_client
        login = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert login.status_code == 200
        resp = client.post(
            "/api/cache/clear",
            headers={"Origin": "http://testserver"},
        )
        assert resp.status_code == 200


class TestCSRFOriginRequired:
    """Session state changes must have a valid same-origin Origin header."""

    @pytest.fixture
    def session_client(self, app_client):
        client, server = app_client
        login = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert login.status_code == 200
        return client, server

    @pytest.mark.parametrize("origin", [None, "null", "not-a-url", "https://evil.example"])
    def test_invalid_or_missing_origin_rejected(self, session_client, origin):
        client, _ = session_client
        headers = {"Origin": origin} if origin is not None else {}
        resp = client.post("/api/cache/clear", headers=headers)
        assert resp.status_code == 403, origin

    def test_correct_origin_allowed(self, session_client):
        client, _ = session_client
        resp = client.post("/api/cache/clear", headers={"Origin": "http://testserver"})
        assert resp.status_code == 200

    def test_api_key_without_origin_allowed(self, app_client):
        client, _ = app_client
        resp = client.post(
            "/api/cache/clear", headers={"X-API-Key": "test-secret-key"}
        )
        assert resp.status_code == 200

    def test_trusted_proxy_effective_origin_allowed(self, session_client):
        client, server = session_client
        original = server.TRUSTED_PROXY_HOSTS
        server.TRUSTED_PROXY_HOSTS = {"testclient"}
        try:
            resp = client.post(
                "/api/cache/clear",
                headers={"Origin": "https://bridge.example", "X-Forwarded-Proto": "https",
                         "X-Forwarded-Host": "bridge.example"},
            )
            assert resp.status_code == 200
        finally:
            server.TRUSTED_PROXY_HOSTS = original


class TestPlaceholderCredentials:
    """Known placeholder secrets must never authenticate."""

    def test_placeholder_api_key_rejected(self, app_client):
        client, server = app_client
        original = server.ADMIN_API_KEY
        server.ADMIN_API_KEY = "change-me-to-a-strong-random-string"
        try:
            assert client.get(
                "/api/stats", headers={"X-API-Key": "change-me-to-a-strong-random-string"}
            ).status_code == 401
        finally:
            server.ADMIN_API_KEY = original

    def test_placeholder_password_rejected(self, app_client):
        client, server = app_client
        original = server.ADMIN_PASSWORD
        server.ADMIN_PASSWORD = "admin"
        try:
            assert client.post(
                "/api/auth/login", json={"password": "admin"}
            ).status_code == 401
        finally:
            server.ADMIN_PASSWORD = original


class TestPublicReadAccess:
    """Read endpoints require auth unless PUBLIC_READ_ACCESS=true."""

    @pytest.fixture
    def read_client(self, app_client):
        client, server = app_client
        original = server.PUBLIC_READ_ACCESS
        server.PUBLIC_READ_ACCESS = False
        server.utp.search_by_tmdb = AsyncMock(return_value=[])
        server.utp.search = AsyncMock(return_value=[])
        server.utp.get_latest = AsyncMock(return_value=[])
        server.utp.get_torrent = AsyncMock(return_value=None)
        server.jf.get_library_items = AsyncMock(return_value=[])
        server.jf.get_item = AsyncMock(return_value=None)
        original_search_engine = server.search_engine
        server.search_engine = MagicMock()
        server.search_engine.search = AsyncMock(return_value=[])
        server.search_engine.get_available_filters = MagicMock(return_value={})
        server.search_engine.get_best_release = MagicMock(return_value=None)
        server.search_engine.build_comparison = MagicMock(return_value=[])
        server.search_engine.detect_duplicates = MagicMock(return_value=[])
        try:
            yield client, server
        finally:
            server.PUBLIC_READ_ACCESS = original
            server.search_engine = original_search_engine

    @pytest.mark.parametrize("path", [
        "/", "/search/abc", "/torrent/1", "/compare/1", "/api/search/1",
        "/api/search?name=x", "/api/advanced-search?name=x", "/api/compare/1",
        "/api/best/1", "/api/torrent/1", "/api/latest",
    ])
    def test_reads_protected_by_default(self, read_client, path):
        client, _ = read_client
        assert client.get(path).status_code == 401, path

    @pytest.mark.parametrize("path", [
        "/", "/api/search/1", "/api/advanced-search?name=x", "/api/latest",
    ])
    def test_reads_public_when_enabled(self, read_client, path):
        client, server = read_client
        server.PUBLIC_READ_ACCESS = True
        assert client.get(path).status_code == 200, path

    def test_health_and_login_always_public(self, app_client):
        client, _ = app_client
        assert client.get("/health").status_code == 200
        assert client.get("/login").status_code == 200


class TestLogoutCSRF:
    """Session logout must enforce the same Origin check as other writes."""

    @pytest.fixture
    def session_client(self, app_client):
        client, server = app_client
        login = client.post("/api/auth/login", json={"password": "test-secret-key"})
        assert login.status_code == 200
        return client, server

    def test_valid_same_origin_logout(self, session_client):
        client, server = session_client
        token = next(iter(server._sessions))
        resp = client.post("/api/auth/logout", headers={"Origin": "http://testserver"})
        assert resp.status_code == 200
        assert token not in server._sessions
        assert "utp_admin_session" in resp.headers.get("set-cookie", "")

    @pytest.mark.parametrize("origin", [None, "null", "not-a-url", "https://evil.example"])
    def test_invalid_origin_rejected(self, session_client, origin):
        client, server = session_client
        token = next(iter(server._sessions))
        headers = {"Origin": origin} if origin is not None else {}
        resp = client.post("/api/auth/logout", headers=headers)
        assert resp.status_code == 403, origin
        assert token in server._sessions  # session must not be destroyed

    def test_expired_session_logout_is_idempotent(self, app_client):
        client, server = app_client
        client.cookies.set("utp_admin_session", "expired-token")
        server._sessions["expired-token"] = time.time() - 1
        try:
            resp = client.post("/api/auth/logout")
        finally:
            client.cookies.delete("utp_admin_session")
        assert resp.status_code == 200
        assert "expired-token" not in server._sessions

    def test_repeated_logout_is_idempotent(self, session_client):
        client, _ = session_client
        headers = {"Origin": "http://testserver"}
        assert client.post("/api/auth/logout", headers=headers).status_code == 200
        assert client.post("/api/auth/logout", headers=headers).status_code == 200

    def test_api_key_logout_without_origin_allowed(self, app_client):
        """API-key clients are not session-authenticated and stay unaffected."""
        client, _ = app_client
        resp = client.post(
            "/api/auth/logout", headers={"X-API-Key": "test-secret-key"}
        )
        assert resp.status_code == 200
