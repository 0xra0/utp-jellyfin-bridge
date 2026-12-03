"""
Integration manager for third-party *arr services and notifications.

All integrations are optional and independently enabled/disabled via env vars.
"""
from __future__ import annotations

import logging
import os
import httpx
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ServiceStatus:
    name: str
    available: bool
    url: str | None = None
    version: str | None = None
    error: str | None = None


class BaseIntegration:
    """Base class for *arr API integrations."""

    def __init__(
        self,
        url: str | None,
        api_key: str | None,
        name: str,
        timeout: float = 15.0,
    ):
        self.url = url.rstrip("/") if url else None
        self.api_key = api_key
        self.name = name
        self.enabled = bool(url and api_key)
        self._client: httpx.AsyncClient | None = None
        if self.enabled:
            self._client = httpx.AsyncClient(
                base_url=self.url,
                headers={"X-Api-Key": api_key} if api_key else {},
                timeout=timeout,
            )

    async def close(self):
        if self._client:
            await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict | list | None:
        if not self.enabled:
            return None
        try:
            resp = await self._client.get(path, params=params)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as e:
            logger.warning("%s API error: %s", self.name, e)
            return None

    async def _post(self, path: str, json_data: dict) -> dict | None:
        if not self.enabled:
            return None
        try:
            resp = await self._client.post(path, json=json_data)
            resp.raise_for_status()
            if resp.text:
                return resp.json()
            return {}
        except httpx.HTTPError as e:
            logger.warning("%s API error: %s", self.name, e)
            return None

    async def check_status(self) -> ServiceStatus:
        if not self.enabled:
            return ServiceStatus(name=self.name, available=False)
        result = await self._get("/api/v3/system/status")
        if result:
            return ServiceStatus(
                name=self.name,
                available=True,
                url=self.url,
                version=result.get("version"),
            )
        return ServiceStatus(
            name=self.name, available=False, url=self.url,
            error="Cannot reach API",
        )


class RadarrIntegration(BaseIntegration):
    """Radarr movie management integration."""

    def __init__(self, url: str | None, api_key: str | None):
        super().__init__(url, api_key, "Radarr")

    async def get_movies(self) -> list[dict]:
        return await self._get("/api/v3/movie") or []

    async def lookup_movie(self, tmdb_id: int) -> list[dict]:
        return await self._get(
            "/api/v3/movie/lookup", {"term": f"tmdb:{tmdb_id}"}
        ) or []

    async def add_movie(self, tmdb_id: int, quality_profile_id: int = 1) -> dict | None:
        lookup = await self.lookup_movie(tmdb_id)
        if not lookup:
            return None
        movie = lookup[0]
        movie["qualityProfileId"] = quality_profile_id
        movie["monitored"] = True
        movie["addOptions"] = {"searchForMovie": True}
        return await self._post("/api/v3/movie", movie)

    async def get_quality_profiles(self) -> list[dict]:
        return await self._get("/api/v3/qualityProfile") or []


class SonarrIntegration(BaseIntegration):
    """Sonarr TV show management integration."""

    def __init__(self, url: str | None, api_key: str | None):
        super().__init__(url, api_key, "Sonarr")

    async def get_series(self) -> list[dict]:
        return await self._get("/api/v3/series") or []

    async def lookup_series(self, tvdb_id: int) -> list[dict]:
        return await self._get(
            "/api/v3/series/lookup", {"term": f"tvdb:{tvdb_id}"}
        ) or []

    async def add_series(
        self, tvdb_id: int, quality_profile_id: int = 1
    ) -> dict | None:
        lookup = await self.lookup_series(tvdb_id)
        if not lookup:
            return None
        series = lookup[0]
        series["qualityProfileId"] = quality_profile_id
        series["monitored"] = True
        series["addOptions"] = {"searchForMissingEpisodes": True}
        return await self._post("/api/v3/series", series)

    async def get_quality_profiles(self) -> list[dict]:
        return await self._get("/api/v3/qualityProfile") or []


class ProwlarrIntegration(BaseIntegration):
    """Prowlarr indexer management integration."""

    def __init__(self, url: str | None, api_key: str | None):
        super().__init__(url, api_key, "Prowlarr")

    async def get_indexers(self) -> list[dict]:
        return await self._get("/api/v1/indexer") or []

    async def search(self, query: str, categories: list[int] | None = None) -> list[dict]:
        params: dict = {"query": query, "type": "search"}
        if categories:
            params["categories"] = categories
        result = await self._get("/api/v1/search", params)
        return result or []

    async def check_status(self) -> ServiceStatus:
        """Prowlarr uses /api/v1/system/status (not the v3 *arr path)."""
        if not self.enabled:
            return ServiceStatus(name=self.name, available=False)
        try:
            resp = await self._client.get("/api/v1/system/status")
            if resp.status_code in (401, 403):
                return ServiceStatus(
                    name=self.name, available=False, url=self.url,
                    error="Unauthorized — check API key",
                )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("invalid status response")
            return ServiceStatus(
                name=self.name, available=True, url=self.url,
                version=data.get("version"),
            )
        except httpx.TimeoutException:
            return ServiceStatus(
                name=self.name, available=False, url=self.url, error="Timeout",
            )
        except httpx.HTTPError as e:
            logger.warning("Prowlarr status check failed: %s", e)
            return ServiceStatus(
                name=self.name, available=False, url=self.url, error=str(e),
            )
        except (ValueError, TypeError) as e:
            logger.warning("Prowlarr status returned invalid data: %s", e)
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Invalid response",
            )


class SeerrIntegration(BaseIntegration):
    """Seerr request management integration.

    Uses /api/v1/status for health checks (Seerr-specific endpoint,
    not the /api/v3/system/status used by *arr services).
    """

    def __init__(self, url: str | None, api_key: str | None):
        super().__init__(url, api_key, "Seerr")

    async def get_requests(self) -> list[dict]:
        return await self._get("/api/v1/request") or []

    async def check_status(self) -> ServiceStatus:
        """Check Seerr status using its dedicated /api/v1/status endpoint."""
        if not self.enabled:
            return ServiceStatus(name=self.name, available=False)
        try:
            resp = await self._client.get("/api/v1/status")
            if resp.status_code == 401:
                return ServiceStatus(
                    name=self.name, available=False, url=self.url,
                    error="Unauthorized — check API key",
                )
            if resp.status_code == 404:
                return ServiceStatus(
                    name=self.name, available=False, url=self.url,
                    error="Status endpoint not found",
                )
            resp.raise_for_status()
            data = resp.json()
            return ServiceStatus(
                name=self.name, available=True, url=self.url,
                version=data.get("version"),
            )
        except httpx.TimeoutException:
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Timeout",
            )
        except httpx.HTTPError as e:
            logger.warning("Seerr status check failed: %s", e)
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Cannot reach API",
            )


class BazarrIntegration(BaseIntegration):
    """Bazarr subtitle management integration.

    Bazarr API v1 uses /api/subtitles and /api/episodes/subtitles/missing.
    """

    def __init__(self, url: str | None, api_key: str | None):
        super().__init__(url, api_key, "Bazarr")

    async def get_subtitles(self, series_id: str | None = None) -> list[dict]:
        params = {}
        if series_id:
            params["seriesid"] = series_id
        result = await self._get("/api/subtitles", params)
        return result.get("data", []) if isinstance(result, dict) else (result or [])

    async def get_missing_subtitles(self) -> list[dict]:
        result = await self._get("/api/episodes/subtitles/missing")
        return result.get("data", []) if isinstance(result, dict) else (result or [])

    async def check_status(self) -> ServiceStatus:
        """Check Bazarr status using /api/system/status."""
        if not self.enabled:
            return ServiceStatus(name=self.name, available=False)
        try:
            resp = await self._client.get("/api/system/status")
            if resp.status_code == 401:
                return ServiceStatus(
                    name=self.name, available=False, url=self.url,
                    error="Unauthorized — check API key",
                )
            resp.raise_for_status()
            data = resp.json()
            return ServiceStatus(
                name=self.name, available=True, url=self.url,
                version=data.get("data", {}).get("bazarr_version") if isinstance(data, dict) else None,
            )
        except httpx.TimeoutException:
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Timeout",
            )
        except httpx.HTTPError as e:
            logger.warning("Bazarr status check failed: %s", e)
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Cannot reach API",
            )


class NtfyIntegration:
    """ntfy push notification integration."""

    def __init__(self, url: str | None, topic: str | None, token: str | None = None):
        self.url = url.rstrip("/") if url else None
        self.topic = topic
        self.token = token
        self.enabled = bool(url and topic)
        self._client = httpx.AsyncClient(timeout=10.0) if self.enabled else None
        self.name = "ntfy"

    async def close(self):
        if self._client:
            await self._client.aclose()

    async def send(
        self,
        title: str,
        message: str,
        priority: str = "default",
        tags: str | None = None,
    ) -> bool:
        if not self.enabled:
            return False
        try:
            headers = {"Title": title}
            if priority:
                headers["Priority"] = priority
            if tags:
                headers["Tags"] = tags
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"

            resp = await self._client.post(
                f"{self.url}/{self.topic}",
                content=message,
                headers=headers,
            )
            return resp.status_code == 200
        except httpx.HTTPError as e:
            logger.warning("ntfy error: %s", e)
            return False

    async def check_status(self) -> ServiceStatus:
        """Check ntfy by sending a lightweight request to the topic.

        ntfy has no dedicated health endpoint, so we do a GET on the
        topic which returns 200 if the server is reachable.
        """
        if not self.enabled:
            return ServiceStatus(name=self.name, available=False)
        try:
            resp = await self._client.get(f"{self.url}/{self.topic}/json")
            if resp.status_code in (200, 400):
                # 200 = ok, 400 = bad params but server is up
                return ServiceStatus(
                    name=self.name, available=True, url=self.url,
                )
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error=f"HTTP {resp.status_code}",
            )
        except httpx.TimeoutException:
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Timeout",
            )
        except httpx.HTTPError as e:
            logger.warning("ntfy status check failed: %s", e)
            return ServiceStatus(
                name=self.name, available=False, url=self.url,
                error="Cannot reach server",
            )


class IntegrationManager:
    """Manages all optional integrations."""

    def __init__(self):
        self.radarr = RadarrIntegration(
            os.getenv("RADARR_URL"), os.getenv("RADARR_API_KEY")
        )
        self.sonarr = SonarrIntegration(
            os.getenv("SONARR_URL"), os.getenv("SONARR_API_KEY")
        )
        self.prowlarr = ProwlarrIntegration(
            os.getenv("PROWLARR_URL"), os.getenv("PROWLARR_API_KEY")
        )
        self.seerr = SeerrIntegration(
            os.getenv("SEERR_URL"), os.getenv("SEERR_API_KEY")
        )
        self.bazarr = BazarrIntegration(
            os.getenv("BAZARR_URL"), os.getenv("BAZARR_API_KEY")
        )
        self.ntfy = NtfyIntegration(
            os.getenv("NTFY_URL"),
            os.getenv("NTFY_TOPIC"),
            os.getenv("NTFY_TOKEN"),
        )

    @property
    def all(self) -> list:
        return [
            self.radarr, self.sonarr, self.prowlarr,
            self.seerr, self.bazarr, self.ntfy,
        ]

    async def close(self):
        for integration in self.all:
            await integration.close()

    async def check_all(self) -> list[ServiceStatus]:
        statuses = []
        for integration in self.all:
            if hasattr(integration, "check_status"):
                statuses.append(await integration.check_status())
            else:
                statuses.append(
                    ServiceStatus(name=integration.name, available=False)
                )
        return statuses

    def status_summary(self) -> dict:
        return {
            i.name: {
                "enabled": i.enabled,
                "url": getattr(i, "url", None),
            }
            for i in self.all
        }
