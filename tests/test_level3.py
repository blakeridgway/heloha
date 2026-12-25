import random

import numpy as np
import pytest
from helpers import raw, real_scan

from heloha.level3 import Level3Error, find_noise, parse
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


def noise(*echoes, cc=None):
    """Which of the echoes, given as (rows, columns, dBZ), are called noise."""
    grid = np.full((360, 230), np.nan, dtype=np.float32)
    for rows, cols, dbz in echoes:
        grid[rows, cols] = dbz
    found = find_noise(grid, 1.0, 1.0, cc)
    assert not found[np.isnan(grid)].any()
    return [bool(found[rows, cols].all()) for rows, cols, _ in echoes]


STORM = (slice(100, 140), slice(100, 140), 45)


def test_only_echoes_both_small_and_weak_are_specks():
    small_weak = (slice(10, 12), slice(50, 52), 25)
    small_intense = (30, 50, 60)
    large_weak = (slice(50, 60), slice(100, 110), 25)
    assert noise(small_weak, small_intense, large_weak) == [True, False, False]


def test_echo_across_north_counts_as_one():
    # Two halves of about 3.5 square km each: specks apart, not together.
    halves = [(row, slice(100, 102), 25) for row in (359, 0)]
    assert noise(*halves) == [False, False]
    assert noise(halves[0]) == [True]


def test_echo_with_mostly_low_cc_is_noise():
    birds = (slice(200, 240), slice(20, 60), 45)
    cc = np.full((360, 230), np.nan)  # as in real files, nothing where there is no echo
    cc[STORM[:2]] = 0.98
    cc[200:240, 20:60] = 0.5
    assert noise(STORM, birds, cc=cc) == [False, True]


def test_low_cc_inside_a_storm_is_kept():
    """Tornado debris and large hail look like this."""
    cc = np.full((360, 230), 0.98)
    cc[115:122, 115:122] = 0.4
    assert noise(STORM, cc=cc) == [False]


def test_shower_amid_birds_is_kept():
    birds = (slice(200, 260), slice(20, 100), 25)
    shower = (slice(228, 236), slice(56, 64), 40)
    cc = np.random.default_rng(1).uniform(0.2, 1.0, (360, 230))
    cc[228:236, 56:64] = 0.98
    grid = np.full((360, 230), np.nan, dtype=np.float32)
    for rows, cols, dbz in (birds, shower):
        grid[rows, cols] = dbz
    found = find_noise(grid, 1.0, 1.0, cc)
    assert not found[228:236, 56:64].any()
    assert found[200:260, 20:100].mean() > 0.95


def test_missing_cc_is_not_low_cc():
    assert noise(STORM, cc=np.full((360, 230), np.nan)) == [False]


def echo_km2(scan, *, raw, at_least=20):
    gate_range = (np.arange(scan.values.shape[1]) + 0.5) * scan.gate_km
    area = gate_range * np.radians(360 / len(scan.azimuths)) * scan.gate_km
    return ((np.nan_to_num(scan.grid(raw=raw), nan=-99) >= at_least) * area).sum()


def test_clear_night_clutter_is_mostly_removed():
    data, cc = raw("KFDR", "reflectivity"), raw("KFDR", "cc")
    scan = parse(SITES["KFDR"], "reflectivity", data, cc)
    assert scan.used_cc
    assert echo_km2(scan, raw=False) < 0.4 * echo_km2(scan, raw=True)
    without = parse(SITES["KFDR"], "reflectivity", data)
    assert not without.used_cc
    np.testing.assert_array_equal(without.values, scan.values)


def test_tornadic_storm_is_left_alone():
    """Norman, Oklahoma, 27 February 2023, with the tornado on the ground."""
    data, cc = raw("KTLX", "tornado_reflectivity"), raw("KTLX", "tornado_cc")
    scan = parse(SITES["KTLX"], "reflectivity", data, cc)
    assert scan.used_cc
    assert echo_km2(scan, raw=False) > 0.98 * echo_km2(scan, raw=True)
    assert echo_km2(scan, raw=False, at_least=50) > 0.99 * echo_km2(scan, raw=True, at_least=50)


@pytest.mark.parametrize("cc", [b"corrupt", raw("KTLX", "tornado_cc"), raw("KFDR", "velocity")])
def test_unusable_cc_is_ignored(cc):
    scan = parse(SITES["KFDR"], "reflectivity", raw("KFDR", "reflectivity"), cc)
    assert not scan.used_cc
    assert np.isfinite(scan.grid()).any()


def test_cc_from_another_time_is_ignored():
    scan = parse(
        SITES["KTLX"], "reflectivity", raw("KTLX", "reflectivity"), raw("KTLX", "tornado_cc")
    )
    assert not scan.used_cc
