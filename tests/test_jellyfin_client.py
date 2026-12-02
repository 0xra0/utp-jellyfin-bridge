"""Tests for jellyfin_client.py — auth, failures, item parsing."""
import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock, patch
from jellyfin_client import JellyfinClient, MediaItem


class TestJellyfinAuth:
    @pytest.fixture
    def client(self):
        return JellyfinClient("http://jf:8096", "user", "pass")

    async def test_authenticate_success(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "AccessToken": "token123",
            "User": {"Id": "user456"},
        }
        mock_resp.raise_for_status = MagicMock()
        with patch.object(client._client, "post", new=AsyncMock(return_value=mock_resp)):
            await client.authenticate()
        assert client._token == "token123"
        assert client._user_id == "user456"
        assert client.request_count == 1

    async def test_authenticate_failure(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Unauthorized", request=MagicMock(), response=mock_resp
        )
        with patch.object(client._client, "post", new=AsyncMock(return_value=mock_resp)):
            with pytest.raises(httpx.HTTPStatusError):
                await client.authenticate()

    async def test_auth_headers_without_token(self, client):
        """Calling _auth_headers before auth should raise."""
        with pytest.raises(RuntimeError):
            client._auth_headers()


class TestJellyfinLibrary:
    @pytest.fixture
    def client(self):
        c = JellyfinClient("http://jf:8096", "user", "pass")
        c._token = "tok"
        c._user_id = "uid"
        return c

    async def test_get_library_items_success(self, client):
        views_resp = MagicMock()
        views_resp.json.return_value = {
            "Items": [
                {"Id": "v1", "CollectionType": "movies"},
                {"Id": "v2", "CollectionType": "tvshows"},
                {"Id": "v3", "CollectionType": "music"},  # should be skipped
            ]
        }
        views_resp.raise_for_status = MagicMock()

        items_resp = MagicMock()
        items_resp.json.return_value = {
            "Items": [
                {"Id": "m1", "Type": "Movie", "Name": "Movie 1",
                 "ProviderIds": {"Tmdb": "123"}, "ProductionYear": 2024},
            ]
        }
        items_resp.raise_for_status = MagicMock()

        # Second call for tvshows returns empty
        empty_resp = MagicMock()
        empty_resp.json.return_value = {"Items": []}
        empty_resp.raise_for_status = MagicMock()

        with patch.object(
            client._client, "get",
            new=AsyncMock(side_effect=[views_resp, items_resp, empty_resp]),
        ):
            items = await client.get_library_items()

        assert len(items) == 1
        assert items[0].name == "Movie 1"
        assert items[0].tmdb_id == "123"

    async def test_get_library_items_401_reauth(self, client):
        """401 should trigger re-authentication."""
        # First call: 401
        unauth_resp = MagicMock()
        unauth_resp.status_code = 401
        unauth_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Unauthorized", request=MagicMock(), response=unauth_resp
        )

        # Re-auth
        auth_resp = MagicMock()
        auth_resp.json.return_value = {
            "AccessToken": "newtoken", "User": {"Id": "uid"}}
        auth_resp.raise_for_status = MagicMock()

        # Retry views
        views_resp = MagicMock()
        views_resp.json.return_value = {"Items": []}
        views_resp.raise_for_status = MagicMock()

        with patch.object(
            client._client, "get",
            new=AsyncMock(side_effect=[unauth_resp, views_resp]),
        ):
            with patch.object(
                client._client, "post",
                new=AsyncMock(return_value=auth_resp),
            ):
                items = await client.get_library_items()

        assert items == []
        assert client._token == "newtoken"
        assert client.error_count >= 1


class TestItemParsing:
    def test_parse_item_with_images(self):
        c = JellyfinClient("http://jf:8096", "u", "p")
        item = {
            "Id": "abc",
            "Name": "Test Movie",
            "Type": "Movie",
            "ProviderIds": {"Tmdb": "123", "Imdb": "tt456"},
            "ProductionYear": 2024,
            "ImageTags": {"Primary": "ptag", "Logo": "ltag"},
            "BackdropImageTags": ["btag"],
            "Overview": "A test movie",
            "Genres": ["Action"],
            "Studios": [{"Name": "Studio A"}],
        }
        parsed = c._parse_item(item)
        assert parsed.id == "abc"
        assert parsed.name == "Test Movie"
        assert parsed.tmdb_id == "123"
        assert parsed.imdb_id == "tt456"
        assert parsed.year == 2024
        assert "ptag" in parsed.poster_url
        assert "btag" in parsed.backdrop_url
        assert "ltag" in parsed.logo_url
        assert parsed.genres == ["Action"]

    def test_parse_item_no_images(self):
        c = JellyfinClient("http://jf:8096", "u", "p")
        parsed = c._parse_item({"Id": "x", "Name": "NoImg", "Type": "Movie"})
        assert parsed.poster_url is None
        assert parsed.backdrop_url is None
        assert parsed.logo_url is None

    def test_stats(self):
        c = JellyfinClient("http://jf:8096", "u", "p")
        c._token = "tok"
        s = c.stats()
        assert s["authenticated"] is True
        assert s["request_count"] == 0
