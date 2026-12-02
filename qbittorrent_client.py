"""
qBittorrent WebUI API client.
"""
from __future__ import annotations

import logging
import httpx
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class QBittorrentTorrent:
    hash: str
    name: str
    state: str
    progress: float
    size: int
    downloaded: int
    uploaded: int
    ratio: float
    download_speed: int
    upload_speed: int
    eta: int
    save_path: str
    category: str
    added_on: int
    completion_on: int | None

    @classmethod
    def from_api(cls, data: dict) -> "QBittorrentTorrent":
        return cls(
            hash=data.get("hash", ""),
            name=data.get("name", ""),
            state=data.get("state", ""),
            progress=data.get("progress", 0.0),
            size=data.get("size", 0),
            downloaded=data.get("downloaded", 0),
            uploaded=data.get("uploaded", 0),
            ratio=data.get("ratio", 0.0),
            download_speed=data.get("dlspeed", 0),
            upload_speed=data.get("upspeed", 0),
            eta=data.get("eta", 0),
            save_path=data.get("save_path", ""),
            category=data.get("category", ""),
            added_on=data.get("added_on", 0),
            completion_on=data.get("completion_on"),
        )


class QBittorrentClient:
    """Async client for qBittorrent WebUI API."""

    def __init__(
        self,
        url: str = "http://127.0.0.1:8082",
        username: str = "admin",
        password: str = "adminadmin",
        timeout: float = 15.0,
    ):
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self._client = httpx.AsyncClient(
            base_url=self.url, timeout=timeout,
            limits=httpx.Limits(
                max_connections=10,
                max_keepalive_connections=3,
            ),
        )
        self._sid: str | None = None
        self.enabled = True

    async def close(self):
        await self._client.aclose()

    async def _login(self) -> bool:
        try:
            resp = await self._client.post(
                "/api/v2/auth/login",
                data={
                    "username": self.username,
                    "password": self.password,
                },
            )
            if resp.status_code == 200:
                # SID cookie is set automatically
                self._sid = resp.cookies.get("SID")
                if self._sid:
                    self._client.cookies.set("SID", self._sid)
                logger.info("qBittorrent authenticated")
                return True
            logger.warning("qBittorrent auth failed: %s", resp.status_code)
            return False
        except httpx.HTTPError as e:
            logger.warning("qBittorrent auth error: %s", e)
            return False

    async def _request(
        self, method: str, path: str, **kwargs
    ) -> httpx.Response:
        if not self._sid:
            await self._login()
        resp = await self._client.request(method, path, **kwargs)
        if resp.status_code == 403:
            # Session expired, re-login
            await self._login()
            resp = await self._client.request(method, path, **kwargs)
        return resp

    async def get_version(self) -> str | None:
        try:
            resp = await self._request("GET", "/api/v2/app/version")
            if resp.status_code == 200:
                return resp.text.strip()
        except httpx.HTTPError:
            pass
        return None

    async def get_torrents(
        self, category: str | None = None, filter_: str | None = None
    ) -> list[QBittorrentTorrent]:
        params: dict = {}
        if category:
            params["category"] = category
        if filter_:
            params["filter"] = filter_
        resp = await self._request(
            "GET", "/api/v2/torrents/info", params=params
        )
        resp.raise_for_status()
        return [QBittorrentTorrent.from_api(t) for t in resp.json()]

    async def add_torrent(
        self,
        urls: str | None = None,
        torrent_data: bytes | None = None,
        save_path: str | None = None,
        category: str | None = None,
        paused: bool = False,
    ) -> bool:
        """Add a torrent by URL or by raw .torrent data."""
        data: dict = {}
        if save_path:
            data["savepath"] = save_path
        if category:
            data["category"] = category
        if paused:
            data["paused"] = "true"

        if torrent_data:
            files = {"torrents": ("torrent.torrent", torrent_data)}
            resp = await self._request(
                "POST", "/api/v2/torrents/add", data=data, files=files
            )
        elif urls:
            data["urls"] = urls
            resp = await self._request(
                "POST", "/api/v2/torrents/add", data=data
            )
        else:
            return False

        return resp.status_code == 200 and "Ok" in resp.text

    async def add_torrent_from_url(
        self,
        download_url: str,
        save_path: str = "/data/Movies",
        category: str = "utp-bridge",
        paused: bool = False,
    ) -> bool:
        """Add a torrent from a download URL (e.g., utp.to download link)."""
        return await self.add_torrent(
            urls=download_url,
            save_path=save_path,
            category=category,
            paused=paused,
        )

    async def get_torrent_properties(self, torrent_hash: str) -> dict | None:
        resp = await self._request(
            "GET",
            "/api/v2/torrents/properties",
            params={"hash": torrent_hash},
        )
        if resp.status_code == 200:
            return resp.json()
        return None

    async def pause_torrent(self, torrent_hash: str) -> bool:
        resp = await self._request(
            "POST",
            "/api/v2/torrents/pause",
            data={"hashes": torrent_hash},
        )
        return resp.status_code == 200

    async def resume_torrent(self, torrent_hash: str) -> bool:
        resp = await self._request(
            "POST",
            "/api/v2/torrents/resume",
            data={"hashes": torrent_hash},
        )
        return resp.status_code == 200

    async def delete_torrent(
        self, torrent_hash: str, delete_files: bool = False
    ) -> bool:
        resp = await self._request(
            "POST",
            "/api/v2/torrents/delete",
            data={
                "hashes": torrent_hash,
                "deleteFiles": "true" if delete_files else "false",
            },
        )
        return resp.status_code == 200

    async def get_categories(self) -> list[str]:
        resp = await self._request("GET", "/api/v2/torrents/categories")
        if resp.status_code == 200:
            return list(resp.json().keys())
        return []

    async def add_category(self, name: str, save_path: str = "") -> bool:
        resp = await self._request(
            "POST",
            "/api/v2/torrents/createCategory",
            data={"category": name, "savePath": save_path},
        )
        return resp.status_code == 200

    async def is_available(self) -> bool:
        version = await self.get_version()
        return version is not None

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "url": self.url,
            "authenticated": self._sid is not None,
        }
