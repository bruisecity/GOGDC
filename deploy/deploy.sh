#!/usr/bin/env bash
# GOGDC 一键部署编排（dev / 联调口径）——deploy/README.md 标准流程的脚本封装。
# 生产差异（对象存储、凭据注入、镜像 tag 锁定、备份演练排期）见 deploy/README.md。
#
# 存储（W10）：默认本地磁盘路线，热/温/冷三档落点写在 backend/config/storage.yaml
# （不是三个环境变量）。bootstrap 用 app.tools.storage_check 建目录并写读删自检；
# 生产走 Ceph RGW 时把配置文件 route 改成 object 或注入 STORAGE_ROUTE=object + S3_*。
#
# 用法（在任意目录执行均可，脚本自行定位仓库根）：
#   bash deploy/deploy.sh             # 全流程：infra -> migrate -> bootstrap -> app -> verify
#   bash deploy/deploy.sh infra       # 仅起基础设施（db / redis）并等健康
#   bash deploy/deploy.sh migrate     # 仅 Alembic 迁移（schema 初始化 / 升级，幂等）
#   bash deploy/deploy.sh bootstrap   # 仅存储落点引导（建三档目录/桶 + 写读删自检，幂等）
#   bash deploy/deploy.sh app         # 仅起应用服务（api / worker / beat / portal）
#   bash deploy/deploy.sh verify      # 仅健康验证
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

command -v docker >/dev/null 2>&1 || { echo "::error::缺少 docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "::error::缺少 docker compose v2"; exit 1; }

wait_for() { # 名称 探活命令...
  local name="$1"; shift
  local i
  for i in $(seq 1 60); do
    if "$@" >/dev/null 2>&1; then echo "  $name 就绪"; return 0; fi
    sleep 2
  done
  echo "::error::$name 在 120 秒内未就绪"; exit 1
}

step_infra() {
  echo "== [1/4] 基础设施：db(pgSTAC) / redis =="
  # W10：对象存储不再由 compose 提供（本地磁盘路线），基础设施只剩 db + redis
  docker compose up -d db redis
  wait_for "db(pg_isready)"      docker compose exec -T db pg_isready -U postgres -d geodata
  wait_for "redis(ping)"         docker compose exec -T redis redis-cli ping
}

step_migrate() {
  echo "== [2/4] Alembic 迁移（开发/CI/生产同一迁移路径） =="
  # --no-deps：基础设施须先就绪（先跑 infra 或用全流程）。
  # search_path 已由 backend/migrations/env.py 锁定 public，勿用 psql 手工灌 DDL。
  docker compose run --rm --no-deps api alembic upgrade head
}

step_bootstrap() {
  echo "== [3/4] 存储落点引导（三档目录/桶 + 写读删自检，幂等） =="
  # 在 api 镜像内执行（自带应用代码与依赖），无需宿主机 Python 环境。
  # 落点由 backend/config/storage.yaml 决定，可用 STORAGE_ROUTE / STORAGE_ROOT /
  # STORAGE_DIR 等环境变量临时覆盖；生产 Ceph RGW 口径注入 S3_* 后同一条命令建桶。
  local passenv=()
  [ -n "${STORAGE_ROUTE:-}" ] && passenv+=(-e "STORAGE_ROUTE=$STORAGE_ROUTE")
  [ -n "${STORAGE_ROOT:-}" ] && passenv+=(-e "STORAGE_ROOT=$STORAGE_ROOT")
  [ -n "${STORAGE_CONFIG:-}" ] && passenv+=(-e "STORAGE_CONFIG=$STORAGE_CONFIG")
  [ -n "${STORAGE_DIR:-}" ] && passenv+=(-e "STORAGE_DIR=$STORAGE_DIR")
  [ -n "${STORAGE_WARM_DIR:-}" ] && passenv+=(-e "STORAGE_WARM_DIR=$STORAGE_WARM_DIR")
  [ -n "${STORAGE_COLD_DIR:-}" ] && passenv+=(-e "STORAGE_COLD_DIR=$STORAGE_COLD_DIR")
  [ -n "${S3_ENDPOINT:-}" ] && passenv+=(-e "S3_ENDPOINT=$S3_ENDPOINT")
  [ -n "${S3_ACCESS_KEY:-}" ] && passenv+=(-e "S3_ACCESS_KEY=$S3_ACCESS_KEY")
  [ -n "${S3_SECRET_KEY:-}" ] && passenv+=(-e "S3_SECRET_KEY=$S3_SECRET_KEY")
  docker compose run --rm --no-deps ${passenv[@]+"${passenv[@]}"} \
    api python -m app.tools.storage_check --ensure --probe
}

step_app() {
  echo "== [4/4] 应用服务：api / worker / beat / portal =="
  docker compose up -d api worker beat portal
}

step_verify() {
  echo "== 健康验证 =="
  local api_port="${API_PORT:-8010}" portal_port="${PORTAL_PORT:-4183}"
  wait_for "api(/healthz)"     curl -fsS "http://localhost:${api_port}/healthz"
  wait_for "portal(:${portal_port})"  curl -fsS -o /dev/null "http://localhost:${portal_port}/"
  docker compose ps api worker beat portal
  echo "RESULT: PASS —— api http://localhost:8010/healthz 与 portal http://localhost:4183 均就绪"
}

case "${1:-all}" in
  all)       step_infra; step_migrate; step_bootstrap; step_app; step_verify ;;
  infra)     step_infra ;;
  migrate)   step_migrate ;;
  bootstrap) step_bootstrap ;;
  app)       step_app ;;
  verify)    step_verify ;;
  *) echo "用法: bash deploy/deploy.sh [all|infra|migrate|bootstrap|app|verify]"; exit 2 ;;
esac
