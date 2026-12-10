"""认证插件（P1-4）：把「凭证怎么带」从适配器/协议里分离出来。

设计边界：
- 适配器只负责「请求什么、怎么解析」，认证插件只负责「请求带什么头/参数」；
- 凭证**不落库、不进代码**：`DataSource.credential_ref` 存的是环境变量名或
  密钥管理条目名，插件运行时解析；缺失即按「凭证失效」（不可重试）失败，
  与设计稿四类失败分类一致；
- 插件类型可配置扩展（none / bearer / api_key），新增类型只加一个类并注册，
  不改任何适配器代码；
- 呼应设计稿未决项「数据源凭证与配额逐源确认」：每个源在注册表里独立声明
  `auth`，配额仍由 `DataSource.quota_limit/quota_used` 前置检查负责。

目前支持的插件：
- `none`：公开源，不带凭证；
- `bearer`：`Authorization: Bearer <token>`，token 取自环境变量；
- `api_key`：自定义请求头（如 `X-Api-Key`），值取自环境变量。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional, Protocol

from ..usgs import HarvestError


class AuthPlugin(Protocol):
    """认证插件协议：请求头与查询参数两个注入点。"""

    name: str

    def headers(self) -> dict: ...

    def params(self) -> dict: ...


@dataclass
class NoAuth:
    """公开源：不注入任何凭证。"""

    name: str = "none"

    def headers(self) -> dict:
        return {}

    def params(self) -> dict:
        return {}


@dataclass
class BearerAuth:
    """Bearer Token：`Authorization: Bearer <token>`。"""

    token_env: str
    header: str = "Authorization"
    scheme: str = "Bearer"
    name: str = "bearer"

    def _token(self) -> str:
        token = os.getenv(self.token_env, "").strip()
        if not token:
            raise HarvestError(
                "凭证失效",
                f"认证插件 bearer 缺少凭据：环境变量 {self.token_env} 未配置",
                retryable=False,
            )
        return token

    def headers(self) -> dict:
        return {self.header: f"{self.scheme} {self._token()}"}

    def params(self) -> dict:
        return {}


@dataclass
class ApiKeyAuth:
    """API Key：自定义请求头（如 X-Api-Key）。"""

    token_env: str
    header: str = "X-Api-Key"
    name: str = "api_key"

    def _token(self) -> str:
        token = os.getenv(self.token_env, "").strip()
        if not token:
            raise HarvestError(
                "凭证失效",
                f"认证插件 api_key 缺少凭据：环境变量 {self.token_env} 未配置",
                retryable=False,
            )
        return token

    def headers(self) -> dict:
        return {self.header: self._token()}

    def params(self) -> dict:
        return {}


AUTH_TYPES = ("none", "bearer", "api_key")

_HEADER_KEYS = {"type", "token_env", "header", "scheme"}


def validate_auth_spec(spec: Optional[dict], *, source: str) -> None:
    """注册表加载时的静态校验：类型合法、字段无拼写错误（不解析凭证值）。"""
    if spec is None:
        return
    if not isinstance(spec, dict):
        raise ValueError(f"{source} auth 声明必须是对象")
    unknown = set(spec) - _HEADER_KEYS
    if unknown:
        raise ValueError(f"{source} auth 声明含未知键: {sorted(unknown)}")
    auth_type = spec.get("type", "none")
    if auth_type not in AUTH_TYPES:
        raise ValueError(
            f"{source} auth 类型不支持: {auth_type!r}（已支持: {list(AUTH_TYPES)}）"
        )
    if auth_type in ("bearer", "api_key") and not spec.get("token_env"):
        raise ValueError(f"{source} auth={auth_type} 必须声明 token_env（凭证环境变量名）")


def build_auth(
    spec: Optional[dict], *, credential_ref: Optional[str] = None
) -> AuthPlugin:
    """按注册表声明构造认证插件；`credential_ref`（库内字段）优先于配置项。"""
    if not spec:
        return NoAuth()
    auth_type = spec.get("type", "none")
    validate_auth_spec(spec, source="auth")
    token_env = str(credential_ref or spec.get("token_env") or "")
    if auth_type == "none":
        return NoAuth()
    if auth_type == "bearer":
        return BearerAuth(
            token_env=token_env,
            header=str(spec.get("header") or "Authorization"),
            scheme=str(spec.get("scheme") or "Bearer"),
        )
    return ApiKeyAuth(
        token_env=token_env,
        header=str(spec.get("header") or "X-Api-Key"),
    )


AUTH_PLUGINS: dict[str, type] = {
    "none": NoAuth,
    "bearer": BearerAuth,
    "api_key": ApiKeyAuth,
}
