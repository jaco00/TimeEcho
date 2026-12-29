#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""索引三件套（layout.bin / strings.json / exif.json）的事务读写层，纯标准库。

不变式（Z 方案）：
  * id 只存在于这三份文件内部：layout.bin 的 40B 记录显式写 id，
    strings.json 五个数组与 exif.json.items 按 id 下标寻址；
  * strings.paths[id] 非空 = 该槽位被占用（含主索引在用）；为空 = 可复用；
  * 其余所有业务文件（收藏/封面/moves/回收站/标签）一律存 rel，不含 id；
  * 三件套必须同批修改、按 strings -> exif -> layout.bin 顺序落盘，
    layout.bin 最后落盘作为提交点；批量操作只在内存中改完写一次。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import struct
import time
import zlib
from pathlib import Path

REC = 40
REC_FMT = "<II5HIIffB5x"
STR_ARRAYS = ("names", "paths", "thumbs", "durations", "liveVideos")
WRITE_RETRIES = 40
WRITE_DELAY = 0.05


class IndexConsistencyError(RuntimeError):
    """三件套自检不通过，拒绝写入以免扩大损坏。"""


def pack_record(r: dict) -> bytes:
    # 从 layout.bin 读回的记录用 lat/lon；新建/导入记录可能用 gps 元组。
    # 两种都要认，否则任何增量删改都会把已有坐标清成 (0, 0)，地图全部落到非洲几内亚湾。
    gps = r.get("gps")
    if gps and len(gps) >= 2:
        lat, lon = gps[0], gps[1]
    else:
        lat, lon = r.get("lat"), r.get("lon")
    return struct.pack(
        REC_FMT,
        int(r["id"]),
        int(r.get("ts") or 0),
        int(r.get("tw") or 0),
        int(r.get("th") or 0),
        int(r.get("albumId") or 0),
        int(r.get("placeId") or 0),
        int(r.get("camId") or 0),
        int(r.get("thumbId", r["id"])),
        int(r.get("size") or 0),
        float(lat or 0.0),
        float(lon or 0.0),
        int(r.get("flags") or 0),
    )


def unpack_record(raw: bytes) -> dict:
    if len(raw) != REC:
        raise ValueError(f"layout 记录长度错误：{len(raw)} != {REC}")
    (rid, ts, tw, th, album_id, place_id, cam_id,
     thumb_id, size, lat, lon, flags) = struct.unpack(REC_FMT, raw)
    return {
        "id": rid, "ts": ts, "tw": tw, "th": th,
        "albumId": album_id, "placeId": place_id, "camId": cam_id,
        "thumbId": thumb_id, "size": size, "lat": lat, "lon": lon,
        "flags": flags,
    }


def records_from_buf(buf: bytes) -> list[dict]:
    return [unpack_record(buf[k * REC:(k + 1) * REC])
            for k in range(len(buf) // REC)]


def sort_records(records: list[dict]) -> list[dict]:
    """与 gen_album.py 完全一致的时间倒序，保证多进程输出可复现。"""
    return sorted(records, key=lambda r: (r["ts"] is not None, r["ts"] or 0, r["id"]),
                  reverse=True)


def record_sort_key(r: dict) -> tuple:
    return (r["ts"] is not None, r["ts"] or 0, r["id"])


def checksum_of(buf: bytes) -> int:
    return zlib.crc32(buf) & 0xFFFFFFFF


def atomic_write(path: Path, data: bytes, retries: int = WRITE_RETRIES) -> None:
    """原子写 + Windows 占用重试（os.replace 偶发 WinError 5/32）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    for i in range(retries):
        tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.time_ns()}.{i}")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
            return
        except PermissionError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            time.sleep(WRITE_DELAY)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    raise OSError(f"{path.name} 被占用，写入失败")


def atomic_write_json(path: Path, obj, separators=(",", ":"), indent=None) -> None:
    payload = json.dumps(obj, ensure_ascii=False, separators=separators,
                         indent=indent, allow_nan=False).encode("utf-8")
    atomic_write(path, payload)


def file_fingerprint(path: Path, sample: int = 256) -> list:
    """size + 20% / 50% / 80% 采样 hash，用于区分同名新旧照片。

    三段采样避开 EXIF 头部，只读 3 * 256B；小文件（<1KB）读全文件。
    返回 [size, sha256_hex[:32]]。
    """
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode("ascii"))
    with open(p, "rb") as fh:
        if size < max(1024, sample * 3):
            h.update(fh.read())
        else:
            for pct in (0.2, 0.5, 0.8):
                pos = int(size * pct)
                fh.seek(max(0, min(pos, size - sample)))
                h.update(fh.read(sample))
    return [size, h.hexdigest()[:32]]


def meta_path(recycle_dir: Path, rel: str) -> Path:
    """归档包路径：与回收站缩略图同哈希规则，避开非法字符/大小写/路径长度。"""
    key = hashlib.sha256(rel.replace("\\", "/").encode("utf-8")).hexdigest()[:24]
    return Path(recycle_dir) / ".meta" / (key + ".json")


def read_meta(recycle_dir: Path, rel: str) -> dict | None:
    p = meta_path(recycle_dir, rel)
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def write_meta(recycle_dir: Path, rel: str, obj: dict) -> None:
    atomic_write_json(meta_path(recycle_dir, rel), obj)


def delete_meta(recycle_dir: Path, rel: str) -> None:
    try:
        meta_path(recycle_dir, rel).unlink(missing_ok=True)
    except OSError:
        pass


# ---- 回收站新命名：{deletedAt}-{random8}-{originalName} ----
# 原文件名段上限，留出 20 字符前缀和 12 字符 .thumb.webp 后缀，保证整段名 < 255。
TRASH_NAME_MAX = 200


def safe_trash_segment(name: str, max_len: int = TRASH_NAME_MAX) -> str:
    """把原文件名/目录名清理为单段安全名，超长截断，去尾部空格与点。"""
    s = str(name or "").replace("\\", "/").strip().split("/")[-1]
    s = "".join("_" if (ch in '<>:"/\\|?*' or ord(ch) < 32) else ch for ch in s)
    s = s.rstrip(" .")
    if len(s) <= max_len:
        return s or "unnamed"
    # 截断时保留原扩展名，回收站里仍能一眼看出文件类型
    stem, ext = os.path.splitext(s)
    if len(ext) >= max_len:
        return ext[:max_len].rstrip(" .") or "unnamed"
    keep = max_len - len(ext)
    return (stem[:keep].rstrip(" .") + ext).rstrip(" .") or "unnamed"


def meta_name_for_trash(trash_name: str, is_dir: bool = False) -> str:
    """主产物基名 -> .meta 文件名：文件去扩展名换 .json，目录直接加 .json。"""
    return trash_name + ".json" if is_dir else Path(trash_name).stem + ".json"


def thumb_name_for_trash(trash_name: str, is_dir: bool = False) -> str:
    """主产物基名 -> .thumbs 内的名称：文件加 .thumb.webp，目录为同名目录。"""
    return trash_name if is_dir else trash_name + ".thumb.webp"


def alloc_trash_base(recycle_dir: Path, deleted_at: int, original_name: str,
                     *, is_dir: bool = False, reserved: set[str] | None = None,
                     tries: int = 64) -> tuple[str, str, str, str]:
    """分配不冲突的 {deletedAt}-{random8}-{safeName}，返回 (base, meta_name, thumb_name, trash_name)。

    同时检查原产物、meta、缩略图三处；Windows 大小写不敏感，统一 casefold 比对。
    冲突（包括截断后撞名）就继续重摇 random8。
    """
    recycle_dir = Path(recycle_dir)
    meta_dir = recycle_dir / ".meta"
    thumb_dir = recycle_dir / ".thumbs"
    # 结合真实落盘目录长度动态留出余量（含 atomic_write 的 .tmp.<pid>.<ns>.<i> 临时名）
    prefix_len = 10 + 1 + 8 + 1
    budgets = []
    for d, suffix in ((recycle_dir, ".thumb.webp" if not is_dir else ""),
                      (meta_dir, ".json"),
                      (thumb_dir, ".thumb.webp" if not is_dir else "")):
        budgets.append(250 - len(str(d.resolve())) - prefix_len - len(suffix) - 40)
    max_len = max(24, min(TRASH_NAME_MAX, *budgets))
    seg = safe_trash_segment(original_name, max_len=max_len)
    used = {k.casefold() for k in (reserved or set())}
    for _ in range(tries):
        base = f"{int(deleted_at)}-{secrets.token_hex(4)}-{seg}"
        meta_name = meta_name_for_trash(base, is_dir)
        thumb_name = thumb_name_for_trash(base, is_dir)
        keys = (base.casefold(), meta_name.casefold(), thumb_name.casefold())
        if any(k in used for k in keys):
            continue
        if ((recycle_dir / base).exists() or (meta_dir / meta_name).exists()
                or (thumb_dir / thumb_name).exists()):
            continue
        used.update(keys)
        return base, meta_name, thumb_name, base
    raise OSError(f"回收站命名多次冲突，无法分配：{original_name}")


def meta_file_path(recycle_dir: Path, meta_name: str) -> Path:
    """按显式 meta 文件名定位（新命名）。"""
    meta_name = str(meta_name or "").replace("\\", "/").lstrip("/")
    if not meta_name or "/" in meta_name or ".." in meta_name or not meta_name.endswith(".json"):
        raise ValueError("非法 meta 文件名")
    return Path(recycle_dir) / ".meta" / meta_name


def read_meta_file(recycle_dir: Path, meta_name: str) -> dict | None:
    try:
        obj = json.loads(meta_file_path(recycle_dir, meta_name).read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def write_meta_file(recycle_dir: Path, meta_name: str, obj: dict) -> Path:
    p = meta_file_path(recycle_dir, meta_name)
    atomic_write_json(p, obj)
    return p


def delete_meta_file(recycle_dir: Path, meta_name: str) -> None:
    try:
        meta_file_path(recycle_dir, meta_name).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def find_meta_path(recycle_dir: Path, rel: str, delete_data: dict | None = None,
                   *, want_type: str | None = None) -> Path | None:
    """按 rel 找到新命名的 meta 文件；找不到返回 None（调用方回退旧哈希规则）。

    先查 delete.json 里的显式 meta_rel，再扫 .meta 检查 originalRel / files[].originalRel。
    """
    recycle_dir = Path(recycle_dir)
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    if not rel:
        return None
    if isinstance(delete_data, dict):
        entries = list(delete_data.get("items") or []) + list(delete_data.get("deleted_dirs") or [])
        for e in entries:
            if isinstance(e, dict) and str(e.get("rel") or "") == rel and e.get("meta_rel"):
                p = recycle_dir / ".meta" / str(e["meta_rel"]).replace("\\", "/").lstrip("/")
                if p.is_file():
                    return p
    metadir = recycle_dir / ".meta"
    if metadir.is_dir():
        for p in metadir.glob("*.json"):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(obj, dict) or not obj.get("originalRel"):
                continue
            if want_type and obj.get("type") != want_type:
                continue
            if str(obj["originalRel"]).replace("\\", "/").lstrip("/") == rel:
                return p
            if obj.get("type") == "directory":
                for f in obj.get("files") or []:
                    if isinstance(f, dict) and str(f.get("originalRel") or "").replace("\\", "/").lstrip("/") == rel:
                        return p
    return None


def empty_strings() -> dict:
    return {k: [] for k in STR_ARRAYS} | {
        "cameras": [""], "places": [""], "geoPlaces": [None],
        "albums": [""], "thumb_version": "",
    }


class IndexStore:
    """一次管理操作的内存事务：load() -> 多次修改 -> commit() / rollback()。"""

    def __init__(self, cache_dir: Path, albumdata_dir: Path | None = None):
        self.cache_dir = Path(cache_dir)
        self.albumdata_dir = Path(albumdata_dir) if albumdata_dir is not None else self.cache_dir.parent / ".albumdata"
        self.layout_path = self.cache_dir / "layout.bin"
        self.strings_path = self.cache_dir / "strings.json"
        self.exif_path = self.cache_dir / "exif.json"
        self.manifest_path = self.cache_dir / "manifest.json"
        self.buf = b""
        self.strings = empty_strings()
        self.exif = {"version": 1, "count": 0, "items": []}
        self._snapshot: tuple[bytes, bytes, bytes] = (b"", b"", b"")

    def load(self) -> "IndexStore":
        self.buf = self.layout_path.read_bytes() if self.layout_path.is_file() else b""
        str_raw = self.strings_path.read_bytes() if self.strings_path.is_file() else b"{}"
        exif_raw = self.exif_path.read_bytes() if self.exif_path.is_file() else b"{}"
        self._snapshot = (self.buf, str_raw, exif_raw)
        try:
            loaded = json.loads(str_raw.decode("utf-8"))
            self.strings = loaded if isinstance(loaded, dict) else empty_strings()
        except Exception:  # noqa: BLE001
            self.strings = empty_strings()
        try:
            loaded = json.loads(exif_raw.decode("utf-8"))
            self.exif = loaded if isinstance(loaded, dict) else {"version": 1, "count": 0, "items": []}
        except Exception:  # noqa: BLE001
            self.exif = {"version": 1, "count": 0, "items": []}
        for k in STR_ARRAYS:
            if not isinstance(self.strings.get(k), list):
                self.strings[k] = []
        if not isinstance(self.exif.get("items"), list):
            self.exif["items"] = []
        # 长度对齐到 max(已有长度, 最大 id + 1)，单调不缩，防旧引用越界
        max_id = max((r["id"] for r in records_from_buf(self.buf)), default=-1)
        n = max([len(self.strings[k]) for k in STR_ARRAYS]
                + [len(self.exif["items"]), max_id + 1])
        for k in STR_ARRAYS:
            if len(self.strings[k]) < n:
                self.strings[k].extend([""] * (n - len(self.strings[k])) if k != "durations"
                                       else [0.0] * (n - len(self.strings[k])))
        if len(self.exif["items"]) < n:
            self.exif["items"].extend([None] * (n - len(self.exif["items"])))
        return self

    def rollback(self) -> None:
        buf, str_raw, exif_raw = self._snapshot
        atomic_write(self.strings_path, str_raw)
        atomic_write(self.exif_path, exif_raw)
        atomic_write(self.layout_path, buf)
        self.buf, self.strings, self.exif = buf, {}, {}
        self.load()

    def ids(self) -> set[int]:
        return {r["id"] for r in records_from_buf(self.buf)}

    def rels(self) -> set[str]:
        return {str(self.strings["paths"][i]) for i in self.ids()
                if 0 <= i < len(self.strings["paths"]) and self.strings["paths"][i]}

    def rel_to_id(self) -> dict[str, int]:
        return {str(self.strings["paths"][i]): i for i in self.ids()
                if 0 <= i < len(self.strings["paths"]) and self.strings["paths"][i]}

    def alloc_id(self, extra_used: set[int] | None = None) -> int:
        """分配最小空槽：strings.paths[id] 为空且不在当前 layout.bin / 本次已分配集合中。"""
        used = self.ids()
        if extra_used:
            used = used | set(extra_used)
        paths = self.strings["paths"]
        i = 0
        while True:
            if i in used:
                i += 1
                continue
            if i >= len(paths) or not paths[i]:
                return i
            i += 1

    def _ensure_len(self, rid: int) -> None:
        n = rid + 1
        for k in STR_ARRAYS:
            if len(self.strings[k]) < n:
                self.strings[k].extend([""] * (n - len(self.strings[k])) if k != "durations"
                                       else [0.0] * (n - len(self.strings[k])))
        if len(self.exif["items"]) < n:
            self.exif["items"].extend([None] * (n - len(self.exif["items"])))

    def delete_ids(self, ids) -> int:
        """真删：删 40B 记录 + 置空 strings 槽位 + 置空 exif 槽位（id 立即释放）。"""
        ids = {int(i) for i in ids}
        if not ids:
            return 0
        recs = [r for r in records_from_buf(self.buf) if r["id"] not in ids]
        self.buf = b"".join(pack_record(r) for r in recs)
        for i in ids:
            if i < 0:
                continue
            self._ensure_len(i)
            self.strings["names"][i] = ""
            self.strings["paths"][i] = ""
            self.strings["thumbs"][i] = ""
            self.strings["durations"][i] = 0.0
            self.strings["liveVideos"][i] = ""
            self.exif["items"][i] = None
        self.exif["count"] = sum(1 for x in self.exif["items"] if x)
        return len(recs)

    def insert_records(self, records: list[dict]) -> None:
        """插入记录（重分配 id 后的完整字段），按时间倒序写回 layout.bin。"""
        if not records:
            return
        recs = [r for r in records_from_buf(self.buf) if r["id"] not in {x["id"] for x in records}]
        for r in records:
            i = int(r["id"])
            self._ensure_len(i)
            self.strings["names"][i] = str(r.get("name") or "")
            self.strings["paths"][i] = str(r.get("rel") or "")
            self.strings["thumbs"][i] = str(r.get("thumb") or "")
            self.strings["durations"][i] = float(r.get("duration") or 0)
            self.strings["liveVideos"][i] = str(r.get("liveVideo") or "")
            self.exif["items"][i] = r.get("exif") or None
            rec = {k: r.get(k) for k in
                   ("id", "ts", "tw", "th", "albumId", "placeId", "camId",
                    "thumbId", "size", "flags")}
            rec["gps"] = r.get("gps") or (r.get("lat") or 0.0, r.get("lon") or 0.0)
            rec.setdefault("thumbId", i)
            recs.append(rec)
        recs = sort_records(recs)
        self.buf = b"".join(pack_record(r) for r in recs)
        self.exif["count"] = sum(1 for x in self.exif["items"] if x)

    def patch_rels(self, id_to_paths: dict[int, tuple[str, str, str]]) -> None:
        """移动改名时同步 strings 三字段（paths / thumbs / liveVideos），不写 layout.bin。"""
        for i, (rel, thumb, live) in id_to_paths.items():
            self._ensure_len(int(i))
            self.strings["paths"][int(i)] = rel
            self.strings["thumbs"][int(i)] = thumb
            self.strings["liveVideos"][int(i)] = live

    def self_check(self) -> None:
        seen = set()
        paths = self.strings["paths"]
        thumbs = self.strings["thumbs"]
        if len(self.exif["items"]) < len(paths):
            raise IndexConsistencyError("exif.items 长度小于 strings.paths")
        for r in records_from_buf(self.buf):
            i = r["id"]
            if i in seen:
                raise IndexConsistencyError(f"layout.bin 中 id 重复：{i}")
            seen.add(i)
            if i >= len(paths) or not paths[i]:
                raise IndexConsistencyError(f"id={i} 在 strings.paths 中无对应 rel")
            tid = r["thumbId"]
            if tid >= len(thumbs) or not thumbs[tid]:
                raise IndexConsistencyError(f"id={i} 的 thumbId={tid} 无对应缩略图路径")

    def commit(self, update_manifest: bool = True) -> int:
        """按 strings -> exif -> layout.bin 顺序落盘，最后一步作提交点；失败回滚。"""
        self.self_check()
        str_data = json.dumps(self.strings, ensure_ascii=False,
                              separators=(",", ":"), allow_nan=False).encode("utf-8")
        exif_data = json.dumps(self.exif, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
        try:
            atomic_write(self.strings_path, str_data)
            atomic_write(self.exif_path, exif_data)
            atomic_write(self.layout_path, self.buf)
        except OSError:
            self.rollback()
            raise
        checksum = checksum_of(self.buf)
        if update_manifest:
            try:
                manifest = {}
                if self.manifest_path.is_file():
                    manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                    if not isinstance(manifest, dict):
                        manifest = {}
                manifest.update({
                    "records": len(self.buf) // REC,
                    "layout_bin_bytes": len(self.buf),
                    "checksum": checksum,
                    "strings_crc32": zlib.crc32(str_data) & 0xFFFFFFFF,
                    "exif_crc32": zlib.crc32(exif_data) & 0xFFFFFFFF,
                    "layout_crc32": checksum,
                    "index_updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
                atomic_write_json(self.manifest_path, manifest, indent=1)
            except Exception:  # noqa: BLE001
                pass
        return checksum
