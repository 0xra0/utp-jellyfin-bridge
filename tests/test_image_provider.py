"""Tests for image_provider.py — SSRF protection, image extraction."""
import pytest
import socket
import httpx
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
