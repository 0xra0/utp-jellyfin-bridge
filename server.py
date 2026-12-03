"""
FastAPI web server bridging Jellyfin and utp.to.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from dotenv import load_dotenv
import httpx
from fastapi import FastAPI, Request, Query, Depends, HTTPException, Security, Cookie
from fastapi.security import APIKeyHeader
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from utp_client import UtpClient
from jellyfin_client import JellyfinClient
from cache_manager import CacheManager
from image_provider import ImageProvider, get_torrent_images, upgrade_tmdb_poster
from torrent_search import TorrentSearch, SearchFilters
from qbittorrent_client import QBittorrentClient
from integration_manager import IntegrationManager
from task_scheduler import TaskScheduler
from automation import AutomationTasks

load_dotenv()

# --- Logging ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("utp-bridge")

# --- Config ---
UTP_TOKEN = os.getenv("UTP_API_TOKEN", "")
UTP_BASE = os.getenv("UTP_BASE_URL", "https://utp.to")
JF_URL = os.getenv("JELLYFIN_URL", "http://127.0.0.1:8096")
JF_USER = os.getenv("JELLYFIN_USERNAME", "")
JF_PASS = os.getenv("JELLYFIN_PASSWORD", "")
BRIDGE_HOST = os.getenv("BRIDGE_HOST", "0.0.0.0")
BRIDGE_PORT = int(os.getenv("BRIDGE_PORT", "8504"))

# qBittorrent — credentials must be set explicitly, no insecure defaults
QB_URL = os.getenv("QBITTORRENT_URL", "http://qbittorrent:8082")
QB_USER = os.getenv("QBITTORRENT_USERNAME", "")
QB_PASS = os.getenv("QBITTORRENT_PASSWORD", "")
QB_SAVE_PATH = os.getenv("QBITTORRENT_SAVE_PATH", "/data/Movies")

# Admin API key — required for all admin/mutation/sensitive endpoints.
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "")

# Admin password for web panel login (session-based auth).
# If not set, the web admin panel uses ADMIN_API_KEY for login.
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

# Explicit opt-in development mode. Off by default: unauthenticated loopback
# access is NEVER implicit (a local reverse proxy would bypass authentication).
DEV_ALLOW_LOOPBACK = os.getenv("DEV_ALLOW_LOOPBACK", "false").lower() == "true"

# Comma-separated proxy addresses allowed to supply X-Forwarded-Proto for
# Secure cookie detection. Forwarded headers are ignored for authentication.
TRUSTED_PROXY_HOSTS = {
    h.strip() for h in os.getenv("TRUSTED_PROXY_HOSTS", "").split(",") if h.strip()
}

# Login brute-force protection: max failed attempts per client within window.
LOGIN_RATE_LIMIT = int(os.getenv("LOGIN_RATE_LIMIT", "10"))
LOGIN_RATE_WINDOW = int(os.getenv("LOGIN_RATE_WINDOW", "300"))

# Session lifetime in seconds (default 12 hours)
SESSION_LIFETIME = int(os.getenv("SESSION_LIFETIME", "43200"))

# Login attempts: client host -> list of failed-attempt timestamps.
_login_attempts: dict[str, list[float]] = {}

# Known placeholder secrets that must never grant administrator access.
_PLACEHOLDER_SECRETS = {
    "change-me-to-a-strong-random-string",
    "change-me", "change-me-to-a-strong-random-string", "changeme",
    "your_api_key_here", "your-api-key-here", "admin", "password",
    "secret", "test", "default", "placeholder",
}

# When false (default), endpoints exposing library/torrent/search metadata
# require authentication. Admin and mutation endpoints always require it.
PUBLIC_READ_ACCESS = os.getenv("PUBLIC_READ_ACCESS", "false").lower() == "true"

# CORS (if needed for external dashboards)
CORS_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()
]

# --- Globals ---
utp: UtpClient | None = None
jf: JellyfinClient | None = None
cache: CacheManager | None = None
images: ImageProvider | None = None
search_engine: TorrentSearch | None = None
qb: QBittorrentClient | None = None
integrations: IntegrationManager | None = None
scheduler: TaskScheduler | None = None
automation: AutomationTasks | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global utp, jf, cache, images, search_engine, qb, integrations, scheduler, automation

    # Validate required configuration
    if not UTP_TOKEN:
        logger.error("UTP_API_TOKEN is not set — the bridge cannot function without it")
        raise RuntimeError("UTP_API_TOKEN is required")
    if not JF_URL or not JF_USER:
        logger.warning("Jellyfin credentials not configured — library features will be unavailable")

    cache = CacheManager()
    await cache.start()
    utp = UtpClient(UTP_TOKEN, UTP_BASE, cache=cache)
    jf = JellyfinClient(JF_URL, JF_USER, JF_PASS, cache=cache)
    images = ImageProvider(cache=cache)
    search_engine = TorrentSearch(utp)
    qb = QBittorrentClient(QB_URL, QB_USER, QB_PASS)
    integrations = IntegrationManager()
    scheduler = TaskScheduler()
    automation = AutomationTasks(utp, jf, search_engine, qb, integrations)

    # Register automated tasks (all disabled by default)
    scheduler.register(
        "refresh_library",
        automation.refresh_library,
        interval=int(os.getenv("REFRESH_INTERVAL", "1800")),
        enabled=True,  # Safe: just refreshes cache
    )
    scheduler.register(
        "detect_new_releases",
        automation.detect_new_releases,
        interval=int(os.getenv("AUTO_SEARCH_INTERVAL", "3600")),
        enabled=os.getenv("AUTO_SEARCH_ENABLED", "false").lower() == "true",
    )
    scheduler.register(
        "check_library_quality",
        automation.check_library_quality,
        interval=int(os.getenv("QUALITY_CHECK_INTERVAL", "7200")),
        enabled=os.getenv("QUALITY_CHECK_ENABLED", "false").lower() == "true",
    )
    await scheduler.start()
    try:
        await jf.authenticate()
    except Exception as e:
        logger.warning("Jellyfin auth failed: %s", e)
    logger.info("Bridge started on %s:%s", BRIDGE_HOST, BRIDGE_PORT)
    yield
    await utp.close()
    await jf.close()
    await images.close()
    await qb.close()
    await integrations.close()
    await scheduler.stop()
    await cache.stop()
    logger.info("Bridge stopped")


app = FastAPI(title="UTP ↔ Jellyfin Bridge", version="2.0.4", lifespan=lifespan)
templates = Jinja2Templates(directory="templates")

# Optional CORS
if CORS_ORIGINS:
    from fastapi.middleware.cors import CORSMiddleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

# API key header for admin endpoints
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

# In-memory session store: session_token -> expiry timestamp
# (cleared on restart, which is acceptable for session cookies)
_sessions: dict[str, float] = {}


def _is_loopback(request: Request) -> bool:
    """Check if the request originates from a loopback address."""
    client = request.client
    if not client or not client.host:
        return False
    host = client.host
    return host in ("127.0.0.1", "::1", "localhost")


def _is_placeholder_secret(value: str | None) -> bool:
    """Reject common placeholder credentials copied from examples/docs."""
    if not isinstance(value, str) or not value:
        return True
    normalized = value.strip().lower()
    return (
        normalized in _PLACEHOLDER_SECRETS
        or normalized.startswith("change-me")
        or normalized.startswith("your-")
        or normalized.startswith("your_")
    )


def _check_api_key(api_key: str | None) -> bool:
    """Constant-time comparison of API key; placeholders never authenticate."""
    if _is_placeholder_secret(ADMIN_API_KEY):
        return False
    if not api_key:
        return False
    return hmac.compare_digest(api_key, ADMIN_API_KEY)


def _check_session(session_token: str | None) -> bool:
    """Validate a session token and clean up expired sessions."""
    if not session_token:
        return False
    expiry = _sessions.get(session_token)
    if expiry is None:
        return False
    if time.time() > expiry:
        _sessions.pop(session_token, None)
        return False
    return True


def _is_trusted_proxy(request: Request) -> bool:
    return bool(
        request.client
        and request.client.host in TRUSTED_PROXY_HOSTS
    )


def _is_https(request: Request) -> bool:
    """Detect HTTPS. Forwarded headers are trusted only from configured proxies."""
    if request.url.scheme == "https":
        return True
    if _is_trusted_proxy(request):
        return request.headers.get("x-forwarded-proto", "").lower() == "https"
    return False


def _effective_origin(request: Request) -> tuple[str, str, int | None]:
    """Return (scheme, host, port) of the externally visible origin.

    Only explicitly configured trusted proxies may override scheme/host/port.
    Untrusted forwarded headers are ignored entirely.
    """
    scheme = "https" if _is_https(request) else "http"
    host = request.url.hostname or ""
    port = request.url.port
    if _is_trusted_proxy(request):
        forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        if forwarded_host:
            if ":" in forwarded_host and not forwarded_host.startswith("["):
                host, _, port_str = forwarded_host.rpartition(":")
                try:
                    port = int(port_str)
                except ValueError:
                    port = None
            else:
                host = forwarded_host.strip("[]")
        forwarded_port = request.headers.get("x-forwarded-port", "").split(",")[0].strip()
        if forwarded_port.isdigit():
            port = int(forwarded_port)
    return scheme, host.lower(), port


def _origin_allowed(request: Request, origin: str | None) -> bool:
    """Require an exact, normalized same-origin match for session writes."""
    if not origin or origin.strip().lower() == "null":
        return False
    try:
        parsed = httpx.URL(origin)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.host:
        return False
    expected_scheme, expected_host, expected_port = _effective_origin(request)
    actual_port = parsed.port
    if actual_port is None:
        actual_port = 443 if parsed.scheme == "https" else 80
    if expected_port is None:
        expected_port = 443 if expected_scheme == "https" else 80
    return (
        parsed.scheme.lower() == expected_scheme
        and parsed.host.lower() == expected_host
        and actual_port == expected_port
    )


def _dev_loopback_allowed(request: Request) -> bool:
    """Explicit, opt-in local development access only when no key is set."""
    return (
        DEV_ALLOW_LOOPBACK
        and _is_placeholder_secret(ADMIN_API_KEY)
        and _is_placeholder_secret(ADMIN_PASSWORD)
        and _is_loopback(request)
    )


def require_admin(
    request: Request,
    api_key: str = Security(_api_key_header),
    session: str | None = Cookie(None, alias="utp_admin_session"),
):
    """Enforce authentication on every sensitive endpoint.

    Accepted: valid ``X-API-Key``, or a valid session cookie. Forwarded
    headers are never used for authentication. With no credentials
    configured, access is denied unless ``DEV_ALLOW_LOOPBACK=true`` is
    explicitly set and the connection really originates from loopback.
    """
    if _check_api_key(api_key):
        return {"method": "api_key"}
    if _check_session(session):
        # Session-authenticated state changes must present a valid, explicit
        # same-origin Origin header. API-key clients bypass this by design.
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not _origin_allowed(request, request.headers.get("origin")):
                raise HTTPException(status_code=403, detail="Cross-origin request rejected")
        return {"method": "session"}
    if _dev_loopback_allowed(request):
        return {"method": "loopback"}
    raise HTTPException(status_code=401, detail="Authentication required")


# Backwards-compatible dependency name; loopback access is no longer implicit.
require_admin_or_loopback = require_admin


def require_public_read(
    request: Request,
    api_key: str = Security(_api_key_header),
    session: str | None = Cookie(None, alias="utp_admin_session"),
):
    """Gate metadata read endpoints unless PUBLIC_READ_ACCESS=true.

    Mirrors ``require_admin`` without CSRF checks (reads are non-mutating) so
    FastAPI injects credentials properly. Admin and mutation endpoints never
    use this dependency.
    """
    if PUBLIC_READ_ACCESS:
        return {"method": "public"}
    if _check_api_key(api_key):
        return {"method": "api_key"}
    if _check_session(session) or _dev_loopback_allowed(request):
        return {"method": "session" if session else "loopback"}
    raise HTTPException(status_code=401, detail="Authentication required")


# --- Web UI ---

@app.get("/", response_class=HTMLResponse)
async def index(request: Request, _auth=Depends(require_public_read)):
    """Show library items with links to search utp.to."""
    try:
        items = await jf.get_library_items()
    except Exception as e:
        logger.error("Failed to load library: %s", e)
        return HTMLResponse(
            f"<p style='color:#aa4444'>Failed to load Jellyfin library: {e}</p>",
            status_code=502,
        )
    movies = [i for i in items if i.type == "Movie"]
    series = [i for i in items if i.type == "Series"]
    return templates.TemplateResponse(
        request, "index.html", {"movies": movies, "series": series}
    )


@app.get("/admin", response_class=HTMLResponse)
async def admin(request: Request, _auth=Depends(require_admin)):
    """Admin panel: settings, monitoring, logs, task queue, cache management."""
    return templates.TemplateResponse(request, "admin.html", {})


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """Login page for the admin panel."""
    return templates.TemplateResponse(request, "login.html", {})


@app.post("/api/auth/login")
async def api_login(request: Request):
    """Authenticate and create a session cookie for the admin panel.

    Credentials are accepted only in the JSON/form POST body — never in the
    query string, where they would leak into logs and proxy history.
    """
    client_host = request.client.host if request.client else "unknown"
    now = time.time()
    attempts = [t for t in _login_attempts.get(client_host, [])
                if now - t < LOGIN_RATE_WINDOW]
    if len(attempts) >= LOGIN_RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many login attempts")

    credential = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            credential = body.get("password") or body.get("api_key")
    except Exception:
        # The web form posts JSON (see templates/login.html); no multipart
        # dependency is needed. An absent/invalid body is just a bad login.
        credential = None
    if not isinstance(credential, str) or not credential:
        credential = None

    authenticated = False
    if credential:
        # Compare against both secrets in constant time regardless of which
        # one matched, to avoid leaking configuration through timing.
        password_ok = not _is_placeholder_secret(ADMIN_PASSWORD) and hmac.compare_digest(
            credential, ADMIN_PASSWORD
        )
        key_ok = not _is_placeholder_secret(ADMIN_API_KEY) and hmac.compare_digest(
            credential, ADMIN_API_KEY
        )
        authenticated = password_ok or key_ok
    elif _dev_loopback_allowed(request):
        authenticated = True

    if not authenticated:
        _login_attempts[client_host] = attempts + [now]
        raise HTTPException(status_code=401, detail="Invalid credentials")

    _login_attempts.pop(client_host, None)
    token = secrets.token_urlsafe(32)
    _sessions[token] = now + SESSION_LIFETIME

    secure = _is_https(request)
    response = JSONResponse({"success": True})
    response.set_cookie(
        key="utp_admin_session",
        value=token,
        max_age=SESSION_LIFETIME,
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/",
    )
    return response


@app.post("/api/auth/logout")
async def api_logout(
    request: Request,
    session: str | None = Cookie(None, alias="utp_admin_session"),
):
    """Destroy the admin session.

    Session-authenticated logout is a state-changing operation, so it requires
    the same explicit same-origin Origin header as other session writes. An
    invalid/expired session still gets an idempotent 200 with cookie deletion.
    """
    if _check_session(session):
        if not _origin_allowed(request, request.headers.get("origin")):
            raise HTTPException(status_code=403, detail="Cross-origin request rejected")
    if session:
        _sessions.pop(session, None)
    response = JSONResponse({"success": True})
    response.delete_cookie("utp_admin_session", path="/")
    return response


@app.get("/api/auth/status")
async def api_auth_status(
    request: Request,
    api_key: str = Security(_api_key_header),
    session: str | None = Cookie(None, alias="utp_admin_session"),
):
    """Check if the current request is authenticated."""
    if _check_api_key(api_key):
        return {"authenticated": True, "method": "api_key"}
    if _check_session(session):
        return {"authenticated": True, "method": "session"}
    if _dev_loopback_allowed(request):
        return {"authenticated": True, "method": "loopback"}
    return {"authenticated": False}


@app.get("/search/{item_id}", response_class=HTMLResponse)
async def search_for_item(request: Request, item_id: str, _auth=Depends(require_public_read)):
    """Search utp.to for torrents matching a Jellyfin library item."""
    item = await jf.get_item(item_id)
    if not item:
        return HTMLResponse("<p>Item not found</p>", status_code=404)

    torrents: list = []
    searched_by = ""
    error_msg = ""

    try:
        if item.tmdb_id:
            tmdb_type = "tv" if item.type == "Series" else "movie"
            torrents = await utp.search_by_tmdb(int(item.tmdb_id), tmdb_type)
            searched_by = f"TMDB ID {item.tmdb_id}"
        elif item.imdb_id:
            torrents = await utp.search_by_imdb(item.imdb_id)
            searched_by = f"IMDb ID {item.imdb_id}"
        elif item.tvdb_id:
            torrents = await utp.search_by_tvdb(item.tvdb_id)
            searched_by = f"TVDB ID {item.tvdb_id}"
        else:
            torrents = await utp.search_by_name(item.name)
            searched_by = f"name: '{item.name}'"
    except Exception as e:
        logger.error("Search failed for item %s: %s", item_id, e)
        error_msg = str(e)

    return templates.TemplateResponse(
        request, "search.html",
        {"item": item, "torrents": torrents, "searched_by": searched_by,
         "error": error_msg},
    )


@app.get("/torrent/{torrent_id}", response_class=HTMLResponse)
async def torrent_detail(request: Request, torrent_id: str, _auth=Depends(require_public_read)):
    """Show detailed torrent info with MediaInfo analysis."""
    try:
        torrent = await utp.get_torrent(torrent_id)
    except Exception as e:
        logger.error("Failed to fetch torrent %s: %s", torrent_id, e)
        return HTMLResponse(
            f"<p style='color:#aa4444'>Failed to fetch torrent: {e}</p>",
            status_code=502,
        )
    if not torrent:
        return HTMLResponse("<p>Torrent not found</p>", status_code=404)
    analysis = torrent.analysis
    torrent_images = get_torrent_images(torrent)
    return templates.TemplateResponse(
        request, "torrent_detail.html",
        {
            "torrent": torrent,
            "analysis": analysis,
            "images": torrent_images,
        },
    )


# --- JSON API ---

@app.get("/api/search/{tmdb_id}")
async def api_search(
    tmdb_id: int,
    _auth=Depends(require_public_read),
    tmdb_type: str = Query("movie"),
    sort: str | None = Query(None),
    direction: str = Query("desc"),
):
    """JSON API: search utp.to by TMDB ID."""
    try:
        torrents = await utp.search_by_tmdb(tmdb_id, tmdb_type)
    except Exception as e:
        logger.error("API search failed for tmdb %s: %s", tmdb_id, e)
        return JSONResponse({"error": str(e)}, status_code=502)
    if sort:
        # Client-side sort since API sort may not work for all fields
        reverse = direction == "desc"
        if sort == "seeders":
            torrents.sort(key=lambda t: t.seeders, reverse=reverse)
        elif sort == "size":
            torrents.sort(key=lambda t: t.size, reverse=reverse)
        elif sort == "created_at":
            torrents.sort(key=lambda t: t.created_at, reverse=reverse)
    return JSONResponse(
        {
            "tmdb_id": tmdb_id,
            "count": len(torrents),
            "torrents": [t.to_dict() for t in torrents],
        }
    )


@app.get("/api/search")
async def api_search_multi(
    _auth=Depends(require_public_read),
    tmdb_id: int | None = Query(None),
    imdb_id: str | None = Query(None),
    tvdb_id: str | None = Query(None),
    name: str | None = Query(None),
    sort: str | None = Query(None),
    direction: str = Query("desc"),
    freeleech: bool | None = Query(None),
    internal: bool | None = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(25, ge=1, le=100),
):
    """JSON API: unified search with all filters."""
    torrents = await utp.search(
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        tvdb_id=tvdb_id,
        name=name,
        sort=sort,
        direction=direction,
        page=page,
        per_page=per_page,
        freeleech=freeleech,
        internal=internal,
    )
    return JSONResponse(
        {
            "count": len(torrents),
            "filters": {
                k: v for k, v in {
                    "tmdb_id": tmdb_id, "imdb_id": imdb_id,
                    "tvdb_id": tvdb_id, "name": name,
                    "freeleech": freeleech, "internal": internal,
                }.items() if v is not None
            },
            "torrents": [t.to_dict() for t in torrents],
        }
    )


@app.get("/api/torrent/{torrent_id}")
async def api_torrent_detail(torrent_id: str, _auth=Depends(require_public_read)):
    """JSON API: get detailed torrent info with MediaInfo analysis."""
    torrent = await utp.get_torrent(torrent_id)
    if not torrent:
        return JSONResponse({"error": "Not found"}, status_code=404)
    a = torrent.analysis
    return JSONResponse(
        {
            **torrent.to_dict(),
            "analysis": {
                "resolution": a.resolution,
                "video_codec": a.video_codec,
                "hdr": a.hdr,
                "audio_codecs": a.audio_codecs,
                "audio_languages": a.audio_languages,
                "subtitle_languages": a.subtitle_languages,
                "has_ukrainian_audio": a.has_ukrainian_audio,
                "has_ukrainian_subs": a.has_ukrainian_subs,
                "has_english_audio": a.has_english_audio,
                "multichannel": a.multichannel,
                "edition": a.edition,
                "quality_score": a.quality_score,
                "source": a.name_source,
                "video": {
                    "codec": a.video.codec,
                    "bit_depth": a.video.bit_depth,
                    "width": a.video.width,
                    "height": a.video.height,
                    "hdr_format": a.video.hdr_format,
                    "bit_rate": a.video.bit_rate,
                },
                "audio_tracks": [
                    {
                        "codec": t.codec, "channels": t.channels,
                        "language": t.language, "bit_rate": t.bit_rate,
                        "title": t.title, "default": t.default, "forced": t.forced,
                    }
                    for t in a.audio_tracks
                ],
                "subtitle_tracks": [
                    {
                        "codec": t.codec, "language": t.language,
                        "title": t.title, "default": t.default, "forced": t.forced,
                    }
                    for t in a.subtitle_tracks
                ],
            },
            "files": torrent.files,
        }
    )


@app.get("/api/user")
async def api_user(_auth=Depends(require_admin)):
    """JSON API: get utp.to user info."""
    return await utp.get_user()


@app.get("/api/latest")
async def api_latest(per_page: int = Query(25, ge=1, le=100), _auth=Depends(require_public_read)):
    """JSON API: get latest torrents."""
    torrents = await utp.get_latest(per_page)
    return JSONResponse(
        {"count": len(torrents), "torrents": [t.to_dict() for t in torrents]}
    )


@app.get("/api/compare/{tmdb_id}")
async def api_compare(tmdb_id: int, tmdb_type: str = Query("movie"), _auth=Depends(require_public_read)):
    """JSON API: compare all releases for a movie/show."""
    torrents = await utp.search_by_tmdb(tmdb_id, tmdb_type)
    comparison = []
    for t in torrents:
        a = t.analysis
        comparison.append({
            "id": t.id,
            "name": t.name,
            "year": t.release_year,
            "category": t.category,
            "resolution": a.resolution or t.resolution,
            "video_codec": a.video_codec,
            "source": a.name_source or t.type,
            "hdr": a.hdr,
            "audio_codecs": a.audio_codecs,
            "audio_languages": a.audio_languages,
            "subtitle_languages": a.subtitle_languages,
            "has_ukrainian_audio": a.has_ukrainian_audio,
            "has_ukrainian_subs": a.has_ukrainian_subs,
            "size": t.size,
            "size_human": t.size_human,
            "seeders": t.seeders,
            "leechers": t.leechers,
            "freeleech": t.freeleech,
            "internal": t.internal,
            "created_at": t.created_at,
            "quality_score": a.quality_score,
            "edition": a.edition,
            "details_link": t.details_link,
            "download_link": t.download_link,
        })
    # Sort by quality score descending
    comparison.sort(key=lambda x: x["quality_score"], reverse=True)
    return JSONResponse(
        {"tmdb_id": tmdb_id, "count": len(comparison), "releases": comparison}
    )


# --- Advanced search ---

@app.get("/api/advanced-search")
async def api_advanced_search(
    _auth=Depends(require_public_read),
    tmdb_id: int | None = Query(None),
    imdb_id: str | None = Query(None),
    tvdb_id: str | None = Query(None),
    name: str | None = Query(None),
    tmdb_type: str = Query("movie"),
    freeleech: bool | None = Query(None),
    internal: bool | None = Query(None),
    resolution: str | None = Query(None),
    video_codec: str | None = Query(None),
    source: str | None = Query(None),
    hdr: str | None = Query(None),
    has_ukrainian_audio: bool | None = Query(None),
    has_ukrainian_subs: bool | None = Query(None),
    has_english_audio: bool | None = Query(None),
    min_seeders: int | None = Query(None),
    max_size: int | None = Query(None),
    min_size: int | None = Query(None),
    edition: str | None = Query(None),
    multichannel: bool | None = Query(None),
    sort_by: str = Query("quality_score"),
    sort_dir: str = Query("desc"),
    page: int = Query(1, ge=1),
    per_page: int = Query(25, ge=1, le=100),
):
    """JSON API: advanced search with all filters and sorting."""
    filters = SearchFilters(
        tmdb_id=tmdb_id, imdb_id=imdb_id, tvdb_id=tvdb_id, name=name,
        tmdb_type=tmdb_type, freeleech=freeleech, internal=internal,
        resolution=resolution, video_codec=video_codec, source=source, hdr=hdr,
        has_ukrainian_audio=has_ukrainian_audio,
        has_ukrainian_subs=has_ukrainian_subs,
        has_english_audio=has_english_audio,
        min_seeders=min_seeders, max_size=max_size, min_size=min_size,
        edition=edition, multichannel=multichannel,
        sort_by=sort_by, sort_dir=sort_dir, page=page, per_page=per_page,
    )
    torrents = await search_engine.search(filters)
    available = search_engine.get_available_filters(torrents)
    best = search_engine.get_best_release(torrents)
    return JSONResponse({
        "count": len(torrents),
        "filters_applied": {k: v for k, v in filters.__dict__.items() if v is not None},
        "available_filters": available,
        "best_release": best.to_dict() if best else None,
        "torrents": [t.to_dict() for t in torrents],
    })


@app.get("/compare/{tmdb_id}", response_class=HTMLResponse)
async def compare_page(request: Request, tmdb_id: int, tmdb_type: str = Query("movie"), _auth=Depends(require_public_read)):
    """Web UI: release comparison table for a movie/show."""
    try:
        torrents = await utp.search_by_tmdb(tmdb_id, tmdb_type)
    except Exception as e:
        logger.error("Compare page failed for tmdb %s: %s", tmdb_id, e)
        return HTMLResponse(
            f"<p style='color:#aa4444'>Failed to search: {e}</p>",
            status_code=502,
        )
    comparison = search_engine.build_comparison(torrents)
    best = search_engine.get_best_release(torrents)
    duplicates = search_engine.detect_duplicates(torrents)
    return templates.TemplateResponse(
        request, "compare.html",
        {
            "tmdb_id": tmdb_id,
            "comparison": comparison,
            "best": best,
            "duplicate_groups": duplicates,
            "total": len(torrents),
        },
    )


@app.get("/api/best/{tmdb_id}")
async def api_best_release(tmdb_id: int, tmdb_type: str = Query("movie"), _auth=Depends(require_public_read)):
    """JSON API: get the best release for a movie/show."""
    torrents = await utp.search_by_tmdb(tmdb_id, tmdb_type)
    best = search_engine.get_best_release(torrents)
    if not best:
        return JSONResponse({"error": "No releases found"}, status_code=404)
    a = best.analysis
    return JSONResponse({
        **best.to_dict(),
        "analysis": {
            "resolution": a.resolution,
            "video_codec": a.video_codec,
            "hdr": a.hdr,
            "audio_codecs": a.audio_codecs,
            "audio_languages": a.audio_languages,
            "has_ukrainian_audio": a.has_ukrainian_audio,
            "quality_score": a.quality_score,
            "edition": a.edition,
            "source": a.name_source,
        },
    })


# --- qBittorrent ---

@app.get("/api/qbittorrent/status")
async def api_qb_status(_auth=Depends(require_admin_or_loopback)):
    """Check qBittorrent connection status."""
    version = await qb.get_version()
    return JSONResponse({
        "available": version is not None,
        "version": version,
        "url": QB_URL,
    })


@app.get("/api/qbittorrent/torrents")
async def api_qb_torrents(
    category: str | None = Query(None),
    _auth=Depends(require_admin_or_loopback),
):
    """List torrents in qBittorrent."""
    torrents = await qb.get_torrents(category=category)
    return JSONResponse({
        "count": len(torrents),
        "torrents": [
            {
                "hash": t.hash,
                "name": t.name,
                "state": t.state,
                "progress": round(t.progress * 100, 1),
                "size": t.size,
                "downloaded": t.downloaded,
                "download_speed": t.download_speed,
                "upload_speed": t.upload_speed,
                "eta": t.eta,
                "save_path": t.save_path,
                "category": t.category,
            }
            for t in torrents
        ],
    })


@app.post("/api/qbittorrent/download")
async def api_qb_download(
    torrent_id: str = Query(...),
    save_path: str | None = Query(None),
    category: str = Query("utp-bridge"),
    paused: bool = Query(False),
    _admin=Depends(require_admin),
):
    """Download a torrent from utp.to via qBittorrent.

    Automatic downloading is disabled by default. This endpoint requires
    explicit torrent_id and returns the qBittorrent response.
    """
    torrent = await utp.get_torrent(torrent_id)
    if not torrent:
        return JSONResponse({"error": "Torrent not found"}, status_code=404)
    if not torrent.download_link:
        return JSONResponse({"error": "No download link available"}, status_code=400)

    success = await qb.add_torrent_from_url(
        download_url=torrent.download_link,
        save_path=save_path or QB_SAVE_PATH,
        category=category,
        paused=paused,
    )
    return JSONResponse({
        "success": success,
        "torrent_id": torrent_id,
        "name": torrent.name,
        "download_link": torrent.download_link,
        "save_path": save_path or QB_SAVE_PATH,
    })


# --- Integrations ---

@app.get("/api/integrations")
async def api_integrations(_auth=Depends(require_admin_or_loopback)):
    """Check status of all integrations."""
    statuses = await integrations.check_all()
    return JSONResponse({
        "integrations": [
            {
                "name": s.name,
                "available": s.available,
                "url": s.url,
                "version": s.version,
                "error": s.error,
            }
            for s in statuses
        ],
    })


@app.get("/api/integrations/radarr/movies")
async def api_radarr_movies(_auth=Depends(require_admin)):
    """List movies in Radarr."""
    if not integrations.radarr.enabled:
        return JSONResponse({"error": "Radarr not configured"}, status_code=503)
    movies = await integrations.radarr.get_movies()
    return JSONResponse({"count": len(movies), "movies": movies})


@app.post("/api/integrations/radarr/add")
async def api_radarr_add(tmdb_id: int = Query(...), _admin=Depends(require_admin)):
    """Add a movie to Radarr by TMDB ID."""
    if not integrations.radarr.enabled:
        return JSONResponse({"error": "Radarr not configured"}, status_code=503)
    result = await integrations.radarr.add_movie(tmdb_id)
    return JSONResponse({"success": result is not None, "result": result})


@app.get("/api/integrations/sonarr/series")
async def api_sonarr_series(_auth=Depends(require_admin)):
    """List series in Sonarr."""
    if not integrations.sonarr.enabled:
        return JSONResponse({"error": "Sonarr not configured"}, status_code=503)
    series = await integrations.sonarr.get_series()
    return JSONResponse({"count": len(series), "series": series})


@app.post("/api/integrations/sonarr/add")
async def api_sonarr_add(tvdb_id: int = Query(...), _admin=Depends(require_admin)):
    """Add a series to Sonarr by TVDB ID."""
    if not integrations.sonarr.enabled:
        return JSONResponse({"error": "Sonarr not configured"}, status_code=503)
    result = await integrations.sonarr.add_series(tvdb_id)
    return JSONResponse({"success": result is not None, "result": result})


@app.get("/api/integrations/prowlarr/search")
async def api_prowlarr_search(query: str = Query(...), _auth=Depends(require_admin)):
    """Search via Prowlarr."""
    if not integrations.prowlarr.enabled:
        return JSONResponse({"error": "Prowlarr not configured"}, status_code=503)
    results = await integrations.prowlarr.search(query)
    return JSONResponse({"count": len(results), "results": results})


@app.get("/api/integrations/seerr/requests")
async def api_seerr_requests(_auth=Depends(require_admin)):
    """List requests in Seerr."""
    if not integrations.seerr.enabled:
        return JSONResponse({"error": "Seerr not configured"}, status_code=503)
    requests = await integrations.seerr.get_requests()
    return JSONResponse({"count": len(requests), "requests": requests})


@app.get("/api/integrations/bazarr/missing")
async def api_bazarr_missing(_auth=Depends(require_admin)):
    """List missing subtitles from Bazarr."""
    if not integrations.bazarr.enabled:
        return JSONResponse({"error": "Bazarr not configured"}, status_code=503)
    missing = await integrations.bazarr.get_missing_subtitles()
    return JSONResponse({"count": len(missing), "missing": missing})


@app.post("/api/notify")
async def api_notify(
    title: str = Query(...),
    message: str = Query(...),
    priority: str = Query("default"),
    _admin=Depends(require_admin),
):
    """Send a notification via ntfy."""
    if not integrations.ntfy.enabled:
        return JSONResponse({"error": "ntfy not configured"}, status_code=503)
    success = await integrations.ntfy.send(title, message, priority)
    return JSONResponse({"success": success})


# --- Task scheduler ---

@app.get("/api/tasks")
async def api_tasks(_auth=Depends(require_admin_or_loopback)):
    """List all scheduled tasks and their status."""
    return JSONResponse({"tasks": scheduler.list_tasks()})


@app.get("/api/tasks/history")
async def api_tasks_history(
    limit: int = Query(20, ge=1, le=100),
    _auth=Depends(require_admin_or_loopback),
):
    """Get task execution history."""
    return JSONResponse({"history": scheduler.get_history(limit)})


@app.post("/api/tasks/{name}/run")
async def api_task_run(name: str, _admin=Depends(require_admin)):
    """Manually trigger a task."""
    result = await scheduler.run_now(name)
    if result is None:
        return JSONResponse({"error": "Task not found"}, status_code=404)
    return JSONResponse({
        "task_name": result.task_name,
        "success": result.success,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "details": result.details,
        "error": result.error,
    })


@app.post("/api/tasks/{name}/toggle")
async def api_task_toggle(
    name: str, enabled: bool = Query(...), _admin=Depends(require_admin)
):
    """Enable or disable a task."""
    task = scheduler.get_task(name)
    if not task:
        return JSONResponse({"error": "Task not found"}, status_code=404)
    await scheduler.toggle_task(name, enabled)
    return JSONResponse({"name": name, "enabled": enabled})


# --- Image proxy ---

@app.get("/img/proxy")
async def img_proxy(url: str, _auth=Depends(require_admin)):
    """Proxy an image URL (avoids CORS and exposes cached images)."""
    result = await images.fetch_image(url)
    if result is None:
        return Response(status_code=502)
    data, content_type = result
    return Response(content=data, media_type=content_type)


# --- Health & stats ---

@app.get("/health")
async def health():
    return {"status": "ok", "version": "2.0.4"}


@app.get("/api/stats")
async def api_stats(_auth=Depends(require_admin_or_loopback)):
    """API usage statistics."""
    return JSONResponse(
        {
            "utp": utp.stats(),
            "jellyfin": jf.stats(),
            "cache": cache.stats(),
            "qbittorrent": qb.stats(),
            "integrations": integrations.status_summary(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    )


@app.post("/api/cache/clear")
async def api_cache_clear(_admin=Depends(require_admin)):
    """Clear all cached data."""
    await cache.clear()
    return JSONResponse({"success": True, "active": cache.stats()["active"]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=BRIDGE_HOST, port=BRIDGE_PORT)
