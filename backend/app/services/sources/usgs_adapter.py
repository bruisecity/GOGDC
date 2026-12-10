"""USGS 适配器（Api 系特例）：参数集自定义，其余交给协议基类。

P0-2 口径：USGS 的 `datasets` / `outputFormat` / `max` 形参是源站自定义的，
不像 QueryString / OData 那样有通用参数族，因此归 `ApiProtocol` 特例：
- 请求形参与上限来自注册表 `options`（本类不再写死）；
- 失败分类 / 认证注入 / 映射解析在基类；
- W2 的 `USGSTNMClient` 保持原样（既有调用路径与测试继续有效），本适配器
  与它输出同一 HarvestItem 契约（见 tests/test_sources_adapters.py 的对齐用例）。
"""
from __future__ import annotations

from .protocols import ApiProtocol


class USGSAdapter(ApiProtocol):
    code = "usgs"
