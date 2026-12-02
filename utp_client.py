"""
utp.to (UNIT3D) API client.
"""
from __future__ import annotations

import httpx
from dataclasses import dataclass
from typing import Any


@dataclass
class Torrent:
    id: str
    name: str
    category: str
    type: str
    resolution: str
    size: int
    seeders: int
    leechers: int
    times_completed: int
    tmdb_id: int | None
    imdb_id: int | None
    tvdb_id: int | None
    freeleech: str
    internal: bool
    personal_release: bool
    uploader: str
    created_at: str
    download_link: str
    details_link: str
    poster: str | None
    genres: str | None
    release_year: str | None
    size_human: str

    @classmethod
    def from_api(cls, item: dict[str, Any]) -> "Torrent":
        a = item.get("attributes", item)
        meta = a.get("meta", {}) or {}
        size = a.get("size", 0) or 0
        return cls(
            id=str(item.get("id", a.get("id", ""))),
            name=a.get("name", ""),
            category=a.get("category", ""),
            type=a.get("type", ""),
            resolution=a.get("resolution", ""),
            size=size,
            seeders=a.get("seeders", 0) or 0,
            leechers=a.get("leechers", 0) or 0,
            times_completed=a.get("times_completed", 0) or 0,
            tmdb_id=a.get("tmdb_id"),
            imdb_id=a.get("imdb_id"),
            tvdb_id=a.get("tvdb_id"),
            freeleech=a.get("freeleech", "0%"),
            internal=bool(a.get("internal")),
            personal_release=bool(a.get("personal_release")),
            uploader=a.get("uploader", ""),
            created_at=a.get("created_at", ""),
            download_link=a.get("download_link", ""),
            details_link=a.get("details_link", ""),
            poster=meta.get("poster"),
            genres=meta.get("genres"),
            release_year=a.get("release_year"),
            size_human=_human_size(size),
        )


def _human_size(size: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PiB"


class UtpClient:
    def __init__(self, token: str, base_url: str = "https://utp.to"):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Accept": "application/json"},
            timeout=30.0,
        )

    async def close(self):
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict:
        p = {"api_token": self.token, **(params or {})}
        resp = await self._client.get(path, params=p)
        resp.raise_for_status()
        return resp.json()

    async def get_user(self) -> dict:
        return await self._get("/api/user")

    async def search_by_tmdb(self, tmdb_id: int, tmdb_type: str = "movie") -> list[Torrent]:
        """Search for torrents by TMDB ID."""
        data = await self._get("/api/torrents/filter", {"tmdbId": tmdb_id})
        items = data.get("data", data) if isinstance(data, dict) else data
        return [Torrent.from_api(item) for item in items]

    async def search_by_name(self, name: str) -> list[Torrent]:
        """Search for torrents by name."""
        data = await self._get("/api/torrents/filter", {"name": name})
        items = data.get("data", data) if isinstance(data, dict) else data
        return [Torrent.from_api(item) for item in items]

    async def get_latest(self, per_page: int = 25) -> list[Torrent]:
        """Get latest torrents."""
        data = await self._get("/api/torrents", {"perPage": per_page})
        items = data.get("data", data) if isinstance(data, dict) else data
        return [Torrent.from_api(item) for item in items]
