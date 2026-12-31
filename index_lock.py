#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨进程文件锁：保护 layout.bin / strings.json / exif.json 三件套及回收站归档包。

锁文件常驻 <相册>/.albumdata/.index.lock，绝不删除：不同进程必须打开同一个 inode，
字节范围锁才生效。Windows 用 msvcrt.locking，POSIX 用 fcntl.flock；两者都由内核
在进程退出（含强杀）时自动释放，不需要 pid / 时间戳的 stale 检测。

serve.py 内先拿 _ADMIN_LOCK（进程内串行，防同进程重入自死锁）再拿本锁；
gen_album.py 全程持本锁。冲突方非阻塞拿锁失败时返回 IndexLockBusy。
"""
from __future__ import annotations

import os
from pathlib import Path


class IndexLockBusy(OSError):
    """另一个进程（生成工具或管理操作）正持有索引锁。"""


class IndexLock:
    def __init__(self, albumdata: Path):
        self.path = Path(albumdata) / ".index.lock"
        self._fh = None

    def acquire(self) -> bool:
        if self._fh is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # a+b：不存在则创建，存在则复用同一 inode；文件本身永不删除
        fh = open(self.path, "a+b")
        try:
            if os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"\0")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fh = fh
            return True
        except OSError:
            fh.close()
            return False

    def release(self) -> None:
        fh = self._fh
        if fh is None:
            return
        self._fh = None
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()

    def __enter__(self) -> "IndexLock":
        if not self.acquire():
            raise IndexLockBusy("index lock is held by another process")
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


def try_index_lock(albumdata: Path) -> IndexLock | None:
    """非阻塞尝试拿锁；拿不到返回 None（调用方通常回 409）。"""
    lock = IndexLock(albumdata)
    return lock if lock.acquire() else None
