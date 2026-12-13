# -*- coding: utf-8 -*-
"""每日花粉数据采集入库（中国天气网官方API）
数据源：graph.weatherdt.com/ty/pollen/v2/hfindex.html（中国天气网花粉频道后端）
流程：
  1. 按 city_list.json 逐城请求 API（近8天实况+未来预报）
  2. 解析 dataList 各记录 levelCode → 入 pollen 表（source='weather.com.cn:api'）
  3. 记录 fetch_log（含各城成功/失败统计）
  4. 重建 national_2year.json + 更新地图 HTML（调用 rebuild_map.py 的函数）
用法：python daily_fetch.py [--no-rebuild]
幂等：重复执行安全（INSERT OR REPLACE）
"""
import io, json, os, ssl, sqlite3, sys, time, urllib.request, datetime as dt
sys.stdout.reconfigure(encoding='utf-8')
BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, 'pollen.db')
API = 'https://graph.weatherdt.com/ty/pollen/v2/hfindex.html?eletype=1&city=%s&start=%s&end=%s&predictFlag=true'
UA = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36',
  'Referer': 'https://www.weather.com.cn/',
}
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE

def fetch_api(en_city, start, end, retries=3):
    url = API % (en_city, start, end)
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20, context=CTX) as r:
                txt = r.read().decode('utf-8', errors='replace')
            # 兼容 jsonp 包裹
            if txt.strip().startswith('callback'):
                txt = txt.strip()[txt.find('(') + 1: txt.rfind(')')]
            return json.loads(txt)
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(2)

def main(rebuild=True):
    if rebuild:
        # 提前 import（rebuild_map 模块顶层有 sys.stdout.reconfigure，
        # 若在 stdout 被接管成 StringIO 后 import 会报错）
        import rebuild_map
    with io.open(os.path.join(BASE, 'city_list.json'), encoding='utf-8') as f:
        cities = json.load(f)
    con = sqlite3.connect(DB)
    today = dt.date.today()
    start = (today - dt.timedelta(days=8)).isoformat()
    end = today.isoformat()
    ok, fail, new_rows, forecast_rows = 0, 0, 0, 0
    fails = []
    fail_cities = []
    for c in cities:
        try:
            data = fetch_api(c['en'], start, end)
            rows = []
            for rec in (data.get('dataList') or []):
                lc = rec.get('levelCode')
                d = rec.get('addTime')
                if lc is None or not d or lc < 1:
                    continue
                rows.append((d, c['id'], int(lc), 'weather.com.cn:api'))
            # 区分实况/预报：预报无 elenum/createDate 字段
            n_new = 0
            for rec in (data.get('dataList') or []):
                pass
            for d, cid, lv, src in rows:
                cur = con.execute('SELECT level FROM pollen WHERE date=? AND city_id=?', (d, cid)).fetchone()
                if cur is None:
                    n_new += 1
                elif cur[0] != lv:
                    # API值更新既有回填值 → 以API为准
                    n_new += 1
            con.executemany('INSERT OR REPLACE INTO pollen VALUES(?,?,?,?)', rows)
            new_rows += n_new
            ok += 1
        except Exception as e:
            fail += 1
            fails.append('%s(%s)' % (c['cn'], str(e)[:40]))
            fail_cities.append(c)
        time.sleep(0.3)   # 温和限速
    # 应急兜底：仅当主源「大面积失败」（默认 ≥60% 城市请求失败）才启用。
    # 注意：和风是「过敏风险指数」，与天气网的「花粉浓度实测等级」口径不同
    #      （实测平均偏高 2.25 级），只用于断流时保住服务可用性，不可当作等效数据。
    fb_rows = 0
    if fail_cities:
        try:
            import fetch_backup
            if fetch_backup.should_run(len(fail_cities), len(cities)):
                print('主源失败 %d/%d 城，触发应急兜底（数据口径为过敏风险指数）...'
                      % (len(fail_cities), len(cities)))
                fb_rows, _ = fetch_backup.run(con, fail_cities)
            elif fetch_backup.enabled():
                print('主源失败 %d/%d 城，未达应急阈值，跳过兜底' % (len(fail_cities), len(cities)))
        except Exception as e:
            print('备用源兜底异常(不影响主流程): %s' % e)
    # 预报天数统计
    forecast_rows = con.execute(
        "SELECT COUNT(*) FROM pollen WHERE date > ? AND source='weather.com.cn:api'", (end,)).fetchone()[0]
    con.execute('INSERT INTO fetch_log VALUES(?,?,?)',
                (dt.datetime.now().isoformat(timespec='seconds'), 1 if fail == 0 else 0,
                 'ok=%d fail=%d new=%d forecast=%d backup=%d %s' % (
                     ok, fail, new_rows, forecast_rows, fb_rows, ';'.join(fails)[:200] or '-')))
    con.commit()
    print('采集完成: ok=%d fail=%d 新增/更新=%d 未来预报=%d 备用源兜底=%d' % (
        ok, fail, new_rows, forecast_rows, fb_rows))
    if fails:
        print('失败:', '; '.join(fails))
    con.close()
    # 淡季补缺：主源在 11–2 月普遍返回"暂无"（levelCode<0），若不补，地图会大面积灰。
    # 按"淡季缺口=1 级很低"的口径补齐省级序列（与历史回填一致），保证时间轴逐日连续。
    if rebuild:
        try:
            import fill_offseason
            fill_offseason.main()
        except Exception as e:
            print('淡季补缺失败(不影响主流程): %s' % e)
    if rebuild:
        try:
            rebuild_map.main()
        except Exception as e:
            print('rebuild_map 失败(不影响入库): %s' % e)

if __name__ == '__main__':
    main(rebuild='--no-rebuild' not in sys.argv)
