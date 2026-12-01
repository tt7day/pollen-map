# -*- coding: utf-8 -*-
"""应急数据源：和风天气（QWeather）花粉过敏指数

⚠️ 重要：这不是主源的等效替代品
--------------------------------------------------------------------
2026-10-24 实测对比（主源当天有值的 8 个城市，逐城比对）：
    广州 1→5、重庆 1→5、南充 1→5、成都 2→5、石家庄/张家口/福州 1→2、拉萨 1→1
    平均偏高 2.25 级，8 城里有 4 城差 ≥2 级。
原因是两者指标不同：
    - 主源（中国天气网）= 花粉浓度实测等级，站点观测，非花粉季报 0/无值；
    - 和风 = 花粉过敏风险指数，按气温/湿度/风速/降水等气象条件推算，一年四季都给 1~5 级。
所以本模块只在主源「大面积断流」时应急启用（保住服务可用性），默认关闭；
不要用它填补「某城当天没值」的缺口——那是季节性的「无花粉」，不是数据缺失。

用途
----
主源（中国天气网 graph.weatherdt.com）整体挂掉时，至少让地图还能更新，不至于停摆。

其他优势（万一将来需要长期启用）
  - LocationID 沿用中国天气网城市码（北京 101010100），city_list.json 可原样复用；
  - 免费额度 5 万次/月，我们满负荷也只有 53 城 × 1 次/天 ≈ 1600 次/月。

配置（qweather.json，同目录；文件不存在或 enabled=false 时本模块完全休眠）
  {
    "enabled": true,
    "api_host": "abcxyz.qweatherapi.com",    // 控制台「项目管理」里的专属 API Host（不是 devapi.qweather.com）
    "api_key": "你的 API KEY",
    "path": "/v7/indices",                   // 实测本账号 /v7/indices 可用，days 支持 1d/3d
    "days": 3,
    "min_fail_ratio": 0.6                    // 主源失败城市占比达到多少才触发（0~1）
  }

鉴权说明
  和风 2025 年起主推 JWT（Ed25519 签名），API KEY 方式仍可用，但 2027-01-01 起会限制每日请求量。
  这里用 API KEY（容器里没装 cryptography/PyJWT，纯标准库最稳）；若日后要换 JWT，
  只需在容器里装 cryptography 后补一个 _jwt() 分支，接口调用部分不用改。

写入 source='qweather:api'。注意 pollen 表主键是 (date, city_id)，同一城市同一天只有一行，
数据源是「谁最后写谁生效」：兜底只处理主源失败的城市，所以不会顶掉主源当天已有的实测值；
若该日本来是回填（backfill）值，则会被真实值替换，这是更好的结果。
"""
import gzip, io, json, os, ssl, sys, time, urllib.request, urllib.error, zlib

BASE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(BASE, 'qweather.json')
SRC = 'qweather:api'
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
UA = {'User-Agent': 'pollen-map/1.0 (+backup-source)'}


def load_config():
    """读配置；缺失/关闭/未填 key 一律返回 None，调用方据此跳过。"""
    if not os.path.exists(CONF):
        return None
    try:
        with io.open(CONF, encoding='utf-8') as f:
            cfg = json.load(f)
    except Exception as e:
        print('[qweather] 配置解析失败: %s' % e)
        return None
    if not cfg.get('enabled'):
        return None
    if not cfg.get('api_host') or not cfg.get('api_key'):
        print('[qweather] 配置不完整（需要 api_host / api_key），跳过')
        return None
    cfg.setdefault('path', '/v7/indices')
    cfg.setdefault('days', 1)
    return cfg


def enabled():
    return load_config() is not None


def should_run(n_fail, n_total):
    """是否需要启用应急兜底。
    只有主源「大面积失败」才算真断流；个别城市超时、或某城只是当天没值（levelCode=0 被丢弃）
    都不应触发——后者是季节性的「无花粉」，不是数据缺失。"""
    cfg = load_config()
    if not cfg:
        return False
    ratio = float(n_fail) / max(int(n_total), 1)
    return ratio >= float(cfg.get('min_fail_ratio', 0.6))


def parse(data, city_id):
    """把和风返回体解析成 [(date, city_id, level, source)]。
    只取 type=7 的记录；level 非 1~5 的丢弃。抽出来单独成函数便于用样例数据做自测。"""
    if str(data.get('code')) != '200':
        raise RuntimeError('code=%s' % data.get('code'))
    rows = []
    for rec in (data.get('daily') or []):
        if str(rec.get('type')) != '7':
            continue
        try:
            lv = int(rec.get('level'))
        except (TypeError, ValueError):
            continue
        d = (rec.get('date') or '')[:10]
        if not d or lv < 1 or lv > 5:
            continue
        rows.append((d, city_id, lv, SRC))
    return rows


def fetch_city(cfg, city_id, retries=2):
    url = 'https://%s%s/%dd?type=7&location=%s' % (
        cfg['api_host'], cfg['path'].rstrip('/'), int(cfg['days']), city_id)
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=dict(UA, **{
                'X-QW-Api-Key': cfg['api_key'],
                'Accept-Encoding': 'gzip, deflate',
            }))
            with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
                raw = r.read()
                enc = (r.headers.get('Content-Encoding') or '').lower()
            # 和风无论请求头怎么写都会返回 gzip（实测），这里按魔数/响应头双重判断
            if raw[:2] == b'\x1f\x8b' or 'gzip' in enc:
                raw = gzip.decompress(raw)
            elif 'deflate' in enc:
                raw = zlib.decompress(raw)
            return json.loads(raw.decode('utf-8', errors='replace'))
        except urllib.error.HTTPError as e:
            # 401/403 是鉴权问题，重试没意义，直接把错误抛给上层
            if e.code in (401, 403):
                raise RuntimeError('HTTP %d（检查 api_host / api_key）' % e.code)
            if i == retries - 1:
                raise
            time.sleep(1.5)
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(1.5)


def run(con, cities):
    """为给定城市列表兜底采集并入库。返回 (写入行数, 失败城市名列表)。"""
    cfg = load_config()
    if not cfg:
        return 0, []
    total, failed = 0, []
    for c in cities:
        try:
            data = fetch_city(cfg, c['id'])
            rows = parse(data, c['id'])
            if rows:
                con.executemany('INSERT OR REPLACE INTO pollen VALUES(?,?,?,?)', rows)
                total += len(rows)
        except Exception as e:
            failed.append('%s(%s)' % (c.get('cn', c.get('id')), str(e)[:40]))
        time.sleep(0.15)   # 温和限速，53 城约 8 秒
    con.commit()
    if total or failed:
        print('[qweather] 兜底写入 %d 行，失败 %d 城%s' % (
            total, len(failed), ('：' + '; '.join(failed[:5])) if failed else ''))
    return total, failed


def _selftest():
    """离线自测：用文档里的样例返回体校验解析逻辑，不联网。"""
    sample = {"code": "200", "updateTime": "2021-03-30T10:36+08:00", "daily": [
        {"date": "2021-03-30", "type": "7", "name": "过敏指数", "level": "4",
         "category": "易发", "text": "天气条件易诱发过敏"},
        {"date": "2021-03-31", "type": "7", "name": "过敏指数", "level": "5",
         "category": "极易发", "text": ""},
        {"date": "2021-04-01", "type": "7", "name": "过敏指数", "level": "0",
         "category": "无", "text": ""},
        {"date": "2021-04-02", "type": "1", "name": "运动指数", "level": "2",
         "category": "较适宜", "text": ""}]}
    rows = parse(sample, '101010100')
    assert len(rows) == 2, rows
    assert rows[0] == ('2021-03-30', '101010100', 4, SRC), rows[0]
    assert rows[1][2] == 5
    print('[selftest] parse OK ->', rows)

    # 鉴权失败要能被识别
    try:
        parse({"code": "401"}, '101010100')
        raise AssertionError('应当抛错')
    except RuntimeError as e:
        print('[selftest] 错误码识别 OK ->', e)

    # 配置状态（三态：未配置 / 已配置但关闭 / 已启用）
    if not os.path.exists(CONF):
        print('[selftest] 配置状态: 无 qweather.json（应急源未配置）')
    else:
        try:
            raw = json.load(io.open(CONF, encoding='utf-8'))
        except Exception as e:
            print('[selftest] 配置状态: 文件无法解析 -> %s' % e)
            return
        if not raw.get('enabled'):
            print('[selftest] 配置状态: 已配置但关闭（standby，应急时把 enabled 改 true）')
        else:
            cfg = load_config()
            print('[selftest] 配置状态: 已启用 host=%s days=%s 阈值=%s' % (
                cfg['api_host'], cfg['days'], cfg.get('min_fail_ratio', 0.6))
                if cfg else '已启用但配置不完整（缺 api_host/api_key）')


if __name__ == '__main__':
    if '--test' in sys.argv:
        _selftest()
    else:
        print('用法: python fetch_backup.py --test   （只做离线自测，不联网不写库）')
