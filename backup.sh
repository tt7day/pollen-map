#!/bin/bash
# pollen-map 备份脚本（每日 10:00 由 cron 触发，在采集完成之后）
#
# 主库已迁到阿里云 RDS MySQL，备份对象随之改变：
#   1. 从 RDS 导出 pollen / city / anchor 为可重放的 SQL 快照
#   2. 同时备份页面产物（index.html / mobile.html / national_2year.json）便于展示回滚
#   3. 校验行数并与上一份备份环比，异常下降即告警
#
# 可用环境变量覆盖：POLLEN_DIR / POLLEN_BACKUP_ROOT / RDS_HOST / RDS_USER / RDS_DB
# RDS_PASS 由 cron 包装脚本（cron_backup.sh）从 .env 注入，不落盘、不进仓库
set -u
APP_DIR="$(cd "$(dirname "$0")" && pwd)"

# 凭据补全：cron 环境不会加载 .env，缺失时从同目录 .env 字面解析
# （不用 source，避免密码中的 $ / ` 被 shell 展开）
if [ -z "${RDS_PASS:-}" ] && [ -f "$APP_DIR/.env" ]; then
  while IFS='=' read -r _k _v; do
    _v=${_v%$'\r'}
    case "$_k" in
      RDS_HOST|RDS_PORT|RDS_USER|RDS_PASS|RDS_DB)
        [ -n "${_v:-}" ] && export "$_k=$_v" ;;
    esac
  done < "$APP_DIR/.env"
fi

SRC=${POLLEN_DIR:-$APP_DIR}
ROOT=${POLLEN_BACKUP_ROOT:-/opt/laobai-backups/pollen-map}
DAY=$(date +%F)
DEST=$ROOT/$DAY
LOG=$ROOT/backup.log
KEEP=14

mkdir -p "$DEST"
echo "[$(date '+%F %T')] backup start -> $DEST" >> "$LOG"

# 1. 从 RDS 导出为幂等 SQL（ON DUPLICATE KEY UPDATE，可直接重放恢复）
python3 - "$DEST/pollen_dump.sql" <<'PY' >> "$LOG" 2>&1 || { echo "[$(date '+%F %T')] ERROR mysql dump failed" >> "$LOG"; exit 1; }
import os, sys
import pymysql

out = sys.argv[1]
cfg = {
    'host': os.environ.get('RDS_HOST', 'rm-2ze6oxm2q97v1fhg3.mysql.cn-beijing.rds.aliyuncs.com'),
    'port': int(os.environ.get('RDS_PORT', '3306')),
    'user': os.environ.get('RDS_USER', 'root'),
    'password': os.environ.get('RDS_PASS', ''),
    'database': os.environ.get('RDS_DB', 'pollen_map'),
    'charset': 'utf8mb4',
}
if not cfg['password']:
    print('ERROR RDS_PASS 未设置')
    sys.exit(2)

con = pymysql.connect(**cfg)
cur = con.cursor()

def lit(v):
    if v is None:
        return 'NULL'
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v).replace('\\', '\\\\').replace("'", "''").replace('\n', ' ').replace('\r', '')
    return "'" + s + "'"

with open(out, 'w', encoding='utf-8') as f:
    f.write('-- pollen-map RDS dump %s\n' % cfg['database'])

    cur.execute('SELECT id, name, province FROM city')
    rows = cur.fetchall()
    f.write('-- city %d rows\nBEGIN;\n' % len(rows))
    for r in rows:
        f.write('INSERT INTO city(id,name,province) VALUES(%s) '
                'ON DUPLICATE KEY UPDATE name=VALUES(name), province=VALUES(province);\n'
                % ','.join(lit(x) for x in r))
    f.write('COMMIT;\n')

    cur.execute('SELECT date, city_id, level, source FROM pollen ORDER BY date, city_id')
    rows = cur.fetchall()
    f.write('-- pollen %d rows\nBEGIN;\n' % len(rows))
    for r in rows:
        f.write('INSERT INTO pollen(date, city_id, level, source) VALUES(%s) '
                'ON DUPLICATE KEY UPDATE level=VALUES(level), source=VALUES(source);\n'
                % ','.join(lit(x) for x in r))
    f.write('COMMIT;\n')

    cur.execute('SELECT date, city_id, value, unit, note, source FROM anchor')
    rows = cur.fetchall()
    f.write('-- anchor %d rows\nBEGIN;\n' % len(rows))
    for r in rows:
        f.write('INSERT INTO anchor(date, city_id, value, unit, note, source) VALUES(%s) '
                'ON DUPLICATE KEY UPDATE value=VALUES(value);\n'
                % ','.join(lit(x) for x in r))
    f.write('COMMIT;\n')

cur.execute('SELECT COUNT(*), MIN(date), MAX(date) FROM pollen')
n, dmin, dmax = cur.fetchone()
print('dump ok rows=%d %s..%s' % (n, dmin, dmax))
con.close()
PY

# 2. 页面产物（展示回滚用，非数据源）
cp -f "$SRC/index.html" "$SRC/mobile.html" "$SRC/national_2year.json" "$DEST/" 2>>"$LOG" \
  || echo "WARN copy pages failed" >> "$LOG"

# 3. 源码快照（仅周日；排除三方资源、产物与 .env 密钥）
if [ "$(date +%u)" = "7" ]; then
  tar czf "$DEST/src.tgz" -C "$SRC" --exclude=geo --exclude=echarts.min.js \
      --exclude='*.html' --exclude='national_2year.json' --exclude='.env' . >> "$LOG" 2>&1
fi

# 4. 校验：dump 文件里 pollen 行数 + 头部标记
ROWS=$(grep -c '^INSERT INTO pollen' "$DEST/pollen_dump.sql" 2>/dev/null || echo 0)
CHECK=$(python3 - "$DEST/pollen_dump.sql" "$ROWS" <<'PY' 2>&1
import sys
p, n = sys.argv[1], int(sys.argv[2])
try:
    with open(p, encoding='utf-8') as f:
        head = f.read(200)
    print('%s rows=%d' % ('ok' if (n > 0 and 'pollen-map RDS dump' in head) else 'BAD', n))
except Exception as e:
    print('BAD %s' % e)
PY
)
echo "[$(date '+%F %T')] verify: $CHECK" >> "$LOG"
case "$CHECK" in
  ok*) : ;;
  *) echo "[$(date '+%F %T')] ALERT 备份异常: $CHECK" >> "$LOG" ;;
esac

# 5. 行数环比（异常下降即告警）
PREV=$(ls -1d "$ROOT"/20* 2>/dev/null | grep -v "$DEST" | tail -1)
if [ -n "${ROWS:-}" ] && [ -n "$PREV" ] && [ -f "$PREV/pollen_dump.sql" ]; then
  PROWS=$(grep -c '^INSERT INTO pollen' "$PREV/pollen_dump.sql" 2>/dev/null || echo 0)
  if [ -n "${PROWS:-}" ] && [ "$ROWS" -lt "$PROWS" ]; then
    echo "[$(date '+%F %T')] ALERT 行数下降 上次=$PROWS 本次=$ROWS" >> "$LOG"
  fi
fi

# 6. 清理过期
find "$ROOT" -maxdepth 1 -type d -name '20*' -mtime +$KEEP -exec rm -rf {} \; 2>/dev/null

echo "[$(date '+%F %T')] backup done size=$(du -sh "$DEST" 2>/dev/null | cut -f1) rows=${ROWS:-?}" >> "$LOG"
