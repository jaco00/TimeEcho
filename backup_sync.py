#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""备份校验 / 源文件同步移动 / 文本备份包导出。

由 serve.py 的工具页调用，全部在本机运行；只读扫描阶段绝不修改任何照片。

核心约束（与 UI_DESIGN / 用户需求一致）：
  - 源文件索引只做 stat；只有 (文件名, 大小) 冲突或后续精确验证时才计算 BLAKE3 采样指纹，
    并缓存到 hash_cache，避免重复读取磁盘。
  - 两条独立匹配链：EXIF (TimeEcho:*) 优先，缺失时查目标目录的 album_manifest.jsonl。
  - 状态分级：EXACT / MATCHED / MISSING / AMBIGUOUS / CONFLICT / INVALID。
    文件匹配成功 != 路径匹配成功；只有 MATCHED 进入移动列表。
  - 移动前逐条复核（源仍在、大小与 hash 未变、目标不存在、无重复目标、不越界）。
  - 备份包只含重建相册所需的文本数据：photo_list_*.json + favorites/cover/private。

Hash 算法与 te_metadata.py / blake3_sample.py 完全一致：
  blake3-sample-v1-25-50-75-90-16384
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import blake3_sample as b3

HASH_ALGORITHM = b3.HASH_ALGORITHM
MANIFEST_NAME = "album_manifest.jsonl"
SKIP_DIRS = frozenset({".cache", ".albumdata", ".transcode-history", ".git",
                       "site", "__pycache__", ".thumb", "$recycle.bin", "system volume information"})
STATUS_NAME = "backup-status.json"
RESULT_NAME = "backup-result.json"
UNDO_PREFIX = "backup-move-undo-"
PHOTO_LIST_PREFIX = "photo_list_"
BACKUP_ZIP_PREFIX = "backup_"
BACKUP_ZIP_DIR = "backup"  # <album_dir>/.cache/backup，非持久化；只保留最新

MEDIA_EXTS = frozenset({
    ".avif", ".webp", ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".heic", ".heif",
    ".hif", ".bmp", ".tif", ".tiff", ".jxl", ".jp2", ".j2k", ".jpx", ".gif",
    ".mp4", ".m4v", ".mov", ".webm", ".wmv", ".avi", ".mkv", ".mts", ".m2ts",
    ".3gp", ".mpg", ".mpeg", ".ts", ".flv", ".dng", ".cr2", ".cr3", ".nef",
    ".arw", ".orf", ".rw2", ".raf", ".raw",
})
VIDEO_TAILS = (".venc", ".h265", ".h264")
VIDEO_EXTS = frozenset({
    ".mp4", ".m4v", ".mov", ".webm", ".wmv", ".avi", ".mkv",
    ".mts", ".m2ts", ".3gp", ".mpg", ".mpeg", ".ts", ".flv",
})
# 快速校验：标准压缩产物的合法输入扩展名（不含产物自身后缀）
IMAGE_INPUT_EXTS = frozenset(MEDIA_EXTS - VIDEO_EXTS - {".avif"})
VIDEO_OUTPUT_TAILS = tuple(t + ".mp4" for t in VIDEO_TAILS)
_FIELD_RE = re.compile(r"<TimeEcho:([A-Za-z0-9_]+)>([^<]*)</TimeEcho:\1>")
_TAG_RE = re.compile(r"^TimeEcho:([A-Za-z0-9_]+)$", re.I)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

STATES = ("EXACT", "MATCHED", "MISSING", "AMBIGUOUS", "CONFLICT", "INVALID")


def norm_rel(s: str) -> str:
    """统一为 / 分隔、去前导 ./ 与 /，小写用于查表。"""
    s = str(s or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/").casefold()


def walk_files(root: Path, exts: frozenset[str] | None = None,
               stop: threading.Event | None = None) -> Iterable[Path]:
    """遍历目录，跳过缓存/系统/隐藏目录；只 yield 目标扩展名文件。"""
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        if stop is not None and stop.is_set():
            return
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            p = Path(dirpath) / name
            if exts is not None and _ext_of(name) not in exts:
                if not any(name.lower().endswith(t + ".mp4") for t in VIDEO_TAILS):
                    continue
            yield p


def _ext_of(name: str) -> str:
    return Path(name).suffix.lower()


def is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def rel_posix(path: Path, root: Path) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def read_xmp_fields(path: Path) -> dict[str, str]:
    """用 Pillow + XML 解析器读取 TimeEcho:* 图片标记（与 te_metadata 一致）。"""
    import te_metadata as tmd
    return tmd.read_image_fields(path)


def _parse(blob: bytes) -> dict[str, str]:
    text = blob.decode("utf-8", "replace")
    return {m.group(1): m.group(2).strip() for m in _FIELD_RE.finditer(text)}


def read_video_tags(path: Path, ffprobe: str = "") -> dict[str, str]:
    """视频的 TimeEcho:* 兜底读取（仅当头尾未命中且给了 ffprobe 时）。"""
    import subprocess
    exe = ffprobe or "ffprobe"
    try:
        proc = subprocess.run(
            [exe, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, check=False)
        if proc.returncode != 0:
            return {}
        tags = (json.loads(proc.stdout).get("format") or {}).get("tags") or {}
        return {m.group(1): str(v).strip()
                for k, v in tags.items() if (m := _TAG_RE.match(str(k)))}
    except Exception:  # noqa: BLE001
        return {}


def has_required_fields(fields: dict[str, str]) -> bool:
    """是否具备身份校验必需的完整 TimeEcho 字段。"""
    return (fields.get("HashAlgorithm") == HASH_ALGORITHM
            and bool(_HEX64.match((fields.get("Hash") or "").lower()))
            and (fields.get("SourceSize") or "").isdigit()
            and bool(fields.get("SourceFormat")))


def read_meta_fields(path: Path, ffprobe: str = "") -> dict[str, str]:
    """图片读 XMP 头尾；视频若 XMP 未命中则回退 ffprobe 读 MP4 容器 TimeEcho:* 标签。

    批量压缩对视频用 ffmpeg -metadata 写入 TimeEcho:*（MP4 udta 自定义原子），
    不是 XMP 文本，只读文件头尾 96KB 的正则会全部漏掉。
    """
    fields = read_xmp_fields(path)
    if ffprobe and Path(path).suffix.lower() in VIDEO_EXTS and not has_required_fields(fields):
        tags = read_video_tags(path, ffprobe)
        if tags:
            fields = {**tags, **fields}
    return fields


def album_stem(album_rel: str) -> str:
    """压缩产物主名：去掉 .venc / .h265 / .h264 之类的视频输出尾巴。"""
    stem = Path(album_rel).stem
    low = stem.lower()
    for tail in VIDEO_TAILS:
        if low.endswith(tail):
            return stem[:-len(tail)]
    return stem


def quick_pair_ok(album_rel: str, source_rel: str) -> bool:
    """快速校验的后缀规则：相册为 .avif / .*.mp4 标准产物，源为合法输入格式。

    同后缀不算转换对，交给完整逻辑（如原样文件同路径同指纹）。
    """
    an, sn = Path(album_rel).name.lower(), Path(source_rel).name.lower()
    ae, se = _ext_of(an), _ext_of(sn)
    if ae == ".avif":
        return se != ".avif" and se in IMAGE_INPUT_EXTS
    if any(an.endswith(tail) for tail in VIDEO_OUTPUT_TAILS):
        # .mp4 -> .venc.mp4 是合法转换对；已同编码尾巴的同名源不算转换对
        return se in VIDEO_EXTS and sn != an
    return False


def quick_rel_key(rel: str) -> tuple[str, str]:
    """同相对路径（目录 + 去编码尾巴的主名，大小写无关）作为快速匹配键。"""
    return (Path(rel).parent.as_posix().casefold(), album_stem(rel).casefold())


def derived_source_rel(album_rel: str, source_format: str) -> str:
    """EXIF 无源相对路径：按相册相对目录 + 同主名 + SourceFormat 推导源路径。"""
    fmt = str(source_format or "").strip().lstrip(".").lower()
    if not fmt:
        return ""
    parent = Path(album_rel).parent.as_posix()
    name = album_stem(album_rel) + "." + fmt
    return f"{parent}/{name}" if parent and parent != "." else name


def load_manifests(album_root: Path, stop: threading.Event | None = None) -> dict[str, dict]:
    """读取目标目录（含子目录）下由批量压缩工具生成的 album_manifest.jsonl。"""
    out: dict[str, dict] = {}
    for dirpath, dirnames, filenames in os.walk(album_root, topdown=True):
        if stop is not None and stop.is_set():
            break
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        if MANIFEST_NAME not in filenames:
            continue
        mp = Path(dirpath) / MANIFEST_NAME
        try:
            with mp.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    a = norm_rel(row.get("album_rel") or "")
                    if a:
                        out[a] = row
        except OSError:
            continue
    return out


class BackupManager:
    """管理扫描 / 移动 / 导出三个后台任务与状态落盘。"""

    def __init__(self, album_root: Path, albumdata: Path,
                 cache_dir: Path | None = None, backup_dir: Path | None = None):
        self.album_root = album_root.resolve()
        self.albumdata = albumdata.resolve()
        # 备份包是非持久化派生数据，放 .cache/backup；只保留最新一个
        self.cache_dir = (cache_dir or (self.album_root / ".cache")).resolve()
        self.backup_dir = (Path(backup_dir) if backup_dir else self.cache_dir / BACKUP_ZIP_DIR).resolve()
        self.albumdata.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.status: dict[str, Any] = {"state": "idle", "started": 0}
        self.result: dict[str, Any] = {}
        self.hash_cache: dict[str, str] = {}

    # ---------- 状态读写 ----------

    def _write(self, name: str, obj: dict) -> None:
        p = self.albumdata / name
        tmp = p.with_suffix(p.suffix + ".tmp")
        try:
            tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass

    def status_payload(self) -> dict[str, Any]:
        with self.lock:
            if self.status:
                return dict(self.status)
        return self._load_status()

    def _load_status(self) -> dict[str, Any]:
        try:
            return json.loads((self.albumdata / STATUS_NAME).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {"state": "idle", "started": 0}

    def result_payload(self, limit: int = 500) -> dict[str, Any]:
        with self.lock:
            if self.result:
                res = self.result
            else:
                try:
                    res = json.loads((self.albumdata / RESULT_NAME).read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    return {"stats": {}, "errors": [], "moves": [], "truncated": False}
        errors = res.get("errors") or []
        moves = res.get("moves") or []
        return {
            "started": res.get("started"),
            "stats": res.get("stats") or {},
            "errors": errors[:limit],
            "error_total": len(errors),
            "moves": moves[:limit],
            "move_total": len(moves),
            "truncated": len(errors) > limit or len(moves) > limit,
            "photo_list": res.get("photo_list"),
            "backup_zip": res.get("backup_zip"),
            "moved": res.get("moved", 0),
            "src_root": res.get("src_root", ""),
        }

    def _set_status(self, **kw) -> None:
        with self.lock:
            self.status.update(kw)
            self.status["ts"] = time.time()
            snap = dict(self.status)
        self._write(STATUS_NAME, snap)

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def cancel(self) -> bool:
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                return False
            self.stop.set()
            return True

    # ---------- 采样指纹（带缓存） ----------

    def get_hash(self, path: Path, key: str | None = None) -> str:
        k = key or str(path)
        if k in self.hash_cache:
            return self.hash_cache[k]
        try:
            hv = b3.sample_hash(path)
        except OSError:
            hv = ""
        self.hash_cache[k] = hv
        return hv

    # ---------- 阶段 1：源目录索引（只 stat） ----------

    def build_source_index(self, src_root: Path, on_progress: Callable[[int, int], None]) -> tuple[dict, dict, dict, dict]:
        index: dict[tuple[str, int], list[dict]] = defaultdict(list)
        by_rel: dict[str, dict] = {}
        by_size: dict[int, list[dict]] = defaultdict(list)
        total = 0
        for p in walk_files(src_root, stop=self.stop):
            if self.stop.is_set():
                raise InterruptedError()
            try:
                st = p.stat()
            except OSError:
                continue
            rel = rel_posix(p, src_root)
            key = (p.name.casefold(), st.st_size)
            rec = {"path": p, "rel": rel, "size": st.st_size, "hash": ""}
            index[key].append(rec)
            by_rel[norm_rel(rel)] = rec
            by_size[st.st_size].append(rec)
            total += 1
            if total % 256 == 0:
                on_progress(total, 0)
        # 只有冲突键才立即算 hash 并缓存，符合「按需计算」的约束
        conflicts = 0
        for key, recs in index.items():
            if len(recs) > 1:
                conflicts += 1
                for rec in recs:
                    rec["hash"] = self.get_hash(rec["path"], norm_rel(rec["rel"]))
        on_progress(total, conflicts)
        return index, by_rel, by_size, {"files": total, "conflicts": conflicts}

    # ---------- 阶段 2：相册文件匹配 ----------

    def scan(self, src_root: Path, ffprobe: str = "", quick: bool = False) -> dict[str, Any]:
        src_root = src_root.resolve()
        started = time.time()
        self.stop.clear()
        self.hash_cache.clear()
        self.result = {}
        self._set_status(state="starting", phase="index", done=0, total=0, pct=0,
                         started=started, finished=None, message="", error="",
                         stoppable=True, current={}, counts={k: 0 for k in STATES},
                         src_root=str(src_root), album_root=str(self.album_root),
                         quick=bool(quick))
        # 源目录文件总数未知，用饱和曲线把索引阶段映射到 0~15%，
        # 避免 done=total 让进度条先冲到 100%，再在相册校验阶段归零重跑。
        def _index_pct(n: int) -> float:
            return round(15.0 * (1.0 - math.exp(-max(0, n) / 12000.0)), 2)

        try:
            # 1. 源索引
            index, by_rel, by_size, idx_stats = self.build_source_index(
                src_root, lambda done, conflicts: self._set_status(
                    phase="index", done=0, total=0, pct=_index_pct(done),
                    message=f"索引源文件 {done:,} · 冲突键 {conflicts:,}"))
            if self.stop.is_set():
                raise InterruptedError()
            self._set_status(phase="index", done=0, total=0, pct=15,
                             message=f"源索引完成 {idx_stats['files']:,} 个文件，冲突键 {idx_stats['conflicts']:,}"
                                     + ("（快速校验）" if quick else ""))

            # 快速校验索引：只按 (目录, 主名) 归桶，不读文件内容
            quick_index: dict[tuple[str, str], list[dict]] = defaultdict(list)
            if quick:
                for rec in by_rel.values():
                    quick_index[quick_rel_key(rec["rel"])].append(rec)

            # 2. Manifest（目标目录里的 album_manifest.jsonl）
            manifests = load_manifests(self.album_root, self.stop)
            if self.stop.is_set():
                raise InterruptedError()
            self._set_status(phase="manifest", done=0, total=0, pct=18,
                             message=f"读取 album_manifest.jsonl：{len(manifests):,} 条")

            # 3. 相册文件列表
            album_files = list(walk_files(self.album_root, MEDIA_EXTS, self.stop))
            total = len(album_files)
            self._set_status(phase="album", done=0, total=total, pct=20,
                             message=f"校验相册文件 {total:,} 个")
            counts: Counter[str] = Counter()
            items: list[dict] = []
            errors: list[dict] = []
            moves: list[dict] = []
            exact_path = 0
            matched_file = 0
            quick_matched = 0

            from concurrent.futures import ThreadPoolExecutor
            from functools import partial
            exif_workers = max(2, min(8, (os.cpu_count() or 4)))
            read_meta = partial(read_meta_fields, ffprobe=ffprobe)
            with ThreadPoolExecutor(max_workers=exif_workers) as pool:
                for chunk_start in range(0, total, 256):
                    if self.stop.is_set():
                        raise InterruptedError()
                    chunk = album_files[chunk_start:chunk_start + 256]
                    # 快速校验：同 rel + 后缀符合且唯一候选时，跳过 EXIF 读取与指纹计算
                    quick_hits: dict[str, dict] = {}
                    if quick:
                        for p in chunk:
                            rel = rel_posix(p, self.album_root)
                            cands = [r for r in quick_index.get(quick_rel_key(rel), [])
                                     if quick_pair_ok(rel, r["rel"])]
                            if len(cands) == 1:
                                quick_hits[norm_rel(rel)] = cands[0]
                    slow = [p for p in chunk if norm_rel(rel_posix(p, self.album_root)) not in quick_hits]
                    exifs = list(pool.map(read_meta, slow))
                    exif_map = dict(zip(slow, exifs))
                    for offset, p in enumerate(chunk):
                        i = chunk_start + offset + 1
                        album_rel = rel_posix(p, self.album_root)
                        ar = norm_rel(album_rel)
                        man = manifests.get(ar)
                        if ar in quick_hits:
                            row = self._quick_row(album_rel, quick_hits[ar])
                            quick_matched += 1
                        else:
                            row = self._match_one(album_rel, p, exif_map.get(p, {}), man,
                                                  index, by_rel, by_size)
                        row["album_rel"] = album_rel
                        items.append(row)
                        st = row["status"]
                        counts[st] += 1
                        if st == "EXACT":
                            exact_path += 1
                        elif st == "MATCHED":
                            matched_file += 1
                            moves.append({
                                "album_rel": album_rel,
                                "source_rel": row["source_rel"],
                                "target_rel": row["target_rel"],
                                "basis": row["match_basis"],
                                "source_size": row["source_size"],
                                "source_hash": row["source_hash"],
                                "target_exists": False,
                                "conflict": False,
                            })
                        elif st in ("MISSING", "AMBIGUOUS", "CONFLICT", "INVALID"):
                            errors.append({
                                "album_rel": album_rel,
                                "status": st,
                                "source_rel": row.get("source_rel") or "",
                                "detail": row.get("detail") or "",
                                "exif": row.get("exif_summary") or "",
                                "manifest": bool(man),
                            })
                        if i % 128 == 0 or i == total:
                            self._set_status(phase="album", done=i, total=total,
                                             pct=20 + 80 * (i / max(1, total)),
                                             current={"name": album_rel},
                                             counts=dict(counts),
                                             message=f"校验 {i:,}/{total:,} · 完全匹配 {exact_path:,} · 需移动 {matched_file:,}")

            # 目标存在 / 路径冲突标记（只读，不动文件）
            target_seen: set[str] = set()
            for mv in moves:
                t = norm_rel(mv["target_rel"])
                tp = src_root / mv["target_rel"]
                sp = src_root / mv["source_rel"]
                same_file = False
                if tp.exists():
                    try:
                        same_file = sp.samefile(tp)
                    except OSError:
                        pass
                mv["target_exists"] = tp.exists()
                mv["same_file"] = same_file
                mv["conflict"] = (mv["target_exists"] and not same_file) or (t in target_seen) or (
                    t in by_rel and norm_rel(mv["source_rel"]) != t and not same_file)
                target_seen.add(t)

            stats = {
                "source_files": idx_stats["files"],
                "source_conflict_keys": idx_stats["conflicts"],
                "album_files": total,
                "manifest_entries": len(manifests),
                "exact": exact_path,
                "matched": matched_file,
                "move_count": len(moves),
                "conflict_moves": sum(1 for m in moves if m["conflict"]),
                "error_count": len(errors),
                "quick": bool(quick),
                "quick_matched": quick_matched,
                "states": dict(counts),
                "elapsed": round(time.time() - started, 1),
            }
            res = {
                "started": started,
                "src_root": str(src_root),
                "album_root": str(self.album_root),
                "algorithm": HASH_ALGORITHM,
                "quick": bool(quick),
                "stats": stats,
                "items": items,
                "errors": errors,
                "moves": moves,
                "moved": 0,
                "photo_list": None,
                "backup_zip": None,
            }
            self.result = res
            self._write(RESULT_NAME, res)
            self._set_status(state="done", phase="album", done=total, total=total, pct=100,
                             current={}, counts=dict(counts), stoppable=False,
                             message=(("快速校验" if quick else "校验") +
                                      f"完成：完全匹配 {exact_path:,}，需移动 {matched_file:,}，异常 {len(errors):,}"
                                      + (f"（快速命中 {quick_matched:,}）" if quick else "")),
                             finished=time.time())
            return res
        except InterruptedError:
            self._set_status(state="cancelled", stoppable=False, current={},
                             message="已停止校验", finished=time.time())
            return {"cancelled": True}
        except Exception as exc:  # noqa: BLE001
            self._set_status(state="error", stoppable=False, current={},
                             error=str(exc), message="校验失败", finished=time.time())
            return {"error": str(exc)}

    @staticmethod
    def _quick_row(album_rel: str, rec: dict) -> dict:
        """快速校验命中：同 rel + 合法后缀对，口径与 _finalize 的 EXACT 一致。"""
        return {
            "album_rel": album_rel,
            "source_rel": rec["rel"],
            "target_rel": "",
            "source_size": rec["size"],
            "source_hash": "",
            "status": "EXACT",
            "match_basis": "快速校验（同 rel + 后缀符合）",
            "detail": "快速模式：同相对路径且后缀符合转换规则，跳过 EXIF/指纹校验",
            "exif_summary": "",
        }

    def _match_one(self, album_rel: str, album_path: Path, exif: dict[str, str], man: dict | None,
                   index: dict, by_rel: dict, by_size: dict) -> dict:
        """返回单条相册文件的匹配结果（不修改磁盘）。"""
        base = {
            "album_rel": album_rel, "source_rel": "", "target_rel": "",
            "source_size": 0, "source_hash": "", "status": "INVALID",
            "match_basis": "", "detail": "", "exif_summary": "",
        }
        exif_ok = has_required_fields(exif)
        exif_hash = (exif.get("Hash") or "").lower()
        exif_size = int(exif.get("SourceSize") or 0)
        exif_fmt = (exif.get("SourceFormat") or "").strip().lstrip(".").lower()
        if exif:
            base["exif_summary"] = f"size={exif_size}, hash={exif_hash[:12]}, fmt={exif_fmt}"

        man_hash = str(man.get("source_hash") or "").lower() if man else ""
        man_size = int(man.get("source_size") or 0) if man else 0
        man_rel = str(man.get("source_rel") or "") if man else ""

        if exif_ok and man:
            # 两条链路都存在：身份不一致记为 CONFLICT，不自动选择
            if ((man_hash and man_hash != exif_hash)
                    or (man_size and man_size != exif_size)
                    or (man_rel and norm_rel(man_rel) != norm_rel(derived_source_rel(album_rel, exif_fmt)))):
                base.update(status="CONFLICT", source_rel=man_rel, source_size=man_size,
                            source_hash=man_hash,
                            match_basis="EXIF vs album_manifest",
                            detail="EXIF 与 album_manifest 记录的源文件身份不一致，需人工确认")
                return base

        if exif_ok:
            return self._resolve(album_rel, exif_hash, exif_size,
                                 derived_source_rel(album_rel, exif_fmt), index, by_rel, by_size,
                                 "EXIF")
        if man and man_hash and _HEX64.match(man_hash) and man_size:
            return self._resolve(album_rel, man_hash, man_size, man_rel, index, by_rel, by_size,
                                 "album_manifest")
        # 原样文件（未转码、因此没有 TimeEcho 元数据）：同相对路径 + 同大小 + 同采样指纹，
        # 可证明源文件已在位，直接判 EXACT，不做任何移动。
        cand = by_rel.get(norm_rel(album_rel))
        if cand is not None:
            try:
                a_size = album_path.stat().st_size
            except OSError:
                a_size = 0
            if a_size and a_size == cand["size"]:
                a_hash = self.get_hash(album_path, norm_rel(album_rel))
                s_hash = cand["hash"] or self.get_hash(cand["path"], norm_rel(cand["rel"]))
                if a_hash and a_hash == s_hash:
                    return self._finalize(base, cand, album_rel, "同路径同指纹（原样文件）")
        if exif:
            base["detail"] = "EXIF 扩展信息不完整或算法不匹配，且无 album_manifest 记录"
        else:
            base["detail"] = "无 TimeEcho EXIF 扩展信息，且无 album_manifest 记录"
        return base

    def _resolve(self, album_rel: str, want_hash: str, want_size: int,
                 guess_rel: str, index: dict, by_rel: dict, by_size: dict, basis: str) -> dict:
        base = {
            "album_rel": album_rel, "source_rel": "", "target_rel": "",
            "source_size": want_size, "source_hash": want_hash,
            "status": "MISSING", "match_basis": basis, "detail": "",
        }
        # 第一优先级：推导路径 / manifest 记录的源路径存在
        cand = by_rel.get(norm_rel(guess_rel)) if guess_rel else None
        if cand is not None:
            if cand["size"] == want_size:
                hv = cand["hash"] or self.get_hash(cand["path"], norm_rel(cand["rel"]))
                if hv == want_hash:
                    return self._finalize(base, cand, album_rel, basis + " + 同路径指纹")
            # 同路径不满足，退回全局 (文件名, 大小) 索引
        # 先按文件名 + 大小、再按主名 + 大小缩小候选；最后按大小桶懒算指纹兜底
        # （源目录里可能已存在同名 .h265.mp4 / .venc.mp4 副本，推导出的 .mp4 名会落空）
        fname = Path(guess_rel).name if guess_rel else ""
        cands = list(index.get((fname.casefold(), want_size), [])) if fname else []
        seen = {norm_rel(r["rel"]) for r in cands}
        target_stem = album_stem(album_rel).casefold()
        for (n, sz), recs in index.items():
            if sz == want_size and Path(n).stem.casefold() == target_stem:
                for rec in recs:
                    if norm_rel(rec["rel"]) not in seen:
                        seen.add(norm_rel(rec["rel"]))
                        cands.append(rec)
        hits = []
        for rec in cands:
            hv = rec["hash"] or self.get_hash(rec["path"], norm_rel(rec["rel"]))
            if hv == want_hash:
                hits.append(rec)
        if not hits:
            for rec in by_size.get(want_size, []):
                if norm_rel(rec["rel"]) in seen:
                    continue
                hv = rec["hash"] or self.get_hash(rec["path"], norm_rel(rec["rel"]))
                if hv == want_hash:
                    hits.append(rec)
        if len(hits) == 1:
            return self._finalize(base, hits[0], album_rel, basis + " + 全局指纹唯一匹配")
        if len(hits) > 1:
            base.update(status="AMBIGUOUS",
                        detail=f"全局索引命中 {len(hits)} 个相同指纹的源文件，不自动选择")
            return base
        base["detail"] = "推导路径及全局 (文件名, 大小) 索引均未找到匹配的源文件"
        return base

    @staticmethod
    def _finalize(base: dict, rec: dict, album_rel: str, basis: str) -> dict:
        src_rel = rec["rel"]
        sdir = Path(src_rel).parent.as_posix()
        adir = Path(album_rel).parent.as_posix()
        # Windows 文件系统大小写不敏感：仅目录大小写不同（如 F7203 vs f7203）视为同路径
        ci = os.name == "nt"
        same_dir = sdir.casefold() == adir.casefold() if ci else sdir == adir
        same_stem = album_stem(src_rel).casefold() == album_stem(album_rel).casefold()
        same_rel = norm_rel(src_rel) == norm_rel(album_rel)
        out = dict(base)
        out["source_rel"] = src_rel
        out["source_size"] = rec["size"]
        out["source_hash"] = rec["hash"] or base["source_hash"]
        out["match_basis"] = basis
        if same_rel or (same_dir and same_stem):
            out["status"] = "EXACT"
            out["target_rel"] = ""
            out["detail"] = "相对路径一致，确认匹配"
        else:
            out["status"] = "MATCHED"
            out["target_rel"] = (adir + "/" + Path(src_rel).name) if adir and adir != "." else Path(src_rel).name
            out["detail"] = "Hash 唯一匹配，但相对路径不同，需同步移动源文件"
        return out

    # ---------- 阶段 3：执行移动 ----------

    def execute_moves(self, selected: list[dict] | None = None) -> dict[str, Any]:
        with self.lock:
            if self.running():
                return {"ok": False, "error": "已有备份任务在运行"}
            res = self.result or self._load_result()
            if not res or not res.get("stats"):
                return {"ok": False, "error": "请先完成校验扫描"}
            plan = res.get("moves") or []
            if selected is not None:
                by_key = {(norm_rel(m["source_rel"]), norm_rel(m["target_rel"])): m for m in plan}
                picked = []
                for s in selected:
                    k = (norm_rel(s.get("source_rel") or ""), norm_rel(s.get("target_rel") or ""))
                    if k not in by_key:
                        return {"ok": False, "error": "移动列表已失效，请重新校验"}
                    picked.append(by_key[k])
                plan = picked
            else:
                plan = [m for m in plan if not m.get("conflict")]
            src_root = Path(res["src_root"]).resolve()
            started = time.time()
            self.stop.clear()
            self._set_status(state="starting", phase="move", done=0, total=len(plan),
                             started=started, finished=None, stoppable=True,
                             message="移动前复核", error="")
            try:
                # 执行前检查：全部通过才能动第一个文件
                checked = []
                src_keys = {norm_rel(m["source_rel"]) for m in res.get("moves") or []}
                target_keys: set[str] = set()
                problems: list[str] = []
                for mv in plan:
                    srel, trel = mv["source_rel"], mv["target_rel"]
                    sp, tp = src_root / srel, src_root / trel
                    tk = norm_rel(trel)
                    if not (is_relative_to(sp, src_root) and is_relative_to(tp, src_root)):
                        problems.append(f"{srel}: 路径越界")
                        continue
                    if not sp.is_file():
                        problems.append(f"{srel}: 源文件不存在")
                        continue
                    if tp.exists():
                        problems.append(f"{srel}: 目标已存在 {trel}")
                        continue
                    if tk in target_keys:
                        problems.append(f"{srel}: 多个源文件计划移动到同一目标 {trel}")
                        continue
                    if tk in src_keys and tk != norm_rel(srel):
                        problems.append(f"{srel}: 目标 {trel} 是另一个计划移动的源文件")
                        continue
                    try:
                        st = sp.stat()
                        hv = self.get_hash(sp, norm_rel(srel))
                    except OSError as exc:
                        problems.append(f"{srel}: 读取失败 {exc}")
                        continue
                    if st.st_size != int(mv.get("source_size") or 0) or hv != (mv.get("source_hash") or ""):
                        problems.append(f"{srel}: 大小或 Hash 已变化，已终止")
                        continue
                    target_keys.add(tk)
                    checked.append((sp, tp, srel, trel))
                if problems:
                    self._set_status(state="error", stoppable=False, finished=time.time(),
                                     message="执行前检查未通过", error=problems[0])
                    return {"ok": False, "error": "；".join(problems[:10]), "problems": problems[:100]}

                self._set_status(state="running", phase="move", done=0, total=len(checked),
                                 message=f"复核通过，开始移动 {len(checked):,} 个源文件")
                moved: list[dict] = []
                for i, (sp, tp, srel, trel) in enumerate(checked, 1):
                    if self.stop.is_set():
                        break
                    try:
                        tp.parent.mkdir(parents=True, exist_ok=True)
                        os.rename(sp, tp)  # Windows 上目标存在会直接报错，绝不覆盖
                        moved.append({"from": srel, "to": trel})
                    except OSError as exc:
                        self._set_status(state="error", stoppable=False, finished=time.time(),
                                         message="移动中断", error=f"{srel}: {exc}")
                        return {"ok": False, "error": f"{srel}: {exc}", "moved": len(moved),
                                "undo": self._write_undo(moved)}
                    if i % 32 == 0 or i == len(checked):
                        self._set_status(phase="move", done=i, total=len(checked),
                                         current={"name": trel},
                                         message=f"已移动 {i:,}/{len(checked):,}")
                undo = self._write_undo(moved)
                # 更新 photo_list 中已移动项的 source_rel
                by_src = {norm_rel(m["from"]): m["to"] for m in moved}
                for it in res.get("items") or []:
                    k = norm_rel(it.get("source_rel") or "")
                    if k in by_src:
                        it["source_rel"] = by_src[k]
                for mv in res.get("moves") or []:
                    mv["moved"] = norm_rel(mv["source_rel"]) in by_src
                res["moved"] = len(moved)
                # 移动后 photo_list 已更新为新的 source_rel，旧备份包作废，下次生成会重新打包
                res["backup_zip"] = None
                for old in self.backup_dir.glob(BACKUP_ZIP_PREFIX + "*.zip"):
                    try:
                        old.unlink()
                    except OSError:
                        pass
                photo_list = self.write_photo_list(res)
                res["photo_list"] = photo_list
                self.result = res
                self._write(RESULT_NAME, res)
                self._set_status(state="done", phase="move", done=len(checked), total=len(checked),
                                 stoppable=False, current={}, finished=time.time(),
                                 message=f"已移动 {len(moved):,} 个源文件，photo_list 已更新")
                return {"ok": True, "moved": len(moved), "undo": undo,
                        "photo_list": photo_list}
            except Exception as exc:  # noqa: BLE001
                self._set_status(state="error", stoppable=False, finished=time.time(),
                                 message="移动失败", error=str(exc))
                return {"ok": False, "error": str(exc)}

    def _load_result(self) -> dict:
        try:
            return json.loads((self.albumdata / RESULT_NAME).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _write_undo(self, moved: list[dict]) -> str:
        name = UNDO_PREFIX + datetime.now().strftime("%Y%m%d_%H%M%S") + ".json"
        try:
            (self.albumdata / name).write_text(
                json.dumps({"version": 1, "created_at": time.time(), "moves": moved},
                           ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            return ""
        return name

    # ---------- 阶段 4：photo_list 与文本备份包 ----------

    def write_photo_list(self, res: dict) -> str:
        name = PHOTO_LIST_PREFIX + datetime.now().strftime("%Y%m%d_%H%M%S") + ".json"
        payload = {
            "version": 1,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "algorithm": HASH_ALGORITHM,
            "src_root": res.get("src_root", ""),
            "album_root": res.get("album_root", ""),
            "stats": res.get("stats") or {},
            "moved": res.get("moved", 0),
            "items": [
                {
                    "album_rel": it.get("album_rel", ""),
                    "source_rel": it.get("source_rel", ""),
                    "source_size": it.get("source_size", 0),
                    "source_hash": it.get("source_hash", ""),
                    "status": it.get("status", ""),
                    "match_basis": it.get("match_basis", ""),
                }
                for it in (res.get("items") or [])
            ],
        }
        (self.albumdata / name).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return name

    def export_backup(self, force_new: bool = False) -> dict[str, Any]:
        """只打包重建相册需要的文本数据：photo_list + favorites/cover/private。"""
        with self.lock:
            if self.running():
                return {"ok": False, "error": "已有备份任务在运行"}
            res = self.result or self._load_result()
            if not res or not res.get("items"):
                return {"ok": False, "error": "请先完成校验扫描"}
            if not force_new and res.get("backup_zip"):
                zp = self.backup_dir / res["backup_zip"]
                if zp.is_file():
                    return {"ok": True, "name": zp.name, "bytes": zp.stat().st_size}
            started = time.time()
            self.stop.clear()
            self._set_status(state="starting", phase="export", done=0, total=1,
                             started=started, finished=None, stoppable=False,
                             message="生成文本备份包", error="")
            try:
                photo_list = self.write_photo_list(res)
                res["photo_list"] = photo_list
                zip_name = BACKUP_ZIP_PREFIX + datetime.now().strftime("%Y%m%d_%H%M%S") + ".zip"
                zip_path = self.backup_dir / zip_name
                include = [photo_list, "favorites.txt", "cover.json", "private.txt"]
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                    for fn in include:
                        p = self.albumdata / fn
                        if p.is_file():
                            zf.write(p, arcname=f".albumdata/{fn}")
                # 只保留最新备份包：清理 .cache/backup 与旧版误放在 .albumdata 的 backup_*.zip
                for base in (self.backup_dir, self.albumdata):
                    for old in base.glob(BACKUP_ZIP_PREFIX + "*.zip"):
                        if old != zip_path:
                            try:
                                old.unlink()
                            except OSError:
                                pass
                res["backup_zip"] = zip_name
                self.result = res
                self._write(RESULT_NAME, res)
                self._set_status(state="done", phase="export", done=1, total=1,
                                 stoppable=False, finished=time.time(),
                                 message=f"备份包已生成：{zip_name}",
                                 photo_list=photo_list, backup_zip=zip_name)
                return {"ok": True, "name": zip_name, "bytes": zip_path.stat().st_size,
                        "photo_list": photo_list,
                        "files": [fn for fn in include if (self.albumdata / fn).is_file()]}
            except Exception as exc:  # noqa: BLE001
                self._set_status(state="error", phase="export", stoppable=False,
                                 finished=time.time(), message="生成备份包失败", error=str(exc))
                return {"ok": False, "error": str(exc)}
