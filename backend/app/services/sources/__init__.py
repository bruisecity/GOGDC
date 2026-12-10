"""多源适配器出口（W6 → W8 P0/P1：注册表 + 协议族 + 声明式映射）。

对外契约保持向后兼容：
- `build_adapter(code, transport, **kwargs)`：按源编码构造适配器；
- `ADAPTERS` / `ACTIVE_SOURCES`：注册表派生视图，控制台与调度沿用。

实现层次（自下而上）：
  mapping.py    声明式响应映射（字段 ← 路径 + transform，报错含字段与路径）
  auth.py       认证插件（none / bearer / api_key，凭证只来自环境变量名）
  protocols.py  协议族基类（querystring / odata / api，分页与失败分类归基类）
  registry.py   config/sources.yaml 源注册表（增删源 / 调优先级不改代码）
"""
from __future__ import annotations

from ..usgs import HarvestError
from .auth import ApiKeyAuth, BearerAuth, NoAuth, build_auth
from .base import FAILURE_CLASSES, HarvestItem, SourceAdapter, with_extra
from .mapping import MappingError, MappingSpec, resolve_path, transform
from .protocols import FAMILIES, ApiProtocol, ODataProtocol, ProtocolAdapter, QueryStringProtocol
from .registry import (
    CONFIG_ENV,
    DEFAULT_CONFIG_PATH,
    REGISTRY,
    RegistryConfigError,
    SourceEntry,
    SourceRegistry,
    load_registry,
)

# 注册表派生视图（保持 W6 的导入面不变）
ADAPTERS: dict[str, type] = REGISTRY.adapters()
ACTIVE_SOURCES: tuple[str, ...] = REGISTRY.active_codes()


def build_adapter(
    code: str,
    transport,
    *,
    registry: SourceRegistry | None = None,
    base_url: str | None = None,
    credential_ref: str | None = None,
    **kwargs,
) -> SourceAdapter:
    """按源编码构造适配器；未注册源报不可重试的元数据校验失败。"""
    return (registry or REGISTRY).build(
        code,
        transport,
        base_url=base_url,
        credential_ref=credential_ref,
        **kwargs,
    )


def source_priority(code: str) -> int:
    """调度优先级（数字越大越先跑；未注册源按 0）。"""
    return REGISTRY.priority(code)


__all__ = [
    "ACTIVE_SOURCES",
    "ADAPTERS",
    "ApiKeyAuth",
    "ApiProtocol",
    "BearerAuth",
    "CONFIG_ENV",
    "DEFAULT_CONFIG_PATH",
    "FAMILIES",
    "FAILURE_CLASSES",
    "HarvestError",
    "HarvestItem",
    "MappingError",
    "MappingSpec",
    "NoAuth",
    "ODataProtocol",
    "ProtocolAdapter",
    "QueryStringProtocol",
    "REGISTRY",
    "RegistryConfigError",
    "SourceAdapter",
    "SourceEntry",
    "SourceRegistry",
    "build_adapter",
    "build_auth",
    "load_registry",
    "resolve_path",
    "source_priority",
    "transform",
    "with_extra",
]
