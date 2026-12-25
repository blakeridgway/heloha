"""Ingest and alerts, against a stand-in for the NWS servers."""

import asyncio
from collections import Counter
from datetime import timedelta

import httpx
from helpers import NOW, raw

from heloha.alerts import AlertFeed
from heloha.ingest import Ingester, product_url
from heloha.sites import SITES
from heloha.store import ScanStore

SQUARE = [[[-98.0, 35.0], [-97.0, 35.0], [-97.0, 36.0], [-98.0, 35.0]]]
ZONE = "https://api.weather.gov/zones/county/OKC109"


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_product_urls():
    site = SITES["KTLX"]
    assert product_url(site, "reflectivity").endswith("/DS.p94r0/SI.ktlx/sn.last")
    assert product_url(site, "velocity").endswith("/DS.p99v0/SI.ktlx/sn.last")


def test_ingest_survives_bad_feeds_and_skips_unchanged_files():
    files = {
        product_url(SITES["KFDR"], "reflectivity"): raw("KFDR", "reflectivity"),
        product_url(SITES["KFDR"], "velocity"): raw("KFDR", "velocity"),
        product_url(SITES["KTLX"], "velocity"): b"corrupt",
    }
    seen = Counter()

    def handler(request):
        url = str(request.url)
        if "SI.kinx" in url:
            raise httpx.ConnectTimeout("too slow")
        if url not in files:
            return httpx.Response(403)
        if request.headers.get("If-Modified-Since") == "yesterday":
            seen["unchanged"] += 1
            return httpx.Response(304)
        seen["sent"] += 1
        return httpx.Response(200, content=files[url], headers={"Last-Modified": "yesterday"})

    async def run():
        store = ScanStore()
        ingester = Ingester(client(handler), store)
        await ingester.run_once()
        assert store.version == 2
        assert store.timeline("velocity")[0] == "KFDR"
        await ingester.run_once()
        assert store.version == 2

    asyncio.run(run())
    # The corrupt file is asked for again, the two good ones are not re-sent.
    assert seen == {"sent": 4, "unchanged": 2}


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
