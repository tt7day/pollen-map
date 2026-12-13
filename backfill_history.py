# -*- coding: utf-8 -*-
"""历史数据回溯入库（主源 API 的 2 年历史窗口）

用途：换机/重建时一次性把近两年真实数据灌入 pollen.db，替代原 national_2year.json
回填（后者是 31 省代表值的近似序列，本脚本拉的是各城市真实等级）。

数据口径：
  - levelCode >= 1  → 真实等级 1..5
  - levelCode == 0  → 官方明确「未检测到花粉」，按 1 级（很低）入库，与页面
    LV 映射一致；0 与 -1 不同，-1/-2 是「暂无数据」，直接跳过
  - 预报（无 createDate/elenum 字段）不写入，避免与 future 数据混淆

用法：
  python backfill_history.py                # 默认 2025-01-01 ~ 今天
  python backfill_history.py --start 2025-01-01
  python backfill_history.py --since 2024-12-01 --no-write   # 只看不写
"""
import argparse, io, json, os, ssl, sqlite3, sys, time, urllib.request
import datetime as dt

sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None
BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, 'pollen.db')
API = ('https://graph.weatherdt.com/ty/pollen/v2/hfindex.html'
       '?eletype=1&city=%s&start=%s&end=%s&predictFlag=false')
UA = {
  'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                 '(KHTML, like Gecko) Chrome/126.0 Safari/537.36'),
  'Referer': 'https://www.weather.com.cn/',
}
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
SRC = 'weather.com.cn:api:history'


def fetch(en_city, start, end, retries=3):
    url = API % (en_city, start, end)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
                txt = r.read().decode('utf-8', errors='replace')
            if txt.strip().startswith('callback'):
                txt = txt.strip()[txt.find('(') + 1: txt.rfind(')')]
            return json.loads(txt)
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(2 + i * 2)
    raise last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2025-01-01')
    ap.add_argument('--end', default=None)
    ap.add_argument('--no-write', action='store_true')
    args = ap.parse_args()

    end = args.end or dt.date.today().isoformat()
    with io.open(os.path.join(BASE, 'city_list.json'), encoding='utf-8') as f:
        cities = json.load(f)
    if not os.path.exists(DB):
        raise SystemExit('pollen.db 不存在，请先运行 db_init.py 建表')

    con = sqlite3.connect(DB)
    total_rows = 0
    ok = fail = 0
    fails = []
    skipped_pred = 0
    level_hist = {}
    t0 = time.time()

    for idx, c in enumerate(cities, 1):
        try:
            data = fetch(c['en'], args.start, end)
            rows = []
            for rec in (data.get('dataList') or []):
                lc, d = rec.get('levelCode'), rec.get('addTime')
                if lc is None or not d:
                    continue
                # 预报记录无 createDate/elenum，不落库
                if 'createDate' not in rec and 'elenum' not in rec:
                    skipped_pred += 1
                    continue
                if lc >= 1:
                    lv = int(lc)
                elif lc == 0:
                    lv = 1          # 官方「未检测到花粉」→ 1 级很低
                else:
                    continue        # -1/-2 暂无数据
                if not (1 <= lv <= 5):
                    continue
                rows.append((d, c['id'], lv, SRC))
                level_hist[lv] = level_hist.get(lv, 0) + 1
            if not args.no_write:
                con.executemany('INSERT OR REPLACE INTO pollen VALUES(?,?,?,?)', rows)
                con.commit()
            total_rows += len(rows)
            ok += 1
            print('[%2d/%d] %-4s %s 行数=%d' % (idx, len(cities), c['cn'],
                                               c['en'], len(rows)))
        except Exception as e:
            fail += 1
            fails.append('%s(%s)' % (c['cn'], str(e)[:50]))
            print('[%2d/%d] %-4s 失败: %s' % (idx, len(cities), c['cn'], str(e)[:80]))
        time.sleep(0.25)

    elapsed = time.time() - t0
    print('\n回溯完成：成功 %d 城 / 失败 %d 城，写入/更新 %d 行，耗时 %.1fs'
          % (ok, fail, total_rows, elapsed))
    print('等级分布:', dict(sorted(level_hist.items())))
    print('跳过预报记录:', skipped_pred)
    if fails:
        print('失败:', '; '.join(fails))

    if not args.no_write:
        dmin, dmax, cnt = con.execute(
            'SELECT MIN(date), MAX(date), COUNT(*) FROM pollen').fetchone()
        ncity = con.execute('SELECT COUNT(DISTINCT city_id) FROM pollen').fetchone()[0]
        print('库内现状: %d 行，%d 城，覆盖 %s ~ %s' % (cnt, ncity, dmin, dmax))
        con.execute('INSERT INTO fetch_log VALUES(?,?,?)',
                    (dt.datetime.now().isoformat(timespec='seconds'),
                     1 if fail == 0 else 0,
                     'history backfill %s..%s ok=%d fail=%d rows=%d'
                     % (args.start, end, ok, fail, total_rows)))
        con.commit()
    con.close()
    return 0 if fail == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
