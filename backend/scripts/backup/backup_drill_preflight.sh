#!/usr/bin/env bash
# 备份恢复演练【只读预检】——不做任何写操作，不 DROP、不建表。
# 用途：破坏性演练前核对「客户端可用、打对了库、版本匹配、有业务数据、处于低峰、无 CASCADE 连带损失」。
#
# 用法：
#   bash backend/scripts/backup/backup_drill_preflight.sh "<PG_DSN>" <期望的库名>
# 退出码：0 通过；2 客户端/连接不可用；3 库名不符；4 pg_dump 版本不符；5 无业务数据；6 有活跃写入；7 存在 CASCADE 连带对象
set -uo pipefail

DSN="${1:?用法: backup_drill_preflight.sh <postgresql:// DSN> <期望库名>}"
EXPECT_DB="${2:?用法: backup_drill_preflight.sh <postgresql:// DSN> <期望库名>}"

# 门 0：客户端必须可用。缺 psql 时演练脚本会在 [1/5] 以 127 中止（此时空 DSN 那条负向仍报 exit 1，
# 但那只证明参数校验有效，不证明备份可恢复），必须先修环境再谈演练。
for c in psql pg_dump; do
  if ! command -v "$c" >/dev/null 2>&1; then
    echo "::error::$c 不在 PATH —— 演练脚本无法执行（会以 exit 127 中止），先修运行环境"
    echo "  装与服务端同大版本的客户端（Debian/Ubuntu 例）：apt-get install -y postgresql-client-17"
    echo "  或直接在数据库容器里跑："
    echo "    docker compose cp backend/scripts/backup/backup_restore_drill.sh db:/tmp/drill.sh"
    echo "    docker compose exec -u postgres -T db bash /tmp/drill.sh 'postgresql:///geodata?host=/var/run/postgresql'"
    exit 2
  fi
done

mask() { printf '%s' "$1" | sed -E 's#(://[^:/@]+):[^@]*@#\1:***@#'; }
echo "目标 DSN: $(mask "$DSN")"

psql "$DSN" -tAc "SELECT 1" >/dev/null 2>&1 || { echo "::error::连不上目标库（psql 已就位，检查 DSN/网络/口令/权限）"; exit 2; }

q() { psql "$DSN" -tAc "$1"; }
DBNAME=$(q "SELECT current_database()")
USERNAME=$(q "SELECT current_user")
HOSTV=$(q "SELECT coalesce(host(inet_server_addr()),'unix-socket')")
PORTV=$(q "SELECT coalesce(inet_server_port()::text,'-')")
SERVERVER=$(q "SELECT current_setting('server_version')")   # 可能形如 "17.12 (Debian 17.12-1.pgdg13+1)"，含空格
SRV_MAJOR=$(q "SELECT split_part(current_setting('server_version'), ' ', 1)" | cut -d. -f1)
NOWV=$(q "SELECT to_char(now(),'YYYY-MM-DD HH24:MI:SS OF')")

echo "库名: $DBNAME"
echo "实例: ${HOSTV:-unix-socket}:$PORTV   连接用户: $USERNAME   时间: $NOWV"
echo "服务端版本: $SERVERVER（大版本 $SRV_MAJOR）"
DUMPVER=$(pg_dump --version | awk '{print $NF}')
DUMP_MAJOR="${DUMPVER%%.*}"
echo "本地 pg_dump: $DUMPVER（大版本 $DUMP_MAJOR）"

# 门 1：库名必须与期望一致，避免把生产当成演练库
if [ "$DBNAME" != "$EXPECT_DB" ]; then
  echo "::error::库名不符（实际 $DBNAME，期望 $EXPECT_DB）——拒绝演练"
  exit 3
fi
# 门 2：pg_dump 与服务端大版本一致
if [ "$SRV_MAJOR" != "$DUMP_MAJOR" ]; then
  echo "::error::pg_dump 大版本 $DUMP_MAJOR 与服务端大版本 $SRV_MAJOR 不一致（客户端 $DUMPVER / 服务端 $SERVERVER）"
  exit 4
fi

# 业务表口径与演练脚本完全一致：public 普通表且非扩展成员
BUSINESS_SQL="SELECT c.relname FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname='public' AND c.relkind='r'
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype='e')
  ORDER BY 1"
TABLES=$(psql "$DSN" -tAc "$BUSINESS_SQL")
NTABLES=$(printf '%s\n' "$TABLES" | grep -c '^' || true)
echo "业务表数: $NTABLES"
[ "$NTABLES" -gt 0 ] || { echo "::error::public 无业务表（迁移未执行？）"; exit 5; }

TOTAL=0
for t in $TABLES; do
  n=$(psql "$DSN" -tAc "SELECT count(*) FROM public.\"$t\"")
  printf '  %-24s %s\n' "$t" "$n"
  TOTAL=$((TOTAL + n))
done
echo "业务总行数: $TOTAL"
[ "$TOTAL" -gt 0 ] || { echo "::error::业务表全空，演练无意义"; exit 5; }

echo "--- 平台侧对象（演练不应触碰）"
printf '  pgstac schema 内关系数: %s\n' "$(psql "$DSN" -tAc "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='pgstac'")"
EXT_TABLES=$(psql "$DSN" -tAc "SELECT string_agg(c.relname, ', ') FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype='e')")
printf '  public 扩展托管表: %s\n' "${EXT_TABLES:-（无）}"
printf '  public 内函数数（备份不含、仅删表时保留）: %s\n' "$(psql "$DSN" -tAc "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'")"

# 门 3：低峰——除本会话外无其他活跃连接、无长事务
OTHERS=$(psql "$DSN" -tAc "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND state<>'idle'")
LONG=$(psql "$DSN" -tAc "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND now()-xact_start > interval '5 minutes'")
echo "其他活跃会话: $OTHERS   超过 5 分钟的事务: $LONG"
if [ "$OTHERS" -gt 0 ] || [ "$LONG" -gt 0 ]; then
  echo "::error::库上仍有活跃连接/长事务，DROP TABLE 会阻塞取锁；确认已在低峰窗口再继续"
  exit 6
fi

# 门 4：CASCADE 连带损失——依赖业务表的视图/物化视图、其他 schema 指向业务表的外键，
# 都会被 DROP TABLE ... CASCADE 删除，而白名单 dump 只含表，恢复不回来。
BIZ="SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='public' AND c.relkind='r'
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype='e')"
DEP_VIEWS=$(psql "$DSN" -tAc "
  SELECT count(*) FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class
  JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE c.relkind IN ('v','m')
    AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=r.oid
      AND d.refclassid='pg_class'::regclass AND d.refobjid IN ($BIZ))")
DEP_FK=$(psql "$DSN" -tAc "
  SELECT count(*) FROM pg_constraint con
  JOIN pg_class src ON src.oid=con.conrelid
  JOIN pg_namespace sn ON sn.oid=src.relnamespace
  WHERE con.contype='f' AND sn.nspname<>'public' AND con.confrelid IN ($BIZ)")
echo "CASCADE 连带损失: 依赖业务表的视图 $DEP_VIEWS 个，其他 schema 外键 $DEP_FK 个"
if [ "$DEP_VIEWS" -gt 0 ] || [ "$DEP_FK" -gt 0 ]; then
  echo "::error::存在 CASCADE 连带对象——白名单备份不含它们，删表后无法恢复；先人工确认这些对象可丢，或把它们纳入备份"
  psql "$DSN" -tAc "
    SELECT '  视图: '||n.nspname||'.'||c.relname FROM pg_rewrite r
    JOIN pg_class c ON c.oid=r.ev_class JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE c.relkind IN ('v','m')
      AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=r.oid
        AND d.refclassid='pg_class'::regclass AND d.refobjid IN ($BIZ))"
  exit 7
fi

echo
echo "== 预检通过，可粘贴到评论的登记行 =="
echo "库名=$DBNAME 实例=${HOSTV:-unix}:$PORTV 用户=$USERNAME 服务端=$SRV_MAJOR pg_dump=$DUMP_MAJOR 业务表=$NTABLES 行数=$TOTAL 预检时间=$NOWV"
