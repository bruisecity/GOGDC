"""存储落点自检 / 引导 CLI（W10：配置文件映射的生效值与可写性一次看清）。

用法（容器内 / 宿主机均可，PYTHONPATH 指向 backend）：
    python -m app.tools.storage_check              # 只打印生效映射，不落盘、不改状态
    python -m app.tools.storage_check --ensure     # 建三档目录（file）/ 建三档桶（object），幂等
    python -m app.tools.storage_check --probe      # 每档写-读-删一轮，验证真的可写

退出码：0 = 全部就绪；1 = 有档位不可用；2 = 配置本身非法（未开始检查）。

为什么单独做成一条命令：部署脚本（deploy/deploy.sh bootstrap、deploy/healthcheck.sh）
和人工排障都需要看到「配置文件说落哪、实际生效是不是这里、能不能写」，
而不是靠 API 侧一个 503 反推。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

from ..config import settings
from ..services.storage import BlobStoreError
from ..services.tiering import TIERS, default_store


def _target(tier: str) -> tuple[str, str]:
    """返回 (类型, 落点描述)：dir 为本地目录，s3 为 endpoint/bucket。"""
    if settings.storage_route == "file":
        return "dir", settings.storage_tier_dirs.get(tier, "")
    return "s3", f"{settings.s3_endpoint}/{settings.s3_buckets.get(tier, '')}"


def print_mapping() -> None:
    cfg = settings.storage_config
    print(f"配置：{settings.storage_config_path}")
    print(f"路线：{settings.storage_route}（来源 {settings.storage_route_source}）")
    if settings.storage_route == "file":
        print("口径：三档 = 三个本地目录，storage_key 为相对键；换盘改配置的 local.root / dirs")
    else:
        print(
            "口径：三档 = 三个 S3 桶，endpoint "
            f"{settings.s3_endpoint}（region {settings.s3_region}）；"
            f"凭据变量名 {settings.s3_access_key_env} / {settings.s3_secret_key_env}"
        )
    for tier in TIERS:
        kind, where = _target(tier)
        target = cfg.tiers[tier]
        print(
            f"  {tier}：桶={target.bucket}({target.bucket_source}) "
            f"落点={kind}:{where}({target.directory_source})"
        )


def ensure_targets() -> list[str]:
    """建三档落点（目录 / 桶），幂等；返回失败说明列表。"""
    failures: list[str] = []
    for tier in TIERS:
        kind, where = _target(tier)
        try:
            if kind == "dir":
                path = Path(where)
                path.mkdir(parents=True, exist_ok=True)
                if not path.is_dir():
                    failures.append(f"{tier}: 目录未创建成功 {where}")
                    continue
                print(f"  [+] {tier} 目录就绪：{where}")
            else:
                store = default_store(tier)
                store.create_bucket()  # type: ignore[attr-defined] —— S3 实现独有，已存在视为成功
                print(f"  [+] {tier} 桶就绪：{where}")
        except BlobStoreError as exc:
            failures.append(f"{tier}: {exc}")
            print(f"  [x] {tier} 落点创建失败：{exc}", file=sys.stderr)
    return failures


def probe_targets() -> list[str]:
    """每档写-读-删一轮；内容不一致或异常都记为失败，返回失败说明列表。"""
    payload = b"gogdc-storage-probe"
    digest = hashlib.sha256(payload).hexdigest()
    key = f".probe/{int(time.time())}-{digest[:8]}.bin"
    failures: list[str] = []
    for tier in TIERS:
        kind, where = _target(tier)
        try:
            store = default_store(tier)
            store.put(key, payload)
            if store.get(key) != payload:
                failures.append(f"{tier}: 回读内容不一致 {where}")
                print(f"  [FAIL] {tier} 回读内容不一致：{where}")
                continue
            store.delete(key)
            if kind == "dir":
                # 只清理自己建的空目录，不动归档目录里的真实对象
                probe_dir = Path(where) / ".probe"
                if probe_dir.is_dir() and not any(probe_dir.iterdir()):
                    probe_dir.rmdir()
            print(f"  [ok] {tier} 写/读/删通过：{where}")
        except (BlobStoreError, OSError) as exc:
            failures.append(f"{tier}: {exc}")
            print(f"  [FAIL] {tier} 写读删失败：{where}（{exc}）")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.tools.storage_check",
        description="打印存储配置的生效映射，并可建目录/建桶与写读删自检",
    )
    parser.add_argument("--ensure", action="store_true", help="建三档目录（file）/三档桶（object），幂等")
    parser.add_argument("--probe", action="store_true", help="每档写-读-删一轮，验证可写")
    args = parser.parse_args(argv)

    print_mapping()
    failures: list[str] = []
    if args.ensure:
        print("== 落点引导 ==")
        failures += ensure_targets()
    if args.probe:
        print("== 可写性自检 ==")
        failures += probe_targets()

    if failures:
        print(f"RESULT: FAIL —— {len(failures)} 项：")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
