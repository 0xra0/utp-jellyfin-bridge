# UTP ↔ Jellyfin Bridge v2.0.0

A bridge between Jellyfin and the utp.to (UNIT3D) tracker, providing advanced torrent search, release comparison, quality analysis, qBittorrent integration, and automated monitoring.

## Features

### Core
- **Jellyfin library browser** — view all movies and series with TMDB/IMDb/TVDB IDs
- **UTOPIA torrent search** — search by TMDB ID, IMDb ID, TVDB ID, or name
- **Release comparison table** — side-by-side comparison of all available releases
- **Quality scoring** — automatic 0-100 quality score based on resolution, codec, HDR, audio, source
- **MediaInfo parser** — extracts resolution, codec, HDR, audio codecs, languages, editions from release names and raw MediaInfo text
- **Ukrainian audio/subtitle detection** — flags releases with Ukrainian audio or subs

### Search & Filtering
- Filter by resolution, video codec, source, HDR format, edition
- Filter by Ukrainian/English audio, multichannel, freeleech, internal
- Filter by min seeders, size range
- Sort by quality score, seeders, size, date, resolution, freeleech
- Duplicate detection — groups identical releases under different names
- Best release selection — intelligent pick based on quality + seeders + freeleech

### Integrations
- **qBittorrent** — add torrents directly via WebUI API, monitor downloads
- **Radarr** — movie management (optional)
- **Sonarr** — TV series management (optional)
- **Prowlarr** — indexer search (optional)
- **Seerr** — request management (optional)
- **Bazarr** — subtitle management (optional)
- **ntfy** — push notifications (optional)

All optional integrations are disabled when their URL and API key environment variables are empty. They do not affect core functionality when unavailable.

### Automation
- **Library refresh** — periodically syncs Jellyfin library cache (enabled by default)
- **New release detection** — monitors for new releases matching your library (disabled by default)
- **Quality monitoring** — checks if better versions are available (disabled by default)
- **Notifications** — alerts for new releases, 4K, Ukrainian audio (disabled by default)
- Release detection state is persisted to disk and survives application restarts

### Admin Panel
- Service status monitoring (UTOPIA, Jellyfin, qBittorrent, all integrations)
- Task scheduler with enable/disable and manual run
- Task execution history with details and errors
- Cache management with clear function
- Configuration viewer
- Log viewer (task history)

## Quick Start

### Prerequisites
- Python 3.12+
- Jellyfin server
- utp.to account with API token
- qBittorrent with WebUI enabled

### Installation

```bash
# Clone
git clone <repo-url>
cd utp-jellyfin-bridge

# Install dependencies
uv sync

# Configure
cp .env.example .env
# Edit .env with your settings

# Run
uv run uvicorn server:app --host 0.0.0.0 --port 8504
```

### Docker

```bash
docker compose up -d
```

The Docker image runs as a non-root user. State data (release detection) is persisted in a named volume at `/data/utp-bridge-state`.

### qBittorrent Setup

The bridge expects qBittorrent WebUI to be accessible. If running qBittorrent in a container:

```bash
docker run -d --name qbittorrent \
  -e WEBUI_PORT=8082 \
  -p 8082:8082 \
  -p 60956:60956 \
  -v qbittorrent-config:/config \
  -v media-data:/data \
  linuxserver/qbittorrent:latest
```

Set the WebUI credentials in `.env`:
```
QBITTORRENT_URL=http://127.0.0.1:8082
QBITTORRENT_USERNAME=admin
QBITTORRENT_PASSWORD=adminadmin
QBITTORRENT_SAVE_PATH=/data/Movies
```

## Configuration

All configuration is via environment variables (`.env` file):

### Required

| Variable | Default | Description |
|----------|---------|-------------|
| `UTP_API_TOKEN` | — | utp.to API token (required) |
| `JELLYFIN_URL` | `http://127.0.0.1:8096` | Jellyfin server URL |
| `JELLYFIN_USERNAME` | — | Jellyfin username |
| `JELLYFIN_PASSWORD` | — | Jellyfin password |

### Server

| Variable | Default | Description |
|----------|---------|-------------|
| `BRIDGE_HOST` | `0.0.0.0` | Bind address |
| `BRIDGE_PORT` | `8504` | Server port |
| `ADMIN_API_KEY` | — | API key for admin/mutation endpoints (see Security) |
| `CORS_ORIGINS` | — | Comma-separated allowed origins (empty = no CORS) |

### qBittorrent

| Variable | Default | Description |
|----------|---------|-------------|
| `QBITTORRENT_URL` | `http://127.0.0.1:8082` | qBittorrent WebUI URL |
| `QBITTORRENT_USERNAME` | `admin` | WebUI username |
| `QBITTORRENT_PASSWORD` | `adminadmin` | WebUI password |
| `QBITTORRENT_SAVE_PATH` | `/data/Movies` | Default download path |

### Automation

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTO_SEARCH_ENABLED` | `false` | Enable new release detection |
| `AUTO_SEARCH_INTERVAL` | `3600` | Search interval (seconds) |
| `AUTO_NOTIFY_ENABLED` | `false` | Enable notifications |
| `AUTO_4K_NOTIFY` | `false` | Notify on 4K releases |
| `AUTO_UKRAINIAN_NOTIFY` | `false` | Notify on Ukrainian audio |
| `REFRESH_INTERVAL` | `1800` | Library refresh interval |
| `QUALITY_CHECK_ENABLED` | `false` | Enable quality monitoring |
| `QUALITY_CHECK_INTERVAL` | `7200` | Quality check interval |
| `STATE_DIR` | `/data/utp-bridge-state` | Release detection state directory |

### Image Proxy

| Variable | Default | Description |
|----------|---------|-------------|
| `IMAGE_PROXY_ALLOWED_HOSTS` | `image.tmdb.org,img.utp.pm,img.utp.to` | Comma-separated allowed image hosts |

### Optional Integrations

All disabled when empty:
- `RADARR_URL`, `RADARR_API_KEY`
- `SONARR_URL`, `SONARR_API_KEY`
- `PROWLARR_URL`, `PROWLARR_API_KEY`
- `SEERR_URL`, `SEERR_API_KEY`
- `BAZARR_URL`, `BAZARR_API_KEY`
- `NTFY_URL`, `NTFY_TOPIC`, `NTFY_TOKEN`

## Security

### Admin API Authentication

When `ADMIN_API_KEY` is set, all mutation endpoints (download, task control, cache clear, notifications, integration add) require an `X-API-Key` header. When unset, endpoints are unprotected (suitable for local-only deployments behind a reverse proxy).

### SSRF Protection

The image proxy endpoint (`/img/proxy`) only fetches URLs from a configurable allowlist of hostnames. The default allowlist covers TMDB and UTOPIA image hosts. Additional hosts can be added via `IMAGE_PROXY_ALLOWED_HOSTS`. Internal/private IP addresses are blocked.

### Recommended Production Setup

1. Set `ADMIN_API_KEY` to a strong random value
2. Run behind a reverse proxy with TLS
3. Do not expose the bridge port publicly without authentication
4. Use Docker secrets or a secure `.env` file for credentials

## API Endpoints

### Web UI
- `GET /` — Library browser (HTML)
- `GET /admin` — Admin panel (HTML)
- `GET /compare/{tmdb_id}` — Release comparison table (HTML)
- `GET /search/{item_id}` — Search for a Jellyfin library item (HTML)
- `GET /torrent/{id}` — Torrent details (HTML)

### Search (JSON)
- `GET /api/search/{tmdb_id}` — Basic search by TMDB ID
- `GET /api/search` — Unified search with filters
- `GET /api/advanced-search` — Advanced search with all filters and sorting
- `GET /api/compare/{tmdb_id}` — Comparison data
- `GET /api/best/{tmdb_id}` — Best release for a movie/show
- `GET /api/torrent/{id}` — Torrent details with full MediaInfo analysis
- `GET /api/latest` — Latest torrents
- `GET /api/user` — UTOPIA user info

### qBittorrent
- `GET /api/qbittorrent/status` — Connection status
- `GET /api/qbittorrent/torrents` — List torrents
- `POST /api/qbittorrent/download?torrent_id=...` — Add torrent *(admin)*

### Integrations
- `GET /api/integrations` — All integration statuses
- `GET /api/integrations/radarr/movies` — Radarr movies
- `POST /api/integrations/radarr/add?tmdb_id=...` — Add to Radarr *(admin)*
- `GET /api/integrations/sonarr/series` — Sonarr series
- `POST /api/integrations/sonarr/add?tvdb_id=...` — Add to Sonarr *(admin)*
- `GET /api/integrations/prowlarr/search?query=...` — Prowlarr search
- `GET /api/integrations/seerr/requests` — Seerr requests
- `GET /api/integrations/bazarr/missing` — Missing subtitles
- `POST /api/notify?title=...&message=...` — Send notification *(admin)*

### Tasks & Admin
- `GET /api/tasks` — List scheduled tasks
- `GET /api/tasks/history` — Task execution history
- `POST /api/tasks/{name}/run` — Manually run a task *(admin)*
- `POST /api/tasks/{name}/toggle?enabled=true` — Enable/disable task *(admin)*
- `GET /api/stats` — API statistics
- `POST /api/cache/clear` — Clear cache *(admin)*

### Other
- `GET /health` — Health check
- `GET /img/proxy?url=...` — Image proxy (SSRF-protected)

*(admin)* = requires `X-API-Key` header when `ADMIN_API_KEY` is set

## Testing

```bash
uv sync --extra dev
uv run pytest tests/ -v
```

Tests use mocks for all external services (UTOPIA, Jellyfin, qBittorrent, integrations). No real credentials are required.

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed design documentation.

## Troubleshooting

- **Jellyfin auth fails**: Verify `JELLYFIN_URL`, `JELLYFIN_USERNAME`, `JELLYFIN_PASSWORD`
- **UTOPIA API errors**: Check `UTP_API_TOKEN` is valid
- **qBittorrent offline**: Ensure WebUI is enabled and credentials match
- **No search results**: Verify the library item has TMDB/IMDb/TVDB IDs in Jellyfin
- **Image proxy returns 502**: URL host not in allowlist — add via `IMAGE_PROXY_ALLOWED_HOSTS`
- **Admin endpoints return 401**: Set `ADMIN_API_KEY` and include `X-API-Key` header

## Known Limitations

- UTOPIA API does not provide alternative/localized posters — only a single TMDB poster per torrent
- `magnet_link` is usually null in the API — downloads use `.torrent` files via `download_link`
- No dedicated categories/types/resolutions list endpoints in UTOPIA API
- Quality scoring is heuristic-based (resolution, codec, HDR, audio, source) and may not match subjective quality
- Release detection state is file-based (JSON) — not suitable for multi-instance deployments without shared storage

## License

MIT
