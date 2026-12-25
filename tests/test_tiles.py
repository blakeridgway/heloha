import io
import math
from dataclasses import replace

import numpy as np
import pytest
from helpers import fake_scan, real_scan, with_grid
from PIL import Image

from heloha.sites import SITES
from heloha.tiles import PALETTES, TileRenderer, composite, in_reach, sample, to_png

KTLX = SITES["KTLX"]


def tile_at(lat: float, lon: float, z: int) -> tuple[int, int]:
    n = 2**z
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return int((lon + 180) / 360 * n), int(y)


def color(value: float, product: str) -> tuple[int, ...]:
    png = to_png(np.full((256, 256), value), product)
    return Image.open(io.BytesIO(png)).convert("RGBA").getpixel((0, 0))


def test_echo_is_drawn_where_it_is():
    """One bright gate 100 km due east of the radar, found again on the map."""
    grid = np.full((360, 300), np.nan, dtype=np.float32)
    grid[89:91, 99:101] = 60
    scan = with_grid(fake_scan(), grid)
    lon = KTLX.lon + math.degrees(100 / (6371 * math.cos(math.radians(KTLX.lat))))
    z = 9
    x, y = tile_at(KTLX.lat, lon, z)
    rows, cols = np.nonzero(np.isfinite(composite([scan], z, x, y)))
    got_lon = (x + (cols.mean() + 0.5) / 256) / 2**z * 360 - 180
    merc = math.pi * (1 - 2 * (y + (rows.mean() + 0.5) / 256) / 2**z)
    got_lat = math.degrees(math.atan(math.sinh(merc)))
    assert got_lon == pytest.approx(lon, abs=0.01)
    assert got_lat == pytest.approx(KTLX.lat, abs=0.01)


def test_sampling_across_north_and_past_the_last_gate():
    scan = fake_scan()
    values = sample(scan, np.array([0.0, 359.99, 180.0, 10.0]), np.array([50.0, 50.0, 0.1, 400.0]))
    np.testing.assert_allclose(values[:3], 50)
    assert np.isnan(values[3])


def test_missing_sector_stays_empty():
    scan = fake_scan()
    keep = np.r_[0:90, 120:360]
    object.__setattr__(scan, "azimuths", scan.azimuths[keep])
    scan = with_grid(scan, scan.values[keep])
    values = sample(scan, np.array([45.0, 105.0]), np.array([50.0, 50.0]))
    assert np.isfinite(values[0]) and np.isnan(values[1])


def test_velocity_couplet_is_not_averaged_away():
    grid = np.full((360, 300), -40, dtype=np.float32)
    grid[90:] = 40
    scan = with_grid(fake_scan(product="velocity"), grid)
    bearings = np.linspace(88, 92, 41)
    assert set(np.abs(sample(scan, bearings, np.full(41, 60.0)))) == {40}


def test_nearest_radar_wins():
    scans = [fake_scan("KTLX", value=30), fake_scan("KINX", value=50)]
    for site, value in (("KTLX", 30), ("KINX", 50)):
        x, y = tile_at(SITES[site].lat, SITES[site].lon, 10)
        np.testing.assert_allclose(composite(scans, 10, x, y), value)


def test_adjacent_tiles_have_no_seam():
    """Echoes must carry on across the edge between two tiles."""
    scan = real_scan("KFDR", "reflectivity")
    x, y = tile_at(scan.lat, scan.lon, 8)
    left, right = composite([scan], 8, x, y), composite([scan], 8, x + 1, y)
    both = np.isfinite(left[:, -1]) == np.isfinite(right[:, 0])
    assert both.mean() > 0.9


def test_noise_is_drawn_only_in_raw():
    scan = fake_scan()
    everything = np.packbits(np.ones(scan.values.shape, dtype=bool))
    scan = replace(scan, noise=everything)
    x, y = tile_at(KTLX.lat, KTLX.lon, 9)
    assert np.isnan(composite([scan], 9, x, y)).all()
    np.testing.assert_allclose(composite([scan], 9, x, y, raw=True), 50)
    renderer = TileRenderer()
    drawn = [renderer.render([scan], "reflectivity", 9, x, y, raw=raw) for raw in (False, True)]
    assert drawn[0] != drawn[1]
    # Once CC arrives the same scan is drawn again.
    cleared = replace(scan, noise=None, used_cc=True)
    assert renderer.render([cleared], "reflectivity", 9, x, y) == drawn[1]


def test_colors():
    assert color(np.nan, "reflectivity")[3] == 0
    assert color(19.9, "reflectivity")[3] == 0
    assert color(20, "reflectivity") == (0x02, 0x8E, 0x00, 210)
    assert color(75, "reflectivity") == (0xFF, 0xF7, 0x00, 255)
    assert color(0, "velocity")[3] == 0


def test_inbound_is_green_and_outbound_is_red():
    for speed in (5, 20, 40):
        r, g, _, a = color(-speed, "velocity")
        assert g > r and a > 0
        r, g, _, a = color(speed, "velocity")
        assert r > g and a > 0
    assert "inbound" in PALETTES["velocity"][0].label


def test_reach():
    x, y = tile_at(KTLX.lat, KTLX.lon, 8)
    assert in_reach(fake_scan(), 8, x, y)
    assert not in_reach(fake_scan(), 8, x + 10, y)
    assert in_reach(fake_scan(), 0, 0, 0)


def test_cache_follows_the_scans():
    renderer = TileRenderer(max_tiles=2)
    x, y = tile_at(KTLX.lat, KTLX.lon, 8)
    old, new = fake_scan(minutes_ago=5, value=30), fake_scan(value=50)
    first = renderer.render([old], "reflectivity", 8, x, y)
    assert renderer.render([old], "reflectivity", 8, x, y) is first
    # A radar too far away to matter does not cause a redraw.
    far = fake_scan("KEAX")
    assert renderer.render([old, far], "reflectivity", 8, x, y) is first
    assert renderer.render([new], "reflectivity", 8, x, y) != first
    renderer.render([new], "reflectivity", 8, x + 1, y)
    assert len(renderer._tiles) == 2
