"""Download new scans from Unidata's public archive of NEXRAD Level 3 products.

The NWS public server has super-resolution files for only a handful of radars, none of
them ours. This bucket has every site, needs no credentials, usually gets a scan within
two minutes, and keeps history, so the loop is full as soon as the server has started.
"""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import httpx

from heloha.level3 import Level3Error, Product, parse
from heloha.sites import SITES, Site
from heloha.store import MAX_FRAMES, ScanStore

log = logging.getLogger(__name__)

BUCKET_URL = "https://unidata-nexrad-level3.s3.amazonaws.com/"
# Super-resolution, lowest tilt.
PRODUCT_NAMES: dict[Product, str] = {"reflectivity": "N0B", "velocity": "N0G"}
# Enough for a full loop, even in clear air when scans are up to 10 minutes apart.
HISTORY = timedelta(hours=2)
MAX_CONNECTIONS = 10
# Only a couple, as each extra thread that decodes scans holds on to more memory.
PARSE_THREADS = 2


def key_prefix(site: Site, product: Product) -> str:
    """Keys look like TLX_N0B_2026_12_25_04_22_15, so they sort by time."""
    return f"{site.id[1:]}_{PRODUCT_NAMES[product]}_"


class Ingester:
    def __init__(self, client: httpx.AsyncClient, store: ScanStore) -> None:
        self._client = client
        self._store = store
        self._last_key: dict[str, str] = {}
        self._slots = asyncio.Semaphore(MAX_CONNECTIONS)
        self._parsers = ThreadPoolExecutor(PARSE_THREADS, thread_name_prefix="parse")

    async def run_once(self) -> None:
        """Fetch what is new for every site and product. Failures stay separate."""
        jobs = [(site, product) for site in SITES.values() for product in PRODUCT_NAMES]
        results = await asyncio.gather(
            *(self._ingest(site, product) for site, product in jobs), return_exceptions=True
        )
        added = 0
        for (site, product), result in zip(jobs, results, strict=True):
            if isinstance(result, httpx.HTTPError):
                log.warning("%s %s failed: %s %s", site.id, product, type(result).__name__, result)
            elif isinstance(result, Exception):
                log.error("%s %s failed unexpectedly", site.id, product, exc_info=result)
            elif isinstance(result, BaseException):
                raise result
            else:
                added += result
        log.info("ingest done: %d new scans from %d feeds", added, len(jobs))

    async def _ingest(self, site: Site, product: Product) -> int:
        prefix = key_prefix(site, product)
        loop = asyncio.get_running_loop()
        added = 0
        # Oldest first, as the store only takes newer scans. If a download fails, the
        # next run carries on from there; a corrupt file is skipped for good.
        for key in await self._new_keys(prefix):
            data = (await self._get(BUCKET_URL + key)).content
            try:
                scan = await loop.run_in_executor(self._parsers, parse, site, product, data)
                added += self._store.add(scan)
            except Level3Error as err:
                log.warning("%s skipped: %s", key, err)
            self._last_key[prefix] = key
        return added

    async def _new_keys(self, prefix: str) -> list[str]:
        """Keys added since the last one we handled, at most a loop's worth."""
        oldest = prefix + (datetime.now(UTC) - HISTORY).strftime("%Y_%m_%d_%H_%M_%S")
        after = max(oldest, self._last_key.get(prefix, ""))
        params = {"list-type": "2", "prefix": prefix, "start-after": after}
        listing = ElementTree.fromstring((await self._get(BUCKET_URL, params)).content)
        keys = [key.text for key in listing.iterfind("{*}Contents/{*}Key") if key.text]
        return keys[-MAX_FRAMES:]

    async def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        async with self._slots:
            resp = await self._client.get(url, params=params)
        resp.raise_for_status()
        return resp
