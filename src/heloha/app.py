"""The web server: map page, tiles, loop frames and alerts."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path as FilePath
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Path, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from heloha.alerts import AlertFeed
from heloha.ingest import Ingester
from heloha.level3 import Product, Scan
from heloha.sites import SITES
from heloha.store import ScanStore
from heloha.tiles import PALETTES, TileRenderer

log = logging.getLogger(__name__)

# In storms a radar repeats its lowest tilt about every 100 seconds.
INGEST_SECONDS = 60
ALERT_SECONDS = 120

Zoom = Annotated[int, Path(ge=0, le=19)]
Index = Annotated[int, Path(ge=0)]


async def repeat(name: str, seconds: int, job: Callable[[], Awaitable[None]]) -> None:
    """Run a job at an interval for as long as the server is up."""
    while True:
        try:
            await job()
        except Exception:
            log.exception("%s failed", name)
        await asyncio.sleep(seconds)


def create_app(*, live: bool = True) -> FastAPI:
    """Build the app. With ``live=False`` nothing is fetched from the network."""
    store = ScanStore()
    renderer = TileRenderer()
    # NWS asks API clients to identify themselves; set this to include a contact.
    agent = os.environ.get("HELOHA_USER_AGENT")
    client = httpx.AsyncClient(
        timeout=30, follow_redirects=True, headers={"User-Agent": agent} if agent else None
    )
    alerts = AlertFeed(client)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        tasks = []
        if live:
            tasks = [
                asyncio.create_task(
                    repeat("ingest", INGEST_SECONDS, Ingester(client, store).run_once)
                ),
                asyncio.create_task(repeat("alerts", ALERT_SECONDS, alerts.refresh)),
            ]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.aclose()

    app = FastAPI(title="Heloha", lifespan=lifespan)
    app.state.store = store
    app.state.alerts = alerts
    templates = Jinja2Templates(directory=FilePath(__file__).parent / "templates")

    def tile(scans: list[Scan], product: Product, z: int, x: int, y: int, raw: bool) -> Response:
        if x >= 2**z or y >= 2**z:
            raise HTTPException(404, "no such tile")
        if not scans:
            # An error, not a blank tile: a blank map would read as "no storms".
            raise HTTPException(503, "no current radar data")
        return Response(
            renderer.render(scans, product, z, x, y, raw=raw),
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=60"},
        )

    @app.get("/healthz")
    def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/")
    def index(request: Request) -> HTMLResponse:
        context = {"sites": [asdict(s) for s in SITES.values()], "palettes": PALETTES}
        return templates.TemplateResponse(request, "index.html", context)

    @app.get("/api/v1/tile/composite/{product}/{frame}/{z}/{x}/{y}.png")
    def composite_tile(
        product: Product, frame: str, z: Zoom, x: Index, y: Index, raw: bool = False
    ) -> Response:
        """``frame`` is "latest", or a time from /api/v1/frames. ``raw`` leaves noise in."""
        when = None
        if frame != "latest":
            try:
                when = datetime.fromtimestamp(int(frame), UTC)
            except (ValueError, OverflowError, OSError):
                raise HTTPException(400, "invalid frame") from None
        return tile(store.at(product, when), product, z, x, y, raw)

    @app.get("/api/v1/tile/{site}/{z}/{x}/{y}.png")
    def site_tile(site: str, z: Zoom, x: Index, y: Index, raw: bool = False) -> Response:
        """Latest reflectivity from a single radar."""
        scans = [s for s in store.at("reflectivity") if s.site == site.upper()]
        return tile(scans, "reflectivity", z, x, y, raw)

    @app.get("/api/v1/frames")
    def frames(product: Product = "reflectivity") -> dict:
        reference, times = store.timeline(product)
        return {
            "product": product,
            "reference": reference,
            "frames": [int(t.timestamp()) for t in times],
            "sites_live": [s.site for s in store.at(product)],
            "sites_total": len(SITES),
            "version": store.version,
        }

    @app.get("/api/v1/alerts")
    def active_alerts() -> dict:
        return alerts.current()

    return app
