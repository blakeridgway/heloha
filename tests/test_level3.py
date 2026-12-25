import random

import numpy as np
import pytest
from helpers import raw, real_scan

from heloha.level3 import Level3Error, parse, remove_specks
from heloha.sites import SITES


def test_reflectivity():
    scan = real_scan("KFDR", "reflectivity")
    # Half-degree radials and quarter-kilometer gates, cut off at 230 km.
    assert scan.values.shape == (720, 921)
    assert scan.gate_km == pytest.approx(0.25)
    assert scan.time.isoformat() == "2026-12-25T03:57:11+00:00"
    assert np.nanmin(scan.values) == -32.0
    assert np.nanmax(scan.values) == 63.0
    assert (np.diff(scan.azimuths) > 0).all()


def test_velocity():
    scan = real_scan("KFDR", "velocity")
    assert scan.values.shape == (720, 921)
    assert scan.gate_km == pytest.approx(0.25)
    assert np.nanmin(scan.values) == -63.5
    assert np.nanmax(scan.values) == 63.0


def test_velocity_lines_up_with_reflectivity():
    """Same radar and volume: where there is a velocity there should be an echo."""
    refl, vel = real_scan("KFDR", "reflectivity"), real_scan("KFDR", "velocity")
    ray, gate = np.nonzero(np.isfinite(vel.values))
    turn = np.abs((vel.azimuths[ray][:, None] - refl.azimuths + 180) % 360 - 180)
    refl_gate = ((gate + 0.5) * vel.gate_km / refl.gate_km).astype(int)
    echo = np.isfinite(refl.values[turn.argmin(axis=1), refl_gate])
    assert echo.mean() > 0.9


def test_wrong_product_or_site_is_rejected():
    with pytest.raises(Level3Error, match="got product 153"):
        parse(SITES["KFDR"], "velocity", raw("KFDR", "reflectivity"))
    with pytest.raises(Level3Error, match="not KTLX"):
        parse(SITES["KTLX"], "reflectivity", raw("KFDR", "reflectivity"))


def test_corrupt_files_only_raise_level3error():
    good, rng = raw("KTLX", "reflectivity"), random.Random(1)
    rejected = 0
    for i in range(300):
        bad = bytearray(good)
        if i % 2:
            del bad[rng.randrange(len(bad)) :]
        else:
            for _ in range(5):
                bad[rng.randrange(30, 190)] = rng.randrange(256)
        try:
            parse(SITES["KTLX"], "reflectivity", bytes(bad))
        except Level3Error:
            rejected += 1
    assert rejected > 200
    for junk in (b"", b"<html>403 Forbidden</html>"):
        with pytest.raises(Level3Error):
            parse(SITES["KTLX"], "reflectivity", junk)


def specks(*echoes, shape=(360, 230)):
    grid = np.full(shape, np.nan, dtype=np.float32)
    for rows, cols, dbz in echoes:
        grid[rows, cols] = dbz
    return grid, remove_specks(grid, 1.0, 1.0)


def test_small_weak_echo_is_removed():
    _, out = specks((slice(10, 12), slice(50, 52), 25))
    assert np.isnan(out).all()


def test_small_intense_core_is_kept():
    grid, out = specks((10, 50, 60))
    np.testing.assert_array_equal(out, grid)


def test_large_weak_echo_is_kept():
    grid, out = specks((slice(10, 20), slice(100, 110), 25))
    np.testing.assert_array_equal(out, grid)


def test_echo_across_north_counts_as_one():
    # Two halves of about 3.5 square km each: specks apart, not together.
    halves = [(row, slice(100, 102), 25) for row in (359, 0)]
    grid, out = specks(*halves)
    np.testing.assert_array_equal(out, grid)
    _, alone = specks(halves[0])
    assert np.isnan(alone).all()
