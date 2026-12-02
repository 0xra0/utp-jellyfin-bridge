"""Tests for image_provider.py — SSRF protection, image extraction."""
import pytest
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

    def test_blocked_metadata_endpoint(self, provider):
        assert provider._is_url_allowed(
            "http://169.254.169.254/latest/meta-data/"
        ) is False

    def test_blocked_random_host(self, provider):
        assert provider._is_url_allowed("https://evil.com/steal") is False

    def test_blocked_non_http(self, provider):
        assert provider._is_url_allowed("file:///etc/passwd") is False
        assert provider._is_url_allowed("ftp://example.com/file") is False

    def test_blocked_malformed_url(self, provider):
        assert provider._is_url_allowed("not a url") is False
        assert provider._is_url_allowed("") is False

    async def test_fetch_blocked_url_returns_none(self, provider):
        result = await provider.fetch_image("http://127.0.0.1:8096/secret")
        assert result is None

    async def test_fetch_allowed_url(self, provider):
        mock_resp = MagicMock()
        mock_resp.content = b"fake-image-data"
        mock_resp.headers = {"content-type": "image/jpeg"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(provider._client, "get", new=AsyncMock(return_value=mock_resp)):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is not None
        data, ct = result
        assert data == b"fake-image-data"
        assert ct == "image/jpeg"

    async def test_fetch_rejects_non_image_content_type(self, provider):
        mock_resp = MagicMock()
        mock_resp.content = b"<html>secret</html>"
        mock_resp.headers = {"content-type": "text/html"}
        mock_resp.raise_for_status = MagicMock()
        with patch.object(provider._client, "get", new=AsyncMock(return_value=mock_resp)):
            result = await provider.fetch_image(
                "https://image.tmdb.org/t/p/w500/test.jpg"
            )
        assert result is None

    def test_custom_allowed_hosts(self):
        with patch.dict("os.environ", {"IMAGE_PROXY_ALLOWED_HOSTS": "custom.host,another.host"}):
            p = ImageProvider()
            assert p._is_url_allowed("https://custom.host/img.png") is True
            assert p._is_url_allowed("https://another.host/img.png") is True
            assert p._is_url_allowed("https://image.tmdb.org/t/p/w500/x.jpg") is True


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
