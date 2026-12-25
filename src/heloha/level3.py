"""Decode NEXRAD Level 3 files into polar grids, using MetPy's reader."""

import io
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import numpy as np
from metpy.io import Level3File
from scipy import ndimage

from heloha.sites import Site

Product = Literal["reflectivity", "velocity"]

# NEXRAD product codes for the super-resolution digital products.
PRODUCT_CODES: dict[Product, int] = {"reflectivity": 153, "velocity": 154}

# Beyond this the 0.5 degree beam is too high above the ground to be useful.
MAX_RANGE_KM = 230.0

# Echoes weaker than this are not drawn: mostly clutter, insects and birds.
MIN_DBZ = 20.0
# An isolated echo is dropped as noise only if it is both this small and this weak.
SPECK_KM2 = 5.0
SPECK_MAX_DBZ = 40.0


class Level3Error(ValueError):
    """The file is corrupt, or is not the product that was asked for."""


@dataclass(frozen=True, eq=False)
class Scan:
    """One 0.5 degree sweep from one radar.

    ``values`` is (radial, gate) in dBZ or m/s, with noise removed and NaN where there
    is no data. Radials are sorted by ``azimuths``, their center bearings in degrees.
    """

    site: str
    product: Product
    time: datetime
    lat: float
    lon: float
    gate_km: float
    azimuths: np.ndarray
    values: np.ndarray


def parse(site: Site, product: Product, data: bytes) -> Scan:
    try:
        return _parse(site, product, data)
    except Level3Error:
        raise
    except Exception as err:
        # MetPy signals corrupt input with many exception types, asserts included.
        raise Level3Error(f"cannot decode {product} file: {type(err).__name__}: {err}") from err


def _parse(site: Site, product: Product, data: bytes) -> Scan:
    f = Level3File(io.BytesIO(data))
    if f.prod_desc.prod_code != PRODUCT_CODES[product]:
        raise Level3Error(f"got product {f.prod_desc.prod_code}, want {PRODUCT_CODES[product]}")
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
    # 0.999 for every product, which is wrong for velocity's 0.25 km gates.
    gate_km = f.max_range / values.shape[1]
    # Drop what is out of range, keeping one gate more to smooth the edge with.
    values = values[:, : int(np.ceil(MAX_RANGE_KM / gate_km)) + 1]

    start = np.asarray(packet["start_az"], dtype=float)
    width = (np.asarray(packet["end_az"], dtype=float) - start) % 360
    azimuths = (start + width / 2) % 360
    order = np.argsort(azimuths)
    azimuths, values = azimuths[order], values[order]

    if product == "reflectivity":
        values = remove_specks(values, gate_km, np.median(width))
    # Values come in steps of 0.5, which half precision holds exactly in half the memory.
    values = values.astype(np.float16)
    return Scan(site.id, product, time, f.lat, f.lon, gate_km, azimuths, values)


def remove_specks(dbz: np.ndarray, gate_km: float, beam_deg: float) -> np.ndarray:
    """Blank isolated echoes that are both tiny and weak.

    This works on real area rather than screen pixels, so the result does not depend
    on zoom, and a small but intense core is always kept.
    """
    echo = np.nan_to_num(dbz, nan=-np.inf) >= MIN_DBZ
    labels, count = ndimage.label(echo, structure=np.ones((3, 3)))
    if count == 0:
        return dbz
    # Radials wrap around: join echoes that touch across north.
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
    labels = np.array([root(i) for i in range(count + 1)])[labels]

    gate_range = (np.arange(dbz.shape[1]) + 0.5) * gate_km
    area = np.broadcast_to(gate_range * np.radians(beam_deg) * gate_km, dbz.shape)
    index = np.arange(count + 1)
    total = ndimage.sum_labels(area, labels, index)
    peak = ndimage.maximum(np.where(echo, dbz, -np.inf), labels, index)
    speck = (total < SPECK_KM2) & (peak < SPECK_MAX_DBZ)
    speck[0] = False  # label 0 is everything that is not an echo
    return np.where(speck[labels], np.float32(np.nan), dbz)
