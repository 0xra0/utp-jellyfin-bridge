# UTP ↔ Jellyfin Bridge

A lightweight bridge between [Jellyfin](https://jellyfin.org) and [utp.to](https://utp.to) (UNIT3D tracker engine) that lets you search for available torrents on utp.to for movies and TV shows in your Jellyfin library.

## Features

- 🎬 **Library browser** — displays all movies and TV shows from your Jellyfin library with posters
- 🔍 **TMDB-based search** — searches utp.to by TMDB ID for precise matching
- 📊 **Torrent details** — shows resolution, size, seeders/leechers, freeleech status, upload date
- ⬇️ **Download links** — direct download and details page links for each torrent
- 🌐 **JSON API** — programmatic access for integration with other tools
- 🎨 **Dark UI** — clean, Jellyfin-inspired dark theme

## How it works

1. Reads your Jellyfin library via the Jellyfin API (fetches all movies and series with their TMDB/IMDB IDs)
2. When you click a movie or show, searches utp.to using the UNIT3D `/api/torrents/filter?tmdbId=` endpoint
3. Displays all matching torrents in a table with download links

## Setup

### Prerequisites

- [Jellyfin](https://jellyfin.org) server running and accessible
- A utp.to account with an API key (generate one at: Profile → Settings → API Key)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)

### Installation

```bash
git clone https://github.com/0xra0/utp-jellyfin-bridge.git
cd utp-jellyfin-bridge
uv sync
```

### Configuration

Copy the example env file and fill in your credentials:

```bash
cp .env.example .env
```

Edit `.env`:

```ini
# utp.to API token (get from: Profile → Settings → API Key)
UTP_API_TOKEN=your_utp_api_token_here
UTP_BASE_URL=https://utp.to

# Jellyfin connection
JELLYFIN_URL=http://127.0.0.1:8096
JELLYFIN_USERNAME=your_jellyfin_user
JELLYFIN_PASSWORD=your_jellyfin_password

# Bridge server
BRIDGE_HOST=0.0.0.0
BRIDGE_PORT=8504
```

### Running

```bash
uv run uvicorn server:app --host 0.0.0.0 --port 8504
```

Open `http://localhost:8504` in your browser.

### Running as a service (runit/void linux)

Create `/etc/sv/utp-bridge/run`:

```bash
#!/usr/bin/zsh
setopt errexit
cd /path/to/utp-jellyfin-bridge
exec chpst -u youruser:youruser env \
    HOME=/home/youruser \
    PATH=/usr/bin:/bin \
    uv run --no-sync --env-file .env \
    uvicorn server:app --host 0.0.0.0 --port 8504
```

## API endpoints

| Endpoint | Description |
|---|---|
| `GET /` | Library browser (HTML) |
| `GET /search/{jellyfin_item_id}` | Search utp.to for a specific library item (HTML) |
| `GET /api/search/{tmdb_id}` | Search utp.to by TMDB ID (JSON) |
| `GET /api/user` | Get utp.to user info (JSON) |
| `GET /health` | Health check |

### JSON API example

```bash
curl http://localhost:8504/api/search/335984
```

```json
{
  "tmdb_id": 335984,
  "count": 7,
  "torrents": [
    {
      "id": "40264",
      "name": "Blade Runner 2049 2017 CORE WEB-DL 2160p HDR-UTOPIA",
      "category": "Movies",
      "resolution": "2160p",
      "size": 96560072223,
      "size_human": "89.9 GiB",
      "seeders": 2,
      "leechers": 0,
      "freeleech": "100%",
      "download_link": "https://utp.to/torrent/download/40264.xxx",
      "details_link": "https://utp.to/torrents/40264"
    }
  ]
}
```

## Tech stack

- **[FastAPI](https://fastapi.tiangolo.com)** — async web framework
- **[httpx](https://www.python-httpx.org)** — async HTTP client
- **[Jinja2](https://jinja.palletsprojects.com)** — HTML templates
- **[uv](https://docs.astral.sh/uv/)** — Python package manager

## License

MIT
