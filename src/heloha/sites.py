"""The NEXRAD sites Heloha ingests. The map page reads this list too."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Site:
    id: str
    name: str
    lat: float
    lon: float


SITES: dict[str, Site] = {
    s.id: s
    for s in (
        Site("KTLX", "Oklahoma City, OK", 35.3331, -97.2778),
        Site("KINX", "Tulsa, OK", 36.1750, -95.5647),
        Site("KVNX", "Vance AFB, OK", 36.7408, -98.1278),
        Site("KFDR", "Frederick, OK", 34.3622, -98.9764),
        Site("KSRX", "Fort Smith, AR", 35.2906, -94.3619),
        Site("KLZK", "Little Rock, AR", 34.8364, -92.2622),
        Site("KSHV", "Shreveport, LA", 32.4508, -93.8411),
        Site("KFWS", "Fort Worth, TX", 32.5728, -97.3028),
        Site("KDYX", "Dyess AFB, TX", 32.5386, -99.2539),
        Site("KAMA", "Amarillo, TX", 35.2333, -101.7092),
        Site("KLBB", "Lubbock, TX", 33.6542, -101.8142),
        Site("KICT", "Wichita, KS", 37.6545, -97.4433),
        Site("KDDC", "Dodge City, KS", 37.7608, -99.9689),
        Site("KSGF", "Springfield, MO", 37.2353, -93.4008),
        Site("KEAX", "Kansas City, MO", 38.8100, -94.2644),
    )
}

# The loop follows this site's scan times whenever it is reporting.
REFERENCE_SITE = "KTLX"
