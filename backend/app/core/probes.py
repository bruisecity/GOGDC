"""数据层基座真实探测（W2 收口：替代 W1 的 pending 桩）。

每个探针返回 (ok, detail)；readyz 汇总，任一失败 → 503。
测试环境不部署真实依赖，测试通过 monkeypatch 替换探针。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..config import settings


def probe_database(engine: Engine) -> tuple[bool, str]:
    """SELECT 1 连通性 + pgstac schema 存在性（pgstac 由镜像 initdb 装载）。"""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            row = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.schemata "
                    "WHERE schema_name='pgstac'"
                )
            ).scalar()
            pgstac = "yes" if row else "no"
            return True, f"select1=ok pgstac={pgstac}"
    except Exception as exc:  # noqa: BLE001 —— 探测失败本身就是结果
        return False, f"connect-failed: {type(exc).__name__}"


def probe_redis(url: str) -> tuple[bool, str]:
    """redis PING；客户端未安装时明确报告（而非崩溃）。"""
    try:
        import redis  # 延迟导入：无 redis 依赖的环境仅本探针降级
    except ImportError:
        return False, "redis-client-not-installed"
    try:
        client = redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
        pong = client.ping()
        return bool(pong), "ping=pong" if pong else "ping=unexpected"
    except Exception as exc:  # noqa: BLE001
        return False, f"ping-failed: {type(exc).__name__}"


def probe_storage(
    route: str,
    endpoint: str,
    tier_dirs: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """存储路线探测（W10 起按路线分流，不再无条件探 S3 端点）。

    file 路线：逐档检查目录存在且可写——**不建目录、不落盘**（就绪检查不该改变状态），
    缺目录说明还没跑 `python -m app.tools.storage_check --ensure`，该报出来而不是悄悄创建；
    object 路线：探测 S3 端点可达性（任意 HTTP 应答即视为端点在线）。
    """
    if route in ("file", "local"):
        dirs = tier_dirs if tier_dirs is not None else settings.storage_tier_dirs
        if not dirs:
            return False, "route=file tiers=未配置"
        problems: list[str] = []
        states: list[str] = []
        for tier in ("热", "温", "冷"):
            directory = dirs.get(tier)
            if not directory:
                problems.append(f"{tier}=未配置")
                continue
            path = Path(directory)
            if not path.is_dir():
                problems.append(f"{tier}=缺目录({directory})")
            elif not os.access(path, os.W_OK):
                problems.append(f"{tier}=不可写({directory})")
            else:
                states.append(f"{tier}=ok")
        if problems:
            return False, "route=file " + " ".join(problems)
        return True, "route=file " + " ".join(states)

    import httpx

    try:
        resp = httpx.get(endpoint, timeout=3.0, follow_redirects=False)
        # MinIO/S3 根路径通常回 403（未带签名）——有应答即端点在线
        return resp.status_code < 500, f"route={route} status={resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"route={route} unreachable: {type(exc).__name__}"


def run_all_probes(engine: Engine) -> dict[str, Any]:
    """执行全部探针，返回 readyz 响应体。"""
    checks: dict[str, dict[str, Any]] = {}
    db_ok, db_detail = probe_database(engine)
    checks["database"] = {"status": "ok" if db_ok else "fail", "detail": db_detail}
    rd_ok, rd_detail = probe_redis(settings.redis_url)
    checks["redis"] = {"status": "ok" if rd_ok else "fail", "detail": rd_detail}
    st_ok, st_detail = probe_storage(
        settings.storage_route, settings.s3_endpoint, settings.storage_tier_dirs
    )
    checks["storage"] = {"status": "ok" if st_ok else "fail", "detail": st_detail}
    all_ok = db_ok and rd_ok and st_ok
    return {"status": "ok" if all_ok else "degraded", "checks": checks}
