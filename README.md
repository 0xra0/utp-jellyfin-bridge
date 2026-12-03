# UTP ↔ Jellyfin Bridge v2.0.4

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
- **Quality monitoring** — checks if better versions are available, comparing actual library quality (disabled by default); TV series are compared episode-by-episode and only complete-series releases can support a series-wide upgrade claim
- **Notifications** — alerts for new releases, 4K, Ukrainian audio (disabled by default)
- Release detection state is persisted to disk and survives application restarts
- Automatic torrent downloading is **disabled by default** and must be explicitly enabled

### Admin Panel
- Session-based authentication with HttpOnly, SameSite=Strict cookies
- Service status monitoring (UTOPIA, Jellyfin, qBittorrent, all integrations)
- Task scheduler with enable/disable and manual run
- Task execution history with details and errors
- Cache management with clear function
- Configuration viewer
- Log viewer (task history)
- XSS-safe DOM construction (no innerHTML with untrusted data)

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

# Install dependencies (locked, reproducible)
uv sync --frozen

# Configure
cp .env.example .env
# Edit .env with your settings — set ADMIN_API_KEY for production!

# Run
uv run uvicorn server:app --host 0.0.0.0 --port 8504
```

### Docker

```bash
# Fresh install: initialize configuration from the example (contains no secrets)
cp .env.example .env
# Edit .env: set UTP_API_TOKEN, ADMIN_API_KEY, Jellyfin and qBittorrent settings
docker compose up -d --build
```

`docker compose config --quiet` validates from a clean checkout once `.env` exists (CI creates it from `.env.example`). The image uses `uv sync --frozen` with the committed `uv.lock`.

The Docker image:
- Runs as a non-root user (`appuser`, UID 1000)
- Uses multi-stage builds for small image size
- Persists release detection state in a named volume (`/data/utp-bridge-state`)
- Health check on `/health` endpoint
- Graceful shutdown with 10-second timeout

### qBittorrent Setup

When using Docker Compose, the bridge communicates with qBittorrent over the internal Docker network using the service name `qbittorrent` as the hostname:

```bash
# .env
QBITTORRENT_URL=http://qbittorrent:8082
QBITTORRENT_USERNAME=your_username
QBITTORRENT_PASSWORD=your_password
QBITTORRENT_SAVE_PATH=/data/Movies
```

**Important:** There are no default qBittorrent credentials — you must set `QBITTORRENT_USERNAME` and `QBITTORRENT_PASSWORD` explicitly, and they must match the credentials configured in the qBittorrent WebUI (Settings → WebUI) inside the `qbittorrent` container. On a fresh install, first start qBittorrent, open its WebUI over the internal network (or temporarily publish port 8082 to localhost), set a username/password, then update `.env` and recreate the bridge container. The WebUI is not exposed publicly by default in docker-compose.yml. Uncomment the ports section only if you need external access, and change the default credentials first.

Both containers share the `media-data` volume, so download paths are consistent — qBittorrent downloads to `/data/Movies` and Jellyfin reads from the same path.

For externally hosted qBittorrent installations, simply set `QBITTORRENT_URL` to the full URL.

## Configuration

All configuration is via environment variables (`.env` file):

### Required

| Variable | Default | Description |
|----------|---------|-------------|
| `UTP_API_TOKEN` | — | utp.to API token (required) |
| `JELLYFIN_URL` | `http://127.0.0.1:8096` | Jellyfin server URL |
| `JELLYFIN_USERNAME` | — | Jellyfin username |
| `JELLYFIN_PASSWORD` | — | Jellyfin password |

### Authentication (REQUIRED for production)

| Variable | Default | Description |
|----------|---------|-------------|
| `ADMIN_API_KEY` | — | API key for admin/mutation endpoints (X-API-Key header). Placeholder/example values are rejected; generate one with `openssl rand -hex 32` |
| `ADMIN_PASSWORD` | — | Password for web panel login (falls back to ADMIN_API_KEY). Placeholder values are rejected |
| `PUBLIC_READ_ACCESS` | `false` | When `false`, library/torrent/search metadata endpoints also require auth; set `true` to allow anonymous read-only access |
| `SESSION_LIFETIME` | `43200` | Session lifetime in seconds (default: 12 hours) |
| `LOGIN_RATE_LIMIT` | `10` | Failed login attempts allowed per client within the window |
| `LOGIN_RATE_WINDOW` | `300` | Login rate-limit window (seconds) |
| `DEV_ALLOW_LOOPBACK` | `false` | Explicit dev-only unauthenticated loopback access; only applies when no credentials are configured |
| `TRUSTED_PROXY_HOSTS` | — | Comma-separated proxy IPs allowed to set `X-Forwarded-Proto` for Secure cookies (never for auth) |

### Server

| Variable | Default | Description |
|----------|---------|-------------|
| `BRIDGE_HOST` | `0.0.0.0` | Bind address |
| `BRIDGE_PORT` | `8504` | Server port |
| `CORS_ORIGINS` | — | Comma-separated allowed origins (empty = no CORS) |

### qBittorrent

| Variable | Default | Description |
|----------|---------|-------------|
| `QBITTORRENT_URL` | `http://qbittorrent:8082` | qBittorrent WebUI URL |
| `QBITTORRENT_USERNAME` | — | WebUI username (must be set) |
| `QBITTORRENT_PASSWORD` | — | WebUI password (must be set) |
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
| `IMAGE_PROXY_ALLOWED_HOSTS` | `image.tmdb.org,img.utp.pm,img.utp.to` | Comma-separated allowed image hosts (additional to defaults) |

### Optional Integrations

All disabled when empty:
- `RADARR_URL`, `RADARR_API_KEY`
- `SONARR_URL`, `SONARR_API_KEY`
- `PROWLARR_URL`, `PROWLARR_API_KEY`
- `SEERR_URL`, `SEERR_API_KEY`
- `BAZARR_URL`, `BAZARR_API_KEY`
- `NTFY_URL`, `NTFY_TOPIC`, `NTFY_TOKEN`

## Security

### Authentication Model

The bridge uses a dual authentication mechanism:

1. **API Key (programmatic access):** Set `ADMIN_API_KEY` and include `X-API-Key: <key>` header in requests. Used for API integrations, scripts, and automation.

2. **Session Cookie (web admin panel):** Log in at `/login` with `ADMIN_PASSWORD` (or `ADMIN_API_KEY` if no password is set). The server creates an HttpOnly, SameSite=Strict session cookie. Used for browser-based admin panel access.

**Fail-secure:** All sensitive endpoints require valid credentials. There is **no implicit loopback bypass** — a local reverse proxy would otherwise make every request appear to originate from 127.0.0.1 and bypass authentication. For local development without credentials, set `DEV_ALLOW_LOOPBACK=true` explicitly; this only applies when both `ADMIN_API_KEY` and `ADMIN_PASSWORD` are empty and the TCP connection really comes from 127.0.0.1/::1. Never enable it in production. Known placeholder secrets (e.g. `change-me-*`, `admin`, `password`) are rejected everywhere, so copying `.env.example` unchanged can never grant administrator access. If no valid credentials are configured and dev loopback is off, the admin panel and API are simply inaccessible.

**Public read access:** By default (`PUBLIC_READ_ACCESS=false`) the library browser, search pages, comparison pages, and JSON read APIs also require authentication. Set `PUBLIC_READ_ACCESS=true` only if you intentionally want anonymous read-only access to library and release metadata. Admin and mutation endpoints always require authentication regardless of this setting; `/health`, `/login`, and the login page stay public.

**Reverse proxies:** Forwarded headers (`X-Forwarded-For`, `X-Real-IP`) are never used for authentication. Only an address listed in `TRUSTED_PROXY_HOSTS` may supply `X-Forwarded-Proto` (Secure cookie detection) and `X-Forwarded-Host`/`X-Forwarded-Port` (CSRF origin matching). Configure the proxy to pass these when TLS terminates there; all other forwarded headers are ignored.

**Login security:** Credentials are accepted only in the POST body (JSON) — never in the query string. Comparisons are constant-time; credentials and tokens are never logged. Failed attempts are rate-limited per client (`LOGIN_RATE_LIMIT` / `LOGIN_RATE_WINDOW`, HTTP 429 when exceeded). Sessions expire per `SESSION_LIFETIME` and are invalidated on logout.

### Protected Endpoints

All mutation endpoints require authentication:
- `POST /api/qbittorrent/download`
- `POST /api/integrations/radarr/add`
- `POST /api/integrations/sonarr/add`
- `POST /api/notify`
- `POST /api/tasks/{name}/run`
- `POST /api/tasks/{name}/toggle`
- `POST /api/cache/clear`

Sensitive GET endpoints require authentication:
- `GET /api/user`
- `GET /api/stats`
- `GET /api/tasks`
- `GET /api/tasks/history`
- `GET /api/qbittorrent/status`
- `GET /api/qbittorrent/torrents`
- `GET /api/integrations`
- `GET /api/integrations/radarr/movies`
- `GET /api/integrations/sonarr/series`
- `GET /api/integrations/prowlarr/search`
- `GET /api/integrations/seerr/requests`
- `GET /api/integrations/bazarr/missing`
- `GET /img/proxy`
- `GET /admin`

Read-only metadata endpoints (require auth unless `PUBLIC_READ_ACCESS=true`):
- `GET /` (library browser)
- `GET /search/{item_id}` (search page)
- `GET /torrent/{id}` (torrent details)
- `GET /compare/{tmdb_id}` (comparison page)
- `GET /api/search/*`, `/api/advanced-search`, `/api/compare/*`, `/api/best/*`, `/api/torrent/*`, `/api/latest`

Always public:
- `GET /health` (no external integrations required)
- `GET /login` and its static assets

### CSRF Protection

- Session cookies use `HttpOnly` + `SameSite=Strict` to prevent CSRF attacks
- Session-authenticated POST/PUT/PATCH/DELETE requests **must** present a valid `Origin` header matching the effective origin (scheme, host, and port), including `POST /api/auth/logout`. Missing, `null`, malformed, or cross-origin values are rejected with HTTP 403. Behind a trusted proxy, only `TRUSTED_PROXY_HOSTS` may supply the effective scheme/host/port
- Logout is idempotent: an expired or absent session still returns 200 and clears the cookie. API-key clients remain unaffected
- API key authentication uses headers (not cookies) and does not require an Origin header, so legitimate programmatic clients continue to work
- No API keys are exposed in frontend JavaScript, URLs, or localStorage

### SSRF Protection

The image proxy (`/img/proxy`) implements defense-in-depth SSRF protection:

- **Hostname allowlist:** Only known image hosts (TMDB, UTOPIA) plus configurable extras
- **IP validation:** Only globally routable addresses pass; loopback, private, link-local, shared (100.64/10), benchmarking, documentation, reserved, multicast, unspecified, and IPv4-mapped IPv6 addresses are rejected. Applies identically to IP literals and every DNS answer
- **DNS resolution validation:** Resolves hostnames and checks *every* DNS record
- **DNS rebinding prevention:** The TCP connection is pinned to a validated IP; DNS is never re-resolved between validation and connect. TLS SNI/certificate verification still uses the original hostname. Regression tests exercise the real `httpcore.AsyncHTTPConnection` path against a local controlled backend, verifying the dialed IP, HTTP `Host` header, TLS SNI hostname, certificate-verification settings, independent redirect pinning, and connection cleanup on network errors/cancellation
- **Manual redirect handling:** Redirects are disabled at HTTP level; limited to 5 hops, each independently validated and pinned to its own validated IP
- **Protocol restriction:** Only HTTP and HTTPS allowed
- **Content-type validation:** Response must be an image type; malformed/missing `Content-Length` is ignored in favor of streaming enforcement
- **Size limit:** Responses are streamed and aborted as soon as the 10 MiB cap is exceeded
- **Timeouts:** Separate connect (5s) and read (15s) timeouts
- **Caching:** Successful images are cached as before; authentication is required to use the proxy

### XSS Protection

The admin panel uses safe DOM construction (`createElement`, `textContent`) instead of `innerHTML` for all untrusted data, including torrent names, task history, integration responses, and error messages.

### Recommended Production Setup

1. Set `ADMIN_API_KEY` to a strong random value
2. Set `ADMIN_PASSWORD` (or use the API key for login)
3. Run behind a reverse proxy with TLS (nginx, Caddy, Traefik)
4. Do not expose the bridge port publicly without authentication
5. Set qBittorrent credentials explicitly — no defaults are provided
6. Use Docker secrets or a secure `.env` file for all credentials

## API Endpoints

### Authentication
- `GET /login` — Login page (HTML)
- `POST /api/auth/login` — Create session (returns HttpOnly cookie)
- `POST /api/auth/logout` — Destroy session
- `GET /api/auth/status` — Check authentication status

### Web UI
- `GET /` — Library browser (HTML)
- `GET /admin` — Admin panel (HTML, requires auth)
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
- `GET /api/user` — UTOPIA user info *(auth)*

### qBittorrent
- `GET /api/qbittorrent/status` — Connection status *(auth)*
- `GET /api/qbittorrent/torrents` — List torrents *(auth)*
- `POST /api/qbittorrent/download?torrent_id=...` — Add torrent *(admin)*

### Integrations
- `GET /api/integrations` — All integration statuses *(auth)*
- `GET /api/integrations/radarr/movies` — Radarr movies *(auth)*
- `POST /api/integrations/radarr/add?tmdb_id=...` — Add to Radarr *(admin)*
- `GET /api/integrations/sonarr/series` — Sonarr series *(auth)*
- `POST /api/integrations/sonarr/add?tvdb_id=...` — Add to Sonarr *(admin)*
- `GET /api/integrations/prowlarr/search?query=...` — Prowlarr search *(auth)*
- `GET /api/integrations/seerr/requests` — Seerr requests *(auth)*
- `GET /api/integrations/bazarr/missing` — Missing subtitles *(auth)*
- `POST /api/notify?title=...&message=...` — Send notification *(admin)*

### Tasks & Admin
- `GET /api/tasks` — List scheduled tasks *(auth)*
- `GET /api/tasks/history` — Task execution history *(auth)*
- `POST /api/tasks/{name}/run` — Manually run a task *(admin)*
- `POST /api/tasks/{name}/toggle?enabled=true` — Enable/disable task *(admin)*
- `GET /api/stats` — API statistics *(auth)*
- `POST /api/cache/clear` — Clear cache *(admin)*

### Other
- `GET /health` — Health check (public)
- `GET /img/proxy?url=...` — Image proxy *(auth)*, SSRF-protected

*(auth)* = requires `X-API-Key` header or session cookie (unauthenticated loopback only with explicit `DEV_ALLOW_LOOPBACK=true`)
*(admin)* = requires `X-API-Key` header or session cookie

## Testing

```bash
# Install dev dependencies
uv sync --frozen --extra dev

# Run all tests
uv run pytest tests/ -v

# Run specific test category
uv run pytest tests/test_server_auth.py -v
uv run pytest tests/test_image_provider.py -v
```

Tests use mocks for all external services (UTOPIA, Jellyfin, qBittorrent, integrations), except the pinned-connection regression tests, which use a local test HTTP server with a controlled httpcore network backend. No real credentials, external websites, or public DNS are required. The known Starlette/httpx TestClient deprecation is filtered narrowly in `pyproject.toml` rather than by upgrading the locked client.

CI additionally runs a **Docker runtime smoke test**: it builds the image, starts a real container with test-only credentials, waits for `/health` to return 200, verifies an unauthenticated protected endpoint returns 401, collects logs on failure, and always removes the container. No external Jellyfin/UTOPIA/qBittorrent services are needed. The health endpoint does not depend on those integrations.

### Test Coverage

- **test_server_auth.py** — Authentication, authorization, session management, CSRF origin checks (including logout), fail-secure behavior
- **test_image_provider.py** — SSRF protection (IPs, DNS, redirects, size, content-type), real pinned-connection verification (dial IP, Host, SNI, TLS verification config, redirect pinning, cleanup), image extraction
- **test_integration_manager.py** — All integrations, health checks, disabled vs unhealthy, timeouts
- **test_automation.py** — Release detection, state persistence, episode-level quality comparison, release-coverage classification, three-state failure classification
- **test_task_scheduler.py** — Overlap prevention, cancellation, task toggling, history
- **test_qbittorrent_client.py** — Auth, session renewal, torrent operations
- **test_utp_client.py** — API failures, retries, caching, stats
- **test_jellyfin_client.py** — Auth, 401 re-auth, item parsing
- **test_media_info_parser.py** — Release name parsing, MediaInfo analysis
- **test_torrent_search.py** — Filtering, sorting, comparison
- **test_cache_manager.py** — Cache operations

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed design documentation.

## Troubleshooting

- **Admin panel shows "Not authenticated"**: Log in at `/login` with your `ADMIN_PASSWORD` or `ADMIN_API_KEY`
- **API returns 401**: Include `X-API-Key` header with your `ADMIN_API_KEY` value
- **Jellyfin auth fails**: Verify `JELLYFIN_URL`, `JELLYFIN_USERNAME`, `JELLYFIN_PASSWORD`
- **UTOPIA API errors**: Check `UTP_API_TOKEN` is valid
- **qBittorrent offline**: Ensure WebUI is enabled, credentials are set, and `QBITTORRENT_URL` uses the Docker service name (`qbittorrent`) when in Compose
- **No search results**: Verify the library item has TMDB/IMDb/TVDB IDs in Jellyfin
- **Image proxy returns 502**: URL host not in allowlist — add via `IMAGE_PROXY_ALLOWED_HOSTS`

## Known Limitations

- UTOPIA API does not provide alternative/localized posters — only a single TMDB poster per torrent
- `magnet_link` is usually null in the API — downloads use `.torrent` files via `download_link`
- No dedicated categories/types/resolutions list endpoints in UTOPIA API
- Quality scoring is heuristic-based (resolution, codec, HDR, audio, source) and may not match subjective quality
- Release detection state is file-based (JSON) — not suitable for multi-instance deployments without shared storage
- Library quality comparison uses Jellyfin `MediaStreams` metadata (resolution from video dimensions, HDR from video range/color transfer). Movies use their own streams; TV series are inspected episode-by-episode (paginated) and an upgrade is only claimed for the whole series when every episode has known quality that the release improves on **and** the release metadata identifies a complete series. Season-only, individual-episode, and unrecognised release coverage are reported as limitations, never as series-wide upgrades. Missing episodes/streams are reported as limitations rather than guessed; individual failures are counted as partial or total failures. Unknown characteristics are never treated as SDR or a known resolution. Audio stream details are available in `MediaStreams` but are not yet part of the upgrade score.

## License

MIT
