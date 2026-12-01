#!/bin/bash
# pollen-map 健康巡检：输出一行 JSON，便于人工查看或自动化解析
# 用法：bash healthcheck.sh        （退出码 0=正常, 1=异常）
# 可用环境变量覆盖：POLLEN_URL / POLLEN_CERT / POLLEN_DB
set -u
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
URL=${POLLEN_URL:-https://example.com:9031}
CERT=${POLLEN_CERT:-/etc/nginx/ssl/example.com.pem}
DB=${POLLEN_DB:-$APP_DIR/pollen.db}

ok=1; issues=""

# 1) 容器
CT=$(docker inspect -f '{{.State.Status}}' pollen-map 2>/dev/null || echo missing)
[ "$CT" = "running" ] || { ok=0; issues="$issues container=$CT;"; }

# 2) 入口可达（走 nginx + TLS，验证整条链路）
CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 -k "$URL/" 2>/dev/null)
[ "$CODE" = "200" ] || { ok=0; issues="$issues http=$CODE;"; }

# 3) 最近一次采集
ST=$(curl -s --max-time 10 -k "$URL/api/status" 2>/dev/null)
LAST_RUN=$(echo "$ST" | sed -n 's/.*"last_run": *"\([^"]*\)".*/\1/p')
LAST_OK=$(echo "$ST" | sed -n 's/.*"last_ok": *\([a-z]*\).*/\1/p')
LAST_OK=${LAST_OK:-null}
[ "$LAST_OK" = "true" ] || { ok=0; issues="$issues fetch_ok=$LAST_OK;"; }

# 4) 数据是否新鲜（最新日期须 ≥ 今天，允许当天预报到明天）
FRESH=$(python3 - "$DB" <<'PY' 2>/dev/null
import sqlite3, sys, datetime as dt
c = sqlite3.connect(sys.argv[1])
dmax = c.execute('select max(date) from pollen').fetchone()[0] or ''
rows = c.execute('select count(*) from pollen').fetchone()[0]
today = dt.date.today().isoformat()
print('%s|%d|%s' % (dmax, rows, 'ok' if dmax >= today else 'stale'))
PY
)
DMAX=$(echo "$FRESH" | cut -d'|' -f1); ROWS=$(echo "$FRESH" | cut -d'|' -f2); STATE=$(echo "$FRESH" | cut -d'|' -f3)
[ "$STATE" = "ok" ] || { ok=0; issues="$issues data_stale($DMAX);"; }

# 5) 证书剩余天数
DAYS=$(python3 - "$CERT" <<'PY' 2>/dev/null
import ssl, sys, datetime as dt
d = ssl.cert_time_to_seconds(ssl._ssl._test_decode_cert(sys.argv[1])['notAfter'])
print(int((dt.datetime.utcfromtimestamp(d) - dt.datetime.utcnow()).days))
PY
)
[ "${DAYS:-0}" -gt 14 ] || { ok=0; issues="$issues cert_days=$DAYS;"; }

# 6) 磁盘
DISK=$(df -h / | awk 'NR==2{print $5}')
DISKN=${DISK%\%}
[ "${DISKN:-0}" -lt 85 ] || { ok=0; issues="$issues disk=$DISK;"; }

# 7) 应急数据源状态（standby=已配置但休眠 / active=启用中 / none=未配置）
QB=none
if [ -f "$APP_DIR/qweather.json" ]; then
  if python3 -c "import json,sys;sys.exit(0 if json.load(open('$APP_DIR/qweather.json')).get('enabled') else 1)" 2>/dev/null; then
    QB=active
  else
    QB=standby
  fi
fi

printf '{"ok":%s,"time":"%s","container":"%s","http":%s,"last_run":"%s","last_ok":"%s","data_to":"%s","rows":%s,"cert_days":%s,"disk":"%s","backup_src":"%s","issues":"%s"}\n' \
  "$([ $ok = 1 ] && echo true || echo false)" "$(date '+%F %T')" "$CT" "${CODE:-0}" "$LAST_RUN" "$LAST_OK" "$DMAX" "${ROWS:-0}" "${DAYS:-0}" "$DISK" "$QB" "${issues:-none}"

[ $ok = 1 ]
