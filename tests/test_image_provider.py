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


class TestSSRFProtection:
    @pytest.fixture
    def provider(self):
        with patch.dict("os.environ", {}, clear=False):
            return ImageProvider()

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
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"fake-image-data"
        mock_resp.headers = {"content-type": "image/jpeg"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(provider._client, "get", new=AsyncMock(return_value=mock_resp)):
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=True)):
                result = await provider.fetch_image(
                    "https://image.tmdb.org/t/p/w500/test.jpg"
                )
        assert result is not None
        data, ct = result
        assert data == b"fake-image-data"
        assert ct == "image/jpeg"

    async def test_fetch_rejects_non_image_content_type(self, provider):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"<html>secret</html>"
        mock_resp.headers = {"content-type": "text/html"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(provider._client, "get", new=AsyncMock(return_value=mock_resp)):
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=True)):
                result = await provider.fetch_image(
                    "https://image.tmdb.org/t/p/w500/test.jpg"
                )
        assert result is None

    async def test_fetch_rejects_oversized_response(self, provider):
        """Responses exceeding the max size limit should be rejected."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"x" * (ImageProvider._MAX_RESPONSE_SIZE + 1)
        mock_resp.headers = {
            "content-type": "image/jpeg",
            "content-length": str(ImageProvider._MAX_RESPONSE_SIZE + 1),
        }
        mock_resp.raise_for_status = MagicMock()
        with patch.object(provider._client, "get", new=AsyncMock(return_value=mock_resp)):
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=True)):
                result = await provider.fetch_image(
                    "https://image.tmdb.org/t/p/w500/big.jpg"
                )
        assert result is None

    async def test_fetch_rejects_redirect_to_unauthorized(self, provider):
        """Redirects to unallowed hosts should be blocked."""
        redirect_resp = MagicMock()
        redirect_resp.status_code = 302
        redirect_resp.headers = {"location": "http://evil.com/image.jpg"}

        with patch.object(provider._client, "get", new=AsyncMock(return_value=redirect_resp)):
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=True)):
                result = await provider.fetch_image(
                    "https://image.tmdb.org/t/p/w500/test.jpg"
                )
        assert result is None

    async def test_fetch_follows_allowed_redirect(self, provider):
        """Redirects to allowed hosts should be followed."""
        redirect_resp = MagicMock()
        redirect_resp.status_code = 302
        redirect_resp.headers = {"location": "https://img.utp.pm/redirected.png"}

        final_resp = MagicMock()
        final_resp.status_code = 200
        final_resp.content = b"image-data"
        final_resp.headers = {"content-type": "image/png"}
        final_resp.raise_for_status = MagicMock()

        with patch.object(provider._client, "get", new=AsyncMock(
            side_effect=[redirect_resp, final_resp]
        )):
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=True)):
                result = await provider.fetch_image(
                    "https://image.tmdb.org/t/p/w500/test.jpg"
                )
        assert result is not None
        assert result[1] == "image/png"

    async def test_fetch_rejects_too_many_redirects(self, provider):
        """More than 5 redirects should be rejected."""
        redirect_resp = MagicMock()
        redirect_resp.status_code = 302
        redirect_resp.headers = {"location": "https://image.tmdb.org/loop.jpg"}

        with patch.object(provider._client, "get", new=AsyncMock(return_value=redirect_resp)):
            with patch.object(provider, "_resolve_and_validate_host", new=AsyncMock(return_value=True)):
                result = await provider.fetch_image(
                    "https://image.tmdb.org/t/p/w500/test.jpg"
                )
        assert result is None

    async def test_dns_resolution_blocks_private_ip(self, provider):
        """If DNS resolves to a private IP, the request should be blocked."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("127.0.0.1", 0))
        ]):
            result = await provider._resolve_and_validate_host("image.tmdb.org")
        assert result is False

    async def test_dns_resolution_blocks_link_local(self, provider):
        """If DNS resolves to a link-local IP (metadata), block it."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("169.254.169.254", 0))
        ]):
            result = await provider._resolve_and_validate_host("image.tmdb.org")
        assert result is False

    async def test_dns_resolution_allows_public_ip(self, provider):
        """Public IPs should pass DNS validation."""
        with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, None, None, None, ("104.18.32.7", 0))
        ]):
            result = await provider._resolve_and_validate_host("image.tmdb.org")
        assert result is True

    async def test_dns_resolution_failure_blocks(self, provider):
        """DNS resolution failure should block the request."""
        with patch("socket.getaddrinfo", side_effect=socket.gaierror("DNS failed")):
            result = await provider._resolve_and_validate_host("nonexistent.host")
        assert result is False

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
