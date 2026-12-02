# Phase 1: Architecture Analysis & Extension Roadmap

## Current State (v1.0.0)

### Files
| File | Lines | Responsibility |
|---|---|---|
| `server.py` | 120 | FastAPI app, routes, lifespan, env loading |
| `utp_client.py` | 116 | UTOPIA API client, Torrent dataclass |
| `jellyfin_client.py` | 140 | Jellyfin API client, MediaItem dataclass |
| `templates/index.html` | 125 | Library browser (movies + series grid) |
| `templates/search.html` | 162 | Torrent search results table |
| `pyproject.toml` | 12 | Dependencies: fastapi, uvicorn, httpx, jinja2, python-dotenv |

### Working Features
1. ✅ Jellyfin auth (username/password → AccessToken)
2. ✅ Library browsing (paginated, movies + tvshows views)
3. ✅ TMDB-based torrent search on utp.to
4. ✅ Name-based fallback search
5. ✅ Torrent display: name, category, resolution, size, seeders/leechers, freeleech, internal
6. ✅ Download + details links
7. ✅ JSON API (`/api/search/{tmdb_id}`, `/api/user`)
8. ✅ Health check

### UTOPIA API (UNIT3D) — Verified Endpoints

| Endpoint | Method | Params | Returns |
|---|---|---|---|
| `/api/user` | GET | `api_token` | username, group, uploaded, downloaded, ratio, buffer, seeding, leeching, seedbonus, hit_and_runs |
| `/api/torrents/filter` | GET | `api_token`, `tmdbId`/`imdbId`/`tvdbId`/`name`, `sort`, `direction`, `page`, `perPage`, `freeleech`, `internal` | Paginated torrent list with `data`, `links`, `meta` |
| `/api/torrents/{id}` | GET | `api_token` | Single torrent with full attributes |
| `/api/torrents` | GET | `api_token`, `perPage` | Latest torrents |

### Torrent Attributes (verified from API)
- `name`, `release_year`, `category`, `type`, `resolution`
- `size`, `num_file`, `files[]` (id, name, size)
- `seeders`, `leechers`, `times_completed`
- `freeleech` (string: "0%", "100%", etc.), `double_upload`, `refundable`
- `internal`, `featured`, `personal_release`
- `uploader`, `created_at`
- `tmdb_id`, `imdb_id`, `tvdb_id`, `mal_id`, `igdb_id`
- `download_link`, `details_link`, `magnet_link` (usually null)
- `media_info` (full MediaInfo text, ~11K chars), `bd_info` (usually null)
- `description` (BBCode with `[img]` and `[url]` tags, screenshot URLs from img.utp.pm)
- `meta.poster` (TMDB image URL, w92 size), `meta.genres`
- `category_id`, `type_id`, `resolution_id`

### Key API Findings
1. **Search by TMDB, IMDb, TVDB all work** — verified with real queries
2. **Sorting works**: `sort=created_at&direction=desc`, `sort=size&direction=desc`
3. **Filtering works**: `freeleech=1`, `internal=1`
4. **Pagination works**: `page` + `perPage` (default 25)
5. **MediaInfo is raw text** — needs parsing for structured codec/audio/HDR data
6. **Description has BBCode** — contains screenshot URLs (img.utp.pm), not metadata images
7. **Poster is TMDB-sourced** — only w92 size in API, but URL pattern allows upgrading to original
8. **No dedicated metadata/image API** — UTOPIA provides poster via TMDB proxy and screenshots in description
9. **magnet_link is usually null** — download_link provides .torrent file
10. **No categories/types/resolutions list endpoints** — these return 404

### Technical Debt
1. **No caching** — every page load hits both Jellyfin and UTOPIA APIs
2. **No error handling** — API failures crash the page
3. **No retry logic** — transient failures not handled
4. **No rate limiting** — could get banned by UTOPIA
5. **Global mutable state** — `utp` and `jf` are module-level globals
6. **No config validation** — missing env vars cause runtime errors
7. **IMDb search not implemented** — falls back to name search instead of using `imdbId` param
8. **No pagination in search results** — limited to first 25 results
9. **No structured MediaInfo parsing** — raw text not analyzed
10. **No logging** — only print statements
11. **No tests** — zero test coverage
12. **Secrets in .env** — works but no encryption at rest

### Environment
- **OS**: Void Linux (runit init system)
- **Container runtime**: kiri (Docker-compatible, socket at /run/kiri/docker.sock)
- **qBittorrent**: Running as host process (GUI mode), BT port 60956, **WebUI not enabled**
- **Jellyfin**: Running in kiri container, accessible at 127.0.0.1:8096, v10.11.11
- **Media paths**: /mnt/data/Movies, /mnt/data/TV Shows
- **Python**: 3.12+, uv package manager

---

## Extension Roadmap

### Phase 2: Metadata & Images
- Extend `Torrent` dataclass with `media_info`, `description`, `files`, `magnet_link`
- Implement MediaInfo parser (codec, HDR, audio tracks, languages from raw text)
- Implement BBCode parser for description screenshots
- Image Provider: TMDB poster URL upgrade (w92→original), description screenshots
- Cache Manager: TTL-based cache for search results, metadata, images
- Note: UTOPIA does NOT provide localized/alternative posters — only single TMDB poster per torrent

### Phase 3: Advanced Search
- Add `search_by_imdb()`, `search_by_tvdb()` to UtpClient
- Add filter params: `categories`, `resolutions`, `types`, `freeleech`, `internal`
- Add sorting: seeders, size, created_at
- Add pagination support
- Release quality analyzer (parse MediaInfo + release name)
- Comparison table view

### Phase 4: Integrations
- qBittorrent: enable WebUI, implement client (submit torrents, monitor downloads)
- Radarr/Sonarr: API clients for movie/show management
- Prowlarr: Torznab-compatible endpoint
- Seerr, Bazarr: optional integrations

### Phase 5: Automation
- Task scheduler (asyncio-based)
- New release detection
- Notification system (ntfy)
- Automatic image updates

### Phase 6: Admin Panel
- Settings UI
- Service status monitoring
- Log viewer
- Cache management
- Task queue

### Phase 7: Optimization
- Performance tuning
- Security hardening
- Test suite
- Documentation
- Docker/kiri deployment
