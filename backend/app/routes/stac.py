"""STAC API 路由（设计稿 §7.1）：W3 起接入 pgSTAC 真实查询。

P1-5「STAC 生态对齐」把端点对齐到标准 STAC API，目标是 eodag /
eodag-labextension / pystac-client 零开发接入：
- 落地页 `links` 提供 **绝对 URL** 与 `rel=search`（POST + GET，
  `application/geo+json`）——pystac-client 靠这条链接发现检索能力，
  eodag 的 StacSearch 插件又依赖 pystac-client；
- `/collections`、`/collections/{id}`、`/collections/{id}/items`、`/search`
  的响应补齐 `self` / `root` 导航链接，条目集合统一 `type=FeatureCollection`；
- 新增 GET `/search`（item-search 的 GET 形态），参数与 POST 同口径。

pgSTAC 自身返回的集合/条目对象已符合 STAC 规范（id/type/stac_version/extent/
assets 齐备），本路由只做「导航链接归一 + 空目录降级」，不改其字段。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from ..config import settings
from ..core.errors import NotFoundError
from ..schema import StacSearchIn
from ..services.catalog import PgstacCatalogClient
from .deps import CatalogClientDep

router = APIRouter(prefix="/stac/v1", tags=["stac"])

CONFORMANCE = [
    # 服务端实际口径：STAC API 1.1.0 能力声明
    "https://api.stacspec.org/v1.1.0/core",
    "https://api.stacspec.org/v1.1.0/collections",
    "https://api.stacspec.org/v1.1.0/item-search",
    "https://api.stacspec.org/v1.1.0-rc1/ogcapi-features",
    # 兼容声明：pystac-client（0.8.6 / 0.9.0，eodag 的底层依赖）的 ITEM_SEARCH 正则
    # 只匹配 `https://api.stacspec.org/v1.0.*`，落地页只写 1.1.0 时
    # Client.search() 直接抛 DoesNotConformTo("ITEM_SEARCH")。
    # 三档能力（core / collections / item-search）在本服务上 1.0.0 与 1.1.0 响应结构
    # 兼容（type/features/links、Collection 字段一致），故双声明。
    "https://api.stacspec.org/v1.0.0/core",
    "https://api.stacspec.org/v1.0.0/collections",
    "https://api.stacspec.org/v1.0.0/item-search",
    "https://api.stacspec.org/v1.0.0/ogcapi-features",
]


def _base(request: Request) -> str:
    """对外基地址：优先 PUBLIC_BASE_URL（门户公网地址），否则按请求推导。"""
    configured = (settings.public_base_url or "").strip().rstrip("/")
    return configured or str(request.base_url).rstrip("/")


def _stac_url(request: Request) -> str:
    return f"{_base(request)}/stac/v1"


def _root_link(request: Request) -> dict:
    return {"rel": "root", "type": "application/json", "href": _stac_url(request)}


def _self_link(href: str) -> dict:
    return {"rel": "self", "type": "application/json", "href": href}


def _ensure_collection(collection: dict, request: Request, collection_id: str) -> dict:
    """集合对象导航链接归一：pgSTAC 已给 links 时只补缺，不覆盖原值。"""
    data = dict(collection)
    data.setdefault("type", "Collection")
    data.setdefault("stac_version", "1.1.0")
    links = [dict(link) for link in (data.get("links") or [])]
    base = f"{_stac_url(request)}/collections/{collection_id}"
    if not any(link.get("rel") == "self" for link in links):
        links.append(_self_link(base))
    if not any(link.get("rel") == "root" for link in links):
        links.append(_root_link(request))
    if not any(link.get("rel") == "items" for link in links):
        links.append(
            {
                "rel": "items",
                "type": "application/geo+json",
                "href": f"{base}/items",
            }
        )
    data["links"] = links
    return data


def _feature_collection(result: dict, request: Request, self_href: str) -> dict:
    """条目集合响应补导航链接；pgSTAC 的 next/prev/numberMatched 原样保留。"""
    data = dict(result)
    data.setdefault("type", "FeatureCollection")
    links = [dict(link) for link in (data.get("links") or [])]
    if not any(link.get("rel") == "self" for link in links):
        links.append(_self_link(self_href))
    if not any(link.get("rel") == "root" for link in links):
        links.append(_root_link(request))
    data["links"] = links
    return data


def _empty_feature_collection(request: Request, self_href: str) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [],
        "links": [_self_link(self_href), _root_link(request)],
        "context": {"returned": 0},
    }


@router.get("")
@router.get("/")
def get_landing(request: Request):
    """STAC 落地页：conformsTo 声明 1.1.0 能力，links 为绝对 URL（匿名可读）。"""
    stac = _stac_url(request)
    base = _base(request)
    return {
        "stac_version": "1.1.0",
        "type": "Catalog",
        "id": "gogdc",
        "title": "Geodata 全球开放地理数据平台",
        "description": "GOGDC STAC 目录",
        "conformsTo": CONFORMANCE,
        "links": [
            _self_link(stac),
            _root_link(request),
            {
                "rel": "data",
                "type": "application/json",
                "href": f"{stac}/collections",
                "title": "数据集列表",
            },
            {
                "rel": "search",
                "type": "application/geo+json",
                "method": "POST",
                "href": f"{stac}/search",
                "title": "条目检索（POST）",
            },
            {
                "rel": "search",
                "type": "application/geo+json",
                "method": "GET",
                "href": f"{stac}/search",
                "title": "条目检索（GET）",
            },
            {
                "rel": "service-desc",
                "type": "application/openapi+json",
                "href": f"{base}/openapi.json",
            },
        ],
    }


@router.get("/collections")
def list_collections(request: Request, client: Optional[PgstacCatalogClient] = CatalogClientDep):
    """集合列表：pgstac.all_collections()；未启用编目时返回空列表（导航链接仍齐）。"""
    stac = _stac_url(request)
    if client is None:
        return {"collections": [], "links": [_self_link(f"{stac}/collections"), _root_link(request)]}
    collections = [
        _ensure_collection(item, request, str(item.get("id") or ""))
        for item in client.list_collections()
        if isinstance(item, dict)
    ]
    return {
        "collections": collections,
        "links": [_self_link(f"{stac}/collections"), _root_link(request)],
    }


@router.get("/collections/{collection_id}")
def get_collection(
    collection_id: str,
    request: Request,
    client: Optional[PgstacCatalogClient] = CatalogClientDep,
):
    """单个集合：pgstac.get_collection；不存在/未启用 → 404 信封。"""
    if client is None:
        raise NotFoundError(f"collection {collection_id} 不存在（编目未启用）")
    collection = client.get_collection(collection_id)
    if collection is None:
        raise NotFoundError(f"collection {collection_id} 不存在")
    return _ensure_collection(collection, request, collection_id)


@router.get("/collections/{collection_id}/items")
def list_items(
    collection_id: str,
    request: Request,
    client: Optional[PgstacCatalogClient] = CatalogClientDep,
    limit: int = Query(default=10, ge=1, le=100),
):
    """集合条目：pgstac.search({collections:[id]})；未启用编目返回空集合。"""
    href = f"{_stac_url(request)}/collections/{collection_id}/items"
    if client is None:
        return _empty_feature_collection(request, href)
    result = client.search({"collections": [collection_id], "limit": limit})
    return _feature_collection(result, request, href)


def _search(request: Request, client, body: dict) -> dict:
    href = f"{_stac_url(request)}/search"
    if client is None:
        return _empty_feature_collection(request, href)
    return _feature_collection(client.search(body), request, href)


@router.post("/search")
def search_items(
    payload: StacSearchIn,
    request: Request,
    client: Optional[PgstacCatalogClient] = CatalogClientDep,
):
    """条目检索（STAC item-search）：collections/ids/bbox/datetime/limit 透传 pgSTAC。"""
    return _search(request, client, payload.to_search_body())


@router.get("/search")
def search_items_get(
    request: Request,
    client: Optional[PgstacCatalogClient] = CatalogClientDep,
    collections: Optional[list[str]] = Query(default=None),
    ids: Optional[list[str]] = Query(default=None),
    bbox: Optional[str] = Query(default=None, description="west,south,east,north"),
    datetime: Optional[str] = Query(default=None, description="RFC3339 区间或单点"),
    limit: int = Query(default=10, ge=1, le=100),
):
    """GET 形态的 item-search（STAC API 要求；eodag/部分客户端会用 GET）。"""
    body: dict = {"limit": limit}
    if collections:
        body["collections"] = collections
    if ids:
        body["ids"] = ids
    if bbox:
        try:
            values = [float(part) for part in bbox.split(",")]
        except ValueError:
            values = []
        if len(values) not in (4, 6):
            from fastapi.exceptions import RequestValidationError

            raise RequestValidationError(
                [
                    {
                        "loc": ("query", "bbox"),
                        "msg": "bbox 需为 west,south,east,north（4 或 6 个数值）",
                        "type": "value_error",
                    }
                ]
            )
        body["bbox"] = values
    if datetime:
        body["datetime"] = datetime
    return _search(request, client, body)
