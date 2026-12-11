#!/usr/bin/env python3
"""S3 兼容集群建桶引导（W5 遗留工具；W10 起以 `app.tools.storage_check` 为准）。

**状态（W10, 2026-12-11）：已被取代。** 建落点的唯一入口现在是
`python -m app.tools.storage_check --ensure`（读 `backend/config/storage.yaml`，
file / object 两条路线共用，`deploy/deploy.sh bootstrap` 与巡检都调它）。
本脚本保留原因：纯 S3 路线的手工兜底（不想走 compose 时可直接在宿主机跑），
以及 W5 联调记录里对它的引用。dev / 联调栈已移除 MinIO 容器（本地磁盘三档目录），
下面的 MinIO 用法仅作历史示例，**不要据此再起 minio 服务**。

以下为原说明：部署新环境（或联调环境）起好对象存储后、应用接入前，先创建三档桶：
热 S3_BUCKET / 温 S3_WARM_BUCKET / 冷 S3_COLD_BUCKET（均可用环境变量覆盖）。
幂等：桶已存在视为成功。

用法：
    # 联调 MinIO
    S3_ENDPOINT=http://127.0.0.1:9000 S3_ACCESS_KEY=... S3_SECRET_KEY=... \
        python3 scripts/s3_bootstrap.py
    # 生产 Ceph RGW
    S3_ENDPOINT=http://rgw.ceph:8080 S3_ACCESS_KEY=... S3_SECRET_KEY=... \
        S3_REGION=us-east-1 python3 scripts/s3_bootstrap.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.config import settings  # noqa: E402
from app.services.s3_store import S3CompatBlobStore  # noqa: E402
from app.services.storage import BlobStoreError  # noqa: E402


def main() -> int:
    if not settings.s3_access_key or not settings.s3_secret_key:
        print("缺少 S3_ACCESS_KEY / S3_SECRET_KEY 环境变量", file=sys.stderr)
        return 2
    tiers = [
        ("热", settings.s3_bucket),
        ("温", settings.s3_warm_bucket),
        ("冷", settings.s3_cold_bucket),
    ]
    failed = False
    for tier, bucket in tiers:
        store = S3CompatBlobStore(
            settings.s3_endpoint, bucket,
            settings.s3_access_key, settings.s3_secret_key,
            region=settings.s3_region,
        )
        try:
            if store.bucket_exists():
                print(f"[=] {tier} 桶已存在: {settings.s3_endpoint}/{bucket}")
                continue
            store.create_bucket()
            print(f"[+] {tier} 桶已创建: {settings.s3_endpoint}/{bucket}")
        except BlobStoreError as exc:
            print(f"[x] {tier} 桶 {bucket} 建桶失败: {exc}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
