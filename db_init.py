# -*- coding: utf-8 -*-
"""花粉数据库初始化 + 631天历史数据回填
表结构：
  city(id TEXT PRIMARY KEY, name TEXT, province TEXT)            -- 城市与所属省
  pollen(date TEXT, city_id TEXT, level INT, source TEXT,        -- 每日等级
         PRIMARY KEY(date, city_id))
  anchor(date TEXT, city_id TEXT, value REAL, unit TEXT,         -- 实测数值锚点
         note TEXT, source TEXT, PRIMARY KEY(date, city_id))
  fetch_log(ts TEXT, ok INTEGER, detail TEXT)                    -- 采集日志
数据来源：national_2year.json 回填（31省代表值 + 北京锚点）
"""
import json, io, os, sys, datetime as dt
import db
sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None
# 目录跟随脚本位置，避免硬编码路径（原版写死了一个 Windows 目录）
BASE = os.path.dirname(os.path.abspath(__file__))
NAT_JSON = os.path.join(BASE, 'national_2year.json')

# 58城市 → 省映射（中国天气网花粉频道覆盖城市）
CITY_PROV = {
  '北京':'北京市','银川':'宁夏回族自治区','兰州':'甘肃省','长春':'吉林省','西安':'陕西省',
  '太原':'山西省','沈阳':'辽宁省','乌鲁木齐':'新疆维吾尔自治区','呼和浩特':'内蒙古自治区',
  '聊城':'山东省','淄博':'山东省','承德':'河北省','包头':'内蒙古自治区','鄂尔多斯':'内蒙古自治区',
  '哈尔滨':'黑龙江省','乌兰浩特':'内蒙古自治区','海口':'海南省','天津':'天津市','西宁':'青海省',
  '沧州':'河北省','重庆':'重庆市','武汉':'湖北省','石家庄':'河北省','昆明':'云南省',
  '泊头':'河北省','大连':'辽宁省','济南':'山东省','杭州':'浙江省','乌海':'内蒙古自治区',
  '烟台':'山东省','广州':'广东省','保定':'河北省','扬州':'江苏省','南充':'四川省',
  '无锡':'江苏省','赤峰':'内蒙古自治区','福州':'福建省','合肥':'安徽省','南宁':'广西壮族自治区',
  '拉萨':'西藏自治区','贵阳':'贵州省','南昌':'江西省','长沙':'湖南省','延安':'陕西省',
  '六盘水':'贵州省','咸阳':'陕西省','成都':'四川省','上海':'上海市','榆林':'陕西省',
  '郑州':'河南省','酒泉':'甘肃省','深圳':'广东省','张家口':'河北省',
}
# 城市代码（以 city_list.json 官方解析为准；此映射仅用于锚点表与回填兜底，
# 已与 city_list.json 核对——无锡 101190201、承德 101090402、榆林 101110401 等以官方为准）
CITY_ID = {
  '北京':'101010100','银川':'101170101','兰州':'101160101','长春':'101060101','西安':'101110101',
  '太原':'101100101','沈阳':'101070101','乌鲁木齐':'101130101','呼和浩特':'101080101',
  '聊城':'101121701','淄博':'101120301','承德':'101090402','包头':'101080201','鄂尔多斯':'101080701',
  '哈尔滨':'101050101','乌兰浩特':'101081101','海口':'101310101','天津':'101030100','西宁':'101150101',
  '沧州':'101090701','重庆':'101040100','武汉':'101200101','石家庄':'101090101','昆明':'101290101',
  '泊头':'101090711','大连':'101070201','济南':'101120101','杭州':'101210101','乌海':'101080401',
  '烟台':'101120501','广州':'101280101','保定':'101090201','扬州':'101190601','南充':'101270501',
  '无锡':'101190201','赤峰':'101080601','福州':'101230101','合肥':'101220101','南宁':'101300101',
  '拉萨':'101140101','贵阳':'101260101','南昌':'101240101','长沙':'101250101','延安':'101110300',
  '六盘水':'101260803','咸阳':'101110200','成都':'101270101','上海':'101020100','榆林':'101110401',
  '郑州':'101180101','酒泉':'101160801','深圳':'101280601','张家口':'101090301',
}
assert set(CITY_PROV.keys()) == set(CITY_ID.keys()), (set(CITY_PROV)^set(CITY_ID))

LV_NAME2NUM = {'很低':1,'低':2,'中':3,'高':4,'很高':5,'未检测到花粉':0}

# 实测锚点（沿用页面 ANCHORS，city_id 统一用北京）
ANCHORS_DB = [
  ('2025-03-22','101010100',800,'粒/千mm²','3/22-24连续≥800，很高','北京市气象服务中心/南方+'),
  ('2025-09-09','101010100',1836,'粒/千mm²','年度峰值','北京世纪坛医院（9/9 8时-9/10 8时）'),
  ('2025-09-13','101010100',300,'粒/千mm²','16区中9区>300','花粉监测预报'),
  ('2025-10-09','101010100',4,'粒/千mm²','全区0-8，花粉季结束','花粉监测预报'),
  ('2026-02-23','101010100',128,'粒/千mm²','春季启动（沉降法）','北京世纪坛医院'),
  ('2026-03-06','101010100',8,'粒/m³','5-12 粒/m³ 较低（2级）','北京市气象服务中心（容量法）'),
  ('2026-03-23','101010100',16,'粒/m³','城区大部5级','北京市气象局+北京同仁医院'),
  ('2026-09-10','101010100',370,'粒/千mm²','蒿186+葎184（世纪坛口径）','新京报'),
  ('2026-09-21','101010100',8,'粒/m³','城区约8（顺义10最高）','花粉监测预报（9/21 8-20时）'),
  ('2026-09-01','101110201',391,'粒/千mm²','榆林爆表','陕西气象（公开报道）'),
  ('2026-09-01','101110200',391,'粒/千mm²','咸阳爆表','陕西气象（公开报道）'),
  ('2026-09-02','101080101',147,'粒/千mm²','呼和浩特日均147，近十年同期新高','内蒙古气象（公开报道）'),
]

DDL = [
    '''CREATE TABLE IF NOT EXISTS city (
        id VARCHAR(16) NOT NULL PRIMARY KEY, name VARCHAR(32) NOT NULL,
        province VARCHAR(32) NOT NULL, KEY idx_province (province)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
    '''CREATE TABLE IF NOT EXISTS pollen (
        date DATE NOT NULL, city_id VARCHAR(16) NOT NULL, level TINYINT NOT NULL,
        source VARCHAR(40) NOT NULL DEFAULT '',
        PRIMARY KEY (date, city_id), KEY idx_city_date (city_id, date), KEY idx_source (source)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
    '''CREATE TABLE IF NOT EXISTS anchor (
        date DATE NOT NULL, city_id VARCHAR(16) NOT NULL, value DOUBLE NOT NULL,
        unit VARCHAR(24) NOT NULL DEFAULT '', note VARCHAR(255) NOT NULL DEFAULT '',
        source VARCHAR(255) NOT NULL DEFAULT '', PRIMARY KEY (date, city_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
    '''CREATE TABLE IF NOT EXISTS fetch_log (
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, ts DATETIME NOT NULL,
        ok TINYINT NOT NULL DEFAULT 0, detail VARCHAR(1000) NOT NULL DEFAULT '',
        KEY idx_ts (ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
]

def init_db():
    con = db.Session()
    for ddl in DDL:
        con.execute(ddl)
    con.commit()
    return con

def backfill(con):
    # national_2year.json 是生成产物（不入库）。换机/首次部署时它可能不存在，
    # 此时跳过回填，改由 backfill_history.py 从主源 API 拉近两年真实数据。
    if not os.path.exists(NAT_JSON):
        print('跳过 national_2year.json 回填（文件不存在，请用 backfill_history.py 拉取真实历史）')
        return 0
    with io.open(NAT_JSON, 'r', encoding='utf-8') as f:
        nat = json.load(f)
    # 省会/代表城市 → 省 映射（用 national_2year 的省级序列给该省代表城市回填）
    PROV_CITY = {
      '北京市':'北京','天津市':'天津','河北省':'石家庄','山西省':'太原',
      '内蒙古自治区':'呼和浩特','辽宁省':'沈阳','吉林省':'长春','黑龙江省':'哈尔滨',
      '上海市':'上海','江苏省':'无锡','浙江省':'杭州','安徽省':'合肥',
      '福建省':'福州','江西省':'南昌','山东省':'济南','河南省':'郑州',
      '湖北省':'武汉','湖南省':'长沙','广东省':'广州','广西壮族自治区':'南宁',
      '海南省':'海口','重庆市':'重庆','四川省':'成都','贵州省':'贵阳',
      '云南省':'昆明','西藏自治区':'拉萨','陕西省':'西安','甘肃省':'兰州',
      '青海省':'西宁','宁夏回族自治区':'银川','新疆维吾尔自治区':'乌鲁木齐',
    }
    rows = []
    for p in nat['provinces']:
        cname = PROV_CITY[p['n']]
        cid = CITY_ID[cname]
        for d, lv in zip(nat['dates'], p['v']):
            rows.append((d, cid, lv, 'backfill:national_2year'))
    con.upsert_pollen(rows)
    con.commit()
    return len(rows)

def main():
    con = init_db()
    # 城市表
    con.executemany('INSERT INTO city(id,name,province) VALUES(%s,%s,%s) '
                    'ON DUPLICATE KEY UPDATE name=VALUES(name), province=VALUES(province)',
                    [(cid, n, CITY_PROV[n]) for n, cid in CITY_ID.items()])
    n = backfill(con)
    con.executemany('INSERT INTO anchor(date,city_id,value,unit,note,source) '
                    'VALUES(%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE value=VALUES(value), '
                    'source=VALUES(source)', ANCHORS_DB)
    con.log_fetch(True, 'init+backfill %d rows from national_2year.json' % n)
    con.commit()
    # 概览
    cnt = con.scalar('SELECT COUNT(*) FROM pollen')
    cities = con.scalar('SELECT COUNT(*) FROM city')
    anchors = con.scalar('SELECT COUNT(*) FROM anchor')
    dmin, dmax = con.query_one('SELECT MIN(date), MAX(date) FROM pollen')
    print('DB=%s' % DB)
    print('cities=%d pollen_rows=%d anchors=%d dates=%s..%s' % (cities, cnt, anchors, dmin, dmax))
    con.close()

if __name__ == '__main__':
    main()
