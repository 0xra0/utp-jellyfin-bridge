"""
Automated tasks: new release detection, notifications, library monitoring.

All automation is disabled by default. Users must explicitly enable
automatic actions via environment variables or the admin panel.
"""
from __future__ import annotations

import json
import logging
import os
import re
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

# Default state persistence directory (override per-instance via ``state_dir``).
STATE_DIR = Path(os.getenv("STATE_DIR", "/data/utp-bridge-state"))
STATE_FILE = STATE_DIR / "seen_releases.json"

# Release-name patterns used only to decide how much of a series a torrent
# can cover. They are deliberately conservative: ambiguous names are reported
# as unknown rather than producing an unsupported upgrade claim.
_EPISODE_TAG_RE = re.compile(
    r"\b(?:s\d{1,2}[ ._\-]*e\d{1,3}|\d{1,2}x\d{1,3}|ep(?:isode)?[ ._\-]*\d{1,3})\b",
    re.IGNORECASE,
)
_SEASON_TAG_RE = re.compile(
    r"\b(?:s(?:eason)?[ ._\-]*\d{1,2}(?!\d))\b", re.IGNORECASE
)
_SEASON_RANGE_RE = re.compile(
    r"\bs\d{1,2}\s*[-–]\s*s\d{1,2}\b|"
    r"\bseasons?[ ._\-]*\d{1,2}\s*[-–]\s*(?:s[ ._\-]*)?\d{1,2}\b",
    re.IGNORECASE,
)
_COMPLETE_SERIES_RE = re.compile(
    # Only separators may sit between the markers: arbitrary words such as
    # "Complete Ultimate Edition Series" must not imply series coverage.
    # Use explicit lookarounds rather than \b because '_' is a word character
    # and would otherwise break underscore-separated release names.
    # Require the full word "Series" — the abbreviation "Ser" is ambiguous.
    r"(?<![a-z0-9])(?:complete|full)[ ._\-]+series(?![a-z0-9])|"
    r"(?<![a-z0-9])series[ ._\-]+(?:complete|full)(?![a-z0-9])",
    re.IGNORECASE,
)


class AutomationTasks:
    """Defines automated background tasks for the bridge."""

    def __init__(
        self,
        utp: UtpClient,
        jf: JellyfinClient,
        search_engine: TorrentSearch,
        qb: QBittorrentClient,
        integrations: IntegrationManager,
        state_dir: str | Path | None = None,
    ):
        self.utp = utp
        self.jf = jf
        self.search = search_engine
        self.qb = qb
        self.integrations = integrations
        # Resolve both paths together so they can never disagree.
        self.state_dir = Path(state_dir) if state_dir is not None else STATE_DIR
        self.state_file = self.state_dir / "seen_releases.json"
        # Track seen releases to detect new ones
        self._seen_releases: dict[str, set[str]] = {}  # tmdb_id -> set of torrent IDs
        self._load_state()

    def _load_state(self):
        """Load seen releases state from disk; tolerate missing/corrupt files."""
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text())
            if not isinstance(data, dict) or not all(
                isinstance(k, str) and isinstance(v, list)
                and all(isinstance(i, str) for i in v)
                for k, v in data.items()
            ):
                raise ValueError("unexpected state structure")
            self._seen_releases = {k: set(v) for k, v in data.items()}
            logger.info("Loaded %d seen-release entries from %s",
                        len(self._seen_releases), self.state_file)
        except Exception as e:
            # Corrupted state must never break startup; quarantine it and start
            # with empty state rather than silently carrying bad data.
            logger.warning("Failed to load release state from %s: %s", self.state_file, e)
            self._seen_releases = {}
            try:
                backup = self.state_file.with_suffix(
                    f".corrupt-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
                )
                self.state_file.replace(backup)
                logger.warning("Moved corrupted state to %s", backup)
            except OSError as move_error:
                logger.warning("Could not quarantine corrupted state: %s", move_error)

    def _save_state(self):
        """Persist state atomically (temp file + rename in the same directory)."""
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            data = {k: sorted(v) for k, v in self._seen_releases.items()}
            tmp = self.state_dir / f".seen_releases.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(data))
            tmp.replace(self.state_file)
        except OSError as e:
            # In-memory state remains usable; never crash a task over persistence.
            logger.warning("Failed to save release state to %s: %s", self.state_file, e)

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

            attempted = len(searchable)
            status = self._execution_status(attempted, errors)
            partial_failure = status == "partial_failure"
            return TaskResult(
                task_name="detect_new_releases",
                # Any failed item means the task did not fully succeed.
                success=status == "success",
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={
                    "items_checked": attempted,
                    "new_releases": len(new_releases),
                    "errors": errors,
                    "partial_failure": partial_failure,
                    "execution_status": status,
                    "releases": new_releases[:10],  # Limit in response
                },
                error=self._execution_error(status, errors),
            )
        except Exception as e:
            return TaskResult(
                task_name="detect_new_releases",
                success=False,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={"execution_status": "total_failure", "errors": 1},
                error=str(e) or "detect_new_releases failed",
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
        episodes_checked = 0
        episodes_with_metadata = 0
        episodes_unavailable = 0
        limitations: list[str] = []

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

                    # Movies use their own MediaStreams. Series must use
                    # episode streams: the Series container is not a video
                    # file and may carry unrelated or absent MediaStreams.
                    if item.type == "Series":
                        # Filter by coverage BEFORE choosing the best release:
                        # a high-scoring episode or season pack must never
                        # displace an eligible complete-series candidate.
                        candidates = [
                            t for t in torrents
                            if self._release_coverage(t) == "series"
                        ]
                        if not candidates:
                            limitations.append(
                                f"{item.name}: no confirmed complete-series release "
                                "among search results; skipping series-wide upgrade claim"
                            )
                            continue

                        best = self.search.get_best_release(candidates)
                        if not best:
                            continue
                        a = best.analysis

                        episodes = await self.jf.get_episodes(item.id)
                        if not episodes:
                            episodes_unavailable += 1
                            limitations.append(
                                f"{item.name}: no episodes available; cannot compare quality"
                            )
                            continue
                        episodes_checked += len(episodes)
                        episode_qualities: list[dict] = []
                        for ep in episodes:
                            stream = self._video_stream(ep)
                            if stream is None:
                                continue
                            quality = self._quality_from_stream(stream)
                            if (
                                quality["resolution"] == "unknown"
                                or quality["hdr"] == "unknown"
                            ):
                                continue
                            episode_qualities.append(quality)
                        episodes_with_metadata += len(episode_qualities)

                        # Never silently skip episodes: every episode must have
                        # readable resolution and HDR before a comparison.
                        if len(episode_qualities) != len(episodes):
                            missing = len(episodes) - len(episode_qualities)
                            episodes_unavailable += missing
                            limitations.append(
                                f"{item.name}: {missing} of {len(episodes)} episodes "
                                "have incomplete video metadata; skipping upgrade claim"
                            )
                            continue
                        # Every episode must improve; a mixed-quality series
                        # cannot be upgraded by a single release.
                        is_upgrade = all(
                            self._is_quality_upgrade(q, a) for q in episode_qualities
                        )
                        current_quality = episode_qualities[0]
                    else:
                        # Movies keep the original comparison: best release from
                        # all results, using the item's own MediaStreams.
                        best = self.search.get_best_release(torrents)
                        if not best:
                            continue
                        a = best.analysis
                        current_quality = self._infer_item_quality(item)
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

            attempted = len(searchable[:50])
            status = self._execution_status(attempted, errors)
            partial_failure = status == "partial_failure"
            return TaskResult(
                task_name="check_library_quality",
                success=status == "success",
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={
                    "items_checked": attempted,
                    "potential_upgrades": len(upgrades),
                    "errors": errors,
                    "partial_failure": partial_failure,
                    "execution_status": status,
                    "upgrades": upgrades[:10],
                    "episodes_checked": episodes_checked,
                    "episodes_with_metadata": episodes_with_metadata,
                    "episodes_unavailable": episodes_unavailable,
                    "limitations": limitations[:10],
                },
                error=self._execution_error(status, errors),
            )
        except Exception as e:
            return TaskResult(
                task_name="check_library_quality",
                success=False,
                started_at=started,
                finished_at=datetime.now(timezone.utc).isoformat(),
                details={"execution_status": "total_failure", "errors": 1},
                error=str(e) or "check_library_quality failed",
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

    @staticmethod
    def _execution_status(attempted: int, errors: int) -> str:
        """Classify a task as success, partial failure, or total failure."""
        if errors == 0:
            return "success"
        if attempted > 0 and errors >= attempted:
            return "total_failure"
        return "partial_failure"

    @staticmethod
    def _execution_error(status: str, errors: int) -> str | None:
        """Always describe a failed execution in the result."""
        if status == "success":
            return None
        if status == "total_failure":
            return f"all {errors} attempted item(s) failed"
        return f"{errors} item(s) failed"

    @staticmethod
    def _release_coverage(torrent) -> str:
        """Classify how much of a series a release covers.

        Categories: 'series' (explicit complete/full series), 'season_range',
        'season', 'episode', and 'unknown'. Only an unambiguous complete-series
        marker establishes 'series'; a range of seasons never does. Ambiguous
        names stay 'unknown' rather than producing an unsupported upgrade claim.
        """
        name = str(getattr(torrent, "name", "") or "")
        if not name:
            return "unknown"
        # An explicit complete-series marker is the only way to establish
        # series-wide coverage, and it takes precedence over episode/season tags.
        series = _COMPLETE_SERIES_RE.search(name) is not None
        if series:
            return "series"
        if _EPISODE_TAG_RE.search(name):
            return "episode"
        if _SEASON_RANGE_RE.search(name):
            return "season_range"
        if _SEASON_TAG_RE.search(name):
            return "season"
        return "unknown"

    # --- Quality comparison helpers ---

    _RESOLUTION_RANK = {
        "": 0, None: 0,
        "480p": 1, "576p": 2,
        "720p": 3, "1080p": 4,
        "2160p": 5, "4320p": 6,
    }

    def _infer_item_quality(self, item) -> dict:
        """Determine current quality from Jellyfin MediaStreams when available.

        MediaStreams carry actual video dimensions and HDR metadata. Falling
        back to name/path parsing is only for compatibility with older
        Jellyfin responses; unknown characteristics stay explicitly unknown
        so they can never produce a false-positive upgrade.
        """
        streams = getattr(item, "media_streams", None)
        if isinstance(streams, list):
            video = next(
                (
                    s for s in streams
                    if isinstance(s, dict)
                    and str(s.get("Type", "")).lower() == "video"
                ),
                None,
            )
            if video is not None:
                return self._quality_from_stream(video)

        # Fallback: infer from release-name tags in the item name/path.
        text = f"{item.name} {item.path or ''}".lower()
        resolution = None
        if "2160p" in text or "4k" in text or "uhd" in text:
            resolution = "2160p"
        elif "1080p" in text or "fhd" in text:
            resolution = "1080p"
        elif "720p" in text or "hd" in text:
            resolution = "720p"
        elif "480p" in text:
            resolution = "480p"

        if "hdr10+" in text or "hdr10plus" in text:
            hdr = "HDR10+"
        elif "dolby vision" in text or "dovi" in text or "dv " in text:
            hdr = "Dolby Vision"
        elif "hdr10" in text:
            hdr = "HDR10"
        elif "hdr" in text:
            hdr = "HDR"
        else:
            hdr = "unknown"

        return {"resolution": resolution or "unknown", "hdr": hdr}

    @staticmethod
    def _video_stream(episode: dict) -> dict | None:
        """Return the first video MediaStream of an episode, if any."""
        if not isinstance(episode, dict):
            return None
        streams = episode.get("MediaStreams")
        if not isinstance(streams, list):
            return None
        return next(
            (
                s for s in streams
                if isinstance(s, dict)
                and str(s.get("Type", "")).lower() == "video"
            ),
            None,
        )

    @staticmethod
    def _quality_from_stream(video: dict) -> dict:
        """Extract resolution and HDR from a Jellyfin video MediaStream."""
        width = video.get("Width")
        height = video.get("Height")
        resolution = "unknown"
        if isinstance(width, int) and isinstance(height, int) and height > 0:
            if height >= 2160 or width >= 3840:
                resolution = "2160p"
            elif height >= 1080 or width >= 1920:
                resolution = "1080p"
            elif height >= 720 or width >= 1280:
                resolution = "720p"
            elif height >= 480:
                resolution = "480p"

        hdr = "SDR"
        range_type = str(
            video.get("VideoRangeType") or video.get("VideoRange") or ""
        ).upper()
        transfer = str(video.get("ColorTransfer") or "").lower()
        if (
            "DV" in range_type.split("|")
            or video.get("DolbyVision") is True
            or "dolby vision" in transfer
        ):
            hdr = "Dolby Vision"
        elif "HDR10+" in range_type or "hdr10plus" in transfer:
            hdr = "HDR10+"
        elif "HDR10" in range_type or "smpte2084" in transfer or "hdr10" in transfer:
            hdr = "HDR10"
        elif "HLG" in range_type or "hlg" in transfer:
            hdr = "HLG"
        elif "HDR" in range_type or "hdr" in transfer:
            hdr = "HDR"
        elif not range_type and not transfer:
            # No HDR information at all — never assume SDR.
            hdr = "unknown"

        return {"resolution": resolution, "hdr": hdr}

    def _is_quality_upgrade(self, current: dict, best_analysis) -> bool:
        """Determine if the best available release is a meaningful upgrade.

        Unknown current resolution/HDR is never treated as a baseline for an
        upgrade — that avoids false notifications from incomplete metadata.
        """
        cur_res = current.get("resolution")
        best_res = best_analysis.resolution
        if cur_res not in self._RESOLUTION_RANK or best_res not in self._RESOLUTION_RANK:
            return False

        cur_rank = self._RESOLUTION_RANK[cur_res]
        best_rank = self._RESOLUTION_RANK[best_res]
        if best_rank > cur_rank:
            return True

        # Same resolution, HDR upgrade — only when current HDR is known SDR.
        if best_rank == cur_rank and best_rank > 0:
            if current.get("hdr") == "SDR" and best_analysis.hdr not in (
                None, "", "SDR", "unknown",
            ):
                return True

        return False
