"""
Advanced torrent search, filtering, sorting, and comparison.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from utp_client import UtpClient, Torrent
from media_info_parser import MediaAnalysis

logger = logging.getLogger(__name__)


@dataclass
class SearchFilters:
    """User-facing filter options for torrent search."""
    # Identifier-based
    tmdb_id: int | None = None
    imdb_id: str | None = None
    tvdb_id: str | None = None
    name: str | None = None
    tmdb_type: str = "movie"

    # API-side filters
    freeleech: bool | None = None
    internal: bool | None = None

    # Client-side filters (applied after fetch)
    resolution: str | None = None          # e.g. "2160p"
    video_codec: str | None = None         # e.g. "HEVC/H.265"
    source: str | None = None              # e.g. "WEB-DL", "BluRay", "REMUX"
    hdr: str | None = None                 # e.g. "HDR10+", "Dolby Vision", "SDR"
    has_ukrainian_audio: bool | None = None
    has_ukrainian_subs: bool | None = None
    has_english_audio: bool | None = None
    min_seeders: int | None = None
    max_size: int | None = None            # bytes
    min_size: int | None = None            # bytes
    edition: str | None = None             # e.g. "Extended", "IMAX"
    multichannel: bool | None = None

    # Sorting
    sort_by: str = "quality_score"   # quality_score, seeders, size, created_at, resolution
    sort_dir: str = "desc"           # desc, asc

    # Pagination
    page: int = 1
    per_page: int = 25


@dataclass
class ComparisonRow:
    """A single row in the release comparison table."""
    id: str
    name: str
    year: str | None
    category: str
    resolution: str
    video_codec: str
    source: str
    hdr: str
    audio_codecs: list[str]
    audio_languages: list[str]
    subtitle_languages: list[str]
    has_ukrainian_audio: bool
    has_ukrainian_subs: bool
    size: int
    size_human: str
    seeders: int
    leechers: int
    freeleech: str
    internal: bool
    created_at: str
    quality_score: int
    edition: str
    details_link: str
    download_link: str
    magnet_link: str | None


class TorrentSearch:
    """Advanced search with filtering, sorting, and comparison."""

    def __init__(self, utp: UtpClient):
        self.utp = utp

    async def search(self, filters: SearchFilters) -> list[Torrent]:
        """Search with full filtering and sorting applied."""
        # Fetch from API with identifier + API-side filters
        torrents = await self.utp.search(
            tmdb_id=filters.tmdb_id,
            imdb_id=filters.imdb_id,
            tvdb_id=filters.tvdb_id,
            name=filters.name,
            freeleech=filters.freeleech,
            internal=filters.internal,
            page=filters.page,
            per_page=filters.per_page,
        )

        # Apply client-side filters
        torrents = self._apply_filters(torrents, filters)

        # Sort
        torrents = self._sort(torrents, filters.sort_by, filters.sort_dir)

        return torrents

    def _apply_filters(
        self, torrents: list[Torrent], f: SearchFilters
    ) -> list[Torrent]:
        result = []
        for t in torrents:
            a = t.analysis

            if f.resolution and a.resolution != f.resolution:
                continue
            if f.video_codec and a.video_codec != f.video_codec:
                continue
            if f.source and a.name_source and a.name_source.upper() != f.source.upper():
                continue
            if f.hdr:
                if f.hdr.upper() == "SDR" and a.hdr != "SDR":
                    continue
                elif f.hdr.upper() not in a.hdr.upper() and a.hdr != "SDR":
                    # Match partial: "HDR10" matches "HDR10+"
                    if f.hdr.upper() not in a.hdr.upper():
                        continue
            if f.has_ukrainian_audio is True and not a.has_ukrainian_audio:
                continue
            if f.has_ukrainian_audio is False and a.has_ukrainian_audio:
                continue
            if f.has_ukrainian_subs is True and not a.has_ukrainian_subs:
                continue
            if f.has_english_audio is True and not a.has_english_audio:
                continue
            if f.min_seeders is not None and t.seeders < f.min_seeders:
                continue
            if f.max_size is not None and t.size > f.max_size:
                continue
            if f.min_size is not None and t.size < f.min_size:
                continue
            if f.edition and f.edition.lower() not in a.edition.lower():
                continue
            if f.multichannel is True and not a.multichannel:
                continue

            result.append(t)
        return result

    def _sort(
        self, torrents: list[Torrent], sort_by: str, direction: str
    ) -> list[Torrent]:
        reverse = direction == "desc"

        if sort_by == "seeders":
            torrents.sort(key=lambda t: t.seeders, reverse=reverse)
        elif sort_by == "size":
            torrents.sort(key=lambda t: t.size, reverse=reverse)
        elif sort_by == "created_at":
            torrents.sort(key=lambda t: t.created_at, reverse=reverse)
        elif sort_by == "resolution":
            torrents.sort(key=lambda t: t.analysis.resolution_rank, reverse=reverse)
        elif sort_by == "quality_score":
            torrents.sort(key=lambda t: t.analysis.quality_score, reverse=reverse)
        elif sort_by == "freeleech":
            # Freeleech first, then by seeders
            torrents.sort(
                key=lambda t: (t.is_freeleech, t.seeders), reverse=reverse
            )
        elif sort_by == "size_quality_ratio":
            # Size-to-quality: lower size per quality point = better
            torrents.sort(
                key=lambda t: t.analysis.quality_score / max(t.size, 1),
                reverse=reverse,
            )

        return torrents

    def build_comparison(self, torrents: list[Torrent]) -> list[ComparisonRow]:
        """Build a comparison table from torrent list."""
        rows = []
        for t in torrents:
            a = t.analysis
            rows.append(ComparisonRow(
                id=t.id,
                name=t.name,
                year=t.release_year,
                category=t.category,
                resolution=a.resolution or t.resolution,
                video_codec=a.video_codec,
                source=a.name_source or t.type,
                hdr=a.hdr,
                audio_codecs=a.audio_codecs,
                audio_languages=a.audio_languages,
                subtitle_languages=a.subtitle_languages,
                has_ukrainian_audio=a.has_ukrainian_audio,
                has_ukrainian_subs=a.has_ukrainian_subs,
                size=t.size,
                size_human=t.size_human,
                seeders=t.seeders,
                leechers=t.leechers,
                freeleech=t.freeleech,
                internal=t.internal,
                created_at=t.created_at,
                quality_score=a.quality_score,
                edition=a.edition,
                details_link=t.details_link,
                download_link=t.download_link,
                magnet_link=t.magnet_link,
            ))
        # Sort by quality score descending
        rows.sort(key=lambda r: r.quality_score, reverse=True)
        return rows

    def get_best_release(self, torrents: list[Torrent]) -> Torrent | None:
        """Identify the best release based on quality score, seeders, and freeleech."""
        if not torrents:
            return None

        def score_key(t: Torrent) -> tuple:
            a = t.analysis
            # Primary: quality score
            # Secondary: seeders (more = more reliable)
            # Tertiary: freeleech bonus
            return (
                a.quality_score,
                t.seeders,
                1 if t.is_freeleech else 0,
                1 if t.internal else 0,
            )

        return max(torrents, key=score_key)

    def detect_duplicates(self, torrents: list[Torrent]) -> list[list[Torrent]]:
        """Group torrents that are likely the same release under different names."""
        groups: dict[str, list[Torrent]] = {}

        for t in torrents:
            a = t.analysis
            # Create a fingerprint from key technical specs
            fingerprint_parts = [
                a.resolution,
                a.video_codec,
                a.hdr,
                str(t.size),  # Same size = very likely same encode
            ]
            fingerprint = "|".join(fingerprint_parts)
            groups.setdefault(fingerprint, []).append(t)

        return [g for g in groups.values() if len(g) > 1]

    def get_available_filters(self, torrents: list[Torrent]) -> dict:
        """Extract available filter options from current result set."""
        resolutions = set()
        codecs = set()
        sources = set()
        hdrs = set()
        editions = set()
        has_ua_audio = False
        has_ua_subs = False
        has_eng_audio = False

        for t in torrents:
            a = t.analysis
            if a.resolution:
                resolutions.add(a.resolution)
            if a.video_codec:
                codecs.add(a.video_codec)
            if a.name_source:
                sources.add(a.name_source)
            if a.hdr:
                hdrs.add(a.hdr)
            if a.edition:
                for e in a.edition.split(", "):
                    editions.add(e)
            if a.has_ukrainian_audio:
                has_ua_audio = True
            if a.has_ukrainian_subs:
                has_ua_subs = True
            if a.has_english_audio:
                has_eng_audio = True

        return {
            "resolutions": sorted(resolutions),
            "video_codecs": sorted(codecs),
            "sources": sorted(sources),
            "hdr": sorted(hdrs),
            "editions": sorted(editions),
            "has_ukrainian_audio": has_ua_audio,
            "has_ukrainian_subs": has_ua_subs,
            "has_english_audio": has_eng_audio,
        }
