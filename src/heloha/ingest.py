"""Download new scans from Unidata's public archive of NEXRAD Level 3 products.

The NWS public server has super-resolution files for only a handful of radars, none of
them ours. This bucket has every site, needs no credentials, usually gets a scan within
two minutes, and keeps history, so the loop is full as soon as the server has started.
"""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import httpx

from heloha.level3 import Level3Error, Product, Scan, parse
from heloha.sites import SITES, Site
from heloha.store import MAX_FRAMES, ScanStore

log = logging.getLogger(__name__)

BUCKET_URL = "https://unidata-nexrad-level3.s3.amazonaws.com/"
# Super-resolution, lowest tilt.
PRODUCT_NAMES: dict[Product, str] = {"reflectivity": "N0B", "velocity": "N0G"}
# Enough for a full loop, even in clear air when scans are up to 10 minutes apart.
HISTORY = timedelta(hours=2)
# The correlation coefficient, used to tell weather from noise. It has its own file with
# the same time in its name, which usually arrives half a minute after reflectivity.
CC_NAME = "N0C"
CC_WAIT = timedelta(minutes=10)
MAX_CONNECTIONS = 10
# Only a couple, as each extra thread that decodes scans holds on to more memory.
PARSE_THREADS = 2


def key_prefix(site: Site, product: Product) -> str:
    """Keys look like TLX_N0B_2026_12_25_04_22_15, so they sort by time."""
    return f"{site.id[1:]}_{PRODUCT_NAMES[product]}_"


@dataclass
class _Waiting:
    """A reflectivity file whose CC has not arrived. Its scan is shown unfiltered."""

    data: bytes
    until: datetime


class Ingester:
    def __init__(self, client: httpx.AsyncClient, store: ScanStore) -> None:
        self._client = client
        self._store = store
        self._last_key: dict[str, str] = {}
        self._waiting: dict[str, _Waiting] = {}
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
        await self._retry_cc(site, prefix)
        added = 0
        # Oldest first, as the store only takes newer scans. If a download fails, the
        # next run carries on from there; a corrupt file is skipped for good.
        for key in await self._new_keys(prefix):
            data = (await self._get(BUCKET_URL + key)).content
            cc = await self._get_cc(key) if product == "reflectivity" else None
            try:
                scan = await self._parse(site, product, data, cc)
                added += self._store.add(scan)
                wait_until = scan.time + CC_WAIT
                if product == "reflectivity" and cc is None and datetime.now(UTC) < wait_until:
                    self._waiting[key] = _Waiting(data, wait_until)
            except Level3Error as err:
                log.warning("%s skipped: %s", key, err)
            self._last_key[prefix] = key
        return added

    async def _retry_cc(self, site: Site, prefix: str) -> None:
        """Filter the scans that had to be shown without CC, if it has arrived since."""
        for key in [k for k in self._waiting if k.startswith(prefix)]:
            waiting = self._waiting[key]
            if cc := await self._get_cc(key):
                self._store.replace(await self._parse(site, "reflectivity", waiting.data, cc))
            if cc or datetime.now(UTC) > waiting.until:
                del self._waiting[key]

    async def _get_cc(self, reflectivity_key: str) -> bytes | None:
        """The CC file for a reflectivity file. Never a reason to hold up the scan."""
        key = reflectivity_key.replace(PRODUCT_NAMES["reflectivity"], CC_NAME)
        try:
            return (await self._get(BUCKET_URL + key)).content
        except httpx.HTTPError as err:
            missing = isinstance(err, httpx.HTTPStatusError) and err.response.status_code == 404
            log.log(logging.DEBUG if missing else logging.WARNING, "no CC in %s: %r", key, err)
            return None

    async def _parse(self, site: Site, product: Product, data: bytes, cc: bytes | None) -> Scan:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._parsers, parse, site, product, data, cc)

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
