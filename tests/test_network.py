"""Ingest and alerts, against a stand-in for the NWS servers."""

import asyncio
from collections import Counter
from datetime import timedelta

import httpx
from helpers import NOW, fake_scan, raw

from heloha.alerts import AlertFeed
from heloha.ingest import Ingester, key_prefix
from heloha.sites import SITES
from heloha.store import MAX_FRAMES, ScanStore

SQUARE = [[[-98.0, 35.0], [-97.0, 35.0], [-97.0, 36.0], [-98.0, 35.0]]]
ZONE = "https://api.weather.gov/zones/county/OKC109"


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class Bucket:
    """Stands in for the S3 bucket: a listing, plus files by key."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.broken: set[str] = set()
        self.downloads: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = request.url.path[1:]
        if self.broken & {key, request.url.params.get("prefix")}:
            raise httpx.ConnectTimeout("too slow")
        if key and key not in self.files:
            return httpx.Response(404)
        if key:
            self.downloads.append(key)
            return httpx.Response(200, content=self.files[key])
        assert request.url.params["list-type"] == "2"
        prefix, after = request.url.params["prefix"], request.url.params["start-after"]
        keys = sorted(k for k in self.files if k.startswith(prefix) and k > after)
        items = "".join(f"<Contents><Key>{k}</Key><Size>1</Size></Contents>" for k in keys)
        ns = "http://s3.amazonaws.com/doc/2006-03-01/"
        xml = f'<?xml version="1.0"?><ListBucketResult xmlns="{ns}">{items}</ListBucketResult>'
        return httpx.Response(200, text=xml)


def key(site: str, name: str, minutes_ago: float) -> str:
    return f"{site}_{name}_{NOW - timedelta(minutes=minutes_ago):%Y_%m_%d_%H_%M_%S}"


def run_ingest(bucket: Bucket, *between_runs) -> ScanStore:
    async def run():
        store = ScanStore()
        ingester = Ingester(client(bucket), store)
        await ingester.run_once()
        for change in between_runs:
            change()
            await ingester.run_once()
        return store

    return asyncio.run(run())


def test_key_names():
    assert key_prefix(SITES["KTLX"], "reflectivity") == "TLX_N0B_"
    assert key_prefix(SITES["KTLX"], "velocity") == "TLX_N0G_"


def test_one_bad_feed_does_not_affect_the_others():
    bucket = Bucket(
        {
            key("FDR", "N0B", 3): raw("KFDR", "reflectivity"),
            key("FDR", "N0G", 3): raw("KFDR", "velocity"),
            key("TLX", "N0B", 3): b"corrupt",
            key("INX", "N0B", 3): raw("KTLX", "reflectivity"),  # from the wrong radar
        }
    )
    bucket.broken.add("VNX_N0B_")
    store = run_ingest(bucket)
    assert store.version == 2
    assert store.timeline("reflectivity")[0] == "KFDR"
    assert store.timeline("velocity")[0] == "KFDR"


def test_each_file_is_downloaded_once():
    old, new = key("TLX", "N0B", 9), key("TLX", "N0B", 3)
    bucket = Bucket({old: b"corrupt"})
    store = run_ingest(
        bucket, lambda: None, lambda: bucket.files.update({new: raw("KTLX", "reflectivity")})
    )
    assert bucket.downloads == [old, new]
    assert store.version == 1


def test_failed_download_is_retried():
    name = key("TLX", "N0B", 3)
    bucket = Bucket({name: raw("KTLX", "reflectivity")})
    bucket.broken.add(name)
    assert run_ingest(bucket, bucket.broken.clear).version == 1


def test_scan_is_shown_at_once_and_filtered_when_cc_arrives(monkeypatch):
    monkeypatch.setattr("heloha.ingest.parse", lambda *args: fake_scan(cc=args[3]))
    refl, cc = key("TLX", "N0B", 1), key("TLX", "N0C", 1)
    bucket = Bucket({refl: b"scan"})
    filtered = []

    def look(store):
        filtered.append([s.used_cc for s in store.at("reflectivity")])

    async def run():
        store = ScanStore()
        ingester = Ingester(client(bucket), store)
        await ingester.run_once()
        look(store)
        bucket.broken.add(cc)  # the next try fails outright
        await ingester.run_once()
        look(store)
        bucket.broken.clear()
        bucket.files[cc] = b"cc"
        await ingester.run_once()
        look(store)
        await ingester.run_once()

    asyncio.run(run())
    assert filtered == [[False], [False], [True]]
    assert bucket.downloads == [refl, cc]


def test_cc_is_fetched_with_the_scan():
    bucket = Bucket(
        {
            key("FDR", "N0B", 3): raw("KFDR", "reflectivity"),
            key("FDR", "N0C", 3): raw("KFDR", "cc"),
        }
    )
    store = run_ingest(bucket)
    scans = [s for ring in store._rings.values() for s in ring]
    assert [s.used_cc for s in scans] == [True]
    assert store.version == 1


def test_start_loads_one_recent_loop(monkeypatch):
    monkeypatch.setattr("heloha.ingest.parse", lambda *_: fake_scan())
    recent = [key("TLX", "N0B", m) for m in range(5 * MAX_FRAMES, 0, -4)]
    bucket = Bucket(dict.fromkeys([key("TLX", "N0B", 300), *recent], b""))
    run_ingest(bucket)
    assert bucket.downloads == recent[-MAX_FRAMES:]


def alert(event, geometry=None, zones=(), ends=60):
    return {
        "geometry": geometry,
        "properties": {
            "event": event,
            "areaDesc": "Somewhere",
            "affectedZones": list(zones),
            "expires": (NOW + timedelta(minutes=min(ends, 5))).isoformat(),
            "ends": (NOW + timedelta(minutes=ends)).isoformat(),
        },
    }


def test_alerts():
    polygon = {"type": "Polygon", "coordinates": SQUARE}
    features = [
        alert("Tornado Warning", polygon),
        alert("Tornado Watch", zones=[ZONE, "https://example.com/not-nws"]),
        alert("Freeze Warning", zones=[ZONE]),
        alert("Severe Thunderstorm Warning", polygon, ends=-10),
    ]
    asked = Counter()

    def handler(request):
        asked[str(request.url).split("?")[0]] += 1
        if "/zones/" in str(request.url):
            return httpx.Response(200, json={"geometry": polygon})
        return httpx.Response(200, json={"features": features})

    async def run():
        feed = AlertFeed(client(handler))
        await feed.refresh()
        await feed.refresh()
        return feed.current()

    result = asyncio.run(run())
    # The watch gets its shape from its zone, and the warning is drawn over it.
    assert [f["properties"]["event"] for f in result["features"]] == [
        "Tornado Watch",
        "Tornado Warning",
    ]
    assert result["features"][0]["geometry"] == {"type": "MultiPolygon", "coordinates": [SQUARE]}
    assert result["not_drawn"] == {"Freeze Warning": 1}
    assert asked == {"https://api.weather.gov/alerts/active": 2, ZONE: 1}


def test_failed_zone_lookup_is_reported_and_retried():
    replies = iter([500, 200])

    def handler(request):
        if "/zones/" in str(request.url):
            geometry = {"type": "Polygon", "coordinates": SQUARE}
            return httpx.Response(next(replies), json={"geometry": geometry})
        return httpx.Response(200, json={"features": [alert("Tornado Watch", zones=[ZONE])]})

    async def run():
        feed = AlertFeed(client(handler))
        await feed.refresh()
        assert feed.current()["not_drawn"] == {"Tornado Watch": 1}
        await feed.refresh()
        assert len(feed.current()["features"]) == 1

    asyncio.run(run())
