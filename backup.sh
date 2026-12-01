#!/bin/bash
# pollen-map 备份脚本（建议每日 10:00 由 cron 触发，在采集完成之后）
# 数据与代码都在应用目录（容器以 -v 挂载为 /app），备份即复制该目录的关键文件
# 可用环境变量覆盖：POLLEN_DIR（应用目录）/ POLLEN_BACKUP_ROOT（备份根目录）
set -u
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC=${POLLEN_DIR:-$APP_DIR}
ROOT=${POLLEN_BACKUP_ROOT:-/opt/pollen-backups}
DAY=$(date +%F)
DEST=$ROOT/$DAY
LOG=$ROOT/backup.log
KEEP=14

mkdir -p "$DEST"
echo "[$(date '+%F %T')] backup start -> $DEST" >> "$LOG"

# 1. SQLite 在线一致性快照（应用可能在写，不能直接 cp）
python3 - "$SRC/pollen.db" "$DEST/pollen.db" <<'PY' >> "$LOG" 2>&1 || { echo "[$(date '+%F %T')] ERROR sqlite snapshot failed" >> "$LOG"; exit 1; }
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
s = sqlite3.connect(src); d = sqlite3.connect(dst); s.backup(d); d.close(); s.close()
PY

# 2. 页面与中间数据
cp -f "$SRC/index.html" "$SRC/mobile.html" "$SRC/national_2year.json" "$DEST/" 2>>"$LOG" || echo "WARN copy pages failed" >> "$LOG"

# 3. 源码快照（仅周日）
if [ "$(date +%u)" = "7" ]; then
  tar czf "$DEST/src.tgz" -C "$SRC" --exclude=geo --exclude=echarts.min.js --exclude='*.db' --exclude='*.html' --exclude='national_2year.json' . >> "$LOG" 2>&1
fi

# 4. 校验：完整性 + 行数
CHECK=$(python3 - "$DEST/pollen.db" <<'PY' 2>&1
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
ok = c.execute('PRAGMA quick_check').fetchone()[0]
rows = c.execute('select count(*) from pollen').fetchone()[0]
dmin, dmax = c.execute('select min(date), max(date) from pollen').fetchone()
print('%s rows=%d %s..%s' % (ok, rows, dmin, dmax))
PY
)
echo "[$(date '+%F %T')] verify: $CHECK" >> "$LOG"
case "$CHECK" in
  ok*) : ;;
  *) echo "[$(date '+%F %T')] ALERT 备份完整性异常: $CHECK" >> "$LOG" ;;
esac

# 5. 行数环比（异常下降即告警）
ROWS=$(echo "$CHECK" | sed -n 's/.*rows=\([0-9]*\).*/\1/p')
PREV=$(ls -1d "$ROOT"/20* 2>/dev/null | grep -v "$DEST" | tail -1)
if [ -n "${ROWS:-}" ] && [ -n "$PREV" ] && [ -f "$PREV/pollen.db" ]; then
  PROWS=$(python3 -c "import sqlite3,sys;print(sqlite3.connect('$PREV/pollen.db').execute('select count(*) from pollen').fetchone()[0])" 2>/dev/null)
  if [ -n "${PROWS:-}" ] && [ "$ROWS" -lt "$PROWS" ]; then
    echo "[$(date '+%F %T')] ALERT 行数下降 昨日=$PROWS 今日=$ROWS" >> "$LOG"
  fi
fi

# 6. 清理 14 天前
find "$ROOT" -maxdepth 1 -type d -name '20*' -mtime +$KEEP -exec rm -rf {} \; 2>/dev/null

echo "[$(date '+%F %T')] backup done size=$(du -sh "$DEST" 2>/dev/null | cut -f1) rows=${ROWS:-?}" >> "$LOG"
