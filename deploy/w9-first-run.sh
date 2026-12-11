#!/usr/bin/env bash
# W9 首跑执行器：按 docs/W9-DEPLOY-RUNBOOK.md 在真实 Docker 栈上完成首次部署。
#
# 逐步执行 runbook 第 2 节的 Step 0–6 与第 5 节的验收清单，每步打印判据结果，
# 产出 var/w9-first-run-<ts>.log，并在末尾给出 PASS / FAIL 摘要与差异回填提示。
#
# 用法：
#   bash deploy/w9-first-run.sh                # 完整首跑（build / 起栈 / 迁移 / 建落点 / 验收）
#   bash deploy/w9-first-run.sh --preflight     # 只跑前置检查，不 build、不改动栈状态
#
# 存储口径（W10）：栈内不跑对象存储容器，热/温/冷三档落点由 backend/config/storage.yaml
# 的映射决定（compose 以 STORAGE_ROUTE=file + 三个卷挂载）。S4 用 app.tools.storage_check
# 建目录并做写读删自检；走 Ceph RGW 时把该配置 route 改成 object 或注入 STORAGE_ROUTE=object。
#
# 可选环境变量：
#   PROD=1                  按生产口径检查变量覆盖（默认只告警、不阻断）
#   STORAGE_ROUTE=file|object  临时覆盖配置文件的 route（透传给 S4）
#   STORAGE_ROOT=<路径>     临时覆盖三档目录根（透传给 S4）
#   STORAGE_CONFIG=<路径>   临时指定映射文件（透传给 S4）
#   PULL_TIMEOUT=300        单次镜像拉取超时秒数
#   ALLOW_UNPINNED_PGSTAC=1 允许 pgstac 用 latest（仅 dev；生产禁止）
#   API_PORT=8010    api 宿主机端口（Portainer 等占用 8000，默认已让开；再冲突改这里，如 8020）
#   PORTAL_PORT=4183 门户宿主机端口（再冲突改这里，如 4193）
#   APP_BASE=http://localhost:8010   API 基址（反代场景改成对外地址，优先于 API_PORT）
#   PORTAL_BASE=http://localhost:4183  门户基址（优先于 PORTAL_PORT）
#   ALERT_WEBHOOK_URLS      透传给 deploy/healthcheck.sh
#
# 退出码：0 = 首跑通过；1 = 有步骤 FAIL；2 = 前置条件缺失，未开始执行。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MODE="full"
[ "${1:-}" = "--preflight" ] && MODE="preflight"

TS="$(date '+%Y%m%d-%H%M%S')"
mkdir -p var
LOG="var/w9-first-run-${TS}.log"

API_PORT="${API_PORT:-8010}"
PORTAL_PORT="${PORTAL_PORT:-4183}"
API_BASE="${APP_BASE:-http://localhost:${API_PORT}}"
PORTAL_BASE="${PORTAL_BASE:-http://localhost:${PORTAL_PORT}}"
# 存储映射透传：容器内 api 已按 compose 的 STORAGE_ROUTE=file / STORAGE_ROOT=/data 起，
# 这里只把宿主机显式给出的覆盖项带到 S4（不设则完全按 storage.yaml 生效值）
for v in STORAGE_ROUTE STORAGE_ROOT STORAGE_CONFIG; do
  [ -n "${!v:-}" ] && export "${v?}"
done

# 判定结果登记：每项一行 "状态|步骤|说明"
ROWS=()
row() { ROWS+=("$1|$2|$3"); }

step() { printf '\n== %s ==\n' "$*"; }
ok()   { printf '  [ok]     %s\n' "$*"; row PASS "$CURRENT_STEP" "$*"; }
warn() { printf '  [warn]   %s\n' "$*"; row WARN "$CURRENT_STEP" "$*"; }
skip() { printf '  [skip]   %s\n' "$*"; row SKIP "$CURRENT_STEP" "$*"; }
bad()  { printf '  [FAIL]   %s\n' "$*"; row FAIL "$CURRENT_STEP" "$*"; }
die()  { bad "$1"; [ -n "${2:-}" ] && printf '  处置：%s\n' "$2"; summary; exit 1; }

summary() {
  local p f w s line
  p=0; f=0; w=0; s=0
  printf '\n== 首跑摘要（模式 %s）==\n' "$MODE"
  printf '  %-4s %-16s %s\n' 状态 步骤 说明
  for line in "${ROWS[@]}"; do
    IFS='|' read -r st sp note <<< "$line"
    printf '  %-4s %-16s %s\n' "$st" "$sp" "$note"
    case "$st" in PASS) p=$((p+1));; FAIL) f=$((f+1));; WARN) w=$((w+1));; SKIP) s=$((s+1));; esac
  done
  printf '\n  合计：PASS %d / WARN %d / SKIP %d / FAIL %d\n' "$p" "$w" "$s" "$f"
  printf '  日志：%s\n' "$LOG"
  if [ "$f" -gt 0 ]; then
    printf '  RESULT: FAIL —— 按 docs/W9-DEPLOY-RUNBOOK.md 第 7 节处置，差异回填手册\n'
    return 1
  fi
  if [ "$s" -gt 0 ]; then
    printf '  RESULT: PASS（含 %d 项 SKIP，未覆盖项已在上面列出）\n' "$s"
    return 0
  fi
  printf '  RESULT: PASS\n'
  return 0
}

have() { command -v "$1" >/dev/null 2>&1; }
compose() { docker compose "$@"; }

# ---------------------------------------------------------------- Step 0 前置
preflight_static() {
  CURRENT_STEP="S0-静态"
  step "S0 前置检查（不依赖容器）"

  if have curl; then ok "curl 可用"; else bad "缺少 curl（healthcheck.sh 与全部验收依赖它）"; fi

  local f
  for f in backend/Dockerfile frontend/Dockerfile frontend/nginx.conf backend/config/storage.yaml \
           backend/config/sources.yaml backend/requirements.txt deploy/deploy.sh deploy/healthcheck.sh deploy/diag.sh; do
    if [ -f "$f" ]; then ok "文件存在：$f"; else bad "缺少 $f（镜像构建或引导会失败）"; fi
  done

  # 存储映射是发布门禁的一部分：缺三档目录/桶声明，S4 与 /readyz 都会挂
  if [ -f backend/config/storage.yaml ]; then
    if grep -q 'dirs:' backend/config/storage.yaml && grep -c '热\|温\|冷' backend/config/storage.yaml >/dev/null; then
      ok "storage.yaml 含三档映射声明"
    else
      warn "storage.yaml 未见 local.dirs 三档声明（object 路线可忽略）"
    fi
  fi

  local ctx
  for ctx in $(grep -E '^ +build: ' docker-compose.yml | sed -E 's/^ +build: //' | sort -u); do
    if [ -d "${ctx#./}" ] || [ "$ctx" = "." ]; then ok "构建上下文存在：$ctx"; else bad "构建上下文不存在：$ctx"; fi
  done

  local pgimage
  pgimage=$(grep -E 'image: .*pgstac' docker-compose.yml | sed -E 's/^ +image: //')
  case "$pgimage" in
    *:latest)
      if [ "${ALLOW_UNPINNED_PGSTAC:-0}" = "1" ]; then
        warn "pgstac 使用 latest（ALLOW_UNPINNED_PGSTAC=1 已放行，仅限 dev）"
      elif [ "${PROD:-0}" = "1" ]; then
        bad "pgstac 使用 latest（$pgimage）：生产必须锁具体小版本（手册第 1 节检查表 + 3 节差异表）"
      else
        warn "pgstac 使用 latest（$pgimage）：dev 可接受，生产发布前须锁具体小版本（PROD=1 会阻断）"
      fi ;;
    "") bad "未在 docker-compose.yml 找到 pgstac 镜像声明" ;;
    *)  ok "pgstac 镜像已锁定：$pgimage" ;;
  esac

  if grep -q '\${' docker-compose.yml; then
    ok 'compose 使用 ${VAR} 占位：--env-file 可生效'
  else
    warn 'compose environment 全为字面值（无 ${VAR}）：--env-file 不会覆盖 dev 凭据，生产需 override 文件'
  fi

  local avail_kb avail_g
  avail_kb=$(df -Pk . | awk 'NR==2{print $4}')
  if [ "${avail_kb:-0}" -gt 100000000 ]; then
    skip "磁盘余量不适用（该文件系统上报伪容量 ${avail_kb}KB，如沙箱 overlay）"
  else
    avail_g=$(( ${avail_kb:-0} / 1048576 ))
    if [ "$avail_g" -ge 10 ]; then ok "磁盘余量 ${avail_g}G（阈值 10G）"; else warn "磁盘余量仅 ${avail_g}G，镜像构建可能失败"; fi
  fi

  if [ -f deploy/env.prod.example ]; then ok "生产变量样例存在：deploy/env.prod.example"; else bad "缺少 deploy/env.prod.example"; fi
}

preflight_docker() {
  CURRENT_STEP="S0-运行时"
  step "S0 容器运行时与 compose 解析"

  if ! have docker; then
    bad "未找到 docker，真实栈首跑无法开始"
    printf '  处置：在有 Docker 的主机执行本脚本；或提供可达的 DOCKER_HOST / SSH 主机后重跑\n'
    summary; exit 2
  fi
  ok "docker 可执行（server $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo 未知)）"

  if ! docker compose version >/dev/null 2>&1; then
    bad "缺少 docker compose v2"
    summary; exit 2
  fi
  ok "docker compose v2 可用"

  if compose config -q >/dev/null 2>&1; then
    ok "docker-compose.yml 解析通过"
  else
    die "docker-compose.yml 解析失败（compose config 报错）" "先修 compose 语法 / 变量引用"
  fi

  local resolved dev_hits k
  resolved="$(compose config 2>/dev/null)"
  dev_hits=$(printf '%s\n' "$resolved" | grep -cE 'postgres:geodata@db:5432|geodata:geodata@db:5432' || true)
  if [ "${dev_hits:-0}" -gt 0 ]; then
    if [ "${PROD:-0}" = "1" ]; then
      bad "生产口径下仍解析出 dev 凭据（$dev_hits 处）：变量未真正覆盖"
    else
      warn "解析结果含 dev 凭据（$dev_hits 处）；生产需 override 后重跑（PROD=1 会阻断）"
    fi
  else
    ok "解析结果无 dev 凭据残留"
  fi

  for k in DATABASE_URL REDIS_URL PGSTAC_DSN PUBLIC_BASE_URL DEFAULT_CATEGORY_CODE; do
    if printf '%s\n' "$resolved" | grep -q " ${k}:" || printf '%s\n' "$resolved" | grep -q " ${k}="; then
      ok "变量已注入：$k"
    else
      warn "解析结果未见 $k（可能走默认值；PGSTAC_DSN 为空会让 STAC 检索为空）"
    fi
  done

  preflight_ports
}

# 宿主机端口占用前置检查：端口冲突在 S5 才爆（up 时 Bind failed），尽早暴露成一条判据。
# 本项目自己的旧容器占端口不算冲突（S5 up 会重建并重绑），别家进程 / 容器占用才算。
preflight_ports() {
  local port names own n
  own="$(compose ps --format '{{.Names}}' 2>/dev/null || true)"
  for port in "$API_PORT" "$PORTAL_PORT"; do
    names=$(docker ps --filter "publish=${port}" --format '{{.Names}}' 2>/dev/null | tr '\n' ' ' | sed -E 's/[[:space:]]+/ /g')
    [ -z "$names" ] && { ok "端口 ${port} 空闲"; continue; }
    # 占用者全是本项目正在跑的容器 → 不算冲突
    for n in $names; do
      if ! printf '%s\n' "$own" | grep -qx "$n"; then
        die "端口 ${port} 已被非本项目容器占用：${names}" \
          "改端口重跑：API_PORT=8010 PORTAL_PORT=4183 bash deploy/w9-first-run.sh（PUBLIC_BASE_URL 同步）；或先释放占用：docker ps --filter publish=${port} → docker rm -f <容器>"
      fi
    done
    warn "端口 ${port} 由本项目旧容器占用（${names}），S5 up 时会重建并重绑"
  done
}

# ---------------------------------------------------------------- Step 1 镜像预取
# 需拉取的镜像 = compose 里 image: 的运行时镜像 + 两个 Dockerfile 的 FROM 基础镜像。
# 目的：把「出网 / registry / 凭据」问题在 build 之前暴露成一条明确判据，
# 而不是让 docker compose build 在某个 target 上飘出 DeadlineExceeded。
collect_images() {
  { compose config 2>/dev/null | grep -E '^ +image: ' | sed -E 's/^ +image: //'
    grep -hE '^FROM ' backend/Dockerfile frontend/Dockerfile 2>/dev/null \
      | awk '{print $2}' | grep -E ':' | grep -vE '^-|\$'
  } | tr -d '"' | sed -E 's/^[[:space:]]+|[[:space:]]+$//g' | grep -v '^$' | sort -u
}

pull_image() { # 镜像（最多 2 次；超时保护防挂死）
  local img="$1" i out
  for i in 1 2; do
    if out=$(timeout "${PULL_TIMEOUT:-300}" docker pull "$img" 2>&1); then return 0; fi
    printf '  [..]   %s 第 %s 次拉取失败：%s\n' "$img" "$i" "$(printf '%s' "$out" | tail -1)"
    [ "$i" -lt 2 ] && sleep 3
  done
  return 1
}

do_images() {
  CURRENT_STEP="S1-构建"
  step "S1 构建前置：镜像可得性（出网 / registry / 凭据问题在这里暴露，而不是 build 里飘 DeadlineExceeded）"
  local imgs img failed=0
  imgs=$(collect_images)
  if [ -z "$imgs" ]; then
    warn "未解析到需拉取的镜像清单（跳过预取；build 阶段仍可能出现 registry 超时）"
    return 0
  fi
  for img in $imgs; do
    if docker image inspect "$img" >/dev/null 2>&1; then ok "本地已有：$img"; continue; fi
    if pull_image "$img"; then ok "已拉取：$img"; else bad "拉取失败：$img"; failed=$((failed+1)); fi
  done
  if [ "$failed" -gt 0 ]; then
    die "$failed 个镜像拉取失败（build 会直接失败，别往下跑）" \
      "1) 配 registry 加速：/etc/docker/daemon.json 加 registry-mirrors 后重启 docker；2) 或在可出网主机 docker pull/save 后 load；3) 见手册第 7 节「构建阶段拉取超时」"
  fi
}

# ---------------------------------------------------------------- Step 1 build（续）
do_build() {
  CURRENT_STEP="S1-构建"
  step "S1 构建镜像（api / worker / beat 为三份独立构建）"
  if ! compose build; then
    die "docker compose build 失败" "看日志是依赖拉取还是网络问题；requirements.txt 变更必须全量 build"
  fi
  ok "镜像构建完成"
  compose images 2>/dev/null || true
  ok "镜像清单已打印（回滚按此 tag）"
}

# ---------------------------------------------------------------- Step 2 infra
wait_for() { # 名称 探活命令...（runbook 口径：60 次 × 2s = 120s）
  local name="$1"; shift
  local i
  for i in $(seq 1 60); do
    if "$@" >/dev/null 2>&1; then
      printf '  [ok]     %s 就绪（第 %s 次探测）\n' "$name" "$i"; row PASS "$CURRENT_STEP" "$name 就绪（第 $i 次探测）"; return 0
    fi
    sleep 2
  done
  bad "$name 120 秒内未就绪"
  return 1
}

do_infra() {
  CURRENT_STEP="S2-基础设施"
  step "S2 基础设施：db(pgSTAC) / redis（存储走容器内目录，无独立存储服务）"
  compose up -d db redis
  wait_for "db(pg_isready)" compose exec -T db pg_isready -U postgres -d geodata || \
    die "db 未就绪" "compose logs db；空卷 initdb 需 user: root 且 POSTGRES_USER=postgres"
  wait_for "redis(ping)" bash -c 'docker compose exec -T redis redis-cli ping | grep -q PONG' || \
    die "redis 未就绪" "compose logs redis；查内存与持久化配置"
  # 存储不做独立服务探活：三档落点由 S4 的 storage_check 建目录 + 写读删自检确认
  skip "存储无独立服务（热/温/冷三档目录在 S4 校验）"
}

# ---------------------------------------------------------------- Step 3 migrate
do_migrate() {
  CURRENT_STEP="S3-迁移"
  step "S3 Alembic 迁移（幂等；禁止 psql 手工 DDL）"
  if ! compose run --rm --no-deps api alembic upgrade head; then
    die "alembic upgrade head 失败" "看迁移日志；search_path 已锁 public，勿手工灌 DDL"
  fi
  ok "alembic upgrade head 退出码 0"
  local tables
  tables=$(compose exec -T db psql -U postgres -d geodata -tAc \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'" 2>/dev/null | tr -d ' \n')
  if [ "${tables:-0}" -gt 0 ] 2>/dev/null; then
    ok "public schema 业务表数量 = $tables"
  else
    die "public schema 无业务表" "核对迁移是否真的落库（search_path 是否被 pgstac 劫持）"
  fi
}

# ---------------------------------------------------------------- Step 4 bootstrap
do_bootstrap() {
  CURRENT_STEP="S4-建落点"
  step "S4 存储落点引导（热/温/冷三档：建目录或建桶 + 写读删自检，幂等）"
  if ! bash deploy/deploy.sh bootstrap; then
    die "bootstrap 失败" "file 路线查 storage.yaml 的 local.root/dirs 与容器卷挂载；object 路线查 S3_ENDPOINT 与凭据注入"
  fi
  ok "三档落点已就绪（映射来自 backend/config/storage.yaml，自检写读删均通过）"
}

# ---------------------------------------------------------------- Step 5 app
do_app() {
  CURRENT_STEP="S5-应用"
  step "S5 起应用服务：api / worker / beat / portal"
  if ! compose up -d api worker beat portal; then
    die "应用服务启动失败" "报 Bind for 0.0.0.0:${API_PORT} failed = 端口被占（改 API_PORT/PORTAL_PORT 重跑，见手册第 7 节）；否则 compose logs api，RegistryConfigError 先修 sources.yaml，yaml 缺失会 ModuleNotFoundError"
  fi
  local i
  for i in $(seq 1 60); do
    if curl -fsS -o /dev/null "${API_BASE}/healthz"; then ok "api /healthz 就绪（第 ${i} 次探测）"; break; fi
    if [ "$i" = "60" ]; then
      die "api /healthz 120 秒内未就绪" "compose logs api；RegistryConfigError / ModuleNotFoundError: yaml 是本次发布高频原因"
    fi
    sleep 2
  done
  local running missing="" svc
  running=$(compose ps --status running --format '{{.Service}}' 2>/dev/null || true)
  for svc in api worker beat portal; do
    printf '%s\n' "$running" | grep -qx "$svc" || missing="${missing} ${svc}"
  done
  if [ -n "$missing" ]; then
    printf '  未运行服务:%s\n' "$missing"
    compose ps --all --format '{{.Service}}={{.State}}={{.Status}}' 2>/dev/null || true
    for svc in $missing; do
      printf -- '---- %s 最后 20 行日志 ----\n' "$svc"
      compose logs --tail=20 "$svc" 2>&1 || true
    done
    die "应用服务未全部运行（${missing# }）" "看上面各服务日志首行：celery 入口导入失败 / broker 连不上 / 命令拼错；对应处置见手册第 7 节「worker/beat 未在运行」"
  fi
  ok "运行中的服务：$(printf '%s' "$running" | tr '\n' ' ')"
}

# ---------------------------------------------------------------- Step 6 验收
do_readyz() {
  CURRENT_STEP="S6-readyz"
  step "S6 就绪验收 /readyz（DB + pgstac + Redis + 存储端点）"
  local body code compact
  body=$(curl -sS -w '\n__CODE__%{http_code}' "${API_BASE}/readyz")
  code=${body##*__CODE__}
  body=${body%__CODE__*}
  compact=$(printf '%s' "$body" | tr -d ' \n')
  printf '  响应：%s（HTTP %s）\n' "$body" "$code"
  [ "$code" = "200" ] || die "/readyz 返回 $code（应为 200）" "读 checks 明细：database→连接串/账号；redis→broker；storage→目录挂载/可写或 RGW 端点"
  ok "/readyz HTTP 200"
  case "$compact" in
    *'"status":"ok","checks"'*) ok "整体 status=ok" ;;
    *) die "整体 status 非 ok（$compact）" "逐项看 checks 明细" ;;
  esac
  case "$compact" in
    *'pgstac=yes'*) ok "database detail 含 pgstac=yes" ;;
    *) die "database detail 无 pgstac=yes（pgSTAC schema 未装载或 DSN 指向他库）" "确认 alembic 已执行且 pgstac 初始化完成" ;;
  esac
  case "$compact" in
    *'ping=pong'*) ok "redis detail 含 ping=pong" ;;
    *) die "redis 探测未回 ping=pong" "compose logs redis；核对 REDIS_URL" ;;
  esac
  case "$compact" in
    *'"storage":{"status":"ok"'*) ok "storage 落点在线（route 与三档映射见 /readyz detail）" ;;
    *) die "storage 落点不可用" "file 路线查三个卷挂载与 storage.yaml 的 local.dirs；object 路线查 S3_ENDPOINT 连通性（403 也算在线，需 <500）" ;;
  esac
}

do_portal() {
  CURRENT_STEP="S7-门户"
  step "S7 门户首页"
  if curl -fsS -o /dev/null "${PORTAL_BASE}/"; then ok "portal 首页 200（${PORTAL_BASE}）"; else die "portal 首页不可访问" "compose logs portal；nginx 反代目标是否为 api:8000"; fi
}

do_stac() {
  CURRENT_STEP="S8-STAC"
  step "S8 STAC 发现链（rel=search + GET /search）"
  local landing code
  if ! landing=$(curl -fsS "${PORTAL_BASE}/stac/v1/"); then
    die "STAC 落地页不可访问（502 = 反代上游不通）" "502 且 api /readyz 正常 → portal 的 nginx 上游 IP 过期（api 重建过），restart portal 或重建门户镜像（新配置用 resolver 自动重解析，见手册第 7 节 502 行）；非 502 则查 nginx /stac/ 反代与 api 是否挂 stac 路由"
  fi
  if printf '%s' "$landing" | grep -q 'rel[^a-z]'; then
    if printf '%s' "$landing" | grep -q '"search"'; then ok "落地页含 rel=search"; else die "落地页缺少 rel=search（pystac-client / eodag 发现链会断）" "检查 P1-5 是否生效"; fi
  else
    die "落地页无 links 字段" "回滚 routes/stac.py 或检查路由"
  fi
  if printf '%s' "$landing" | grep -q 'geo+json'; then ok "search 链接声明 application/geo+json"; else warn "未见 geo+json media type"; fi
  code=$(curl -sS -o /dev/null -w '%{http_code}' "${PORTAL_BASE}/stac/v1/search?limit=1")
  if [ "$code" = "200" ]; then ok "GET /stac/v1/search 返回 200"; else die "GET /stac/v1/search 返回 $code" "PGSTAC_DSN 是否为空；catalog 是否已装载"; fi
}

do_healthcheck() {
  CURRENT_STEP="S9-巡检"
  step "S9 部署巡检（healthcheck.sh）"
  if bash deploy/healthcheck.sh; then
    ok "巡检 exit 0（含存储三档写读删自检）"
  else
    die "巡检未通过" "按巡检 [FAIL] 项对位 runbook 第 7 节"
  fi
}

# ---------------------------------------------------------------- main
main() {
  step "W9 首跑开始（模式 $MODE，时间 $(date '+%F %T')）"
  preflight_static
  preflight_docker
  if [ "$MODE" = "preflight" ]; then
    summary
    exit $?
  fi
  do_images
  do_build
  do_infra
  do_migrate
  do_bootstrap
  do_app
  do_readyz
  do_portal
  do_stac
  do_healthcheck
  summary
}

main "$@" 2>&1 | tee -a "$LOG"
exit "${PIPESTATUS[0]}"
