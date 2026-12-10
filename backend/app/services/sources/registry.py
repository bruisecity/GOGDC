"""源注册表（P1-3）：增删源、调优先级、改映射只动配置，不动代码。

配置位置：`backend/config/sources.yaml`（可用环境变量 `SOURCES_CONFIG` 覆盖）。
一条源声明包含：
- `code` / `name`：源编码与展示名（编码同时是 `data_source.code` 的键）；
- `protocol`：`querystring` / `odata` / `api` 三族之一，决定用哪个协议基类；
- `enabled` / `priority`：在役开关与调度优先级（数字越大越先调度）；
- `base_url` / `endpoint`：请求入口；
- `auth`：认证插件声明（none / bearer / api_key，凭证只写环境变量名）；
- `options`：协议族形参与上限（分页大小、翻页终止路径、过滤模板等）；
- `mapping`：P0-1 的声明式响应映射（items 路径 + 字段/附加字段）；
- `adapter`（可选）：`模块:类` 形式的完全自定义适配器；不写则用协议族基类，
  **新增同族数据源无需写任何 Python 代码**。

加载即校验（fail fast）：未知协议 / 未知 transform / 字段拼写错误 / 重复编码
都在启动时报错，而不是等采集时才炸。
"""
from __future__ import annotations

import importlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from ..usgs import HarvestError
from .auth import build_auth, validate_auth_spec
from .mapping import MappingSpec
from .protocols import FAMILIES

CONFIG_ENV = "SOURCES_CONFIG"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "sources.yaml"

_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_ENTRY_KEYS = {
    "name",
    "protocol",
    "enabled",
    "priority",
    "base_url",
    "endpoint",
    "auth",
    "options",
    "mapping",
    "adapter",
    "description",
}


class RegistryConfigError(ValueError):
    """注册表声明错误（启动期暴露，非运行时失败）。"""


@dataclass(frozen=True)
class SourceEntry:
    """一条源声明（注册表条目，冻结后全局共享）。"""

    code: str
    name: str
    protocol: str
    enabled: bool = True
    priority: int = 0
    base_url: str = ""
    endpoint: str = ""
    auth: Optional[dict] = None
    options: dict = field(default_factory=dict)
    mapping: Optional[MappingSpec] = None
    adapter_ref: Optional[str] = None

    @property
    def family_class(self):
        return FAMILIES[self.protocol]


def _load_adapter_class(ref: str):
    if ":" not in ref:
        raise RegistryConfigError(f"adapter 声明必须为 '模块:类' 形式，实际 {ref!r}")
    module_name, class_name = ref.split(":", 1)
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise RegistryConfigError(f"adapter 模块无法导入: {module_name}（{exc}）") from exc
    try:
        return getattr(module, class_name)
    except AttributeError as exc:
        raise RegistryConfigError(f"adapter 类不存在: {ref}") from exc


class SourceRegistry:
    """源注册表：解析声明、按优先级给出在役源、按编码构造适配器。"""

    def __init__(self, entries: dict[str, SourceEntry], path: Path | None = None) -> None:
        self.entries = entries
        self.path = path

    # ---- 查询 ----

    def get(self, code: str) -> Optional[SourceEntry]:
        return self.entries.get(code)

    def active_entries(self) -> list[SourceEntry]:
        """在役源，按优先级降序（数字大者先调度），同优先级按编码稳定排序。"""
        rows = [e for e in self.entries.values() if e.enabled]
        return sorted(rows, key=lambda e: (-e.priority, e.code))

    def active_codes(self) -> tuple[str, ...]:
        return tuple(e.code for e in self.active_entries())

    def priority(self, code: str) -> int:
        entry = self.entries.get(code)
        return entry.priority if entry else 0

    def adapters(self) -> dict[str, type]:
        """编码 → 适配器类（注册表自省 / 控制台展示用）。"""
        out: dict[str, type] = {}
        for code, entry in self.entries.items():
            if entry.adapter_ref:
                out[code] = _load_adapter_class(entry.adapter_ref)
            else:
                out[code] = entry.family_class
        return out

    # ---- 构造 ----

    def build(
        self,
        code: str,
        transport: Any,
        *,
        base_url: Optional[str] = None,
        credential_ref: Optional[str] = None,
        **kwargs: Any,
    ):
        entry = self.entries.get(code)
        if entry is None:
            raise HarvestError(
                "元数据校验",
                f"未注册的数据源适配器: {code!r}（已注册: {sorted(self.entries)}）",
                retryable=False,
            )
        if entry.adapter_ref:
            cls = _load_adapter_class(entry.adapter_ref)
        else:
            cls = entry.family_class
        return cls(
            transport,
            spec=entry,
            base_url=base_url,
            auth=build_auth(entry.auth, credential_ref=credential_ref),
            **kwargs,
        )


def _parse_entry(code: str, raw: Any) -> SourceEntry:
    if not isinstance(raw, dict):
        raise RegistryConfigError(f"源 {code} 声明必须是对象")
    unknown = set(raw) - _ENTRY_KEYS
    if unknown:
        raise RegistryConfigError(f"源 {code} 声明含未知键: {sorted(unknown)}")
    if not _CODE_RE.match(code):
        raise RegistryConfigError(f"源编码不合法: {code!r}（仅限小写字母/数字/-/_）")

    adapter_ref = raw.get("adapter")
    protocol = raw.get("protocol")
    if adapter_ref:
        if not isinstance(adapter_ref, str):
            raise RegistryConfigError(f"源 {code} adapter 必须是字符串")
        _load_adapter_class(adapter_ref)   # fail fast：模块/类写错在启动期暴露
        protocol = protocol or "api"
    else:
        if protocol not in FAMILIES:
            raise RegistryConfigError(
                f"源 {code} protocol 不支持: {protocol!r}（已支持: {sorted(FAMILIES)}）"
            )

    mapping = None
    if raw.get("mapping") is not None:
        try:
            mapping = MappingSpec.from_dict(code, raw["mapping"])
        except ValueError as exc:
            raise RegistryConfigError(str(exc)) from exc
    elif not adapter_ref:
        raise RegistryConfigError(f"源 {code} 缺少 mapping（协议族适配器必须声明映射）")

    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise RegistryConfigError(f"源 {code} options 必须是对象")

    try:
        validate_auth_spec(raw.get("auth"), source=code)
    except ValueError as exc:
        raise RegistryConfigError(str(exc)) from exc

    endpoint = raw.get("endpoint") or ""
    if not adapter_ref and not endpoint:
        raise RegistryConfigError(f"源 {code} 缺少 endpoint")

    return SourceEntry(
        code=code,
        name=str(raw.get("name") or code),
        protocol=str(protocol),
        enabled=bool(raw.get("enabled", True)),
        priority=int(raw.get("priority", 0) or 0),
        base_url=str(raw.get("base_url") or ""),
        endpoint=str(endpoint),
        auth=raw.get("auth"),
        options=dict(options),
        mapping=mapping,
        adapter_ref=str(adapter_ref) if adapter_ref else None,
    )


def load_registry(path: str | Path | None = None) -> SourceRegistry:
    """加载注册表；路径优先级：显式入参 > 环境变量 > 仓库默认配置。"""
    raw_path = Path(path or os.getenv(CONFIG_ENV) or DEFAULT_CONFIG_PATH)
    if not raw_path.exists():
        raise RegistryConfigError(f"源注册表配置文件不存在: {raw_path}")
    try:
        document = yaml.safe_load(raw_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:  # pragma: no cover —— 语法错误直接暴露
        raise RegistryConfigError(f"源注册表 YAML 解析失败: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("sources"), dict):
        raise RegistryConfigError("源注册表缺少顶层 sources 对象")

    entries: dict[str, SourceEntry] = {}
    for code, raw in document["sources"].items():
        if code in entries:
            raise RegistryConfigError(f"源编码重复: {code}")
        entries[code] = _parse_entry(str(code), raw)

    if not entries:
        raise RegistryConfigError("源注册表为空（sources 下至少声明一个源）")
    return SourceRegistry(entries, path=raw_path)


REGISTRY = load_registry()
