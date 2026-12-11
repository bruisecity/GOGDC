"""存储架构配置加载（W10：路线 + 三档目录映射）。

口径：
- `backend/config/storage.yaml` 是映射的唯一声明处；环境变量只做凭据注入与临时覆盖，
  优先级更高（部署环境换盘、灰度切路线时不必改镜像里的配置）；
- 三档（热/温/冷）在生效路线下必须有明确落点，缺一档启动即失败——不做静默兜底，
  否则对象会落进一个没人预期的目录；
- 凭据只认环境变量名（access_key_env / secret_key_env），值不落配置、不进代码。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import yaml

# 与 tiering.TIERS 同序；此处独立定义避免 core -> services 的依赖方向倒挂。
TIERS: tuple[str, ...] = ("热", "温", "冷")

_ROUTE_ALIASES = {"local": "file", "file": "file", "object": "object"}
_DIR_ENV = {"热": "STORAGE_DIR", "温": "STORAGE_WARM_DIR", "冷": "STORAGE_COLD_DIR"}
_BUCKET_ENV = {"热": "S3_BUCKET", "温": "S3_WARM_BUCKET", "冷": "S3_COLD_BUCKET"}


class StorageConfigError(Exception):
    """存储配置缺失 / 格式非法 / 映射不完整。"""


@dataclass(frozen=True)
class TierTarget:
    """一档的生效落点：逻辑桶名 + 本地目录（object 路线为 None）+ 来源。"""

    tier: str
    bucket: str
    directory: str | None
    bucket_source: str
    directory_source: str


@dataclass(frozen=True)
class StorageConfig:
    """一份解析后的存储配置（已完成环境变量覆盖与路径拼接）。"""

    route: str  # 归一值：file | object
    route_source: str
    tiers: dict[str, TierTarget]
    endpoint: str
    region: str
    access_key_env: str
    secret_key_env: str
    config_path: str

    @property
    def tier_dirs(self) -> dict[str, str]:
        """生效的三档本地目录（object 路线下为空）。"""
        return {t: v.directory for t, v in self.tiers.items() if v.directory}

    @property
    def buckets(self) -> dict[str, str]:
        return {t: v.bucket for t, v in self.tiers.items()}


def default_config_path() -> Path:
    """仓库内默认配置：backend/config/storage.yaml（容器内为 /srv/config/storage.yaml）。"""
    return Path(__file__).resolve().parents[2] / "config" / "storage.yaml"


def _require_tier_map(mapping: object, label: str) -> dict[str, str]:
    if not isinstance(mapping, Mapping):
        raise StorageConfigError(f"{label} 必须是映射（层级 -> 值），实际 {type(mapping).__name__}")
    missing = [t for t in TIERS if not mapping.get(t)]
    if missing:
        raise StorageConfigError(f"{label} 缺少层级映射: {missing}")
    out: dict[str, str] = {}
    for tier in TIERS:
        value = mapping[tier]
        if not isinstance(value, (str, int)) or not str(value).strip():
            raise StorageConfigError(f"{label}.{tier} 必须是非空字符串，实际 {value!r}")
        out[tier] = str(value).strip()
    return out


def _join(root: str, entry: str) -> str:
    """相对名拼到 root 后面；绝对路径原样生效（供单档独立挂盘）。"""
    path = Path(entry)
    if path.is_absolute():
        return os.path.normpath(str(path))
    return os.path.normpath(os.path.join(root, entry))


def load_storage_config(
    path: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> StorageConfig:
    """读取并校验存储配置；`environ` 显式传入便于测试，不依赖进程环境。"""
    env = os.environ if environ is None else environ
    cfg_path = Path(path or env.get("STORAGE_CONFIG") or default_config_path())
    if not cfg_path.is_file():
        raise StorageConfigError(
            f"存储配置文件不存在: {cfg_path}（仓库内应有 backend/config/storage.yaml，"
            "也可用 STORAGE_CONFIG 指定）"
        )
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise StorageConfigError(f"storage.yaml YAML 解析失败: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise StorageConfigError("storage.yaml 顶层必须是映射")

    version = raw.get("version")
    if version != 1:
        raise StorageConfigError(f"storage.yaml version 必须为 1，实际 {version!r}")

    route_env = env.get("STORAGE_ROUTE")
    route_raw = str(route_env or raw.get("route") or "local").strip().lower()
    if route_raw not in _ROUTE_ALIASES:
        raise StorageConfigError(
            f"未知存储路线: {route_raw!r}（可选 local / file / object）"
        )
    route = _ROUTE_ALIASES[route_raw]
    route_source = "env:STORAGE_ROUTE" if route_env else "config"

    buckets_raw = raw.get("buckets")
    if buckets_raw is None:
        raise StorageConfigError("storage.yaml 缺少 buckets（三档逻辑桶名）")
    buckets = _require_tier_map(buckets_raw, "buckets")

    local_raw = raw.get("local") or {}
    if not isinstance(local_raw, Mapping):
        raise StorageConfigError("local 必须是映射（root + dirs）")
    local_dirs: dict[str, str] = {}
    root = str(env.get("STORAGE_ROOT") or local_raw.get("root") or "./var/storage").strip()
    if route == "file":
        dirs_raw = local_raw.get("dirs")
        if dirs_raw is None:
            raise StorageConfigError("route=local 时 storage.yaml 必须提供 local.dirs 三档映射")
        dirs = _require_tier_map(dirs_raw, "local.dirs")
        for tier in TIERS:
            local_dirs[tier] = _join(root, dirs[tier])

    object_raw = raw.get("object") or {}
    if not isinstance(object_raw, Mapping):
        raise StorageConfigError("object 必须是映射（endpoint / region / 凭据变量名）")
    endpoint = str(env.get("S3_ENDPOINT") or object_raw.get("endpoint") or "").strip()
    if route == "object" and not endpoint.startswith(("http://", "https://")):
        raise StorageConfigError(
            f"route=object 需要 http(s) 的 S3 endpoint，实际 {endpoint!r}"
        )
    region = str(env.get("S3_REGION") or object_raw.get("region") or "us-east-1").strip()
    access_key_env = str(object_raw.get("access_key_env") or "S3_ACCESS_KEY").strip()
    secret_key_env = str(object_raw.get("secret_key_env") or "S3_SECRET_KEY").strip()

    tiers: dict[str, TierTarget] = {}
    for tier in TIERS:
        bucket = buckets[tier]
        bucket_source = "config"
        bucket_env = env.get(_BUCKET_ENV[tier])
        if bucket_env:
            bucket, bucket_source = bucket_env.strip(), f"env:{_BUCKET_ENV[tier]}"
        directory: str | None = None
        directory_source = "config" if route == "file" else "n/a"
        if route == "file":
            directory = local_dirs[tier]
            dir_env = env.get(_DIR_ENV[tier])
            if dir_env:
                directory, directory_source = os.path.normpath(dir_env.strip()), f"env:{_DIR_ENV[tier]}"
            elif env.get("STORAGE_ROOT"):
                directory_source = "env:STORAGE_ROOT"
        tiers[tier] = TierTarget(
            tier=tier,
            bucket=bucket,
            directory=directory,
            bucket_source=bucket_source,
            directory_source=directory_source,
        )

    return StorageConfig(
        route=route,
        route_source=route_source,
        tiers=tiers,
        endpoint=endpoint,
        region=region,
        access_key_env=access_key_env,
        secret_key_env=secret_key_env,
        config_path=str(cfg_path),
    )
