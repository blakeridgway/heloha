"""Active NWS alerts, with shapes filled in for those issued by county or zone."""

import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime

import httpx

log = logging.getLogger(__name__)

ALERTS_URL = "https://api.weather.gov/alerts/active?area=OK,TX,KS,AR,MO,LA,CO,NM"
ZONE_PREFIX = "https://api.weather.gov/zones/"

# Most alerts, all watches included, name zones instead of carrying a polygon. Zone
# shapes are looked up for these; the rest (freeze, wind, ...) are only counted.
# Drawn in this order, so the most serious ends up on top.
SEVERE = (
    "Special Weather Statement",
    "Flash Flood Watch",
    "Flood Watch",
    "Severe Thunderstorm Watch",
    "Tornado Watch",
    "Flash Flood Warning",
    "Severe Thunderstorm Warning",
    "Tornado Warning",
)


class AlertFeed:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._zones: dict[str, list] = {}
        self._slots = asyncio.Semaphore(5)
        self._features: list[dict] = []
        self._updated: datetime | None = None

    async def refresh(self) -> None:
        resp = await self._client.get(ALERTS_URL)
        resp.raise_for_status()
        self._features = await asyncio.gather(*(self._shape(f) for f in resp.json()["features"]))
        self._updated = datetime.now(UTC)

    def current(self) -> dict:
        """GeoJSON of the drawable alerts, plus a count of those with no shape."""
        active = [f for f in self._features if not _is_over(f["properties"])]
        drawn = [f for f in active if f["geometry"]]
        drawn.sort(key=lambda f: _rank(f["properties"]["event"]))
        return {
            "type": "FeatureCollection",
            "features": drawn,
            "not_drawn": Counter(f["properties"]["event"] for f in active if not f["geometry"]),
            "updated": self._updated,
        }

    async def _shape(self, feature: dict) -> dict:
        props = feature["properties"]
        geometry = feature.get("geometry")
        if geometry is None and props["event"] in SEVERE:
            zones = [z for z in props.get("affectedZones", []) if z.startswith(ZONE_PREFIX)]
            shapes = await asyncio.gather(*(self._zone(z) for z in zones))
            polygons = [polygon for shape in shapes for polygon in shape]
            if polygons:
                geometry = {"type": "MultiPolygon", "coordinates": polygons}
        keep = ("event", "areaDesc", "headline", "expires", "ends")
        return {
            "type": "Feature",
            "geometry": geometry,
            "properties": {k: props.get(k) for k in keep},
        }

    async def _zone(self, url: str) -> list:
        """A zone's polygons. Zone shapes hardly ever change, so they are kept."""
        if url not in self._zones:
            try:
                async with self._slots:
                    resp = await self._client.get(url)
                resp.raise_for_status()
                self._zones[url] = _polygons(resp.json()["geometry"])
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as err:
                log.warning("zone %s failed: %s %s", url, type(err).__name__, err)
                return []  # not kept, so the next refresh tries again
        return self._zones[url]


def _polygons(geometry: dict) -> list:
    kind = geometry["type"]
    if kind == "GeometryCollection":
        return [p for g in geometry["geometries"] for p in _polygons(g)]
    if kind not in ("Polygon", "MultiPolygon"):
        return []
    polygons = [geometry["coordinates"]] if kind == "Polygon" else geometry["coordinates"]
    # Three decimals is about 100 m, and cuts the size of the response a lot.
    return [
        [[[round(lon, 3), round(lat, 3)] for lon, lat, *_ in ring] for ring in polygon]
        for polygon in polygons
    ]


def _is_over(props: dict) -> bool:
    # "expires" is when the message lapses, which can be well before the event ends.
    ends = [datetime.fromisoformat(t) for t in (props["ends"], props["expires"]) if t]
    return bool(ends) and max(ends) < datetime.now(UTC)


def _rank(event: str) -> int:
    return SEVERE.index(event) if event in SEVERE else -1
