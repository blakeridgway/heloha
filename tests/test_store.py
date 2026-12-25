from datetime import timedelta

from helpers import NOW, fake_scan

from heloha.store import MAX_FRAMES, ScanStore


def filled(*scans) -> ScanStore:
    store = ScanStore()
    for scan in scans:
        store.add(scan)
    return store


def test_only_newer_scans_are_added():
    store = ScanStore()
    assert store.add(fake_scan(minutes_ago=5))
    assert not store.add(fake_scan(minutes_ago=5))
    assert not store.add(fake_scan(minutes_ago=6))
    assert store.version == 1


def test_replace_swaps_a_scan_in_place():
    first, second = fake_scan(minutes_ago=5), fake_scan(minutes_ago=1)
    store = filled(first, second)
    better = fake_scan(minutes_ago=5, value=30)
    assert store.replace(better)
    assert store.version == 3
    assert store.at("reflectivity", first.time) == [better]
    assert store.at("reflectivity") == [second]
    assert not store.replace(fake_scan(minutes_ago=9))
    assert not store.replace(fake_scan("KINX", minutes_ago=5))


def test_keeps_a_limited_history():
    store = filled(*(fake_scan(minutes_ago=100 - i) for i in range(MAX_FRAMES + 3)))
    _, times = store.timeline("reflectivity")
    assert len(times) == MAX_FRAMES
    assert times == sorted(times)


def test_loop_frames_match_by_time_not_position():
    """Radars scan at different rates, so the Nth scans of two sites do not go together."""
    store = filled(
        *(fake_scan("KTLX", minutes_ago=m) for m in range(44, -1, -4)),
        *(fake_scan("KINX", minutes_ago=m) for m in range(40, -1, -8)),
    )
    _, times = store.timeline("reflectivity")
    for when in times[1:]:
        scans = store.at("reflectivity", when)
        assert len(scans) == 2
        assert all(timedelta(0) <= when - s.time < timedelta(minutes=8) for s in scans)


def test_stale_radar_is_left_out():
    store = filled(fake_scan("KTLX", minutes_ago=2), fake_scan("KINX", minutes_ago=45))
    assert [s.site for s in store.at("reflectivity")] == ["KTLX"]


def test_loop_follows_another_site_when_the_reference_is_down():
    store = filled(fake_scan("KTLX", minutes_ago=2), fake_scan("KINX", minutes_ago=1))
    assert store.timeline("reflectivity")[0] == "KTLX"
    store = filled(fake_scan("KTLX", minutes_ago=60), fake_scan("KINX", minutes_ago=1))
    assert store.timeline("reflectivity") == ("KINX", [NOW - timedelta(minutes=1)])
    assert ScanStore().timeline("reflectivity") == (None, [])
