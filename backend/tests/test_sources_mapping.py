"""P0-1 映射引擎测试：路径解析、必填校验、派生 transform、确定性报错。

验收口径（对齐 W8 排期 M8.1）：
- 声明式映射能覆盖 ESA 的复杂字段（外接矩形 / BLAKE3 / 平台归一）；
- 映射报错必须能定位到「条目 + 字段名 + 路径」。
"""
import pytest

from app.services.sources import REGISTRY
from app.services.sources.mapping import MappingError, MappingSpec, resolve_path

from tests.test_sources_adapters import ESA_PAYLOAD


def test_resolve_path_jsonpath_subset():
    data = {"a": {"b": [{"c": 1}, {"c": 2}]}}
    assert resolve_path(data, "a.b[1].c") == (True, 2)
    assert resolve_path(data, "a.b[-1].c") == (True, 2)
    assert resolve_path(data, "a.missing") == (False, None)
    assert resolve_path(data, "a.b[7].c") == (False, None)
    assert resolve_path(data, "a.b.c") == (False, None)


def test_required_field_error_names_locator_field_and_path():
    spec = MappingSpec.from_dict(
        "demo",
        {"items": "rows", "fields": {"id": {"path": "Id", "required": True}}},
    )
    with pytest.raises(MappingError) as ei:
        spec.apply({"rows": [{"Name": "x"}, {"Id": "p1"}]})
    err = ei.value
    assert err.failure_class == "元数据校验"
    assert err.retryable is False
    assert err.field_name == "id"
    assert err.path == "Id"
    assert err.locator == "rows[0]"
    message = str(err)
    assert "字段 id" in message and "rows[0]" in message and "'Id'" in message


def test_multiple_candidate_paths_and_defaults():
    spec = MappingSpec.from_dict(
        "demo",
        {
            "items": "rows",
            "fields": {
                "id": {"path": "id", "required": True},
                "title": {"path": "name|title", "default": ""},
            },
        },
    )
    items = spec.apply({"rows": [{"id": 1, "name": "a"}, {"id": 2, "title": "b"}, {"id": 3}]})
    assert [i.title for i in items] == ["a", "b", ""]


def test_url_template_and_const():
    spec = MappingSpec.from_dict(
        "demo",
        {
            "items": "rows",
            "fields": {
                "id": {"path": "Id", "required": True},
                "url": {
                    "transform": "url_template",
                    "args": {"template": "https://example.org/{id}/data"},
                },
                "format": {"const": "JSON"},
            },
        },
    )
    item = spec.apply({"rows": [{"Id": "abc"}]})[0]
    assert item.url == "https://example.org/abc/data"
    assert item.format == "JSON"


def test_bbox_from_lonlat_out_of_range_is_metadata_failure():
    spec = MappingSpec.from_dict(
        "demo",
        {
            "items": "rows",
            "fields": {
                "id": {"path": "key", "required": True},
                "url": {"path": "url", "required": True},
                "bbox": {
                    "transform": "bbox_from_lonlat",
                    "args": {"lon_path": "lon", "lat_path": "lat", "delta": 0.0001},
                },
            },
        },
    )
    with pytest.raises(MappingError) as ei:
        spec.apply({"rows": [{"key": 1, "url": "u", "lat": 91, "lon": 0}]})
    assert ei.value.field_name == "bbox"
    assert "坐标越界" in str(ei.value)


def test_unknown_transform_is_config_error():
    with pytest.raises(ValueError) as ei:
        MappingSpec.from_dict(
            "demo",
            {"items": "rows", "fields": {"id": {"path": "id", "transform": "nope"}}},
        )
    assert "未注册 transform" in str(ei.value)


def test_unknown_field_key_is_config_error():
    with pytest.raises(ValueError) as ei:
        MappingSpec.from_dict(
            "demo",
            {"items": "rows", "fields": {"id": {"path": "id", "required": True, "typo": 1}}},
        )
    assert "未知键" in str(ei.value)


def test_items_not_array_reports_path():
    spec = MappingSpec.from_dict(
        "demo", {"items": "value", "fields": {"id": {"path": "Id", "required": True}}}
    )
    with pytest.raises(MappingError) as ei:
        spec.apply({"value": {"Id": "x"}})
    assert ei.value.field_name == "items"
    assert ei.value.path == "value"
    assert "不是数组" in str(ei.value)


def test_esa_mapping_error_locates_field_and_path():
    """ESA 试点：缺 Id 时错误信息要能定位到 value[0] 与字段 id。"""
    entry = REGISTRY.get("esa")
    payload = {"value": [{"Name": "S2B_MSIL2A_x.SAFE"}]}
    with pytest.raises(MappingError) as ei:
        entry.mapping.apply(payload, extra_consts={"collection": "SENTINEL-2"})
    message = str(ei.value)
    assert "value[0]" in message
    assert "字段 id" in message
    assert "'Id'" in message


def test_esa_mapping_covers_checksum_bbox_and_platform():
    entry = REGISTRY.get("esa")
    items = entry.mapping.apply(ESA_PAYLOAD, extra_consts={"collection": "SENTINEL-2"})
    assert len(items) == 1
    item = items[0]
    assert item.id == "11111111-2222-3333-4444-555555555555"
    assert item.format == "SENTINEL-2"
    assert item.size_bytes == 812345678
    assert item.bbox == [10.1, 59.1, 11.4, 60.3]
    assert item.extra["checksum_blake3"] == "deadbeef"
    assert item.extra["collection"] == "SENTINEL-2"
    assert item.extra["online"] is True


def test_esa_mapping_optional_fields_missing_do_not_break():
    entry = REGISTRY.get("esa")
    payload = {"value": [{"Id": "x", "Name": "S2A_x.SAFE"}]}
    item = entry.mapping.apply(payload)[0]
    assert item.bbox is None
    assert item.size_bytes is None
    assert item.extra["s3_path"] is None
    assert item.extra["checksum_blake3"] is None


def test_resolve_path_supports_quoted_keys():
    """键名自带点号时用 ['...'] 取，点号不再被当层级分隔（OData 注解键）。"""
    payload = {"@odata.nextLink": "https://example.org/next", "a.b": 1}
    assert resolve_path(payload, "['@odata.nextLink']") == (True, "https://example.org/next")
    assert resolve_path(payload, '["a.b"]') == (True, 1)
    # 不加引号时按层级解释，命中不到即未命中（不吞掉拼错的路径）
    assert resolve_path(payload, "@odata.nextLink") == (False, None)

