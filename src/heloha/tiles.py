"""Draw Web Mercator map tiles from radar scans."""

import io
import math
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

from heloha.level3 import MAX_RANGE_KM, Product, Scan

TILE = 256
EARTH_KM = 6371.0


@dataclass(frozen=True)
class Band:
    """One step of a color scale, covering values from ``start`` up to the next band."""

    start: float
    label: str
    color: str  # "#rrggbb"
    alpha: int  # 0 is not drawn


PALETTES: dict[Product, tuple[Band, ...]] = {
    "reflectivity": (
        Band(20, "20 – 25", "#028e00", 210),
        Band(25, "25 – 30", "#01b44c", 210),
        Band(30, "30 – 35", "#9ce400", 220),
        Band(35, "35 – 40", "#d8d800", 220),
        Band(40, "40 – 45", "#ffaa00", 230),
        Band(45, "45 – 50", "#ff0000", 230),
        Band(50, "50 – 55", "#d00000", 240),
        Band(55, "55 – 60", "#c00080", 240),
        Band(60, "> 60", "#fff700", 255),
    ),
    # The usual convention: green is toward the radar, red is away from it.
    "velocity": (
        Band(-math.inf, "< −27 inbound", "#00ff00", 230),
        Band(-27, "−27 – −14", "#66ff66", 210),
        Band(-14, "−14 – −1", "#aaffaa", 180),
        Band(-1, "near zero", "#333333", 0),
        Band(1, "+1 – +14", "#ffaaaa", 180),
        Band(14, "+14 – +27", "#ff6666", 210),
        Band(27, "> +27 outbound", "#ff0000", 230),
    ),
}


def _lat(z: int, y: np.ndarray | float) -> np.ndarray | float:
    return np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * y / 2**z))))


def _haversine(lat1, lon1, lat2, lon2):
    """Haversine of the angle between points: cheap, and grows with distance."""
    return (
        np.sin(np.radians(lat2 - lat1) / 2) ** 2
        + np.cos(np.radians(lat1))
        * np.cos(np.radians(lat2))
        * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    )


def _km(hav):
    return 2 * EARTH_KM * np.arcsin(np.sqrt(hav))


def in_reach(scan: Scan, z: int, x: int, y: int) -> bool:
    """Whether the scan could cover any part of the tile."""
    north, south = _lat(z, y), _lat(z, y + 1)
    west, east = x / 2**z * 360 - 180, (x + 1) / 2**z * 360 - 180
    lat, lon = min(max(scan.lat, south), north), min(max(scan.lon, west), east)
    # The clamped point is only nearly the closest one, hence the margin.
    return _km(_haversine(scan.lat, scan.lon, lat, lon)) < MAX_RANGE_KM * 1.05


def sample(scan: Scan, bearing: np.ndarray, km: np.ndarray, *, raw: bool = False) -> np.ndarray:
    """Values at the given bearings (degrees) and distances from the radar.

    The gate a point falls in decides whether there is an echo there. Reflectivity is
    then smoothed with the neighboring gates. Velocity is not: averaging the two sides
    of a couplet would hide the rotation it shows.
    """
    grid = scan.grid(raw=raw)
    rays, gates = grid.shape
    az = np.concatenate(([scan.azimuths[-1] - 360], scan.azimuths, [scan.azimuths[0] + 360]))
    hi = np.clip(np.searchsorted(az, bearing, side="right"), 1, rays + 1)
    lo = hi - 1
    gap = az[hi] - az[lo]
    t = (bearing - az[lo]) / np.where(gap > 0, gap, 1)
    # Indexes into az are one ahead of the grid's rows.
    row_lo, row_hi = (lo - 1) % rays, (hi - 1) % rays
    near_row = np.where(t < 0.5, row_lo, row_hi)

    pos = km / scan.gate_km
    near_gate = pos.astype(int)
    # Nothing past the last gate, nor in a sector the radar did not report.
    off_ray = np.minimum(t, 1 - t) * gap > 1.0
    outside = (near_gate >= gates) | off_ray
    near_gate = np.minimum(near_gate, gates - 1)
    near = np.where(outside, np.nan, grid[near_row, near_gate])
    if scan.product == "velocity":
        return near

    pos = pos - 0.5  # gate values sit at gate centers
    g_lo = np.floor(pos).astype(int)
    s = pos - g_lo
    g_hi = np.minimum(g_lo + 1, gates - 1)
    g_lo = np.clip(g_lo, 0, gates - 1)
    total = np.zeros_like(near, dtype=float)
    weight = np.zeros_like(total)
    for row, gate, w in (
        (row_lo, g_lo, (1 - t) * (1 - s)),
        (row_lo, g_hi, (1 - t) * s),
        (row_hi, g_lo, t * (1 - s)),
        (row_hi, g_hi, t * s),
    ):
        v = grid[row, gate]
        ok = np.isfinite(v)
        total += np.where(ok, v, 0) * w
        weight += ok * w
    return np.where(np.isfinite(near) & (weight > 0), total / np.maximum(weight, 1e-9), np.nan)


def composite(scans: Sequence[Scan], z: int, x: int, y: int, *, raw: bool = False) -> np.ndarray:
    """Tile values, each pixel taken from the nearest radar within range.

    With ``raw``, noise is left in.
    """
    center = (np.arange(TILE) + 0.5) / TILE
    lat = _lat(z, y + center)[:, None]
    lon = ((x + center) / 2**z * 360 - 180)[None, :]
    out = np.full((TILE, TILE), np.nan)
    if not scans:
        return out

    hav = np.stack([_haversine(s.lat, s.lon, lat, lon) for s in scans])
    nearest = hav.argmin(axis=0)
    km = _km(hav.min(axis=0))
    for i, scan in enumerate(scans):
        mine = (nearest == i) & (km < MAX_RANGE_KM)
        if not mine.any():
            continue
        rows, cols = np.nonzero(mine)
        lat1, lat2 = np.radians(scan.lat), np.radians(lat[rows, 0])
        dlon = np.radians(lon[0, cols] - scan.lon)
        bearing = np.degrees(
            np.arctan2(
                np.sin(dlon) * np.cos(lat2),
                np.cos(lat1) * np.sin(lat2) - np.sin(lat1) * np.cos(lat2) * np.cos(dlon),
            )
        )
        out[mine] = sample(scan, bearing % 360, km[mine], raw=raw)
    return out


def to_png(values: np.ndarray, product: Product) -> bytes:
    bands = PALETTES[product]
    # Palette entry 0 is "nothing here"; band i is entry i + 1.
    index = np.searchsorted([b.start for b in bands], values, side="right")
    index = np.where(np.isnan(values), 0, index).astype(np.uint8)
    img = Image.fromarray(index)
    img.putpalette(b"\0\0\0" + b"".join(bytes.fromhex(b.color[1:]) for b in bands))
    buf = io.BytesIO()
    img.save(buf, "PNG", transparency=bytes([0, *(b.alpha for b in bands)]))
    return buf.getvalue()


class TileRenderer:
    """Renders tiles, keeping recent ones.

    The key names the exact scans drawn, so a tile is redrawn when a radar that covers
    it has new data, and never needs to be invalidated.
    """

    def __init__(self, max_tiles: int = 4096) -> None:
        self._max = max_tiles
        self._lock = threading.Lock()
        self._tiles: OrderedDict[tuple, bytes] = OrderedDict()

    def render(
        self,
        scans: Sequence[Scan],
        product: Product,
        z: int,
        x: int,
        y: int,
        *,
        raw: bool = False,
    ) -> bytes:
        scans = sorted((s for s in scans if in_reach(s, z, x, y)), key=lambda s: s.site)
        # A tile no radar covers is blank wherever it is, so they all share one entry.
        where = (z, x, y) if scans else None
        key = (product, raw, where, *((s.site, s.time, s.used_cc) for s in scans))
        with self._lock:
            if key in self._tiles:
                self._tiles.move_to_end(key)
                return self._tiles[key]
        png = to_png(composite(scans, z, x, y, raw=raw), product)
        with self._lock:
            self._tiles[key] = png
            while len(self._tiles) > self._max:
                self._tiles.popitem(last=False)
        return png
