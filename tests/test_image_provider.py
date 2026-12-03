"""Tests for image_provider.py — SSRF protection, image extraction."""
import asyncio
import pytest
import socket
import ssl
import httpcore
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, MagicMock, patch
from image_provider import (
    ImageProvider,
    TorrentImage,
    upgrade_tmdb_poster,
    extract_description_images,
    get_torrent_images,
)


@pytest.fixture
def provider():
    with patch.dict("os.environ", {}, clear=False):
        instance = ImageProvider()
    yield instance


class TestSSRFProtection:
    def test_allowed_tmdb_host(self, provider):
        assert provider._is_url_allowed(
            "https://image.tmdb.org/t/p/w500/abc.jpg"
        ) is True

    def test_allowed_utp_host(self, provider):
        assert provider._is_url_allowed("https://img.utp.pm/image.png") is True

    def test_blocked_localhost(self, provider):
        assert provider._is_url_allowed("http://127.0.0.1:8096/secret") is False

    def test_blocked_internal_network(self, provider):
        assert provider._is_url_allowed("http://10.0.0.1/admin") is False
        assert provider._is_url_allowed("http://192.168.1.1/router") is False
        assert provider._is_url_allowed("http://172.16.0.1/internal") is False

    def test_blocked_metadata_endpoint(self, provider):
        assert provider._is_url_allowed(
            "http://169.254.169.254/latest/meta-data/"
        ) is False

    def test_blocked_random_host(self, provider):
        assert provider._is_url_allowed("https://evil.com/steal") is False

    def test_blocked_non_http(self, provider):
        assert provider._is_url_allowed("file:///etc/passwd") is False
        assert provider._is_url_allowed("ftp://example.com/file") is False
        assert provider._is_url_allowed("gopher://example.com/") is False

    def test_blocked_malformed_url(self, provider):
        assert provider._is_url_allowed("not a url") is False
        assert provider._is_url_allowed("") is False
        assert provider._is_url_allowed("http://") is False

    def test_blocked_ipv6_loopback(self, provider):
        assert provider._is_url_allowed("http://[::1]:8096/secret") is False

    def test_blocked_ipv6_link_local(self, provider):
        assert provider._is_url_allowed("http://[fe80::1]/image") is False

    def test_blocked_ipv6_private(self, provider):
        assert provider._is_url_allowed("http://[fc00::1]/image") is False

    def test_blocked_ip_literal_private(self, provider):
        """Even if a private IP were in the allowlist, it should be blocked."""
        with patch.dict("os.environ", {"IMAGE_PROXY_ALLOWED_HOSTS": "10.0.0.1"}):
            p = ImageProvider()
            assert p._is_url_allowed("http://10.0.0.1/admin") is False

    async def test_fetch_blocked_url_returns_none(self, provider):
        result = await provider.fetch_image("http://127.0.0.1:8096/secret")
        assert result is None

    async def test_fetch_allowed_url(self, provider):
        async def fake_request(url, pinned_ip):
            return 200, {"content-type": "image/jpeg"}, b"fake-image-data"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=["8.8.8.8"])):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is not None
        data, ct = result
        assert data == b"fake-image-data"
        assert ct == "image/jpeg"

    async def test_fetch_rejects_non_image_content_type(self, provider):
        async def fake_request(url, pinned_ip):
            return 200, {"content-type": "text/html"}, b"<html>secret</html>"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=["8.8.8.8"])):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is None

    async def test_fetch_rejects_oversized_response(self, provider):
        """Responses exceeding the max size limit should be rejected."""
        async def fake_request(url, pinned_ip):
            return 200, {
                "content-type": "image/jpeg",
                "content-length": str(ImageProvider._MAX_RESPONSE_SIZE + 1),
            }, b"x" * (ImageProvider._MAX_RESPONSE_SIZE + 1)

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=["8.8.8.8"])):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/big.jpg"
            )
        assert result is None

    async def test_fetch_rejects_redirect_to_unauthorized(self, provider):
        """Redirects to unallowed hosts should be blocked."""
        async def fake_request(url, pinned_ip):
            return 302, {"location": "http://evil.com/image.jpg"}, b""

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=["8.8.8.8"])):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is None

    async def test_fetch_follows_allowed_redirect(self, provider):
        """Redirects to allowed hosts should be followed."""
        responses = [
            (302, {"location": "https://img.utp.pm/redirected.png"}, b""),
            (200, {"content-type": "image/png"}, b"image-data"),
        ]

        async def fake_request(url, pinned_ip):
            return responses.pop(0)

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=["8.8.8.8"])):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is not None
        assert result[1] == "image/png"

    async def test_fetch_rejects_too_many_redirects(self, provider):
        """More than 5 redirects should be rejected."""
        async def fake_request(url, pinned_ip):
            return 302, {"location": "https://image.tmdb.org/loop.jpg"}, b""

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=["8.8.8.8"])):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is None

    async def test_dns_resolution_blocks_private_ip(self, provider):
        """If DNS resolves to a private IP, no pinned IPs are returned."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("127.0.0.1", 0))
        ]):
            result = await provider._resolve_and_validate_host("image.tmdb.org")
        assert result == []

    async def test_dns_resolution_blocks_link_local(self, provider):
        """If DNS resolves to a link-local IP (metadata), block it."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("169.254.169.254", 0))
        ]):
            result = await provider._resolve_and_validate_host("image.tmdb.org")
        assert result == []

    async def test_dns_resolution_allows_public_ip(self, provider):
        """Public IPs should pass DNS validation and be pinned."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("104.18.32.7", 0))
        ]):
            result = await provider._resolve_and_validate_host("image.tmdb.org")
        assert result == ["104.18.32.7"]

    async def test_dns_resolution_failure_blocks(self, provider):
        """DNS resolution failure should block the request."""
        with patch("socket.getaddrinfo", side_effect=socket.gaierror("DNS failed")):
            result = await provider._resolve_and_validate_host("nonexistent.host")
        assert result == []

    def test_custom_allowed_hosts(self):
        with patch.dict("os.environ", {"IMAGE_PROXY_ALLOWED_HOSTS": "custom.host,another.host"}):
            p = ImageProvider()
            assert p._is_url_allowed("https://custom.host/img.png") is True
            assert p._is_url_allowed("https://another.host/img.png") is True
            assert p._is_url_allowed("https://image.tmdb.org/t/p/w500/x.jpg") is True

    def test_redirect_validation(self, provider):
        """Redirect targets must pass the same URL validation."""
        assert provider._is_redirect_allowed("https://image.tmdb.org/t/p/original/x.jpg") is True
        assert provider._is_redirect_allowed("http://127.0.0.1/secret") is False
        assert provider._is_redirect_allowed("https://evil.com/image") is False

    def test_follow_redirects_disabled(self, provider):
        """The HTTP client must have follow_redirects disabled."""
        assert provider._client.follow_redirects is False


class TestPinnedConnection:
    """The connection must use the validated IP, not a fresh DNS lookup."""

    async def test_resolve_returns_pinned_ips(self, provider):
        """Resolution returns the exact IPs that will be connected to."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("104.18.32.7", 443)),
        ]):
            ips = await provider._resolve_and_validate_host("image.tmdb.org")
        assert ips == ["104.18.32.7"]

    async def test_multiple_dns_records_all_checked(self, provider):
        """Any unsafe record in a DNS answer blocks the whole request."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("104.18.32.7", 443)),
            (socket.AF_INET, None, None, None, ("127.0.0.1", 443)),
        ]):
            result = await provider.fetch_image(
                "https://image.tmdb.org/poster.jpg"
            )
        assert result is None

    async def test_request_uses_pinned_ip(self, provider):
        """The pinned IP and original hostname must reach the request seam."""
        seen = {}

        async def fake_request(url, pinned_ip):
            seen["url"] = url
            seen["pinned_ip"] = pinned_ip
            return 200, {"content-type": "image/jpeg"}, b"img"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["93.184.216.34"]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/p.jpg")
        assert result is not None
        assert seen["pinned_ip"] == "93.184.216.34"
        assert seen["url"] == "https://image.tmdb.org/p.jpg"

    async def test_dns_rebinding_between_check_and_use_blocked(self, provider):
        """A changing DNS answer between resolve and request cannot redirect us."""
        answers = [
            ["93.184.216.34"],
            ["127.0.0.1"],  # attacker rebinds after validation
        ]
        requested = []

        async def fake_request(url, pinned_ip):
            requested.append(pinned_ip)
            return 200, {"content-type": "image/jpeg"}, b"img"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            side_effect=answers
        )):
            await provider.fetch_image("https://image.tmdb.org/p.jpg")
        assert requested == ["93.184.216.34"]

    async def test_redirect_uses_new_pinned_ip(self, provider):
        """Each redirect hop must be resolved and pinned independently."""
        redirect = (302, {"location": "https://img.utp.to/next.png"}, b"")
        seen = []

        async def fake_request(url, pinned_ip):
            seen.append((url, pinned_ip))
            if url.startswith("https://image.tmdb.org"):
                return redirect
            return 200, {"content-type": "image/png"}, b"png"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            side_effect=[["93.184.216.34"], ["8.8.8.8"]]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/p.jpg")
        assert result is not None
        assert seen[1][1] == "8.8.8.8"


class TestResponseLimits:
    """Streaming size/content validation before buffering."""

    async def test_malformed_content_length_does_not_crash(self, provider):
        async def fake_request(url, pinned_ip):
            return 200, {
                "content-type": "image/jpeg",
                "content-length": "not-a-number",
            }, b"img"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["8.8.8.8"]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/p.jpg")
        assert result is not None
        assert result[0] == b"img"

    async def test_stream_stops_at_size_limit(self, provider):
        chunks_read = []

        async def stream():
            for _ in range(20):
                chunks_read.append(1)
                yield b"x" * (1024 * 1024)

        async def fake_request(url, pinned_ip):
            return 200, {"content-type": "image/jpeg"}, stream()

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["8.8.8.8"]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/big.jpg")
        assert result is None
        assert len(chunks_read) <= 11  # stops shortly after the 10 MiB cap

    async def test_timeout_returns_none(self, provider):
        import httpx as _httpx

        async def fake_request(url, pinned_ip):
            raise _httpx.TimeoutException("timed out")

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["8.8.8.8"]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/slow.jpg")
        assert result is None

    async def test_cache_hit_avoids_request(self, provider):
        calls = []

        async def fake_request(url, pinned_ip):
            calls.append(url)
            return 200, {"content-type": "image/jpeg"}, b"img"

        provider._request = fake_request
        provider.cache = MagicMock()
        provider.cache.get = MagicMock(return_value=(b"cached", "image/jpeg"))
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["8.8.8.8"]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/p.jpg")
        assert result == (b"cached", "image/jpeg")
        assert calls == []

    async def test_cache_miss_stores_result(self, provider):
        provider.cache = MagicMock()
        provider.cache.get = MagicMock(return_value=None)

        async def fake_request(url, pinned_ip):
            return 200, {"content-type": "image/jpeg"}, b"img"

        provider._request = fake_request
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["8.8.8.8"]
        )):
            result = await provider.fetch_image("https://image.tmdb.org/p.jpg")
        assert result == (b"img", "image/jpeg")
        provider.cache.set.assert_called_once()


class TestTMDBPosterUpgrade:
    def test_upgrade_w92_to_original(self):
        url = "https://image.tmdb.org/t/p/w92/abc.jpg"
        result = upgrade_tmdb_poster(url, "original")
        assert "original" in result
        assert "w92" not in result

    def test_upgrade_w92_to_w500(self):
        url = "https://image.tmdb.org/t/p/w92/abc.jpg"
        result = upgrade_tmdb_poster(url, "w500")
        assert "w500" in result

    def test_non_tmdb_url_unchanged(self):
        url = "https://example.com/image.jpg"
        assert upgrade_tmdb_poster(url) == url

    def test_empty_url(self):
        assert upgrade_tmdb_poster("") == ""

    def test_already_original(self):
        url = "https://image.tmdb.org/t/p/original/abc.jpg"
        result = upgrade_tmdb_poster(url, "w500")
        assert "w500" in result


class TestDescriptionImageExtraction:
    def test_url_img_pair(self):
        desc = "[url=https://img.utp.pm/full.png][img]https://img.utp.pm/thumb.md.png[/img][/url]"
        images = extract_description_images(desc)
        assert len(images) == 1
        assert images[0].url == "https://img.utp.pm/thumb.md.png"
        assert images[0].full_url == "https://img.utp.pm/full.png"
        assert images[0].is_thumbnail is True

    def test_standalone_img(self):
        desc = "[img]https://img.utp.pm/poster.png[/img]"
        images = extract_description_images(desc)
        assert len(images) == 1
        assert images[0].url == "https://img.utp.pm/poster.png"
        assert images[0].type == "backdrop"  # First standalone = backdrop

    def test_multiple_images(self):
        desc = (
            "[url=https://img.utp.pm/full1.png][img]https://img.utp.pm/t1.md.png[/img][/url]"
            "[url=https://img.utp.pm/full2.png][img]https://img.utp.pm/t2.md.png[/img][/url]"
        )
        images = extract_description_images(desc)
        assert len(images) == 2

    def test_empty_description(self):
        images = extract_description_images("")
        assert images == []

    def test_no_images(self):
        images = extract_description_images("Just text, no images here.")
        assert images == []


class TestGetTorrentImages:
    def test_with_poster_and_description(self):
        torrent = MagicMock()
        torrent.poster = "https://image.tmdb.org/t/p/w92/abc.jpg"
        torrent.description = "[url=https://img.utp.pm/full.png][img]https://img.utp.pm/thumb.md.png[/img][/url]"
        result = get_torrent_images(torrent)
        assert len(result["posters"]) == 1
        assert result["posters"][0].source == "tmdb"
        assert len(result["screenshots"]) == 1

    def test_no_images(self):
        torrent = MagicMock()
        torrent.poster = None
        torrent.description = None
        result = get_torrent_images(torrent)
        assert result["posters"] == []
        assert result["screenshots"] == []


class TestGlobalIPValidation:
    """All non-global IPs must be rejected, including CGNAT and mapped IPv6."""

    @pytest.mark.parametrize("ip", [
        "127.0.0.1", "10.0.0.1", "169.254.169.254", "100.100.100.200",
        "100.64.0.1", "192.0.2.1", "198.18.0.1", "::1", "fc00::1",
        "fe80::1", "::ffff:100.100.100.200", "0.0.0.0", "::",
        "224.0.0.1", "ff02::1",
    ])
    def test_non_global_ips_rejected(self, provider, ip):
        assert provider._is_ip_private_or_unsafe(ip) is True, ip

    @pytest.mark.parametrize("ip", ["8.8.8.8", "2001:4860:4860::8888", "104.18.32.7"])
    def test_global_ips_allowed(self, provider, ip):
        assert provider._is_ip_private_or_unsafe(ip) is False, ip

    async def test_dns_any_unsafe_ip_blocks(self, provider):
        """A single non-global DNS answer must reject the whole hostname."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("8.8.8.8", 0)),
            (socket.AF_INET, None, None, None, ("100.64.0.1", 0)),
        ]):
            assert await provider._resolve_and_validate_host("image.tmdb.org") == []

    async def test_dns_empty_response_blocks(self, provider):
        with patch("socket.getaddrinfo", return_value=[]):
            assert await provider._resolve_and_validate_host("image.tmdb.org") == []


class TestConnectionLifecycle:
    """Every request must close its connection and response stream."""

    async def test_request_closes_connection_on_success(self, provider):
        class FakeStream:
            def __init__(self):
                self.closed = False

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

            async def aclose(self):
                self.closed = True

        class FakeResponse:
            def __init__(self, stream):
                self.status = 200
                self.headers = [(b"content-type", b"image/jpeg")]
                self.stream = stream

        class FakeConnection:
            def __init__(self):
                self.closed = False
                self.stream = FakeStream()

            async def handle_async_request(self, request):
                return FakeResponse(self.stream)

            async def aclose(self):
                self.closed = True

        conn = FakeConnection()
        with patch("httpcore.AsyncHTTPConnection", return_value=conn):
            response = await provider._request("https://image.tmdb.org/a.jpg", "8.8.8.8")
            assert response.status == 200
            assert conn.stream.closed is False
            await response.aclose()
        assert conn.stream.closed is True
        assert conn.closed is True

    async def test_request_closes_connection_on_request_failure(self, provider):
        """A network failure before a response must still close the connection."""
        class FakeConnection:
            def __init__(self):
                self.closed = False

            async def handle_async_request(self, request):
                raise OSError("network down")

            async def aclose(self):
                self.closed = True

        conn = FakeConnection()
        with patch("httpcore.AsyncHTTPConnection", return_value=conn):
            with pytest.raises(OSError):
                await provider._request("https://image.tmdb.org/a.jpg", "8.8.8.8")
        assert conn.closed is True

    async def test_fetch_image_closes_on_every_path(self, provider):
        """fetch_image must close responses on success, redirect, error, oversize."""
        class TrackedStream:
            def __init__(self, chunks):
                self.chunks = chunks
                self.closed = False

            def __aiter__(self):
                return self

            async def __anext__(self):
                if not self.chunks:
                    raise StopAsyncIteration
                return self.chunks.pop(0)

            async def aclose(self):
                self.closed = True

        class TrackedResponse:
            def __init__(self, status, headers, chunks):
                self.status = status
                self.headers = dict(headers)
                self.stream = TrackedStream(chunks)

            def __iter__(self):
                return iter((self.status, self.headers, self.stream))

            async def aclose(self):
                await self.stream.aclose()

        scenarios = [
            (200, [(b"content-type", b"image/jpeg")], [b"img"], True),
            (302, [(b"location", b"https://image.tmdb.org/b.jpg")], [], False),
            (500, [], [], False),
            (200, [(b"content-type", b"text/html")], [b"html"], False),
            (200, [(b"content-type", b"image/jpeg"), (b"content-length", b"99999999")], [], False),
            (200, [(b"content-type", b"image/jpeg")], [b"x" * (10 * 1024 * 1024 + 1)], False),
        ]
        for status, headers, chunks, expect_ok in scenarios:
            response = TrackedResponse(status, headers, chunks)

            async def fake_request(url, pinned_ip, response=response):
                return response.status, dict(
                    (k.decode(), v.decode()) for k, v in response.headers.items()
                ), response.stream

            provider._request = fake_request
            provider.cache = None
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
                return_value=["8.8.8.8"]
            )):
                result = await provider.fetch_image("https://image.tmdb.org/a.jpg")
            assert (result is not None) is expect_ok, status
            assert response.stream.closed is True, f"stream leaked on status {status}"


class _RecordingBackend:
    """Records the dial target, then dials a local test server instead."""

    def __init__(self, port: int):
        self.port = port
        self.connect_calls: list[tuple[str, int]] = []
        self.delegate = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        self.connect_calls.append((host, port))
        # The production code must have chosen the validated IP here; the
        # real socket goes to our local server so no external network is used.
        return await self.delegate.connect_tcp(
            host="127.0.0.1", port=self.port, timeout=timeout,
            local_address=local_address, socket_options=socket_options,
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self.delegate.connect_unix_socket(
            path=path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds):
        return await self.delegate.sleep(seconds)


class _RecordingHTTPServer(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _RecordingHandler)
        self.requests: list[tuple[str, str]] = []

    @property
    def port(self) -> int:
        return self.server_address[1]


class _RecordingHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
        self.server.requests.append((self.path, self.headers.get("Host", "")))
        if self.path == "/redirect":
            body = b""
            self.send_response(302)
            self.send_header("Location", "http://img.utp.to/next.png")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"jpeg-bytes"
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass  # Keep test output clean.


@pytest.fixture
def local_server():
    server = _RecordingHTTPServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class TestRealPinnedConnection:
    """Exercise the real httpcore connection with a controlled backend."""

    @staticmethod
    def _patch_backend(backend):
        # _PinnedIPBackend resolves its delegate through this attribute.
        return patch("image_provider.httpcore.AnyIOBackend", return_value=backend)

    async def test_tcp_uses_validated_ip_and_original_host(self, provider, local_server):
        """The socket dial and HTTP Host header must reflect the right values."""
        backend = _RecordingBackend(local_server.port)
        seen_dns = []

        async def fake_resolve(host):
            seen_dns.append(host)
            return ["93.184.216.34"]  # validated public IP, never re-resolved

        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            side_effect=fake_resolve
        )), patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")), \
                self._patch_backend(backend):
            result = await provider.fetch_image("http://image.tmdb.org/p.jpg")

        assert result == (b"jpeg-bytes", "image/jpeg")
        assert backend.connect_calls == [("93.184.216.34", 80)]
        assert seen_dns == ["image.tmdb.org"]
        assert local_server.requests == [("/p.jpg", "image.tmdb.org")]

    async def test_real_tls_sni_and_verification_config(self, provider):
        """httpcore must derive SNI from the original hostname, not the IP."""
        captured = {}

        class FakeTLSStream:
            def get_extra_info(self, name):
                return None

            async def write(self, data, timeout=None):
                captured.setdefault("written", bytearray()).extend(data)

            async def read(self, max_bytes=65536, timeout=None):
                raise OSError("TLS intercepted")

            async def start_tls(self, ssl_context, server_hostname, timeout=None):
                captured["server_hostname"] = server_hostname
                captured["ssl_context"] = ssl_context
                return self

            async def aclose(self):
                captured["closed"] = True

        class TLSBackend:
            def __init__(self):
                self.connect_calls = []

            async def connect_tcp(self, host, port, timeout=None, local_address=None,
                                  socket_options=None):
                self.connect_calls.append((host, port))
                return FakeTLSStream()

            async def connect_unix_socket(self, path, timeout=None, socket_options=None):
                raise AssertionError("unix socket not expected")

            async def sleep(self, seconds):
                return None

        backend = TLSBackend()
        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["93.184.216.34"]
        )), self._patch_backend(backend):
            assert await provider.fetch_image("https://image.tmdb.org/p.jpg") is None

        assert backend.connect_calls == [("93.184.216.34", 443)]
        assert captured["server_hostname"] == "image.tmdb.org"
        assert captured["ssl_context"].check_hostname is True
        assert captured["ssl_context"].verify_mode == ssl.CERT_REQUIRED
        assert captured.get("closed") is True

    async def test_redirect_pins_each_hop_independently(self, provider, local_server):
        backend = _RecordingBackend(local_server.port)
        answers = [["93.184.216.34"], ["8.8.8.8"]]

        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            side_effect=answers
        )), self._patch_backend(backend):
            result = await provider.fetch_image("http://image.tmdb.org/redirect")

        assert result == (b"jpeg-bytes", "image/jpeg")
        assert backend.connect_calls == [
            ("93.184.216.34", 80), ("8.8.8.8", 80)
        ]
        assert local_server.requests == [
            ("/redirect", "image.tmdb.org"), ("/next.png", "img.utp.to")
        ]

    async def test_network_error_closes_connection(self, provider):
        original_aclose = httpcore.AsyncHTTPConnection.aclose
        closed = []

        async def spy_aclose(self):
            closed.append(self)
            await original_aclose(self)

        class FailingBackend:
            async def connect_tcp(self, host, port, timeout=None, local_address=None,
                                  socket_options=None):
                raise httpcore.ConnectError("simulated network failure")

            async def connect_unix_socket(self, path, timeout=None, socket_options=None):
                raise AssertionError("unix socket not expected")

            async def sleep(self, seconds):
                return None

        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["93.184.216.34"]
        )), self._patch_backend(FailingBackend()), patch.object(
            httpcore.AsyncHTTPConnection, "aclose", spy_aclose
        ):
            assert await provider.fetch_image("http://image.tmdb.org/p.jpg") is None
        assert len(closed) == 1

    async def test_cancellation_closes_connection(self, provider):
        original_aclose = httpcore.AsyncHTTPConnection.aclose
        closed = []

        async def spy_aclose(self):
            closed.append(self)
            await original_aclose(self)

        class CancellingBackend:
            async def connect_tcp(self, host, port, timeout=None, local_address=None,
                                  socket_options=None):
                raise asyncio.CancelledError()

            async def connect_unix_socket(self, path, timeout=None, socket_options=None):
                raise AssertionError("unix socket not expected")

            async def sleep(self, seconds):
                return None

        with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(
            return_value=["93.184.216.34"]
        )), self._patch_backend(CancellingBackend()), patch.object(
            httpcore.AsyncHTTPConnection, "aclose", spy_aclose
        ):
            with pytest.raises(asyncio.CancelledError):
                await provider.fetch_image("http://image.tmdb.org/p.jpg")
        assert len(closed) == 1
