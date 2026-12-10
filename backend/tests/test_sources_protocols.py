"""协议族测试（W8 P0-2）：QueryString / OData / Api 三族的请求形参、翻页与失败分类。

口径来自优化方案 P0-2：
- GBIF 归 QueryString 系（limit + offset，endOfRecords 终止）；
- ESA 归 OData 系（$top/$filter/$orderby，@odata.nextLink 翻页）；
- USGS 视作 Api 系特例（自定义参数集，单页返回）。

全部用假 transport 离线跑，不发真实请求。
"""
from types import SimpleNamespace

import pytest

from app.services.sources import ADAPTERS
from app.services.sources.mapping import MappingError, MappingSpec
from app.services.sources.protocols import (
    FAMILIES,
    ApiProtocol,
    ODataProtocol,
    ProtocolAdapter,
    QueryStringProtocol,
)
from app.services.usgs import HarvestError


def _mapping(items="results", *, id_path="key", url_path="link", title_path="name", code="demo"):
    return MappingSpec.from_dict(
        code,
        {
            "items": items,
            "fields": {
                "id": {"path": id_path, "required": True, "transform": "str"},
                "title": {"path": title_path, "default": ""},
                "url": {"path": url_path, "required": True},
            },
        },
    )


def _spec(**kw):
    defaults = dict(
        code="demo",
        name="演示源",
        base_url="https://api.example.org",
        endpoint="/search",
        auth=None,
        options={},
        mapping=_mapping(),
    )
    defaults.update(kw)
    return SimpleNamespace(**defaults)


class SequenceTransport:
    """按顺序返回预置响应，并记录每次请求的 (method, url, params, headers)。"""

    def __init__(self, responses, *, headers_aware=False, exc=None):
        self.responses = list(responses)
        self.headers_aware = headers_aware
        self.exc = exc
        self.calls = []

    def request(self, method, url, params, headers=None):
        self.calls.append({"method": method, "url": url, "params": dict(params), "headers": dict(headers or {})})
        if self.exc is not None:
            raise self.exc
        if not self.responses:
            raise AssertionError("transport 收到的请求数超出预期")
        item = self.responses.pop(0)
        if isinstance(item, tuple):
            return item
        return 200, item

    # 三参调用时把 headers 参数隐藏掉，模拟旧传输层
    __test__ = False


class LegacyTransport:
    """只有三参签名的旧传输层（W2 口径），用于验证凭证不被静默丢弃。"""

    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def request(self, method, url, params):
        self.calls.append((method, url, params))
        return 200, self.payload


def _page(rows, **extra):
    return {"results": rows, **extra}


ROW_A = {"key": "a", "name": "A", "link": "https://example.org/a"}
ROW_B = {"key": "b", "name": "B", "link": "https://example.org/b"}
ROW_C = {"key": "c", "name": "C", "link": "https://example.org/c"}


# ---------- QueryString 系（GBIF） ----------


def test_querystring_pages_by_offset_until_done_flag():
    transport = SequenceTransport(
        [_page([ROW_A, ROW_B], endOfRecords=False), _page([ROW_C], endOfRecords=True)]
    )
    adapter = QueryStringProtocol(
        transport,
        spec=_spec(
            options={
                "params": {"hasCoordinate": "true"},
                "page_size_param": "limit",
                "pagination": {"offset_param": "offset", "done_path": "endOfRecords", "done_value": True},
                "max_pages": 5,
            }
        ),
    )
    items = adapter.fetch_items(max_items=3)

    assert [i.id for i in items] == ["a", "b", "c"]
    assert len(transport.calls) == 2
    first, second = transport.calls
    assert first["params"]["limit"] == 3
    assert first["params"]["hasCoordinate"] == "true"
    assert "offset" not in first["params"]
    assert second["params"]["offset"] == 3          # 偏移按上一页 page_size 前进
    assert second["params"]["limit"] == 3


def test_querystring_stops_when_done_flag_on_first_page():
    transport = SequenceTransport([_page([ROW_A], endOfRecords=True)])
    adapter = QueryStringProtocol(
        transport,
        spec=_spec(
            options={
                "page_size_param": "limit",
                "pagination": {"offset_param": "offset", "done_path": "endOfRecords"},
                "max_pages": 5,
            }
        ),
    )
    assert len(adapter.fetch_items(max_items=3)) == 1
    assert len(transport.calls) == 1


def test_querystring_page_size_respects_cap_and_max_items():
    transport = SequenceTransport([_page([ROW_A, ROW_B])])
    adapter = QueryStringProtocol(
        transport, spec=_spec(options={"page_size_param": "limit", "page_size_cap": 2})
    )
    adapter.fetch_items(max_items=10)
    assert transport.calls[0]["params"]["limit"] == 2


def test_querystring_without_pagination_is_single_page():
    transport = SequenceTransport([_page([ROW_A])])
    adapter = QueryStringProtocol(transport, spec=_spec(options={"page_size_param": "limit"}))
    assert len(adapter.fetch_items(max_items=5)) == 1
    assert len(transport.calls) == 1


# ---------- OData 系（ESA） ----------


def _odata_value(rows, next_link=None):
    payload = {"value": rows}
    if next_link:
        payload["@odata.nextLink"] = next_link
    return payload


def test_odata_build_params_uses_dollar_family():
    transport = SequenceTransport([_odata_value([ROW_A])])
    adapter = ODataProtocol(
        transport,
        spec=_spec(
            endpoint="/odata/v1/Products",
            mapping=_mapping(items="value"),
            options={
                "collection": "SENTINEL-2",
                "orderby": "ContentDate/Start desc",
                "filter": "Collection/Name eq '{collection}'",
                "page_size_cap": 100,
            },
        ),
    )
    adapter.fetch_items(max_items=1)
    params = transport.calls[0]["params"]
    assert params["$top"] == 1
    assert params["$orderby"] == "ContentDate/Start desc"
    assert params["$filter"] == "Collection/Name eq 'SENTINEL-2'"


def test_odata_follows_next_link_across_pages():
    next_link = "https://catalogue.example.org/odata/v1/Products?$skip=1&$top=1"
    transport = SequenceTransport(
        [_odata_value([ROW_A], next_link), _odata_value([ROW_B])]
    )
    adapter = ODataProtocol(
        transport,
        spec=_spec(
            endpoint="/odata/v1/Products",
            mapping=_mapping(items="value"),
            options={"page_size_cap": 100, "max_pages": 5},
        ),
    )
    items = adapter.fetch_items(max_items=2)

    assert [i.id for i in items] == ["a", "b"]
    assert transport.calls[1]["url"] == next_link   # nextLink 原样使用
    assert transport.calls[1]["params"] == {}       # 形参已在链接里


def test_odata_stops_without_next_link():
    transport = SequenceTransport([_odata_value([ROW_A])])
    adapter = ODataProtocol(
        transport, spec=_spec(mapping=_mapping(items="value"), options={"max_pages": 5})
    )
    adapter.fetch_items(max_items=5)
    assert len(transport.calls) == 1


def test_odata_filter_template_missing_param_is_config_error():
    adapter = ODataProtocol(
        SequenceTransport([]),
        spec=_spec(mapping=_mapping(items="value"), options={"filter": "Collection/Name eq '{missing}'"}),
    )
    with pytest.raises(HarvestError) as exc:
        adapter.build_params(10)
    assert exc.value.failure_class == "元数据校验"
    assert exc.value.retryable is False
    assert "missing" in exc.value.message


# ---------- Api 系（USGS 特例） ----------


def test_api_family_static_params_and_single_page():
    transport = SequenceTransport([{"products": [ROW_A]}])
    adapter = ApiProtocol(
        transport,
        spec=_spec(
            code="usgs",
            endpoint="/tnmaccess/api/products",
            options={
                "params": {"datasets": "NED", "outputFormat": "JSON"},
                "page_size_param": "max",
                "page_size_cap": 500,
            },
            mapping=_mapping(items="products"),
        ),
    )
    items = adapter.fetch_items(max_items=7)

    assert [i.id for i in items] == ["a"]
    params = transport.calls[0]["params"]
    assert params["datasets"] == "NED"
    assert params["outputFormat"] == "JSON"
    assert params["max"] == 7
    assert len(transport.calls) == 1                 # 单页返回，无翻页


def test_api_family_registered_adapters_families():
    """三源归族口径（P0-2）：GBIF→querystring、ESA→odata、USGS→api。"""
    assert set(FAMILIES) == {"querystring", "odata", "api"}
    assert ADAPTERS["gbif"].family == "querystring"
    assert ADAPTERS["esa"].family == "odata"
    assert ADAPTERS["usgs"].family == "api"
    assert issubclass(ADAPTERS["gbif"], QueryStringProtocol)
    assert issubclass(ADAPTERS["esa"], ODataProtocol)
    assert issubclass(ADAPTERS["usgs"], ApiProtocol)


# ---------- 认证头注入 ----------


def test_headers_injected_when_transport_supports_them(monkeypatch):
    monkeypatch.setenv("DEMO_TOKEN", "s3cr3t")
    transport = SequenceTransport([_page([ROW_A])], headers_aware=True)
    adapter = QueryStringProtocol(
        transport,
        spec=_spec(auth={"type": "bearer", "token_env": "DEMO_TOKEN"}, options={"page_size_param": "limit"}),
    )
    adapter.fetch_items(max_items=1)
    assert transport.calls[0]["headers"] == {"Authorization": "Bearer s3cr3t"}


def test_legacy_transport_with_credentials_fails_loudly(monkeypatch):
    """传输层不支持请求头时，带凭证的源必须报「凭证失效」，不能静默不带凭证。"""
    monkeypatch.setenv("DEMO_TOKEN", "s3cr3t")
    transport = LegacyTransport(_page([ROW_A]))
    adapter = QueryStringProtocol(
        transport,
        spec=_spec(auth={"type": "bearer", "token_env": "DEMO_TOKEN"}, options={"page_size_param": "limit"}),
    )
    with pytest.raises(HarvestError) as exc:
        adapter.fetch_items(max_items=1)
    assert exc.value.failure_class == "凭证失效"
    assert exc.value.retryable is False
    assert transport.calls == []          # 没带凭证就不发请求


def test_legacy_transport_without_auth_still_works():
    transport = LegacyTransport(_page([ROW_A]))
    adapter = QueryStringProtocol(transport, spec=_spec(options={"page_size_param": "limit"}))
    assert [i.id for i in adapter.fetch_items(max_items=1)] == ["a"]


# ---------- HTTP 失败分类 ----------


@pytest.mark.parametrize(
    "status, failure_class, retryable",
    [
        (401, "凭证失效", False),
        (403, "凭证失效", False),
        (429, "源站限流", True),
        (503, "源站限流", True),
        (500, "连接超时", True),
        (418, "元数据校验", False),
    ],
)
def test_http_status_classification(status, failure_class, retryable):
    adapter = ApiProtocol(
        SequenceTransport([(status, {})]),
        spec=_spec(options={"max_pages": 1}),
    )
    with pytest.raises(HarvestError) as exc:
        adapter.fetch_items(max_items=1)
    assert exc.value.failure_class == failure_class
    assert exc.value.retryable is retryable
    assert "演示源" in exc.value.message      # 报错带源标签，便于定位


def test_transport_exception_is_connection_timeout():
    adapter = QueryStringProtocol(
        SequenceTransport([], exc=TimeoutError("timed out")),
        spec=_spec(options={"page_size_param": "limit"}),
    )
    with pytest.raises(HarvestError) as exc:
        adapter.fetch_items(max_items=1)
    assert exc.value.failure_class == "连接超时"
    assert exc.value.retryable is True
    assert "TimeoutError" in exc.value.message


# ---------- 协议层不写字段分支：映射错误直传 ----------


def test_mapping_error_carries_field_name_and_path():
    transport = SequenceTransport([_page([{"name": "缺 id", "link": "https://example.org/x"}])])
    adapter = QueryStringProtocol(transport, spec=_spec(options={"page_size_param": "limit"}))
    with pytest.raises(MappingError) as exc:
        adapter.fetch_items(max_items=1)
    error = exc.value
    assert error.field_name == "id"
    assert error.path == "key"
    assert "results[0]" in error.message
