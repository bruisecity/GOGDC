# W9 发布手册：GOGDC 部署与运维 Runbook

面向执行发布的人（或 agent）。本手册是**操作口径**：按顺序做什么、每步怎么判通过、失败怎么处置、出问题怎么回滚。
部署形态与环境变量清单的说明性内容在 `deploy/README.md`；本手册与其不重复，只把「判据」和「处置」写实。

依据文件（均以仓库当前内容为准，本手册的每条命令与判据都能在其中找到出处）：
`deploy/deploy.sh`、`deploy/healthcheck.sh`、`deploy/healthcheck.crontab`、`deploy/env.prod.example`、
`docker-compose.yml`、`backend/Dockerfile`、`backend/app/config.py`、`backend/config/storage.yaml`、
`backend/app/core/storage_config.py`、`backend/app/core/probes.py`、`backend/app/tools/storage_check.py`、
`backend/app/services/sources/registry.py`、`backend/config/sources.yaml`、`frontend/nginx.conf`。

版本口径：本手册对应 **W10 存储架构调整后的代码基线**（后端 390 passed / 6 skipped）。W10 的变更只有一处结构性改动：**栈内不再跑 MinIO 容器，热/温/冷三档落点改由 `backend/config/storage.yaml` 映射到本地磁盘目录（生产对象存储仍走 object 路线接 Ceph RGW）**。发布不同基线时，第 4 节「本次发布增量」需按当次 diff 重写。

---

## 0. 发布物构成

| 项 | 内容 | 来源 |
| --- | --- | --- |
| 镜像 | `api` / `worker` / `beat` / `portal`（前三个共用 `backend/` 构建上下文，但**是三份独立镜像**） | `docker-compose.yml` |
| 配置 | 环境变量（生产经部署环境注入） + `backend/config/sources.yaml`（**随镜像打包**） + `backend/config/storage.yaml`（**挂载进容器**，容器内路径 `/srv/config/storage.yaml`） | `backend/app/config.py`、`Dockerfile`、`docker-compose.yml` |
| 数据库 | Alembic 迁移（`backend/migrations`），无手工 DDL | `deploy/deploy.sh` |
| 存储落点 | 热/温/冷三档：file 路线建目录、object 路线建桶（同一命令幂等） | `backend/config/storage.yaml`、`backend/app/tools/storage_check.py` |
| 运维脚本 | `deploy/healthcheck.sh` + crontab 样例 | `deploy/` |

六个服务与端口（`docker-compose.yml`）：

- `db`（`ghcr.io/stac-utils/pgstac`）5432 —— 业务库 + pgSTAC 编目同库
- `redis`（`redis:7-alpine`）6379 —— Celery broker
- `api`（`backend/` 构建）8000 —— FastAPI，`/healthz` 与 `/readyz`（宿主机映射 **8010**）
- `worker`（同 api 镜像）—— 采集 → 检测 → 编目 → 存储
- `beat`（同 api 镜像）—— 每 300s 一轮派发、每 3600s 水位巡检、每 86400s 生命周期迁移
- `portal`（`frontend/` 构建）80 —— nginx 托管 SPA，`/api` 与 `/stac` 反代到 `api:8000`（宿主机映射 **4183**）

**没有对象存储容器**：热/温/冷是三个卷（`storage_hot` / `storage_warm` / `storage_cold`），分别挂到 api 与 worker 的 `/data/{hot,warm,cold}`，映射写在 `backend/config/storage.yaml`。生产换成独立磁盘或共享存储时，改该配置的 `local.root` / `local.dirs`（绝对路径视为独立挂载点），或把 `route` 改成 `object` 指向 Ceph RGW。

---

## 1. 发布前检查表（T-1 天，全绿才进发布窗口）

- **代码基线**：远端 `main` 提交与待发布版本一致；CI 三 job（backend / frontend / migrate-smoke）全绿。本地等价门禁 `bash scripts/ci-local.sh`，判据：后端 `pytest tests -q` 不低于 390 passed（6 skipped 为需真机 S3 的联调用例）、前端 `npm test` 与 `npm run build` 通过、退出码 0。
- **镜像可构建**：`docker compose build` 成功；记录本次四个镜像的 tag（回滚时按 tag 回退）。
- **镜像可得**：发布机能访问 `docker.io` 与 `ghcr.io`（或已配 registry 加速镜像 / 本机已缓存所需镜像）。判据：首跑脚本 S1 会在 build 之前逐个 `docker image inspect` / `docker pull` 并打印结论；`docker compose build` 报 `DeadlineExceeded` / `failed to resolve source metadata` 基本都是这一条没过。
- **pgstac tag 已锁版本**：compose 当前为 `latest`，生产必须换成已评审的具体小版本，且该 tag 与本次迁移兼容。 **状态（2026-12-10）：经确认暂保持 `latest`，等版本评审后再锁；生产发布前本条必须转绿，`PROD=1` 跑 `deploy/w9-first-run.sh` 会在此阻断。** 补充实测（2026-12-28）：`latest` 当前拉到的引擎是 **PostgreSQL 17.12（Debian 17.12-1.pgdg13+1）**，容器内 `pg_dump` 同为 17.12；镜像 tag 不锁，引擎版本就会随上游漂移，备份客户端版本必须跟着实际引擎走。
- **变量齐备**：`deploy/env.prod.example` 列出的每一项都有真实值，且已确认**注入方式生效**（见注意事项 1，`--env-file` 对当前 compose 无效）。
- **存储落点已定**：`backend/config/storage.yaml` 里 route 与三档映射已按本次部署形态填好（dev/file：三个卷目录；生产/object：RGW endpoint + 三档桶名）。判据：`python -m app.tools.storage_check` 打印的「生效映射」与部署形态一致，每档来源标签为 `config` 或预期覆盖的 `env:XXX`。
- **网络与域名**：对外 `PUBLIC_BASE_URL`（https）确定；8010/4183 只经前置反代暴露；5432/6379 不对外。
- **发布前基线备份**：对业务库做一次 `pg_dump` 并异机留存，作为回滚兜底（不依赖演练脚本）。
- **回滚预案**：上一版四镜像 tag 可用；本次若含迁移，写明 `alembic downgrade` 目标 revision 与评估结论。

---

## 2. 首次部署（按序执行；每步有通过判据）

**一键首跑（推荐）**：`deploy/w9-first-run.sh` 把下文 Step 0–6 与发布后验证串成一次执行，逐项打印 `PASS / WARN / SKIP / FAIL`，失败即停并给出手册第 7 节的处置指向；完整日志落在 `var/w9-first-run-<时间戳>.log`。`--preflight` 只做发布前自检（校验运行时、构建上下文、变量注入、磁盘、配置解析），不构建镜像、不起容器。脚本只负责执行与判定，不改动任何步骤语义；脚本与手册冲突时以手册为准并回填修正。首跑在发布者本机执行，回传口径：退出码 + `var/w9-first-run-<时间戳>.log` 尾部 40 行 + `docker compose ps --all` + `/readyz` 响应体。

```bash
bash deploy/w9-first-run.sh --preflight   # T-1 自检，可在无容器的机器上跑
bash deploy/w9-first-run.sh               # 真机首跑（前置：Step 0 变量注入已完成）
```

**Step 0 变量注入与存储映射（先于一切）**
按 `deploy/env.prod.example` 准备变量，用 compose override 文件（或把 compose 的 `environment` 改成 `${VAR}` 形式）覆盖 dev 字面值。判据：`docker compose config` 输出里 `DATABASE_URL`、`PUBLIC_BASE_URL` 为生产值，不含 `postgres:geodata@db` 这类 dev 凭据。
宿主机端口同样可覆盖：`API_PORT`（默认 **8010**）/ `PORTAL_PORT`（默认 **4183**）在 `docker-compose.yml` 里已是 `${API_PORT:-8010}:8000` 形式，容器内部端口固定不变；改端口时 `PUBLIC_BASE_URL`、`APP_BASE`、`HEALTHCHECK_API_URL` 要指向同一端口。首跑脚本 S0 会先探两个端口：被非本项目容器占用即 FAIL 并给出这条命令，不再等到 S5 才爆 `Bind failed`。
存储映射不是环境变量堆出来的：`backend/config/storage.yaml` 是权威来源，容器内由 `STORAGE_CONFIG` 指向（compose 默认挂到 `/srv/config/storage.yaml`）。改映射后 `docker compose restart api worker` 即生效，不必重建镜像。

**Step 1 基础设施**
```bash
docker compose up -d db redis
```
判据（脚本内 `wait_for` 为 60 次 × 2 秒 = 120 秒超时）：
- `docker compose exec -T db pg_isready -U postgres -d geodata` 通过
- `docker compose exec -T redis redis-cli ping` 返回 `PONG`
- 存储无独立服务可探：三档落点由 Step 3 建目录 + 写读删自检确认（首跑脚本 S2 的这一项记 SKIP 并注明原因）

失败处置：120 秒未就绪脚本直接 `::error::` 退出。先看 `docker compose ps --all` 与 `docker compose logs db`；空卷 initdb 失败多为权限问题（compose 已设 `user: root`，`POSTGRES_USER` 必须是 `postgres`，这是镜像内置 `990_pgstac.sh` 的硬要求）。

**Step 2 数据库迁移**
```bash
docker compose run --rm --no-deps api alembic upgrade head
```
判据：退出码 0；`public` schema 下有业务表。失败处置见第 7 节「迁移异常」。**禁止 `psql` 手工灌 DDL**。

**Step 3 存储落点引导（幂等）**
```bash
# dev / file 路线：建三档目录 + 写读删自检（映射来自 storage.yaml）
bash deploy/deploy.sh bootstrap
# 生产 / object 路线：同一命令先建三档桶，再自检（凭据只从环境变量取）
STORAGE_ROUTE=object S3_ENDPOINT=http://<rgw>:8080 S3_ACCESS_KEY=<...> S3_SECRET_KEY=<...> \
  bash deploy/deploy.sh bootstrap
```
判据：退出码 0、输出 `RESULT: PASS`；映射来源标签与预期一致（`config` 表示取配置文件、`env:XXX` 表示被环境变量覆盖）。file 路线核对三档目录真实存在且可写；object 路线核对桶名与 `S3_BUCKET` / `S3_WARM_BUCKET` / `S3_COLD_BUCKET` 一致。
只打印生效映射、不建不探：`docker compose exec -T api python -m app.tools.storage_check`。

**Step 4 起应用服务**
```bash
docker compose up -d api worker beat portal
bash deploy/deploy.sh verify        # 探 /healthz + :4173，并打印 docker compose ps
```
判据：`/healthz` 返回 `{"status":"ok","app":"geodata-console","env":"prod"}`；`docker compose ps` 中 api/worker/beat/portal 均为 running（不是 restarting）。

**Step 5 就绪验收（真正的上线门禁）**
```bash
curl -fsS http://localhost:8010/readyz
```
判据：HTTP 200 且 `status=ok`，并逐项看 `checks`：
- `database`：`select1=ok` 且 `pgstac=yes`
- `redis`：`ping=pong`
- `storage`：`route=file` 时三档目录 `ok/ok/ok`；`route=object` 时 `status=<任意 <500>`

任一失败返回 503，按第 7 节处置。**只看 `/healthz` 不算验收**（它不碰任何外部依赖）。

**Step 6 装巡检**
```bash
crontab -e   # 粘贴 deploy/healthcheck.crontab，改路径与告警地址
30 8 * * * cd /opt/GOGDC && ALERT_WEBHOOK_URLS=<...> bash deploy/healthcheck.sh >> var/healthcheck.log 2>&1
```
判据：手动执行 `bash deploy/healthcheck.sh` 输出 `RESULT: PASS`、退出码 0（默认 12 项：db / redis / storage 三档可写 / api / portal 首页 / portal 反代 `/api` + 6 个容器运行态）。

---

## 3. 生产与 dev 的差异（照此覆盖，勿沿用 dev 值）

| 维度 | dev / 联调（compose 现状） | 生产必须改 |
| --- | --- | --- |
| 存储落点 | file 路线：三个 compose 卷挂在 `/data/{hot,warm,cold}` | object 路线：`storage.yaml` 的 `route: object` + RGW endpoint/三档桶；或 file 路线改挂独立磁盘 / 共享存储（`local.dirs` 用绝对路径） |
| 变量注入 | `environment` 硬编码字面值 | override 文件或 `${VAR}` 占位（`--env-file` 对字面值无效） |
| pgstac 镜像 | `latest` | 锁定具体小版本 tag |
| 端口 | 5432/6379/8010/4183 全暴露 | 仅保留反代入口；db/redis 不对公网暴露 |
| 对外地址 | `PUBLIC_BASE_URL=http://localhost:8010` | https 域名（门户对外地址），STAC 链接与下载入口都取它 |
| 巡检 | 默认 12 项 | 项数不变（storage 一项按 route 自动换判据；`portal 反代 /api` 抓半挂） |
| 重启策略 | 未设 `restart:` | 建议 `restart: unless-stopped`（当前崩溃后不会自动拉起） |
| 备份 | 演练脚本按需跑 | 定期低峰演练 + `pg_dump` 产物异地归档 |

---

## 4. 本次发布（W9 → W10）增量：五件必做

1. **重建镜像**：`backend/requirements.txt` 新增 `pyyaml>=6.0`。api / worker / beat 是三份独立构建（各写 `build: ./backend`），必须 `docker compose build` 全建；**只重建 api 会让 worker/beat 启动时 `import yaml` 失败**。portal 无需重建。
2. **`backend/config/sources.yaml` 随镜像打包**（Dockerfile `COPY . .`）。增删源、调优先级、改映射都等于改镜像：要么 rebuild，要么挂载该文件并用 `SOURCES_CONFIG` 指向容器内路径。容器内手改文件随重建丢失。
3. **配置错误会让服务起不来**：`registry.py` 在 import 期执行 `REGISTRY = load_registry()`。YAML 缺失、语法错、未知 protocol / transform、缺 mapping / endpoint、adapter 引用错，都会让 api、worker、beat 启动失败（portal 不受影响）。上线前冒烟：
   ```bash
   docker compose run --rm api python -c "import app.main"
   ```
4. **`PUBLIC_BASE_URL` 必须显式配**：`routes/stac.py` 用它生成绝对链接与下载入口；不配则按 `request.base_url` 推导，而 `frontend/nginx.conf` 只透传 `Host`、没有 `X-Forwarded-Proto`，反代后可能产出 `http://` 内网地址，eodag / pystac-client 跟随即失败。
5. **（W10）存储落点换了承载方式**：`minio` 服务已从 compose 移除，热/温/冷改由 `backend/config/storage.yaml` 映射到本地磁盘（三个卷）；`api` / `worker` 必须挂载该配置文件（容器内 `/srv/config/storage.yaml`），否则映射以镜像内那份为准。采集落盘与下载现在读同一份 `storage_tier_dirs`，不再有「对象路线读空目录」的分叉。**升级时确认 override 文件里没有残留 `minio` 服务**，否则会重新引入一张拉不到的镜像。

新增端点 `GET /stac/v1/search` 不需要改 nginx（`/stac/` 已反代）；若前面还有网关/WAF，需放行该路径的 GET 与 POST 及 `application/geo+json`。

迁移：本次**无 schema 变更**（W8 提交不含 `backend/migrations` 与模型改动），`migrate` 只为幂等收敛，回滚不涉及数据修复。

---

## 5. 发布后验证清单

| 验证项 | 命令 / 动作 | 通过标准 |
| --- | --- | --- |
| 进程存活 | `curl -fsS http://localhost:8010/healthz` | 200，`status=ok`，`env=prod` |
| 依赖就绪 | `curl -fsS http://localhost:8010/readyz` | 200，`database` 含 `pgstac=yes`、`redis` 含 `ping=pong`、`storage` file 路线三档 ok / object 路线 status <500 |
| 门户可用 | 浏览器打开 `http://localhost:4183/` 与 `#/console` | 页面渲染，八面板可打开，无接口报错 |
| STAC 发现链 | `curl -s http://<portal>/stac/v1/` | `links` 含 `rel=search` 的 POST 与 GET，media type `application/geo+json` |
| 生态接入 | `python3 -m pip install "pystac-client>=0.8,<0.9"`；`python3 backend/scripts/stac_external_search.py --stac-url http://localhost:8010/stac/v1` | 输出 `RESULT: PASS` + exit 0（检索 FeatureCollection 且抽检资产可下载）；目录为空时输出 `RESULT: PASS(空目录)` + exit 5 —— 协议链路通过、资产下载未验证，采到数据后用 `--require-items` 复跑 |
| 采集通道 | `POST /harvest/dispatch/run` 或等 beat 300s 一轮；`GET /harvest/dispatch/status` | `active_sources = ["usgs","gbif","esa"]`，健康度可查，失败分类有值 |
| 存储链路 | 触发一次采集后查三档落点：file 看 `/data/hot` 下对象文件，object 看桶内对象；再 `GET /api/...` 下载链接 | 对象落对应档、下载链接取 `PUBLIC_BASE_URL` 前缀且可访问 |
| 巡检 | `bash deploy/healthcheck.sh` | `RESULT: PASS`，exit 0（12 项） |
| 备份演练（业务库） | `bash backend/scripts/backup/backup_restore_drill.sh "<dsn>"`（发布机宿主无客户端，进 `db` 容器跑，见 §11.2.1） | 输出 `RESULT: PASS —— 备份前/恢复后行数一致`（破坏性口径，见 §6） |
| 备份演练（存储三档） | `bash scripts/backup_drill.sh`（`STORAGE_MODE=auto` 自动从运行中的 `api` 容器取流；没有 docker 时走宿主目录） | 输出 `[5/5] 演练通过`，exit 0，`DRILL-REPORT.txt` 落盘；`SKIP_PG=1` 只演练存储层 |
| 压测（可选） | 检索：`python3 backend/scripts/loadtest.py --base-url http://localhost:8010 --search-requests 200 --search-concurrency 8`；下载：另加 `--api-key <gk_...> --dataset-id 1 --download-workers 16 --download-seconds 10` | 检索 `p95 < 1000ms` 且 `errors=0`；下载 `max_concurrent >= 10` 且 `errors=0`；末行 `RESULT: PASS`（口径限制见 `docs/W7-CONSOLE-PERF-BACKUP.md`） |

---

## 6. 日常运维

- **巡检**：每日 `30 8 * * *` 一轮（`deploy/healthcheck.crontab`）；默认 12 项 = 6 项探活（db / redis / storage 三档可写 / api / portal 首页 / portal 反代 `/api`）+ 6 个容器运行态。
- **告警**：`ALERT_WEBHOOK_URLS` 逗号分隔多路，逐路独立送达；每路上限 `ALERT_WEBHOOK_RETRIES`（默认 3）次，重试间隔为 `0.5s × 已失败次数`（默认 3 次时实际只等 0.5s、1s），HTTP 2xx 视为送达成功，单次超时 `ALERT_WEBHOOK_TIMEOUT`（默认 10s）。未配 webhook 时仅落日志，**巡检失败不会通知任何人**。
- **全通过也通知**：`HEALTHCHECK_NOTIFY_OK=1` 才会发 `deploy-healthcheck-pass` 事件。
- **日志**：巡检写 `var/healthcheck.log`，需接 logrotate 或定期清理；应用日志走 `docker compose logs <svc>`。
- **备份**：完整备份 = **业务库 + 存储三档**，两份都要。`backup_restore_drill.sh` 是库的灾难口径（「DROP 全部业务表后从备份恢复、行数逐一核对」），**破坏性**，只在低峰、独立实例执行；存储三档用 `scripts/backup_drill.sh`，W10 起三档是 compose 命名卷，脚本走 `docker compose exec -T api tar` 从运行中的 api 容器直接取流（无需知道卷在宿主哪个路径、不需要 root），`STORAGE_MODE=dir` 保留给开发/CI 的 `./var/storage*`。生产另需把 `pg_dump` 与 tar 产物按异地留存策略归档。
- **周期任务**：beat 每 300s 派发一轮（cron 到期判定在服务层，与轮询间隔解耦）、每小时水位巡检、每日生命周期迁移。改调度只动配置，不改代码。

---

## 7. 故障处置（按巡检/探针项对位）

**先取证再对症**：容器"启动了但退出 / 没在运行"这类问题，直接跑只读诊断脚本——它自带仓库根解析与 `-f` compose 文件，**从任意目录执行都有效**，一次打印容器状态、退出码、各服务日志尾部、`/readyz`、生效存储映射、宿主端口占用：

```bash
bash deploy/diag.sh              # 只看状态异常的服务
bash deploy/diag.sh worker beat  # 指定服务
```

若 `docker compose` 报 `no configuration file provided: not found`，说明命令不是在仓库根执行的——compose 默认只读**当前目录**下的文件。要么 `cd` 到仓库根，要么显式带文件：`docker compose -f /path/to/GOGDC/docker-compose.yml ps --all`（`deploy/diag.sh` 已替你处理）。

| 现象 | 首查 | 处置 |
| --- | --- | --- |
| `db pg_isready` FAIL | `docker compose logs db`；磁盘余量；`pgdata` 卷是否被误删 | 恢复卷/扩盘后重启 db；不要在库未起时跑 migrate |
| `redis ping` FAIL | 容器内存、持久化配置、`docker compose logs redis` | 重启 redis；确认 broker 无堆积后重启 worker/beat |
| `storage 三档可写` FAIL | `docker compose exec -T api python -m app.tools.storage_check` 看哪一档不 ok；`docker compose exec -T api df -h /data` | 目录被删 → 重跑 `bash deploy/deploy.sh bootstrap`；只读挂载/盘满 → 修挂载或扩盘；卷名与 `storage.yaml` 的 `local.dirs` 不一致 → 改配置后重启 api/worker |
| `api /healthz` FAIL | `docker compose logs api` | 见下一行「api 起不来」 |
| api / worker / beat 反复重启，日志首行是 `RegistryConfigError` | `sources.yaml` 是否合法、`SOURCES_CONFIG` 指向的文件是否存在且已挂载、镜像是否包含 PyYAML | 修 YAML 或改挂载路径后重启三个服务；先在容器内跑 `python -c "import app.main"` 验证 |
| worker / beat 日志 `ModuleNotFoundError: yaml` | 镜像未重建（本次发布最常见的漏项） | `docker compose build` 后重建容器 |
| `portal 首页` FAIL | nginx 容器、`frontend/nginx.conf` 反代目标是否指向 `api:8000` | 重启 portal；api 未起时 portal 首页仍应可开，若不可开先查 nginx |
| **门户 `/api`、`/stac` 返回 502，但直连 api `/readyz` 正常** | `docker ps` 看 `portal` 与 `api` 的启动时间是否差很多；`docker compose logs --tail=20 portal` 若报 `connect() failed ... api:8000` 即上游解析过期 | 成因：nginx 对静态 upstream **只在启动时解析一次** DNS，api 容器重建换了 IP，portal 还在打旧地址。已结构性修复：`frontend/nginx.conf` 改用 `resolver 127.0.0.11 valid=10s` + 变量式 `proxy_pass http://$api_upstream$request_uri`，api 重建后 ≤10s 自愈。**未重建 portal 的旧镜像仍是老配置**：应急 `docker compose restart portal`，彻底解法 `docker compose build portal && docker compose up -d portal` |
| **`Bind for 0.0.0.0:<宿主端口> failed: port is already allocated`**（S5 起应用即失败） | `docker ps --filter publish=<宿主端口>` 看占用者是不是本项目容器 | 非本项目占用（如 Portainer EE 占 8000、9000、9443）→ 换端口重跑：`API_PORT=8020 PORTAL_PORT=4193 bash deploy/w9-first-run.sh`（容器内部端口不变）；本项目旧容器占用 → `docker compose down` 后重跑即可（S5 本会重建） |
| `docker compose build` 报 `DeadlineExceeded` / `failed to resolve source metadata for docker.io` | 发布机出网与 DNS：`getent hosts registry-1.docker.io`、`curl -I https://registry-1.docker.io/v2/`、`docker pull nginx:alpine` 单发试 | 三类处置按序试：① `/etc/docker/daemon.json` 配 `registry-mirrors` 后 `systemctl reload docker`；② 在可出网主机 `docker pull` 后 `docker save`/`load` 或 `docker tag` 到原名；③ 给 dockerd 配代理。修好先用首跑脚本的 S1 预取段验证，再跑 build |
| **对象存储镜像拉取失败**（`manifest unknown` / `not found` / `denied`） | 栈内已无对象存储容器（W10），出现这张镜像只可能是 override 文件把旧 compose 又加了回来 | 删掉 override 里的 `minio` 服务：存储走 `storage.yaml` 的 file 路线或 object 路线接 Ceph RGW，不需要容器 |
| **`容器运行态:worker` / `容器运行态:beat` FAIL**（api、portal 却是 ok） | `docker compose logs --tail=40 worker beat` 看首行；`docker compose ps --all --format '{{.Service}}={{.State}}={{.Status}}'` 看退出码 | 三类分别处置：① 首行 `ModuleNotFoundError: No module named '<X>'` → **该包没在 `backend/requirements.txt` 里声明**（不是只 rebuild 就能修）：补声明 → `docker compose build worker beat` → `docker compose up -d worker beat`。已实测一例：`No module named 'packaging'`，来源是 `kombu/transport/redis.py` 运行时 `import packaging.version`，而 kombu 没把它列进 install_requires；api 走 uvicorn 不进这条链，所以 `/healthz` 一直 200——这类「api 正常、worker/beat 退出」的差异，正是 S5 运行态检查与巡检容器态检查要抓的；② 首行 `ConnectionRefusedError` / `kombu` 连接报错 → broker 不通，查 `REDIS_URL` 与 `compose logs redis`；③ 首行 `celery: error` / 参数不识别 → command 拼错或镜像里 celery 版本不符，按 `app.worker.celery_app.celery_app` 入口修。巡检已自动打印未运行服务的最后 20 行日志，直接按首行对位 |
| 容器运行态 FAIL | `docker compose ps --all --format '{{.Service}}={{.State}}'` | 按退出码定位；OOM 则先看 worker 大批量采集内存 |
| `/readyz` 503 | 读 `checks` 三项明细 | 按失败项分别处置：database → 连接串/账号/库；redis → broker；storage → file 路线查卷挂载与目录可写，object 路线查 RGW endpoint 与网络 |
| `/readyz` 200 但 `pgstac=no` | 迁移是否跑过、pgstac schema 是否装载 | 跑 `alembic upgrade head`；确认 pgstac 镜像初始化完成（`information_schema.schemata` 里有 `pgstac`） |
| STAC 检索为空但服务健康 | `PGSTAC_DSN` 是否为空 | 配 `PGSTAC_DSN` 并重启 api；空值会让 STAC 路由回空响应 |
| **pystac-client 报 `DoesNotConformTo("ITEM_SEARCH")` / `There is no fallback option available for search`** | `curl -s http://localhost:8010/stac/v1` 看 `conformsTo` 有没有 `https://api.stacspec.org/v1.0.0/item-search` | pystac-client 0.8.6 与 0.9.0 的 ITEM_SEARCH 正则只匹配 `v1.0.*`，落地页只声明 1.1.0 时连 `Client.search()` 都进不去。`app/routes/stac.py` 的 `CONFORMANCE` 现在同时声明 v1.0.0 四项（守卫用例 `test_landing_conformance_declares_v1_0_for_pystac_client`）；改了落地页要重建 api 镜像 |
| 采集任务连续「凭证失效」 | 对应源的环境变量是否注入到 **worker 与 api** | 补变量后重启容器并重跑任务；该失败 `retryable=False`，不会自愈 |
| 采集成功但未落盘 | `DEFAULT_CATEGORY_CODE` 是否存在于分类字典 | 补字典行或改用有效编码；worker 日志会有「未配置，跳过落盘」告警 |
| 迁移报 schema 异常 / 表建错位置 | 是否走了 `alembic upgrade head` | 只用 Alembic；pgstac 镜像会劫持 `search_path`，手工 DDL 会落到错误 schema |

---

## 8. 升级与回滚

**常规升级**
1. `docker compose build`（api / worker / beat / portal 同步构建，记录新 tag）
2. `bash deploy/deploy.sh migrate`（幂等）
3. 滚动重启：`docker compose up -d api worker beat portal`（先 api，探 `/readyz`，再 worker/beat，最后 portal）
4. 按第 5 节验证清单抽查关键四项（healthz / readyz / STAC 落地页 / dispatch status）

停机窗口内派发由 Redis 队列 + cron 到期判定兜底，错过的周期下一轮补判；跨 `time_window` 的任务需在窗口内确认是否补跑。

**回滚**
- **镜像级**（首选，本次发布适用）：`docker compose up -d` 指回上一版 tag（override 文件里固定 image），无需回滚数据；回滚后重跑第 5 节四项验证。
- **配置级**：`git revert` 对应提交后重建镜像（`sources.yaml` 在镜像内）；临时救急可挂载旧 YAML + `SOURCES_CONFIG` 覆盖，重启三个服务。
- **数据级**：仅当本次含迁移且必须回退时，`alembic downgrade <revision>` 前先做基线备份，并逐条评估 downgrade 脚本的可逆性；无迁移的发布不要动数据层。
- **回滚判据**：`/readyz` 持续 503、worker/beat 无法启动、采集连续全失败、STAC 生态接入方报链接不可用——满足任一条即回滚，不在发布窗口内现场调试超过 15 分钟。

---

## 9. 注意事项

1. **`--env-file` 不会生效**：当前 compose 的 `environment` 全是硬编码字面值（无 `${VAR}` 占位），`docker compose --env-file deploy/env.prod.example up` 仍会用 dev 凭据。生产必须用 override 文件或改成占位符形式。
2. 各服务**未设 `restart:` 策略**，崩溃后不会自动拉起，只能靠巡检发现；生产建议补 `restart: unless-stopped`。
3. `/healthz` 只证明进程在线；`deploy.sh verify` 与 `healthcheck.sh` 都用它。**上线门禁请用 `/readyz`**。
4. `/readyz` 要看 `detail`：`database` 状态 ok 时 `pgstac` 仍可能是 `no`，此时 STAC 检索为空而整体显示 ok。
5. `probe_storage` 按 route 换判据：file 路线查三档目录存在且可写（不写盘），object 路线只判「有应答且 <500」，403 也算在线 —— **端点在线 ≠ 凭据可用**；object 路线的凭据错只能靠 bootstrap 或实际上下载一次暴露。
6. `PGSTAC_DSN` 留空 = 编目未启用，STAC 路由回空响应；生产必须配，且与 `DATABASE_URL` 指向同库（协议前缀不同）。
7. 数据源凭证只存**环境变量名**（`auth.token_env`，库内 `data_source.credential_ref` 可覆盖）。值要注入到 **worker**（采集主路径）和 **api**（手动 `POST /harvest/dispatch/run` 也会装配适配器）——有任一处缺失就会「凭证失效」。
8. 当前在役三源 `usgs` / `gbif` / `esa` 均 `auth: none`，本次上线**不需要新增凭证**；启用 WorldPop 这类新源才需要（如 `WORLDPOP_TOKEN`）。
9. `SOURCES_CONFIG` 一旦设置，必须指向容器内真实存在的文件；写成宿主机路径又没挂载 = api/worker/beat 全部起不来。
10. 迁移只用 Alembic；pgstac 镜像把数据库级 `search_path` 设为 `pgstac, public`，手工 DDL 会建到错误 schema（W7 已用三层修复，勿回退）。
11. api / worker / beat / portal 必须**同版本发布**：beat 的周期任务签名与 worker 消费端要求一致，混版本会出现任务不被消费；pgstac 生产锁 tag，`latest` 只留给 dev。
12. 巡检固定 12 项（storage 一项按 route 自动换判据；`portal 反代 /api` 一项专抓「门户首页 200、反代 502」的半挂状态）；`ALERT_WEBHOOK_URLS` 不配则失败只落日志，**不会告警**。
13. 备份演练是「DROP 全部业务表后恢复」，属破坏性操作；生产演练与 `pg_dump` 异地归档是两件事，都要做。
14. 新端点 `GET /stac/v1/search` 不需改 nginx，但前置网关/WAF 需放行 GET 与 POST 及 `application/geo+json`。
15. `DEFAULT_CATEGORY_CODE` 必须在分类字典中存在，否则 worker 跳过落盘并告警。
16. 巡检日志需 logrotate；未配置轮转时 `var/healthcheck.log` 会按日增长。
17. **发布机必须先解决镜像拉取**：首跑实测卡在 S1 构建，`nginx:alpine` 从 `registry-1.docker.io` 拉取 `dial tcp ... i/o timeout`（出网/DNS 问题，不是代码问题）。五张必需镜像：`python:3.12-slim`、`node:20-alpine`、`nginx:alpine`（build 用）、`ghcr.io/stac-utils/pgstac`、`redis:7-alpine`（运行用）。
18. **存储架构变更（2026-12-11，W10）：MinIO 栈判定为不可沿用**。依据：上游 `minio/minio` 已停止分发社区镜像——第二次首跑 `docker pull minio/minio:latest` 返回 `manifest unknown`，同批其余五张镜像全部成功（日志见 `var/w9-first-run-*.log`）；社区分支 SILO（`pgsty/silo`，保留 S3 API / `MINIO_ROOT_*` / `/data` 布局 / `/minio/health/live` 路由）虽可作替代，但把 dev/联调栈的可用性押在一个非官方精简分支上并不划算，且首跑仍卡在拉镜像这一环。改为三层口径：
    - **dev / 联调**：栈内不再有对象存储容器。热/温/冷 = 三个 compose 卷，挂到 api 与 worker 的 `/data/{hot,warm,cold}`；映射写在 `backend/config/storage.yaml`（`route: file` + `local.root` + `local.dirs`），采集落盘、生命周期迁移、下载共用这一份映射。
    - **生产对象存储**：仍走 `object` 路线接 Ceph RGW（`route: object` + `endpoint` + 三档桶名 + 凭据变量名），`S3CompatBlobStore` 协议不变；也可改 `file` 路线挂共享存储（`local.dirs` 用绝对路径）。
    - **判定入口唯一**：`python -m app.tools.storage_check`（`--ensure` 建目录/建桶、`--probe` 写读删自检），`deploy/deploy.sh bootstrap` 与 `deploy/healthcheck.sh` 都调它，不存在第二套建桶脚本。
    SILO 的发布说明（Pigsty 文档 `app/silo`、20260806 起 `docker.io/pgsty/minio` 归档）仅作背景记录，**未在发布机上复验**；本手册不再给 MinIO 镜像的处置路径，因为栈内已无该容器。`pgstac` 仍为 `latest`（见第 1 节）。

---

## 附录 A：变量清单（按服务）

| 变量 | 默认 | 注入到 | 生产必填 |
| --- | --- | --- | --- |
| `APP_NAME` / `APP_ENV` | geodata-console / dev | api | 是（`APP_ENV=prod`） |
| `DATABASE_URL` | 本地 5432 | api / worker / beat | 是 |
| `REDIS_URL` | redis://localhost:6379/0 | api / worker / beat | 是 |
| `PGSTAC_DSN` | 空 | api / worker | 是（空则 STAC 空响应） |
| `STORAGE_CONFIG` | 容器内 `/srv/config/storage.yaml`（compose 挂载） | api / worker / bootstrap | 容器部署时必填 |
| `STORAGE_ROUTE` | file（compose 现状）/ 配置文件默认 local | api / worker / bootstrap | 按部署形态（file 或 object） |
| `STORAGE_ROOT` | /data（compose） | api / worker / bootstrap | 仅 file 路线 |
| `STORAGE_DIR` / `STORAGE_WARM_DIR` / `STORAGE_COLD_DIR` | 空（用配置文件的 `local.dirs`） | api / worker / bootstrap | 仅 file 路线且要覆盖映射时 |
| `S3_ENDPOINT` / `S3_REGION` | http://localhost:9000 / us-east-1（配置文件默认值） | api / worker / bootstrap | 仅 object 路线（RGW 地址） |
| `S3_BUCKET` / `S3_WARM_BUCKET` / `S3_COLD_BUCKET` | geodata-hot / -warm / -cold | api / worker / bootstrap | 仅 object 路线 |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | 空 | api / worker / bootstrap | 仅 object 路线（密钥管理） |
| `PUBLIC_BASE_URL` | 空 | api | 是（https 对外地址） |
| `ALERT_WEBHOOK_URLS` | 空 | api / worker + healthcheck.sh | 建议 |
| `ALERT_WEBHOOK_TIMEOUT` / `ALERT_WEBHOOK_RETRIES` | 10 / 3 | api / worker + healthcheck.sh | 建议 |
| `DEFAULT_CATEGORY_CODE` | elevation | worker | 是（须存在于字典） |
| `SOURCES_CONFIG` | 空（默认仓库内 `backend/config/sources.yaml`） | api / worker / beat | 仅外部挂载时 |
| 各源 `auth.token_env`（如 `WORLDPOP_TOKEN`） | 无 | worker + api | 仅启用需认证的源时 |
| 巡检脚本附加：`HEALTHCHECK_NOTIFY_OK` / `HEALTHCHECK_API_URL` / `HEALTHCHECK_PORTAL_URL` / `HEALTHCHECK_COMPOSE` | 0 / localhost 默认 | healthcheck.sh 宿主侧 | 可选 |

## 附录 B：数据源注册表现状（`backend/config/sources.yaml`）

| code | 协议族 | 优先级 | 认证 | 页大小 / 上限 | 备注 |
| --- | --- | --- | --- | --- | --- |
| `usgs` | api（特例） | 30 | none | `max` 上限 500、`max_pages=1` | 单页返回，参数集源站自定义 |
| `gbif` | querystring | 20 | none | `limit` 上限 300、`max_pages=1` | `offset` 翻页，`endOfRecords` 终止 |
| `esa` | odata | 10 | none | `$top` 上限 100、`max_pages=1` | `$filter/$orderby`，`@odata.nextLink` 翻页 |

优先级越大越先派发；`enabled: false` 的源不进调度但可保留库内 `data_source` 行。新增同族源只写 YAML（`protocol / endpoint / auth / mapping`），不写 Python 类。

## 附录 C：发布当天勾选表

- [ ] CI 三 job 绿；本地 `bash scripts/ci-local.sh` 退出码 0
- [ ] `docker compose config` 中变量为生产值（无 dev 凭据残留）
- [ ] `docker compose build` 完成，四镜像 tag 已记录
- [ ] 发布前 `pg_dump` 基线已异机留存
- [ ] infra 两项探活通过（db / redis）
- [ ] `alembic upgrade head` 退出码 0
- [ ] 三档落点 `storage_check --probe` 全 ok（file：目录可写；object：桶已存在）
- [ ] api / worker / beat / portal 全 running
- [ ] `/readyz` 200 且 `database.pgstac=yes`
- [ ] 门户首页与 `#/console` 可开
- [ ] STAC 落地页 `rel=search`（POST + GET）存在
- [ ] pystac-client 检索成功（或记录为待真机验证）
- [ ] `bash deploy/healthcheck.sh` → `RESULT: PASS`（12 项）
- [ ] crontab 已装，`var/healthcheck.log` 可写且已纳入轮转
- [ ] 备份演练 / 压测按计划排期，未执行项已记录

---

## 10. 首跑记录（2026-12-11，PASS）

真机环境：单机 Docker（`api` / `worker` / `beat` / `portal` / `db` / `redis` 六服务，宿主端口 api=8010、portal=4183）。四轮首跑的过程与判据如下——前三条是**手册本身没覆盖到的卡点**，均已回填到第 7 节与相关脚本，不是"环境运气问题"：

| 轮次 | 卡在 | 首行证据 | 回填内容 |
| --- | --- | --- | --- |
| 1 | `docker compose build` | `DeadlineExceeded`（发布机到 docker.io 出网超时） | 手册加「镜像可得」判据与 registry-mirrors / save-load 处置 |
| 2 | S1 镜像预取 | `docker pull minio/minio:latest` → `manifest unknown`（上游停止分发社区镜像） | W10：MinIO 判定不可沿用，栈内移除对象存储，改本地磁盘三档 + `storage.yaml` 映射 |
| 3 | S5 起应用 | `Bind for 0.0.0.0:8000 failed: port is already allocated`（Portainer EE 占 8000） | 宿主端口参数化（默认 8010/4183）+ S0 端口前置检查 |
| 4 | S9 巡检 | `容器运行态:worker/beat` FAIL，日志首行 `ModuleNotFoundError: No module named 'packaging'` | `requirements.txt` 补 `packaging>=23` + `tests/test_worker_boot.py` 五个守卫用例 + §7 处置改写 |

**最终一轮通过的全部判据（原文摘录，未加工）**

- S0–S4：静态自检全 PASS（含 `storage.yaml 含三档映射声明`）；五张镜像本地可得；db `pg_isready`、redis `PONG` 就绪；`alembic upgrade head` 退出码 0（16 张业务表）；三档落点写读删自检 PASS。
- 生效存储映射（`python -m app.tools.storage_check`）：
  `路线 file（来源 env:STORAGE_ROUTE）`、`热 geodata-hot(config) → dir:/data/hot`、`温 → dir:/data/warm`、`冷 → dir:/data/cold`，`RESULT: PASS`。
- 容器态：`api / beat / db / portal / redis / worker` 全部 `running`；端口独占：`gogdc-api-1 0.0.0.0:8010->8000`、`gogdc-portal-1 0.0.0.0:4183->80`。
- `bash deploy/healthcheck.sh` → `巡检结果: 11/11 项通过，0 项故障` / `RESULT: PASS`（当时口径 11 项；现巡检为 12 项，新增 `portal 反代 /api`。db、redis、storage 三档可写、`api /healthz`、portal 首页 + 六个容器运行态）。

**尚未实测（不要当成已验证）**：crontab 装机与 `var/healthcheck.log` 轮转、`pg_dump` 异机留存、Ceph RGW 生产接入——这几项属发布后动作，首跑只覆盖到服务可用与巡检通过。STAC 外部检索、备份演练、压测已在首跑后补做，执行记录见 §11（沙箱口径，发布机口径仍未验证）。

**代码基线**：`main` @ `562639d`，CI 三个 job 全绿（backend / frontend / migrate-smoke），本地等价门禁 `bash scripts/ci-local.sh` exit 0，后端 `390 passed / 6 skipped`。


---

## 11. STAC 外部检索与备份压测执行记录（2026-12-11）

首跑通过后按 §5 补做三项发布后动作：STAC 外部检索、备份演练（库 + 存储三档）、压测。执行环境是**沙箱（2 vCPU，SQLite 起真实 API 实例，无 pgSTAC、目录为空）**，下面数字是**代码链路验证口径，不是发布机容量口径**；真正要用来做容量判断的数字只能在发布机、有真实数据时跑出来。

**11.1 STAC 外部检索（pystac-client 0.8.6）— 发现并修复一个互操作缺陷**

| 步骤 | 结果 |
| --- | --- |
| 首次对 `http://127.0.0.1:8000/stac/v1` 检索 | **FAIL（exit 1）**：`DoesNotConformTo: Server does not conform to ITEM_SEARCH, There is no fallback option available for search.` 落地页 `conformsTo` 只声明了 `v1.1.0` |
| 根因 | pystac-client 0.8.6 与 0.9.0 的 `ConformanceClasses.ITEM_SEARCH` 正则为 `https://api.stacspec.org/v1.0.(.*)/item-search`，**只认 v1.0.x**；只声明 1.1.0 时 `Client.search()` 直接抛异常，eodag 同样接不进来 |
| 修复 | `app/routes/stac.py` 的 `CONFORMANCE` 同时声明 `v1.0.0` 的 core / collections / item-search / ogcapi-features（三档能力在本服务上 1.0.0 与 1.1.0 响应结构兼容）；新增守卫用例 `test_landing_conformance_declares_v1_0_for_pystac_client` |
| 复跑 | `conformsTo item-search=https://api.stacspec.org/v1.1.0/item-search`、`collections=0`、`/search` 返回 `type=FeatureCollection` 条目=0、耗时 12ms → `RESULT: PASS(空目录)`，**exit 5**（协议通过、资产下载未验证） |
| 客户端链路对照 | 对公共 STAC（Earth Search v1）同一脚本：`collections=9`、检索 3 条 FeatureCollection、耗时 4262ms、`RESULT: PASS`，exit 0 —— 证明脚本与 pystac-client 链路本身可用；该端点资产是 `s3://` href，故资产下载段未执行 |

判读规则：**exit 0 = 全项通过**（含资产可下载）；**exit 5 = 协议链路通过但目录为空**（不是失败，但不能当成"资产可下载"已验证）；**exit 1 = 有断言失败**。发布机首次采集后务必复跑：

```bash
python3 -m pip install "pystac-client>=0.8,<0.9"
python3 backend/scripts/stac_external_search.py \
    --stac-url http://localhost:8010/stac/v1 \
    --require-items --json-out var/stac-drill.json
```

**11.2 备份演练（业务库）— 沙箱 pgserver PostgreSQL 16.2 上跑通流程；发布机实测 17.12（破坏性口径仍未执行）**

> **口径订正（2026-12-28）**：本节原标题写作「真实 PostgreSQL 16.2 上跑通灾难口径」，容易被读成「发布机就是 16.2」。
> 16.2 是**沙箱内置 pgserver** 自带的 PostgreSQL 版本，下面 14 张表的演练在沙箱完成，不是发布机口径；
> 发布机实际是 **PostgreSQL 17.12（Debian 17.12-1.pgdg13+1）**。引擎版本不作为文档前提，一律以
> `SELECT current_setting('server_version')` 或预检脚本输出为准（实测见 §11.2.1）。

沙箱（pgserver 16.2，一次性空库）用 ORM 建 14 张业务表、写入 6 行样本后执行：

- 备份：`pg_dump` 白名单 14 张表 → 27258 bytes，`业务表 DDL 14/14`；
- 灾难：`DROP TABLE ... CASCADE` 后业务表剩 0（pgstac/扩展不受影响）；
- 恢复：`psql -v ON_ERROR_STOP=1` 重放备份；
- 核对：`RESULT: PASS —— 备份前/恢复后行数一致（14 张业务表，共 6 行）`，exit 0。
- 反向用例：对没有业务表的库执行 → `::error::public 无业务表（迁移未执行？）`，**exit 1**（守卫有效，不会把空备份当通过）。

发布机上要跑的仍是**真实数据**的破坏性口径，只在低峰、独立实例执行。**发布机宿主没有 `psql` / `pg_dump`，必须进 db 容器跑**（实测见 §11.2.1）。

**11.2.1 发布机实测（2026-12-28 09:15 UTC，库名 `geodata`）**

| 项 | 实测值 | 来源 |
| --- | --- | --- |
| 服务端版本 | `17.12 (Debian 17.12-1.pgdg13+1)` | 预检脚本 `current_setting('server_version')` |
| 连接实例 | `unix-socket`（容器内 socket） | 预检脚本 `host(inet_server_addr())` |
| 连接用户 | `postgres` | 预检脚本 `current_user` |
| 容器内 `pg_dump` | `17.12-1.pgdg13+1`（大版本 17，与服务端一致） | `pg_dump --version` |
| 宿主侧客户端 | **无 `psql` / `pg_dump`** | 首跑 `backup_restore_drill.sh` 报 `line 37: psql: command not found`，**EXIT=127** |
| 引擎镜像 | `ghcr.io/stac-utils/pgstac:latest`（tag 未锁，引擎版本随镜像漂移） | `docker-compose.yml` |

两次首跑都**没有进到 `[3/5]` 的 DROP**（第一次在 `[1/5]` 第一条 `psql` 就缺客户端，第二次被预检门 2 拦下），业务表未被触碰。第 2 次预检报 `exit 4`（`pg_dump(17) 与服务端((Debian)`）是**预检脚本自身的解析 bug**（v3 用一次 `read` 拆 `server_version`，而 Debian 构建的版本串含空格），已修正为逐字段查询 + `split_part(...,' ',1)`，见 `backend/scripts/backup/backup_drill_preflight.sh`。

发布机正确路径（客户端与服务端同版本，且不进宿主 PATH）：

```bash
docker compose cp backend/scripts/backup/backup_drill_preflight.sh db:/tmp/pf.sh
docker compose exec -u postgres -T db bash /tmp/pf.sh 'postgresql:///geodata?host=/var/run/postgresql' geodata
docker compose cp backend/scripts/backup/backup_restore_drill.sh db:/tmp/drill.sh
docker compose exec -u postgres -T db bash /tmp/drill.sh 'postgresql:///geodata?host=/var/run/postgresql'
```

宿主侧直接跑的写法（`postgresql://postgres:***@localhost:5432/geodata`）只在宿主装了客户端时才成立；装 16.x 客户端对 17.12 服务端会被预检门 2 拦下（exit 4），必须装**与服务端同大版本**的客户端（本例 `postgresql-client-17`）。

**11.3 备份演练（存储三档）— 新增 compose 命名卷取流模式**

W10 把三档换成本地磁盘后，`storage_hot/warm/cold` 是 **compose 命名卷**，宿主目录不可直接 tar。`scripts/backup_drill.sh` 因此加了 `STORAGE_MODE`：

| 模式 | 取数方式 | 本次验证 |
| --- | --- | --- |
| `compose` | `docker compose exec -T api tar -czf - -C /data <档>` 直接从运行中的 api 容器取流 | 用 docker 桩验证脚本分支：三档取流 → 清单 → 解包校验全绿（**桩口径**，真机需再跑一次） |
| `dir` | 直接 tar 宿主目录（开发/CI 的 `./var/storage*`） | 真实执行：三档 tar → `MANIFEST.sha256` → `sha256sum --check` 全 OK → 解包后 9 个文件 → `[5/5] 演练通过`，exit 0 |
| `auto`（默认） | 有运行中的 api 容器走 compose，否则走 dir | — |

本轮复跑还修掉两个脚本缺陷（都会让演练结论失真，属真实 bug 而非环境问题）：

1. **相对 `BACKUP_DIR` 下 `cd` 到隔离目录后清单路径失效**：`sha256sum --check
   "${DRILL_ROOT}/MANIFEST.sha256"` 里的相对路径在 `cd` 之后指向错位置，实测报
   `FAIL: 恢复校验不一致——备份不可用，exit 4`（假故障）。现开工即把 `DRILL_ROOT`
   归一为绝对路径。
2. **缺失存储档被静默跳过仍报「通过」**：原逻辑对不存在的档只打印一句「跳过」，
   温/冷档没备上也能拿到 exit 0。现默认 **exit 6**，只有显式
   `ALLOW_MISSING_TIERS=1` 才允许跳过，且 `DRILL-REPORT.txt` 里列出未备份档位。

负向对照（缺温档）：默认 → `EXIT=6`；`ALLOW_MISSING_TIERS=1` → exit 0 且报告
`未备份档位: nope`。这两条已实测。

发布机上的推荐用法（库 + 三档一次跑完，注意库那部分仍是破坏性口径，见 11.2）：

```bash
bash scripts/backup_drill.sh                                  # auto：compose 取流三档 + pg_dump
SKIP_PG=1 bash scripts/backup_drill.sh                        # 只演练存储层
STORAGE_MODE=dir STORAGE_DIR=./var/storage bash scripts/backup_drill.sh   # 开发/CI
```

产物：`var/backup-drill/<run-id>/{geodata.sql.gz,storage_*.tar.gz,MANIFEST.sha256,DRILL-REPORT.txt}`。

**11.4 压测（沙箱口径，不能当发布机容量结论）**

真实 API 实例（SQLite + 本地磁盘 4 MiB blob，目录为空）：

| 阶段 | 参数 | 结果 |
| --- | --- | --- |
| 检索 | 200 请求 / 并发 8 | `p50=7.43ms p95=21.74ms p99=37.38ms errors=0` → `RESULT: PASS`（目标 P95 < 1000ms） |
| 下载 | 16 线程 / 10s / 4 MiB 对象 | `successes=849 errors=0 max_concurrent=16 throughput=356.1MB/s` → `RESULT: PASS`（目标并发 ≥ 10） |

口径限制（写进结论前必须带上）：检索走的是**空目录**（没有 pgSTAC 空间索引），下载走的是**同机本地磁盘**，两者都不代表生产（pgSTAC + 真实对象存储 + 发布机网络）。发布机复跑：

```bash
python3 backend/scripts/loadtest.py --base-url http://localhost:8010 \
    --search-requests 200 --search-concurrency 8 --json-out var/loadtest-search.json
python3 backend/scripts/loadtest.py --base-url http://localhost:8010 \
    --api-key <gk_...> --dataset-id 1 --download-workers 16 --download-seconds 10 \
    --json-out var/loadtest-download.json
```

**11.5 仍未在真机验证（不要当成已验证）**

- 有真实采集数据后的 STAC 资产下载（`--require-items` 那一步）；
- 发布机上的破坏性库演练：2026-12-28 首跑未进到 DROP（宿主无 `psql`/`pg_dump` → 127；预检 v3 版本串解析 bug → exit 4，已修），业务表未被触碰；**正演练与负向对照仍待在该机执行**，路径见 §11.2.1；
- 真实命名卷上的 compose 取流（本次只有 docker 桩）；
- 发布机网络/对象存储下的压测数字；
- pg_dump 与 tar 产物的异机存档、crontab 装机与日志轮转。

**代码基线**：后端 `391 passed / 6 skipped`（新增 1 个一致性守卫用例）。
