"""
utp.to (UNIT3D) API client.
"""
from __future__ import annotations

import logging
import httpx
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from media_info_parser import MediaAnalysis, parse_media_info

logger = logging.getLogger(__name__)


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
    # Extended fields (populated from detail endpoint or filter)
    media_info_raw: str | None = None
    description: str | None = None
    magnet_link: str | None = None
    files: list[dict] = field(default_factory=list)
    num_file: int = 0
    double_upload: bool = False
    refundable: bool = False
    featured: bool = False
    mal_id: int | None = None
    category_id: int | None = None
    type_id: int | None = None
    resolution_id: int | None = None
    # Parsed analysis (lazy)
    _analysis: MediaAnalysis | None = field(default=None, repr=False)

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
            media_info_raw=a.get("media_info"),
            description=a.get("description"),
            magnet_link=a.get("magnet_link"),
            files=a.get("files", []) or [],
            num_file=a.get("num_file", 0) or 0,
            double_upload=bool(a.get("double_upload")),
            refundable=bool(a.get("refundable")),
            featured=bool(a.get("featured")),
            mal_id=a.get("mal_id"),
            category_id=a.get("category_id"),
            type_id=a.get("type_id"),
            resolution_id=a.get("resolution_id"),
        )

    @property
    def analysis(self) -> MediaAnalysis:
        """Lazy-parse MediaInfo and release name."""
        if self._analysis is None:
            self._analysis = parse_media_info(
                self.media_info_raw or "", self.name
            )
        return self._analysis

    @property
    def is_freeleech(self) -> bool:
        return self.freeleech != "0%" and self.freeleech != ""

    def to_dict(self) -> dict:
        """Serialize for JSON API responses."""
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "type": self.type,
            "resolution": self.resolution,
            "size": self.size,
            "size_human": self.size_human,
            "seeders": self.seeders,
            "leechers": self.leechers,
            "times_completed": self.times_completed,
            "freeleech": self.freeleech,
            "internal": self.internal,
            "personal_release": self.personal_release,
            "uploader": self.uploader,
            "created_at": self.created_at,
            "download_link": self.download_link,
            "details_link": self.details_link,
            "magnet_link": self.magnet_link,
            "poster": self.poster,
            "genres": self.genres,
            "release_year": self.release_year,
            "num_file": self.num_file,
        }


def _human_size(size: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PiB"


class UtpClient:
    """Async client for the utp.to (UNIT3D) API."""

    def __init__(
        self,
        token: str,
        base_url: str = "https://utp.to",
        cache=None,
        max_retries: int = 3,
        timeout: float = 30.0,
    ):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.cache = cache
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Accept": "application/json"},
            timeout=timeout,
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=5,
                keepalive_expiry=30,
            ),
        )
        # Stats
        self.request_count = 0
        self.error_count = 0
        self.last_request_at: str | None = None

    async def close(self):
        await self._client.aclose()

    async def _get(
        self, path: str, params: dict | None = None
    ) -> dict | list:
        p = {"api_token": self.token, **(params or {})}
        last_exc = None
        for attempt in range(self.max_retries):
            try:
                self.request_count += 1
                self.last_request_at = datetime.now(timezone.utc).isoformat()
                resp = await self._client.get(path, params=p)
                resp.raise_for_status()
                return resp.json()
            except httpx.HTTPStatusError as e:
                self.error_count += 1
                logger.warning(
                    "UTP API %s returned %s (attempt %d/%d)",
                    path, e.response.status_code, attempt + 1, self.max_retries,
                )
                if e.response.status_code in (429, 500, 502, 503, 504):
                    import asyncio
                    await asyncio.sleep(2 ** attempt)
                    last_exc = e
                    continue
                raise
            except httpx.RequestError as e:
                self.error_count += 1
                logger.warning(
                    "UTP API request error: %s (attempt %d/%d)",
                    e, attempt + 1, self.max_retries,
                )
                import asyncio
                await asyncio.sleep(2 ** attempt)
                last_exc = e
                continue
        raise last_exc or RuntimeError("Max retries exceeded")

    def _extract_items(self, data: dict | list) -> list[dict]:
        if isinstance(data, dict):
            return data.get("data", [])
        return data if isinstance(data, list) else []

    async def get_user(self) -> dict:
        cache_key = "utp:user"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        data = await self._get("/api/user")
        if self.cache:
            self.cache.set(cache_key, data, "user")
        return data

    async def search_by_tmdb(
        self, tmdb_id: int, tmdb_type: str = "movie"
    ) -> list[Torrent]:
        cache_key = f"utp:search:tmdb:{tmdb_id}:{tmdb_type}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        data = await self._get(
            "/api/torrents/filter",
            {"tmdbId": tmdb_id, "tmdbType": tmdb_type},
        )
        items = self._extract_items(data)
        result = [Torrent.from_api(item) for item in items]
        if self.cache:
            self.cache.set(cache_key, result, "search")
        return result

    async def search_by_imdb(self, imdb_id: int | str) -> list[Torrent]:
        """Search by IMDb ID (numeric, without 'tt' prefix)."""
        imdb_num = str(imdb_id).replace("tt", "")
        cache_key = f"utp:search:imdb:{imdb_num}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        data = await self._get("/api/torrents/filter", {"imdbId": imdb_num})
        items = self._extract_items(data)
        result = [Torrent.from_api(item) for item in items]
        if self.cache:
            self.cache.set(cache_key, result, "search")
        return result

    async def search_by_tvdb(self, tvdb_id: int | str) -> list[Torrent]:
        cache_key = f"utp:search:tvdb:{tvdb_id}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        data = await self._get("/api/torrents/filter", {"tvdbId": tvdb_id})
        items = self._extract_items(data)
        result = [Torrent.from_api(item) for item in items]
        if self.cache:
            self.cache.set(cache_key, result, "search")
        return result

    async def search_by_name(
        self,
        name: str,
        sort: str | None = None,
        direction: str = "desc",
        page: int = 1,
        per_page: int = 25,
    ) -> list[Torrent]:
        cache_key = f"utp:search:name:{name}:{sort}:{direction}:{page}:{per_page}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        params: dict = {"name": name, "page": page, "perPage": per_page}
        if sort:
            params["sort"] = sort
            params["direction"] = direction
        data = await self._get("/api/torrents/filter", params)
        items = self._extract_items(data)
        result = [Torrent.from_api(item) for item in items]
        if self.cache:
            self.cache.set(cache_key, result, "search")
        return result

    async def search(
        self,
        tmdb_id: int | None = None,
        imdb_id: int | str | None = None,
        tvdb_id: int | str | None = None,
        name: str | None = None,
        sort: str | None = None,
        direction: str = "desc",
        page: int = 1,
        per_page: int = 25,
        freeleech: bool | None = None,
        internal: bool | None = None,
    ) -> list[Torrent]:
        """Unified search with all available filters."""
        params: dict = {"page": page, "perPage": per_page}
        if tmdb_id:
            params["tmdbId"] = tmdb_id
        if imdb_id:
            params["imdbId"] = str(imdb_id).replace("tt", "")
        if tvdb_id:
            params["tvdbId"] = tvdb_id
        if name:
            params["name"] = name
        if sort:
            params["sort"] = sort
            params["direction"] = direction
        if freeleech is not None:
            params["freeleech"] = 1 if freeleech else 0
        if internal is not None:
            params["internal"] = 1 if internal else 0

        cache_key = f"utp:search:{hash(tuple(sorted(params.items())))}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        data = await self._get("/api/torrents/filter", params)
        items = self._extract_items(data)
        result = [Torrent.from_api(item) for item in items]
        if self.cache:
            self.cache.set(cache_key, result, "search")
        return result

    async def get_torrent(self, torrent_id: int | str) -> Torrent | None:
        """Get detailed info for a single torrent."""
        cache_key = f"utp:torrent:{torrent_id}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        try:
            data = await self._get(f"/api/torrents/{torrent_id}")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        # Detail endpoint returns {type, id, attributes}
        if isinstance(data, dict) and "attributes" in data:
            torrent = Torrent.from_api(data)
        elif isinstance(data, dict) and "data" in data:
            torrent = Torrent.from_api(data["data"])
        else:
            return None
        if self.cache:
            self.cache.set(cache_key, torrent, "torrent_detail")
        return torrent

    async def get_latest(self, per_page: int = 25) -> list[Torrent]:
        cache_key = f"utp:latest:{per_page}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        data = await self._get("/api/torrents", {"perPage": per_page})
        items = self._extract_items(data)
        result = [Torrent.from_api(item) for item in items]
        if self.cache:
            self.cache.set(cache_key, result, "search")
        return result

    def stats(self) -> dict:
        return {
            "request_count": self.request_count,
            "error_count": self.error_count,
            "last_request_at": self.last_request_at,
        }
