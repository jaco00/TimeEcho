#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TimeEcho 统一采样指纹：BLAKE3 四段采样（25/50/75/90%，各 16KB）。

算法标识：TimeEcho:HashAlgorithm = "blake3-sample-v1-25-50-75-90-16384"
与 photo_selection_sync.py 的 partial_hash 完全一致：
  - 每段读 16KB，偏移量 = min(int(size * frac), max(0, size - 16KB))
  - 四段顺序喂给同一个 BLAKE3 流，输出 64 位十六进制（32 字节摘要）
  - size 不编进 hash，作为独立维度保存（与 fp 数组分开）

运行环境：
  - 有 blake3 C 扩展时直接用（快，约 0.05ms/文件）；
  - 没有时自动回退到本模块内的纯 Python BLAKE3，结果逐字节一致，
    保证 Linux/OpenWrt/NAS 端只靠标准库也能算出同一个 hash。

历史兼容：
  - 旧版 file_fingerprint 是 size + SHA-256 三段采样（20/50/80% 各 256B，32 hex），
    仍保存在 moves.json / 回收站 .meta 中；用 legacy_sample_hash + matches_fp 兼容比对，
    不需要为了换算法重建索引或重刷全部持久化数据。
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

HASH_ALGORITHM = "blake3-sample-v1-25-50-75-90-16384"
SAMPLE_BYTES = 16 * 1024
SAMPLE_FRACTIONS = (0.25, 0.50, 0.75, 0.90)

_MASK = 0xFFFFFFFF
_IV = (0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
       0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19)
_MSG_PERM = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)
_CHUNK_START = 1
_CHUNK_END = 2
_PARENT = 4
_ROOT = 8

try:
    import blake3 as _blake3_ext
except ImportError:  # pragma: no cover - Linux/路由器端常见
    _blake3_ext = None


def _rotr(x: int, n: int) -> int:
    return ((x >> n) | (x << (32 - n))) & _MASK


def _g(v: list[int], a: int, b: int, c: int, d: int, mx: int, my: int) -> None:
    v[a] = (v[a] + v[b] + mx) & _MASK
    v[d] = _rotr(v[d] ^ v[a], 16)
    v[c] = (v[c] + v[d]) & _MASK
    v[b] = _rotr(v[b] ^ v[c], 12)
    v[a] = (v[a] + v[b] + my) & _MASK
    v[d] = _rotr(v[d] ^ v[a], 8)
    v[c] = (v[c] + v[d]) & _MASK
    v[b] = _rotr(v[b] ^ v[c], 7)


def _compress(cv: tuple[int, ...] | list[int], block: bytes,
              counter: int, block_len: int, flags: int) -> list[int]:
    v = list(cv) + list(_IV[:4]) + [
        counter & _MASK, (counter >> 32) & _MASK, block_len, flags]
    m = list(struct.unpack("<16I", block.ljust(64, b"\x00")))
    for rnd in range(7):
        if rnd:
            m = [m[i] for i in _MSG_PERM]
        _g(v, 0, 4, 8, 12, m[0], m[1])
        _g(v, 1, 5, 9, 13, m[2], m[3])
        _g(v, 2, 6, 10, 14, m[4], m[5])
        _g(v, 3, 7, 11, 15, m[6], m[7])
        _g(v, 0, 5, 10, 15, m[8], m[9])
        _g(v, 1, 6, 11, 12, m[10], m[11])
        _g(v, 2, 7, 8, 13, m[12], m[13])
        _g(v, 3, 4, 9, 14, m[14], m[15])
    # 前 8 个字 = v[0..7] ^ v[8..15]，即该节点的 32 字节 chaining value；
    # BLAKE3-256 的摘要就是根节点的 CV，无需输出 64 字节完整块。
    return [(v[i] ^ v[i + 8]) & _MASK for i in range(8)]


def _chunk_cv(data: bytes, counter: int, root: bool) -> bytes:
    """计算 1KB chunk 的 32 字节 CV（root 时最后一轮带 ROOT 标志）。"""
    cv = list(_IV)
    last = max(1, (len(data) + 63) // 64)
    for i in range(last):
        blk = data[i * 64:(i + 1) * 64]
        flags = 0
        if i == 0:
            flags |= _CHUNK_START
        if i == last - 1:
            flags |= _CHUNK_END | (_ROOT if root else 0)
        cv = _compress(cv, blk, counter, len(blk), flags)
    return struct.pack("<8I", *cv)


def _node_cv(node, root: bool) -> bytes:
    """返回节点（chunk 或 parent）的 32 字节 CV。

    非 keyed 模式下：chunk 的 counter = 全局 chunk 序号，parent 的 counter 恒为 0。
    """
    _cv32, _chunks, kind, a, b, counter = node
    if kind == "chunk":
        return _chunk_cv(a, counter, root)
    flags = _PARENT | (_ROOT if root else 0)
    return struct.pack("<8I", *_compress(list(_IV), a + b, 0, 64, flags))


def _merge(left, right):
    parent_cv = _node_cv((left[0], 0, "parent", left[0], right[0], 0), False)
    return (parent_cv, left[1] + right[1], "parent", left[0], right[0], 0)


def blake3_256(data: bytes) -> bytes:
    """标准 BLAKE3（32 字节摘要）；优先 C 扩展，兜底纯 Python。"""
    if _blake3_ext is not None:
        return _blake3_ext.blake3(data).digest(32)
    if not data:
        return _chunk_cv(b"", 0, True)
    stack = []
    for idx, off in enumerate(range(0, len(data), 1024)):
        chunk = data[off:off + 1024]
        stack.append((_chunk_cv(chunk, idx, False), 1, "chunk", chunk, idx, idx))
        while len(stack) >= 2 and stack[-1][1] == stack[-2][1]:
            right = stack.pop()
            stack.append(_merge(stack.pop(), right))
    node = stack.pop()
    while stack:
        node = _merge(stack.pop(), node)
    return _node_cv(node, True)


def blake3_hex(data: bytes) -> str:
    return blake3_256(data).hex()


def sample_hash(path: Path | str) -> str:
    """BLAKE3 四段采样（25/50/75/90% 各 16KB），返回 64 hex。"""
    p = Path(path)
    size = p.stat().st_size
    span = max(0, size - SAMPLE_BYTES)
    if _blake3_ext is not None:
        h = _blake3_ext.blake3()
        extend = h.update
    else:
        chunks = []
        extend = chunks.append
    with p.open("rb") as fh:
        for frac in SAMPLE_FRACTIONS:
            off = int(size * frac) if size else 0
            if off > span:
                off = span
            fh.seek(off)
            extend(fh.read(SAMPLE_BYTES))
    return h.hexdigest() if _blake3_ext is not None else blake3_hex(b"".join(chunks))


def legacy_sample_hash(path: Path | str, sample: int = 256) -> str:
    """旧版三段采样 SHA-256（size + 20/50/80% 各 256B，前 32 hex），仅用于兼容旧记录。"""
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode("ascii"))
    with p.open("rb") as fh:
        if size < max(1024, sample * 3):
            h.update(fh.read())
        else:
            for pct in (0.2, 0.5, 0.8):
                fh.seek(max(0, min(int(size * pct), size - sample)))
                h.update(fh.read(sample))
    return h.hexdigest()[:32]


def matches_fp(stored_fp, path: Path | str) -> bool:
    """比对已持久化的 [size, hash] 与当前文件，自动兼容新旧两种算法。"""
    if not isinstance(stored_fp, (list, tuple)) or len(stored_fp) < 2:
        return False
    try:
        p = Path(path)
        if int(stored_fp[0] or 0) != p.stat().st_size:
            return False
        old = str(stored_fp[1] or "").strip().lower()
        if len(old) == 64:
            return sample_hash(p) == old
        if len(old) == 32:
            return legacy_sample_hash(p) == old
        return False
    except (OSError, TypeError, ValueError):
        return False
