"""STAC 生态对齐测试（W8 P1-5）：端点保持标准，eodag/pystac-client 才能零开发接入。

验收要点（离线、不依赖 pgSTAC 实例）：
- 落地页 `rel=search` 同时给 POST 与 GET、`application/geo+json`、绝对 URL；
- 集合/条目集合响应补齐 `self`/`root`（集合另有 `items`）导航链接且不覆盖 pgSTAC 原值；
- GET `/search` 与 POST 同口径，非法 bbox 走统一 422 信封；
- `PUBLIC_BASE_URL` 生效时链接按公网地址生成（反代/门户场景必需）。
"""
import pytest

from app import config as app_config
from app.config import settings

from tests.test_stac_api import client_get, client_with


def _hrefs(payload):
    return [link.get("href") for link in payload.get("links", [])]


def _link(payload, rel, method=None):
    for link in payload.get("links", []):
        if link.get("rel") == rel and (method is None or link.get("method") == method):
            return link
    return None


# ---------- 落地页：客户端发现入口 ----------


def test_landing_exposes_search_post_and_get():
    body = client_get("/stac/v1").json()
    post = _link(body, "search", "POST")
    get = _link(body, "search", "GET")
    assert post is not None and get is not None
    # pystac-client 用 POST /search 做条目检索，media type 必须是 geo+json
    assert post["type"] == "application/geo+json"
    assert post["href"].endswith("/stac/v1/search")
    assert get["href"].endswith("/stac/v1/search")


def test_landing_links_are_absolute():
    body = client_get("/stac/v1").json()
    for href in _hrefs(body):
        assert href.startswith("http://") or href.startswith("https://"), href
    assert _link(body, "self")["href"].endswith("/stac/v1")


def test_landing_conformance_declares_item_search():
    body = client_get("/stac/v1").json()
    conforms = set(body["conformsTo"])
    assert "https://api.stacspec.org/v1.1.0/core" in conforms
    assert "https://api.stacspec.org/v1.1.0/collections" in conforms
    assert "https://api.stacspec.org/v1.1.0/item-search" in conforms


def test_landing_conformance_declares_v1_0_for_pystac_client():
    """pystac-client 0.8.6/0.9.0 的 ITEM_SEARCH 正则只匹配 v1.0.x 的一致性 URI。

    缺 v1.0.0 时 `Client.open(...).search()` 直接抛
    `DoesNotConformTo("ITEM_SEARCH", "There is no fallback option available for search.")`
    —— W9 首跑用 pystac-client 做外部检索演练时实测暴露。
    """
    body = client_get("/stac/v1").json()
    conforms = set(body["conformsTo"])
    for conformance_class in ("core", "collections", "item-search", "ogcapi-features"):
        assert f"https://api.stacspec.org/v1.0.0/{conformance_class}" in conforms


def test_public_base_url_overrides_links(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://geo.example.com")
    body = client_get("/stac/v1").json()
    assert _link(body, "self")["href"] == "https://geo.example.com/stac/v1"
    assert _link(body, "search", "POST")["href"] == "https://geo.example.com/stac/v1/search"


# ---------- 集合：导航链接归一 ----------


def test_empty_collections_keep_navigation_links():
    body = client_get("/stac/v1/collections").json()
    assert body["collections"] == []
    self_link = _link(body, "self")
    assert self_link and self_link["href"].endswith("/stac/v1/collections")
    root_link = _link(body, "root")
    assert root_link and root_link["href"].endswith("/stac/v1")


def test_collection_gets_self_root_and_items_links():
    with client_with(collections=[{"id": "usgs-ned", "type": "Collection"}]) as (c, _):
        body = c.get("/stac/v1/collections").json()
        collection = body["collections"][0]
        assert collection["id"] == "usgs-ned"
        assert collection["type"] == "Collection"
        assert collection["stac_version"] == "1.1.0"
        assert _link(collection, "self")["href"].endswith("/collections/usgs-ned")
        assert _link(collection, "root")["href"].endswith("/stac/v1")
        items = _link(collection, "items")
        assert items["href"].endswith("/collections/usgs-ned/items")
        assert items["type"] == "application/geo+json"


def test_collection_detail_has_self_link():
    with client_with(collections=[{"id": "usgs-ned", "type": "Collection"}]) as (c, _):
        body = c.get("/stac/v1/collections/usgs-ned").json()
        assert _link(body, "self")["href"].endswith("/collections/usgs-ned")
        assert _link(body, "items")["href"].endswith("/collections/usgs-ned/items")


def test_collection_links_are_not_duplicated():
    with client_with(
        collections=[
            {
                "id": "usgs-ned",
                "type": "Collection",
                "links": [{"rel": "self", "href": "https://pgstac.local/collections/usgs-ned"}],
            }
        ]
    ) as (c, _):
        collection = c.get("/stac/v1/collections").json()["collections"][0]
        selfs = [link for link in collection["links"] if link.get("rel") == "self"]
        assert len(selfs) == 1
        # 已有链接保留 pgSTAC 原值，不被路由覆盖
        assert selfs[0]["href"] == "https://pgstac.local/collections/usgs-ned"


# ---------- 条目集合：self/root 补齐 + pgSTAC 分页链接保留 ----------


def test_items_collection_adds_navigation_and_keeps_pagination():
    result = {
        "type": "FeatureCollection",
        "features": [{"id": "ds-1"}],
        "numberReturned": 1,
        "links": [
            {"rel": "next", "href": "https://pgstac.local/search?token=n1", "type": "application/geo+json"},
            {"rel": "self", "href": "https://pgstac.local/collections/usgs-ned/items"},
        ],
    }
    with client_with(search_result=result) as (c, ex):
        body = c.get("/stac/v1/collections/usgs-ned/items?limit=5").json()
        assert ex.searches[-1] == {"collections": ["usgs-ned"], "limit": 5}
        assert body["type"] == "FeatureCollection"
        assert _link(body, "next")["href"] == "https://pgstac.local/search?token=n1"
        assert len([l for l in body["links"] if l["rel"] == "self"]) == 1
        assert _link(body, "root")["href"].endswith("/stac/v1")


def test_empty_items_collection_is_standard_feature_collection():
    body = client_get("/stac/v1/collections/any/items").json()
    assert body["type"] == "FeatureCollection"
    assert body["features"] == []
    assert _link(body, "self")["href"].endswith("/collections/any/items")
    assert _link(body, "root")["href"].endswith("/stac/v1")


# ---------- 检索：POST 与 GET 同口径 ----------


def test_post_search_forwards_body_and_links():
    result = {"type": "FeatureCollection", "features": [{"id": "ds-1"}]}
    with client_with(search_result=result) as (c, ex):
        r = c.post(
            "/stac/v1/search",
            json={"collections": ["usgs-ned"], "bbox": [-105.0, 39.0, -104.0, 40.0], "limit": 5},
        )
        assert r.status_code == 200
        assert ex.searches[-1] == {
            "limit": 5,
            "collections": ["usgs-ned"],
            "bbox": [-105.0, 39.0, -104.0, 40.0],
        }
        body = r.json()
        assert body["features"] == [{"id": "ds-1"}]
        assert _link(body, "self")["href"].endswith("/stac/v1/search")
        assert _link(body, "root")["href"].endswith("/stac/v1")


def test_post_search_without_client_returns_empty_feature_collection():
    r = client_get("/stac/v1/search")
    assert r.status_code == 200
    body = r.json()
    assert body["type"] == "FeatureCollection"
    assert body["features"] == []


def test_get_search_forwards_query_params():
    result = {"type": "FeatureCollection", "features": []}
    with client_with(search_result=result) as (c, ex):
        r = c.get(
            "/stac/v1/search",
            params={
                "collections": ["usgs-ned"],
                "ids": ["ds-1", "ds-2"],
                "bbox": "-105,39,-104,40",
                "datetime": "2026-12-01T00:00:00Z/2026-12-10T00:00:00Z",
                "limit": 7,
            },
        )
        assert r.status_code == 200
        assert ex.searches[-1] == {
            "limit": 7,
            "collections": ["usgs-ned"],
            "ids": ["ds-1", "ds-2"],
            "bbox": [-105.0, 39.0, -104.0, 40.0],
            "datetime": "2026-12-01T00:00:00Z/2026-12-10T00:00:00Z",
        }
        assert _link(r.json(), "self")["href"].endswith("/stac/v1/search")


def test_get_search_defaults_limit_only():
    with client_with(search_result={"type": "FeatureCollection", "features": []}) as (c, ex):
        c.get("/stac/v1/search")
        assert ex.searches[-1] == {"limit": 10}


@pytest.mark.parametrize("bbox", ["a,b,c,d", "1,2,3", "1,2,3,4,5,6,7"])
def test_get_search_rejects_invalid_bbox(bbox):
    r = client_get(f"/stac/v1/search?bbox={bbox}")
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "VALIDATION_ERROR"
