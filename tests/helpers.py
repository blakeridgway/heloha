from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from heloha.level3 import Scan, parse
from heloha.sites import SITES

DATA = Path(__file__).parent / "data"
NOW = datetime.now(UTC).replace(microsecond=0)


def raw(site: str, product: str) -> bytes:
    """A real super-resolution file, 25 December 2026 around 04:00 UTC."""
    return (DATA / f"{site}_{product}.nids").read_bytes()


def real_scan(site: str, product: str) -> Scan:
    return parse(SITES[site], product, raw(site, product))


def fake_scan(site="KTLX", product="reflectivity", minutes_ago=0.0, value=50.0, cc=None) -> Scan:
    """A scan with the same value in every gate, 1 degree by 1 km out to 300 km."""
    grid = np.full((360, 300), value, dtype=np.float32)
    s = SITES[site]
    time = NOW - timedelta(minutes=minutes_ago)
    az = np.arange(360) + 0.5
    return Scan(s.id, product, time, s.lat, s.lon, 1.0, az, grid, used_cc=cc is not None)


def with_grid(scan: Scan, grid: np.ndarray) -> Scan:
    return replace(scan, values=grid)
