# UTP ↔ Jellyfin Bridge v2.0

A bridge between Jellyfin and the utp.to (UNIT3D) tracker, providing advanced torrent search, release comparison, quality analysis, qBittorrent integration, and automated monitoring.

## Features

### Core
- **Jellyfin library browser** — view all movies and series with TMDB/IMDB/TVDB IDs
- **UTOPIA torrent search** — search by TMDB ID, IMDB ID, TVDB ID, or name
- **Release comparison table** — side-by-side comparison of all available releases
- **Quality scoring** — automatic 0-100 quality score based on resolution, codec, HDR, audio, source
- **MediaInfo parser** — extracts resolution, codec, HDR, audio codecs, languages, editions from release names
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

### Automation
- **Library refresh** — periodically syncs Jellyfin library cache
- **New release detection** — monitors for new releases matching your library
- **Quality monitoring** — checks if better versions are available
- **Notifications** — alerts for new releases, 4K, Ukrainian audio
- All automation is **disabled by default** — must be explicitly enabled

### Admin Panel
- Service status monitoring (UTOPIA, Jellyfin, qBittorrent, all integrations)
- Task scheduler with enable/disable and manual run
- Task execution history with details and errors
- Cache management with clear function
- Configuration viewer
- Log viewer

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

### qBittorrent Setup

The bridge expects qBittorrent WebUI to be accessible. If running qBittorrent in a container:

```bash
kiri run -d --name qbittorrent \
  -e WEBUI_PORT=8082 \
  -p 8082:8082 \
  -p 60956:60956 \
  -v /mnt/sata/containers/qbittorrent/config:/config \
  -v /mnt/data:/data \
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

| Variable | Default | Description |
|----------|---------|-------------|
| `UTP_API_TOKEN` | — | utp.to API token (required) |
| `UTP_BASE_URL` | `https://utp.to` | UTOPIA base URL |
| `JELLYFIN_URL` | — | Jellyfin server URL (required) |
| `JELLYFIN_USERNAME` | — | Jellyfin username (required) |
| `JELLYFIN_PASSWORD` | — | Jellyfin password (required) |
| `BRIDGE_PORT` | `8504` | Bridge server port |
| `QBITTORRENT_URL` | `http://127.0.0.1:8082` | qBittorrent WebUI URL |
| `QBITTORRENT_USERNAME` | `admin` | qBittorrent WebUI username |
| `QBITTORRENT_PASSWORD` | `adminadmin` | qBittorrent WebUI password |
| `QBITTORRENT_SAVE_PATH` | `/data/Movies` | Default download path |
| `AUTO_SEARCH_ENABLED` | `false` | Enable new release detection |
| `AUTO_SEARCH_INTERVAL` | `3600` | Search interval (seconds) |
| `AUTO_NOTIFY_ENABLED` | `false` | Enable notifications |
| `AUTO_4K_NOTIFY` | `false` | Notify on 4K releases |
| `AUTO_UKRAINIAN_NOTIFY` | `false` | Notify on Ukrainian audio |
| `REFRESH_INTERVAL` | `1800` | Library refresh interval |

Optional integrations (`RADARR_URL`, `RADARR_API_KEY`, `SONARR_*`, `PROWLARR_*`, `SEERR_*`, `BAZARR_*`, `NTFY_*`) are disabled when empty.

## API Endpoints

### Library
- `GET /` — Library browser (HTML)
- `GET /admin` — Admin panel (HTML)
- `GET /compare/{tmdb_id}` — Release comparison table (HTML)
- `GET /torrent/{id}` — Torrent details (HTML)

### Search
- `GET /api/search?tmdb_id=...` — Basic search
- `GET /api/advanced-search?tmdb_id=...&resolution=2160p&...` — Advanced search with filters
- `GET /api/compare/{tmdb_id}` — Comparison data (JSON)
- `GET /api/best/{tmdb_id}` — Best release for a movie/show

### qBittorrent
- `GET /api/qbittorrent/status` — Connection status
- `GET /api/qbittorrent/torrents` — List torrents
- `POST /api/qbittorrent/download?torrent_id=...` — Add torrent to qBittorrent

### Integrations
- `GET /api/integrations` — All integration statuses
- `GET /api/integrations/radarr/movies` — Radarr movies
- `POST /api/integrations/radarr/add?tmdb_id=...` — Add to Radarr
- `GET /api/integrations/sonarr/series` — Sonarr series
- `POST /api/integrations/sonarr/add?tvdb_id=...` — Add to Sonarr
- `GET /api/integrations/prowlarr/search?query=...` — Prowlarr search
- `GET /api/integrations/seerr/requests` — Seerr requests
- `GET /api/integrations/bazarr/missing` — Missing subtitles
- `POST /api/notify?title=...&message=...` — Send notification

### Tasks & Admin
- `GET /api/tasks` — List scheduled tasks
- `GET /api/tasks/history` — Task execution history
- `POST /api/tasks/{name}/run` — Manually run a task
- `POST /api/tasks/{name}/toggle?enabled=true` — Enable/disable task
- `GET /api/stats` — API statistics
- `POST /api/cache/clear` — Clear cache

## Testing

```bash
uv sync --extra dev
uv run pytest tests/ -v
```

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed design documentation.

## License

MIT
