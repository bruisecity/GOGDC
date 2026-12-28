# HANDOFF — GOGDC 项目交接说明

> 更新时间：2026-12-27。面向后续接手的开发者 / agent：一页看懂当前状态、下一步、坑与卡点。
> 排期与验收依据：课题技术设计文档（飞书云文档《Geodata（GOGDC）平台轻量技术设计框架与垂直切片排期》，课题内部文档，不在本仓库）；各周工程细节见 `docs/W1..W7` 文档。

## 一、项目一句话

全球开放地理空间数据收储平台（课题 2025YFE02115）：多源开放数据采集（USGS/ESA/GBIF）→ 汇聚节点落地 → 安全检测 → pgSTAC 编目 → 热/温/冷分级存储 → 门户检索下载 + 数据中台八面板管理。8 周排期（2026-11-23 起，2027-01-15 收口），W3/W7/W8 为对外汇报里程碑。

## 二、当前状态（截至 2026-12-10）

- **W1–W7 全部交付完成**，实际进度大幅超前于设计文档排期日历（W7 排期在 2027-01-04–01-08，实际 2026-11-26 已收口且 CI 绿）。
- **W8 前置冲刺（P0-1 / P0-2 / P1-3 / P1-4 / P1-5）已完成**：采集层声明式映射 + 协议族抽象 + 源注册表配置化 + 认证插件分离 + STAC 生态对齐。详见 `docs/W8-P0-P1-COLLECT-DECLARATIVE.md`。
- 远端 `main` 已包含本轮变更（提交以 `git log -1` 为准），CI 三 job（backend / frontend / migrate-smoke）全绿。
- **W9 发布手册已固化**：`docs/W9-DEPLOY-RUNBOOK.md`——发布前检查表、逐步判据、故障处置、升级回滚与 18 条注意事项；`deploy/README.md` 已指向该手册。
- **W9 首跑（真实 Docker 栈）已跑两轮，卡点均已回填**：① 第一轮卡在 `docker compose build` 的 `DeadlineExceeded`（发布机到 `registry-1.docker.io` 出网超时，非代码问题）→ 手册补「镜像可得」检查项、首跑脚本改为 build 前逐镜像预取；② 第二轮预取正常（docker.io / ghcr.io 均通），仅 `minio/minio:latest` 拉不到（`manifest unknown`，上游已停止分发社区镜像；同批其余五张镜像全部成功）。
- **W10 存储架构调整（2026-12-11）：MinIO 技术栈判定为不可沿用**。不再换社区分支续命，`docker-compose.yml` 移除对象存储服务（6 个服务：db / redis / api / worker / beat / portal），dev / 联调改为**本地磁盘三档目录 + 配置文件映射**：`backend/config/storage.yaml`（version 1）声明 `route`、三档逻辑桶名、`local.root` 与 `local.dirs`（值可相对拼 root、也可绝对路径单独挂盘），关到 `storage_hot` / `storage_warm` / `storage_cold` 三个命名卷。优先级为环境变量（凭据 / 临时覆盖）> 文件 > 内置默认。生效映射与三档可写性统一由 `python -m app.tools.storage_check`（`--ensure` / `--probe`）打印与自检，`deploy/deploy.sh bootstrap` 与 `deploy/healthcheck.sh` 共用同一入口；生产仍走 `object` 路线接 Ceph RGW（凭据只写环境变量名，不落配置文件）。**发布机侧下一轮实测待补**（S2 之后的真机行为本地无法验证）。
- **第三轮首跑（2026-12-11）：S0–S4 全绿，卡在 S5**。S0–S4 实测通过：S0 静态/运行时自检、S1 五镜像本地已有、S2 db+redis 就绪、S3 迁移 exit 0（16 张业务表）、S4 三档落点 `storage_check` 写读删全 ok、`storage.yaml 含三档映射声明` PASS；S5 `docker compose up -d api worker beat portal` 失败于 `Bind for 0.0.0.0:8000 failed: port is already allocated`（宿主机端口冲突，非代码）。处置：`API_PORT` / `PORTAL_PORT` 参数化（容器内部端口不变），首跑脚本 S0 新增端口前置检查——被非本项目容器占用即 FAIL 并给出 `API_PORT=8010 PORTAL_PORT=4183` 重跑命令，占用者是本项目旧容器只 WARN；巡检与 deploy.sh 探活地址跟随该端口。`PASS 32 / WARN 4 / SKIP 2 / FAIL 1`。
- **端口冲突的最终处置（2026-12-11，发布机实测 Portainer EE 占用 8000）**：默认宿主端口改为**api 8010 / portal 4183**（`docker-compose.yml` 里 `${API_PORT:-8010}:8000` / `${PORTAL_PORT:-4183}:80`，容器内部端口与 nginx 反代目标 `api:8000` 不变）；`PUBLIC_BASE_URL`、`deploy.sh`/`healthcheck.sh` 探活地址、`env.prod.example`、手册与 README 的内外端口口径已同步。**S5 之后仍未实测**（等下一轮真机）。
- **W9 首跑已通过（2026-12-11，第 5 轮）**：`deploy/healthcheck.sh` → `巡检结果: 11/11 项通过，0 项故障` / `RESULT: PASS`（当时 11 项口径）；六容器全 running，宿主端口 api=8010 / portal=4183；三档存储映射实测 `route=file`、`热/温/冷 → /data/{hot,warm,cold}`，`storage_check` 写读删 `RESULT: PASS`。四轮卡点与回填证据已整理进手册新增的第 10 节「首跑记录」（构建超时 → MinIO 不可沿用 → 8000 端口被 Portainer 占 → worker/beat 缺 `packaging`）。第 6 轮暴露 S8 门户反代 502（nginx 缓存 api 旧 IP，api 重建换 IP 触发）→ `frontend/nginx.conf` 改 `resolver 127.0.0.11 valid=10s` + 变量式 `proxy_pass`（实测路径/查询串原样透传），巡检升到 12 项并新增 `portal 反代 /api` 探活。**但该探活默认打 `/api/healthz`，而 api 侧只有 `/healthz`、从无 `/api/healthz` 路由 → 该项恒 404，12/12 从未真正跑绿（2026-12-27 新环境实测 11/12，见本节 2026-12-27 条）。**当轮未测项（crontab、`pg_dump` 异机、pystac-client 外部检索、备份/压测）已在下一轮补齐，见下条。
- **STAC 外部检索 + 备份/压测演练已执行（2026-12-11，沙箱内可复现环境）**：`backend/scripts/stac_external_search.py`（新增，pystac-client 四段式探活）跑到本服务 `PASS(空目录) exit 5`、跑到公开 Earth Search `PASS exit 0 / 3 items`；过程中发现并修复真实互操作缺陷——`/stac/v1` 只声明 1.1.0 一致性 URI，而 pystac-client 0.8.6 / 0.9.0 的 `ITEM_SEARCH` 正则只匹配 `v1.0.*`，任何 `Client.search()` 都抛 `DoesNotConformTo`，已双声明 v1.0.0 并加回归用例。备份：`scripts/backup_drill.sh` 支持 `STORAGE_MODE=compose|dir`（W10 命名卷经 `docker compose exec -T api tar` 流式取档），`dir` 模式真目录 PASS、`compose` 模式桩验证 PASS；`backend/scripts/backup/backup_restore_drill.sh` 在**沙箱 pgserver PostgreSQL 16.2** 上 PASS（14 张业务表 / 6 行 / 27258 字节 dump / DDL 14·14 复原）并做负向对照 exit 1。压测：检索 `200 请求 / 并发 8` → `p50 7.43 / p95 21.74 / p99 37.38 ms`、0 错误；下载 `16 worker / 10s / 4 MiB` → `849 次成功 / 356.1 MB/s`、0 错误。复跑中还修了 `scripts/backup_drill.sh` 两处会导致结论失真的缺陷（相对 `BACKUP_DIR` 下清单路径失效误报「备份不可用」；缺失存储档被静默跳过仍报通过，现默认 exit 6 需 `ALLOW_MISSING_TIERS=1` 显式放行），并补 3 条脚本回归用例。完整数字与口径限制见 `docs/W9-DEPLOY-RUNBOOK.md` §11。
- 尚未实测：crontab 装机与日志轮转、`pg_dump` 与 tar 产物异机留存、真实命名卷上的 compose 取流、发布机网络/对象存储下的压测数字、有真实采集数据后的 STAC 资产下载（`--require-items`）、真实 `pgSTAC_DSN` 下的破坏性库演练（2026-12-28 首跑止于客户端缺失，见下条）、Ceph RGW 生产接入。
- **STAC 外部检索门禁在真机推进到数据层（2026-12-14 / 15）**：首跑 `/stac/v1` 只声明 `v1.1.0` 一致性 URI，pystac-client 0.8.x 在 `Client.search()` 之前就抛 `DoesNotConformTo: ITEM_SEARCH`（前置还有 `COLLECTIONS, FEATURES` 不符合、退化为 pystac 爬），drill 在 `[2/4]` 之后直接 `[FAIL] 检索失败`、`EXIT=1`。把 `v1.0.0` 双声明合入 `main`、重建 api 后真机复跑：`[2/4]` 打开成功、`[3/4]` 返回 `type=FeatureCollection`、178ms——**客户端互操作层已在真机收敛**，阻断点转为数据侧：`collections=0` / 条目=0，`--require-items` 报 `FAIL —— --require-items 但目录为空`（exit 1，`FAIL_EMPTY`）。四段原文 + `echo $?`=0 已归档（2026-12-15）：`[3/4]` `type=FeatureCollection` 10 条 / 180ms、`[4/4]` 资产 5/5 `HTTP 200 (GET) OK`、无 FAIL 行；`HEAD` 405 时脚本按设计退化 `Range GET bytes=0-0`。**本项已从「尚未实测」清单移出，客户端检索 + 资产下载在真机闭环。**
- **发布机破坏性库演练首跑被环境阻断（2026-12-28 09:15 UTC，库 `geodata`）**：宿主无 `psql` / `pg_dump`，`backup_restore_drill.sh` 在 `[1/5]` 首条 `psql` 即 `command not found`（**EXIT=127**）；改「进 db 容器跑」后预检报 `exit 4`，属**预检脚本自身 bug**（`server_version` 为 `17.12 (Debian 17.12-1.pgdg13+1)` 含空格，单次 `read` 拆错位），已修为逐字段查询 + `split_part(...,' ',1)`。同轮取得真机事实：引擎 **PostgreSQL 17.12（Debian 17.12-1.pgdg13+1）**、容器内 `pg_dump` 17.12（同大版本）、`ghcr.io/stac-utils/pgstac:latest` tag 未锁。**两次首跑都没进到 `[3/5]` 的 DROP**（业务表未被触碰），正演练 + 负向对照仍待执行，路径见 W9 §11.2.1；演练脚本已加客户端缺失前置检查（缺客户端 → exit 1 + 容器内跑法，不再 127）。
- **新环境首轮巡检 11/12：`portal 反代 /api` 恒 404，是探活路径错、不是部署故障（2026-12-27）**：`bash deploy/healthcheck.sh` 实测 `[FAIL] portal 反代 /api — curl: (22) The requested URL returned error: 404` / `巡检结果: 11/12 项通过，1 项故障` / `RESULT: FAIL` / `EXIT=1`；同一时刻 api 日志里该请求为 `GET /api/healthz HTTP/1.1 404`——路径经门户反代原样到达 api，说明反代链路正常、只是 api 没有这个路由。处置：api 侧加 `/api/healthz` 别名（与 `/healthz` 同口径）+ `tests/test_health.py` 守卫用例，重建 api 后复跑巡检应转 `12/12`；**12/12 的真机复跑证据待补**（此前可查的真机记录只有第 5 轮 `11/11`）。

- 测试基线：后端 **394 passed / 6 skipped**（390 基线 + 1 条 pystac-client 一致性回归 + 3 条备份演练脚本回归）；前端单测 + vite build 通过。
- 仓库无未推送改动；`.gitignore` 已覆盖 `backend/var/`、`frontend/dist/` 运行产物。

## 三、已完成内容（按周）

| 周 | 交付 | 关键证据 |
| --- | --- | --- |
| W1 | 仓库骨架、FastAPI 基座、docker-compose（六服务，W10 起无对象存储容器）、三 job CI | `/healthz` 探活；Hello 接口可部署 |
| W2 | 数据层基座：Alembic 迁移、RBAC（5 角色×8 资源）、认证、USGS 单源采集上半程 | STAC API 空响应可查；登录鉴权可用 |
| W3 | 切片 0 下半程：pgSTAC 编目、`/stac/v1` 目录检索、下载链路 | 一条 USGS 数据从采集到可检索可下载（端到端闭环） |
| W4 | 安全检测流水线（四类规则）、隔离区（处置五步状态机）、审计日志、门户前端（React+Vite） | 不合格数据进隔离区；审计可查 |
| W5 | 热/温/冷存储分层、生命周期迁移、容量水位告警（webhook 多路送达+重试）、Ceph RGW 联调 | 水位告警可达；3-2-1 备份演练预案 |
| W6 | 多源扩展（ESA/GBIF）、Celery beat 周期派发、cron+限流时段、失败四分类、源健康度 | 多源并行采集稳定运行 |
| W7 | 中台前四面板接真实 `/api/console/*`、压测、备份恢复演练 CI 门禁 | P95 39.84ms / 下载并发 16 / 演练 PASS；详见 `docs/W7-CONSOLE-PERF-BACKUP.md` |
| W8 前置 | P0-1 声明式映射（ESA 试点）、P0-2 协议族（GBIF/OData/USGS-Api）、P1-3 源注册表、P1-4 认证插件、P1-5 STAC 对齐 | ESA 适配器 142→61 行；`config/sources.yaml` 增源不改代码；367 passed；详见 `docs/W8-P0-P1-COLLECT-DECLARATIVE.md` |

**W7 之外的补充交付**（应用户评论追加）：

- `deploy/`：部署指南 README + 一键编排 `deploy.sh`（infra→migrate→bootstrap→app→verify）+ 生产环境变量样例 `env.prod.example`。
- `docs/W9-DEPLOY-RUNBOOK.md`：W9 发布手册（发布前检查表 / 逐步判据 / 后置验证 / 故障处置 / 升级回滚 / 变量与数据源附录）。
- `deploy/healthcheck.sh` + `healthcheck.crontab`：部署环境每日健康巡检（12 项）与故障告警，告警通道复用 W5 的 `ALERT_WEBHOOK_*` 语义（多路、逐路指数退避重试、2xx 成功、未配置仅日志兜底）。
- 采集调度流程已沉淀为可复用技能（multigeodata-harvest-dispatch，agent 侧资产，不在仓库）。

## 四、下一步计划

**W8 前置冲刺已完成，剩余为主线三项**（采集层改造已收口，01-04 起冻结重构类改动）：

- **P1-5 真机兼容验证**（计划 01-08）：在验证环境装 eodag / pystac-client，按其 StacSearch 配置指向 `/stac/v1` 跑一次 search + download，结论记入 W8 交付文档；**已于 2026-12-15 在发布机完成真机验证**：pystac-client `open` + `search` 通过（`FeatureCollection` 10 条 / 180ms），`[4/4]` 资产 5/5 GET 200，`stac_external_search.py --require-items` exit 0（证据见 §二）。
- **试运行期批次 1**：启用 `config/sources.yaml` 里以注释留存的 WorldPop 声明，作为「配置化接入不写代码」的第一个验收用例；同时逐源确认凭证与配额。


**W8（设计文档排期 2027-01-11–01/15）——最后一个交付周**：

1. 中台八面板接完：编目 / 存储 / 权限审计 / 系统设置四面板接真实 API，替换剩余 DEMO 数据路径（前四面板 W7 已完成）。
2. 权限审计面板筛选与表格真实联动（设计稿遗留任务）。
3. 安全基线核查 8 项做成定时任务，核查结果入中台面板。
4. 文档补齐 + 验收演示 → 转试运行。
5. 验收标准：八面板无演示标注残留；权限审计筛选真实联动；验收演示通过。

**W8 之前建议先处理的验证欠账**（不在排期里但影响验收成色）：

- 压测数字（P95 39.84ms、并发 16）是 SQLite+LocalBlobStore 本地口径，只验证 API 层时延预算；**千万级 pgSTAC（设计口径 8,327,144 条 / 1,536 TB）下的 P95 < 1 秒需在真实规模环境复测**。
- `deploy.sh` 与 `healthcheck.sh` 只做过 `bash -n` + 桩环境端到端（13/13 断言），**未在真实 docker 栈首跑**；W9 首跑脚本已在真实主机跑了两轮但都止步 S1（出网 / 镜像），S2 之后的步骤仍待实测。
- compose 内 pgstac 镜像当前用 `latest`，生产前按 `deploy/README.md` 第 4 节锁定具体小版本 tag。

## 五、踩过的坑（按严重度）

1. **pgstac 镜像 search_path 劫持（W7 发现并根治的存量缺陷，最重要）**：`ghcr.io/stac-utils/pgstac` 把数据库级 `search_path` 设为 `pgstac, public`，W2 起 Alembic 全部未限定 schema 的 DDL 静默落进 pgstac schema，旧 CI 检查被 postgis 的 `spatial_ref_sys`（public 里的扩展成员表）掩护而漏报。修复三层：迁移内 `SET search_path TO public` + `migrations/env.py` 的 `connect_args={"options":"-csearch_path=public"}`（**不能写进 DATABASE_URL**，`%` 编码触发 psycopg conninfo 插值错误）+ CI 防回归门禁（`public.role` 存在性断言）。**教训：凡第三方 PG 镜像先查其 ALTER DATABASE search_path；schema 归属要有显式断言。**
2. **备份演练口径（迭代 4 版才绿）**：`--schema=public` 全量 pg_dump 会带出 `CREATE SCHEMA public`（恢复冲突①）和 pgstac 在 public 的辅助函数 `pgstac_admin_owns`（恢复冲突②）；最终改为**业务表白名单 dump**（`--table=public.<t>` 逐一列举，与「灾难只删业务表」同口径）。业务表定义：public 下非 pg_depend `deptype='e'` 的普通表。
3. **沙箱 git push 不稳**：git-over-HTTPS 经开发代理频繁 502/TLS 断连；改用 GitHub Git Data API（建 tree→commit→PATCH ref）推送并逐 blob 校验。注意：这是**开发沙箱代理环境特有**问题，正常网络下 `git push` 无碍。另外 `git fetch` 失败时 `origin/main` 是 stale ref，此时 `git reset --hard origin/main` 会把分支砸回旧位置——fetch 失败就别 reset，先经 API 确认远端真实 HEAD。
4. **SQLite 压测并发**：FastAPI 多线程共享 StaticPool 单连接会报 `database is locked` / `cannot start a transaction within a transaction`；文件库要 `pool_size+max_overflow`、`check_same_thread=False`、WAL、`busy_timeout`。
5. **bash `set -u` 空数组**：`"${arr[@]:-}"` 会产生一个空字符串参数；用 `${arr[@]+"${arr[@]}"}`。另一坑：`${var:-"a b c"}` 的引号被保留不分词，需先赋值再无引号展开。
6. **后台进程**：沙箱内 nohup 后台进程会阻塞命令直到超时，须用「启动→探活→测→杀」一次性脚本模式；`pkill -f <脚本名>` 会匹配到自身 shell 命令行误杀会话。
7. **中文文件写坏**：某些文件写入工具会损坏 UTF-8 中文，写仓库文件统一用 `python3 + io.open(..., encoding="utf-8")`。

8. **pystac-client 的一致性匹配只认 `v1.0.x`，而且 drill 的 `[1/4]` 不能当修复判据（2026-12-14 真机复现）**：`/stac/v1` 只声明 `v1.1.0` 时，`Client.search()` 在发请求之前就抛 `DoesNotConformTo: ITEM_SEARCH`（`COLLECTIONS/FEATURES` 先不符合并退化为 pystac 爬）。修法是 `backend/app/routes/stac.py` 的 CONFORMANCE 双声明 `v1.0.0` 四项 + 重建 api 镜像（不是改 drill 脚本）。**别拿 `[1/4]` 打印的 `item-search=...` 判断修没修好**——脚本返回的是第一个匹配项，v1.1.0 排在前，修好了照样打印 v1.1.0；唯一判据是客户端是否真的 `search` 成功。
9. **`--require-items` 下空目录 exit 1，不是 5**：`stac_external_search.py` 里「空目录 + `--require-items`」走 `FAIL_EMPTY` 返回 1（docstring 写「加 --require-items 则升级为 1」）。判别器是 stdout 那行 `RESULT: FAIL —— --require-items 但目录为空`；只看到 exit 1 就当断言失败会走错方向。
10. **exit 0 可能是「资产一次都没探测」的假通过**：条目里没有 http(s) 资产时 `[4/4]` 只打印「条目无 http(s) 资产，下载验证未执行」，`probed=0` 不追加失败 → `RESULT: PASS` / exit 0。两种成因：源给的是 `s3://` 或相对路径；或编目发布时 `PUBLIC_BASE_URL` 没配，asset href 变成 `/api/v1/datasets/N/download`。**放行判据必须是 `[4/4]` 出现 `-> HTTP 2xx (HEAD|GET) OK` 且失败数 0**。
11. **drill 默认 bbox 是 `-10,-10,10,10`（几内亚湾 20°×20°）**：目录里有数据但条目不在框内时 `[3/4]` 条目=0，看起来像「目录空」。真机复跑一律带 `--bbox -180,-90,180,90`。
12. **`POST /api/console/harvest-tasks/dispatch/run` 不落盘（源码核对，2026-12-14）**：`run_dispatch_round` 只调 `apply_harvest_outcome` 推进 `harvest_task` 状态机 + 写审计；拉到的条目挂在 `DispatchResult.fetched_by_task`，而 worker 的 `harvest.dispatch_round` 与 API 路由两个调用方都没消费它。**落盘只发生在 `harvest.run_source` → `run_collect_pipeline`（ingest + 检测）**。表现是「dispatch 报 succeeded、items=10，`select count(*) from dataset` 仍是 0」。
13. **Postgres 侧没有业务种子，`dev_seed.py` 不能用于真机**：`backend/sql/` 只有 000/001/002 三支，`role` / `dataset_category` / `data_source` / `node` 都没有 INSERT（001 内两处 TODO 写着「评审后补种子数据」）；`scripts/dev_seed.py` 强制把 `DATABASE_URL` 指到 SQLite 并删库，只服务压测口径。真机目前要手工插（`ON CONFLICT ... DO NOTHING`），**建议下一支 Alembic 修订把这份种子固化**，别再靠 psql 手工灌。
14. **落不落盘由 `DEFAULT_CATEGORY_CODE` 在字典里有没有那一行决定**：`dataset_category` 缺 `elevation`（默认值）时 worker 打印「dataset_category 未配置，跳过落盘」、`ingested=0`——采集「成功」、日志无 error，最容易被误读成「源没有数据」。新环境先查这张表。
15. **STAC 有条目 ≠ 采集完成：编目发布是人工闸门**：dataset 落盘、检测通过后才进编目批次（`POST /api/console/catalog-batches` → `PATCH` 草稿→字段校验→预览→发布），发布时才 `upsert_collection/upsert_items` 写 pgSTAC。`PGSTAC_DSN` 为空时发布直接 422「pgSTAC 编目未启用」；某条 dataset 缺 `storage_key` / `format` / `bbox` 也 422。所以「采了 10 条、`/search` 还是 0 条」先查批次状态，不要先怀疑 STAC。
16. **X-API-Key 与口令散列的两个实操坑**：① `/api/auth/login` 每次调用都覆盖 `api_key_hash` —— **旧 key 立即失效**，脚本里用一次 login 的结果存变量，别多处登录；② `hash_password` 输出 `pbkdf2$60000$<salt32>$<digest64>`（固定 110 字符，`verify_password` 严格 `split("$")` 四段），把它塞进 `psql -c "..."` 的双引号里会被 shell 当 `$60000` → `$6` 展开成 `0000`，必须用 `-v h=... -c "... :'h' ..."`。口令规则只有长度：注册 8–128、登录 1–128，无复杂度要求。
17. **三档存储落在哪不影响门禁，但 api 与 worker 必须同一份**：命名卷（`storage_hot/warm/cold`）已够用；落盘在 worker、下载在 api，不同落点表现为资产 404。自检：worker 写 `/data/hot/_p` 后 api 读得到。改 `backend/config/storage.yaml` 只需 `docker compose restart api worker`（只读挂载）；改 compose 的 `volumes` 必须 `docker compose up -d --force-recreate api worker`——`restart` 不重新解析卷。`beat` 本来就不挂存储（正常）；宿主上直接跑 `storage_check` 得到的是 `./var/storage/*`（没带 `STORAGE_ROOT`），不是容器内落点。

18. **下载路由不支持 HEAD / Range，探测会拉整个文件**：`GET /api/v1/datasets/{id}/download` 直接 `Response(content=payload)`、不读 `Range` 头 → `HEAD` 返回 405，drill 退化后的 `Range GET bytes=0-0` 实际拿到 200 全量。本例资产只有 5.4 KB 无感，大文件会把整个对象拉一遍，复跑时把 `--asset-probes` 调小。同一路由还有三道状态闸：未到「检测通过」→ 409、`已隔离` → 403、存储对象缺失 → 404；探测报这三类码时先查 dataset 状态，别先怀疑网络。

19. **反代探活必须打 api 上真实存在的匿名 2xx 路由**：`deploy/healthcheck.sh` 的「portal 反代 /api」默认探 `http://localhost:${PORTAL_PORT}/api/healthz`，而 `backend/app/main.py` 只有 `/healthz` / `/readyz` / `/hello` 与各业务路由，**没有 `/api/healthz`** → 请求经门户反代原样到达 api 后返 404，`curl -fsS` 视 404 为失败，巡检恒 `11/12`、`RESULT: FAIL`、`EXIT=1`（2026-12-27 新环境实测原文）。判真伪：api 日志是 `GET /api/healthz HTTP/1.1 404`、对端是 portal 容器 IP → **反代链路是通的**；反代真坏会是 502/504 或 curl `000`，别先查 nginx 与网络，先确认探活路径在 api 上存不存在。处置：api 加 `/api/healthz` 别名（与 `/healthz` 同口径）+ 守卫用例；不改代码的临时办法是 `HEALTHCHECK_PORTAL_PROXY_URL=http://localhost:4183/stac/v1 bash deploy/healthcheck.sh`，但**别把「换个能 200 的路径」当修复交付**：`/stac/v1` 走门户另一段 location，覆盖不到 `/api` 前缀的反代。

## 六、当前卡点与未决问题

**无硬阻塞**——W1–W7 交付闭环、CI 绿。以下为未决项（含设计文档登记的风险项）：

1. 压测真实规模复测（见第四节验证欠账，需真实 pgSTAC 数据量环境）。
2. `deploy.sh` / `healthcheck.sh` 真实 docker 栈首跑未做（沙箱无 docker）。
3. 汇聚节点部署形态：4 个承担单位节点的网络环境（公网出口、防火墙策略）未确认——设计文档 W1 否决项，实际未闭环，直接影响代理通信方案与节点心跳真实性。
4. 数据源凭证与配额：USGS / ESA / GBIF 账号配额与使用条款未逐一确认，影响 W6 多源放量口径。
5. 安全检测规则误报率：W4 只保证流程闭环，规则精调按设计文档列入试运行期。
6. GitHub 推送令牌由用户个人持有并按需轮换，未入仓库（也不要写入任何文档）；沙箱内推送优先走 Git Data API。

## 七、交接须知（常用操作）

```bash
bash scripts/ci-local.sh                                  # 本地 CI 等价（装依赖+编译检查+全量测试）
docker compose up -d db redis && cd backend && DATABASE_URL=postgresql+psycopg://postgres:geodata@localhost:5432/geodata alembic upgrade head
bash deploy/deploy.sh                                      # 全流程一键部署（详见 deploy/README.md）
bash deploy/healthcheck.sh                                 # 手动巡检；每日调度见 deploy/healthcheck.crontab
# 发布当天按 docs/W9-DEPLOY-RUNBOOK.md 执行：检查表 → 分步判据 → /readyz 验收 → 故障处置 / 回滚
bash backend/scripts/backup/backup_restore_drill.sh "postgresql://postgres:geodata@localhost:5432/geodata"   # 破坏性库演练（业务表 DROP → 恢复 → 行数比对）；发布机宿主无 psql/pg_dump，改为在 db 容器内跑（见 W9 §11.2.1）
bash scripts/backup_drill.sh                                # 备份演练：业务库 dump + 三档存储（STORAGE_MODE=compose|dir）
python3 -m pip install "pystac-client>=0.8,<0.9"
python3 backend/scripts/stac_external_search.py --stac-url http://localhost:8010/stac/v1   # 外部生态检索（exit 0 通过 / 5 空目录；--require-items 下空目录为 exit 1；真机复跑带 --bbox -180,-90,180,90）
```

- 备份演练细节与退出码见 `docs/W5-STORAGE-LIFECYCLE.md` §备份演练预案；本轮实测数字见 `docs/W9-DEPLOY-RUNBOOK.md` §11。

- schema 一律经 Alembic 迁移落库，**禁止 psql 手工灌 DDL**（search_path 已三层锁定，手工 DDL 是唯一可能再走样的入口）。
- 压测：`backend/scripts/dev_seed.py` + `dev_server.py` + `loadtest.py`（口径与限制见 `docs/W7-CONSOLE-PERF-BACKUP.md`）。
- 升级流程：先 `bash deploy/deploy.sh migrate`（幂等）再滚动重启 api/worker/beat/portal；四个应用服务必须同版本发布（beat 与 worker 的周期任务签名要求一致）。
