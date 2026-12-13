# -*- coding: utf-8 -*-
"""生成 national_2year.json（省级逐日序列）——换机/重建时使用

背景：主源 API 在淡季（约 11 月–次年 2 月）只回 "暂无数据"（levelCode<0），
省级覆盖从 30 省掉到 2–6 省，地图会大面积灰。原版靠 national_2year.json
回填补齐（该文件是产物，不入库、随旧机丢失），本脚本按同样口径重建：

填充规则（按优先级）：
  1. 真实 API 数据（省级 = 省内各城 MAX，与线上口径一致）
  2. 淡季（11/1–2/28）缺口 → 1 级（官方"未检测到花粉"语义，10 月初
     北京实测 0–8 粒/千mm² 即为 1 级，与实际一致）
  3. 花季（3–10 月）缺口 → 前后最近真实值线性插值（不外推、不抬高）
  4. 两侧都无数据 → 1 级

输出结构与原版一致：{'dates':[..], 'provinces':[{'n':省,'v':[..]}]}
用法：python build_national_json.py [--start 2025-01-01] [--end 2026-12-13]
"""
import argparse, io, json, os, sys
import db
import datetime as dt

sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None
BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, 'national_2year.json')

PROV_ORDER = [
  '北京市', '天津市', '河北省', '山西省', '内蒙古自治区', '辽宁省', '吉林省', '黑龙江省',
  '上海市', '江苏省', '浙江省', '安徽省', '福建省', '江西省', '山东省', '河南省',
  '湖北省', '湖南省', '广东省', '广西壮族自治区', '海南省', '重庆市', '四川省', '贵州省',
  '云南省', '西藏自治区', '陕西省', '甘肃省', '青海省', '宁夏回族自治区', '新疆维吾尔自治区',
]

# 淡季月份（此段官方普遍"暂无"，按 1 级很低填充）
OFFSEASON = ((11, 12), (1, 2))


def is_offseason(d):
    return d.month in OFFSEASON[0] or d.month in OFFSEASON[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2025-01-01')
    ap.add_argument('--end', default=dt.date.today().isoformat())
    args = ap.parse_args()

    d0 = dt.date.fromisoformat(args.start)
    d1 = dt.date.fromisoformat(args.end)
    dates = []
    d = d0
    while d <= d1:
        dates.append(d.isoformat())
        d += dt.timedelta(days=1)
    n = len(dates)

    con = db.Session()
    # 真实省级序列：省内各城 MAX（仅真实数据源，排除自身回填）
    real = {p: {} for p in PROV_ORDER}
    for ds, p, lv in con.query(
            "SELECT p.date, c.province, MAX(p.level) FROM pollen p "
            "JOIN city c ON c.id=p.city_id "
            "WHERE p.source IN ('weather.com.cn:api','weather.com.cn:api:history') "
            "AND c.province IS NOT NULL GROUP BY p.date, c.province"):
        if p in real:
            real[p][ds.isoformat() if hasattr(ds, 'isoformat') else str(ds)] = int(lv)
    con.close()

    provinces = []
    stats = {'real': 0, 'offseason': 0, 'interp': 0, 'base': 0}
    for name in PROV_ORDER:
        seq = real.get(name, {})
        v = []
        prev_idx, prev_val = None, None
        for i, ds in enumerate(dates):
            if ds in seq:
                v.append(seq[ds])
                stats['real'] += 1
                # 遇到真实值后，回填前面的缺口
                if prev_idx is not None and prev_idx < i - 1:
                    _fill_interp(v, prev_idx, prev_val, i, seq[ds],
                                 dates, is_offseason, stats)
                prev_idx, prev_val = i, seq[ds]
            else:
                v.append(None)   # 占位，稍后统一填充

        # 尾部缺口：向前找最近真实值，无则 1 级
        last_real = None
        for i in range(n - 1, -1, -1):
            if v[i] is not None:
                last_real = i
                break
        # 头部缺口
        first_real = next((i for i in range(n) if v[i] is not None), None)
        for i in range(n):
            if v[i] is not None:
                continue
            ds = dates[i]
            if is_offseason(dt.date.fromisoformat(ds)):
                v[i] = 1
                stats['offseason'] += 1
            elif first_real is not None and i < first_real:
                v[i] = v[first_real] if v[first_real] is not None else 1
                stats['interp'] += 1
            elif last_real is not None and i > last_real:
                v[i] = v[last_real]
                stats['interp'] += 1
            else:
                v[i] = 1
                stats['base'] += 1
        provinces.append({'n': name, 'v': v, 'actual': True})

    nat = {'dates': dates, 'provinces': provinces}
    with io.open(OUT, 'w', encoding='utf-8') as f:
        json.dump(nat, f, ensure_ascii=False, separators=(',', ':'))
    print('生成 %s：%d 天（%s ~ %s），%d 省' % (OUT, n, dates[0], dates[-1], len(provinces)))
    print('填充来源统计:', stats)
    # 抽样校验
    for p in ('北京市', '广东省', '黑龙江省'):
        seq = [x for x in provinces if x['n'] == p][0]['v']
        print('%-6s 前10天: %s | 12月初: %s' % (p, seq[:10],
              seq[dates.index('2026-12-01'):dates.index('2026-12-01') + 5]))


def _fill_interp(v, prev_idx, prev_val, cur_idx, cur_val, dates, is_off, stats):
    """在 prev_idx 与 cur_idx 之间的缺口按淡季/插值规则填 v。"""
    gap = cur_idx - prev_idx - 1
    for k in range(1, gap + 1):
        i = prev_idx + k
        ds = dates[i]
        if is_off(dt.date.fromisoformat(ds)):
            v[i] = 1
            stats['offseason'] += 1
        else:
            # 线性插值（取整，不小于 1）
            val = prev_val + (cur_val - prev_val) * k / (gap + 1)
            v[i] = max(1, int(round(val)))
            stats['interp'] += 1


if __name__ == '__main__':
    main()
