# -*- coding: utf-8 -*-
"""统一数据访问层（MySQL / 阿里云 RDS）

设计原则：
  1. 应用代码只调用 db.query / db.execute / db.executemany，不再直接碰 sqlite3
  2. 连接参数全部来自环境变量（密码不落代码、不落仓库、不落镜像）
       RDS_HOST / RDS_PORT / RDS_USER / RDS_PASS / RDS_DB
     容器内由 docker-compose 的 environment 注入（值来源于宿主机 .env，600 权限）
  3. SQL 用 %s 占位符（pymysql 风格）；对外暴露的 helper 内部统一处理
  4. 幂等写：pollen 表用 ON DUPLICATE KEY UPDATE，等同于 SQLite 的 INSERT OR REPLACE

本地/离线降级：若 RDS 不可达，抛 DbUnavailable，由调用方决定是否中止
（采集任务中止但服务继续，页面用上一次成功构建的产物）。
"""
import os
import sys
import time

try:
    import pymysql
    import pymysql.cursors
except ImportError:  # 容器内没装时给出清晰提示
    pymysql = None

sys.stdout.reconfigure(encoding='utf-8') if hasattr(sys.stdout, 'reconfigure') else None


class DbUnavailable(Exception):
    """数据库不可达（网络/认证/超时），调用方应视为软失败。"""


def _cfg():
    return {
        'host': os.environ.get('RDS_HOST',
                               'rm-2ze6oxm2q97v1fhg3.mysql.cn-beijing.rds.aliyuncs.com'),
        'port': int(os.environ.get('RDS_PORT', '3306')),
        'user': os.environ.get('RDS_USER', 'root'),
        'password': os.environ.get('RDS_PASS', ''),
        'database': os.environ.get('RDS_DB', 'pollen_map'),
        'charset': 'utf8mb4',
        'connect_timeout': 10,
        'read_timeout': 60,
        'write_timeout': 120,
        'autocommit': False,
    }


def connect(db=None):
    """建立连接，失败重试 3 次后抛 DbUnavailable。"""
    if pymysql is None:
        raise DbUnavailable('pymysql 未安装：pip install pymysql')
    cfg = _cfg()
    if db:
        cfg['database'] = db
    if not cfg['password']:
        raise DbUnavailable('RDS_PASS 未设置（检查 .env / 容器 environment）')
    last = None
    for i in range(3):
        try:
            return pymysql.connect(**cfg)
        except Exception as e:
            last = e
            if i < 2:
                time.sleep(1 + i)
    raise DbUnavailable('连接 RDS 失败: %s' % last)


class Session:
    """轻量会话封装，接口刻意贴近 sqlite3 的 execute/executemany，便于替换。"""

    def __init__(self, db=None):
        self.con = connect(db)
        self.cur = self.con.cursor()

    # ---- 查询 ----
    def query(self, sql, args=None):
        self.cur.execute(sql, args or ())
        return self.cur.fetchall()

    def query_one(self, sql, args=None):
        self.cur.execute(sql, args or ())
        return self.cur.fetchone()

    def scalar(self, sql, args=None):
        row = self.query_one(sql, args)
        return row[0] if row else None

    # ---- 写入 ----
    def execute(self, sql, args=None):
        self.cur.execute(sql, args or ())
        return self.cur.rowcount

    def executemany(self, sql, rows):
        if not rows:
            return 0
        self.cur.executemany(sql, rows)
        return self.cur.rowcount

    def commit(self):
        self.con.commit()

    def rollback(self):
        try:
            self.con.rollback()
        except Exception:
            pass

    # ---- 便捷写：pollen 幂等 ----
    def upsert_pollen(self, rows):
        """rows: [(date, city_id, level, source), ...]"""
        return self.executemany(
            'INSERT INTO pollen(date, city_id, level, source) VALUES(%s,%s,%s,%s) '
            'ON DUPLICATE KEY UPDATE level=VALUES(level), source=VALUES(source)', rows)

    def log_fetch(self, ok, detail, ts=None):
        import datetime as dt
        ts = ts or dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        return self.execute(
            'INSERT INTO fetch_log(ts, ok, detail) VALUES(%s,%s,%s)',
            (ts, 1 if ok else 0, (detail or '')[:1000]))

    def close(self):
        try:
            self.cur.close()
            self.con.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            self.rollback()
        self.close()
        return False


def ping():
    """健康检查用：返回 (ok, version_or_error)"""
    try:
        with Session() as s:
            v = s.scalar('SELECT VERSION()')
            return True, v
    except Exception as e:
        return False, str(e)[:200]
