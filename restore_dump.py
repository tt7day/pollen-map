# -*- coding: utf-8 -*-
"""从备份的 pollen_dump.sql 重放进 RDS（幂等）

服务器上没有 mysql 客户端，用本脚本替代 `mysql < dump.sql`。

用法（服务器上）：
    # 备份目录需能被容器访问：先拷进 /root/pollen_app（= 容器 /app）
    cp /opt/laobai-backups/pollen-map/2026-12-13/pollen_dump.sql /root/pollen_app/
    docker exec pollen-map python3 restore_dump.py /app/pollen_dump.sql

    # 只看不写
    docker exec pollen-map python3 restore_dump.py /app/pollen_dump.sql --dry-run
"""
import argparse
import sys

import db


def parse_statements(path):
    """把 dump 拆成可执行语句：跳过注释、BEGIN/COMMIT，按行聚合到分号。"""
    stmts = []
    buf = []
    with open(path, encoding='utf-8') as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith('--'):
                continue
            up = line.upper()
            if up in ('BEGIN;', 'COMMIT;', 'BEGIN', 'COMMIT'):
                continue
            buf.append(line)
            if line.endswith(';'):
                stmts.append(' '.join(buf))
                buf = []
    if buf:
        stmts.append(' '.join(buf))
    return stmts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dump', help='pollen_dump.sql 路径（容器内路径）')
    ap.add_argument('--dry-run', action='store_true', help='只解析不写入')
    args = ap.parse_args()

    stmts = parse_statements(args.dump)
    print('解析到 %d 条语句' % len(stmts))
    if not stmts:
        sys.exit('dump 为空或格式不符')

    if args.dry_run:
        for s in stmts[:3]:
            print(' 样例:', s[:100])
        print('dry-run，未写库')
        return

    n_ok, n_bad = 0, 0
    with db.Session() as s:
        for i, q in enumerate(stmts, 1):
            try:
                s.execute(q)
                n_ok += 1
            except Exception as e:
                n_bad += 1
                print('!! 第 %d 条失败: %s' % (i, str(e)[:150]))
        s.commit()
    print('重放完成: ok=%d fail=%d' % (n_ok, n_bad))
    if n_bad:
        sys.exit(1)


if __name__ == '__main__':
    main()
