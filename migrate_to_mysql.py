# -*- coding: utf-8 -*-
"""把本地 SQLite 的 pollen.db 全量迁移到阿里云 RDS MySQL（pollen_map 库）

用法（在 ECS 上执行，RDS 白名单只放行 ECS）：
    python3 migrate_to_mysql.py [--sqlite /root/pollen_app/pollen.db] [--dry-run]

表结构（MySQL）：
    city      id PK, name, province
    pollen    date DATE + city_id + level TINYINT + source，PRIMARY KEY(date, city_id)
              附 idx(city_id, date) 与 idx(source) 便于城市序列/来源过滤
    anchor    date + city_id + value + unit + note + source
    fetch_log id AUTO_INCREMENT, ts, ok, detail
"""
import argparse
import datetime as dt
import os
import sqlite3
import sys

import pymysql

sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None

RDS_HOST = os.environ.get('RDS_HOST',
                          'rm-2ze6oxm2q97v1fhg3.mysql.cn-beijing.rds.aliyuncs.com')
RDS_USER = os.environ.get('RDS_USER', 'root')
RDS_PASS = os.environ.get('RDS_PASS')
RDS_DB = os.environ.get('RDS_DB', 'pollen_map')

DDL = [
    """CREATE TABLE IF NOT EXISTS city (
        id       VARCHAR(16)  NOT NULL PRIMARY KEY,
        name     VARCHAR(32)  NOT NULL,
        province VARCHAR(32)  NOT NULL,
        KEY idx_province (province)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",

    """CREATE TABLE IF NOT EXISTS pollen (
        date    DATE        NOT NULL,
        city_id VARCHAR(16) NOT NULL,
        level   TINYINT     NOT NULL,
        source  VARCHAR(40) NOT NULL DEFAULT '',
        PRIMARY KEY (date, city_id),
        KEY idx_city_date (city_id, date),
        KEY idx_source (source)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",

    """CREATE TABLE IF NOT EXISTS anchor (
        date    DATE        NOT NULL,
        city_id VARCHAR(16) NOT NULL,
        value   DOUBLE      NOT NULL,
        unit    VARCHAR(24) NOT NULL DEFAULT '',
        note    VARCHAR(255) NOT NULL DEFAULT '',
        source  VARCHAR(255) NOT NULL DEFAULT '',
        PRIMARY KEY (date, city_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",

    """CREATE TABLE IF NOT EXISTS fetch_log (
        id     BIGINT      NOT NULL AUTO_INCREMENT PRIMARY KEY,
        ts     DATETIME    NOT NULL,
        ok     TINYINT     NOT NULL DEFAULT 0,
        detail VARCHAR(1000) NOT NULL DEFAULT '',
        KEY idx_ts (ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
]


def batches(rows, size=500):
    for i in range(0, len(rows), size):
        yield rows[i:i + size]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sqlite', default='/root/pollen_app/pollen.db')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    if not RDS_PASS:
        raise SystemExit('缺少 RDS_PASS 环境变量（密码不写进代码）')
    if not os.path.exists(args.sqlite):
        raise SystemExit('SQLite 不存在: %s' % args.sqlite)

    lite = sqlite3.connect(args.sqlite)
    counts = {
        'city': lite.execute('SELECT COUNT(*) FROM city').fetchone()[0],
        'pollen': lite.execute('SELECT COUNT(*) FROM pollen').fetchone()[0],
        'anchor': lite.execute('SELECT COUNT(*) FROM anchor').fetchone()[0],
        'fetch_log': lite.execute('SELECT COUNT(*) FROM fetch_log').fetchone()[0],
    }
    print('SQLite 源数据:', counts)
    dmin, dmax = lite.execute('SELECT MIN(date), MAX(date) FROM pollen').fetchone()
    print('日期范围: %s ~ %s' % (dmin, dmax))
    if args.dry_run:
        print('dry-run，未写入 MySQL')
        return

    my = pymysql.connect(host=RDS_HOST, user=RDS_USER, password=RDS_PASS,
                         charset='utf8mb4', connect_timeout=10, autocommit=False)
    cur = my.cursor()
    cur.execute('CREATE DATABASE IF NOT EXISTS `%s` DEFAULT CHARSET utf8mb4 '
                'COLLATE utf8mb4_unicode_ci' % RDS_DB)
    cur.execute('USE `%s`' % RDS_DB)
    for ddl in DDL:
        cur.execute(ddl)
    my.commit()
    print('表结构就绪')

    # city
    rows = lite.execute('SELECT id, name, province FROM city').fetchall()
    for b in batches(rows):
        cur.executemany('INSERT INTO city(id,name,province) VALUES(%s,%s,%s) '
                        'ON DUPLICATE KEY UPDATE name=VALUES(name), province=VALUES(province)', b)
    my.commit()
    print('city 写入 %d' % len(rows))

    # pollen
    rows = lite.execute('SELECT date, city_id, level, source FROM pollen').fetchall()
    total = 0
    for b in batches(rows, 1000):
        cur.executemany('INSERT INTO pollen(date,city_id,level,source) VALUES(%s,%s,%s,%s) '
                        'ON DUPLICATE KEY UPDATE level=VALUES(level), source=VALUES(source)', b)
        total += len(b)
        if total % 5000 == 0:
            my.commit()
            print('  pollen 进度 %d/%d' % (total, len(rows)))
    my.commit()
    print('pollen 写入 %d' % len(rows))

    # anchor
    rows = lite.execute('SELECT date, city_id, value, unit, note, source FROM anchor').fetchall()
    for b in batches(rows):
        cur.executemany('INSERT INTO anchor(date,city_id,value,unit,note,source) '
                        'VALUES(%s,%s,%s,%s,%s,%s) '
                        'ON DUPLICATE KEY UPDATE value=VALUES(value), unit=VALUES(unit), '
                        'note=VALUES(note), source=VALUES(source)', b)
    my.commit()
    print('anchor 写入 %d' % len(rows))

    # fetch_log（追加，需处理 ts 里的 'T' 分隔符）
    rows = lite.execute('SELECT ts, ok, detail FROM fetch_log').fetchall()
    fixed = []
    for ts, ok, detail in rows:
        try:
            fixed.append((dt.datetime.fromisoformat(ts), int(ok or 0), (detail or '')[:1000]))
        except Exception:
            fixed.append((dt.datetime.now(), int(ok or 0), str(detail)[:1000]))
    for b in batches(fixed):
        cur.executemany('INSERT INTO fetch_log(ts,ok,detail) VALUES(%s,%s,%s)', b)
    my.commit()
    print('fetch_log 写入 %d' % len(fixed))

    # 校验
    cur.execute('SELECT COUNT(*), MIN(date), MAX(date) FROM pollen')
    print('MySQL pollen 现有: rows=%d %s..%s' % cur.fetchone())
    cur.execute('SELECT COUNT(DISTINCT city_id) FROM pollen')
    print('MySQL 城市数: %d' % cur.fetchone()[0])
    cur.execute('SELECT source, COUNT(*) FROM pollen GROUP BY source ORDER BY 2 DESC')
    print('来源分布:', cur.fetchall())
    my.close()
    lite.close()
    print('迁移完成')


if __name__ == '__main__':
    main()
