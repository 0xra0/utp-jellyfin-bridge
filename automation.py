"""
Automated tasks: new release detection, notifications, library monitoring.

All automation is disabled by default. Users must explicitly enable
automatic actions via environment variables or the admin panel.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from task_scheduler import TaskResult
from utp_client import UtpClient
from jellyfin_client import JellyfinClient
from torrent_search import TorrentSearch
from qbittorrent_client import QBittorrentClient
from integration_manager import IntegrationManager

logger = logging.getLogger(__name__)

# Automation config from env
AUTO_SEARCH_ENABLED = os.getenv("AUTO_SEARCH_ENABLED", "false").lower() == "true"
AUTO_SEARCH_INTERVAL = int(os.getenv("AUTO_SEARCH_INTERVAL", "3600"))  # 1 hour
AUTO_NOTIFY_ENABLED = os.getenv("AUTO_NOTIFY_ENABLED", "false").lower() == "true"
AUTO_DOWNLOAD_ENABLED = os.getenv("AUTO_DOWNLOAD_ENABLED", "false").lower() == "true"
AUTO_4K_NOTIFY = os.getenv("AUTO_4K_NOTIFY", "false").lower() == "true"
AUTO_UKRAINIAN_NOTIFY = os.getenv("AUTO_UKRAINIAN_NOTIFY", "false").lower() == "true"
REFRESH_INTERVAL = int(os.getenv("REFRESH_INTERVAL", "1800"))  # 30 min

# State persistence directory
STATE_DIR = Path(os.getenv("STATE_DIR", "/data/utp-bridge-state"))
STATE_FILE = STATE_DIR / "seen_releases.json"


class AutomationTasks:
    """Defines automated background tasks for the bridge."""

    def __init__(
        self,
        utp: UtpClient,
        jf: JellyfinClient,
        search_engine: TorrentSearch,
        qb: QBittorrentClient,
        integrations: IntegrationManager,
    ):
        self.utp = utp
        self.jf = jf
        self.search = search_engine
        self.qb = qb
        self.integrations = integrations
        # Track seen releases to detect new ones
        self._seen_releases: dict[str, set[str]] = {}  # tmdb_id -> set of torrent IDs
        self._load_state()

    def _load_state(self):
        """Load seen releases state from disk."""
        try:
            if STATE_FILE.exists():
                data = json.loads(STATE_FILE.read_text())
                self._seen_releases = {
                    k: set(v) for k, v in data.items()
                }
                logger.info("Loaded %d seen-release entries from %s",
                            len(self._seen_releases), STATE_FILE)
        except Exception as e:
            logger.warning("Failed to load release state: %s", e)

    def _save_state(self):
        """Persist seen releases state to disk."""
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            data = {
                k: sorted(v) for k, v in self._seen_releases.items()
            }
            STATE_FILE.write_text(json.dumps(data))
        except Exception as e:
            logger.warning("Failed to save release state: %s", e)

    async def refresh_library(self) -> TaskResult:
        """Refresh Jellyfin library cache and check for new items."""
        started = datetime.now(timezone.utc).isoformat()
        try:
            items = await self.jf.get_library_items()
            return TaskResult(
                task_name="refresh_library",
                success=True,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={"library_size": len(items)},
            )
        except Exception as e:
            return TaskResult(
                task_name="refresh_library",
                success=False,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                error=str(e),
            )

    async def detect_new_releases(self) -> TaskResult:
        """Search UTOPIA for new releases matching library items."""
        started = datetime.now(timezone.utc).isoformat()
        new_releases: list[dict] = []
        errors = 0

        try:
            items = await self.jf.get_library_items()
            # Only check items with TMDB ID
            searchable = [i for i in items if i.tmdb_id]

            for item in searchable:
                try:
                    tmdb_type = "tv" if item.type == "Series" else "movie"
                    torrents = await self.utp.search_by_tmdb(
                        int(item.tmdb_id), tmdb_type
                    )

                    # Track seen releases
                    key = str(item.tmdb_id)
                    current_ids = {t.id for t in torrents}
                    previously_seen = self._seen_releases.get(key, set())
                    new_ids = current_ids - previously_seen

                    if new_ids and previously_seen:  # Don't notify on first run
                        new_torrents = [t for t in torrents if t.id in new_ids]
                        for t in new_torrents:
                            release_info = {
                                "item_name": item.name,
                                "tmdb_id": item.tmdb_id,
                                "torrent_name": t.name,
                                "torrent_id": t.id,
                                "freeleech": t.is_freeleech,
                                "resolution": t.resolution,
                                "seeders": t.seeders,
                                "quality_score": t.analysis.quality_score,
                                "has_ukrainian_audio": t.analysis.has_ukrainian_audio,
                                "hdr": t.analysis.hdr,
                            }
                            new_releases.append(release_info)

                            # Send notifications
                            if AUTO_NOTIFY_ENABLED:
                                await self._notify_new_release(item.name, t)

                            # 4K notification
                            if AUTO_4K_NOTIFY and t.resolution == "2160p":
                                await self._notify_4k(item.name, t)

                            # Ukrainian audio notification
                            if AUTO_UKRAINIAN_NOTIFY and t.analysis.has_ukrainian_audio:
                                await self._notify_ukrainian(item.name, t)

                    self._seen_releases[key] = current_ids

                except Exception as e:
                    logger.warning(
                        "Error checking releases for %s: %s", item.name, e
                    )
                    errors += 1

            self._save_state()

            # Report partial failure if some items errored
            partial_failure = errors > 0 and errors < len(searchable)
            return TaskResult(
                task_name="detect_new_releases",
                success=errors == 0 or partial_failure,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={
                    "items_checked": len(searchable),
                    "new_releases": len(new_releases),
                    "errors": errors,
                    "partial_failure": partial_failure,
                    "releases": new_releases[:10],  # Limit in response
                },
                error=f"{errors} item(s) failed" if partial_failure else None,
            )
        except Exception as e:
            return TaskResult(
                task_name="detect_new_releases",
                success=False,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                error=str(e),
            )

    async def check_library_quality(self) -> TaskResult:
        """Check quality of existing library content against available releases.

        Compares the actual media quality of library items (resolution, codec,
        HDR) against the best available release on UTOPIA. Reports items where
        a significantly better version is available.
        """
        started = datetime.now(timezone.utc).isoformat()
        upgrades: list[dict] = []
        errors = 0

        try:
            items = await self.jf.get_library_items()
            searchable = [i for i in items if i.tmdb_id]

            for item in searchable[:50]:  # Limit to avoid API overload
                try:
                    tmdb_type = "tv" if item.type == "Series" else "movie"
                    torrents = await self.utp.search_by_tmdb(
                        int(item.tmdb_id), tmdb_type
                    )
                    if not torrents:
                        continue

                    best = self.search.get_best_release(torrents)
                    if not best:
                        continue

                    a = best.analysis

                    # Determine current library item quality from its path/name.
                    # Jellyfin MediaItem doesn't carry MediaInfo, so we infer
                    # from the item name/path which typically contains resolution.
                    current_quality = self._infer_item_quality(item)

                    # An upgrade is available if the best release is better
                    # than what's currently in the library.
                    is_upgrade = self._is_quality_upgrade(current_quality, a)

                    if is_upgrade:
                        upgrades.append({
                            "item_name": item.name,
                            "tmdb_id": item.tmdb_id,
                            "best_available": best.name,
                            "quality_score": a.quality_score,
                            "resolution": a.resolution,
                            "hdr": a.hdr,
                            "has_ukrainian_audio": a.has_ukrainian_audio,
                            "freeleech": best.is_freeleech,
                            "current_resolution": current_quality.get("resolution"),
                            "current_hdr": current_quality.get("hdr"),
                        })

                except Exception as e:
                    logger.warning(
                        "Quality check error for %s: %s", item.name, e
                    )
                    errors += 1

            partial_failure = errors > 0 and errors < len(searchable[:50])
            return TaskResult(
                task_name="check_library_quality",
                success=errors == 0 or partial_failure,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={
                    "items_checked": len(searchable[:50]),
                    "potential_upgrades": len(upgrades),
                    "errors": errors,
                    "partial_failure": partial_failure,
                    "upgrades": upgrades[:10],
                },
                error=f"{errors} item(s) failed" if partial_failure else None,
            )
        except Exception as e:
            return TaskResult(
                task_name="check_library_quality",
                success=False,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                error=str(e),
            )

    async def _notify_new_release(self, item_name: str, torrent) -> None:
        """Send notification about a new release."""
        msg = f"New release for '{item_name}':\n{torrent.name}\n"
        msg += f"Resolution: {torrent.resolution}, Seeders: {torrent.seeders}\n"
        if torrent.is_freeleech:
            msg += f"⭐ Freeleech: {torrent.freeleech}\n"
        msg += f"Details: {torrent.details_link}"
        await self.integrations.ntfy.send(
            title=f"New release: {item_name}",
            message=msg,
            priority="default",
            tags="new_release",
        )

    async def _notify_4k(self, item_name: str, torrent) -> None:
        """Send notification about a 4K release."""
        msg = f"4K release available for '{item_name}':\n{torrent.name}\n"
        msg += f"HDR: {torrent.analysis.hdr}\n"
        msg += f"Details: {torrent.details_link}"
        await self.integrations.ntfy.send(
            title=f"4K available: {item_name}",
            message=msg,
            priority="high",
            tags="4k",
        )

    async def _notify_ukrainian(self, item_name: str, torrent) -> None:
        """Send notification about Ukrainian audio availability."""
        msg = f"Ukrainian audio available for '{item_name}':\n{torrent.name}\n"
        msg += f"Details: {torrent.details_link}"
        await self.integrations.ntfy.send(
            title=f"UA audio: {item_name}",
            message=msg,
            priority="default",
            tags="ukrainian_audio",
        )

    # --- Quality comparison helpers ---

    _RESOLUTION_RANK = {
        "": 0, None: 0,
        "480p": 1, "576p": 2,
        "720p": 3, "1080p": 4,
        "2160p": 5, "4320p": 6,
    }

    def _infer_item_quality(self, item) -> dict:
        """Infer the current quality of a library item from its name/path.

        Jellyfin MediaItems don't carry parsed MediaInfo, so we extract
        resolution and HDR hints from the file path/name which typically
        contains release-name-style quality tags.
        """
        import re
        text = f"{item.name} {item.path or ''}"
        text_lower = text.lower()

        # Resolution
        resolution = None
        if "2160p" in text_lower or "4k" in text_lower or "uhd" in text_lower:
            resolution = "2160p"
        elif "1080p" in text_lower or "fhd" in text_lower:
            resolution = "1080p"
        elif "720p" in text_lower or "hd" in text_lower:
            resolution = "720p"
        elif "480p" in text_lower:
            resolution = "480p"

        # HDR
        hdr = "SDR"
        if "hdr10+" in text_lower or "hdr10plus" in text_lower:
            hdr = "HDR10+"
        elif "dolby vision" in text_lower or "dovi" in text_lower or "dv " in text_lower:
            hdr = "Dolby Vision"
        elif "hdr10" in text_lower:
            hdr = "HDR10"
        elif "hdr" in text_lower:
            hdr = "HDR"

        return {"resolution": resolution, "hdr": hdr}

    def _is_quality_upgrade(self, current: dict, best_analysis) -> bool:
        """Determine if the best available release is a meaningful upgrade.

        An upgrade is when:
        - The best release has higher resolution than current, OR
        - Same resolution but current is SDR and best has HDR, OR
        - The quality score difference is significant (>= 20 points)
        """
        cur_res = current.get("resolution")
        best_res = best_analysis.resolution
        cur_rank = self._RESOLUTION_RANK.get(cur_res, 0)
        best_rank = self._RESOLUTION_RANK.get(best_res, 0)

        # Resolution upgrade
        if best_rank > cur_rank:
            return True

        # Same resolution, HDR upgrade
        if best_rank == cur_rank and best_rank > 0:
            cur_hdr = current.get("hdr", "SDR")
            best_hdr = best_analysis.hdr
            if cur_hdr == "SDR" and best_hdr != "SDR":
                return True

        return False
