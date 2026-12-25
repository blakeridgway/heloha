"""Download the latest scans from the NWS public server."""

import asyncio
import logging

import httpx

from heloha.level3 import Level3Error, Product, Scan, parse
from heloha.sites import SITES, Site
from heloha.store import ScanStore

log = logging.getLogger(__name__)

# No credentials needed. "sn.last" is always the most recent scan.
BASE_URL = "https://tgftp.nws.noaa.gov/SL.us008001/DF.of/DC.radar"
DIRECTORIES: dict[Product, str] = {"reflectivity": "DS.p94r0", "velocity": "DS.p99v0"}
MAX_CONNECTIONS = 10


def product_url(site: Site, product: Product) -> str:
    return f"{BASE_URL}/{DIRECTORIES[product]}/SI.{site.id.lower()}/sn.last"


class Ingester:
    def __init__(self, client: httpx.AsyncClient, store: ScanStore) -> None:
        self._client = client
        self._store = store
        self._modified: dict[str, str] = {}
        self._slots = asyncio.Semaphore(MAX_CONNECTIONS)

    async def run_once(self) -> None:
        """Fetch every site and product. One failure never affects the others."""
        jobs = [(site, product) for site in SITES.values() for product in DIRECTORIES]
        results = await asyncio.gather(
            *(self._ingest(site, product) for site, product in jobs), return_exceptions=True
        )
        added = 0
        for (site, product), result in zip(jobs, results, strict=True):
            if isinstance(result, (httpx.HTTPError, Level3Error)):
                log.warning("%s %s failed: %s %s", site.id, product, type(result).__name__, result)
            elif isinstance(result, Exception):
                log.error("%s %s failed unexpectedly", site.id, product, exc_info=result)
            elif isinstance(result, BaseException):
                raise result
            else:
                added += result
        log.info("ingest done: %d new scans from %d feeds", added, len(jobs))

    async def _ingest(self, site: Site, product: Product) -> bool:
        url = product_url(site, product)
        headers = {"If-Modified-Since": self._modified[url]} if url in self._modified else {}
        async with self._slots:
            resp = await self._client.get(url, headers=headers)
        if resp.status_code == httpx.codes.NOT_MODIFIED:
            return False
        resp.raise_for_status()
        scan: Scan = await asyncio.to_thread(parse, site, product, resp.content)
        # Remember the timestamp only once the file has parsed, so a bad one is retried.
        if modified := resp.headers.get("Last-Modified"):
            self._modified[url] = modified
        return self._store.add(scan)
