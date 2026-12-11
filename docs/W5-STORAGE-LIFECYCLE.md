# W5 交付记录：存储分层与生命周期、容量水位监控（2026-12-21 ~ 12-25）

对应排期第 8 章 W5：「存储分层与生命周期规则、容量水位监控；压测脚本与
备份演练预案」。验收标准：**热 / 温 / 冷迁移策略生效；水位告警可达**。

W5 验收任务拆分与逐条落地：

| 验收项（切片） | 状态 | 实现位置 |
| --- | --- | --- |
| A1 存储分层：S3/Ceph RGW 适配（W3 预留位补齐） | ✅ | `app/services/s3_store.py`：`S3CompatBlobStore`（path-style + AWS SigV4 签名，标准库实现不引 boto3；传输层与时钟可注入，离线可测）；`BlobStore` 协议增补 `delete`（迁移删源所需） |
| A2 热/温/冷迁移策略生效 | ✅ | `app/services/tiering.py`：`TieredBlobStores` 三档路由 + `migrate_blob`（写目标→回读校验→删源；校验不过绝不删源；目标同键同内容时幂等补删）；`validate_transition` 强制只向下迁移 |
| B1 生命周期规则 | ✅ | `app/services/lifecycle_service.py`：策略 JSON（`transitions: [{target_tier, bucket, after_days}]`）解析校验；按 `last_access_at`（缺失回退 `created_at`）算闲置天数、多条命中取最深一档；迁移改挂桶 + `used_bytes` 双向结转 + 审计 |
| B2 周期执行 | ✅ | `app/worker/tasks/storage.py`：`storage.lifecycle_pass`（每日）+ `storage.watermark_check`（每小时）celery beat 调度；控制台 `POST /api/console/storage/lifecycle/run` 可手动触发 |
| C1 容量水位监控 + 80% 告警线 | ✅ | `app/services/watermark_service.py`：水位 = used/quota，`quota_bytes` 即 80% 告警线口径；恰好 80% 即告警；幂等去重（仍告警不重复、回落落「恢复」、再越线再告警） |
| C2 水位告警可达 | ✅ | 告警/恢复落 `AuditLog`（operation=容量水位），经 W4 审计控制台 `GET /api/console/audit-logs?operation=容量水位` 检索到（测试 `test_watermark_alert_reachable_via_audit_console` 全链路断言）；存储控制台 `GET /api/console/storage/watermark` 快照 + `POST .../watermark/check` 巡检 |
| D1 压测脚本 | ✅ | `scripts/loadtest_api.py`：固定并发 × 时长压测（RPS / p50/p95/p99 / 错误数，可 `--json-out` 留档、`--api-key` 认证）；本地桩服务器实测 581.9 RPS / p95 3.9ms / 0 错误 |
| D2 备份演练预案 | ✅ | `scripts/backup_drill.sh`（本文件 §备份演练预案）+ 本预案文档；合成数据实测演练通过（清单校验 + tar 恢复 + 报告落盘） |

## 存储分层与迁移（切片 A）

- **路线解耦**：`storage_key` 全局相对键不变，tier 挂在桶上（W2 模型已预留
  `StorageBucket.tier/lifecycle_policy/quota_bytes`）。file 路线三档各一个
  目录（热档沿用 `STORAGE_DIR`，向后兼容 W3 落盘路径）；object 路线 S3 三桶
  （`S3_BUCKET` / `S3_WARM_BUCKET` / `S3_COLD_BUCKET`，`S3_ACCESS_KEY` /
  `S3_SECRET_KEY` 环境注入）。
- **迁移安全**：`migrate_blob` 先写目标、回读逐字节校验、再删源；目标已有
  同键不同内容对象时拒绝迁移保住源端。宁可冗余、不可丢数据。
- **SigV4**：canonical request + HMAC 链全标准库；`x-amz-date`/签名对注入
  时钟确定性可测（`test_signature_deterministic`）。

## 生命周期规则（切片 B）

- 策略配在桶上：`POST /api/console/storage/buckets/{id}/policy`
  （`storage:写`），目标档必须低于本桶层级（422 拒绝向上配置）。
- 闲置天数同时满足多条取最深一档：闲置 200 天直接 热→冷，不中途落温。
- 每轮迁移：blob 搬移 + `StorageObject.bucket_id` 改挂 + 两桶 `used_bytes`
  结转 + 一条「存储迁移」审计（含 from/to 层级、key、字节数）；幂等复跑
  已迁移对象不重复计数。
- 策略非法（解析失败 / 目标桶层级不符）不阻断其他桶：落「生命周期·失败」
  审计后继续。

## 容量水位监控（切片 C）

- `GET /api/console/storage/buckets`：桶清单带水位快照（`storage:读`）。
- `GET /api/console/storage/watermark`：水位只读快照（告警线 0.8）。
- `POST /api/console/storage/watermark/check`：巡检落告警/恢复审计
  （`storage:写`）；worker `storage.watermark_check` 每小时同口径巡检。
- **webhook 送达（补齐轮）**：告警/恢复状态变化时同步 POST JSON 到
  `ALERT_WEBHOOK_URLS`（逗号分隔多路，逐路独立送达）；每路独立重试
  （`ALERT_WEBHOOK_RETRIES`，默认 3 次，指数退避 0.5s/1s/1.5s，2xx 即成功）；
  送达结果（url/result/attempts/error）回写该条审计 `detail.webhook`，
  **webhook 全路失败不影响审计落库**——审计日志始终是可达兜底通道。
  未配置 URL 时行为与原版一致（仅审计通道）。载荷含
  `event(告警/恢复) / source / alert_ratio / bucket / tier / used_bytes /
  quota_bytes / ratio / status / occurred_at`。
- RBAC：admin 全权；operator 读写；auditor 只读；researcher/guest 403。

## 压测脚本（切片 D1）

```bash
python3 scripts/loadtest_api.py --base-url http://localhost:8000 \
  --paths /healthz,/api/datasets --concurrency 8 --duration 30 \
  --api-key gk_xxx --json-out loadtest.json
```

用途：容量水位告警的配套验证——压测推高 `used_bytes` / 请求水位，观察
`POST /api/console/storage/watermark/check` 的告警落审计与审计控制台检索。

## 备份演练预案（切片 D2）

**目标**：验证「业务库（pgSTAC 同库）+ 存储三档目录」的备份可恢复。

**频率**：每季度一次完整演练；生产变更（迁移策略调整 / 存储扩容）后加练。

**步骤**（`scripts/backup_drill.sh`，退出码非 0 即演练失败）：
1. `pg_dump` 业务库 → `geodata.sql.gz`（`PG_DSN` 可配，`SKIP_PG=1` 跳过）；
2. 三档存储 tar.gz。**W10 起三档是 compose 命名卷** `storage_hot/warm/cold`
   （宿主路径不可见），脚本因此有 `STORAGE_MODE`：
   - `compose`（默认 auto 探测到 `api` 在跑就选它）：`docker compose exec -T api
     tar -czf - -C /data <tier>` 流式取档，不经宿主目录；
   - `dir`：旧口径，直接 tar `STORAGE_DIR` / `WARM_DIR` / `COLD_DIR`；
   - 任一档缺失默认 **exit 6**（备份覆盖不全不得报通过）；dev 只跑热档时显式
     `ALLOW_MISSING_TIERS=1`，报告会列出未备份档位；
3. 生成 SHA256 清单 `MANIFEST.sha256`；
4. 隔离目录「从备份介质读回」逐文件校验 + tar 完整性（`tar -tzf`）+ 解包恢复验证；
5. 落 `DRILL-REPORT.txt`（时间 / 库 / 目录 / 存储模式 / 未备份档位 / 结果）。

**退出码**：0 通过 / 2 `pg_dump` 失败 / 3 清单生成失败 / 4 校验或 tar 损坏 / 6 存储档缺失。

**失败处置**：步骤 4 校验不一致 → 备份不可用 → 立即停对应写入（operator
在存储控制台暂停采集落盘）→ 上报管理员 → 重做备份并复练；演练产物保留
3 个季度供审计。

**RTO/RPO 口径**：全量备份每日一次（cron 与生命周期任务错峰），RPO=24h；
恢复演练目标 RTO=2h（pg 恢复 + 三档目录解包 + `readyz` 探活通过）。

## 验证证据

- 后端全量 `python3 -m pytest tests -q` → **159 passed**（W4 118 例全保留，
  新增 41 例：S3 兼容存储 7 —— SigV4 签名/确定性/get·exists·delete 行为/
  非法端点与键拦截/中文键编码；分层迁移 8 —— 迁移方向校验/跨档搬移/
  幂等重放/同键冲突保源/缺源报错/本地 delete；生命周期 12 —— 策略解析
  合法与 6 类非法/最深档选择/回退 created_at/迁移执行与审计/幂等/失败兜底/
  链式下沉/层级冲突；水位 4 —— 边界(恰 80% 告警)/告警一次落库/恢复再告警/
  正常静默；存储 API 10 —— RBAC 矩阵/水位快照/巡检/告警经审计控制台可达/
  策略配置校验/迁移触发端到端）。
- `scripts/loadtest_api.py` 桩服务器实测：581.88 RPS，p50 2.3ms /
  p95 3.9ms / p99 5.1ms，0 错误，JSON 报告落盘。
- `scripts/backup_drill.sh` 合成三档目录实测：清单校验 OK、tar 恢复 5 文件、
  演练报告落盘，退出码 0。
- **W9/W10 复练（2026-12-11）**：`dir` 模式三档真目录 → 3 个 tar 包 + 清单校验 +
  9 文件恢复，退出码 0；同时补两个脚本缺陷——① 相对 `BACKUP_DIR` 下 `cd` 到隔离
  目录后清单路径失效，误报「备份不可用」（现归一为绝对路径）；② 缺失存储档被
  静默跳过仍报通过（现默认 exit 6，`ALLOW_MISSING_TIERS=1` 才允许跳过并在报告
  列明）。负向对照 exit 6 实测。`compose` 模式改由 `docker compose exec -T api
  tar -czf -` 取流，本地无 docker 时用桩（`tools/w9stub/docker`）验证参数链与
  产物完整性通过，**真实命名卷仍待发布机复跑**（见 `docs/W9-DEPLOY-RUNBOOK.md` §11.3）。
- CI：backend job（159 例）+ frontend job（6 例 + build）+ migrate-smoke
  （pgSTAC 真库契约，本轮无 schema 变更，门禁原样通过）。
- **告警送达补齐轮**：告警服务单测 7 例（首试成功不退避 / 重试后成功
  记 attempts / 全失败记 error / 非 2xx 与异常同样重试 / 多路独立 /
  空路拒绝 / 恢复事件载荷）+ 水位集成 5 例（送达结果回写审计 detail /
  **webhook 全失败时告警审计照落（兜底）** / 恢复事件同样送达 /
  未配置默认不推送且幂等 / 无状态变化不推送）；离线全量 172 passed（+6 skipped 真机套件）。
- **真机联调补充**（部署环境联调轮）：MinIO 单机实例
  （RELEASE.2025-07-23T15-54-02Z）上 `tests/test_s3_integration.py`
  **6/6 通过**（桶管理幂等 / 协议往返 / 键安全 / 中文键 / 三桶迁移 /
  生命周期引擎端到端）；`scripts/s3_bootstrap.py` 建三档桶实测幂等（新建→
  已存在跳过）；离线套件 160 例 + 联调套件（无对端自动跳过）。

## 部署环境联调（W5 记录：MinIO 实测；W10 起 dev 改本地磁盘，Ceph RGW runbook 保留）

`S3CompatBlobStore` 已完成**真实 S3 兼容集群联调**：本地起 MinIO
（RELEASE.2025-07-23T15-54-02Z，linux-amd64 单机实例），跑通
`tests/test_s3_integration.py` 真机套件 **6/6 通过**：

1. 桶管理：`create_bucket`（SigV4 签名 PUT /{bucket}/）+ 幂等重跑 +
   `bucket_exists`；
2. 对象协议：put/get/exists/delete 往返、缺失对象 404 报错、键安全拦截；
3. 中文键（URL 编码寻址）往返读写删除；
4. **热→温→冷三桶迁移全链路**（TieredBlobStores + migrate_blob，
   含幂等重放补删源路径）；
5. **生命周期引擎端到端**（`run_lifecycle_pass` 真机版）：策略评估 →
   blob 迁移 → `StorageObject` 改挂桶 → 两桶 `used_bytes` 结转 →
   「存储迁移」审计落库，全流程在真实集群上通过。

联调套件默认跳过（无对端时 CI 不受影响），部署环境按环境变量启用：

```bash
S3_IT_ENDPOINT=http://127.0.0.1:9000 \
S3_IT_ACCESS_KEY=geoadmin S3_IT_SECRET_KEY=geodata-secret-123 \
PYTHONPATH=.ci_deps python3 -m pytest tests/test_s3_integration.py -v
```

### dev / 联调环境（W10 起：本地磁盘三档目录）

- **栈内已无对象存储容器**。W9 第二次真机首跑的实测证据：`docker pull
  minio/minio:latest` 返回 `manifest unknown`（上游已停止分发社区镜像），
  同批其余五张镜像全部拉取成功 → MinIO 技术栈判定为**不可沿用**，
  `docker-compose.yml` 移除该服务，api / worker 改为
  `STORAGE_ROUTE=file` + `STORAGE_ROOT=/data`，三档落到三个命名卷
  `storage_hot` / `storage_warm` / `storage_cold`（容器内 `/data/hot|warm|cold`）。
- **物理落点由配置文件声明**：`backend/config/storage.yaml`（`version: 1`）
  写 route、三档逻辑桶名、`local.root` 与 `local.dirs`；compose 把该文件
  只读挂到 `/srv/config/storage.yaml`（`STORAGE_CONFIG` 指向它）。
  `dirs` 的值既可以是相对名（拼在 `root` 后），也可以是绝对路径（不再拼
  root）——把热档放 SSD、冷档放 NAS 时，直接给该档写绝对路径即可，不改代码。
- 起环境后建三档目录并做写-读-删自检（幂等，可反复跑）：

```bash
docker compose up -d db redis
docker compose run --rm --no-deps api python -m app.tools.storage_check --ensure --probe
# 只打印当前生效映射与来源标签，不建目录、不写盘：
docker compose exec -T api python -m app.tools.storage_check
```

- 历史证据（W5 联调轮，**当时**的 MinIO 单机实例，保留作 `S3CompatBlobStore`
  协议实现的真机依据）已在上文「部署环境联调」记录；那套编排现已不再存在于
  compose，配置项 `MINIO_IMAGE` / `MINIO_ROOT_USER` 一并作废。

### Ceph RGW（生产接入 runbook）

1. **RGW 侧用户**（Ceph 管理节点）：
   `radosgw-admin user create --uid=geodata --display-name="GOGDC"`
   → 记下 `access_key` / `secret_key`；
2. **配置与环境变量**：`backend/config/storage.yaml` 里 `route: object`，
   `object.endpoint` 指向 `http://<rgw-host>:8080`（path-style），
   `object.access_key_env` / `secret_key_env` 声明凭据的**环境变量名**
   （默认 `S3_ACCESS_KEY` / `S3_SECRET_KEY`），`object.region` 由 RGW 侧要求
   决定（通常任意非空即可，默认 us-east-1）；
   三桶名写在 `buckets:`（默认 `geodata-hot` / `geodata-warm` /
   `geodata-cold`，可用 `S3_BUCKET*` 覆盖）。**凭据值只经环境变量注入**，
   不写配置文件、不进代码、不入库（与 `backend/config/sources.yaml` 同口径）。
3. **建桶**：`bash deploy/deploy.sh bootstrap`（容器内执行
   `python -m app.tools.storage_check --ensure --probe`，同一套 SigV4 签名，
   幂等；RGW path-style 与 S3 同口径）。配置文件改完 `docker compose restart
   api worker` 生效，`python -m app.tools.storage_check` 可打印生效映射与
   来源标签（配置 / 环境变量 / 默认值）用于核对；
4. **联调验收**：设置 `S3_IT_ENDPOINT=<rgw>` + 凭据，跑
   `tests/test_s3_integration.py` 6 例（桶管理 / 协议往返 / 中文键 /
   三桶迁移 / 生命周期端到端），全绿即接入完成；
5. **上线观察**：worker beat 每小时 `storage.watermark_check`、每日
   `storage.lifecycle_pass`；审计控制台按
   `operation=存储迁移 / 容量水位` 检索迁移与告警记录。

本节 W5 的 MinIO 真机证据只证明 `S3CompatBlobStore` 的协议实现可对真实 S3
兼容集群工作；**不等于 MinIO 技术栈可沿用** —— W9 第二次真机首跑实测
`minio/minio:latest` 已 `manifest unknown`（上游停止分发社区镜像），故 dev /
联调栈在 W10 改为本地磁盘三档目录（见下节「已知边界与风险」与
`backend/config/storage.yaml`）。Ceph RGW 仍按上述 runbook 接入，协议同 S3。

## 已知边界与风险

- ~~object 路线真机联调待部署环境~~ → 已完成 MinIO 真机联调（W5 记录，见上节
  「部署环境联调」）；**但 W9 实测 `minio/minio` 镜像已不可拉取，MinIO 技术栈
  判定为不可沿用**：dev / 联调栈改本地磁盘三档目录 + `backend/config/storage.yaml`
  映射，生产仍走 object 路线接 Ceph RGW（S3 同协议，先在 RGW 创建用户并注入凭据）。
- ~~水位告警仅审计日志送达~~ → 已补齐 **webhook 送达与重试**
  （`ALERT_WEBHOOK_URLS` 多路 + 指数退避重试 + 送达结果回写审计
  `detail.webhook`，失败不影响审计兜底）；接入 IM（飞书/钉钉）只需
  把对应机器人 webhook 填入 `ALERT_WEBHOOK_URLS`。
- 冷档对象暂不归档压缩（冷档即低成本存储），归档压缩为后续优化项。
