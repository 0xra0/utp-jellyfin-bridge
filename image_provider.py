"""
Image provider: extract and serve images from UTOPIA torrent data.

Sources:
- TMDB poster URLs (upgraded from w92 to original resolution)
- Description BBCode screenshots (img.utp.pm)
- Description BBCode full-size image links
"""
from __future__ import annotations

import logging
import re
import httpx
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class TorrentImage:
    url: str
    type: str  # "poster", "screenshot", "backdrop"
    source: str  # "tmdb", "utp_description"
    width: int | None = None
    height: int | None = None
    is_thumbnail: bool = False
    full_url: str | None = None  # For thumbnails, the full-size URL


# BBCode patterns
_IMG_TAG_RE = re.compile(r"\[img\](.*?)\[/img\]", re.IGNORECASE)
_URL_IMG_RE = re.compile(
    r"\[url=(.*?)\]\[img\](.*?)\[/img\]\[/url\]", re.IGNORECASE
)
_URL_RE = re.compile(r"\[url=(.*?)\]", re.IGNORECASE)

# TMDB poster URL pattern
_TMDB_POSTER_RE = re.compile(
    r"https?://image\.tmdb\.org/t/p/(w\d+|original)/(.+)"
)


def upgrade_tmdb_poster(url: str, size: str = "original") -> str:
    """Upgrade a TMDB poster URL to a larger size.

    Sizes: w92, w154, w185, w342, w500, w780, original
    """
    if not url or "image.tmdb.org" not in url:
        return url
    m = _TMDB_POSTER_RE.match(url)
    if m:
        return f"https://image.tmdb.org/t/p/{size}/{m.group(2)}"
    return url


def extract_description_images(description: str) -> list[TorrentImage]:
    """Extract all images from a BBCode torrent description.

    Handles:
    - [url=FULL][img]THUMB[/img][/url] — screenshot with thumbnail + full link
    - [img]URL[/img] — standalone image (usually full-size poster/banner)
    """
    images: list[TorrentImage] = []
    seen: set[str] = set()

    # First: [url=FULL][img]THUMB[/img][/url] pairs
    for full, thumb in _URL_IMG_RE.findall(description):
        if thumb not in seen:
            is_thumb = ".md." in thumb or thumb != full
            images.append(TorrentImage(
                url=thumb,
                type="screenshot",
                source="utp_description",
                is_thumbnail=is_thumb,
                full_url=full if is_thumb else None,
            ))
            seen.add(thumb)
        if full not in seen and full != thumb:
            # Don't add full URL separately — it's linked from thumbnail
            seen.add(full)

    # Then: standalone [img] tags not inside [url]
    # Remove URL+IMG pairs first to avoid double-matching
    cleaned = _URL_IMG_RE.sub("", description)
    for url in _IMG_TAG_RE.findall(cleaned):
        if url not in seen:
            img_type = "screenshot"
            # First standalone image is often a poster/banner
            if not images:
                img_type = "backdrop"
            images.append(TorrentImage(
                url=url,
                type=img_type,
                source="utp_description",
                is_thumbnail=False,
            ))
            seen.add(url)

    return images


def get_torrent_images(torrent) -> dict[str, list[TorrentImage]]:
    """Extract all available images from a Torrent object.

    Returns dict with keys: "posters", "screenshots", "backdrops"
    """
    result: dict[str, list[TorrentImage]] = {
        "posters": [],
        "screenshots": [],
        "backdrops": [],
    }

    # Poster from meta (TMDB)
    if torrent.poster:
        result["posters"].append(TorrentImage(
            url=upgrade_tmdb_poster(torrent.poster, "w500"),
            type="poster",
            source="tmdb",
            full_url=upgrade_tmdb_poster(torrent.poster, "original"),
        ))

    # Screenshots from description
    if torrent.description:
        desc_images = extract_description_images(torrent.description)
        for img in desc_images:
            if img.type == "backdrop":
                result["backdrops"].append(img)
            else:
                result["screenshots"].append(img)

    return result


class ImageProvider:
    """Proxies and caches images from external sources."""

    def __init__(self, cache=None, timeout: float = 15.0):
        self.cache = cache
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "UTP-Jellyfin-Bridge/2.0"},
        )

    async def close(self):
        await self._client.aclose()

    async def fetch_image(self, url: str) -> tuple[bytes, str] | None:
        """Fetch image bytes. Returns (data, content_type) or None."""
        cache_key = f"img:{url}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
            data = resp.content
            ct = resp.headers.get("content-type", "image/jpeg")
            if self.cache:
                self.cache.set(cache_key, (data, ct), "image")
            return data, ct
        except httpx.HTTPError as e:
            logger.warning("Failed to fetch image %s: %s", url, e)
            return None
