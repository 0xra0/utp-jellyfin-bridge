# UTP ↔ Jellyfin Bridge v2.0.4 — Architecture

## Overview

The bridge connects a Jellyfin media server to the utp.to (UNIT3D) torrent tracker, providing search, comparison, quality analysis, qBittorrent download management, optional *arr integrations, and automated monitoring.

## System Architecture

```
┌─────────────────────────────────────────────────────────┐
│                     FastAPI Server                        │
│                      (server.py)                          │
│                                                           │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐ │
│  │ Web UI   │  │ JSON API │  │ Admin API│  │ Image    │ │
│  │ (Jinja2) │  │          │  │ (auth)   │  │ Proxy    │ │
│  └──────────┘  └──────────┘  └──────────┘  └──────────┘ │
│       │              │              │              │      │
│  ┌────┴──────────────┴──────────────┴──────────────┴───┐ │
│  │              Core Services Layer                     │ │
│  │                                                       │ │
│  │  ┌─────────┐ ┌─────────┐ ┌─────────┐ ┌───────────┐  │ │
│  │  │UtpClient│ │JfClient │ │QBClient │ │ImageProv  │  │ │
│  │  └─────────┘ └─────────┘ └─────────┘ └───────────┘  │ │
│  │  ┌─────────────┐ ┌──────────────┐ ┌──────────────┐  │ │
│  │  │TorrentSearch│ │TaskScheduler │ │Integrations  │  │ │
│  │  └─────────────┘ └──────────────┘ └──────────────┘  │ │
│  │  ┌──────────────────┐ ┌─────────────┐               │ │
│  │  │MediaInfoParser   │ │CacheManager │               │ │
│  │  └──────────────────┘ └─────────────┘               │ │
│  │  ┌──────────────────┐                                │ │
│  │  │AutomationTasks   │                                │ │
│  │  └──────────────────┘                                │ │
│  └───────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────┘
         │              │              │
    ┌────┴────┐   ┌─────┴────┐  ┌─────┴─────┐
    │ utp.to  │   │ Jellyfin │  │qBittorrent│
    │  API    │   │   API    │  │  WebUI    │
    └─────────┘   └──────────┘  └───────────┘
```

## Module Inventory

| File | Lines | Responsibility |
|---|---|---|
| `server.py` | ~1090 | FastAPI app, routes, lifespan, env config, admin auth, CORS |
| `utp_client.py` | ~390 | UTOPIA API client, Torrent dataclass, retry logic, caching |
| `jellyfin_client.py` | ~305 | Jellyfin API client, MediaItem dataclass, token re-auth |
| `qbittorrent_client.py` | ~245 | qBittorrent WebUI client, session management |
| `torrent_search.py` | ~295 | Advanced search, filtering, sorting, comparison, duplicates |
| `media_info_parser.py` | ~465 | MediaInfo text + release name parser, quality scoring |
| `image_provider.py` | ~550 | SSRF-protected image proxy, TMDB poster upgrade, BBCode extraction |
| `cache_manager.py` | ~115 | In-memory TTL cache with LRU eviction and background cleanup |
| `task_scheduler.py` | ~195 | Async background task scheduler with history |
| `automation.py` | ~500 | Release detection, quality monitoring, notifications, state persistence |
| `integration_manager.py` | ~475 | Radarr, Sonarr, Prowlarr, Seerr, Bazarr, ntfy integrations |

## Data Flow

### Search Flow
1. User requests `/search/{item_id}` or `/api/search`
2. Jellyfin client fetches item metadata (cached)
3. UTP client searches by TMDB/IMDb/TVDB ID or name (cached)
4. TorrentSearch applies client-side filters and sorting
5. MediaInfoParser lazily analyzes each torrent's release name + MediaInfo
6. Results rendered as HTML or JSON

### Download Flow
1. User clicks download on a torrent
2. `POST /api/qbittorrent/download?torrent_id=...` (requires admin key if set)
3. UTP client fetches torrent details to get `download_link`
4. qBittorrent client adds torrent by URL to specified save path
5. qBittorrent handles the actual download

### Automation Flow
1. TaskScheduler runs registered tasks on intervals
2. `refresh_library` (enabled by default) — refreshes Jellyfin library cache
3. `detect_new_releases` (disabled by default) — searches UTP for each library item, compares against persisted seen-release state, notifies on new releases
4. `check_library_quality` (disabled by default) — checks if 4K/HDR upgrades are available
5. State persisted to `STATE_DIR/seen_releases.json` — survives restarts

## Caching Strategy

| Cache Key Pattern | TTL | Purpose |
|---|---|---|
| `utp:search:*` | 5 min | Torrent search results |
| `utp:torrent:*` | 10 min | Single torrent details |
| `utp:user` | 1 min | User account info |
| `utp:latest:*` | 5 min | Latest torrents |
| `jf:library:*` | 10 min | Jellyfin library items |
| `jf:item:*` | 1 hour | Single Jellyfin item |
| `img:*` | 24 hours | Proxied images |

Cache is in-memory (OrderedDict) with LRU eviction at 1000 entries and background cleanup every 5 minutes.

## Security Architecture

### SSRF Protection
The image proxy (`/img/proxy`) validates URLs against a hostname allowlist before fetching. Default allowed hosts: `image.tmdb.org`, `img.utp.pm`, `img.utp.to`. Extensible via `IMAGE_PROXY_ALLOWED_HOSTS` env var. Non-image content types are rejected. Every DNS answer must be globally routable; the TCP connection uses a validated IP while HTTP `Host` and TLS SNI/certificate verification keep the original hostname. Tests exercise the real `httpcore.AsyncHTTPConnection` path with a local controlled backend.

### Admin API Authentication
When `ADMIN_API_KEY` is set, mutation endpoints require `X-API-Key` header:
- qBittorrent download
- Task run/toggle
- Cache clear
- Notifications
- Radarr/Sonarr add

When unset, endpoints are inaccessible unless `DEV_ALLOW_LOOPBACK=true` is explicitly enabled. Placeholder secrets are rejected. Read-only metadata endpoints additionally require auth unless `PUBLIC_READ_ACCESS=true` (default false).

Session-authenticated state-changing requests (including logout) require an exact same-origin `Origin` header after scheme/host/port normalisation. API-key clients are unaffected. Forwarded headers influence the effective origin only from `TRUSTED_PROXY_HOSTS` and are never used for authentication.

### Credential Handling
- All credentials loaded from environment variables
- No credentials hardcoded in source (defaults are clearly marked as defaults)
- No secrets exposed in API responses or logs
- `.dockerignore` excludes `.env` from container image

## UTOPIA API (UNIT3D)

### Endpoints Used

| Endpoint | Method | Params | Returns |
|---|---|---|---|
| `/api/user` | GET | `api_token` | User account info |
| `/api/torrents/filter` | GET | `api_token`, `tmdbId`/`imdbId`/`tvdbId`/`name`, `sort`, `direction`, `page`, `perPage`, `freeleech`, `internal` | Paginated torrent list |
| `/api/torrents/{id}` | GET | `api_token` | Single torrent with full attributes |
| `/api/torrents` | GET | `api_token`, `perPage` | Latest torrents |

### Retry Logic
- HTTP 429, 500, 502, 503, 504: retried with exponential backoff (max 3 attempts)
- HTTP 404: returned as None (for single torrent) or raised (for search)
- Network errors: retried with exponential backoff
- Other HTTP errors: raised immediately

## Docker Deployment

- Multi-stage build: builder (uv sync) → runtime (python:3.12-slim)
- Non-root user (`appuser`, UID 1000)
- `tini` as init process for proper signal handling
- Graceful shutdown with 10s timeout
- Health check on `/health`
- Named volumes for state persistence and qBittorrent config
- `.dockerignore` excludes `.env`, `.venv`, tests, and docs from image

## Testing

360 tests across 11 test files. External services are mocked; pinned-connection tests use a local controlled HTTP server and backend:

| Test File | Coverage |
|---|---|
| `test_utp_client.py` | API failures, retries, caching, parsing, stats |
| `test_jellyfin_client.py` | Auth, 401 re-auth, item parsing, library fetch |
| `test_qbittorrent_client.py` | Login, 403 re-login, add torrents, failures |
| `test_image_provider.py` | SSRF protection, real pinned connections (dial IP, Host, SNI, TLS verification, redirects, cleanup), image extraction, poster upgrade |
| `test_integration_manager.py` | All integrations, failures, disabled state |
| `test_automation.py` | Release detection, state persistence, episode quality, release coverage, three-state failure classification |
| `test_torrent_search.py` | Filtering, sorting, comparison, duplicates |
| `test_media_info_parser.py` | Resolution, codec, HDR, audio, language, scoring |
| `test_cache_manager.py` | TTL, eviction, stats, clear |
| `test_task_scheduler.py` | Register, run, history, enable/disable |

## Known Limitations

- UTOPIA API provides only a single TMDB poster per torrent (w92 size, upgradeable to original)
- `magnet_link` is usually null — downloads use `.torrent` files
- No categories/types/resolutions list endpoints in UTOPIA API
- Quality scoring is heuristic-based and may not match subjective quality assessments
- Series-wide upgrade claims require release metadata that explicitly identifies a complete series; season ranges, individual seasons, and episodes are not extrapolated to the whole series
- Release detection state is file-based (JSON) — not suitable for multi-instance deployments without shared storage
- Login attempts are rate-limited per client; other APIs rely on UTOPIA rate limits + caching
