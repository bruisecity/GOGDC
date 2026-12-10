"""认证插件测试（W8 P1-4）：凭证只来自环境变量名，缺失即「凭证失效」。

呼应设计稿未决项「数据源凭证与配额逐源确认」：每个源独立声明认证方式，
库内只存凭证引用（环境变量名），凭证本身不落库、不进配置。
"""
import pytest

from app.services.sources import ApiKeyAuth, BearerAuth, NoAuth, build_auth
from app.services.sources.auth import AUTH_PLUGINS, AUTH_TYPES, validate_auth_spec
from app.services.usgs import HarvestError


# ---------- 插件行为 ----------


def test_no_auth_injects_nothing():
    plugin = NoAuth()
    assert plugin.headers() == {}
    assert plugin.params() == {}
    assert plugin.name == "none"


def test_bearer_auth_reads_token_from_env(monkeypatch):
    monkeypatch.setenv("DEMO_TOKEN", "  abc123  ")
    plugin = BearerAuth(token_env="DEMO_TOKEN")
    assert plugin.headers() == {"Authorization": "Bearer abc123"}


def test_bearer_auth_supports_custom_header_and_scheme(monkeypatch):
    monkeypatch.setenv("DEMO_TOKEN", "abc123")
    plugin = BearerAuth(token_env="DEMO_TOKEN", header="X-Auth-Token", scheme="Token")
    assert plugin.headers() == {"X-Auth-Token": "Token abc123"}


def test_api_key_auth_uses_custom_header(monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "k-1")
    plugin = ApiKeyAuth(token_env="DEMO_KEY")
    assert plugin.headers() == {"X-Api-Key": "k-1"}


def test_api_key_auth_custom_header(monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "k-1")
    plugin = ApiKeyAuth(token_env="DEMO_KEY", header="X-Key")
    assert plugin.headers() == {"X-Key": "k-1"}


@pytest.mark.parametrize("factory", [lambda: BearerAuth(token_env="ABSENT_TOKEN"),
                                     lambda: ApiKeyAuth(token_env="ABSENT_TOKEN")])
def test_missing_credential_is_credential_failure(monkeypatch, factory):
    monkeypatch.delenv("ABSENT_TOKEN", raising=False)
    plugin = factory()
    with pytest.raises(HarvestError) as exc:
        plugin.headers()
    assert exc.value.failure_class == "凭证失效"
    assert exc.value.retryable is False          # 缺凭证重试无意义
    assert "ABSENT_TOKEN" in exc.value.message   # 报错点名环境变量，便于运维定位


def test_blank_credential_is_credential_failure(monkeypatch):
    monkeypatch.setenv("BLANK_TOKEN", "   ")
    with pytest.raises(HarvestError) as exc:
        BearerAuth(token_env="BLANK_TOKEN").headers()
    assert exc.value.failure_class == "凭证失效"


# ---------- 构造与覆盖 ----------


def test_build_auth_without_spec_is_no_auth():
    assert isinstance(build_auth(None), NoAuth)
    assert isinstance(build_auth({}), NoAuth)
    assert isinstance(build_auth({"type": "none"}), NoAuth)


def test_build_auth_bearer_from_spec(monkeypatch):
    monkeypatch.setenv("SPEC_TOKEN", "t-1")
    plugin = build_auth({"type": "bearer", "token_env": "SPEC_TOKEN"})
    assert isinstance(plugin, BearerAuth)
    assert plugin.headers() == {"Authorization": "Bearer t-1"}


def test_credential_ref_overrides_config_env(monkeypatch):
    """库内 credential_ref（环境变量名）优先于配置文件里的 token_env。"""
    monkeypatch.setenv("CONFIG_TOKEN", "from-config")
    monkeypatch.setenv("DB_REF_TOKEN", "from-db-ref")
    plugin = build_auth({"type": "bearer", "token_env": "CONFIG_TOKEN"}, credential_ref="DB_REF_TOKEN")
    assert plugin.token_env == "DB_REF_TOKEN"
    assert plugin.headers() == {"Authorization": "Bearer from-db-ref"}


def test_credential_ref_points_to_missing_env(monkeypatch):
    monkeypatch.setenv("CONFIG_TOKEN", "from-config")
    monkeypatch.delenv("NOT_SET_REF", raising=False)
    plugin = build_auth({"type": "bearer", "token_env": "CONFIG_TOKEN"}, credential_ref="NOT_SET_REF")
    with pytest.raises(HarvestError) as exc:
        plugin.headers()
    assert exc.value.failure_class == "凭证失效"
    assert "NOT_SET_REF" in exc.value.message


# ---------- 声明校验（配置拼错在启动期暴露） ----------


def test_auth_types_are_registered():
    assert AUTH_TYPES == ("none", "bearer", "api_key")
    assert set(AUTH_PLUGINS) == set(AUTH_TYPES)


@pytest.mark.parametrize(
    "spec, keyword",
    [
        ({"type": "oauth2"}, "类型不支持"),
        ({"type": "none", "token": "明文"}, "未知键"),
        ({"type": "bearer"}, "token_env"),
        ({"type": "api_key"}, "token_env"),
        ("bearer", "必须是对象"),
    ],
)
def test_validate_auth_spec_rejects_bad_declarations(spec, keyword):
    with pytest.raises(ValueError) as exc:
        validate_auth_spec(spec, source="demo")
    assert keyword in str(exc.value)


def test_validate_auth_spec_accepts_none_and_env_names():
    validate_auth_spec(None, source="demo")
    validate_auth_spec({"type": "none"}, source="demo")
    validate_auth_spec({"type": "bearer", "token_env": "DEMO_TOKEN"}, source="demo")
    validate_auth_spec({"type": "api_key", "token_env": "DEMO_KEY", "header": "X-Key"}, source="demo")
