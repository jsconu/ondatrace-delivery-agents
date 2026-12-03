"""Installing Ondatrace on a phone or desktop as an app (a progressive web app): the manifest and the
service worker. Both are public and hold nothing about the user. The worker is served from the site
root, not /static, so it may handle the whole site; all it does is show an offline page."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter()

_STATIC = Path(__file__).resolve().parents[1] / "static"

MANIFEST = {
    "name": "Ondatrace",
    "short_name": "Ondatrace",
    "description": "What needs your attention across your projects.",
    "start_url": "/orgs",
    "scope": "/",
    "display": "standalone",
    "background_color": "#f7f7f5",
    "theme_color": "#0f766e",
    "icons": [
        {"src": "/static/icons/icon-192.png?v=2", "sizes": "192x192", "type": "image/png"},
        {"src": "/static/icons/icon-512.png?v=2", "sizes": "512x512", "type": "image/png"},
        {"src": "/static/icons/icon-maskable-512.png?v=2", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


@router.get("/manifest.webmanifest")
def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker():
    # no-cache so a changed worker is picked up on the next visit.
    return FileResponse(_STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})
