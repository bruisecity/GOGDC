"""源注册表测试（W8 P1-3）：配置化增删源 / 调优先级不改代码 + 加载期校验。

关键验收：新增一个同族数据源只写 YAML（不写任何 Python 类），注册表即可构造
出可用的适配器；优先级只改配置就改变调度顺序。
"""
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from app.models import DataSource
from app.services.dispatch_service import due_tasks
from app.services.sources import ACTIVE_SOURCES, ADAPTERS, REGISTRY, build_adapter
from app.services.sources.protocols import ApiProtocol, ODataProtocol, QueryStringProtocol
from app.services.sources.registry import (
    CONFIG_ENV,
    DEFAULT_CONFIG_PATH,
    RegistryConfigError,
    SourceRegistry,
    load_registry,
)
from app.services.usgs import HarvestError

from tests.test_dispatch_service import _seed_sources, _task

NOW = datetime(2026, 12, 28, 9, 5)


class FakeTransport:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def request(self, method, url, params, headers=None):
        self.calls.append({"method": method, "url": url, "params": dict(params), "headers": dict(headers or {})})
        return 200, self.payload


NEW_SOURCE_YAML = {
    "version": 1,
    "sources": {
        "worldpop": {
            "name": "WorldPop 人口栅格",
            "protocol": "odata",
            "enabled": True,
            "priority": 5,
            "base_url": "https://example.org",
            "endpoint": "/odata/v1/Products",
            "auth": {"type": "bearer", "token_env": "WORLDPOP_TOKEN"},
            "options": {
                "collection": "POP",
                "filter": "Collection/Name eq '{collection}'",
                "page_size_cap": 50,
            },
            "mapping": {
                "items": "value",
                "fields": {
                    "id": {"path": "Id", "required": True},
                    "title": {"path": "Name", "required": True},
                    "url": {
                        "transform": "url_template",
                        "args": {"template": "https://example.org/odata/v1/Products({id})/$value"},
                    },
                },
                "extra": {"collection": {"path": "Collection.Name"}},
            },
        }
    },
}


def _write_config(tmp_path: Path, document: dict) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return path


def _payload(rows):
    return {"value": rows}


# ---------- 默认注册表 ----------


def test_default_registry_active_sources_and_priority():
    assert ACTIVE_SOURCES == ("usgs", "gbif", "esa")   # 30 > 20 > 10
    assert REGISTRY.priority("usgs") == 30
    assert REGISTRY.priority("gbif") == 20
    assert REGISTRY.priority("esa") == 10
    assert REGISTRY.priority("unknown") == 0
    assert DEFAULT_CONFIG_PATH.name == "sources.yaml"
    assert DEFAULT_CONFIG_PATH.exists()


def test_default_registry_declares_three_families():
    families = {code: ADAPTERS[code].family for code in ACTIVE_SOURCES}
    assert families == {"usgs": "api", "gbif": "querystring", "esa": "odata"}
    protocols = {code: REGISTRY.get(code).protocol for code in ACTIVE_SOURCES}
    assert protocols == {"usgs": "api", "gbif": "querystring", "esa": "odata"}


def test_default_registry_auth_declarations_are_credential_free():
    """凭证不落配置：三个源声明的都是 source=none，或只写环境变量名。"""
    for code in ACTIVE_SOURCES:
        auth = REGISTRY.get(code).auth or {}
        assert auth.get("type", "none") in ("none", "bearer", "api_key")
        if auth.get("type") in ("bearer", "api_key"):
            assert auth.get("token_env"), code


def test_build_unknown_source_is_metadata_failure():
    with pytest.raises(HarvestError) as exc:
        build_adapter("not-registered", FakeTransport({}))
    assert exc.value.failure_class == "元数据校验"
    assert exc.value.retryable is False
    assert "not-registered" in exc.value.message


# ---------- 配置化新增源（不改代码） ----------


def test_new_source_onboards_with_yaml_only(tmp_path, monkeypatch):
    path = _write_config(tmp_path, NEW_SOURCE_YAML)
    monkeypatch.setenv("WORLDPOP_TOKEN", "wp-token")
    registry = load_registry(path)

    assert registry.active_codes() == ("worldpop",)
    entry = registry.get("worldpop")
    assert entry.protocol == "odata"
    assert entry.adapter_ref is None            # 没有写任何 Python 适配器类
    assert registry.adapters()["worldpop"].family == "odata"

    transport = FakeTransport(
        _payload([{"Id": "wp-1", "Name": "POP_2026", "Collection": {"Name": "POP"}}])
    )
    adapter = registry.build("worldpop", transport)
    items = adapter.fetch_items(max_items=1)

    assert isinstance(adapter, ODataProtocol)
    assert items[0].id == "wp-1"
    assert items[0].url == "https://example.org/odata/v1/Products(wp-1)/$value"
    assert items[0].extra["collection"] == "POP"
    # 认证执行：凭证来自环境变量名，请求头按 bearer 插件注入
    assert transport.calls[0]["headers"] == {"Authorization": "Bearer wp-token"}
    assert transport.calls[0]["params"]["$filter"] == "Collection/Name eq 'POP'"


def test_priority_from_config_drives_entry_order(tmp_path):
    document = {
        "version": 1,
        "sources": {
            "alpha": {
                "name": "A",
                "protocol": "api",
                "priority": 1,
                "base_url": "https://a.example.org",
                "endpoint": "/x",
                "mapping": {"items": "rows", "fields": {"id": {"path": "id", "required": True}}},
            },
            "beta": {
                "name": "B",
                "protocol": "api",
                "priority": 9,
                "base_url": "https://b.example.org",
                "endpoint": "/x",
                "mapping": {"items": "rows", "fields": {"id": {"path": "id", "required": True}}},
            },
        },
    }
    registry = load_registry(_write_config(tmp_path, document))
    assert registry.active_codes() == ("beta", "alpha")

    # 只改配置里的 priority，调度顺序随之改变（无需改代码）
    document["sources"]["alpha"]["priority"] = 99
    registry2 = load_registry(_write_config(tmp_path, document))
    assert registry2.active_codes() == ("alpha", "beta")


def test_disabled_source_is_not_active(tmp_path):
    document = {
        "version": 1,
        "sources": {
            "on": {
                "name": "在役",
                "protocol": "api",
                "enabled": True,
                "base_url": "https://a.example.org",
                "endpoint": "/x",
                "mapping": {"items": "rows", "fields": {"id": {"path": "id", "required": True}}},
            },
            "off": {
                "name": "停用",
                "protocol": "api",
                "enabled": False,
                "base_url": "https://b.example.org",
                "endpoint": "/x",
                "mapping": {"items": "rows", "fields": {"id": {"path": "id", "required": True}}},
            },
        },
    }
    registry = load_registry(_write_config(tmp_path, document))
    assert registry.active_codes() == ("on",)
    # 停用源仍可显式构造（手工补采/回放场景），但不进调度
    adapter = registry.build("off", FakeTransport({"rows": [{"id": "1"}]}))
    assert adapter.fetch_items(max_items=1)[0].id == "1"


def test_env_override_is_honoured(tmp_path, monkeypatch):
    path = _write_config(tmp_path, NEW_SOURCE_YAML)
    monkeypatch.setenv(CONFIG_ENV, str(path))
    registry = load_registry()
    assert registry.active_codes() == ("worldpop",)
    assert registry.path == path


def test_due_tasks_follows_registry_priority(db_session):
    """调度顺序按注册表优先级：即使任务创建顺序相反，usgs 也先被取走。"""
    sources = _seed_sources(db_session)
    last_run = NOW - timedelta(hours=1)
    esa_task = _task(db_session, sources["esa"], last_run=last_run)
    gbif_task = _task(db_session, sources["gbif"], last_run=last_run)
    usgs_task = _task(db_session, sources["usgs"], last_run=last_run)

    due = due_tasks(db_session, now=NOW)
    order = [t.id for t in due]
    assert order == [usgs_task.id, gbif_task.id, esa_task.id]


# ---------- 加载期校验（fail fast） ----------


def _minimal(**overrides):
    entry = {
        "name": "测试源",
        "protocol": "api",
        "base_url": "https://a.example.org",
        "endpoint": "/x",
        "mapping": {"items": "rows", "fields": {"id": {"path": "id", "required": True}}},
    }
    entry.update(overrides)
    return {"version": 1, "sources": {"demo": entry}}


@pytest.mark.parametrize(
    "document, keyword",
    [
        (_minimal(protocol="graphql"), "protocol"),
        (_minimal(nmaee="拼错的键"), "未知键"),
        ({**_minimal(), "sources": {"demo": {"name": "缺映射", "protocol": "api",
                                            "base_url": "https://a.example.org", "endpoint": "/x"}}}, "mapping"),
        (_minimal(endpoint=""), "endpoint"),
        (_minimal(mapping={"items": "rows", "fields": {"id": {"path": "id", "transform": "不存在"}}}), "transform"),
        (_minimal(mapping={"items": "rows", "fields": {"title": {"path": "t"}}}), "id"),
        (_minimal(auth={"type": "oauth2"}), "auth"),
        (_minimal(auth={"type": "bearer"}), "token_env"),
        (_minimal(auth={"type": "none", "token": "明文凭证"}), "未知键"),
        (_minimal(adapter="no-colon-ref"), "adapter"),
        (_minimal(adapter="app.nope:Missing"), "无法导入"),
        ({}, "sources"),
        ({"sources": {}}, "为空"),
        ({"version": 1, "sources": {"BadCode": _minimal()["sources"]["demo"]}}, "编码不合法"),
    ],
)
def test_invalid_config_fails_fast(tmp_path, document, keyword):
    path = _write_config(tmp_path, document)
    with pytest.raises(RegistryConfigError) as exc:
        load_registry(path)
    assert keyword in str(exc.value)


def test_missing_config_file_reports_path(tmp_path):
    with pytest.raises(RegistryConfigError) as exc:
        load_registry(tmp_path / "absent.yaml")
    assert "不存在" in str(exc.value)


def test_adapter_ref_resolution(tmp_path):
    document = _minimal(protocol="odata", adapter="app.services.sources.esa:ESAAdapter")
    registry = load_registry(_write_config(tmp_path, document))
    cls = registry.adapters()["demo"]
    assert cls.__name__ == "ESAAdapter"
    adapter = registry.build("demo", FakeTransport(_payload([])))
    assert isinstance(adapter, ODataProtocol)
