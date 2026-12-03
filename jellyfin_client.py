"""
Jellyfin API client.
"""
from __future__ import annotations

import logging
import httpx
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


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
    backdrop_url: str | None
    logo_url: str | None
    overview: str | None
    path: str | None
    community_rating: float | None = None
    runtime: int | None = None
    genres: list[str] | None = None
    studios: list[str] | None = None
    people: list[dict] | None = None
    # Raw MediaStreams from Jellyfin; used for reliable quality detection.
    media_streams: list[dict] | None = None


class JellyfinClient:
    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        cache=None,
        timeout: float = 15.0,
    ):
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self.cache = cache
        self._token: str | None = None
        self._user_id: str | None = None
        self._client = httpx.AsyncClient(
            base_url=self.url, timeout=timeout,
            limits=httpx.Limits(
                max_connections=10,
                max_keepalive_connections=3,
            ),
        )
        self.request_count = 0
        self.error_count = 0

    async def close(self):
        await self._client.aclose()

    async def authenticate(self) -> None:
        auth_header = (
            'MediaBrowser Client="UTP Bridge", Device="Server", '
            'DeviceId="utp-bridge-2", Version="2.0"'
        )
        self.request_count += 1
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
        logger.info("Jellyfin authenticated as %s", self.username)

    def _auth_headers(self) -> dict:
        if not self._token:
            raise RuntimeError("Not authenticated")
        return {"X-Emby-Token": self._token}

    async def get_library_items(
        self, item_type: str | None = None
    ) -> list[MediaItem]:
        """Get all items from the library (movies and series)."""
        cache_key = f"jf:library:{item_type or 'all'}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        try:
            return await self._fetch_library_items(item_type)
        except httpx.HTTPStatusError as e:
            self.error_count += 1
            if e.response.status_code == 401:
                # Token expired, re-authenticate and retry
                logger.info("Jellyfin token expired, re-authenticating")
                self._token = None
                self._user_id = None
                await self.authenticate()
                return await self._fetch_library_items(item_type)
            raise

    async def _fetch_library_items(
        self, item_type: str | None = None
    ) -> list[MediaItem]:
        if not self._user_id:
            await self.authenticate()

        self.request_count += 1
        resp = await self._client.get(
            f"/Users/{self._user_id}/Views",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        views = resp.json().get("Items", [])

        items: list[MediaItem] = []
        for view in views:
            view_type = view.get("CollectionType", "")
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
                    "Fields": "ProviderIds,Overview,Path,Genres,Studios,People,MediaStreams",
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

        if self.cache:
            self.cache.set(f"jf:library:{item_type or 'all'}", items, "library")
        return items

    async def get_item(self, item_id: str) -> MediaItem | None:
        cache_key = f"jf:item:{item_id}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        if not self._user_id:
            await self.authenticate()
        try:
            resp = await self._client.get(
                f"/Users/{self._user_id}/Items/{item_id}",
                headers=self._auth_headers(),
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401:
                logger.info("Jellyfin token expired, re-authenticating")
                self._token = None
                self._user_id = None
                await self.authenticate()
                resp = await self._client.get(
                    f"/Users/{self._user_id}/Items/{item_id}",
                    headers=self._auth_headers(),
                )
            else:
                raise
        if resp.status_code != 200:
            return None
        item = self._parse_item(resp.json())
        if self.cache:
            self.cache.set(cache_key, item, "metadata")
        return item

    async def get_seasons(self, series_id: str) -> list[dict]:
        """Get seasons for a TV series."""
        if not self._user_id:
            await self.authenticate()
        resp = await self._client.get(
            f"/Shows/{series_id}/Seasons",
            headers=self._auth_headers(),
            params={"userId": self._user_id},
        )
        resp.raise_for_status()
        return resp.json().get("Items", [])

    async def get_episodes(self, series_id: str) -> list[dict]:
        """Get all episodes for a TV series, including MediaStreams.

        Jellyfin paginates episode lists; a single request would silently
        omit episodes beyond the first page and produce incomplete quality
        comparisons. Every page is fetched until a short page is returned.
        """
        if not self._user_id:
            await self.authenticate()
        episodes: list[dict] = []
        start_index = 0
        page_size = 200
        while True:
            resp = await self._client.get(
                f"/Shows/{series_id}/Episodes",
                headers=self._auth_headers(),
                params={
                    "userId": self._user_id,
                    "Fields": "MediaStreams,Path,ProviderIds",
                    "StartIndex": start_index,
                    "Limit": page_size,
                },
            )
            resp.raise_for_status()
            batch = resp.json().get("Items", [])
            episodes.extend(batch)
            if len(batch) < page_size:
                break
            start_index += page_size
        return episodes

    async def get_similar(self, item_id: str, limit: int = 12) -> list[MediaItem]:
        """Get similar items from Jellyfin."""
        if not self._user_id:
            await self.authenticate()
        resp = await self._client.get(
            f"/Items/{item_id}/Similar",
            headers=self._auth_headers(),
            params={"userId": self._user_id, "limit": limit},
        )
        resp.raise_for_status()
        return [self._parse_item(i) for i in resp.json().get("Items", [])]

    def _parse_item(self, item: dict) -> MediaItem:
        provider_ids = item.get("ProviderIds", {}) or {}
        image_tags = item.get("ImageTags", {}) or {}
        item_id = item.get("Id", "")

        poster = None
        if "Primary" in image_tags and item_id:
            poster = f"{self.url}/Items/{item_id}/Images/Primary?tag={image_tags['Primary']}"

        backdrop = None
        backdrop_tags = item.get("BackdropImageTags", []) or []
        if backdrop_tags and item_id:
            backdrop = f"{self.url}/Items/{item_id}/Images/Backdrop?tag={backdrop_tags[0]}"

        logo = None
        if "Logo" in image_tags and item_id:
            logo = f"{self.url}/Items/{item_id}/Images/Logo?tag={image_tags['Logo']}"

        people = None
        raw_people = item.get("People", []) or []
        if raw_people:
            people = [
                {
                    "name": p.get("Name", ""),
                    "role": p.get("Role", ""),
                    "type": p.get("Type", ""),
                    "id": p.get("Id", ""),
                }
                for p in raw_people
            ]

        return MediaItem(
            id=item_id,
            name=item.get("Name", ""),
            type=item.get("Type", ""),
            tmdb_id=provider_ids.get("Tmdb"),
            imdb_id=provider_ids.get("Imdb"),
            tvdb_id=provider_ids.get("Tvdb"),
            year=item.get("ProductionYear"),
            poster_url=poster,
            backdrop_url=backdrop,
            logo_url=logo,
            overview=item.get("Overview"),
            path=item.get("Path"),
            community_rating=item.get("CommunityRating"),
            runtime=item.get("RunTimeTicks"),
            genres=item.get("Genres", []),
            studios=[s.get("Name", "") for s in item.get("Studios", []) or []],
            people=people,
            media_streams=item.get("MediaStreams"),
        )

    def stats(self) -> dict:
        return {
            "request_count": self.request_count,
            "error_count": self.error_count,
            "authenticated": self._token is not None,
        }
