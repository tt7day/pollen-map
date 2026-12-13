# -*- coding: utf-8 -*-
"""淡季缺口补齐（写入 pollen 表，source='backfill:national_2year'）

为什么需要：主源 API 在淡季（约 11 月–次年 2 月）返回 levelCode<0（"暂无"），
省级覆盖从 30 省掉到 2–6 省，地图大面积灰。原版靠 national_2year.json 回填
补齐（该文件为产物、不入库、旧机下线后丢失），本脚本以相同口径直接写库，
这样 rebuild_map.py 的原有优先级链条（api > history > backfill）无需改动。

填充规则（与 build_national_json.py 一致）：
  1. 淡季（11/1–2/28）缺口 → 1 级（官方"未检测到花粉"语义；
     10 月初北京实测 0–8 粒/千mm² 即 1 级，与实际一致）
  2. 花季（3–10 月）缺口 → 前后最近真实值线性插值
  3. 无锚点 → 1 级

每个省只给「代表城市」写一行（与 db_init.backfill 的 PROV_CITY 口径一致），
避免污染城市级真实序列（城市级缺口由前端用省级值兜底）。

用法：python fill_offseason.py [--dry-run]
"""
import argparse, os, sys
import datetime as dt
import db

sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None
BASE = os.path.dirname(os.path.abspath(__file__))
SRC = 'backfill:national_2year'
REAL_SRC = ('weather.com.cn:api', 'weather.com.cn:api:history')
OFF_MONTHS = (11, 12, 1, 2)

PROV_CITY = {
  '北京市': '北京', '天津市': '天津', '河北省': '石家庄', '山西省': '太原',
  '内蒙古自治区': '呼和浩特', '辽宁省': '沈阳', '吉林省': '长春', '黑龙江省': '哈尔滨',
  '上海市': '上海', '江苏省': '无锡', '浙江省': '杭州', '安徽省': '合肥',
  '福建省': '福州', '江西省': '南昌', '山东省': '济南', '河南省': '郑州',
  '湖北省': '武汉', '湖南省': '长沙', '广东省': '广州', '广西壮族自治区': '南宁',
  '海南省': '海口', '重庆市': '重庆', '四川省': '成都', '贵州省': '贵阳',
  '云南省': '昆明', '西藏自治区': '拉萨', '陕西省': '西安', '甘肃省': '兰州',
  '青海省': '西宁', '宁夏回族自治区': '银川', '新疆维吾尔自治区': '乌鲁木齐',
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2025-01-01')
    ap.add_argument('--end', default=dt.date.today().isoformat())
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    con = db.Session()
    cid_of = {name: cid for name, cid in
              ((r[1], r[0]) for r in con.query('SELECT id, name FROM city'))}

    d0 = dt.date.fromisoformat(args.start)
    d1 = dt.date.fromisoformat(args.end)
    dates = []
    d = d0
    while d <= d1:
        dates.append(d.isoformat())
        d += dt.timedelta(days=1)

    def is_off(ds):
        return dt.date.fromisoformat(ds).month in OFF_MONTHS

    rows = []
    stats = {'real': 0, 'off': 0, 'interp': 0, 'base': 0}
    for prov, cname in PROV_CITY.items():
        cid = cid_of.get(cname)
        if not cid:
            print('!! 城市缺失:', cname)
            continue
        # 该省代表城市的真实序列
        raw = {}
        for ds, lv in con.query(
                "SELECT p.date, p.level FROM pollen p WHERE p.city_id=%s "
                "AND p.source IN (%s,%s)", (cid,) + REAL_SRC):
            raw[ds.isoformat() if hasattr(ds, 'isoformat') else str(ds)] = int(lv)
        # 优先用省级 max 补齐（省内其他城市有值时更全）
        prov_max = {}
        for ds, lv in con.query(
                "SELECT p.date, MAX(p.level) FROM pollen p JOIN city c ON c.id=p.city_id "
                "WHERE c.province=%s AND p.source IN (%s,%s) GROUP BY p.date",
                (prov,) + REAL_SRC):
            prov_max[ds.isoformat() if hasattr(ds, 'isoformat') else str(ds)] = int(lv)
        merged = dict(prov_max)
        merged.update(raw)   # 代表城市自身的值优先

        v = [merged.get(ds) for ds in dates]
        # 头尾+中间缺口填充
        real_idx = [i for i, x in enumerate(v) if x is not None]
        if not real_idx:
            for i in range(len(dates)):
                rows.append((dates[i], cid, 1, SRC))
                stats['off' if is_off(dates[i]) else 'base'] += 1
            continue
        first, last = real_idx[0], real_idx[-1]
        for i in range(len(dates)):
            if v[i] is not None:
                stats['real'] += 1
                continue
            ds = dates[i]
            if is_off(ds):
                v[i] = 1
                stats['off'] += 1
            elif i < first:
                v[i] = v[first]
                stats['interp'] += 1
            elif i > last:
                v[i] = v[last]
                stats['interp'] += 1
            else:
                # 中间缺口：找左右真实点插值
                li, ri = i - 1, i + 1
                while li >= 0 and v[li] is None:
                    li -= 1
                while ri < len(v) and v[ri] is None:
                    ri += 1
                if li >= 0 and ri < len(v):
                    frac = (i - li) / (ri - li)
                    v[i] = max(1, int(round(v[li] + (v[ri] - v[li]) * frac)))
                else:
                    v[i] = 1
                stats['interp'] += 1
            rows.append((ds, cid, v[i], SRC))

    print('待写入 %d 行（31 省 × %d 天），统计: %s' % (len(rows), len(dates), stats))
    if args.dry_run:
        print('dry-run，未写库')
        con.close()
        return

    con.upsert_pollen(rows)
    con.commit()
    n_back = con.scalar("SELECT COUNT(*) FROM pollen WHERE source=%s", (SRC,))
    print('写入完成，库内 backfill 行数=%s' % n_back)
    con.close()


if __name__ == '__main__':
    main()
