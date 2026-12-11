"""存储架构配置测试（W10：路线 + 三档目录映射 + 落点自检）。

覆盖点：
- 仓库内 storage.yaml 的默认映射（本地磁盘三档目录 / 三档逻辑桶名）；
- 相对路径拼 root、绝对路径单档独立挂盘；
- 环境变量覆盖（路线 / 根目录 / 单档目录 / 对象端点与桶名）与来源标注；
- 配置缺失 / 非法 / 映射不完整的报错（宁可起不来，不静默兜底）；
- storage_check 的 --ensure/--probe 行为与失败上报。
"""
from __future__ import annotations

import pathlib
from textwrap import dedent

import pytest

from app.config import settings
from app.core.storage_config import (
    StorageConfigError,
    default_config_path,
    load_storage_config,
)
from app.services.storage import BlobStoreError

BASE_YAML = dedent(
    """\
    version: 1
    route: local
    buckets:
      热: hot-b
      温: warm-b
      冷: cold-b
    local:
      root: ./data
      dirs:
        热: hot
        温: warm
        冷: cold
    object:
      endpoint: http://rgw.internal:8080
      region: cn-north-1
      access_key_env: MY_AK
      secret_key_env: MY_SK
    """
)


def _write(tmp_path, text: str = BASE_YAML):
    path = tmp_path / "storage.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# ---- 仓库内默认配置 ----

def test_repo_config_maps_three_tier_dirs():
    cfg = load_storage_config(environ={})
    assert cfg.route == "file"  # local 归一为 file
    assert cfg.route_source == "config"
    assert cfg.config_path == str(default_config_path())
    assert cfg.tier_dirs == {
        "热": "var/storage/hot",
        "温": "var/storage/warm",
        "冷": "var/storage/cold",
    }
    assert cfg.buckets == {"热": "geodata-hot", "温": "geodata-warm", "冷": "geodata-cold"}
    assert cfg.access_key_env == "S3_ACCESS_KEY"
    assert cfg.secret_key_env == "S3_SECRET_KEY"


def test_settings_use_config_file_not_three_env_vars():
    assert settings.storage_route == "file"
    assert settings.storage_config_path == str(default_config_path())
    assert settings.storage_dir.endswith("hot")
    assert settings.storage_warm_dir.endswith("warm")
    assert settings.storage_cold_dir.endswith("cold")
    assert settings.s3_buckets["温"] == "geodata-warm"
    assert settings.s3_access_key_env == "S3_ACCESS_KEY"


# ---- 路径映射 ----

def test_absolute_tier_dir_skips_root(tmp_path):
    text = BASE_YAML.replace("    冷: cold", "    冷: /mnt/hdd/cold")
    cfg = load_storage_config(_write(tmp_path, text), environ={})
    assert cfg.tier_dirs["热"] == "data/hot"
    assert cfg.tier_dirs["冷"] == "/mnt/hdd/cold"


def test_env_root_relocates_relative_dirs(tmp_path):
    cfg = load_storage_config(_write(tmp_path), {"STORAGE_ROOT": "/srv/geo"})
    assert cfg.tier_dirs == {
        "热": "/srv/geo/hot",
        "温": "/srv/geo/warm",
        "冷": "/srv/geo/cold",
    }
    assert cfg.tiers["热"].directory_source == "env:STORAGE_ROOT"


def test_per_tier_env_override_wins(tmp_path):
    cfg = load_storage_config(
        _write(tmp_path), {"STORAGE_ROOT": "/srv/geo", "STORAGE_COLD_DIR": "/archive/cold"}
    )
    assert cfg.tier_dirs["冷"] == "/archive/cold"
    assert cfg.tiers["冷"].directory_source == "env:STORAGE_COLD_DIR"
    assert cfg.tier_dirs["热"] == "/srv/geo/hot"


# ---- 路线与对象存储 ----

def test_route_alias_file_is_local(tmp_path):
    cfg = load_storage_config(_write(tmp_path, BASE_YAML.replace("route: local", "route: file")))
    assert cfg.route == "file"


def test_env_route_switch_to_object(tmp_path):
    cfg = load_storage_config(
        _write(tmp_path),
        {
            "STORAGE_ROUTE": "object",
            "S3_ENDPOINT": "https://rgw.prod.example:8080",
            "S3_BUCKET": "prod-hot",
        },
    )
    assert cfg.route == "object" and cfg.route_source == "env:STORAGE_ROUTE"
    assert cfg.tier_dirs == {}  # object 路线不产出本地目录
    assert cfg.endpoint == "https://rgw.prod.example:8080"
    assert cfg.buckets["热"] == "prod-hot"
    assert cfg.tiers["热"].bucket_source == "env:S3_BUCKET"
    assert cfg.buckets["冷"] == "cold-b"  # 未覆盖的档沿用配置


# ---- 非法配置必须 fail-fast ----

def test_missing_config_file_raises(tmp_path):
    with pytest.raises(StorageConfigError, match="配置文件不存在"):
        load_storage_config(tmp_path / "nope.yaml", environ={})


def test_malformed_yaml_raises(tmp_path):
    with pytest.raises(StorageConfigError, match="YAML"):
        load_storage_config(_write(tmp_path, "version: 1\nroute: [local\n"), environ={})


def test_version_must_be_one(tmp_path):
    with pytest.raises(StorageConfigError, match="version"):
        load_storage_config(_write(tmp_path, BASE_YAML.replace("version: 1", "version: 2")))


def test_missing_tier_dir_raises(tmp_path):
    text = BASE_YAML.replace("    冷: cold\n", "")
    with pytest.raises(StorageConfigError, match="local.dirs"):
        load_storage_config(_write(tmp_path, text), environ={})


def test_missing_bucket_raises(tmp_path):
    text = BASE_YAML.replace("  冷: cold-b\n", "")
    with pytest.raises(StorageConfigError, match="buckets"):
        load_storage_config(_write(tmp_path, text), environ={})


def test_object_route_requires_http_endpoint(tmp_path):
    text = BASE_YAML.replace("endpoint: http://rgw.internal:8080", "endpoint: rgw.internal")
    with pytest.raises(StorageConfigError, match="endpoint"):
        load_storage_config(_write(tmp_path, text), environ={"STORAGE_ROUTE": "object"})


def test_unknown_route_raises(tmp_path):
    with pytest.raises(StorageConfigError, match="未知存储路线"):
        load_storage_config(_write(tmp_path), environ={"STORAGE_ROUTE": "tape"})


# ---- storage_check CLI ----

def _patch_settings(monkeypatch, cfg):
    monkeypatch.setattr(settings, "storage_route", cfg.route)
    monkeypatch.setattr(settings, "storage_route_source", cfg.route_source)
    monkeypatch.setattr(settings, "storage_tier_dirs", cfg.tier_dirs)
    monkeypatch.setattr(settings, "storage_config", cfg)
    monkeypatch.setattr(settings, "storage_config_path", cfg.config_path)
    monkeypatch.setattr(settings, "s3_buckets", cfg.buckets)


def test_storage_check_ensure_then_probe(tmp_path, monkeypatch, capsys):
    from app.tools import storage_check

    cfg = load_storage_config(_write(tmp_path), {"STORAGE_ROOT": str(tmp_path / "data")})
    _patch_settings(monkeypatch, cfg)

    assert storage_check.main(["--ensure", "--probe"]) == 0
    out = capsys.readouterr().out
    assert "路线：file" in out and "RESULT: PASS" in out
    for directory in cfg.tier_dirs.values():
        path = pathlib.Path(directory)
        assert path.is_dir()
        assert not list(path.rglob("*.bin"))  # 探针对象用完即删


def test_storage_check_reports_unwritable_tier(tmp_path, monkeypatch, capsys):
    from app.tools import storage_check

    cfg = load_storage_config(_write(tmp_path), {"STORAGE_ROOT": str(tmp_path / "data")})
    _patch_settings(monkeypatch, cfg)
    real = storage_check.default_store

    def fake_store(tier):
        if tier == "冷":
            raise BlobStoreError("冷档只读（模拟）")
        return real(tier)

    monkeypatch.setattr(storage_check, "default_store", fake_store)
    assert storage_check.main(["--probe"]) == 1
    out = capsys.readouterr().out
    assert "RESULT: FAIL" in out and "冷" in out
