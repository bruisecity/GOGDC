#!/usr/bin/env bash
# GOGDC 部署环境只读诊断（不改任何状态、不重启容器）。
#
# 存在的理由：容器"启动后立刻退出"这类问题，API 是 200、巡检只说"未在运行清单中"，
# 根因全在该服务的日志首行。这个脚本把「状态 + 退出码 + 日志首行 + readyz + 存储映射
# + 端口占用」一次打全，且**不依赖当前工作目录**（自解析仓库根 + 显式 -f compose 文件），
# 从任意目录执行都能用：
#
#   bash /path/to/GOGDC/deploy/diag.sh            # 只看状态异常的服务
#   bash /path/to/GOGDC/deploy/diag.sh worker beat # 指定服务，也看它们的日志
#
# 与 healthcheck.sh 的分工：巡检判"过/不过"并告警；本脚本只做取证，退出码恒为 0。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || { echo "无法进入仓库根：$ROOT"; exit 1; }

COMPOSE_FILE="$ROOT/docker-compose.yml"
# 允许覆盖（无 -f 时依赖 CWD，本脚本已 cd 到仓库根，所以两种都能跑）
COMPOSE="${DIAG_COMPOSE:-docker compose -f $COMPOSE_FILE}"
API_PORT="${API_PORT:-8010}"
PORTAL_PORT="${PORTAL_PORT:-4183}"
LOG_TAIL="${DIAG_LOG_TAIL:-40}"

echo "== GOGDC 部署诊断 $(date '+%F %T') =="
echo "仓库根 : $ROOT"
echo "compose: ${COMPOSE}（文件存在：$([ -f "$COMPOSE_FILE" ] && echo yes || echo no)）"
echo "端口   : api=${API_PORT} portal=${PORTAL_PORT}"

echo
echo "---- 1. 容器状态（--all，含已退出） ----"
$COMPOSE ps --all --format '{{.Service}}|{{.State}}|{{.Status}}|{{.ExitCode}}' 2>&1 | sed 's/^/  /'

echo
echo "---- 2. 未运行 / 异常退出的服务 ----"
running=$($COMPOSE ps --status running --format '{{.Service}}' 2>&1)
targets=("$@")
if [ "${#targets[@]}" -eq 0 ]; then
  for svc in db redis api worker beat portal; do
    printf '%s\n' "$running" | grep -qx "$svc" || targets+=("$svc")
  done
fi
if [ "${#targets[@]}" -eq 0 ]; then
  echo "  六个服务全部在运行（日志见下方可不看；若接口有异常再跑 healthcheck.sh）"
else
  echo "  需要取证的服务：${targets[*]}"
fi

echo
echo "---- 3. 各服务日志尾部（LOG_TAIL=$LOG_TAIL） ----"
for svc in "${targets[@]}"; do
  echo "  ==== $svc ===="
  $COMPOSE logs --tail="$LOG_TAIL" "$svc" 2>&1 | sed 's/^/  /'
done
[ "${#targets[@]}" -eq 0 ] && echo "  （跳过）"

echo
echo "---- 4. api /readyz ----"
# api 刚 restart 时（Up <1s）会 Connection reset，这与"服务坏掉"不同：最多重试 3 次、间隔 2s
readyz=""
for _ in 1 2 3; do
  readyz=$(curl -sS --max-time 5 "http://localhost:${API_PORT}/readyz" 2>&1) && break
  sleep 2
done
printf '%s\n' "$readyz" | head -c 600
echo
[ -z "$readyz" ] && echo "  （/readyz 仍不可达：确认 api 已 Up 超过几秒，再看上面第 3 节日志）"

echo
echo "---- 5. 生效存储映射（只读打印，不建目录） ----"
$COMPOSE exec -T api python -m app.tools.storage_check 2>&1 | sed 's/^/  /' || echo "  （api 未运行，跳过）"

echo
echo "---- 6. 宿主端口占用 ----"
for p in "$API_PORT" "$PORTAL_PORT"; do
  echo "  publish=$p:"
  docker ps --filter "publish=${p}" --format '{{.Names}} | {{.Image}} | {{.Ports}}' 2>&1 | sed 's/^/    /'
done

echo
echo "诊断结束（本脚本不改状态）。把上面第 1、3 节的输出回传即可定位。"
exit 0
