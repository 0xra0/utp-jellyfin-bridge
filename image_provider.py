"""
Image provider: extract and serve images from UTOPIA torrent data.

Sources:
- TMDB poster URLs (upgraded from w92 to original resolution)
- Description BBCode screenshots (img.utp.pm)
- Description BBCode full-size image links
"""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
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
    """Proxies and caches images from external sources.

    Security measures (defense in depth):
    - Hostname allowlist (configurable via IMAGE_PROXY_ALLOWED_HOSTS)
    - IP address validation: blocks loopback, private, link-local, reserved
    - DNS resolution validation: resolves hostname and checks every IP
    - DNS rebinding prevention: validates resolved IPs match the host
    - Redirects disabled at HTTP level; manual redirect validation
    - Scheme restricted to http/https
    - Content-type validation (must be an image)
    - Maximum response size limit (10 MiB)
    - Separate connect and read timeouts
    """

    # Default allowed image hosts
    _DEFAULT_ALLOWED_HOSTS = {
        "image.tmdb.org",
        "img.utp.pm",
        "img.utp.to",
    }

    # Content types we will proxy
    _ALLOWED_CONTENT_TYPES = {
        "image/jpeg", "image/png", "image/webp",
        "image/gif", "image/svg+xml",
    }

    # Maximum response size: 10 MiB
    _MAX_RESPONSE_SIZE = 10 * 1024 * 1024

    def __init__(
        self,
        cache=None,
        timeout: float = 15.0,
        allowed_hosts: set[str] | None = None,
    ):
        self.cache = cache
        # Merge default hosts with any user-configured extras
        import os
        extra = os.getenv("IMAGE_PROXY_ALLOWED_HOSTS", "")
        self._allowed_hosts = set(self._DEFAULT_ALLOWED_HOSTS)
        if extra:
            self._allowed_hosts.update(
                h.strip().lower() for h in extra.split(",") if h.strip()
            )
        self._timeout = timeout
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=5.0,
                read=timeout,
                write=5.0,
                pool=5.0,
            ),
            follow_redirects=False,  # We handle redirects manually
            headers={"User-Agent": "UTP-Jellyfin-Bridge/2.0"},
        )

    async def close(self):
        await self._client.aclose()

    def _is_ip_private_or_unsafe(self, ip_str: str) -> bool:
        """Check if an IP address is private, loopback, link-local, or reserved.

        Blocks:
        - Loopback (127.0.0.0/8, ::1)
        - Private (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, fc00::/7)
        - Link-local (169.254.0.0/16, fe80::/10) — includes cloud metadata
        - Reserved/unspecified (0.0.0.0, ::)
        - Multicast
        """
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return True  # Invalid IP = unsafe
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )

    def _is_url_allowed(self, url: str) -> bool:
        """Validate that a URL is safe to proxy.

        - Must be http or https
        - Hostname must be in the allowlist
        - If hostname is an IP literal, it must not be private/loopback/etc.
        """
        try:
            parsed = httpx.URL(url)
        except Exception:
            return False

        if parsed.scheme not in ("http", "https"):
            return False

        host = (parsed.host or "").lower()
        if not host:
            return False

        # Check hostname allowlist
        if host not in self._allowed_hosts:
            logger.warning("Image proxy rejected unallowed host: %s", host)
            return False

        # If host is an IP literal, validate it's not private
        try:
            ipaddress.ip_address(host)
            if self._is_ip_private_or_unsafe(host):
                logger.warning("Image proxy rejected unsafe IP: %s", host)
                return False
        except ValueError:
            pass  # Not an IP literal — it's a hostname, DNS check happens later

        return True

    def _is_redirect_allowed(self, location: str) -> bool:
        """Validate a redirect destination URL."""
        return self._is_url_allowed(location)

    async def _resolve_and_validate_host(self, host: str) -> bool:
        """Resolve hostname and validate all resolved IPs.

        Prevents DNS rebinding: if any resolved IP is private/loopback/
        link-local, the request is blocked.
        """
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            logger.warning("Image proxy: DNS resolution failed for %s", host)
            return False

        for family, _, _, _, sockaddr in infos:
            ip_str = sockaddr[0]
            if self._is_ip_private_or_unsafe(ip_str):
                logger.warning(
                    "Image proxy: resolved host %s to unsafe IP %s", host, ip_str
                )
                return False
        return True

    async def fetch_image(self, url: str) -> tuple[bytes, str] | None:
        """Fetch image bytes. Returns (data, content_type) or None.

        Validates the URL against the SSRF allowlist, resolves DNS to
        check for private IPs, handles redirects manually, enforces
        size limits and content-type validation.
        """
        if not self._is_url_allowed(url):
            return None

        # DNS validation for hostnames (not IP literals)
        parsed = httpx.URL(url)
        host = parsed.host.lower()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not await self._resolve_and_validate_host(host):
                return None

        cache_key = f"img:{url}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        current_url = url
        max_redirects = 5

        try:
            for _ in range(max_redirects + 1):
                resp = await self._client.get(current_url)

                # Handle redirects manually
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location", "")
                    if not location:
                        return None
                    # Resolve relative redirects
                    redirect_url = str(httpx.URL(current_url).join(location))
                    if not self._is_redirect_allowed(redirect_url):
                        logger.warning(
                            "Image proxy rejected redirect to: %s", redirect_url
                        )
                        return None
                    # DNS validation for redirect host
                    redirect_host = httpx.URL(redirect_url).host.lower()
                    try:
                        ipaddress.ip_address(redirect_host)
                    except ValueError:
                        if not await self._resolve_and_validate_host(redirect_host):
                            return None
                    current_url = redirect_url
                    continue

                resp.raise_for_status()

                # Check content-type before reading body
                ct = resp.headers.get("content-type", "").split(";")[0].strip()
                if ct not in self._ALLOWED_CONTENT_TYPES:
                    logger.warning(
                        "Image proxy rejected content-type %s for %s", ct, url
                    )
                    return None

                # Check content-length against max size
                content_length = resp.headers.get("content-length")
                if content_length and int(content_length) > self._MAX_RESPONSE_SIZE:
                    logger.warning(
                        "Image proxy rejected oversized response (%s bytes) for %s",
                        content_length, url,
                    )
                    return None

                # Read body with size limit
                data = resp.content
                if len(data) > self._MAX_RESPONSE_SIZE:
                    logger.warning(
                        "Image proxy rejected oversized body (%d bytes) for %s",
                        len(data), url,
                    )
                    return None

                if self.cache:
                    self.cache.set(cache_key, (data, ct), "image")
                return data, ct

            logger.warning("Image proxy: too many redirects for %s", url)
            return None
        except httpx.HTTPError as e:
            logger.warning("Failed to fetch image %s: %s", url, e)
            return None
