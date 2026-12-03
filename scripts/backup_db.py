#!/usr/bin/env python3
"""每日数据库热备份：trading.db / health.db，保留 7 天（用 Python sqlite3 在线备份 API）。"""

from __future__ import annotations

import gzip
import pathlib
import sqlite3
import time

BACKUP_DIR = pathlib.Path("/home/wmac/backups/db")
TARGETS = [
    (pathlib.Path("/home/ubuntu/binancetrade/var/trading.db"), "trading"),
    (pathlib.Path("/home/wmac/astrbot/data/scripts/health.db"), "health"),
]
KEEP_DAYS = 7


def backup(src: pathlib.Path, name: str, stamp: str) -> pathlib.Path | None:
    if not src.exists():
        return None
    dst = BACKUP_DIR / f"{name}-{stamp}.db"
    # immutable=1：只读且不创建 -wal/-shm 文件，避免以 wmac 身份在 ubuntu 的库目录留下
    # 属主错误的临时文件（曾导致服务「attempt to write a readonly database」启动失败）
    with sqlite3.connect(f"file:{src}?mode=ro&immutable=1", uri=True) as sconn, \
            sqlite3.connect(dst) as dconn:
        sconn.backup(dconn)          # 在线热备，不阻塞写入方
    with open(dst, "rb") as fh, gzip.open(str(dst) + ".gz", "wb") as gz:
        gz.write(fh.read())
    dst.unlink(missing_ok=True)
    return pathlib.Path(str(dst) + ".gz")


def main() -> int:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M")
    for src, name in TARGETS:
        out = backup(src, name, stamp)
        print("备份", name, "->", out.name if out else "源文件不存在")
    cutoff = time.time() - KEEP_DAYS * 86400
    for f in BACKUP_DIR.glob("*.db.gz"):
        if f.stat().st_mtime < cutoff:
            f.unlink()
            print("清理过期", f.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
