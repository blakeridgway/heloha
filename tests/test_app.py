import pytest
from fastapi.testclient import TestClient
from helpers import NOW, fake_scan

from heloha.app import create_app
from heloha.sites import SITES


@pytest.fixture
def web():
    app = create_app(live=False)
    with TestClient(app) as client:
        client.store = app.state.store
        yield client


def test_page_lists_every_site_and_color(web):
    assert web.get("/healthz").text == "ok"
    page = web.get("/").text
    assert all(site in page for site in SITES)
    assert "#c00080" in page and "inbound" in page


def test_no_data_is_an_error_not_a_blank_map(web):
    assert web.get("/api/v1/tile/composite/reflectivity/latest/7/29/50.png").status_code == 503
    assert web.get("/api/v1/frames").json()["frames"] == []


def test_frames_and_tiles(web):
    for minutes in (8, 4, 0):
        web.store.add(fake_scan(minutes_ago=minutes, value=30 + minutes))
    d = web.get("/api/v1/frames").json()
    epoch = int(NOW.timestamp())
    assert d["frames"] == [epoch - 480, epoch - 240, epoch]
    assert d["reference"] == "KTLX" and d["sites_live"] == ["KTLX"]

    base = "/api/v1/tile/composite/reflectivity"
    tiles = [web.get(f"{base}/{t}/7/29/50.png") for t in d["frames"]]
    assert all(r.status_code == 200 and r.content.startswith(b"\x89PNG") for r in tiles)
    assert tiles[0].content != tiles[2].content
    assert web.get(f"{base}/latest/7/29/50.png").content == tiles[2].content


def test_raw_switch(web):
    web.store.add(fake_scan())
    url = "/api/v1/tile/composite/reflectivity/latest/7/29/50.png"
    assert web.get(f"{url}?raw=true").status_code == 200
    assert web.get(f"{url}?raw=maybe").status_code == 422
    assert 'id="btn-raw"' in web.get("/").text


def test_single_site_tile_accepts_either_case(web):
    web.store.add(fake_scan())
    for site in ("KTLX", "ktlx"):
        assert web.get(f"/api/v1/tile/{site}/7/29/50.png").status_code == 200
    assert web.get("/api/v1/tile/KINX/7/29/50.png").status_code == 503


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("reflectivity/latest/7/999/50.png", 404),
        ("reflectivity/latest/99/0/0.png", 422),
        ("reflectivity/soon/7/29/50.png", 400),
        ("reflectivity/999999999999999999999/7/29/50.png", 400),
        ("rainbow/latest/7/29/50.png", 422),
    ],
)
def test_bad_tile_requests(web, path, status):
    web.store.add(fake_scan())
    assert web.get(f"/api/v1/tile/composite/{path}").status_code == status


def test_alerts_before_the_first_fetch(web):
    d = web.get("/api/v1/alerts").json()
    assert d["features"] == [] and d["updated"] is None
