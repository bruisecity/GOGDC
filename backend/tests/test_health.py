"""API 健康接口测试（W2：readyz 为真实探针，测试用 monkeypatch 替换）。"""
import pathlib

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"


def test_api_healthz_alias_for_portal_proxy():
    """deploy/healthcheck.sh「portal 反代 /api」探的是 /api/healthz，必须与 /healthz 同口径。

    nginx 不剥 `/api` 前缀（真机日志路径原样到达 api），所以 api 侧必须有同名路由；
    哪天有人删了这条别名，巡检会退回 11/12，这里先挡住。
    """
    r = client.get("/api/healthz")
    assert r.status_code == 200
    assert r.json() == client.get("/healthz").json()


def test_hello():
    r = client.get("/hello")
    assert r.status_code == 200
    assert r.json()["message"] == "Hello, Geodata (GOGDC)!"


def test_readyz_all_probes_ok(monkeypatch):
    monkeypatch.setattr("app.core.probes.probe_database", lambda engine: (True, "select1=ok pgstac=yes"))
    monkeypatch.setattr("app.core.probes.probe_redis", lambda url: (True, "ping=pong"))
    monkeypatch.setattr(
        "app.core.probes.probe_storage", lambda r, e, d=None: (True, "route=object status=403")
    )
    r = client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert set(body["checks"]) == {"database", "redis", "storage"}
    assert all(c["status"] == "ok" for c in body["checks"].values())


def test_readyz_degraded_returns_503(monkeypatch):
    monkeypatch.setattr("app.core.probes.probe_database", lambda engine: (True, "select1=ok pgstac=yes"))
    monkeypatch.setattr("app.core.probes.probe_redis", lambda url: (False, "ping-failed: ConnectionError"))
    monkeypatch.setattr(
        "app.core.probes.probe_storage", lambda r, e, d=None: (True, "route=object status=403")
    )
    r = client.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["checks"]["redis"]["status"] == "fail"



# ---- W10：存储探针按路线分流（本地磁盘不再探 S3 端点）----

def test_probe_storage_file_route_checks_tier_dirs(tmp_path):
    from app.core.probes import probe_storage

    dirs = {tier: str(tmp_path / tier) for tier in ("热", "温", "冷")}
    for directory in dirs.values():
        pathlib.Path(directory).mkdir(parents=True)

    ok, detail = probe_storage("file", "http://127.0.0.1:1", dirs)
    assert ok is True
    assert detail.startswith("route=file") and "热=ok" in detail and "冷=ok" in detail

    # 缺一档：必须报出来，且就绪检查不自行创建目录
    pathlib.Path(dirs["冷"]).rmdir()
    ok, detail = probe_storage("file", "http://127.0.0.1:1", dirs)
    assert ok is False
    assert "冷=缺目录" in detail
    assert not pathlib.Path(dirs["冷"]).exists()


def test_probe_storage_object_route_unreachable():
    from app.core.probes import probe_storage

    ok, detail = probe_storage("object", "http://127.0.0.1:1")
    assert ok is False
    assert detail.startswith("route=object")
