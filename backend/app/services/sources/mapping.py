"""元数据映射声明化（P0-1）：字段名 ← 路径 的声明式映射与解析引擎。

设计边界（对齐 EODAG 优化方案 P0-1，只取「声明式映射」这一核心机制）：
- 纯数据层：只负责「源站响应体 → HarvestItem」，不碰 HTTP、不碰 DB、不碰重试；
- 一条字段映射是一条声明：目标字段 ← 一个或多个候选路径（`|` 分隔），
  可选 transform（派生计算）、default、required、const；
- **报错确定性**：任何映射失败都带「源 + 条目定位 + 字段名 + 路径」，
  例：`ESA 映射失败：value[1] 字段 id ← 'Id' 无值（候选路径均缺失）`，
  运维看日志即可定位到具体字段与 JSON 路径，不用翻适配器代码；
- 复杂派生（GeoJSON 外接矩形、BLAKE3 校验和挑选、产品平台归一）收敛到
  transform 注册表：声明里只写 transform 名与参数，适配器不写解析分支。

路径语法（JSONPath 子集，够用且可预测）：
- `a.b.c` 逐级取键；
- `a[0].b` / `a[-1]` 取数组下标；
- `['@odata.nextLink']` 带引号的键：键名本身含点号时（OData 注解键）用它，
  否则点号会被当作层级分隔；
- 多候选路径 `downloadURL|downloadUrl|sourceUri` 按声明顺序回退；
- 不做通配、过滤、递归下降——需要时用 transform 显式实现，避免隐式语义。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..usgs import HarvestError, HarvestItem

UNSET = object()

_TOKEN = re.compile(
    r"[^.\[\]]+"                      # 普通键（不含点号与方括号）
    r"|\[(-?\d+)\]"                  # 列表下标 a[0] / a[-1]
    r"|\['([^']*)'\]"                 # 带引号的键 ['@odata.nextLink']
    r'|\["([^"]*)"\]'                 # 双引号同义
)


def resolve_path(data: Any, path: str) -> tuple[bool, Any]:
    """按 JSONPath 子集解析；返回 (是否命中, 值)。任一级缺失即未命中。"""
    if not path:
        return False, None
    current = data
    for token in _TOKEN.finditer(path):
        index = token.group(1)
        if index is None and (token.group(2) is not None or token.group(3) is not None):
            key = token.group(2) if token.group(2) is not None else token.group(3)
            if not isinstance(current, dict) or key not in current:
                return False, None
            current = current[key]
            continue
        key = token.group(0)
        if index is not None:
            idx = int(index)
            if not isinstance(current, (list, tuple)):
                return False, None
            try:
                current = current[idx]
            except IndexError:
                return False, None
            continue
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


class MappingError(HarvestError):
    """映射失败：携带字段名与路径，统一归「元数据校验」（不可重试）。"""

    def __init__(
        self,
        *,
        source: str,
        locator: str,
        field_name: str,
        path: str,
        detail: str,
    ) -> None:
        message = (
            f"{source} 映射失败：{locator} 字段 {field_name} ← {path!r} {detail}"
        )
        super().__init__("元数据校验", message, retryable=False)
        self.source = source
        self.locator = locator
        self.field_name = field_name
        self.path = path
        self.detail = detail


@dataclass
class TransformContext:
    """transform 运行上下文：整条原始记录 + 已解析字段 + 定位信息。"""

    source: str
    locator: str
    field_name: str
    path: str
    entry: dict
    values: dict
    index: int
    args: dict = field(default_factory=dict)

    def error(self, detail: str) -> MappingError:
        return MappingError(
            source=self.source,
            locator=self.locator,
            field_name=self.field_name,
            path=self.path or "（派生）",
            detail=detail,
        )


TRANSFORMS: dict[str, Callable[[Any, TransformContext], Any]] = {}


def transform(name: str):
    def _register(fn: Callable[[Any, TransformContext], Any]):
        TRANSFORMS[name] = fn
        return fn

    return _register


@transform("str")
def _to_str(value: Any, ctx: TransformContext) -> Optional[str]:
    return None if value is None else str(value)


@transform("int_or_none")
def _int_or_none(value: Any, ctx: TransformContext) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit():
            return int(text)
    return None


@transform("url_template")
def _url_template(value: Any, ctx: TransformContext) -> str:
    if value:
        return str(value)
    template = ctx.args.get("template")
    if not template:
        raise ctx.error("派生 URL 模板未配置（args.template 缺失）")
    try:
        return str(template).format(**ctx.values)
    except KeyError as exc:
        raise ctx.error(f"派生 URL 模板缺少已解析字段 {exc}") from exc


@transform("sentinel_platform")
def _sentinel_platform(value: Any, ctx: TransformContext) -> str:
    """产品名 → 平台标识（S1/S2/S3 前缀归一，未命中回落 SAFE）。"""
    path = str(ctx.args.get("path") or "")
    found, name = resolve_path(ctx.entry, path) if path else (True, value)
    if not found or not isinstance(name, str) or not name:
        return "SAFE"
    head = name.split("_", 1)[0].upper()
    if head.startswith("S1"):
        return "SENTINEL-1"
    if head.startswith("S2"):
        return "SENTINEL-2"
    if head.startswith("S3"):
        return "SENTINEL-3"
    return "SAFE"


@transform("bbox_from_polygon")
def _bbox_from_polygon(value: Any, ctx: TransformContext) -> Optional[list]:
    """GeoJSON Polygon → [west, south, east, north]；非法几何回落 None。"""
    if not isinstance(value, dict) or value.get("type") != "Polygon":
        return None
    rings = value.get("coordinates")
    if not isinstance(rings, (list, tuple)) or not rings:
        return None
    points = rings[0]
    if not isinstance(points, (list, tuple)) or len(points) < 3:
        return None
    lons: list[float] = []
    lats: list[float] = []
    for pt in points:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            return None
        lon, lat = pt[0], pt[1]
        if not isinstance(lon, (int, float)) or isinstance(lon, bool):
            return None
        if not isinstance(lat, (int, float)) or isinstance(lat, bool):
            return None
        lons.append(float(lon))
        lats.append(float(lat))
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        return None
    return [west, south, east, north]


@transform("bbox_from_lonlat")
def _bbox_from_lonlat(value: Any, ctx: TransformContext) -> Optional[list]:
    """单点经纬度 → 极小包围盒；坐标越界按不可重试的元数据校验失败报错。"""
    lon_path = str(ctx.args.get("lon_path") or "")
    lat_path = str(ctx.args.get("lat_path") or "")
    delta = float(ctx.args.get("delta") or 0.0)
    found_lon, lon = resolve_path(ctx.entry, lon_path) if lon_path else (False, None)
    found_lat, lat = resolve_path(ctx.entry, lat_path) if lat_path else (False, None)
    if not found_lon or not found_lat:
        return None
    if isinstance(lon, bool) or isinstance(lat, bool):
        return None
    if not isinstance(lon, (int, float)) or not isinstance(lat, (int, float)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ctx.error(f"坐标越界: ({lat}, {lon})")
    return [float(lon) - delta, float(lat) - delta, float(lon) + delta, float(lat) + delta]


@transform("bbox_list")
def _bbox_list(value: Any, ctx: TransformContext) -> Optional[list]:
    """已是 [west, south, east, north] 的直接透传；形状不符回落 None。"""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
        return None
    return [float(v) for v in value]


@transform("pick_list_value")
def _pick_list_value(value: Any, ctx: TransformContext) -> Any:
    """从列表里按 key_field==key_value 挑一条的 value_field（如 BLAKE3 校验和）。"""
    if not isinstance(value, (list, tuple)):
        return None
    key_field = str(ctx.args.get("key_field") or "")
    key_value = ctx.args.get("key_value")
    value_field = str(ctx.args.get("value_field") or "")
    for row in value:
        if isinstance(row, dict) and row.get(key_field) == key_value:
            return row.get(value_field)
    return None


@dataclass(frozen=True)
class FieldSpec:
    """一条字段映射声明。"""

    name: str
    path: str = ""
    transform: Optional[str] = None
    args: dict = field(default_factory=dict)
    required: bool = False
    default: Any = None
    const: Any = UNSET
    index_fallback: bool = False


_FIELD_KEYS = {
    "path",
    "transform",
    "args",
    "required",
    "default",
    "const",
    "index_fallback",
}


def _parse_fields(raw: Any, *, where: str, source: str) -> list[FieldSpec]:
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise ValueError(f"{source} 映射声明 {where} 必须是对象（键=目标字段名）")
    specs: list[FieldSpec] = []
    for name, item in raw.items():
        if isinstance(item, str):
            specs.append(FieldSpec(name=str(name), path=item))
            continue
        if not isinstance(item, dict):
            raise ValueError(f"{source} 映射声明 {where}.{name} 必须是字符串路径或对象")
        unknown = set(item) - _FIELD_KEYS
        if unknown:
            raise ValueError(
                f"{source} 映射声明 {where}.{name} 含未知键: {sorted(unknown)}"
            )
        transform_name = item.get("transform")
        if transform_name is not None and transform_name not in TRANSFORMS:
            raise ValueError(
                f"{source} 映射声明 {where}.{name} 使用未注册 transform: {transform_name!r}"
                f"（已注册: {sorted(TRANSFORMS)}）"
            )
        args = item.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError(f"{source} 映射声明 {where}.{name}.args 必须是对象")
        specs.append(
            FieldSpec(
                name=str(name),
                path=str(item.get("path") or ""),
                transform=transform_name,
                args=dict(args),
                required=bool(item.get("required", False)),
                default=item.get("default"),
                const=item.get("const", UNSET),
                index_fallback=bool(item.get("index_fallback", False)),
            )
        )
    return specs


@dataclass
class MappingSpec:
    """一个源的响应映射声明（items 定位 + 字段映射 + 溯源附加字段）。"""

    source: str
    items_path: str
    fields: list[FieldSpec]
    extra_fields: list[FieldSpec] = field(default_factory=list)

    @classmethod
    def from_dict(cls, source: str, raw: Any) -> "MappingSpec":
        if not isinstance(raw, dict):
            raise ValueError(f"{source} 映射声明必须是对象")
        items_path = raw.get("items")
        if not isinstance(items_path, str) or not items_path:
            raise ValueError(f"{source} 映射声明缺少 items（响应中条目数组的路径）")
        unknown = set(raw) - {"items", "fields", "extra"}
        if unknown:
            raise ValueError(f"{source} 映射声明含未知键: {sorted(unknown)}")
        fields = _parse_fields(raw.get("fields"), where="fields", source=source)
        if not any(f.name == "id" for f in fields):
            raise ValueError(f"{source} 映射声明缺少 id 字段（条目主键，必填）")
        extra = _parse_fields(raw.get("extra"), where="extra", source=source)
        return cls(source=source, items_path=items_path, fields=fields, extra_fields=extra)

    def apply(
        self, payload: Any, *, extra_consts: Optional[dict] = None
    ) -> list[HarvestItem]:
        """把响应体映射成 HarvestItem 列表；失败一律抛 MappingError。"""
        if not isinstance(payload, dict):
            raise MappingError(
                source=self.source,
                locator="响应根",
                field_name="items",
                path=self.items_path,
                detail=f"顶层不是对象（实际 {type(payload).__name__}）",
            )
        found, rows = resolve_path(payload, self.items_path)
        if not found or not isinstance(rows, list):
            actual = "缺失" if not found else type(rows).__name__
            raise MappingError(
                source=self.source,
                locator="响应根",
                field_name="items",
                path=self.items_path,
                detail=f"不是数组（实际 {actual}）",
            )

        items: list[HarvestItem] = []
        for index, row in enumerate(rows):
            locator = f"{self.items_path}[{index}]"
            if not isinstance(row, dict):
                raise MappingError(
                    source=self.source,
                    locator=locator,
                    field_name="条目",
                    path=self.items_path,
                    detail=f"不是对象（实际 {type(row).__name__}）",
                )
            values: dict[str, Any] = {}
            for spec in self.fields:
                values[spec.name] = self._resolve(
                    spec, row, locator=locator, index=index, values=values
                )
            extra = dict(extra_consts or {})
            for spec in self.extra_fields:
                extra[spec.name] = self._resolve(
                    spec,
                    row,
                    locator=locator,
                    index=index,
                    values=values,
                    required=False,
                )
            items.append(
                HarvestItem(
                    id=str(values["id"]),
                    title=str(values.get("title") or ""),
                    url=str(values.get("url") or ""),
                    size_bytes=values.get("size_bytes"),
                    format=values.get("format"),
                    bbox=values.get("bbox"),
                    extra=extra,
                )
            )
        return items

    def _resolve(
        self,
        spec: FieldSpec,
        row: dict,
        *,
        locator: str,
        index: int,
        values: dict,
        required: Optional[bool] = None,
    ) -> Any:
        is_required = spec.required if required is None else required

        if spec.const is not UNSET:
            return spec.const

        found, value = False, None
        for candidate in [p.strip() for p in spec.path.split("|") if p.strip()]:
            found, value = resolve_path(row, candidate)
            if found:
                break

        if spec.transform:
            ctx = TransformContext(
                source=self.source,
                locator=locator,
                field_name=spec.name,
                path=spec.path,
                entry=row,
                values=values,
                index=index,
                args=spec.args,
            )
            value = TRANSFORMS[spec.transform](value if found else None, ctx)
            if value is None and is_required:
                raise MappingError(
                    source=self.source,
                    locator=locator,
                    field_name=spec.name,
                    path=spec.path,
                    detail="无值（候选路径均缺失）" if not found else "值为 null",
                )
            return value

        if found and value is not None:
            return value
        if spec.index_fallback:
            return index
        if found and value is None and not is_required:
            return spec.default
        if is_required:
            raise MappingError(
                source=self.source,
                locator=locator,
                field_name=spec.name,
                path=spec.path,
                detail="无值（候选路径均缺失）" if not found else "值为 null",
            )
        return spec.default


# 具名 transform 的公开别名（供适配器薄封装与第三方直接调用）
bbox_from_polygon = TRANSFORMS["bbox_from_polygon"]
bbox_from_lonlat = TRANSFORMS["bbox_from_lonlat"]
sentinel_platform = TRANSFORMS["sentinel_platform"]
pick_list_value = TRANSFORMS["pick_list_value"]
url_template = TRANSFORMS["url_template"]
