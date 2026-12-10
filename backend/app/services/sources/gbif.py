"""GBIF 采集适配器（QueryString 系）：只保留请求形参与协议钩子。

W6 起响应解析原本手写在适配器里；P0-1/P0-2 迁移后：
- 请求形参：`limit` + `hasCoordinate` + 可选 `taxonKey`（本类钩子）；
- 翻页 / 失败分类 / 认证注入：`QueryStringProtocol` 基类；
- 响应解析：`config/sources.yaml` 的 `mapping`（声明式，报错含字段与路径）。

契约核实自公开 API（2026-11 实测）：
GET /v1/occurrence/search?limit=N&hasCoordinate=true[&taxonKey=..]
→ {"count": int, "endOfRecords": bool, "results": [...]}
"""
from __future__ import annotations

from .protocols import QueryStringProtocol


class GBIFAdapter(QueryStringProtocol):
    code = "gbif"

    def __init__(self, transport, *, spec, base_url=None, auth=None, **overrides):
        limit_cap = overrides.pop("limit_cap", None)
        super().__init__(
            transport, spec=spec, base_url=base_url, auth=auth, **overrides
        )
        if limit_cap is not None:
            self.options["page_size_cap"] = limit_cap

    def build_params(self, page_size: int) -> dict:
        params = super().build_params(page_size)
        taxon_key = self.options.get("taxon_key")
        if taxon_key is not None:
            params["taxonKey"] = taxon_key
        return params
