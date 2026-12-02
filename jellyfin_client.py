"""
Jellyfin API client.
"""
from __future__ import annotations

import httpx
from dataclasses import dataclass
from typing import Any


@dataclass
class MediaItem:
    id: str
    name: str
    type: str  # Movie, Series, Episode
    tmdb_id: str | None
    imdb_id: str | None
    tvdb_id: str | None
    year: int | None
    poster_url: str | None
    overview: str | None
    path: str | None


class JellyfinClient:
    def __init__(self, url: str, username: str, password: str):
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self._token: str | None = None
        self._user_id: str | None = None
        self._client = httpx.AsyncClient(base_url=self.url, timeout=15.0)

    async def close(self):
        await self._client.aclose()

    async def authenticate(self) -> None:
        auth_header = (
            'MediaBrowser Client="UTP Bridge", Device="Server", '
            'DeviceId="utp-bridge-1", Version="1.0"'
        )
        resp = await self._client.post(
            "/Users/AuthenticateByName",
            headers={
                "X-Emby-Authorization": auth_header,
                "Content-Type": "application/json",
            },
            json={"Username": self.username, "Pw": self.password},
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = data["AccessToken"]
        self._user_id = data["User"]["Id"]

    def _auth_headers(self) -> dict:
        if not self._token:
            raise RuntimeError("Not authenticated")
        return {"X-Emby-Token": self._token}

    async def get_library_items(self, item_type: str | None = None) -> list[MediaItem]:
        """Get all items from the library (movies and series)."""
        if not self._user_id:
            await self.authenticate()

        # First get the library folders (Movies, TV Shows, etc.)
        resp = await self._client.get(
            f"/Users/{self._user_id}/Views",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        views = resp.json().get("Items", [])

        items: list[MediaItem] = []
        for view in views:
            view_type = view.get("CollectionType", "")
            # Only scan movie and tvshow libraries
            if view_type not in ("movies", "tvshows"):
                continue

            target_type = "Movie" if view_type == "movies" else "Series"
            if item_type and item_type != target_type:
                continue

            start_index = 0
            page_size = 200
            while True:
                params = {
                    "StartIndex": start_index,
                    "Limit": page_size,
                    "IncludeItemTypes": target_type,
                    "Fields": "ProviderIds,Overview,Path",
                }
                resp = await self._client.get(
                    f"/Users/{self._user_id}/Items",
                    headers=self._auth_headers(),
                    params={"parentId": view["Id"], **params},
                )
                resp.raise_for_status()
                data = resp.json()
                batch = data.get("Items", [])
                if not batch:
                    break
                for item in batch:
                    items.append(self._parse_item(item))
                if len(batch) < page_size:
                    break
                start_index += page_size

        return items

    async def get_item(self, item_id: str) -> MediaItem | None:
        if not self._user_id:
            await self.authenticate()
        resp = await self._client.get(
            f"/Users/{self._user_id}/Items/{item_id}",
            headers=self._auth_headers(),
        )
        if resp.status_code != 200:
            return None
        return self._parse_item(resp.json())

    def _parse_item(self, item: dict) -> MediaItem:
        provider_ids = item.get("ProviderIds", {}) or {}
        image_tags = item.get("ImageTags", {}) or {}
        poster = None
        if "Primary" in image_tags and item.get("Id"):
            poster = f"{self.url}/Items/{item['Id']}/Images/Primary?tag={image_tags['Primary']}"
        return MediaItem(
            id=item.get("Id", ""),
            name=item.get("Name", ""),
            type=item.get("Type", ""),
            tmdb_id=provider_ids.get("Tmdb"),
            imdb_id=provider_ids.get("Imdb"),
            tvdb_id=provider_ids.get("Tvdb"),
            year=item.get("ProductionYear"),
            poster_url=poster,
            overview=item.get("Overview"),
            path=item.get("Path"),
        )
