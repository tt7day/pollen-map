#!/bin/bash
# pollen-map 健康巡检：输出一行 JSON，便于人工查看或自动化解析
# 用法：bash healthcheck.sh        （退出码 0=正常, 1=异常）
# 可用环境变量覆盖：POLLEN_URL / POLLEN_CERT / RDS_HOST / RDS_USER / RDS_DB（数据库）
# RDS_PASS 由 cron 包装脚本或 shell 环境注入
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

# 探测地址与证书：环境变量优先；否则从本机 nginx 实际配置里反查，
# 避免仓库写死域名（可移植），也避免默认 example.com 导致假告警。
# 优先找指向本应用容器端口（9032）的那个 server 块，同机可能有多个站点。
_ngxconf=$(grep -rl 'proxy_pass[^;]*127\.0\.0\.1:9032' /etc/nginx/sites-available/ 2>/dev/null | head -1)
if [ -n "${_ngxconf:-}" ]; then
  # grep -v '^\s*#' 排除注释行：配置文件的注释里常提到 ssl_certificate 等关键字
  _conf=$(grep -v '^[[:space:]]*#' "$_ngxconf")
  _port=$(echo "$_conf" | grep -oP 'listen\s+\K9\d{3}(?=\s+ssl)' | head -1)
  _sn=$(echo "$_conf" | grep -oP 'server_name\s+\K[^;]+' | tr ' ' '\n' | grep -v '^_$' | grep -v '^\*' | head -1)
  _cert=$(echo "$_conf" | grep -oP '^\s*ssl_certificate\s+\K[^;]+' | head -1)
fi

URL=${POLLEN_URL:-https://${_sn:-example.com}:${_port:-9031}}
CERT=${POLLEN_CERT:-${_cert:-/etc/nginx/ssl/example.com.pem}}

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

# 4) 数据新鲜度（查 RDS 实时库）
FRESH=$(python3 - <<'PY' 2>/dev/null
import os, sys, datetime as dt, pymysql
try:
    c = pymysql.connect(
        host=os.environ.get('RDS_HOST', 'rm-2ze6oxm2q97v1fhg3.mysql.cn-beijing.rds.aliyuncs.com'),
        port=int(os.environ.get('RDS_PORT', '3306')),
        user=os.environ.get('RDS_USER', 'root'),
        password=os.environ.get('RDS_PASS', ''),
        database=os.environ.get('RDS_DB', 'pollen_map'), charset='utf8mb4',
        connect_timeout=8, read_timeout=15)
    cur = c.cursor()
    cur.execute('SELECT MAX(date), COUNT(*) FROM pollen')
    dmax, rows = cur.fetchone()
    dmax = dmax.isoformat() if dmax else ''
    today = dt.date.today().isoformat()
    print('%s|%d|%s' % (dmax, rows or 0, 'ok' if dmax >= today else 'stale'))
    c.close()
except Exception:
    print('||db_error')
PY
)
DMAX=$(echo "$FRESH" | cut -d'|' -f1); ROWS=$(echo "$FRESH" | cut -d'|' -f2); STATE=$(echo "$FRESH" | cut -d'|' -f3)
[ "$STATE" = "ok" ] || { ok=0; issues="$issues data_$STATE($DMAX);"; }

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
