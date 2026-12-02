"""
FastAPI web server bridging Jellyfin and utp.to.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from utp_client import UtpClient
from jellyfin_client import JellyfinClient

load_dotenv()

UTP_TOKEN = os.getenv("UTP_API_TOKEN", "")
UTP_BASE = os.getenv("UTP_BASE_URL", "https://utp.to")
JF_URL = os.getenv("JELLYFIN_URL", "http://127.0.0.1:8096")
JF_USER = os.getenv("JELLYFIN_USERNAME", "")
JF_PASS = os.getenv("JELLYFIN_PASSWORD", "")

utp: UtpClient | None = None
jf: JellyfinClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global utp, jf
    utp = UtpClient(UTP_TOKEN, UTP_BASE)
    jf = JellyfinClient(JF_URL, JF_USER, JF_PASS)
    try:
        await jf.authenticate()
    except Exception as e:
        print(f"Jellyfin auth warning: {e}")
    yield
    await utp.close()
    await jf.close()


app = FastAPI(title="UTP ↔ Jellyfin Bridge", lifespan=lifespan)
templates = Jinja2Templates(directory="templates")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Show library items with links to search utp.to."""
    items = await jf.get_library_items()
    movies = [i for i in items if i.type == "Movie"]
    series = [i for i in items if i.type == "Series"]
    return templates.TemplateResponse(request, "index.html", {"movies": movies, "series": series})


@app.get("/search/{item_id}", response_class=HTMLResponse)
async def search_for_item(request: Request, item_id: str):
    """Search utp.to for torrents matching a Jellyfin library item."""
    item = await jf.get_item(item_id)
    if not item:
        return HTMLResponse("<p>Item not found</p>", status_code=404)

    torrents: list = []
    searched_by = ""

    if item.tmdb_id:
        torrents = await utp.search_by_tmdb(int(item.tmdb_id))
        searched_by = f"TMDB ID {item.tmdb_id}"
    elif item.imdb_id:
        # Strip 'tt' prefix for search
        imdb_num = item.imdb_id.replace("tt", "")
        torrents = await utp.search_by_name(item.name)
        searched_by = f"IMDB {item.imdb_id} (name search fallback)"
    else:
        torrents = await utp.search_by_name(item.name)
        searched_by = f"name: '{item.name}'"

    return templates.TemplateResponse(request, "search.html", {"item": item, "torrents": torrents, "searched_by": searched_by})


@app.get("/api/search/{tmdb_id}")
async def api_search(tmdb_id: int):
    """JSON API: search utp.to by TMDB ID."""
    torrents = await utp.search_by_tmdb(tmdb_id)
    return JSONResponse(
        {
            "tmdb_id": tmdb_id,
            "count": len(torrents),
            "torrents": [
                {
                    "id": t.id,
                    "name": t.name,
                    "category": t.category,
                    "resolution": t.resolution,
                    "size": t.size,
                    "size_human": t.size_human,
                    "seeders": t.seeders,
                    "leechers": t.leechers,
                    "freeleech": t.freeleech,
                    "internal": t.internal,
                    "uploader": t.uploader,
                    "created_at": t.created_at,
                    "download_link": t.download_link,
                    "details_link": t.details_link,
                }
                for t in torrents
            ],
        }
    )


@app.get("/api/user")
async def api_user():
    """JSON API: get utp.to user info."""
    return await utp.get_user()


@app.get("/health")
async def health():
    return {"status": "ok"}
