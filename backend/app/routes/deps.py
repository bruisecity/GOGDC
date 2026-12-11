"""路由层共享依赖：会话 / 主体 / 存储与编目客户端（可注入）。"""

from typing import Optional

from fastapi import Depends

from ..config import settings
from ..core.auth import PrincipalDep, SessionDep  # noqa: F401
from ..services.catalog import PgstacCatalogClient
from ..services.storage import BlobStore
from ..services.tiering import TieredBlobStores, default_store, default_tier_stores


def get_blob_store() -> BlobStore:
    """单档（热）存储装配：file 路线落本地目录，object 路线落 S3 热桶。

    落点由 backend/config/storage.yaml 决定（环境变量可覆盖），与分层装配同源，
    不再无条件返回本地实现——否则 object 路线下下载会去读一个空目录。
    """
    return default_store("热")


def get_tier_stores() -> TieredBlobStores:
    """分层存储装配：按 STORAGE_ROUTE 建 热/温/冷 三档路由。"""
    return default_tier_stores()


def get_catalog_client() -> Optional[PgstacCatalogClient]:
    """pgSTAC 编目客户端：PGSTAC_DSN 未配置返回 None（STAC 路由回空响应）。"""
    if not settings.pgstac_dsn:
        return None
    from ..services.catalog import PsycopgExecutor

    return PgstacCatalogClient(PsycopgExecutor(settings.pgstac_dsn))


BlobStoreDep = Depends(get_blob_store)
TierStoresDep = Depends(get_tier_stores)
CatalogClientDep = Depends(get_catalog_client)
