# -*- coding: utf-8 -*-
"""pollen-map 数据库查询小工具（服务器上无 mysql 客户端时用）

用法（在服务器上，容器内执行）：
    docker exec -it pollen-map python3 q.py "SELECT COUNT(*) FROM pollen"
    docker exec -it pollen-map python3 q.py            # 不带参数=常用概览

也可在宿主机上先 source .env 再跑（需 pymysql）：
    cd /root/pollen_app && export $(grep -v '^#' .env | xargs) && python3 q.py "SQL"
"""
import sys
import db

DEFAULT_SQL = """
SELECT '总行数' AS 指标, COUNT(*) AS 值 FROM pollen
UNION ALL SELECT '城市数', COUNT(DISTINCT city_id) FROM pollen
UNION ALL SELECT '天数', COUNT(DISTINCT date) FROM pollen
UNION ALL SELECT '最早日期', MIN(date) FROM pollen
UNION ALL SELECT '最新日期', MAX(date) FROM pollen
"""


def main():
    sql = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SQL
    # 直接调 pymysql 原生 execute，args 传 None：
    # 传 () 或任何 args 都会触发 SQL 格式化，导致 LIKE 'x%' 里的 % 报
    # "not enough arguments for format string"
    with db.Session() as s:
        s.cur.execute(sql)
        rows = s.cur.fetchall()
        if not rows:
            print('(无结果)')
            return
        cols = [d[0] for d in (s.cur.description or [])]
        if cols:
            print(' | '.join(cols))
            print('-' * 40)
        for r in rows:
            print(' | '.join('' if v is None else str(v) for v in r))


if __name__ == '__main__':
    main()
