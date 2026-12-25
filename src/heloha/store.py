"""Recent scans for every site and product, kept in memory."""

import threading
from collections import deque
from datetime import UTC, datetime, timedelta

from heloha.level3 import Product, Scan
from heloha.sites import REFERENCE_SITE

MAX_FRAMES = 12
# A scan older than this is left out of the picture: a radar that went down must not
# keep showing where storms used to be. Clear-air scans can be about 10 minutes apart.
MAX_AGE = timedelta(minutes=20)


class ScanStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rings: dict[tuple[Product, str], deque[Scan]] = {}
        self._version = 0

    @property
    def version(self) -> int:
        """Goes up each time a scan is added or replaced."""
        return self._version

    def add(self, scan: Scan) -> bool:
        """Store a scan. Returns False if it is not newer than what we have."""
        with self._lock:
            ring = self._rings.setdefault((scan.product, scan.site), deque(maxlen=MAX_FRAMES))
            if ring and scan.time <= ring[-1].time:
                return False
            ring.append(scan)
            self._version += 1
            return True

    def replace(self, scan: Scan) -> bool:
        """Swap in a better version of a scan. Returns False if we no longer have it."""
        with self._lock:
            ring = self._rings.get((scan.product, scan.site), ())
            for i, old in enumerate(ring):
                if old.time == scan.time:
                    ring[i] = scan
                    self._version += 1
                    return True
        return False

    def at(self, product: Product, when: datetime | None = None) -> list[Scan]:
        """Each site's newest scan taken by ``when`` (default now), skipping stale ones."""
        when = when or datetime.now(UTC)
        found = []
        for ring in self._snapshot(product).values():
            scan = next((s for s in reversed(ring) if s.time <= when), None)
            if scan and when - scan.time <= MAX_AGE:
                found.append(scan)
        return found

    def timeline(self, product: Product) -> tuple[str | None, list[datetime]]:
        """The site the loop follows, and its scan times, oldest first.

        That is the reference site, or the most recent one if the reference is down.
        """
        rings = self._snapshot(product)
        if not rings:
            return None, []
        ref = rings.get(REFERENCE_SITE)
        if not ref or datetime.now(UTC) - ref[-1].time > MAX_AGE:
            ref = max(rings.values(), key=lambda ring: ring[-1].time)
        return ref[-1].site, [s.time for s in ref]

    def _snapshot(self, product: Product) -> dict[str, list[Scan]]:
        with self._lock:
            return {site: list(ring) for (p, site), ring in self._rings.items() if p == product}
