# -*- coding: utf-8 -*-
"""花粉地图应用服务：
  - 9030 端口 HTTP 服务：/ → index.html（全国花粉过敏风险地图）
  - 内置定时器：每天 09:30（Asia/Shanghai）自动运行 daily_fetch 刷新数据并重建页面
  - /api/status：返回最近一次刷新结果与数据覆盖情况
用法：python server.py   （容器内由 supervisord/入口脚本拉起）
"""
import http.server, json, os, sys, threading, datetime as dt

BASE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(BASE, 'index.html')
PORT = int(os.environ.get('PORT', '9030'))
sys.path.insert(0, BASE)
sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None

STATUS = {'last_run': None, 'last_ok': None, 'detail': ''}

def run_fetch():
    """执行一次 采集→重建（幂等）。数据库为阿里云 RDS MySQL。"""
    global STATUS
    try:
        # 先 import（模块顶层会 sys.stdout.reconfigure，需在真 stdout 上执行），再接管输出
        import db, daily_fetch, rebuild_map
        import io as _io
        buf = _io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            daily_fetch.main(rebuild=True)
        finally:
            sys.stdout = old
        STATUS['last_run'] = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        STATUS['last_ok'] = True
        STATUS['detail'] = buf.getvalue()[:500]
        print('[fetch] %s OK\n%s' % (STATUS['last_run'], STATUS['detail']))
    except Exception as e:
        STATUS['last_run'] = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        STATUS['last_ok'] = False
        STATUS['detail'] = str(e)[:500]
        print('[fetch] %s FAIL: %s' % (STATUS['last_run'], e))

TZ = dt.timezone(dt.timedelta(hours=8))   # Asia/Shanghai

def scheduler():
    """每天 09:30（北京时间）触发一次采集。"""
    while True:
        now = dt.datetime.now(TZ)
        target = now.replace(hour=9, minute=30, second=0, microsecond=0)
        if now >= target:
            target += dt.timedelta(days=1)
        wait = (target - now).total_seconds()
        threading.Event().wait(wait)
        run_fetch()

class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(directory=BASE, *a, **kw)
    def is_mobile(self):
        ua = (self.headers.get('User-Agent') or '').lower()
        return ('mobile' in ua or 'android' in ua and 'chrome' not in ua.replace('chrome','')
                or 'iphone' in ua or 'ipad' in ua or 'ipod' in ua
                or 'micromessenger' in ua or 'mobile' in ua)
    def do_GET(self):
        if self.path == '/':
            ua = (self.headers.get('User-Agent') or '').lower()
            is_mobile = any(k in ua for k in ('mobile', 'iphone', 'ipad', 'ipod',
                                              'android', 'micromessenger', 'harmonyos'))
            if is_mobile:
                self.send_response(302)
                self.send_header('Location', '/mobile.html')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.path = '/index.html'
            return super().do_GET()
        if self.path in ('/index.html', '/mobile.html', '/echarts.min.js'):
            return super().do_GET()
        if self.path == '/api/status':
            # 数据库实时探测（RDS 可能网络抖动），失败不影响页面读取
            db_ok, db_info = False, 'n/a'
            try:
                import db as _db
                db_ok, db_info = _db.ping()
            except Exception as e:
                db_info = str(e)[:120]
            body = json.dumps({'html_exists': os.path.exists(HTML),
                               'db_ok': db_ok, 'db': db_info,
                               **STATUS},
                              ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/api/refresh':
            threading.Thread(target=run_fetch, daemon=True).start()
            body = b'{"msg":"refresh started"}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()
    def log_message(self, fmt, *args):
        print('[http] %s - %s' % (self.address_string(), fmt % args))

def main():
    if not os.path.exists(HTML):
        print('[boot] index.html 缺失，先构建一次...')
        run_fetch()
    else:
        # 启动时也刷新一次（幂等，且服务器采集的是最新一天）
        threading.Thread(target=run_fetch, daemon=True).start()
    threading.Thread(target=scheduler, daemon=True).start()
    print('[boot] serving on 0.0.0.0:%d' % PORT)
    http.server.ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()

if __name__ == '__main__':
    main()
