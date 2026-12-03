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
import httpcore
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


class _NullConnection:
    """Connection stand-in for injected/mock responses with no real socket."""

    async def aclose(self) -> None:
        return None


class _PinnedResponse:
    """Owns a pinned connection and its response stream until ``aclose()``.

    ``status``/``headers``/``stream`` preserve the existing ``_request``
    contract; ``aclose()`` is the single reliable cleanup path for both the
    stream and the connection, including on redirects and failures.
    """

    def __init__(self, status, headers, stream, connection):
        self.status = status
        self.headers = headers
        self.stream = stream
        self._connection = connection
        self._closed = False

    def __iter__(self):
        # Preserve the existing (status, headers, body) unpacking contract.
        return iter((self.status, self.headers, self.stream))

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            aclose = getattr(self.stream, "aclose", None)
            if aclose:
                await aclose()
            else:
                close = getattr(self.stream, "close", None)
                if close:
                    close()
        finally:
            await self._connection.aclose()


class _PinnedIPBackend:
    """httpcore network backend that dials a pre-validated IP address.

    ``connect_tcp`` ignores the hostname supplied by httpcore and connects to
    ``pinned_ip`` instead. The origin (and therefore TLS SNI and certificate
    hostname verification) remains the original hostname.
    """

    def __init__(self, pinned_ip: str, delegate=None):
        self.pinned_ip = pinned_ip
        self._delegate = delegate or httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        return await self._delegate.connect_tcp(
            host=self.pinned_ip,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._delegate.connect_unix_socket(
            path=path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds):
        return await self._delegate.sleep(seconds)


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
        """Reject every address that is not globally routable.

        ``ipaddress`` tracks the IANA special-purpose registry, so
        ``is_global`` covers private, loopback, link-local, shared address
        space (100.64/10), benchmarking (198.18/15), documentation, reserved
        and multicast ranges, plus IPv4-mapped IPv6 addresses — cases that
        the previous field-by-field check missed.
        """
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return True  # Invalid IP = unsafe
        # is_global excludes private/loopback/link-local/shared/reserved/
        # mapped addresses, but multicast and unspecified addresses report
        # is_global=True on some Python versions — reject them explicitly.
        return not ip.is_global or ip.is_multicast or ip.is_unspecified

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

    async def _resolve_and_validate_host(self, host: str) -> list[str]:
        """Resolve hostname and return all validated IPs (or [] if unsafe).

        Every DNS record must be safe: a single private/loopback answer blocks
        the request. The returned IPs are the exact ones the connection will
        use, so DNS cannot be re-resolved between check and use.
        """
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            logger.warning("Image proxy: DNS resolution failed for %s", host)
            return []

        ips: list[str] = []
        for family, _, _, _, sockaddr in infos:
            ip_str = str(sockaddr[0])
            if self._is_ip_private_or_unsafe(ip_str):
                logger.warning(
                    "Image proxy: resolved host %s to unsafe IP %s", host, ip_str
                )
                return []
            if ip_str not in ips:
                ips.append(ip_str)
        return ips

    async def _request(self, url: str, pinned_ip: str):
        """Perform a request connected to ``pinned_ip`` with original TLS SNI.

        Returns a ``_PinnedResponse`` whose ``aclose()`` closes both the
        response stream and the connection. ``handle_async_request`` is used
        instead of ``request`` because the latter eagerly reads and closes
        the body, defeating streaming and the size cap.
        """
        parsed = httpx.URL(url)
        host = parsed.host
        scheme = parsed.scheme
        port = parsed.port or (443 if scheme == "https" else 80)
        origin = httpcore.Origin(scheme=scheme.encode(), host=host.encode(), port=port)
        connection = httpcore.AsyncHTTPConnection(
            origin=origin,
            network_backend=_PinnedIPBackend(pinned_ip),
            retries=0,
        )
        path = parsed.raw_path.decode("ascii")
        # A path-only URL has no scheme/host for httpcore to derive an origin
        # from, so supply the same origin the connection was created with.
        request_url = httpcore.URL(
            scheme=scheme.encode(), host=host.encode(), port=port,
            target=path.encode("ascii"),
        )
        response = None
        try:
            response = await connection.handle_async_request(
                httpcore.Request(
                    "GET", request_url,
                    headers={"Host": host, "User-Agent": "UTP-Jellyfin-Bridge/2.0"},
                    extensions={"timeout": {
                        "connect": 5.0, "read": self._timeout,
                        "write": 5.0, "pool": 5.0,
                    }},
                )
            )
            # Explicit Host is required because handle_async_request bypasses
            # the header-normalization that request() performs.
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in response.headers
            }
            return _PinnedResponse(response.status, headers, response.stream, connection)
        except BaseException:
            # Never leak a connection when the request itself fails. Do not
            # swallow cancellation: re-raise after cleanup.
            await connection.aclose()
            raise

    async def _pinned_ips(self, host: str, url: str) -> list[str]:
        """Resolve a hostname, or return the literal IP for an IP-literal URL."""
        try:
            ipaddress.ip_address(host)
            return [host]
        except ValueError:
            return await self._resolve_and_validate_host(host)

    async def fetch_image(self, url: str) -> tuple[bytes, str] | None:
        """Fetch image bytes. Returns (data, content_type) or None.

        Every hop is pinned to previously validated IPs (no TOCTOU DNS
        rebinding), redirects are validated, and the body is streamed with a
        hard 10 MiB cap.
        """
        if not self._is_url_allowed(url):
            return None

        cache_key = f"img:{url}"
        if self.cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        current_url = url
        max_redirects = 5

        for hop in range(max_redirects + 1):
            response = None
            try:
                parsed = httpx.URL(current_url)
                pinned_ips = await self._pinned_ips(parsed.host, current_url)
                if not pinned_ips:
                    return None

                # The first validated IP is the one we connect to. Working
                # through the rest on failure would add retry complexity; a
                # single validated IP is sufficient for image fetching.
                raw = await self._request(current_url, pinned_ips[0])
                # Normalize the return value so cleanup is uniform: real
                # requests return a _PinnedResponse, tests/injected clients
                # may return a plain (status, headers, body) tuple.
                if isinstance(raw, tuple):
                    response = _PinnedResponse(raw[0], raw[1], raw[2], _NullConnection())
                else:
                    response = raw  # already owns its cleanup (e.g. _PinnedResponse)
                status, headers, body = response

                if status in (301, 302, 303, 307, 308):
                    if hop == max_redirects:
                        logger.warning("Image proxy: too many redirects for %s", url)
                        return None
                    location = headers.get("location", "")
                    if not location:
                        return None
                    redirect_url = str(httpx.URL(current_url).join(location))
                    if not self._is_redirect_allowed(redirect_url):
                        logger.warning(
                            "Image proxy rejected redirect to: %s", redirect_url
                        )
                        return None
                    current_url = redirect_url
                    continue

                if status < 200 or status >= 300:
                    return None

                ct = headers.get("content-type", "").split(";")[0].strip()
                if ct not in self._ALLOWED_CONTENT_TYPES:
                    logger.warning(
                        "Image proxy rejected content-type %s for %s", ct, url
                    )
                    return None

                # Malformed/missing Content-Length is safe to ignore: the
                # streaming cap below is authoritative.
                content_length = headers.get("content-length")
                if content_length and content_length.isdigit() \
                        and int(content_length) > self._MAX_RESPONSE_SIZE:
                    logger.warning(
                        "Image proxy rejected oversized response (%s bytes) for %s",
                        content_length, url,
                    )
                    return None

                # Stream and stop immediately when over the limit.
                collected: list[bytes] = []
                total = 0
                if isinstance(body, bytes):
                    collected, total = [body], len(body)
                else:
                    async for chunk in body:
                        total += len(chunk)
                        if total > self._MAX_RESPONSE_SIZE:
                            logger.warning(
                                "Image proxy rejected oversized body for %s", url
                            )
                            return None
                        collected.append(bytes(chunk))
                data = b"".join(collected)
                if len(data) > self._MAX_RESPONSE_SIZE:
                    return None

                if self.cache:
                    self.cache.set(cache_key, (data, ct), "image")
                return data, ct
            except (httpx.HTTPError, httpcore.NetworkError,
                    httpcore.ProtocolError, httpcore.TimeoutException,
                    OSError, ValueError) as e:
                logger.warning("Failed to fetch image %s: %s", url, e)
                return None
            finally:
                # Single ownership point: every response (success, redirect,
                # error, oversize, timeout) releases its stream and connection.
                # Cancellation (BaseException) still propagates after cleanup.
                if response is not None:
                    await response.aclose()

        logger.warning("Image proxy: too many redirects for %s", url)
        return None
