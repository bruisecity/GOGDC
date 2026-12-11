"""应用配置：存储架构读 `backend/config/storage.yaml`，其余仍经环境变量注入。

W10 变更：存储路线与热/温/冷三档落点从「三个环境变量」改为**配置文件映射**
（backend/config/storage.yaml），环境变量只保留凭据注入与临时覆盖的能力。
配置解析见 `app/core/storage_config.py`；生效结果用
`python -m app.tools.storage_check` 打印。
"""
from __future__ import annotations

import os

from .core.storage_config import StorageConfigError, load_storage_config


class Settings:
    """W1 起步配置项。生产值由部署环境注入，不写入代码库。"""

    def __init__(self) -> None:
        self.app_name = os.getenv("APP_NAME", "geodata-console")
        self.env = os.getenv("APP_ENV", "dev")  # dev / test / prod
        # 数据层：pgSTAC（业务库与 STAC 目录同库，W1 基座连通性验证目标）
        self.database_url = os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://postgres:geodata@localhost:5432/geodata",
        )
        # 消息队列（Celery broker，异步链路：采集→检测→编目→存储）
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")

        # ---- 存储架构（W10）：配置文件声明路线与三档映射，环境变量可覆盖 ----
        # 配置缺失 / 格式非法 / 映射不完整一律启动即失败：宁可起不来，也不能把对象
        # 落进一个没人预期的目录（storage_key 一旦落到错的盘上，迁移与备份都会失真）。
        try:
            storage_cfg = load_storage_config()
        except StorageConfigError as exc:
            raise RuntimeError(f"存储配置加载失败：{exc}") from exc
        self.storage_config_path = storage_cfg.config_path
        # 解析结果整体保留：运维命令需要看到每个落点的来源（config / env:XXX）
        self.storage_config = storage_cfg
        # 路线：file（本地磁盘 / 已挂载目录）或 object（S3 兼容，如 Ceph RGW）
        self.storage_route = storage_cfg.route
        self.storage_route_source = storage_cfg.route_source
        # 三档目录（file 路线生效）：热档沿用 W3 的 STORAGE_DIR 语义
        self.storage_tier_dirs = storage_cfg.tier_dirs
        self.storage_dir = self.storage_tier_dirs.get("热", "")
        self.storage_warm_dir = self.storage_tier_dirs.get("温", "")
        self.storage_cold_dir = self.storage_tier_dirs.get("冷", "")
        # 三档逻辑桶名（控制台桶清单 / 生命周期策略 / object 路线的物理桶）
        self.s3_buckets = storage_cfg.buckets
        self.s3_bucket = self.s3_buckets["热"]
        self.s3_warm_bucket = self.s3_buckets["温"]
        self.s3_cold_bucket = self.s3_buckets["冷"]
        # 对象存储端点与 region；凭据只从配置声明的环境变量名读取值
        self.s3_endpoint = storage_cfg.endpoint
        self.s3_region = storage_cfg.region
        self.s3_access_key_env = storage_cfg.access_key_env
        self.s3_secret_key_env = storage_cfg.secret_key_env
        self.s3_access_key = os.getenv(storage_cfg.access_key_env, "")
        self.s3_secret_key = os.getenv(storage_cfg.secret_key_env, "")

        # W3：pgSTAC 直连 DSN（业务库同库；空 = 未启用编目，STAC 路由回空响应）
        self.pgstac_dsn = os.getenv("PGSTAC_DSN", "")
        # W3：STAC item 资产里的下载入口前缀（门户公网地址）
        self.public_base_url = os.getenv("PUBLIC_BASE_URL", "")
        # W3：采集落盘默认分类编码（字典行缺失时 worker 跳过落盘并告警）
        self.default_category_code = os.getenv("DEFAULT_CATEGORY_CODE", "elevation")
        # W5+：水位告警 webhook 送达（逗号分隔 URL；空=仅审计日志通道）
        self.alert_webhook_urls = [
            u.strip() for u in os.getenv("ALERT_WEBHOOK_URLS", "").split(",") if u.strip()
        ]
        self.alert_webhook_timeout = float(os.getenv("ALERT_WEBHOOK_TIMEOUT", "10"))
        self.alert_webhook_retries = max(1, int(os.getenv("ALERT_WEBHOOK_RETRIES", "3")))


settings = Settings()
