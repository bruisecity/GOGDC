#!/usr/bin/env bash
# 备份演练脚本（W5 交付：备份演练预案的可执行部分；W10 起支持命名卷存储）。
#
# 用途：演练「业务库(pgSTAC) + 存储三档数据」的备份与恢复校验，验证备份可用。
# 步骤：备份(pg_dump + 三档 tar) → sha256 清单 → 恢复到隔离目录 → 校验清单一致。
#
# 存储有两种取数方式（W10 把对象存储换成本地磁盘三档后，部署上的三档是
# docker compose 命名卷 storage_hot/warm/cold，不在宿主目录里）：
#   STORAGE_MODE=compose  通过 `docker compose exec -T api tar` 从运行中的 api 容器
#                         直接取流（无需知道卷在宿主哪个路径、无需 root）
#   STORAGE_MODE=dir      直接 tar 宿主目录（开发/CI 的 ./var/storage* 用它）
#   STORAGE_MODE=auto     默认：compose 里有运行中的 api 服务就用 compose，否则 dir
#
# 用法（在部署机 / compose 所在目录执行）：
#   ./scripts/backup_drill.sh                     # 完整演练（库 + 三档）
#   SKIP_PG=1 ./scripts/backup_drill.sh          # 只演练存储层（本机无 psql 时）
#   BACKUP_DIR=/data/drill ./scripts/backup_drill.sh
#   STORAGE_MODE=dir STORAGE_DIR=./var/storage ./scripts/backup_drill.sh
#
# 退出码：0 = 演练通过；2 = 缺 pg_dump；3 = 无备份产物/清单失败；
#         4 = 恢复校验不一致（备份不可用，按预案上报处置）；
#         6 = 存储档目录/卷缺失且未允许跳过（备份覆盖不全，不得报通过）。
#
# 存储档缺失策略：默认 ALLOW_MISSING_TIERS=0 —— 任一档不存在即 exit 6，
# 避免「跳过温/冷档」却仍显示演练通过而掩盖备份缺口；dev 只有热档时显式
# 传 ALLOW_MISSING_TIERS=1（报告里会列出未备份的档位）。
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./var/backup-drill}"
STORAGE_MODE="${STORAGE_MODE:-auto}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
STORAGE_DIR="${STORAGE_DIR:-./var/storage}"
WARM_DIR="${WARM_DIR:-./var/storage-warm}"
COLD_DIR="${COLD_DIR:-./var/storage-cold}"
ALLOW_MISSING_TIERS="${ALLOW_MISSING_TIERS:-0}"
MISSING_TIERS=()
PG_DSN="${PG_DSN:-postgresql://postgres:geodata@localhost:5432/geodata}"
PG_DUMP_BIN="${PG_DUMP_BIN:-pg_dump}"
SKIP_PG="${SKIP_PG:-0}"
RUN_ID="drill-$(date +%Y%m%d-%H%M%S)"
STAMP="$(date -Iseconds)"

compose() { docker compose -f "${COMPOSE_FILE}" "$@"; }

# ---- 0. 选定存储取数方式 ----
if [[ "${STORAGE_MODE}" == "auto" ]]; then
  if command -v docker >/dev/null 2>&1 \
     && compose ps --status running --services 2>/dev/null | grep -qx api; then
    STORAGE_MODE="compose"
  else
    STORAGE_MODE="dir"
  fi
fi

echo "=== GOGDC 备份演练 ${RUN_ID} ==="
echo "存储取数: STORAGE_MODE=${STORAGE_MODE}（compose=${COMPOSE_FILE}）"

DRILL_ROOT="${BACKUP_DIR}/${RUN_ID}"
mkdir -p "${DRILL_ROOT}"
# 归一成绝对路径：后续步骤会 cd 到隔离目录，相对路径届时会解析错位置
DRILL_ROOT="$(cd "${DRILL_ROOT}" && pwd)"
BACKUP_DIR="$(dirname "${DRILL_ROOT}")"
echo "备份目录: ${DRILL_ROOT}"

# ---- 1. 业务库备份（pgSTAC 与业务库同库）----
if [[ "${SKIP_PG}" != "1" ]]; then
  if ! command -v "${PG_DUMP_BIN}" >/dev/null 2>&1; then
    echo "FAIL: 未找到 ${PG_DUMP_BIN}（可 SKIP_PG=1 只演练存储层）"
    exit 2
  fi
  echo "[1/5] pg_dump 业务库 -> ${DRILL_ROOT}/geodata.sql.gz"
  "${PG_DUMP_BIN}" "${PG_DSN}" | gzip > "${DRILL_ROOT}/geodata.sql.gz"
else
  echo "[1/5] SKIP_PG=1，跳过业务库备份"
fi

# ---- 2. 存储三档备份 ----
collect_compose_tier() { # $1 = hot|warm|cold
  local tier="$1"
  if ! compose exec -T api test -d "/data/${tier}" >/dev/null 2>&1; then
    if [[ "${ALLOW_MISSING_TIERS}" == "1" ]]; then
      echo "[2/5] [WARN] 容器内 /data/${tier} 不存在，本档未备份（ALLOW_MISSING_TIERS=1）"
      MISSING_TIERS+=("${tier}")
      return 0
    fi
    echo "FAIL: 容器内 /data/${tier} 不存在——该档已启用时必须纳入备份；dev 可 ALLOW_MISSING_TIERS=1"
    return 6
  fi
  echo "[2/5] compose exec 取流 /data/${tier} -> storage_${tier}.tar.gz"
  compose exec -T api tar -czf - -C /data "${tier}" > "${DRILL_ROOT}/storage_${tier}.tar.gz"
}

collect_dir_tier() { # $1 = 目录路径
  local tier_dir="$1" tier_name
  tier_name="$(basename "${tier_dir}")"
  if [[ -d "${tier_dir}" ]]; then
    echo "[2/5] tar 存储档 ${tier_name} -> ${DRILL_ROOT}/${tier_name}.tar.gz"
    tar -czf "${DRILL_ROOT}/${tier_name}.tar.gz" -C "$(dirname "${tier_dir}")" "${tier_name}"
  elif [[ "${ALLOW_MISSING_TIERS}" == "1" ]]; then
    echo "[2/5] [WARN] 存储档 ${tier_name} 目录不存在（${tier_dir}），本档未备份（ALLOW_MISSING_TIERS=1）"
    MISSING_TIERS+=("${tier_name}")
  else
    echo "FAIL: 存储档 ${tier_name} 目录不存在（${tier_dir}）——该档已启用时必须纳入备份；dev 可 ALLOW_MISSING_TIERS=1"
    return 6
  fi
}

if [[ "${STORAGE_MODE}" == "compose" ]]; then
  for tier in hot warm cold; do
    collect_compose_tier "${tier}" || exit $?
  done
else
  for tier_dir in "${STORAGE_DIR}" "${WARM_DIR}" "${COLD_DIR}"; do
    collect_dir_tier "${tier_dir}" || exit $?
  done
fi
if [[ "${#MISSING_TIERS[@]}" -gt 0 ]]; then
  echo "[2/5] 未备份档位（已显式允许跳过）: ${MISSING_TIERS[*]}"
fi

# ---- 3. 清单（备份产物 sha256）----
echo "[3/5] 生成 SHA256 清单"
( cd "${DRILL_ROOT}" && sha256sum ./*.gz > MANIFEST.sha256 ) || {
  echo "FAIL: 清单生成失败（无备份产物？）"; exit 3; }
cat "${DRILL_ROOT}/MANIFEST.sha256"

# ---- 4. 隔离目录恢复 ----
RESTORE_DIR="${DRILL_ROOT}/restore-verify"
mkdir -p "${RESTORE_DIR}"
echo "[4/5] 恢复校验到隔离目录 ${RESTORE_DIR}"
# 备份产物复制进隔离目录，按清单逐一校验（等价于「从备份介质读回」）
cp "${DRILL_ROOT}"/*.gz "${RESTORE_DIR}"/
( cd "${RESTORE_DIR}" && sha256sum --check "${DRILL_ROOT}/MANIFEST.sha256" ) || {
  echo "FAIL: 恢复校验不一致——备份不可用，按预案上报"; exit 4; }
# 存储档再解包一次，验证 tar 可恢复（先列表、再解包）
for f in "${RESTORE_DIR}"/*.tar.gz; do
  [[ -e "$f" ]] || continue
  tar -tzf "$f" >/dev/null || { echo "FAIL: ${f} 不是完整 tar.gz（备份流被截断？）"; exit 4; }
  tar -xzf "$f" -C "${RESTORE_DIR}"
done
echo "恢复产物已就位：$(find "${RESTORE_DIR}" -type f | wc -l) 个文件"

# ---- 5. 记录演练结果 ----
cat > "${DRILL_ROOT}/DRILL-REPORT.txt" <<EOF
GOGDC 备份演练报告
时间: ${STAMP}
演练号: ${RUN_ID}
库: ${PG_DSN}（SKIP_PG=${SKIP_PG}）
存储取数: STORAGE_MODE=${STORAGE_MODE}
存储目录: ${STORAGE_DIR} ${WARM_DIR} ${COLD_DIR}
备份产物: $(cd "${DRILL_ROOT}" && ls ./*.gz | wc -l) 个
未备份档位: ${MISSING_TIERS[*]:-无}（ALLOW_MISSING_TIERS=${ALLOW_MISSING_TIERS}）
结果: 通过（清单校验一致，tar 可恢复）
EOF
echo "[5/5] 演练通过 ✅ 报告: ${DRILL_ROOT}/DRILL-REPORT.txt"
