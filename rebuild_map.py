# -*- coding: utf-8 -*-
"""从 pollen.db 重建全国地图数据（national_2year.json）并注入生成最终 HTML。

数据层级（优先级从高到低）：
  1. API 实况（weather.com.cn:api，日期 ≤ 今日）——省级取该省全部 API 城市 max
  2. API 预报（weather.com.cn:api，日期 > 今日）——同上取 max，仅用于延展地图时间轴
  3. 原回填序列（backfill:national_2year）——历史主体，API 覆盖段逐日覆盖
省级聚合口径：省内多城市取最大等级（省级风险地图按"最高风险区"定级，
与已交付版本一致——北京 9/16 取 5 级即多站 max 的结果）。

边界处理：
  - 29/31 省有 API 预报（9/24），西藏（拉萨 9/19 后停）、浙江（杭州 9/21 后停）
    预报缺失时该省终点为最后 API 实况日，不强行外推
  - 各省 2026 序列终点日期可以不同（地图时间轴长度 = 全局最长）
"""
import io, json, os, sqlite3, sys, datetime as dt
sys.stdout.reconfigure(encoding='utf-8')
BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, 'pollen.db')

# 31 省固定顺序（与已交付版本一致）
PROV_ORDER = [
  '北京市','天津市','河北省','山西省','内蒙古自治区','辽宁省','吉林省','黑龙江省',
  '上海市','江苏省','浙江省','安徽省','福建省','江西省','山东省','河南省',
  '湖北省','湖南省','广东省','广西壮族自治区','海南省','重庆市','四川省','贵州省',
  '云南省','西藏自治区','陕西省','甘肃省','青海省','宁夏回族自治区','新疆维吾尔自治区',
]

# 省 adcode（阿里 DataV GeoAtlas，用于地市下钻 geo/{adcode}.json）
PROV_ADCODE = {
  '河北省': '130000', '山西省': '140000', '内蒙古自治区': '150000',
  '辽宁省': '210000', '吉林省': '220000', '黑龙江省': '230000',
  '江苏省': '320000', '浙江省': '330000', '安徽省': '340000', '福建省': '350000',
  '江西省': '360000', '山东省': '370000', '河南省': '410000', '湖北省': '420000',
  '湖南省': '430000', '广东省': '440000', '广西壮族自治区': '450000', '海南省': '460000',
  '四川省': '510000', '贵州省': '520000', '云南省': '530000', '西藏自治区': '540000',
  '陕西省': '610000', '甘肃省': '620000', '青海省': '630000', '宁夏回族自治区': '640000',
  '新疆维吾尔自治区': '650000',
}

def load_prov_series(con):
    """返回 {省: {日期: 等级}}，API 优先，回填兜底。
    回填数据按「省」直查（db_init 写入时 city_id 均已挂到省内代表城市，
    昆明市修复后 id=101290101 也挂在云南省下，按省聚合天然兼容）。"""
    prov = {p: {} for p in PROV_ORDER}
    # 回填主体：省级 max（每省只有 1 个代表城市回填，max 即原值）
    for d, p, lv in con.execute(
            "SELECT p.date, c.province, MAX(p.level) FROM pollen p "
            "JOIN city c ON c.id=p.city_id "
            "WHERE p.source='backfill:national_2year' "
            "GROUP BY p.date, c.province"):
        if p in prov:
            prov[p][d] = lv
    # 备用源兜底（和风天气，仅主源失败时写入）——优先于回填，但低于主源 API
    for d, p, lv in con.execute(
            "SELECT p.date, c.province, MAX(p.level) FROM pollen p "
            "JOIN city c ON c.id=p.city_id "
            "WHERE p.source='qweather:api' AND c.province IS NOT NULL "
            "GROUP BY p.date, c.province"):
        if p in prov:
            prov[p][d] = lv
    # API 历史回填覆盖（真实历史数据，省级 max；回填仅补其缺口日）
    for d, p, lv in con.execute(
            "SELECT p.date, c.province, MAX(p.level) FROM pollen p "
            "JOIN city c ON c.id=p.city_id "
            "WHERE p.source='weather.com.cn:api:history' AND c.province IS NOT NULL "
            "GROUP BY p.date, c.province"):
        if p in prov:
            prov[p][d] = lv
    # API 实况/预报覆盖（省级 max）
    for d, p, lv in con.execute(
            "SELECT p.date, c.province, MAX(p.level) FROM pollen p "
            "JOIN city c ON c.id=p.city_id "
            "WHERE p.source='weather.com.cn:api' AND c.province IS NOT NULL "
            "GROUP BY p.date, c.province"):
        if p in prov:
            prov[p][d] = lv
    return prov

def load_city_series(con):
    """返回 {城市名: {日期: 等级}}。
    层级：API 实况/预报 > API 历史回填（backfill_city.py 拉取）。
    城市级序列用于「按地市展示」；缺口日期由前端用省级值兜底。"""
    city = {}
    for d, cid, lv in con.execute(
            "SELECT date, city_id, level FROM pollen "
            "WHERE source='qweather:api'"):
        city.setdefault(cid, {})[d] = lv
    for d, cid, lv in con.execute(
            "SELECT date, city_id, level FROM pollen "
            "WHERE source='weather.com.cn:api:history'"):
        city.setdefault(cid, {})[d] = lv
    for d, cid, lv in con.execute(
            "SELECT date, city_id, level FROM pollen "
            "WHERE source='weather.com.cn:api'"):
        city.setdefault(cid, {})[d] = lv
    # 映射到城市名
    out = {}
    for cid, name in con.execute('SELECT id, name FROM city'):
        if cid in city:
            out[name] = city[cid]
    return out

def build():
    con = sqlite3.connect(DB)
    prov = load_prov_series(con)
    city = load_city_series(con)
    city_prov = dict(con.execute('SELECT name, province FROM city'))
    con.close()

    today = dt.date.today()
    # 2025-01-01 起始
    d0 = dt.date(2025, 1, 1)
    # 2026 序列终点：全局最长（各省内取 max(回填末日, API 末日)）
    all_dates = set()
    for p in prov.values():
        all_dates.update(p.keys())
    d_last = dt.date.fromisoformat(max(all_dates))
    dates = []
    d = d0
    while d <= d_last:
        dates.append(d.isoformat())
        d += dt.timedelta(days=1)
    n = len(dates)
    # 2026 年起始下标
    i26 = dates.index('2026-01-01')

    provinces = []
    for name in PROV_ORDER:
        seq = prov.get(name, {})
        v = [seq.get(ds) for ds in dates]
        provinces.append({'n': name, 'v': v, 'actual': True})

    # 城市级序列（按地市展示）：缺口日期用省级值兜底，保证序列完整可绘
    cities = []
    for name in sorted(city.keys()):
        seq = city[name]
        pseq = prov.get(city_prov.get(name, ''), {})
        v = [seq.get(ds, pseq.get(ds)) for ds in dates]
        cities.append({'n': name, 'p': city_prov.get(name, ''), 'v': v})

    nat = {'dates': dates, 'provinces': provinces, 'cities': cities,
           'today': today.isoformat(), 'provCode': PROV_ADCODE,
           'noData': ['台湾省', '香港特别行政区', '澳门特别行政区']}
    with io.open(os.path.join(BASE, 'national_2year.json'), 'w', encoding='utf-8') as f:
        json.dump(nat, f, ensure_ascii=False, separators=(',', ':'))

    # 概览输出
    con = sqlite3.connect(DB)
    api_end = {}
    for p, d in con.execute(
            "SELECT c.province, MAX(p.date) FROM pollen p JOIN city c ON c.id=p.city_id "
            "WHERE p.source='weather.com.cn:api' GROUP BY c.province"):
        api_end[p] = d
    hist_cnt = con.execute(
        "SELECT COUNT(DISTINCT city_id) FROM pollen WHERE source='weather.com.cn:api:history'").fetchone()[0]
    con.close()
    print('rebuild: %d 天（%s ~ %s），31 省，%d 城（历史回填城市 %d）' % (n, dates[0], dates[-1], len(cities), hist_cnt))
    api_end_s = sorted(api_end.items(), key=lambda x: x[1], reverse=True)[:8]
    print('API 覆盖到: %s' % api_end_s)
    return n

def inject():
    """注入双模板：桌面版 index.html + 移动版 mobile.html（数据同源）。"""
    with io.open(os.path.join(BASE, 'nat_map_template.html'), 'r', encoding='utf-8') as f:
        tpl = f.read()
    with io.open(os.path.join(BASE, 'mobile_map_template.html'), 'r', encoding='utf-8') as f:
        tpl_m = f.read()
    with io.open(os.path.join(BASE, 'national_2year.json'), 'r', encoding='utf-8') as f:
        nat = json.load(f)
    with io.open(os.path.join(BASE, 'china.json'), 'r', encoding='utf-8') as f:
        geo = json.load(f)
    nat_js = json.dumps(nat, ensure_ascii=False, separators=(',', ':'))
    geo_js = json.dumps(geo, ensure_ascii=False, separators=(',', ':'))
    out = tpl.replace('__NAT_DATA__', nat_js).replace('__CHINA_GEO__', geo_js)
    out_m = tpl_m.replace('__NAT_DATA__', nat_js).replace('__CHINA_GEO__', geo_js)
    assert '__NAT_DATA__' not in out and '__CHINA_GEO__' not in out
    assert '__NAT_DATA__' not in out_m and '__CHINA_GEO__' not in out_m
    for dst, content in ((os.path.join(BASE, 'index.html'), out),
                         (os.path.join(BASE, 'mobile.html'), out_m)):
        with io.open(dst, 'w', encoding='utf-8') as f:
            f.write(content)
        print('inject: %s (%.1f KB)' % (dst, len(content.encode('utf-8'))/1024))

def main():
    build()
    inject()

if __name__ == '__main__':
    main()
