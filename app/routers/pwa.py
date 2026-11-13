"""PWA: manifest a service worker (ikona na ploche iPadu / tabletu)."""
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(tags=["pwa"], include_in_schema=False)

STATIC = Path(__file__).resolve().parent.parent / "static"

MANIFEST = {
    "name": "UV Pizzeria – objednávky",
    "short_name": "UV Pizzeria",
    "lang": "sk",
    "start_url": "/start",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#b3261e",
    "theme_color": "#b3261e",
    "icons": [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
}


@router.get("/manifest.webmanifest")
def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker():
    # musí byť na koreni webu, aby mal rozsah „/“
    return FileResponse(STATIC / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})
