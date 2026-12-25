"""Decode NEXRAD Level 3 files into polar grids, using MetPy's reader."""

import io
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import numpy as np
from metpy.io import Level3File
from scipy import ndimage

from heloha.sites import Site

log = logging.getLogger(__name__)

Product = Literal["reflectivity", "velocity"]

# NEXRAD product codes for the super-resolution digital products.
PRODUCT_CODES: dict[Product, int] = {"reflectivity": 153, "velocity": 154}
CC_CODE = 161

# Beyond this the 0.5 degree beam is too high above the ground to be useful.
MAX_RANGE_KM = 230.0

# Echoes weaker than this are not drawn.
MIN_DBZ = 20.0
# An isolated echo is noise if it is both this small and this weak...
SPECK_KM2 = 5.0
SPECK_MAX_DBZ = 40.0
# ...or if most of its area has a correlation coefficient (CC) below this. Rain, snow and
# hail are nearly always above it; birds, insects, wind farms and the ground are below.
MIN_CC = 0.8
# Within such an echo, places where CC averages this high are showers it has engulfed.
SHOWER_CC = 0.9


class Level3Error(ValueError):
    """The file is corrupt, or is not the product that was asked for."""


@dataclass(frozen=True, eq=False)
class Scan:
    """One 0.5 degree sweep from one radar.

    ``values`` is (radial, gate) in dBZ or m/s, with NaN where there is no data. Radials
    are sorted by ``azimuths``, their center bearings in degrees.
    """

    site: str
    product: Product
    time: datetime
    lat: float
    lon: float
    gate_km: float
    azimuths: np.ndarray
    values: np.ndarray
    # Which values are noise, packed to one bit each. None if nothing was looked for.
    noise: np.ndarray | None = None
    # Whether CC was used to find the noise. Without it only specks are found.
    used_cc: bool = False

    def grid(self, *, raw: bool = False) -> np.ndarray:
        """The values, without the noise unless ``raw``."""
        if raw or self.noise is None:
            return self.values
        noise = np.unpackbits(self.noise, count=self.values.size).astype(bool)
        return np.where(noise.reshape(self.values.shape), np.float16(np.nan), self.values)


@dataclass(frozen=True, eq=False)
class _Sweep:
    time: datetime
    lat: float
    lon: float
    gate_km: float
    beam_deg: float
    azimuths: np.ndarray
    values: np.ndarray


def parse(site: Site, product: Product, data: bytes, cc: bytes | None = None) -> Scan:
    """Decode a scan. ``cc`` is the CC file of the same sweep, for reflectivity.

    A CC file that is no good is ignored: the scan is worth having without it.
    """
    sweep = _read(site, PRODUCT_CODES[product], data)
    noise, used_cc = None, False
    if product == "reflectivity":
        cc_grid = None
        if cc is not None:
            try:
                cc_grid = _match(_read(site, CC_CODE, cc), sweep)
                used_cc = True
            except Level3Error as err:
                log.warning("%s: noise filter goes without CC: %s", site.id, err)
        noise = np.packbits(find_noise(sweep.values, sweep.gate_km, sweep.beam_deg, cc_grid))
    # Values come in steps of 0.5, which half precision holds exactly in half the memory.
    return Scan(
        site.id,
        product,
        sweep.time,
        sweep.lat,
        sweep.lon,
        sweep.gate_km,
        sweep.azimuths,
        sweep.values.astype(np.float16),
        noise,
        used_cc,
    )


def _read(site: Site, code: int, data: bytes) -> _Sweep:
    try:
        return _decode(site, code, data)
    except Level3Error:
        raise
    except Exception as err:
        # MetPy signals corrupt input with many exception types, asserts included.
        raise Level3Error(f"cannot decode product {code}: {type(err).__name__}: {err}") from err


def _decode(site: Site, code: int, data: bytes) -> _Sweep:
    f = Level3File(io.BytesIO(data))
    if f.prod_desc.prod_code != code:
        raise Level3Error(f"got product {f.prod_desc.prod_code}, want {code}")
    if abs(f.lat - site.lat) > 0.1 or abs(f.lon - site.lon) > 0.1:
        raise Level3Error(f"file is from ({f.lat}, {f.lon}), not {site.id}")

    # Product time, not volume time: rescans within a volume share the volume time.
    time = f.metadata["prod_time"].replace(tzinfo=UTC)
    if time > datetime.now(UTC) + timedelta(minutes=10):
        raise Level3Error(f"scan time {time} is in the future")

    packet = f.sym_block[0][0]
    values = np.asarray(f.map_data(packet["data"]), dtype=np.float32)
    if values.ndim != 2 or values.shape[0] < 2 or values.shape[1] < 2:
        raise Level3Error(f"unexpected grid shape {values.shape}")
    # Gate size comes from the product's range. The packet's own scale factor says
    # 0.999 for every product, which is wrong for 0.25 km gates.
    gate_km = f.max_range / values.shape[1]
    # Drop what is out of range, keeping one gate more to smooth the edge with.
    values = values[:, : int(np.ceil(MAX_RANGE_KM / gate_km)) + 1]

    start = np.asarray(packet["start_az"], dtype=float)
    width = (np.asarray(packet["end_az"], dtype=float) - start) % 360
    azimuths = (start + width / 2) % 360
    order = np.argsort(azimuths)
    return _Sweep(
        time, f.lat, f.lon, gate_km, float(np.median(width)), azimuths[order], values[order]
    )


def _match(sweep: _Sweep, to: _Sweep) -> np.ndarray:
    """The sweep's values at the gates of another, NaN where it has none."""
    if abs(sweep.time - to.time) > timedelta(minutes=2):
        raise Level3Error(f"sweeps are from different times: {sweep.time} and {to.time}")
    turn = np.abs((to.azimuths[:, None] - sweep.azimuths + 180) % 360 - 180)
    rays = turn.argmin(axis=1)
    gates = ((np.arange(to.values.shape[1]) + 0.5) * to.gate_km / sweep.gate_km).astype(int)
    inside = gates < sweep.values.shape[1]
    out = np.full(to.values.shape, np.nan, dtype=np.float32)
    out[:, inside] = sweep.values[np.ix_(rays, gates[inside])]
    out[turn.min(axis=1) > sweep.beam_deg] = np.nan
    return out


def find_noise(
    dbz: np.ndarray, gate_km: float, beam_deg: float, cc: np.ndarray | None = None
) -> np.ndarray:
    """Mark echoes that are not weather.

    Each connected echo is judged as a whole. Tornado debris and large hail also have low
    CC, but they are part of a storm that does not, so they are kept. The reverse also
    happens: showers amid a cloud of birds or insects are picked out and kept. Sizes are
    real areas rather than pixels, so the result does not depend on zoom.
    """
    echo = np.nan_to_num(dbz, nan=-np.inf) >= MIN_DBZ
    labels, count = _label(echo)
    index = np.arange(count + 1)
    gate_range = (np.arange(dbz.shape[1]) + 0.5) * gate_km
    area = np.broadcast_to(gate_range * np.radians(beam_deg) * gate_km, dbz.shape)
    total = ndimage.sum_labels(area, labels, index)
    peak = ndimage.maximum(np.where(echo, dbz, -np.inf), labels, index)
    speck = (total < SPECK_KM2) & (peak < SPECK_MAX_DBZ)
    speck[0] = False  # label 0 is everything that is not an echo
    noise = speck[labels]
    if cc is not None:
        # A gate with no CC (NaN) does not count as low.
        low = ndimage.sum_labels(area * (cc < MIN_CC), labels, index) > total / 2
        low[0] = False
        noise |= low[labels] & ~_showers(cc)
    return noise


def _showers(cc: np.ndarray) -> np.ndarray:
    """Where CC is high all around, not just in a stray gate, plus a small margin."""
    # Radials wrap around, range does not.
    wrap = ("wrap", "nearest")
    around = ndimage.uniform_filter(np.nan_to_num(cc).astype(np.float32), size=5, mode=wrap)
    return ndimage.maximum_filter(around >= SHOWER_CC, size=5, mode=wrap)


def _label(echo: np.ndarray) -> tuple[np.ndarray, int]:
    """Number the connected echoes from 1, joining those that touch across north."""
    labels, count = ndimage.label(echo, structure=np.ones((3, 3)))
    parent = np.arange(count + 1)

    def root(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    for shift in (-1, 0, 1):
        below = np.roll(labels[0], shift)
        if shift:
            below[0 if shift == 1 else -1] = 0
        for a, b in {(a, b) for a, b in zip(labels[-1], below, strict=True) if a and b}:
            parent[root(a)] = root(b)
    return np.array([root(i) for i in range(count + 1)])[labels], count
