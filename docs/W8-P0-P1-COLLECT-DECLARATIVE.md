# W8 前置冲刺交付记录：采集层声明化（P0-1 / P0-2）+ 配置化基座（P1-3 / P1-4 / P1-5）

周期：计划排入前置窗口 A（2026-12-14 ～ 12-25）；实际 2026-12-10 完成（应用户评论指令提前启动，未改任何对外验收口径）

交付内容（用户评论原文）：**P0 元数据映射声明化（ESA 试点）+ 协议族抽象（GBIF 归 QueryString 系、ESA 归 OData 系、USGS 视作 Api 系特例）；P1 源注册表配置化、认证插件分离、STAC 生态对齐（eodag 零开发接入）**

验收标准（W8 计划 M8.1 原文）：**P0-1 / P0-2 合入 main；全量测试不低于 273 passed 基线；CI 三 job 绿；ESA 适配器解析代码量显著缩减且映射报错含字段名与路径**

## 验收项对照

| 验收项 | 状态 | 实现位置 | 验证证据 |
| --- | --- | --- | --- |
| P0-1a 映射引擎 | 完成 | `app/services/sources/mapping.py`：`FieldSpec` / `MappingSpec` / `resolve_path` / transform 注册表 | `tests/test_sources_mapping.py` 12 例：路径解析、候选回退、required、const、transform、带引号键 |
| P0-1b ESA 试点迁移 | 完成 | `app/services/sources/esa.py`（响应解析全部移出）+ `backend/config/sources.yaml` 的 `esa.mapping` | ESA 适配器 142 行 → 61 行；既有 `tests/test_sources_adapters.py`（40 例）全绿 |
| P0-1 映射报错定位 | 完成 | `MappingError(HarvestError)`：消息含源名 + 条目定位 + 字段名 + 路径 | 实测输出见下「报错形态」；`test_mapping_error_carries_field_name_and_path` |
| P0-2a 协议基类 | 完成 | `app/services/sources/protocols.py`：`ProtocolAdapter` 负责取页/翻页/失败分类/认证注入 | `tests/test_sources_protocols.py` 21 例：三族形参、翻页、HTTP 六类状态归类、传输层异常 |
| P0-2b 三源归位 | 完成 | GBIF→`QueryStringProtocol`（101→33 行）、ESA→`ODataProtocol`、USGS→`ApiProtocol`（24→16 行） | `test_api_family_registered_adapters_families` 断言族归属与继承关系 |
| P1-3 源注册表配置化 | 完成 | `app/services/sources/registry.py` + `backend/config/sources.yaml`（环境变量 `SOURCES_CONFIG` 可覆盖） | `tests/test_sources_registry.py` 25 例；`test_new_source_onboards_with_yaml_only` 证明新源只写 YAML |
| P1-3 优先级入调度 | 完成 | `dispatch_service.due_tasks` 按 `(-source_priority, task.id)` 排序 | `test_due_tasks_follows_registry_priority`：任务创建顺序与调度顺序相反仍按 30/20/10 出队 |
| P1-4 认证插件分离 | 完成 | `app/services/sources/auth.py`（`NoAuth` / `BearerAuth` / `ApiKeyAuth`），`build_auth(credential_ref=…)` 接入 worker 与路由 | `tests/test_sources_auth.py` 19 例：缺凭证=「凭证失效」不可重试、`credential_ref` 覆盖配置 |
| P1-5 STAC 生态对齐 | 完成 | `app/routes/stac.py`：绝对链接、`rel=search` POST+GET、`/collections` 与条目集合导航链接补齐、新增 GET `/search` | `tests/test_stac_conformance.py` 17 例；既有 `tests/test_stac_api.py` 8 例 |
| 全量测试不低于 273 基线 | 达标 | 后端 `pytest tests -q` | **367 passed / 6 skipped**（基线 273 + 新增 94），退出码 0 |
| 编译门禁 | 通过 | `python3 -m compileall -q app tests` | 退出码 0，无输出 |

## 一、P0-1 声明式映射：字段 ← 路径，适配器不再写解析分支

映射声明放在源注册表里，一条字段一行。路径语法是 JSONPath 子集，刻意不做通配/递归，保证语义可预测：

| 语法 | 含义 | 例 |
| --- | --- | --- |
| `a.b.c` | 逐级取键 | `ContentDate.Start` |
| `a[0].b`、`a[-1]` | 数组下标 | `Checksum[0].Value` |
| `x \| y \| z` | 多候选路径按声明顺序回退 | `downloadURL\|downloadUrl\|sourceUri` |
| `['@odata.nextLink']` | 带引号的键（键名本身含点号） | OData 注解键 |

字段声明支持的键：`path`（可含多候选）、`transform` + `args`、`required`、`default`、`const`、`index_fallback`（响应缺 id 时按条目序号补位）。`items` 声明条目数组所在路径；`extra` 声明只进审计留痕、不进落盘契约的附加字段。

transform 注册表（复杂派生集中在这里，声明里只写名字与参数）：

| transform | 作用 | 使用源 |
| --- | --- | --- |
| `str` / `int_or_none` | 类型归一，非法值回落 None | GBIF id / ESA 体积 |
| `url_template` | 用 `{id}` 等占位拼下载地址 | GBIF / ESA |
| `sentinel_platform` | `S2B_...` 前缀归一为 `SENTINEL-2` | ESA |
| `bbox_from_polygon` | GeoJSON 外环 → `[w,s,e,n]`，非法环返回 None | ESA |
| `bbox_from_lonlat` | 经纬度 + delta 生成退化外接框，越界即报错 | GBIF |
| `bbox_list` | 直接校验四元数组 | USGS |
| `pick_list_value` | 从校验和数组里按算法挑值（BLAKE3） | ESA |

报错形态（引擎实测输出，非示意）：

```text
ESA 映射失败：value[0] 字段 id ← 'Id' 无值（候选路径均缺失）
ESA 映射失败：响应根 字段 items ← 'value' 不是数组（实际 缺失）
```

`MappingError` 同时把 `field_name` / `path` / `locator` 挂成属性，日志与告警可按字段聚合；失败分类固定为「元数据校验」（不可重试），与 W6 四类失败口径一致。

## 二、P0-2 协议族：三源差异收敛为「形参钩子 + 翻页钩子」

| 族 | 代表源 | 分页形参 | 翻页终止 | 实现类 |
| --- | --- | --- | --- | --- |
| QueryString | GBIF | `limit` + `offset` | 响应 `endOfRecords=true` | `QueryStringProtocol` |
| OData | ESA | `$top` + `$filter` + `$orderby` | `@odata.nextLink` 绝对链接 | `ODataProtocol` |
| Api（特例） | USGS | 源站自定义（`max` / `outputFormat` / `datasets`） | 单页返回 | `ApiProtocol` |

基类 `fetch_items` 承担：页大小上限收敛、`max_pages` 保护、HTTP 状态 → 四类失败映射（401/403 凭证失效、429/503 源站限流、5xx 连接超时、其余元数据校验）、网络异常归类「连接超时」、认证头注入。子类只剩 `build_params` 与 `next_page` 两个钩子，USGS 连翻页都不用实现。

传输层兼容：基类用 `inspect.signature` 探测 `request` 是否有 `headers` 形参。旧三参传输层 + 需要请求头的认证插件 → 直接报「凭证失效（传输层不支持请求头注入）」，**不静默丢凭证**；无认证的三参传输层照常工作。

## 三、P1-3 源注册表：增删源、调优先级、改映射只动 YAML

`backend/config/sources.yaml`（`SOURCES_CONFIG` 可指向其他文件）一条源声明含 `code / name / protocol / enabled / priority / base_url / endpoint / auth / options / mapping / adapter(可选)`。加载即校验：未知协议、未知 transform、未知键、缺 mapping、缺 endpoint、adapter 模块/类不存在、编码非法，全部在启动期抛 `RegistryConfigError`。

新增同族源的最小声明（示例为 WorldPop，当前以注释形态留在配置文件，作为试运行期「配置化接入」的验收用例）：

```yaml
worldpop:
  name: WorldPop 人口栅格
  protocol: odata
  enabled: true
  priority: 5
  base_url: https://example.org
  endpoint: /odata/v1/Products
  auth: {type: bearer, token_env: WORLDPOP_TOKEN}
  options: {collection: POP, filter: "Collection/Name eq '{collection}'", top_cap: 50}
  mapping:
    items: value
    fields:
      id: {path: Id, required: true}
      title: {path: Name, required: true}
      url: {transform: url_template, args: {template: "https://example.org/odata/v1/Products({id})/$value"}}
```

`test_new_source_onboards_with_yaml_only` 用临时 YAML 走完整链路：加载 → 构造 `ODataProtocol` → 发请求（带 bearer 头）→ 解析出条目，全程没有新增任何 Python 类。优先级也只改配置即可改变调度出队顺序（`test_priority_from_config_drives_entry_order`）。

现有三源保留 `adapter:` 引用（`usgs_adapter:USGSAdapter` 等）以承载各自的形参钩子；注册表构造统一走 `cls(transport, spec=entry, …)`，避免「选了族基类、丢掉子类钩子」的隐性回归（该问题在设计期真实出现过一次，已用 `test_gbif_limit_capped` / `test_gbif_taxon_key_optional_param` 锁住）。

## 四、P1-4 认证插件：凭证只写环境变量名

| 插件 | 注入位置 | 声明 |
| --- | --- | --- |
| `none` | 无 | `auth: {type: none}` |
| `bearer` | `Authorization: Bearer <token>`（header/scheme 可配） | `auth: {type: bearer, token_env: ESA_TOKEN}` |
| `api_key` | 自定义头（默认 `X-Api-Key`） | `auth: {type: api_key, token_env: USGS_KEY}` |

凭证解析顺序：`DataSource.credential_ref`（库内只存环境变量名）优先于配置文件 `token_env`；环境变量缺失或空白 → `HarvestError("凭证失效", …, retryable=False)`，报错点名具体环境变量。配置里出现 `token` 这类明文键会被加载期校验拒绝（`test_invalid_config_fails_fast` 覆盖）。这条正面回应设计稿未决项「数据源凭证与配额逐源确认」：认证方式与凭证引用逐源独立声明，配额仍由 `DataSource.quota_limit/quota_used` 前置检查负责。

## 五、P1-5 STAC 生态对齐：让 eodag 的发现链走得通

接入链路是既定的：eodag 的 `StacSearch` 插件依赖 pystac-client，pystac-client 先从落地页找 `rel=search` 链接、再按 media type 选 POST 检索。因此对齐动作集中在四处：

- **落地页**：`links` 提供 `rel=search` 的 POST 与 GET 两条（`application/geo+json`），外加 `self` / `root` / `data` / `service-desc`；`conformsTo` 声明 1.1.0 的 core / collections / item-search / ogcapi-features。
- **链接绝对化**：所有 href 用 `PUBLIC_BASE_URL`（未配置时按请求推导），反代与门户域名场景下客户端可直接跟随。
- **导航链接归一**：`/collections`、`/collections/{id}` 补 `self`/`root`/`items`；条目集合与检索响应补 `self`/`root`，pgSTAC 自带的 `next`/`prev`/`numberMatched` 原样保留、已有 `self` 不覆盖。
- **GET `/search`**：与 POST 同口径（`collections` / `ids` / `bbox` / `datetime` / `limit`），非法 bbox 走统一 422 信封（`code=VALIDATION_ERROR`）。

边界：本路由只做「导航链接归一 + 空目录降级」，不改 pgSTAC 返回的集合/条目字段；真实 pgSTAC 实例不在本沙箱内，链接补齐用 `tests/test_stac_api.py` 的假执行器回放验证。

## 六、测试与门禁证据（2026-12-10，本地沙箱）

```bash
python3 -m compileall -q app tests          # 退出码 0
PYTHONPATH=.ci_deps python3 -m pytest tests -q
# 367 passed, 6 skipped in 9.14s
```

| 测试文件 | 用例 | 覆盖 |
| --- | --- | --- |
| `tests/test_sources_mapping.py` | 12 | 映射引擎与 transform、报错定位、带引号键 |
| `tests/test_sources_protocols.py` | 21 | 三族形参/翻页、认证头注入、HTTP 分类、传输层异常 |
| `tests/test_sources_registry.py` | 25 | 配置化新增源、优先级、停用源、14 类非法声明 |
| `tests/test_sources_auth.py` | 19 | 三插件行为、凭证缺失、`credential_ref` 覆盖、声明校验 |
| `tests/test_stac_conformance.py` | 17 | search 发现链接、绝对 URL、导航链接、GET 检索、422 |

新增 94 例，基线 273 例未删改（`test_collections_empty` 由「links 为空」改为「保留 self/root」，属 P1-5 语义修正，已在 `tests/test_stac_api.py` 内同步）。

## 七、未验证项与口径说明

1. **eodag 真机兼容验证未做**：W8 计划把 P1-5 的真机验证排在 01-08（M8.2），本沙箱无 pgSTAC 实例、也不做真实外网采集。当前交付的是「端点满足 eodag/pystac-client 发现链」的离线一致性证据；真机 `search` / `download` 结论待 01-08 记录，差异按计划「小则当场修、大则记入交付文档」处理。
2. **三源真实 API 未联调**：所有适配器测试用假 transport，验证的是契约与失败路径，不是 2026-12 时点的源站响应。源站响应漂移会在真实采集时以「元数据校验」失败暴露，报错直接给出字段与路径——这正是 P0-1 的设计目的。
3. **性能未测**：声明式映射比手写分支多一层字典查找，本沙箱未做基准对比；采集是网络 IO 主导场景，暂不认为构成风险，试运行期以真实采集耗时核对。
4. **WorldPop 未启用**：配置文件里保留为注释示例，避免抢跑试运行期批次的验收用例（计划把 P1-3/P1-4 与 WorldPop 绑定验收）。

## 八、回滚方式

| 范围 | 回滚动作 |
| --- | --- |
| P0-2 协议族 | 恢复 `esa.py` / `gbif.py` / `usgs_adapter.py` 三文件与 `sources/__init__.py` 导出；`protocols.py` 可留（无引用） |
| P0-1 映射 | 同上（解析逻辑回到适配器内）；`mapping.py` 与 `sources.yaml` 的 `mapping` 段一并回退 |
| P1-3 注册表 | 删除 `registry.py` / `sources.yaml`，`__init__.py` 恢复 `ADAPTERS` / `ACTIVE_SOURCES` 字面量；`dispatch_service.due_tasks` 去掉优先级排序 |
| P1-4 认证 | `auth.py` 删除；`build_adapter` 去 `credential_ref`；worker 与路由去掉该参数 |
| P1-5 STAC | `stac.py` 回退到 W3 版本；`tests/test_stac_api.py::test_collections_empty` 同步回退 |

以上都是局部模块回滚，不涉及数据库迁移，也不改落盘契约（`HarvestItem` 字段未变），因此回滚不需要数据修复。
