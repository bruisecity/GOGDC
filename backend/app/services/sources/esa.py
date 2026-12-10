"""ESA 采集适配器（OData 系，P0-1 试点）：适配器只留协议钩子。

迁移口径（P0-1b）：
- 原先手写的响应解析（Id/Name/ContentLength/GeoFootprint 外接矩形/BLAKE3
  校验和/产品平台归一）全部迁入 `config/sources.yaml` 的声明式映射；
- 本类只保留「本源特有的请求形参」——集合过滤与排序已在注册表 options 里，
  代码层面不再有字段分支；失败分类、翻页、认证注入由 `ODataProtocol` 基类负责；
- `_bbox_from_geo_footprint` / `_product_format` 保留为薄封装，避免 W6 既有
  引用与测试失效（内部改走 transform 注册表）。

契约核实自公开 API（2026-11 实测）：
GET /odata/v1/Products?$filter=Collection/Name eq 'SENTINEL-2'
    &$top=N&$orderby=ContentDate/Start desc
→ {"value": [{Id, Name, S3Path, ContentLength, ContentDate, Online,
              GeoFootprint, Checksum:[{Value,Algorithm}], ...}]}
"""
from __future__ import annotations

from .mapping import bbox_from_polygon as _bbox_transform
from .mapping import sentinel_platform as _platform_transform
from .mapping import TransformContext
from .protocols import ODataProtocol


class ESAAdapter(ODataProtocol):
    code = "esa"

    def __init__(self, transport, *, spec, base_url=None, auth=None, **overrides):
        top_cap = overrides.pop("top_cap", None)
        super().__init__(
            transport, spec=spec, base_url=base_url, auth=auth, **overrides
        )
        if top_cap is not None:
            self.options["page_size_cap"] = top_cap


def _bbox_from_geo_footprint(fp) -> list | None:
    """GeoFootprint(GeoJSON Polygon) → WGS84 外接矩形（薄封装，语义同 W6）。"""
    return _bbox_transform(fp, _standalone_context("bbox"))


def _product_format(name: str) -> str:
    """产品名 → 平台标识（SENTINEL-1/2/3，未命中 SAFE）。"""
    return _platform_transform(
        name, _standalone_context("format", entry={"Name": name}, path="Name")
    )


def _standalone_context(
    field_name: str, *, entry: dict | None = None, path: str = ""
) -> TransformContext:
    """给薄封装函数构造最小上下文（不参与真实映射流程）。"""
    return TransformContext(
        source="esa",
        locator="（独立调用）",
        field_name=field_name,
        path=path,
        entry=entry or {},
        values={},
        index=0,
    )
