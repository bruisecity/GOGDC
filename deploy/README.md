# GOGDC 部署指南

系统部署的流程说明与编排脚本。脚本封装见 `deploy/deploy.sh`，生产环境变量样例见
`deploy/env.prod.example`。**发布当天的执行顺序、逐步判据、故障处置与回滚口径见
`docs/W9-DEPLOY-RUNBOOK.md`（W9 发布手册），本文只讲形态与配置项。**


## 1. 部署形态

单机 / 联调口径为根目录 `docker-compose.yml` 的 6 个服务：

| 服务 | 镜像 / 构建 | 对外端口 | 职责 |
| --- | --- | --- | --- |
| db | `ghcr.io/stac-utils/pgstac` | 5432 | 业务库 + pgSTAC 编目（同库） |
| redis | `redis:7-alpine` | 6379 | Celery broker |
| api | `backend/` 构建 | 8010（容器内 8000） | FastAPI 应用（`/healthz` 探活） |
| worker | 同 api 镜像 | — | Celery worker：采集 → 检测 → 编目 → 存储链路 |
| beat | 同 api 镜像 | — | Celery beat：每 5 分钟一轮多源派发 + 每日生命周期迁移 + 每小时水位巡检 |
| portal | `frontend/` 构建 | 4183（容器内 80） | 门户 + 中台前端（nginx 托管，`/api` `/stac` 反代到 api） |

**存储没有独立服务**：热/温/冷三档是三个卷（`storage_hot` / `storage_warm` / `storage_cold`），分别挂到 api 与 worker 的 `/data/{hot,warm,cold}`；档位到目录的映射写在 `backend/config/storage.yaml`（挂载进容器，路径 `/srv/config/storage.yaml`）。为什么不用 MinIO 容器见 `docs/W9-DEPLOY-RUNBOOK.md` 注意事项 18。

api / worker / beat / portal 之间的依赖由 compose `depends_on` + healthcheck 门控；
脚本在每一步探活后再进入下一步，等价于把启动顺序显式化。

## 2. 环境要求

- Docker 与 compose v2（脚本会检查）。
- 存储落点引导（bootstrap）在 api 镜像内执行，**不要求宿主机 Python 环境**；同一命令按 `storage.yaml` 的 route 建目录或建桶。
- Alembic 迁移同样在 api 镜像内执行（`alembic` 已在 `backend/requirements.txt`）。
- 发布机需能访问 `docker.io` 与 `ghcr.io`（或配 registry 加速 / 预置镜像）；拉不动的表现是 `docker compose build` 报 `DeadlineExceeded`，首跑脚本 S1 会在 build 前逐镜像预取并给出结论。

## 3. 首次部署（dev / 联调）

```bash
cp .env.example .env        # dev 样例（compose 已把 dev 值内联在 environment，.env 供宿主机侧脚本与记录用）
bash deploy/deploy.sh       # 全流程一键编排
```

发布日（生产首跑）用 `bash deploy/w9-first-run.sh`：在 `deploy.sh` 四步之外补齐变量注入校验、迁移后业务表数校验、`/readyz` 逐项判定、门户、STAC 与当日巡检共 9 段检查，逐项输出 `PASS / WARN / SKIP / FAIL` 并给出处置指向，日志落 `var/w9-first-run-<时间戳>.log`；`--preflight` 只做发布前自检。完整口径与故障对位见 `docs/W9-DEPLOY-RUNBOOK.md`。

脚本四步（也可单独执行同名子命令）：

1. **infra**：`docker compose up -d db redis` 并逐个探活（`pg_isready` / `redis-cli ping`）。
   存储无独立服务可探，三档落点在 bootstrap 步骤建目录并写读删自检。
2. **migrate**：`docker compose run --rm --no-deps api alembic upgrade head`——
   开发/CI/生产同一迁移路径，幂等可重复执行。
   schema 由 Alembic 落库，`migrations/env.py` 已把 `search_path` 锁定为 `public`
   （W7 修复的 pgstac 镜像 search_path 劫持问题；**勿用 psql 手工灌 DDL**）。
3. **bootstrap**：建热/温/冷三档落点（幂等）+ 写读删自检。脚本把
   `python -m app.tools.storage_check --ensure --probe` 放进 api 容器执行：
   file 路线建目录，object 路线建桶；映射与来源标签由 `backend/config/storage.yaml`
   决定，可用 `STORAGE_ROUTE` / `STORAGE_ROOT` / `STORAGE_DIR` 等临时覆盖。
4. **app**：`docker compose up -d api worker beat portal`，随后 **verify**：
   `curl http://localhost:8010/healthz` 与门户 `http://localhost:4183` 探活。

部署完成后的验收口径（对应 W7 验收）：

- `GET /healthz` 返回正常（仅进程存活）；**依赖是否真的就绪看 `GET /readyz`**：
  DB（`SELECT 1` + pgstac schema）、Redis、存储端点逐项探测，任一失败返回 503。
- 门户与 `#/console` 数据中台可打开。
- 备份恢复演练：`bash backend/scripts/backup/backup_restore_drill.sh "postgresql://..."`
  期望 `RESULT: PASS`（CI 门禁同款脚本，见 W7 文档）。
- 压测工具：`backend/scripts/loadtest.py`（目录检索 P95 与下载并发两项指标）。

## 4. 生产部署要点

- **存储落点**：dev 默认 file 路线（三个卷）；生产二选一 ——
  ① object 路线接 Ceph RGW：把 `storage.yaml` 的 `route` 改成 `object`，endpoint/桶名/凭据变量名按部署环境填，
  建桶时注入真实凭据 `S3_ENDPOINT=http://<rgw>:8080 S3_ACCESS_KEY=... S3_SECRET_KEY=... bash deploy/deploy.sh bootstrap`；
  ② file 路线挂共享存储：`local.root` 指到共享根，`local.dirs` 用绝对路径（每个档位独立挂载点）。
  Ceph RGW 接入细节见 `docs/W5-STORAGE-LIFECYCLE.md` 的 runbook 部分。
- **环境变量**：全部「待填真实信息」字段见 `deploy/env.prod.example`，凭据经部署环境
  注入，不落仓库。注意 compose 的 `environment` 是**字面值**（无 `${VAR}` 占位），
  `--env-file` 不会覆盖它们——生产需用 override 文件或把 `environment` 改成占位符形式，
  详见 `docs/W9-DEPLOY-RUNBOOK.md` 注意事项 1。
- **镜像锁定**：pgstac 镜像生产建议锁定具体小版本 tag（compose 当前 dev 用 `latest`，
  起环境前评审锁定）；api / worker / beat / portal 四服务共用同一份构建产物，
  必须同版本发布（beat 的周期任务签名与 worker 的消费端要求一致）。
- **备份演练排期**：`backup_restore_drill.sh` 的灾难口径是「DROP 全部业务表后从备份
  恢复、行数逐一核对」，建议低峰期定期执行；生产另需把 pg_dump 产物按异地留存策略归档。
- **升级流程**：先 `bash deploy/deploy.sh migrate`（幂等），再滚动重启
  `api worker beat portal`；worker/beat 停机窗口内采集任务由 Redis 队列与 cron 到期
  判定兜底（错过的周期下一轮补判）。

## 4.1 出问题先取证

`bash deploy/diag.sh` 是只读诊断（容器状态 + 退出码 + 日志尾部 + `/readyz` + 存储映射 + 端口占用），自解析仓库根、带 `-f` compose 文件，不依赖当前目录；只打印不改状态，退出码恒 0。

## 5. 每日健康巡检与故障告警

`deploy/healthcheck.sh`：部署环境巡检 + 故障告警，可手动运行，也可经 crontab 每日调度。

**巡检项**（默认 12 项，与部署形态一一对应；`portal 反代 /api` 专抓"首页 200 但反代 502"这种半挂状态）：

- db：`pg_isready`（经 compose exec）；redis：`ping` 应答 PONG
- storage：`python -m app.tools.storage_check --probe` —— 三档落点写读删自检
  （file 路线查目录可写，object 路线查桶可用；目录被删/盘满/只读挂载都会在这里暴露）
- api：`/healthz` HTTP 探活；portal：门户首页 HTTP 探活；portal 反代：`/api/healthz` HTTP 探活
  （nginx 上游解析过期（api 重建换 IP）时首页仍 200、`/api` `/stac` 全 502，这一项专门抓这种半挂）
- 容器运行态：db/redis/api/worker/beat/portal 全部在运行（共 6 项）。
  运行≠健康：应用层水位巡检由 beat 内置的每小时任务覆盖（W5），本脚本补的是基础设施层与存储落点。

**告警口径**（与 W5 存储水位告警同一套环境变量与语义）：

- `ALERT_WEBHOOK_URLS` 逗号分隔多路，逐路独立送达；每路最多 `ALERT_WEBHOOK_RETRIES`
  （默认 3）次，重试间隔 `0.5s × 已失败次数`（默认 3 次时实际 0.5s / 1s），HTTP 2xx 视为送达成功；
- 未配置 webhook 时仅落巡检日志（同 W5「审计日志兜底」口径，巡检不因告警通道不可用而失败）；
- 载荷 `event`（deploy-healthcheck-fail / -pass）、`source`（gogdc-deploy-healthcheck）、
  `occurred_at`、`checked`、`failed` 字段与 W5 webhook 消费方对齐。

**使用**：

```bash
bash deploy/healthcheck.sh                           # 手动巡检：exit 0=全通过 / 1=有故障
HEALTHCHECK_NOTIFY_OK=1 bash deploy/healthcheck.sh   # 可选：全通过时也发 pass 事件
```

**每日调度**（完整示例见 `deploy/healthcheck.crontab`）：

```cron
30 8 * * * cd /opt/GOGDC && ALERT_WEBHOOK_URLS=<待填告警 webhook> bash deploy/healthcheck.sh >> var/healthcheck.log 2>&1
```

**告警后的处置建议**：容器态故障先 `docker compose ps` 看哪个服务退出，再
`docker compose logs <svc>` 定位；db/redis 连通性故障查基础设施宿主与容器重启记录；
api 探活失败看 uvicorn 日志；portal 失败先确认 nginx 容器与反代目标。

## 6. 环境变量清单

与 `backend/app/config.py` 读取项一一对应：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_NAME` / `APP_ENV` | geodata-console / dev | 应用名与环境（dev / test / prod） |
| `DATABASE_URL` | 本地 5432 | SQLAlchemy 连接（Alembic 同用） |
| `REDIS_URL` | redis://localhost:6379/0 | Celery broker |
| `PGSTAC_DSN` | 空 | pgSTAC 编目直连（psycopg 原生 DSN） |
| `STORAGE_CONFIG` | 容器内 `/srv/config/storage.yaml` | 存储映射文件路径（compose 把仓库里的 `backend/config/storage.yaml` 只读挂到这里） |
| `STORAGE_ROUTE` | file（compose 现状；配置文件默认 local） | file（本地/共享目录）/ object（Ceph RGW 等 S3 兼容） |
| `STORAGE_ROOT` | /data（compose） | file 路线的目录根；`local.dirs` 里的相对名拼在它下面 |
| `STORAGE_DIR` / `STORAGE_WARM_DIR` / `STORAGE_COLD_DIR` | 空（取配置文件 `local.dirs`） | file 路线逐档覆盖（绝对路径视为独立挂载点） |
| `S3_ENDPOINT` / `S3_REGION` / `S3_BUCKET` / `S3_WARM_BUCKET` / `S3_COLD_BUCKET` | 配置文件 object 段（localhost:9000 / us-east-1 / geodata-hot / -warm / -cold） | 仅 object 路线：endpoint、region、三档桶名 |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | 空 | 仅 object 路线：凭据（变量名由 `object.access_key_env` / `secret_key_env` 声明） |
| `PUBLIC_BASE_URL` | 空 | 门户下载入口前缀（STAC 链接与下载入口同用；生产填 https 对外地址） |
| `ALERT_WEBHOOK_URLS` / `ALERT_WEBHOOK_TIMEOUT` / `ALERT_WEBHOOK_RETRIES` | 空 / 10 / 3 | 水位告警 webhook 多路送达与重试（应用内水位告警与部署巡检共用） |
| `DEFAULT_CATEGORY_CODE` | elevation | 入库未指定分类时的兜底分类（须存在于分类字典，否则 worker 跳过落盘并告警） |
| `SOURCES_CONFIG` | 空 | 源注册表路径覆盖（默认 `backend/config/sources.yaml`，已随镜像打包） |
| 各源 `auth.token_env`（如 `WORLDPOP_TOKEN`） | 无 | 数据源凭证：只写环境变量名，值须注入 api 与 worker |


## 7. 常见问题

- **迁移报 schema 异常 / 表建错 schema**：确认使用本仓库 `alembic upgrade head`
  而非手工 DDL；`migrations/env.py` 与 0001/0002 迁移已内置 `SET search_path TO public`。
- **bootstrap 报 `file 路线缺少 X 档目录配置` / `object 路线缺少凭据`**：前者查 `storage.yaml` 的
  `local.dirs` 是否三层齐全（或被覆盖成空值），后者按提示注入 `object.access_key_env` 声明的变量；
  dev 下不注入凭据就跑 file 路线即可（`STORAGE_ROUTE=file bash deploy/deploy.sh bootstrap`）。
- **重复执行**：`infra` 幂等；`migrate` 幂等；`bootstrap` 幂等（目录/桶已存在视为成功，自检键跑完即删）；
  `app` 重建不存在的容器、已在跑的不动。
