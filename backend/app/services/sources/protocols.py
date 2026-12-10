"""协议族抽象（P0-2）：把「怎么发请求 / 怎么翻页 / 怎么分类失败」收敛到基类。

三族口径（来自 EODAG 优化方案 P0-2）：
- **QueryString 系**（GBIF）：分页/过滤都走查询字符串，`limit` + `offset`，
  翻页终止条件由响应里的 `endOfRecords` 一类布尔量声明；
- **OData 系**（ESA）：`$top` / `$filter` / `$orderby` 参数族，翻页由
  `@odata.nextLink` 绝对链接声明；
- **Api 系**（USGS 视为特例）：参数集由源站自定义（`max` / `outputFormat`），
  一次性返回，不做链接翻页。

职责切分：
- 基类 `ProtocolAdapter.fetch_items` 只做「取页 → 映射 → 判断是否继续」，
  单页/多页、请求头注入、HTTP 失败分类、网络异常归类全在基类；
- 子类只实现 `build_params`（请求形参）与 `next_page`（翻页判定）两个钩子；
- 响应体解析一律交给 `MappingSpec`（P0-1），协议层不写字段分支。

传输层解耦：构造注入 `request(method, url, params[, headers])`。测试假传输只
接受三个参数时，基类用签名探测降级为三参调用（带认证头时则明确报错，不静默
丢凭证）。
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Optional

from ..usgs import HarvestError, HarvestItem, classify_http_status
from .auth import AuthPlugin, build_auth
from .mapping import MappingSpec, resolve_path

FAMILIES: dict[str, type] = {}


def protocol_family(name: str):
    def _register(cls):
        cls.family = name
        FAMILIES[name] = cls
        return cls

    return _register


def _int_option(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _accepts_headers(transport: Any) -> bool:
    try:
        signature = inspect.signature(transport.request)
    except (TypeError, ValueError):  # pragma: no cover —— 内置/扩展对象无签名
        return False
    return "headers" in signature.parameters


class ProtocolAdapter:
    """协议族基类：单页/多页拉取 + 失败分类 + 认证头注入。"""

    family = "api"
    code = ""

    def __init__(
        self,
        transport: Any,
        *,
        spec: Any,
        base_url: Optional[str] = None,
        auth: Optional[AuthPlugin] = None,
        **overrides: Any,
    ) -> None:
        self.spec = spec
        self.code = spec.code
        self._transport = transport
        self._base_url = str(base_url or spec.base_url or "").rstrip("/")
        endpoint = str(spec.endpoint or "")
        self._endpoint = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        self.mapping: MappingSpec = spec.mapping
        self.auth: AuthPlugin = auth if auth is not None else build_auth(spec.auth)
        self.options: dict = {
            **dict(spec.options or {}),
            **{k: v for k, v in overrides.items() if v is not None},
        }
        self._accepts_headers = _accepts_headers(transport)

    @property
    def label(self) -> str:
        return str(self.spec.name or self.code)

    @property
    def url(self) -> str:
        return f"{self._base_url}{self._endpoint}"

    # ---- 子类钩子 ----

    def build_params(self, page_size: int) -> dict:  # pragma: no cover - 抽象
        raise NotImplementedError

    def next_page(
        self, url: str, params: dict, payload: Any, page_size: int
    ) -> Optional[tuple[str, dict]]:
        """返回下一页的 (url, params)；None 表示不翻页。"""
        return None

    def extra_consts(self) -> dict:
        extra = self.options.get("extra_consts")
        return dict(extra) if isinstance(extra, dict) else {}

    # ---- 基类流程 ----

    def fetch_items(self, max_items: int = 10) -> list[HarvestItem]:
        cap = max(1, _int_option(self.options.get("page_size_cap"), 100))
        page_size = max(1, min(int(max_items), cap))
        max_pages = max(1, _int_option(self.options.get("max_pages"), 1))

        items: list[HarvestItem] = []
        pages = 0
        url = self.url
        params = self.build_params(page_size)
        while True:
            status, payload = self._request(url, params)
            failure = classify_http_status(status)
            if failure is not None:
                raise HarvestError(
                    failure.failure_class,
                    f"{self.label}: {failure.message}",
                    retryable=failure.retryable,
                )
            items.extend(self.mapping.apply(payload, extra_consts=self.extra_consts()))
            pages += 1
            if len(items) >= max_items or pages >= max_pages:
                break
            nxt = self.next_page(url, params, payload, page_size)
            if nxt is None:
                break
            url, params = nxt
        return items[:max_items]

    def _request(self, url: str, params: dict) -> tuple[int, Any]:
        headers = self.auth.headers()
        params = {**self.auth.params(), **params}
        try:
            if self._accepts_headers:
                return self._transport.request("GET", url, params, headers=headers)
            if headers:
                raise HarvestError(
                    "凭证失效",
                    f"{self.label}: 传输层不支持请求头注入，认证插件 {self.auth.name} 无法生效",
                    retryable=False,
                )
            return self._transport.request("GET", url, params)
        except HarvestError:
            raise
        except Exception as exc:
            raise HarvestError(
                "连接超时",
                f"{self.label} 请求失败: {type(exc).__name__}: {exc}",
                retryable=True,
            ) from exc


@protocol_family("querystring")
class QueryStringProtocol(ProtocolAdapter):
    """查询字符串协议（GBIF）：`limit` 分页 + `offset` 翻页。"""

    family = "querystring"

    def build_params(self, page_size: int) -> dict:
        params = dict(self.options.get("params") or {})
        param = str(self.options.get("page_size_param") or "limit")
        params[param] = page_size
        return params

    def next_page(self, url, params, payload, page_size):
        pagination = self.options.get("pagination") or {}
        if not isinstance(pagination, dict) or not pagination:
            return None
        done_path = pagination.get("done_path")
        if done_path:
            found, done = resolve_path(payload, str(done_path))
            if found and done == pagination.get("done_value", True):
                return None
        offset_param = pagination.get("offset_param")
        if not offset_param:
            return None
        offset = _int_option(params.get(str(offset_param)), 0)
        return url, {**params, str(offset_param): offset + page_size}


@protocol_family("odata")
class ODataProtocol(ProtocolAdapter):
    """OData v4 协议（ESA）：`$top/$filter/$orderby` + `@odata.nextLink` 翻页。"""

    family = "odata"

    def build_params(self, page_size: int) -> dict:
        params: dict = {"$top": page_size}
        orderby = self.options.get("orderby")
        if orderby:
            params["$orderby"] = str(orderby)
        filter_template = self.options.get("filter")
        if filter_template:
            try:
                params["$filter"] = str(filter_template).format(**self.options)
            except KeyError as exc:
                raise HarvestError(
                    "元数据校验",
                    f"{self.label} 配置错误: $filter 模板缺少参数 {exc}",
                    retryable=False,
                ) from exc
        return params

    def extra_consts(self) -> dict:
        extra = super().extra_consts()
        collection = self.options.get("collection")
        if collection:
            extra.setdefault("collection", collection)
        return extra

    def next_page(self, url, params, payload, page_size):
        # 键名自带点号（OData 注解键），用带引号的键语法逐字取，不能按层级拆
        found, link = resolve_path(payload, "['@odata.nextLink']")
        if found and isinstance(link, str) and link:
            return link, {}
        return None


@protocol_family("api")
class ApiProtocol(ProtocolAdapter):
    """自定义 API 协议（USGS 视为特例）：静态参数 + 单页拉取。"""

    family = "api"

    def build_params(self, page_size: int) -> dict:
        params = dict(self.options.get("params") or {})
        param = self.options.get("page_size_param")
        if param:
            params[str(param)] = page_size
        return params
