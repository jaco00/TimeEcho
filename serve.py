#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
serve.py — 静态相册 HTTP 服务

- 站点静态文件（site/）走根路径 /
- 数据文件（.albumdata/）映射到 /data/
- 缩略图（.cache/thumbnail/）映射到 /thumb/
- 原图映射到 /photos/<相对路径>，支持 Range（视频拖动）

用法：python serve.py [--port 50001]
"""
from __future__ import annotations

import csv
import io
import os
import re
import sys
import json
import time
import hmac
import base64
import signal
import hashlib
import shutil
import zipfile
import tempfile
import mimetypes
import argparse
import platform
import subprocess
import threading
import urllib.parse
from contextlib import contextmanager
from collections import OrderedDict
from index_lock import IndexLock, IndexLockBusy
import index_store as ix
from datetime import datetime, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")

import path_config as pc

# 管理端常量
ADMIN_FILE = pc.ADMIN_FILE
DELETE_FILE = "delete.json"
COVER_FILE = "cover.json"
FAVORITES_FILE = "favorites.txt"  # 位于 .albumdata，生成器据此写 layout.json 的 favorite
PRIVATE_FILE = "private.txt"  # 位于 .albumdata，隐藏照片 rel 清单；不改原图位置与索引
MOVES_FILE = "moves.json"  # 位于 .albumdata，记录网页把照片移入新相册后的 rel 映射
ALBUM_CREATED_FILE = "album-created.json"  # 位于 .albumdata，相册名 -> 创建时间（新建相册排最前）
RECYCLE_DIR = "recyclebin"  # 位于 .albumdata/recyclebin
ADMIN_COOKIE = "pa_admin"
SESSION_HOURS = 12
MAX_BATCH = 500
MAX_ZIP_BYTES = 4 * 1024 * 1024 * 1024
_WIN_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                       *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

_ADMIN_LOCK = threading.Lock()      # 保护 delete.json 的读-改-写
_PRIVATE_LOCK = threading.Lock()    # 保护 private.txt 的读-改-写
_FAV_LOCK = threading.Lock()        # 保护 favorites.txt 的读-改-写
_LOGIN_FAILS: dict[str, tuple[int, float]] = {}
_LOGIN_LOCK = threading.Lock()


def canonical_rel(rel: str, moves: dict) -> str:
    """沿 moves 链逐跳解析历史 rel -> 当前 rel（带环与跳数保护）。"""
    cur = str(rel or "").replace("\\", "/").lstrip("/")
    for _ in range(12):
        nxt = moves.get(cur)
        if not nxt or nxt == cur:
            return cur
        nxt = str(nxt).replace("\\", "/").lstrip("/")
        if nxt == cur or nxt in (None, ""):
            return cur
        cur = nxt
    return cur


def _token_sig(admin: dict, exp_s: str) -> str:
    key = bytes.fromhex(str(admin.get("hash", "")))
    return hmac.new(key, exp_s.encode("ascii"), hashlib.sha256).hexdigest()[:32]


def _verify_token(admin: dict, exp_s: str, sig: str) -> bool:
    try:
        return hmac.compare_digest(_token_sig(admin, exp_s), sig)
    except Exception:  # noqa: BLE001
        return False

# 照片信息按需解析：只在用户点 Info 时读一张原图，结果按 id + mtime + size 缓存。
# 不重跑 6 万张照片的生成器，也不改动 layout.bin。
_INFO_CACHE: OrderedDict[str, dict] = OrderedDict()
_INFO_CACHE_LOCK = threading.Lock()
_INFO_CACHE_PATH: Path | None = None
_INFO_CACHE_LIMIT = 3000

# ---------- 磁盘占用（首页双色进度条） ----------
# shutil.disk_usage 是 Python 标准库，Windows / Linux / macOS 都返回所在分区的
# total / used / free；相册目录本身的大小要 walk 累加，十几万文件需 2 秒左右，
# 所以和磁盘数据一起缓存 TTL，避免每次刷新页面都重扫一遍盘。
_STORAGE_CACHE: dict = {}
_STORAGE_LOCK = threading.Lock()
_STORAGE_TTL = 300.0

# ---------- 标签页（AI 分类结果） ----------
# 结果清单是 .albumdata/ai-classify/lists/<tag>.list，每行一个 rel。
# 数量统计走内存缓存：签名 = 每个 .list 的 (mtime_ns, size)，文件一变自动失效。
# 分类脚本每写一条就 flush，签名随之变化，页面刷新即可看到最新数量。
_TAGS_CACHE: dict = {"sig": None, "payload": None}
_TAGS_LOCK = threading.Lock()
_TAG_ID_RE = re.compile(r"^[a-z0-9_-]{1,64}$")

# ---------- 相册生成工具（serve.py 启动独立 gen_album.py） ----------
# 只有 serve.py 监听 HTTP；生成器是独立进程，进度通过 .cache/tools/ 文件交接。
_TOOLS_LOCK = threading.Lock()
_BACKUP_MANAGERS: dict = {}
_BACKUP_MANAGER_LOCK = threading.Lock()
_TOOLS_JOB: dict = {
    "proc": None, "handler": None, "status_path": None, "events_path": None,
    "log_path": None, "source": None, "finalized": False,
}
# 批量压缩转码工具：独立作业槽（可与生成工具并存），进度由脚本自己写 JSON/JSONL。
_TRANS_JOB: dict = {
    "proc": None, "status_path": None, "events_path": None, "log_path": None,
    "source": None, "dst": None, "finalized": False, "cmd": None,
}
# AI 图片分类工具：独立作业槽。脚本 ai_classify.py 自己写 status/progress，
# 已完成清单落在相册 .albumdata/ai-classify/done.jsonl，支持停止后续跑。
_CLASSIFY_LOCK = threading.Lock()
_CLASSIFY_JOB: dict = {
    "proc": None, "status_path": None, "events_path": None, "log_path": None,
    "source": None, "finalized": False,
}
# 运行环境安装（依赖 / 模型下载）：共用独立作业槽，二者不会同时跑。
_SETUP_LOCK = threading.Lock()
_SETUP_JOB: dict = {
    "proc": None, "kind": None, "status_path": None,
    "events_path": None, "log_path": None, "finalized": False,
}
# 网页上传：独立作业槽，由 upload_worker.py 顺序执行
# 转码 → 缩略图 → 生成tag → 写入索引，成功后自动清理暂存。
_UPLOAD_LOCK = threading.Lock()
_UPLOAD_JOB: dict = {
    "proc": None, "status_path": None, "batch": None,
    "finalized": False, "started": None,
}
_UPLOAD_BATCH_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_UPLOAD_IMG_EXT = re.compile(
    r"\.(?:jpe?g|jpe|jfif|png|heic|heif|hif|webp|avif|bmp|tiff?|jxl|jp2|j2k|jpx|jpc|jpm|jpt|"
    r"dng|cr2|cr3|nef|arw|orf|rw2|raf)$", re.I)
_UPLOAD_VID_EXT = re.compile(r"\.(?:mp4|mov|m4v|webm|wmv|avi|mkv)$", re.I)
_UPLOAD_EXT = re.compile(
    r"\.(?:jpe?g|jpe|jfif|png|heic|heif|hif|webp|avif|bmp|tiff?|jxl|jp2|j2k|jpx|jpc|jpm|jpt|"
    r"dng|cr2|cr3|nef|arw|orf|rw2|raf|mp4|mov|m4v|webm|wmv|avi|mkv)$", re.I)
_UPLOAD_MAX_FILE = 4 * 1024 * 1024 * 1024    # 单文件 4GB（大视频）
_UPLOAD_MAX_BATCH = 8 * 1024 * 1024 * 1024   # 单批次 8GB
_DETECTED_ENCODER: str = ""


def _cpu_half_workers() -> int:
    """批量压缩 / 上传的默认并发：检测逻辑核心数取 50%（至少 1）。"""
    return max(1, (os.cpu_count() or 2) // 2)


def _video_encoder_detected() -> str:
    """实测当前机器可用的最快硬件编码器（Intel 核显用 QSV，无独显也快于 CPU）。"""
    global _DETECTED_ENCODER
    if _DETECTED_ENCODER:
        return _DETECTED_ENCODER
    try:
        import media_transcode as mt
        here = Path(__file__).resolve().parent
        ffmpeg = here / "bin" / "ffmpeg.exe"
        _DETECTED_ENCODER = mt.detect_encoder(str(ffmpeg) if ffmpeg.is_file() else "")
    except Exception:  # noqa: BLE001
        _DETECTED_ENCODER = "cpu"
    return _DETECTED_ENCODER


def _dir_size_bytes(root: Path) -> int:
    """累加目录内普通文件的 apparent size；不跟随符号链接，单个文件出错就跳过。"""
    total = 0
    try:
        for base, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(base, d))]
            for name in files:
                fp = os.path.join(base, name)
                try:
                    if not os.path.islink(fp):
                        total += os.path.getsize(fp)
                except OSError:
                    pass
    except OSError:
        pass
    return total


def storage_snapshot(photos: Path) -> dict:
    """返回 {total,used,free,album,other} 字节数；other = 磁盘已用 - 相册占用。"""
    now = time.time()
    with _STORAGE_LOCK:
        hit = _STORAGE_CACHE.get("data")
        if hit and hit["root"] == str(photos) and now - hit["ts"] < _STORAGE_TTL:
            return hit["data"]
    try:
        du = shutil.disk_usage(str(photos))
    except OSError:
        return {}
    album = _dir_size_bytes(photos)
    used = int(du.used)
    snapshot = {
        "total": int(du.total),
        "used": used,
        "free": int(du.free),
        "album": album,
        # 盘上其他文件 = 已用 - 相册；clamp 到 0，防止统计口径差异出现负数
        "other": max(0, used - album),
        "scope": str(photos),
    }
    with _STORAGE_LOCK:
        _STORAGE_CACHE["data"] = {"ts": now, "root": str(photos), "data": snapshot}
    return snapshot


# 详细 EXIF 读取统一走 exif_read.py：生成期在电脑上写进静态 exif.json，
# 前端 Info 面板直接读该表。这里的 /api/info 只是老前端缺表时的兜底。
# 路由器上只需要静态文件服务，可以不带 exif_read.py，因此这里改成可选导入：
# 模块缺失时服务照常启动，只有真正调用 /api/info 才给出明确提示。
try:  # noqa: E402
    from exif_read import read_detail as _build_info_read
except Exception:  # noqa: BLE001
    _build_info_read = None


def _load_info_cache(path: Path) -> None:
    global _INFO_CACHE, _INFO_CACHE_PATH
    if _INFO_CACHE_PATH == path and _INFO_CACHE:
        return
    _INFO_CACHE_PATH = path
    _INFO_CACHE = OrderedDict()
    try:
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, dict):
                        _INFO_CACHE[str(k)] = v
    except Exception:  # noqa: BLE001 - 缓存是加速用的，坏了就重新解析
        _INFO_CACHE = OrderedDict()


def _save_info_cache() -> None:
    if not _INFO_CACHE_PATH:
        return
    try:
        _INFO_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _INFO_CACHE_PATH.with_suffix(_INFO_CACHE_PATH.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_INFO_CACHE, fh, ensure_ascii=False)
        os.replace(tmp, _INFO_CACHE_PATH)
    except Exception:  # noqa: BLE001
        pass


def _build_info(path: Path, rel: str, size: int) -> dict:
    """兜底：现场读单张原图。正常前端直接读静态 exif.json，不会走到这里。"""
    if _build_info_read is None:
        return {
            "ok": False,
            "error": "本机未安装 exif_read.py；正常前端应读取静态 /data/exif.json，"
                     "无需此接口。若确实需要现场解析，请把 exif_read.py 放到 serve.py 同目录。",
        }
    return _build_info_read(path, rel, size)


def _load_admin(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("hash") and raw.get("salt"):
            return raw
    except Exception:  # noqa: BLE001
        pass
    return None


def _check_password(admin: dict, password: str) -> bool:
    try:
        salt = bytes.fromhex(admin["salt"])
        want = bytes.fromhex(admin["hash"])
        iterations = int(admin.get("iterations", 200_000))
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(got, want)
    except Exception:  # noqa: BLE001
        return False


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _atomic_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _remember_raw_source(source: Path) -> None:
    """执行照片压缩或备份校验后，把所选 RAW 源目录写进 config.json 的 raw_source_dir。

    配置最初为空，之后保持上一次操作的目录；与 timeecho.env 的 ALBUM_DIR（相册目录）分工持久化。
    写配置失败不应影响正在启动的任务。
    """
    cfg_path = Path(__file__).resolve().parent / pc.CONFIG_FILE
    try:
        cfg = pc.load_config(cfg_path)
        val = str(source)
        if cfg.get("raw_source_dir") == val:
            return
        cfg["raw_source_dir"] = val
        pc.write_config(cfg_path, cfg)
    except Exception:  # noqa: BLE001
        pass


def _configured_raw_source() -> str:
    """读取 config.json 中已记录的 RAW 源目录。"""
    cfg_path = Path(__file__).resolve().parent / pc.CONFIG_FILE
    return str(pc.load_config(cfg_path).get("raw_source_dir") or "").strip()


_PHOTO_LIST_DATED_RE = re.compile(r"^photo_list_(\d{8})_(\d{6})\.json$")
_PHOTO_LIST_CACHE: dict = {"key": None, "value": None}


def _rel_base(rel: str) -> tuple[str, str]:
    """取相对路径的目录与主体名（忽略扩展名与编码尾巴），用于判断目标路径是否不同。"""
    s = str(rel or "").strip().replace("\\", "/").lstrip("/").casefold()
    p = Path(s)
    stem = p.stem
    for tail in (".venc", ".h265", ".h264"):
        if stem.endswith(tail):
            stem = stem[:-len(tail)]
            break
    return (p.parent.as_posix(), stem)


def _pick_photo_list(albumdata: Path, refresh: bool = False) -> dict | None:
    """从 .albumdata 选备份的文件列表，供批量压缩按列表处理。

    优先级：photo_list.json（无日期）最高；其余按文件名中的 YYYYMMDD_HHMMSS 取最新，
    再以修改时间兜底。返回 None 表示没有可用列表（缺失/损坏/空列表会顺延下一个）。
    用户手动放入/替换列表后可用 refresh=True 跳过缓存，立即读到最新内容。
    """
    if refresh:
        _PHOTO_LIST_CACHE["key"] = None
        _PHOTO_LIST_CACHE["value"] = None
    if not albumdata.is_dir():
        return None
    candidates: list[tuple[int, float, float, Path]] = []
    plain = albumdata / "photo_list.json"
    if plain.is_file():
        st = plain.stat()
        candidates.append((2, st.st_mtime, st.st_mtime, plain))
    for p in albumdata.glob("photo_list_*.json"):
        st = p.stat()
        m = _PHOTO_LIST_DATED_RE.match(p.name)
        ts = 0.0
        if m:
            try:
                ts = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp()
            except ValueError:
                ts = 0.0
        candidates.append((1, ts, st.st_mtime, p))
    if not candidates:
        return None
    candidates.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    cache_key = [(p.name, mt, ts) for _, ts, mt, p in candidates]
    if _PHOTO_LIST_CACHE["key"] == cache_key:
        return _PHOTO_LIST_CACHE["value"]
    for _, _, _, p in candidates:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        pairs = []
        for it in items:
            if isinstance(it, dict):
                sr = str(it.get("source_rel") or "").strip()
                ar = str(it.get("album_rel") or "").strip()
            elif isinstance(it, str):
                sr, ar = it.strip(), ""
            else:
                continue
            if sr:
                pairs.append({
                    "source_rel": sr.replace("\\", "/").lstrip("/"),
                    "album_rel": ar.replace("\\", "/").lstrip("/"),
                })
        if pairs:
            mapped = sum(1 for it in pairs
                         if it["album_rel"] and _rel_base(it["album_rel"]) != _rel_base(it["source_rel"]))
            val = {
                "name": p.name,
                "count": len(pairs),
                "mapped": mapped,
                "generatedAt": str(data.get("generated_at") or ""),
                "srcRoot": str(data.get("src_root") or ""),
                "items": pairs,
            }
            _PHOTO_LIST_CACHE["key"] = cache_key
            _PHOTO_LIST_CACHE["value"] = val
            return val
    _PHOTO_LIST_CACHE["key"] = cache_key
    _PHOTO_LIST_CACHE["value"] = None
    return None


def _tool_paths(source: Path) -> tuple[Path, Path, Path]:
    """导入任务的运行时状态放在所选相册目录的 .cache/tools/ 下。"""
    tools = source / ".cache" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    return (tools / "import-status.json",
            tools / "import-progress.jsonl",
            tools / "import.log")


def _transcode_paths(target: Path) -> tuple[Path, Path, Path]:
    """转码记录放目标输出目录下的 .transcode-history/，与相册/生成工具解耦。

    目标目录由管理员在页面选，转码产物写哪里、记录就写哪里；每个目录只保留
    最后一次任务的记录（状态文件覆盖式、JSONL 每次清空），天然无需淘汰。
    """
    history = target / ".transcode-history"
    history.mkdir(parents=True, exist_ok=True)
    return (history / "transcode-status.json",
            history / "transcode-progress.jsonl",
            history / "transcode.log")


def _classify_python(here: Path) -> tuple[str, bool]:
    """分类脚本用的解释器：优先程序目录同级的 ImageClassifier venv（有 onnxruntime），否则系统 python。

    返回 (解释器路径, 是否具备依赖)。依赖检查只探测 import，不启动模型。
    """
    venv = here.parent / "ImageClassifier" / ".venv" / "Scripts" / "python.exe"
    exe = str(venv) if venv.is_file() else sys.executable
    ready = False
    try:
        import subprocess as _sp
        probe = _sp.run([exe, "-c", "import numpy,onnxruntime,PIL,tokenizers"],
                        stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, timeout=20, check=False)
        ready = (probe.returncode == 0)
    except Exception:  # noqa: BLE001
        ready = False
    return exe, ready


def _classify_paths(source: Path) -> tuple[Path, Path, Path]:
    """分类任务的运行时状态放 .cache/tools/；结果清单放 .albumdata/ai-classify/。"""
    tools = source / ".cache" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    return (tools / "classify-status.json",
            tools / "classify-progress.jsonl",
            tools / "classify.log")


def _setup_paths(here: Path, kind: str) -> tuple[Path, Path, Path]:
    """运行环境安装状态放项目 .cache/tools/，不污染相册。kind: deps | model。"""
    tools = here / ".cache" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    base = "deps" if kind == "deps" else "model"
    return (tools / f"{base}-status.json",
            tools / f"{base}-progress.jsonl",
            tools / f"{base}.log")


def _model_ready(here: Path) -> bool:
    """模型是否就绪：meta.json 与三个文件齐全。"""
    d = here / "models" / "siglip2-b16"
    return all((d / n).is_file() for n in
               ("meta.json", "image_encoder.onnx", "text_encoder.onnx", "tokenizer.json"))


def _read_json(path: Path | None, default: dict) -> dict:
    if not path or not path.is_file():
        return dict(default)
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else dict(default)
    except Exception:  # noqa: BLE001
        return dict(default)


def _tail_lines(path: Path | None, limit: int = 200) -> list[dict]:
    if not path or not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:  # noqa: BLE001
            pass
    return out


def _tail_events(path: Path | None, limit: int = 200, types: set[str] | None = None) -> list[dict]:
    """按事件类型从 JSONL 尾部取事件，避免 note 把文件明细挤掉。"""
    if not path or not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for line in reversed(lines):
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(obj, dict):
            continue
        if types and obj.get("type") not in types:
            continue
        out.append(obj)
        if len(out) >= limit:
            break
    out.reverse()
    return out


def _reload_album_paths() -> None:
    """生成完切换相册目录后，让运行中的服务按 timeecho.env 热加载新路径，无需重启。"""
    global _INFO_CACHE_PATH
    here = Path(__file__).resolve().parent
    paths = pc.AlbumPaths.from_config(here / pc.CONFIG_FILE)

    H = _TOOLS_JOB.get("handler")
    if H is not None:
        H.site, H.data, H.cache, H.thumb, H.photos = (
            paths.site, paths.data, paths.cache, paths.thumb, paths.album_dir)
        H.admin_path = paths.data_file(ADMIN_FILE)
        H.delete_path = paths.data_file(DELETE_FILE)
        H.cover_path = paths.data_file(COVER_FILE)
        H.favorites_path = paths.data_file(FAVORITES_FILE)
        H.private_path = paths.data_file(PRIVATE_FILE)
        H.moves_path = paths.data_file(MOVES_FILE)
        H.created_path = paths.data_file(ALBUM_CREATED_FILE)
        H.recycle_path = paths.recycle
        H.backup_dir = paths.backup_dir
        H.info_cache_path = paths.cache_file("info_cache.json")
    with _STORAGE_LOCK:
        _STORAGE_CACHE.clear()
    with _INFO_CACHE_LOCK:
        _INFO_CACHE.clear()
        _INFO_CACHE_PATH = None


class PathTraversal(Exception):
    """URL 试图越出静态根目录（.. / 盘符 / UNC / 绝对路径）。"""


def safe_child(root: Path, rel: str) -> Path:
    """把 URL 相对路径安全拼到 root 下；越界一律拒绝，避免任意读盘。"""
    if "\x00" in rel:
        raise PathTraversal()
    norm = rel.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        raise PathTraversal()
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise PathTraversal()
    base = root.resolve()
    target = base.joinpath(*parts).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PathTraversal() from None
    return target


class AlbumHandler(SimpleHTTPRequestHandler):
    site: Path
    data: Path      # .albumdata：持久化数据（delete/cover/admin/favorites）
    cache: Path     # .cache：全部可重建的派生数据
    thumb: Path     # .cache/thumbnail
    photos: Path
    photos_prefix: str
    config_path: Path
    info_cache_path: Path
    admin_path: Path
    delete_path: Path
    cover_path: Path
    favorites_path: Path
    private_path: Path
    moves_path: Path
    created_path: Path
    recycle_path: Path

    def log_message(self, fmt, *args):
        # 静默静态资源刷屏，只保留错误
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    def copyfile(self, source, outputfile):
        # 浏览器在文件流式传输中途断开（滚动取消图片、刷新、关标签页）是正常现象，
        # 不要打印 ConnectionResetError / BrokenPipeError 堆栈吓人；服务继续正常跑。
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def translate_path(self, path: str) -> str:
        path = urllib.parse.unquote(path.split("?", 1)[0].split("#", 1)[0])
        prefix = self.photos_prefix.rstrip("/")
        if path == prefix or path.startswith(prefix + "/"):
            rel = path[len(prefix):].lstrip("/")
            return str(safe_child(self.photos, rel))
        if path.startswith("/data/"):
            rel = path[len("/data/"):]
            if not rel:
                raise PathTraversal()
            # /data/ 一拆二：先查持久化目录（delete/cover/admin），
            # 没有再回退到 .cache（layout/strings/exif/albums 等派生数据）。
            # 前端 URL 保持 /data/xxx 不变，物理位置对前端透明。
            persistent = safe_child(self.data, rel)
            if persistent.exists():
                return str(persistent)
            return str(safe_child(self.cache, rel))
        if path.startswith("/thumb/"):
            rel = path[len("/thumb/"):]
            if not rel:
                raise PathTraversal()
            return str(safe_child(self.thumb, rel))
        return str(safe_child(self.site, path.lstrip("/")))

    def guess_type(self, path):
        if path.lower().endswith(".avif"):
            return "image/avif"
        if path.lower().endswith(".webp"):
            return "image/webp"
        return super().guess_type(path)

    def ui_payload(self) -> bytes:
        """前端 UI 参数直接来自 config.json，每次请求都重读，改配置刷新页面即生效。"""
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cfg = {}
        wall = cfg.get("wall") or {}
        raw = wall.get("zoom_levels", [100, 80, 60])
        levels = []
        if isinstance(raw, list):
            for v in raw:
                try:
                    n = int(v)
                except (TypeError, ValueError):
                    continue
                if 10 <= n <= 200 and n not in levels:
                    levels.append(n)
        if not levels:
            levels = [100, 80, 60]
        levels = levels[:8]
        try:
            default = int(wall.get("default_zoom", 100))
        except (TypeError, ValueError):
            default = levels[0]
        if default not in levels:
            default = levels[0]
        try:
            target_h = int((cfg.get("thumb") or {}).get("target_row_height", 300))
        except (TypeError, ValueError):
            target_h = 300
        return json.dumps({
            "zoom_levels": levels,
            "default_zoom": default,
            "target_row_height": max(80, target_h),
        }, ensure_ascii=False).encode("utf-8")

    def storage_payload(self) -> bytes:
        """磁盘 + 相册占用快照；扫描慢，结果在 storage_snapshot 里缓存。"""
        snap = storage_snapshot(self.photos)
        if not snap:
            return json.dumps({"ok": False, "error": "无法读取磁盘容量"}, ensure_ascii=False).encode("utf-8")
        return json.dumps({"ok": True, **snap}, ensure_ascii=False).encode("utf-8")

    def _tag_lists_dir(self) -> Path:
        return self.data / "ai-classify" / "lists"

    def _tag_names(self) -> dict[str, str]:
        """标签显示名来自项目 tags.json（id -> name）；读不到就回退用 id。"""
        try:
            cfg = json.loads((Path(__file__).resolve().parent / "tags.json").read_text(encoding="utf-8"))
            return {str(t["id"]): str(t.get("name") or t["id"])
                    for t in (cfg.get("tags") or []) if t.get("id")}
        except Exception:  # noqa: BLE001
            return {}

    def _tag_valid_rels(self) -> set[str]:
        """当前索引在用 rel + 回收站休眠 rel；历史 rel 先沿 moves 链解析。"""
        moves = self._read_moves().get("moves", {})
        valid: set[str] = set()
        try:
            store = ix.IndexStore(self.cache, self.data).load()
            valid = store.rels()
        except Exception:  # noqa: BLE001
            pass
        try:
            data = self._read_delete()
            for d in data.get("items", []):
                if isinstance(d, dict) and d.get("rel"):
                    valid.add(canonical_rel(str(d["rel"]), moves))
            for entry in data.get("deleted_dirs", []):
                if isinstance(entry, dict):
                    for r in entry.get("rels") or []:
                        valid.add(canonical_rel(str(r), moves))
        except Exception:  # noqa: BLE001
            pass
        return valid

    def tags_payload(self) -> bytes:
        """只返回有照片的标签：id / name / count（按 canonical rel 与当前索引/回收站求交）。"""
        d = self._tag_lists_dir()
        sig: tuple = ()
        if d.is_dir():
            try:
                sig = tuple(sorted((p.stem, p.stat().st_mtime_ns, p.stat().st_size)
                                   for p in d.glob("*.list") if p.is_file()))
            except OSError:
                sig = ()
        for extra in (self.cache / "layout.bin", self.moves_path, self.delete_path, self.private_path):
            try:
                st = extra.stat()
                sig += ((extra.name, st.st_mtime_ns, st.st_size),)
            except OSError:
                sig += ((extra.name, 0, 0),)
        with _TAGS_LOCK:
            if sig == _TAGS_CACHE.get("sig") and _TAGS_CACHE.get("payload") is not None:
                return _TAGS_CACHE["payload"]
        names = self._tag_names()
        moves = self._read_moves().get("moves", {})
        # 隐藏照片不管什么权限都不进标签卡计数（标签墙也按同一规则过滤）
        with _PRIVATE_LOCK:
            priv = set(self._private_read(moves))
        valid = self._tag_valid_rels() - priv
        items = []
        if d.is_dir():
            for p in sorted(d.glob("*.list")):
                if not p.is_file() or not _TAG_ID_RE.fullmatch(p.stem):
                    continue
                try:
                    with p.open("r", encoding="utf-8", errors="replace") as fh:
                        seen = {canonical_rel(line.strip().replace("\\", "/"), moves)
                                for line in fh if line.strip()}
                    n = len(seen & valid)
                except OSError:
                    continue
                if n <= 0:
                    continue
                items.append({"id": p.stem, "name": names.get(p.stem, p.stem), "count": n})
        payload = json.dumps({"ok": True, "tags": items}, ensure_ascii=False).encode("utf-8")
        with _TAGS_LOCK:
            _TAGS_CACHE.update(sig=sig, payload=payload)
        return payload

    def tag_list_payload(self, query: str) -> bytes:
        """返回单个标签的 rel 数组；id 用白名单正则校验，杜绝路径穿越。"""
        qs = urllib.parse.parse_qs(query)
        tid = (qs.get("id") or [""])[0]
        if not _TAG_ID_RE.fullmatch(tid):
            return json.dumps({"ok": False, "error": "无效标签"}, ensure_ascii=False).encode("utf-8")
        p = self._tag_lists_dir() / (tid + ".list")
        if not p.is_file():
            return json.dumps({"ok": True, "id": tid, "rels": []}, ensure_ascii=False).encode("utf-8")
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                rels = [line.strip().replace("\\", "/") for line in fh if line.strip()]
        except OSError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
        moves = self._read_moves().get("moves", {})
        with _PRIVATE_LOCK:
            priv = set(self._private_read(moves))
        rels = [r for r in rels if canonical_rel(r, moves) not in priv]
        return json.dumps({"ok": True, "id": tid, "rels": rels}, ensure_ascii=False).encode("utf-8")

    def info_payload(self, query: str) -> tuple[int, bytes]:
        """按需返回单张照片的 EXIF/文件信息，失败只影响当前这一张。"""
        global _INFO_CACHE, _INFO_CACHE_PATH
        qs = urllib.parse.parse_qs(query)
        try:
            idx = int(qs.get("id", [""])[0])
        except (TypeError, ValueError, IndexError):
            idx = -1
        try:
            ts = int(qs.get("ts", [""])[0])
        except (TypeError, ValueError, IndexError):
            ts = 0

        def done(code: int, obj: dict) -> tuple[int, bytes]:
            return code, json.dumps(obj, ensure_ascii=False).encode("utf-8")

        if idx < 0:
            return done(400, {"ok": False, "error": "缺少有效的 id"})
        try:
            strings = json.loads((self.cache / "strings.json").read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return done(500, {"ok": False, "error": f"读取 strings.json 失败：{exc}"})
        paths = strings.get("paths") or []
        names = strings.get("names") or []
        if idx >= len(paths):
            return done(404, {"ok": False, "error": "照片 id 不存在"})
        rel = str(paths[idx] or "")
        if not rel:
            return done(404, {"ok": False, "error": "照片路径为空"})

        root = self.photos.resolve()
        try:
            candidate = (self.photos / rel).resolve()
        except OSError:
            candidate = root
        if candidate != root and root not in candidate.parents:
            return done(403, {"ok": False, "error": "路径不在源目录内"})
        if not candidate.is_file():
            return done(404, {"ok": False, "error": "原图文件不存在"})

        stat = candidate.stat()
        key = f"{rel}|{stat.st_mtime_ns}|{stat.st_size}|{ts}"
        with _INFO_CACHE_LOCK:
            _load_info_cache(self.info_cache_path)
            cached = _INFO_CACHE.get(key)
            if cached:
                _INFO_CACHE.move_to_end(key)
                return done(200, cached)

        info = _build_info(candidate, rel, stat.st_size)
        # 路由器上不带 exif_read.py：直接返回提示，不写缓存、不在服务端解析原图。
        # 「生成信息」全部在电脑上完成，路由器只做静态展示。
        if info.get("ok") is False:
            return done(200, info)
        info["id"] = idx
        info["taken_source"] = "exif" if info.get("taken") else ""
        if ts and not info.get("taken"):
            try:
                info["taken"] = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
                info["taken_source"] = "file_mtime"
            except (ValueError, OSError, OverflowError):
                pass
        if idx < len(names) and names[idx]:
            info["name"] = str(names[idx])
        with _INFO_CACHE_LOCK:
            _INFO_CACHE[key] = info
            _INFO_CACHE.move_to_end(key)
            while len(_INFO_CACHE) > _INFO_CACHE_LIMIT:
                _INFO_CACHE.popitem(last=False)
            _save_info_cache()
        return done(200, info)

    # ---------------------------------------------------------------- 管理端
    def _admin(self) -> dict | None:
        return _load_admin(self.admin_path)

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return {}
        if length <= 0 or length > 8 * 1024 * 1024:
            return {}
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _admin_enabled(self) -> bool:
        return self.admin_path.is_file()

    def _read_delete(self) -> dict:
        try:
            raw = json.loads(self.delete_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                if not isinstance(raw.get("purged"), list):
                    raw["purged"] = []
                if not isinstance(raw.get("deleted_dirs"), list):
                    raw["deleted_dirs"] = []
                return raw
        except Exception:  # noqa: BLE001
            pass
        return {"version": 1, "items": [], "purged": [], "deleted_dirs": []}

    def _write_delete(self, obj: dict) -> None:
        """原子写 delete.json；Windows 下轮询偶发占用，重试避免中断删除任务。"""
        payload = json.dumps(obj, ensure_ascii=False, indent=2)
        for i in range(40):
            tmp = self.delete_path.with_name(
                f"{self.delete_path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.delete_path)
                return
            except PermissionError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                time.sleep(0.05)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        raise OSError("delete.json 被占用，写入失败")

    # ---- Z 方案：索引三件套事务 + 回收站归档包 ----
    @contextmanager
    def _index_tx(self):
        """先拿进程内锁，再拿跨进程文件锁；与 gen_album.py 全程互斥。"""
        with _ADMIN_LOCK:
            with IndexLock(self.data):
                yield

    def _store(self) -> ix.IndexStore:
        return ix.IndexStore(self.cache, self.data).load()

    def _archive_meta(self, rel: str, rec: dict, store: ix.IndexStore,
                      deleted_at: str, extras: list[str], w: int, h: int,
                      thumb_rel: str, trash_rel: str | None = None,
                      *, meta_name: str | None = None, thumb_name: str | None = None,
                      extra_map: list[dict] | None = None,
                      deleted_at_ts: int | None = None,
                      relative_path: str | None = None) -> dict:
        """把照片的 40B 记录 + 字符串槽位 + EXIF + 指纹打包成自包含快照。"""
        i = int(rec["id"])
        paths = store.strings["paths"]
        names = store.strings["names"]
        thumbs = store.strings["thumbs"]
        durations = store.strings["durations"]
        lives = store.strings["liveVideos"]
        archive_src = self.recycle_path / (trash_rel or rel)
        obj = {
            "version": 2 if meta_name else 1,
            "originalRel": rel,
            "type": "file",
            "rel": rel,
            "trash_rel": trash_rel or rel,
            "trashRel": trash_rel or rel,
            "metaRel": meta_name,
            "thumb_name": thumb_name,
            "thumbRel": thumb_name or str(Path(trash_rel or rel).name + ".thumb.webp"),
            "deleted_at": deleted_at,
            "record": base64.b64encode(ix.pack_record(rec)).decode("ascii"),
            "strings": {
                "name": str(names[i]) if i < len(names) else Path(rel).name,
                "thumb": str(thumbs[i]) if i < len(thumbs) else "",
                "duration": float(durations[i]) if i < len(durations) else 0.0,
                "liveVideo": str(lives[i]) if i < len(lives) else "",
            },
            "exif": store.exif["items"][i] if i < len(store.exif["items"]) else None,
            "size": int(rec.get("size") or 0),
            "fp": ix.file_fingerprint(archive_src) if archive_src.is_file() else None,
            "extras": extras,
            "extraMap": extra_map or [],
            "thumb_rel": thumb_rel,
            "w": w, "h": h,
            "paths": [str(paths[i])] if i < len(paths) else [],
        }
        if deleted_at_ts:
            obj["deletedAt"] = int(deleted_at_ts)
        if relative_path is not None:
            obj["relativePath"] = relative_path
        return obj

    def _restore_from_meta(self, rel: str, meta: dict | None, store: ix.IndexStore,
                           allocated: set[int] | None = None) -> dict | None:
        """读归档包、分配空 id，构造可直接 insert_records 的完整记录；失败返回 None。"""
        if not isinstance(meta, dict) or not isinstance(meta.get("record"), str):
            return None
        try:
            rec = ix.unpack_record(base64.b64decode(meta["record"]))
        except Exception:  # noqa: BLE001
            return None
        new_id = store.alloc_id(allocated)
        if allocated is not None:
            allocated.add(new_id)
        rec["id"] = new_id
        rec["thumbId"] = new_id
        s = meta.get("strings") or {}
        return {
            **rec,
            "name": str(s.get("name") or Path(rel).name),
            "rel": rel,
            "thumb": str(s.get("thumb") or (rel + ".thumb.webp")),
            "duration": float(s.get("duration") or 0),
            "liveVideo": str(s.get("liveVideo") or ""),
            "exif": meta.get("exif"),
        }

    def _write_moves_v2(self, moves: dict, fps: dict | None = None) -> None:
        data = self._read_moves()
        data["version"] = 2
        data["moves"] = moves
        if fps is not None or isinstance(data.get("fps"), dict):
            data["fps"] = fps if fps is not None else {}
        self._write_moves(data)

    def _remove_dormant_rels(self, rels: set[str], moved: dict[str, str] | None = None) -> None:
        """彻底删除时清掉收藏/封面/标签中的休眠记录（按 canonicalRel 匹配）。"""
        rels = {str(r).replace("\\", "/").lstrip("/") for r in rels if r}
        if not rels:
            return
        moves = moved or self._read_moves().get("moves", {})
        def canon(r: str) -> str:
            return canonical_rel(r, moves)
        bad = {canon(r) for r in rels}

        # 收藏：不可重建，只清彻底删除的 rel
        with _FAV_LOCK:
            favs = self._favorites_read()
            kept = [r for r in favs if canon(r) not in bad]
            if kept != favs:
                self._favorites_write(kept)
        # 隐藏清单：彻底删除后不再需要保留 rel
        with _PRIVATE_LOCK:
            priv = self._private_read(moves)
            kept_priv = [r for r in priv if canon(r) not in bad]
            if kept_priv != priv:
                self._private_write(kept_priv)
        # 手动封面
        cover = self._read_cover()
        albums = cover.get("albums") or {}
        changed = False
        for name, rel in list(albums.items()):
            if canon(str(rel)) in bad:
                albums.pop(name, None)
                changed = True
        if changed:
            self._write_cover(cover)
        # 可重建标签：done.jsonl 与 21 个 .list
        tagdir = self.data / "ai-classify"
        done = tagdir / "done.jsonl"
        if done.is_file():
            try:
                lines = done.read_text(encoding="utf-8", errors="replace").splitlines()
                keep = []
                for line in lines:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                        if canon(str(obj.get("rel") or "")) in bad:
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                    keep.append(line)
                if len(keep) != len([l for l in lines if l.strip()]):
                    ix.atomic_write(done, ("\n".join(keep) + "\n").encode("utf-8"))
            except OSError:
                pass
        listdir = tagdir / "lists"
        if listdir.is_dir():
            for p in listdir.glob("*.list"):
                if not p.is_file():
                    continue
                try:
                    lines = [l for l in p.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
                    keep = [l for l in lines if canon(l.replace("\\", "/")) not in bad]
                    if len(keep) != len(lines):
                        ix.atomic_write(p, ("\n".join(dict.fromkeys(keep)) + "\n").encode("utf-8"))
                except OSError:
                    pass

    # ---- 回收站清单：以 rel 为主键，独立于 layout（重建相册后仍能显示） ----
    # 被删照片的原图在 .albumdata/recyclebin，元数据/缩略图可能已被重建清掉，
    # 所以显示所需信息全部现场从原图读取，不依赖 strings.json / layout.bin 的 id。
    def _trash_thumb_dir(self) -> Path:
        # 缩略图放回收站里（.albumdata/recyclebin/.thumbs），跟原图一起持久化。
        # 不放 .cache：重建相册会清 .cache，缩略图会丢；放回收站则永远在。
        d = self.recycle_path / ".thumbs"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _trash_thumb_path(self, rel: str) -> Path:
        # 旧回收站命名：按 rel 哈希，兼容旧条目；新条目走 _photo_thumb_path
        import hashlib
        key = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:24]
        return self._trash_thumb_dir() / (key + ".webp")

    # ---- 新回收站路径解析：显式 meta_rel / trash_rel 优先，旧条目回退哈希规则 ----
    def _recycle_sub(self, sub: str) -> Path | None:
        """把回收站内相对路径解析为安全绝对路径，防目录穿越。"""
        sub = str(sub or "").replace("\\", "/").lstrip("/")
        if not sub or ".." in sub.split("/"):
            return None
        root = self.recycle_path.resolve()
        cand = (root / sub).resolve()
        if cand != root and not str(cand).startswith(str(root) + os.sep):
            return None
        return cand

    def _trash_entry_for(self, rel: str, data: dict | None = None) -> dict | None:
        data = data if data is not None else self._read_delete()
        return next((d for d in (data.get("items") or [])
                     if isinstance(d, dict) and str(d.get("rel") or "") == rel), None)

    def _dir_entry_for(self, rel: str, data: dict | None = None) -> dict | None:
        data = data if data is not None else self._read_delete()
        return next((d for d in (data.get("deleted_dirs") or [])
                     if isinstance(d, dict) and str(d.get("rel") or "") == rel), None)

    def _photo_meta_path(self, rel: str, d: dict | None = None,
                         data: dict | None = None) -> Path | None:
        d = d if d is not None else self._trash_entry_for(rel, data)
        mr = (d or {}).get("meta_rel")
        if mr:
            return self._recycle_sub(".meta/" + str(mr).lstrip("/"))
        return None

    def _read_photo_meta(self, rel: str, d: dict | None = None,
                         data: dict | None = None) -> dict | None:
        p = self._photo_meta_path(rel, d, data)
        if p is not None and p.is_file():
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                return obj if isinstance(obj, dict) else None
            except Exception:  # noqa: BLE001
                return None
        return None

    def _delete_photo_meta(self, rel: str, d: dict | None = None,
                           data: dict | None = None) -> None:
        p = self._photo_meta_path(rel, d, data)
        if p is not None:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        else:
            ix.delete_meta(self.recycle_path, rel)

    def _photo_trash_path(self, rel: str, d: dict | None = None,
                          meta: dict | None = None) -> Path | None:
        name = (d or {}).get("trash_rel") or (meta or {}).get("trashRel") or rel
        return self._recycle_sub(name)

    def _photo_thumb_path(self, rel: str, d: dict | None = None,
                          meta: dict | None = None) -> Path | None:
        tn = (d or {}).get("thumb_name") or (meta or {}).get("thumbRel")
        if tn:
            return self._recycle_sub(".thumbs/" + str(tn).lstrip("/"))
        return self._trash_thumb_path(rel)

    def _dir_meta_path(self, entry: dict) -> Path | None:
        mr = (entry or {}).get("meta_rel")
        return self._recycle_sub(".meta/" + str(mr).lstrip("/")) if mr else None

    def _dir_thumb_root(self, entry: dict) -> Path | None:
        """目录删除后缩略图子树：.thumbs/<base>，与原目录结构一致。"""
        name = (entry or {}).get("thumb_dir") or (entry or {}).get("trash_rel")
        return self._recycle_sub(".thumbs/" + str(name).lstrip("/")) if name else None

    def _dir_cover_thumb_path(self, cover_rel: str, entry: dict) -> Path | None:
        """从目录归档条目解析封面缩略图（镜像目录结构）。"""
        root = self._dir_thumb_root(entry)
        prefix = str(entry.get("rel") or "").rstrip("/") + "/"
        cover_rel = str(cover_rel or "").replace("\\", "/").lstrip("/")
        if root is None or not cover_rel.startswith(prefix):
            return None
        sub = cover_rel[len(prefix):] + ".thumb.webp"
        cand = (root / sub).resolve()
        root_r = root.resolve()
        if not str(cand).startswith(str(root_r) + os.sep):
            return None
        return cand if cand.is_file() else None

    def _dir_cover_thumb(self, entry: dict) -> tuple[str, Path | None]:
        """解析目录归档的封面完整 rel 与实际存在的缩略图路径。

        cover_rel 在新格式里应为完整 rel（如 albums/<name>/<file>），但旧记录
        可能只存了裸文件名或指向已被清理的旧封面；依次按「记录值 → 拼目录前缀
        → 目录 meta 的真实文件 → 缩略图目录首个文件」回退，保证垃圾桶有封面。
        """
        rel = str(entry.get("rel") or "").rstrip("/")
        cover = str(entry.get("cover_rel") or "").replace("\\", "/").lstrip("/")
        candidates = [cover]
        if cover and rel and not cover.startswith(rel + "/"):
            candidates.append(rel + "/" + cover)
        dmp = self._dir_meta_path(entry)
        dm = {}
        if dmp is not None and dmp.is_file():
            try:
                dm = json.loads(dmp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                dm = {}
        real_rels = [str(f.get("originalRel") or "").replace("\\", "/").lstrip("/")
                     for f in (dm.get("files") if isinstance(dm, dict) else None) or []
                     if isinstance(f, dict)]
        # 优先选目录 meta 中真实存在的照片，避免孤儿缩略图或休眠封面被当成相册封面
        for cand in candidates:
            if real_rels and cand not in real_rels:
                continue
            p = self._dir_cover_thumb_path(cand, entry)
            if p is not None:
                return cand, p
        for cand in real_rels:
            p = self._dir_cover_thumb_path(cand, entry)
            if p is not None:
                return cand, p
        trot = self._dir_thumb_root(entry)
        if trot is not None and trot.is_dir():
            for tp in sorted(trot.rglob("*.thumb.webp")):
                try:
                    sub = tp.resolve().relative_to(trot.resolve()).as_posix()
                except ValueError:
                    continue
                return rel + "/" + sub[:-len(".thumb.webp")], tp
        return "", None

    def _safe_thumb_dest(self, thumb_rel: str) -> Path | None:
        """把相册内缩略图相对路径解析到 .cache/thumbnail 下的安全路径，防穿越。"""
        thumb_rel = str(thumb_rel or "").replace("\\", "/").lstrip("/")
        if not thumb_rel or ".." in thumb_rel.split("/"):
            return None
        root = self.thumb.resolve()
        cand = (root / thumb_rel).resolve()
        if str(cand) != str(root) and not str(cand).startswith(str(root) + os.sep):
            return None
        return cand

    def _move_into_trash_thumb(self, rel: str, thumb_rel: str,
                               dst: Path | None = None, data: dict | None = None,
                               src_file: Path | None = None) -> bool:
        """删除时把现成缩略图搬进回收站 .thumbs/，垃圾站直接读，不再实时压缩。

        优先搬 .cache/thumbnail/<thumb_rel> 的现成文件（零压缩）；源不存在时
        降级从回收站原图现场生成一次（仅此一次，之后都读现成的）。
        """
        dst = dst or self._photo_thumb_path(rel, self._trash_entry_for(rel, data))
        if dst is None or dst.is_file():
            return dst is not None and dst.is_file()
        src = self._safe_thumb_dest(thumb_rel)
        try:
            if src is not None and src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                return True
        except OSError:  # noqa: BLE001
            pass
        # 源缩略图缺失（旧数据/重建后）：从回收站原图生成一次兜底
        return self._ensure_trash_thumb(rel, data=data, dst=dst, src=src_file) is not None

    def _trash_resolve(self, rel: str) -> Path | None:
        """把 rel 解析为回收站内的安全文件路径，防目录穿越。"""
        rel = str(rel or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            return None
        src = (self.recycle_path / rel).resolve()
        root = self.recycle_path.resolve()
        if str(src) != str(root) and not str(src).startswith(str(root) + os.sep):
            return None
        return src if src.is_file() else None

    def _trash_dir_resolve(self, rel: str) -> Path | None:
        """把 rel 解析为回收站内的安全目录路径，防目录穿越。"""
        rel = str(rel or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            return None
        src = (self.recycle_path / rel).resolve()
        root = self.recycle_path.resolve()
        if str(src) == str(root) or not str(src).startswith(str(root) + os.sep):
            return None
        return src if src.is_dir() else None

    def _prune_empty_trash_dirs(self) -> int:
        """自底向上删除回收站中所有空目录（含 .thumbs 下），保留 recyclebin 根目录。"""
        root = self.recycle_path.resolve()
        if not root.is_dir():
            return 0
        removed = 0
        for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
            d = Path(dirpath)
            if d == root:
                continue
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    removed += 1
            except OSError:  # noqa: BLE001
                pass
        return removed

    def _ensure_trash_thumb(self, rel: str, data: dict | None = None,
                            dst: Path | None = None, src: Path | None = None) -> Path | None:
        """从回收站原图现场生成 webp 缩略图（带缓存）。失败返回 None。"""
        d = self._trash_entry_for(rel, data)
        src = src or self._photo_trash_path(rel, d)
        if src is None or not src.is_file():
            src = self._trash_resolve(rel)
        if src is None:
            return None
        dst = dst or self._photo_thumb_path(rel, d)
        if dst is None:
            return None
        if dst.is_file():
            return dst
        try:
            from PIL import Image, ImageOps
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((600, 600), Image.LANCZOS)
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                dst.parent.mkdir(parents=True, exist_ok=True)
                im.save(dst, "WEBP", quality=78, method=4)
            return dst
        except Exception:  # noqa: BLE001
            return None

    def _restore_thumb_from_trash(self, rel: str, thumb_rel: str,
                                  src: Path | None = None) -> None:
        """恢复照片时把回收站里的缩略图搬回 .cache/thumbnail/<thumb_rel>。"""
        src = src or self._trash_thumb_path(rel)
        if not src.is_file():
            return
        dst = self._safe_thumb_dest(thumb_rel)
        if dst is None:
            return
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        except OSError:  # noqa: BLE001
            pass

    def trash_list_payload(self) -> bytes:
        """扫描 delete.json + recyclebin，返回按 rel 的回收站清单。

        每条含 rel（主键）、name、deleted_at、day、w/h、size、thumb（缩略图 URL）。
        全部现场从原图读取，与相册是否重建、id 是否漂移完全无关。
        """
        data = self._read_delete()
        items: list[dict] = []
        for d in data.get("items", []):
            if not isinstance(d, dict):
                continue
            rel = str(d.get("rel") or "")
            if not rel:
                continue
            src = self._photo_trash_path(rel, d)
            if src is None or not src.is_file():
                continue  # 原图不在回收站（已彻底删除/同步遗漏），不列出
            # 尺寸优先读 delete.json 快照（删除时存下），不再每次现场打开原图；
            # 旧记录没有快照才降级读一次原图头部。
            w = int(d.get("w") or 0)
            h = int(d.get("h") or 0)
            if not (w and h):
                try:
                    from PIL import Image
                    with Image.open(src) as im:
                        w, h = im.size
                except Exception:  # noqa: BLE001
                    pass
            deleted_at = str(d.get("deleted_at") or "")
            items.append({
                "rel": rel,
                "name": str(d.get("name") or Path(rel).name),
                "deleted_at": deleted_at,
                "day": deleted_at[:10],
                "w": w or 400, "h": h or 300,
                "size": src.stat().st_size,
                "thumb": "/api/admin/trash-thumb?rel=" + urllib.parse.quote(rel, safe=""),
            })
        # 按删除时间倒序，最近删的在前
        items.sort(key=lambda x: x.get("deleted_at", ""), reverse=True)
        dirs: list[dict] = []
        for d in data.get("deleted_dirs", []):
            if not isinstance(d, dict):
                continue
            rel = str(d.get("rel") or "")
            trash_rel = str(d.get("trash_rel") or rel)
            if not rel or self._trash_dir_resolve(trash_rel) is None:
                continue
            cover_rel, cover_thumb = self._dir_cover_thumb(d)
            deleted_at = str(d.get("deleted_at") or "")
            thumb_url = ""
            if cover_thumb is not None:
                try:
                    thumb_url = "/api/admin/trash-thumb?path=" + urllib.parse.quote(
                        cover_thumb.relative_to(self._trash_thumb_dir()).as_posix(), safe="")
                except ValueError:
                    thumb_url = ""
            dirs.append({
                "name": str(d.get("name") or Path(rel).name),
                "rel": rel,
                "deleted_at": deleted_at,
                "day": deleted_at[:10],
                "count": int(d.get("count") or 0),
                "cover_rel": cover_rel,
                "thumb": thumb_url,
            })
        dirs.sort(key=lambda x: x.get("deleted_at", ""), reverse=True)
        return json.dumps({"ok": True, "items": items, "dirs": dirs}, ensure_ascii=False).encode("utf-8")

    def _read_cover(self) -> dict:
        try:
            raw = json.loads(self.cover_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("albums"), dict):
                return raw
        except Exception:  # noqa: BLE001
            pass
        return {"version": 1, "albums": {}}

    def _write_cover(self, obj: dict) -> None:
        tmp = self.cover_path.with_suffix(self.cover_path.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.cover_path)

    def _read_moves(self) -> dict:
        try:
            raw = json.loads(self.moves_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("moves"), dict):
                return raw
        except Exception:  # noqa: BLE001
            pass
        return {"version": 1, "moves": {}}

    def _write_moves(self, obj: dict) -> None:
        """原子写 moves.json；Windows 下轮询偶发占用，重试避免中断批量移动。"""
        payload = json.dumps(obj, ensure_ascii=False, indent=2)
        for i in range(40):
            tmp = self.moves_path.with_name(
                f"{self.moves_path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.moves_path)
                return
            except PermissionError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                time.sleep(0.05)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        raise OSError("moves.json 被占用，写入失败")

    def _read_album_created(self) -> dict:
        """相册名 -> 创建时间（Unix 秒）。只记录网页新建的相册，老相册靠名称年份排序。"""
        try:
            raw = json.loads(self.created_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): int(v) for k, v in raw.items()
                        if isinstance(k, str) and isinstance(v, (int, float))}
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _write_album_created(self, obj: dict) -> None:
        payload = json.dumps(obj, ensure_ascii=False, indent=2)
        for i in range(40):
            tmp = self.created_path.with_name(
                f"{self.created_path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.created_path)
                return
            except PermissionError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                time.sleep(0.05)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        raise OSError("album-created.json 被占用，写入失败")

    def _safe_rel(self, rel: str) -> Path | None:
        """把 strings.json 的相对路径解析到原图目录内，越界返回 None。"""
        rel = str(rel or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            return None
        root = self.photos.resolve()
        try:
            target = (self.photos / rel).resolve()
        except OSError:
            return None
        if target != root and root not in target.parents:
            return None
        return target

    def api_session(self) -> None:
        self._body_json()  # 吞掉可能的 body，保持连接干净
        self._json_no_store({
            "ok": True,
            "enabled": self._admin_enabled(),
            "authed": self.is_admin(),
        })

    def api_login(self) -> None:
        body = self._body_json()
        if not self._admin_enabled():
            self._json_no_store({"ok": False, "error": "未设置管理密码"})
            return
        ip = self.client_address[0] if self.client_address else "?"
        now = time.time()
        with _LOGIN_LOCK:
            fails, until = _LOGIN_FAILS.get(ip, (0, 0.0))
            if until > now:
                self._json_no_store({"ok": False, "error": f"尝试过多，请 {int(until - now)} 秒后再试"})
                return
        pwd = str(body.get("password", ""))
        try:
            meta = json.loads(self.admin_path.read_text(encoding="utf-8"))
            salt = bytes.fromhex(str(meta["salt"]))
            expect = bytes.fromhex(str(meta["hash"]))
            iterations = int(meta.get("iterations", 200000))
            got = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt, iterations)
        except Exception:  # noqa: BLE001
            self._json_no_store({"ok": False, "error": "admin.json 损坏"})
            return
        if not hmac.compare_digest(got, expect):
            with _LOGIN_LOCK:
                fails += 1
                until = now + 60 if fails >= 5 else 0.0
                _LOGIN_FAILS[ip] = (fails, until)
            self._json_no_store({"ok": False, "error": "密码错误"})
            return
        with _LOGIN_LOCK:
            _LOGIN_FAILS.pop(ip, None)
        self._set_admin_cookie()

    def api_logout(self) -> None:
        self._body_json()
        self._json_no_store({"ok": True}, extra=[
            ("Set-Cookie", f"{ADMIN_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"),
        ])

    def api_recycle(self) -> None:
        """移入回收站：原图/附属/缩略图 + 自包含归档包进回收站，同时从索引三件套真删。

        收藏与封面休眠保留，恢复时按原 rel 自动复活；彻底删除时才清理。
        批量操作只在内存中改三件套，最后统一提交一次。
        """
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        body = self._body_json()
        # rel 是稳定主键；ids 仅为旧前端兼容。两者都给时以 rel 为准。
        rels = body.get("rels") if isinstance(body.get("rels"), list) else []
        rels = [str(x).replace("\\", "/").lstrip("/") for x in rels if isinstance(x, str)][:MAX_BATCH]
        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        ids = [int(x) for x in ids if isinstance(x, int) or (isinstance(x, str) and x.isdigit())][:MAX_BATCH]
        if not rels and not ids:
            self._json_no_store({"ok": False, "error": "没有选中照片"})
            return
        with self._index_tx():
            store = self._store()
            by_rel = store.rel_to_id()
            recs = {r["id"]: r for r in ix.records_from_buf(store.buf)}
            moves = self._read_moves().get("moves", {})
            targets: list[tuple[str, dict]] = []
            if rels:
                for rel in rels:
                    cur = canonical_rel(rel, moves)
                    rid = by_rel.get(cur)
                    if rid is not None and rid in recs:
                        targets.append((cur, recs[rid]))
            else:
                for rid in ids:
                    if rid in recs:
                        targets.append((str(store.strings["paths"][rid]), recs[rid]))
            data = self._read_delete()
            existing = {str(d.get("rel", "")) for d in data["items"] if isinstance(d, dict)}
            # 同一批删除共用一个时间戳，命名遵循 {deletedAt}-{random8}-{originalName}
            batch_ts = int(time.time())
            deleted_at = datetime.fromtimestamp(batch_ts).isoformat(timespec="seconds")
            used_names: set[str] = set()
            moved: list[str] = []
            missing: list[str] = []
            delete_ids: list[int] = []
            done_ops: list[tuple] = []
            for rel, rec in targets:
                rid = rec["id"]
                if rel in existing or rid in delete_ids:
                    continue
                src = self._safe_rel(rel)
                if src is None or not src.is_file():
                    missing.append(rel)
                    continue
                extra_rel = str(store.strings["liveVideos"][rid] or "") if rid < len(store.strings["liveVideos"]) else ""
                extra_rel = canonical_rel(extra_rel, moves) if extra_rel else ""
                thumb_rel = str(store.strings["thumbs"][rid] or "") if rid < len(store.strings["thumbs"]) else ""
                try:
                    _base, meta_name, thumb_name, trash_name = ix.alloc_trash_base(
                        self.recycle_path, batch_ts, Path(rel).name, reserved=used_names)
                    trash_rel = trash_name
                    dst = self.recycle_path / trash_rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    done_ops.append(("move", src, dst))
                    extras: list[str] = []
                    extra_map: list[dict] = []
                    if extra_rel:
                        esrc = self._safe_rel(extra_rel)
                        if esrc is not None and esrc.is_file():
                            _eb, _em, _et, etrash = ix.alloc_trash_base(
                                self.recycle_path, batch_ts, Path(extra_rel).name, reserved=used_names)
                            edst = self.recycle_path / etrash
                            edst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(esrc), str(edst))
                            done_ops.append(("move", esrc, edst))
                            extras.append(extra_rel)
                            extra_map.append({"rel": extra_rel, "trashRel": etrash})
                    tdst = self._recycle_sub(".thumbs/" + thumb_name)
                    if tdst is None:
                        raise OSError("非法缩略图路径")
                    self._move_into_trash_thumb(rel, thumb_rel, dst=tdst, data=data, src_file=dst)
                    tsrc = self._safe_thumb_dest(thumb_rel)
                    if tsrc is not None and tsrc.is_file() and tdst.is_file():
                        done_ops.append(("move", tsrc, tdst))
                    meta = self._archive_meta(
                        rel, rec, store, deleted_at, extras,
                        rec.get("tw") or 0, rec.get("th") or 0, thumb_rel,
                        trash_rel=trash_rel, meta_name=meta_name, thumb_name=thumb_name,
                        extra_map=extra_map, deleted_at_ts=batch_ts)
                    mp = ix.write_meta_file(self.recycle_path, meta_name, meta)
                    done_ops.append(("meta", mp, None))
                    data["items"].append({
                        "rel": rel, "name": store.strings["names"][rid] or Path(rel).name,
                        "extras": extras, "thumb_rel": thumb_rel,
                        "w": rec.get("tw") or 0, "h": rec.get("th") or 0,
                        "deleted_at": deleted_at, "deletedAt": batch_ts, "type": "file",
                        "trash_rel": trash_rel, "meta_rel": meta_name, "thumb_name": thumb_name,
                    })
                    delete_ids.append(rid)
                    existing.add(rel)
                    moved.append(rel)
                except OSError as exc:  # noqa: BLE001
                    missing.append(f"{rel} ({exc})")
            if moved:
                try:
                    store.delete_ids(delete_ids)
                    store.commit()
                except Exception as exc:  # noqa: BLE001
                    # 索引写失败：回滚已搬的文件、缩略图与归档包，保证三件套与磁盘一致
                    for op in reversed(done_ops):
                        if op[0] == "move":
                            try:
                                op[2].replace(op[1])
                            except OSError:
                                pass
                        elif op[0] == "meta":
                            try:
                                op[1].unlink(missing_ok=True)
                            except OSError:
                                pass
                    self._json_no_store({"ok": False, "error": f"更新索引失败：{exc}"}, 500)
                    return
                self._write_delete(data)
        self._json_no_store({"ok": True, "moved": moved, "missing": missing,
                             "trash_count": len(data["items"])})

    def _legacy_meta(self, rel: str, d: dict) -> dict:
        """迁移前没有归档包的旧回收站条目：从回收站原图现场补一份。"""
        src = self.recycle_path / rel
        w = int(d.get("w") or 0)
        h = int(d.get("h") or 0)
        thumb_rel = str(d.get("thumb_rel") or (rel + ".thumb.webp"))
        exif = None
        taken = None
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from exif_read import read_detail
            exif = read_detail(src)
            if isinstance(exif, dict):
                taken = exif.get("taken")
        except Exception:  # noqa: BLE001
            pass
        ts = int(src.stat().st_mtime)
        if taken:
            try:
                import datetime as _dt
                ts = int(_dt.datetime.fromisoformat(str(taken)[:19]).timestamp())
            except Exception:  # noqa: BLE001
                pass
        fp = ix.file_fingerprint(src) if src.is_file() else None
        rec = {"id": 0, "ts": ts, "tw": w, "th": h, "size": fp[0] if fp else 0,
               "flags": 0, "gps": (0.0, 0.0)}
        return {
            "version": 1, "rel": rel, "trash_rel": rel,
            "deleted_at": d.get("deleted_at") or "",
            "record": base64.b64encode(ix.pack_record(rec)).decode("ascii"),
            "strings": {"name": str(d.get("name") or Path(rel).name),
                        "thumb": thumb_rel, "duration": 0.0, "liveVideo": ""},
            "exif": exif, "size": rec["size"], "fp": fp,
            "extras": d.get("extras") or [], "thumb_rel": thumb_rel, "w": w, "h": h,
        }

    def api_restore(self) -> None:
        """从归档包恢复：重分配空 id 回填 strings/exif 并插回 layout.bin，收藏/封面自动复活。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        body = self._body_json()
        rels = body.get("rels") if isinstance(body.get("rels"), list) else []
        wanted_rels = {str(x).replace("\\", "/").lstrip("/") for x in rels if isinstance(x, str)}
        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        wanted_ids = {int(x) for x in ids if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
        with self._index_tx():
            store = self._store()
            data = self._read_delete()
            keep: list[dict] = []
            restored: list[str] = []
            missing: list[str] = []
            new_recs: list[dict] = []
            allocated: set[int] = set()
            done_ops: list[tuple] = []
            for d in data["items"]:
                if not isinstance(d, dict):
                    keep.append(d)
                    continue
                rel = str(d.get("rel") or "")
                hit = (rel in wanted_rels) if wanted_rels else (int(d.get("id", -1)) in wanted_ids)
                if not hit:
                    keep.append(d)
                    continue
                meta = self._read_photo_meta(rel, d, data) or self._legacy_meta(rel, d)
                src = self._photo_trash_path(rel, d, meta)
                mp = self._photo_meta_path(rel, d, data)
                dst = self.photos / rel
                if self._safe_rel(rel) is None:
                    missing.append(f"{rel} (非法路径)")
                    keep.append(d)
                    continue
                if dst.exists():
                    # 同名新照片已占用原路径：拒绝恢复，避免覆盖或错绑休眠的收藏/标签
                    missing.append(f"{rel} (目标路径已有同名文件)")
                    keep.append(d)
                    continue
                if src is None or not src.is_file():
                    # 回收站文件已丢失（同步遗漏），清掉记录避免卡死
                    if mp is not None:
                        try: mp.unlink(missing_ok=True)
                        except OSError: pass
                    else:
                        ix.delete_meta(self.recycle_path, rel)
                    continue
                new_rec = self._restore_from_meta(rel, meta, store, allocated)
                if new_rec is None:
                    missing.append(f"{rel} (归档元数据损坏)")
                    keep.append(d)
                    continue
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    done_ops.append(("move", src, dst))
                    extra_map = {str(m.get("rel")): str(m.get("trashRel"))
                                 for m in (meta.get("extraMap") or []) if isinstance(m, dict)}
                    for extra_rel in d.get("extras") or meta.get("extras") or []:
                        esrc = self.recycle_path / extra_map.get(str(extra_rel), str(extra_rel))
                        if esrc.is_file():
                            edst = self.photos / str(extra_rel)
                            edst.parent.mkdir(parents=True, exist_ok=True)
                            if edst.exists():
                                edst = edst.with_name(f"{edst.stem}~restored{int(time.time())}{edst.suffix}")
                            shutil.move(str(esrc), str(edst))
                            done_ops.append(("move", esrc, edst))
                    thumb_rel = str((meta.get("strings") or {}).get("thumb") or (rel + ".thumb.webp"))
                    tsrc = self._photo_thumb_path(rel, d, meta)
                    td = self._safe_thumb_dest(thumb_rel)
                    if tsrc is not None and tsrc.is_file() and td is not None:
                        td.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(tsrc), str(td))
                        done_ops.append(("move", tsrc, td))
                    if mp is not None:
                        mp.unlink(missing_ok=True)
                    else:
                        ix.delete_meta(self.recycle_path, rel)
                    new_recs.append(new_rec)
                    restored.append(rel)
                except OSError as exc:  # noqa: BLE001
                    missing.append(f"{rel} ({exc})")
                    keep.append(d)
            if new_recs:
                try:
                    store.insert_records(new_recs)
                    store.commit()
                except Exception as exc:  # noqa: BLE001
                    for op in reversed(done_ops):
                        if op[0] == "move":
                            try:
                                op[2].replace(op[1])
                            except OSError:
                                pass
                    self._json_no_store({"ok": False, "error": f"恢复索引失败：{exc}"}, 500)
                    return
            data["items"] = keep
            self._write_delete(data)
        self._json_no_store({"ok": True, "restored": restored, "missing": missing,
                             "trash_count": len(keep)})

    def api_purge(self) -> None:
        """永久删除回收站照片：删原图 + 缩略图 + 归档包，清休眠收藏/封面/标签。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        body = self._body_json()
        rels = body.get("rels") if isinstance(body.get("rels"), list) else []
        rels = [str(x).replace("\\", "/").lstrip("/") for x in rels if isinstance(x, str)][:MAX_BATCH]
        if not rels:
            self._json_no_store({"ok": False, "error": "没有选中照片"})
            return
        wanted = set(rels)
        with self._index_tx():
            data = self._read_delete()
            keep: list[dict] = []
            purged: list[str] = []
            missing: list[str] = []
            purged_set = {str(x) for x in data.get("purged", []) if isinstance(x, str)}
            for d in data["items"]:
                if not isinstance(d, dict):
                    keep.append(d)
                    continue
                rel = str(d.get("rel") or "")
                if rel not in wanted:
                    keep.append(d)
                    continue
                try:
                    meta = self._read_photo_meta(rel, d, data)
                    src = self._photo_trash_path(rel, d, meta)
                    if src is not None and src.is_file():
                        src.unlink()
                    thumb = self._photo_thumb_path(rel, d, meta)
                    if thumb is not None and thumb.is_file():
                        thumb.unlink()
                    for extra_rel in d.get("extras") or (meta or {}).get("extras") or []:
                        em = next((m.get("trashRel") for m in ((meta or {}).get("extraMap") or [])
                                   if isinstance(m, dict) and m.get("rel") == extra_rel), extra_rel)
                        ep = self._recycle_sub(em)
                        if ep is not None and ep.is_file():
                            ep.unlink()
                    cached = self._safe_thumb_dest(str(d.get("thumb_rel") or ""))
                    if cached is not None and cached.is_file():
                        cached.unlink()
                    mp = self._photo_meta_path(rel, d, data)
                    if mp is not None:
                        mp.unlink(missing_ok=True)
                    else:
                        ix.delete_meta(self.recycle_path, rel)
                except OSError as exc:  # noqa: BLE001
                    missing.append(f"{rel} ({exc})")
                    keep.append(d)
                    continue
                purged.append(rel)
                purged_set.add(rel)
            if purged:
                self._remove_dormant_rels(set(purged))
                data["items"] = keep
                data["purged"] = sorted(purged_set)
                self._write_delete(data)
                self._prune_empty_trash_dirs()
            else:
                data["items"] = keep
        self._json_no_store({"ok": True, "purged": purged, "missing": missing,
                             "trash_count": len(data["items"])})

    def api_trash_empty(self) -> None:
        """永久清空回收站：删原图/缩略图/归档包，清休眠收藏/封面/标签。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        with self._index_tx():
            data = self._read_delete()
            purged_set = {str(x) for x in data.get("purged", []) if isinstance(x, str)}
            all_rels: set[str] = set()
            failures: list[str] = []
            purged_photos = 0
            for d in data.get("items", []):
                if not isinstance(d, dict):
                    continue
                rel = str(d.get("rel") or "")
                if not rel:
                    continue
                try:
                    meta = self._read_photo_meta(rel, d, data)
                    src = self._photo_trash_path(rel, d, meta)
                    if src is not None and src.is_file():
                        src.unlink()
                    thumb = self._photo_thumb_path(rel, d, meta)
                    if thumb is not None and thumb.is_file():
                        thumb.unlink()
                    for extra_rel in d.get("extras") or (meta or {}).get("extras") or []:
                        em = next((m.get("trashRel") for m in ((meta or {}).get("extraMap") or [])
                                   if isinstance(m, dict) and m.get("rel") == extra_rel), extra_rel)
                        ep = self._recycle_sub(em)
                        if ep is not None and ep.is_file():
                            ep.unlink()
                    cached = self._safe_thumb_dest(str(d.get("thumb_rel") or ""))
                    if cached is not None and cached.is_file():
                        cached.unlink()
                    mp = self._photo_meta_path(rel, d, data)
                    if mp is not None:
                        mp.unlink(missing_ok=True)
                    else:
                        ix.delete_meta(self.recycle_path, rel)
                except Exception as exc:  # noqa: BLE001
                    failures.append(f"{rel} ({exc})")
                    continue
                purged_set.add(rel)
                all_rels.add(rel)
                purged_photos += 1
            data["items"] = []
            purged_albums = 0
            for entry in list(data.get("deleted_dirs", [])):
                if not isinstance(entry, dict):
                    continue
                trot = None
                rel = str(entry.get("rel") or "").replace("\\", "/").rstrip("/")
                src = self._trash_dir_resolve(str(entry.get("trash_rel") or ""))
                if src is not None:
                    prefix = str(entry.get("rel") or rel).rstrip("/")
                    trot = self._dir_thumb_root(entry) if entry.get("thumb_dir") else None
                    for f in src.rglob("*"):
                        if f.is_file():
                            try:
                                p_rel = f.resolve().relative_to(src.resolve()).as_posix()
                                tp = (trot / (p_rel + ".thumb.webp")) if trot is not None else self._trash_thumb_path(prefix + "/" + p_rel)
                                if tp is not None and tp.is_file():
                                    tp.unlink()
                            except (OSError, ValueError):  # noqa: BLE001
                                pass
                    if entry.get("cover_rel"):
                        tp = self._dir_cover_thumb_path(entry["cover_rel"], entry) or self._trash_thumb_path(str(entry["cover_rel"]))
                        if tp is not None and tp.is_file():
                            try:
                                tp.unlink()
                            except OSError:  # noqa: BLE001
                                pass
                    shutil.rmtree(src, ignore_errors=True)
                if trot is not None and trot.is_dir():
                    shutil.rmtree(trot, ignore_errors=True)
                dmp = self._dir_meta_path(entry)
                if dmp is not None:
                    dmp.unlink(missing_ok=True)
                else:
                    for archived in entry.get("rels") or []:
                        a_rel = str(archived).replace("\\", "/")
                        ix.delete_meta(self.recycle_path, a_rel)
                for archived in entry.get("rels") or []:
                    all_rels.add(str(archived).replace("\\", "/"))
                if rel:
                    purged_set.add(rel + "/")
                    all_rels.add(rel + "/")
                purged_albums += 1
            data["deleted_dirs"] = []
            data["purged"] = sorted(purged_set)
            self._write_delete(data)
            if all_rels:
                self._remove_dormant_rels(all_rels)
            # 彻底清空回收站目录：清掉遗留附属文件、孤立缩略图/归档包与空目录
            root = self.recycle_path.resolve()
            if root.is_dir():
                for p in sorted(root.rglob("*"), key=lambda x: len(x.parts), reverse=True):
                    try:
                        if p.is_file() or p.is_symlink():
                            p.unlink()
                        elif p.is_dir() and not any(p.iterdir()):
                            p.rmdir()
                    except Exception as exc:  # noqa: BLE001
                        failures.append(f"{p.relative_to(root)} ({exc})")
        self._json_no_store({"ok": True, "purged_photos": purged_photos,
                             "purged_albums": purged_albums, "failures": failures})

    def api_cover(self) -> None:
        """设置/清除相册封面。写 cover.json（持久化数据）。

        cover.json 是唯一真相：生成端据此把 albums.json 的 coverId 覆盖成本封面；
        前端启动读 cover.json 立即显示，无需等重新生成。
        """
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        body = self._body_json()
        name = body.get("album")
        rel = body.get("rel")
        if not isinstance(name, str) or not name:
            self._json_no_store({"ok": False, "error": "缺少相册名"}, 400)
            return
        if rel is not None and not isinstance(rel, str):
            self._json_no_store({"ok": False, "error": "封面路径格式错误"}, 400)
            return
        # 相册归属 = rel 以 "albums/<name>/" 开头，与生成端 album_index 规则一致。
        rel_clean = (rel or "").strip().replace("\\", "/").lstrip("/")
        if rel_clean and not (rel_clean.startswith(f"albums/{name}/")
                              or rel_clean.startswith(name + "/")):
            self._json_no_store(
                {"ok": False, "error": "封面照片不属于该相册"}, 400)
            return
        with self._index_tx():
            data = self._read_cover()
            albums = data.setdefault("albums", {})
            if rel_clean:
                albums[name] = rel_clean
            else:
                albums.pop(name, None)
            self._write_cover(data)
        self._json_no_store({"ok": True, "album": name, "cover": rel_clean or None})

    def _album_root_name(self) -> str:
        """相册目录名，取自 config.json 的 album.root 最后一段；与 gen_album.py 一致。"""
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
            raw = str((cfg.get("album") or {}).get("root") or "albums")
        except Exception:  # noqa: BLE001
            raw = "albums"
        name = Path(raw.replace("\\", "/")).name
        return name if name and name not in (".", "..") else "albums"

    def albums_payload(self) -> bytes:
        """磁盘上 albums/ 的直接子目录名 + 网页移入相册的 rel 映射。

        含刚创建、尚未进 albums.json 的空相册；moves 让前端在不跑全量生成器的情况下
        把旧索引里的 rel 改成新路径，照片立即出现在新相册、从原视图消失。
        """
        root_name = self._album_root_name()
        root = self.photos / root_name
        names = []
        if root.is_dir():
            for p in root.iterdir():
                if p.is_dir() and not p.name.startswith("."):
                    names.append(p.name)
        names.sort(key=lambda s: s.casefold())
        moves = self._read_moves().get("moves", {})
        created = {k: v for k, v in self._read_album_created().items() if k in set(names)}
        return json.dumps({"ok": True, "albums": names, "moves": moves,
                           "created": created, "albumRoot": root_name},
                          ensure_ascii=False).encode("utf-8")

    def dirs_payload(self) -> bytes:
        """磁盘上原图目录内的全部子目录（含空目录），隐藏 . 开头的内部目录，附创建时间。

        Windows 下 st_ctime 即目录创建时间，前端据此按创建时间倒序（新建目录排最前）。
        """
        rows: list[tuple[str, float]] = []
        root = self.photos
        if root.is_dir():
            for dirpath, dirnames, _files in os.walk(root, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for d in dirnames:
                    p = Path(dirpath) / d
                    rel = p.relative_to(root).as_posix()
                    try:
                        created = round(p.stat().st_ctime, 3)
                    except OSError:
                        created = 0.0
                    rows.append((rel, created))
        created_map = {rel: ts for rel, ts in rows}
        rows.sort(key=lambda r: (-r[1], r[0].casefold()))
        return json.dumps({"ok": True, "dirs": [r[0] for r in rows],
                           "created": created_map}, ensure_ascii=False).encode("utf-8")

    def api_dir_create(self) -> None:
        """在照片根或任意已存在目录下新建子目录（含空目录，立即可见）。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        name = body.get("name")
        parent = str(body.get("parent") or "").replace("\\", "/").strip("/")
        if not isinstance(name, str):
            self._json_no_store({"ok": False, "error": "请输入目录名称"}, 400)
            return
        name = name.strip()
        if not name or len(name) > 80:
            self._json_no_store({"ok": False, "error": "目录名称需为 1–80 个字符"}, 400)
            return
        if (any(ch in name for ch in '<>:"\\/|?*') or any(ord(ch) < 32 for ch in name)
                or name.startswith(".") or name.endswith(".") or name.endswith(" ")
                or name.split(".")[0].upper() in _WIN_RESERVED_NAMES):
            self._json_no_store({"ok": False, "error": "目录名称包含非法字符"}, 400)
            return
        parts = [p for p in parent.split("/") if p]
        if any(p.startswith(".") for p in parts):
            self._json_no_store({"ok": False, "error": "非法父目录"}, 400)
            return
        parent_path = self._safe_rel(parent) if parent else self.photos.resolve()
        if parent_path is None or not parent_path.is_dir():
            self._json_no_store({"ok": False, "error": "父目录不存在"}, 400)
            return
        target = parent_path / name
        if target.exists() or any(p.name.casefold() == name.casefold() for p in parent_path.iterdir()):
            self._json_no_store({"ok": False, "error": "同名目录已存在"}, 409)
            return
        try:
            target.mkdir()
        except OSError as exc:  # noqa: BLE001
            self._json_no_store({"ok": False, "error": f"创建目录失败：{exc}"}, 500)
            return
        rel = f"{parent}/{name}" if parent else name
        self._json_no_store({"ok": True, "name": name, "parent": parent, "rel": rel})

    @staticmethod
    def _clean_rels(raw: object) -> list[str]:
        out: list[str] = []
        for x in (raw if isinstance(raw, list) else [])[:MAX_BATCH]:
            if not isinstance(x, str):
                continue
            r = x.strip().replace("\\", "/").lstrip("/")
            if r and ".." not in r.split("/") and r not in out:
                out.append(r)
        return out

    def _move_photos_into_album(self, root_name: str, name: str, target: Path,
                                rels: list[str]) -> tuple[list[dict], list[str]]:
        """把选中照片搬进 albums/<name>/：写时同步主索引 + 收藏 + 封面，其余靠 moves 读时解析。

        调用方须持 _index_tx() 且 target 已存在。新建相册与移入已有相册共用此逻辑。
        """
        store = self._store()
        by_rel = store.rel_to_id()
        moves_data = self._read_moves()
        moves = moves_data.get("moves") or {}
        fps = moves_data.get("fps") if isinstance(moves_data.get("fps"), dict) else {}

        moved: list[dict] = []
        missing: list[str] = []
        id_to_paths: dict[int, tuple[str, str, str]] = {}
        stamp = int(time.time())
        target_resolved = target.resolve()
        for raw_rel in rels:
            rel = canonical_rel(raw_rel, moves)
            rid = by_rel.get(rel)
            src = self._safe_rel(rel)
            if rid is None or src is None or not src.is_file() or target_resolved in src.parents:
                missing.append(raw_rel)
                continue
            extra_rel = str(store.strings["liveVideos"][rid] or "") if rid < len(store.strings["liveVideos"]) else ""
            extra_rel = canonical_rel(extra_rel, moves) if extra_rel else ""
            thumb_rel = str(store.strings["thumbs"][rid] or "") if rid < len(store.strings["thumbs"]) else ""
            dst = target / src.name
            for attempt in range(10):
                if not dst.exists():
                    break
                dst = dst.with_name(f"{dst.stem}~{stamp + attempt}{dst.suffix}")
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
            except OSError as exc:  # noqa: BLE001
                missing.append(f"{rel} ({exc})")
                continue
            new_rel = f"{root_name}/{name}/{dst.name}"
            new_extra_rel = ""
            if extra_rel:
                esrc = self._safe_rel(extra_rel)
                if esrc is not None and esrc.is_file():
                    edst = target / esrc.name
                    if edst.exists():
                        edst = edst.with_name(f"{edst.stem}~{stamp}{edst.suffix}")
                    try:
                        shutil.move(str(esrc), str(edst))
                        new_extra_rel = f"{root_name}/{name}/{edst.name}"
                        moves[extra_rel] = new_extra_rel
                        fps[new_extra_rel] = ix.file_fingerprint(edst)
                    except OSError:
                        pass
            # 缩略图跟着搬（镜像路径 <rel>.thumb.webp）；缺失时从刚搬好的原图补一张
            new_thumb_rel = f"{new_rel}.thumb.webp"
            td = self.thumb / new_thumb_rel
            ts = self._safe_thumb_dest(thumb_rel or (rel + ".thumb.webp"))
            try:
                if ts is not None and ts.is_file():
                    td.parent.mkdir(parents=True, exist_ok=True)
                    if not td.exists():
                        shutil.move(str(ts), str(td))
                elif not td.is_file():
                    from PIL import Image, ImageOps
                    with Image.open(dst) as im:
                        im = ImageOps.exif_transpose(im)
                        im.thumbnail((600, 600), Image.LANCZOS)
                        if im.mode not in ("RGB", "L"):
                            im = im.convert("RGB")
                        td.parent.mkdir(parents=True, exist_ok=True)
                        im.save(td, "WEBP", quality=78, method=4)
            except Exception:  # noqa: BLE001
                new_thumb_rel = ""
            id_to_paths[rid] = (new_rel, new_thumb_rel, new_extra_rel)
            moves[rel] = new_rel
            fps[new_rel] = ix.file_fingerprint(dst)
            moved.append({"from": rel, "to": new_rel, "thumb": new_thumb_rel})

        if moved:
            store.patch_rels(id_to_paths)
            store.commit()
            self._write_moves_v2(moves, fps)
            fav_map = {m["from"]: m["to"] for m in moved}
            # 收藏（不可重建）：写时同步改成当前 rel
            with _FAV_LOCK:
                favs = self._favorites_read()
                new_favs = list(dict.fromkeys(fav_map.get(r, r) for r in favs))
                if new_favs != favs:
                    self._favorites_write(new_favs)
            # 隐藏清单：同步 rel，隐藏状态跟着照片走
            with _PRIVATE_LOCK:
                priv = self._private_read(moves)
                new_priv = list(dict.fromkeys(fav_map.get(r, r) for r in priv))
                if new_priv != priv:
                    self._private_write(new_priv)
            # 手动封面（不可重建）：同步 rel；若照片离开该相册则清掉手动封面
            cover = self._read_cover()
            albums_cov = cover.get("albums") or {}
            changed = False
            for album, cover_rel in list(albums_cov.items()):
                cr = canonical_rel(str(cover_rel), moves)
                new_cr = fav_map.get(cover_rel) or fav_map.get(cr) or cr
                ok = new_cr.startswith(f"{root_name}/{album}/") or new_cr.startswith(f"{album}/")
                if not ok:
                    albums_cov.pop(album, None)
                    changed = True
                elif new_cr != cover_rel:
                    albums_cov[album] = new_cr
                    changed = True
            if changed:
                self._write_cover(cover)
        return moved, missing

    def api_album_create(self) -> None:
        """在 albums/ 下创建同名相册目录，并可选把选中照片（含缩略图）移入。

        不处理上传：照片由用户从时间线/收藏/目录/标签等视图选中后移入，
        原图、附属文件与缩略图一起搬家，rel 映射持久化到 .albumdata/moves.json。
        """
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        name = body.get("name")
        if not isinstance(name, str):
            self._json_no_store({"ok": False, "error": "请输入相册名称"}, 400)
            return
        name = name.strip()
        if not name or len(name) > 80:
            self._json_no_store({"ok": False, "error": "相册名称需为 1–80 个字符"}, 400)
            return
        if (any(ch in name for ch in '<>:"/\\|?*') or any(ord(ch) < 32 for ch in name)
                or name.startswith(".") or name.endswith(".") or name.endswith(" ")
                or name.split(".")[0].upper() in _WIN_RESERVED_NAMES):
            self._json_no_store({"ok": False, "error": "相册名称包含非法字符"}, 400)
            return
        rels = self._clean_rels(body.get("rels"))
        root_name = self._album_root_name()
        root = self.photos / root_name
        target = root / name
        with self._index_tx():
            if target.exists() or (root.is_dir() and any(p.name.casefold() == name.casefold() for p in root.iterdir())):
                self._json_no_store({"ok": False, "error": "同名相册已存在"}, 409)
                return
            try:
                root.mkdir(parents=True, exist_ok=True)
                target.mkdir()
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"创建相册失败：{exc}"}, 500)
                return
            moved, missing = self._move_photos_into_album(root_name, name, target, rels)
            created = self._read_album_created()
            created[name] = int(time.time())
            self._write_album_created(created)
        self._json_no_store({"ok": True, "name": name, "rel": f"{root_name}/{name}",
                             "moved": moved, "missing": missing})

    @staticmethod
    def _find_album_dir(root: Path, want: object) -> str | None:
        """大小写不敏感匹配 albums/ 下的直接子目录，返回磁盘真实目录名。"""
        want = str(want or "").strip()
        if not want or not root.is_dir():
            return None
        for p in root.iterdir():
            if p.is_dir() and not p.name.startswith(".") and p.name.casefold() == want.casefold():
                return p.name
        return None

    # ---- 目录删除/还原/彻底删除：相册与普通目录底层统一，整体 mv，缩略图按原结构镜像 ----
    def _delete_dir_common(self, rel: str) -> tuple[str, int]:
        """把任意目录整体移入回收站，写一份目录级 meta，并从三件套真删其索引。"""
        rel = str(rel or "").replace("\\", "/").strip("/")
        src_dir = self._safe_rel(rel)
        if src_dir is None or not src_dir.is_dir() or src_dir == self.photos.resolve():
            raise ValueError("目录不存在或非法")
        batch_ts = int(time.time())
        deleted_at = datetime.fromtimestamp(batch_ts).isoformat(timespec="seconds")
        _base, meta_name, thumb_name, trash_name = ix.alloc_trash_base(
            self.recycle_path, batch_ts, src_dir.name, is_dir=True)
        dst = self.recycle_path / trash_name
        # 收集 .cache/thumbnail 下该目录的镜像缩略图：(目录内相对路径, 源文件)
        thumb_root = self._safe_thumb_dest(rel)
        thumb_map: list[tuple[str, Path]] = []
        if thumb_root is not None and thumb_root.is_dir():
            for tp in thumb_root.rglob("*"):
                if tp.is_file() and tp.name.endswith(".thumb.webp"):
                    sub = tp.resolve().relative_to(thumb_root.resolve()).as_posix()
                    thumb_map.append((sub, tp))
        count = sum(1 for f in src_dir.rglob("*") if f.is_file())
        thumb_subs = {s[:-len(".thumb.webp")] for s, _ in thumb_map}
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_dir), str(dst))
        tdst_root = self._recycle_sub(".thumbs/" + thumb_name)
        if tdst_root is None:
            raise OSError("非法缩略图目录")
        for sub, tp in thumb_map:
            target = tdst_root / sub
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    shutil.move(str(tp), str(target))
                else:
                    tp.unlink()
            except OSError:  # noqa: BLE001
                pass
        if thumb_root is not None and thumb_root.is_dir():
            shutil.rmtree(thumb_root, ignore_errors=True)
        # 目录级 meta：公共头 + 目录内全部已索引照片的归档记录
        store = self._store()
        files_meta: list[dict] = []
        delete_ids: list[int] = []
        for rec in ix.records_from_buf(store.buf):
            rid = rec["id"]
            p = str(store.strings["paths"][rid] or "") if rid < len(store.strings["paths"]) else ""
            if not p.startswith(rel + "/"):
                continue
            sub = p[len(rel) + 1:]
            t_rel = str(store.strings["thumbs"][rid] or (p + ".thumb.webp")) if rid < len(store.strings["thumbs"]) else p + ".thumb.webp"
            m = self._archive_meta(
                p, rec, store, deleted_at, [],
                rec.get("tw") or 0, rec.get("th") or 0, t_rel,
                trash_rel=trash_name + "/" + sub,
                thumb_name=thumb_name + "/" + sub + ".thumb.webp",
                deleted_at_ts=batch_ts, relative_path=sub)
            files_meta.append(m)
            delete_ids.append(rid)
        # 封面只从「索引里真实存在 + 缩略图已搬进回收站」的照片里选：
        # .cache/thumbnail 可能残留已删照片的孤儿缩略图，cover.json 也可能指向 dormant 封面，
        # 直接用它们会导致回收站相册卡片没有缩略图。
        valid_subs = sorted(thumb_subs & {
            str(f.get("originalRel") or "")[len(rel) + 1:] for f in files_meta
        })
        manual = ""
        if rel.split("/", 1)[0] == self._album_root_name():
            manual = str(self._read_cover().get("albums", {}).get(src_dir.name) or "").replace("\\", "/").lstrip("/")
            if manual.startswith(rel + "/"):
                manual = manual[len(rel) + 1:]
            else:
                manual = ""
        if manual in valid_subs:
            pick = manual
        else:
            pick = next((p for p in valid_subs
                         if p.lower().endswith((".jpg", ".jpeg", ".png", ".avif", ".webp", ".heic"))), "")
            if not pick and valid_subs:
                pick = valid_subs[0]
        cover_rel = (rel + "/" + pick) if pick else ""
        dir_meta = {
            "version": 2, "originalRel": rel, "deletedAt": batch_ts,
            "type": "directory", "trashRel": trash_name, "metaRel": meta_name,
            "thumbDir": thumb_name, "name": src_dir.name, "deleted_at": deleted_at,
            "count": count, "coverRel": cover_rel, "files": files_meta,
        }
        ix.write_meta_file(self.recycle_path, meta_name, dir_meta)
        if delete_ids:
            store.delete_ids(delete_ids)
            store.commit()
        data = self._read_delete()
        data["deleted_dirs"].append({
            "name": src_dir.name, "rel": rel, "trash_rel": trash_name,
            "deleted_at": deleted_at, "deletedAt": batch_ts, "type": "directory",
            "meta_rel": meta_name, "thumb_dir": thumb_name,
            "count": count, "cover_rel": cover_rel,
            "rels": [f["originalRel"] for f in files_meta],
        })
        self._write_delete(data)
        return src_dir.name, count

    def _restore_dir_common(self, rel: str) -> tuple[str, str]:
        """按 meta 的 originalRel 整体 mv 回原位置，恢复镜像缩略图与索引。"""
        data = self._read_delete()
        idx = next((i for i, d in enumerate(data["deleted_dirs"])
                    if isinstance(d, dict) and str(d.get("rel") or "") == rel), -1)
        if idx < 0:
            raise LookupError("回收站里没有这个目录")
        entry = data["deleted_dirs"][idx]
        src = self._trash_dir_resolve(str(entry.get("trash_rel") or ""))
        if src is None:
            data["deleted_dirs"].pop(idx)
            self._write_delete(data)
            raise LookupError("回收站目录已丢失")
        orig_rel = str(entry.get("rel") or "").replace("\\", "/").strip("/")
        dst = self._safe_rel(orig_rel)
        if dst is None:
            raise ValueError("原目录路径非法")
        if dst.exists():
            raise FileExistsError("同名目录已存在")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        trot = self._dir_thumb_root(entry)
        if trot is not None and trot.is_dir():
            for f in trot.rglob("*"):
                if f.is_file():
                    sub = f.resolve().relative_to(trot.resolve()).as_posix()
                    td = self._safe_thumb_dest(orig_rel + "/" + sub)
                    if td is not None:
                        try:
                            td.parent.mkdir(parents=True, exist_ok=True)
                            if not td.exists():
                                shutil.move(str(f), str(td))
                        except OSError:  # noqa: BLE001
                            pass
            shutil.rmtree(trot, ignore_errors=True)
        else:
            for f in dst.rglob("*"):
                if f.is_file():
                    p_rel = f.resolve().relative_to(self.photos.resolve()).as_posix()
                    ts = self._trash_thumb_path(p_rel)
                    td = self._safe_thumb_dest(p_rel + ".thumb.webp")
                    if ts.is_file() and td is not None:
                        try:
                            td.parent.mkdir(parents=True, exist_ok=True)
                            if not td.exists():
                                shutil.move(str(ts), str(td))
                        except OSError:  # noqa: BLE001
                            pass
        store = self._store()
        new_recs: list[dict] = []
        allocated: set[int] = set()
        dmp = self._dir_meta_path(entry)
        if dmp is not None and dmp.is_file():
            try:
                dm = json.loads(dmp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                dm = {}
            for f in dm.get("files") or []:
                if not isinstance(f, dict):
                    continue
                new_rec = self._restore_from_meta(str(f.get("originalRel") or ""), f, store, allocated)
                if new_rec is not None:
                    new_recs.append(new_rec)
            dmp.unlink(missing_ok=True)
        else:
            for archived in entry.get("rels") or []:
                a_rel = str(archived).replace("\\", "/")
                meta = ix.read_meta(self.recycle_path, a_rel)
                if meta is None:
                    continue
                new_rec = self._restore_from_meta(a_rel, meta, store, allocated)
                if new_rec is not None:
                    new_recs.append(new_rec)
                    ix.delete_meta(self.recycle_path, a_rel)
        if new_recs:
            store.insert_records(new_recs)
            store.commit()
        data["deleted_dirs"].pop(idx)
        self._write_delete(data)
        return dst.name, orig_rel

    def _purge_dir_common(self, rel: str) -> str:
        """永久删除回收站里的目录、镜像缩略图与目录级 meta，写墓碑。"""
        data = self._read_delete()
        idx = next((i for i, d in enumerate(data["deleted_dirs"])
                    if isinstance(d, dict) and str(d.get("rel") or "") == rel), -1)
        if idx < 0:
            raise LookupError("回收站里没有这个目录")
        entry = data["deleted_dirs"][idx]
        src = self._trash_dir_resolve(str(entry.get("trash_rel") or ""))
        trot = self._dir_thumb_root(entry)
        new_style = bool(entry.get("meta_rel") or entry.get("thumb_dir"))
        if src is not None:
            if not new_style:
                prefix = str(entry.get("rel") or rel).rstrip("/")
                for f in src.rglob("*"):
                    if f.is_file():
                        p_rel = f.resolve().relative_to(src.resolve()).as_posix()
                        tp = self._trash_thumb_path(prefix + "/" + p_rel)
                        if tp.is_file():
                            try:
                                tp.unlink()
                            except OSError:
                                pass
                if entry.get("cover_rel"):
                    tp = self._trash_thumb_path(str(entry["cover_rel"]))
                    if tp.is_file():
                        try:
                            tp.unlink()
                        except OSError:
                            pass
            shutil.rmtree(src, ignore_errors=True)
        if new_style:
            if trot is not None and trot.is_dir():
                shutil.rmtree(trot, ignore_errors=True)
            dmp = self._dir_meta_path(entry)
            if dmp is not None:
                dmp.unlink(missing_ok=True)
        else:
            for a_rel in entry.get("rels") or []:
                ix.delete_meta(self.recycle_path, str(a_rel).replace("\\", "/"))
        archived = [str(x).replace("\\", "/") for x in (entry.get("rels") or [])]
        rel = str(entry.get("rel") or rel).rstrip("/")
        purged = set(str(x) for x in data.get("purged", []) if isinstance(x, str))
        purged.add(rel + "/")
        data["purged"] = sorted(purged)
        data["deleted_dirs"].pop(idx)
        self._write_delete(data)
        self._remove_dormant_rels(set(archived) | {rel + "/"})
        self._prune_empty_trash_dirs()
        return str(entry.get("name") or Path(rel).name)

    def api_album_delete(self) -> None:
        """把整个相册目录移入回收站（兼容旧接口，底层走通用目录删除）。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        root_name = self._album_root_name()
        actual = self._find_album_dir(self.photos / root_name, body.get("album"))
        if actual is None:
            self._json_no_store({"ok": False, "error": "相册不存在"}, 404)
            return
        rel = f"{root_name}/{actual}"
        try:
            with self._index_tx():
                name, count = self._delete_dir_common(rel)
        except (ValueError, OSError) as exc:
            self._json_no_store({"ok": False, "error": f"移动相册失败：{exc}"}, 500)
            return
        self._json_no_store({"ok": True, "name": name, "rel": rel, "count": count})

    def api_dir_delete(self) -> None:
        """把任意目录（相册或普通目录）整体移入回收站。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        rel = str(body.get("rel") or "").replace("\\", "/").strip("/")
        if not rel:
            self._json_no_store({"ok": False, "error": "请选择目录"}, 400)
            return
        try:
            with self._index_tx():
                name, count = self._delete_dir_common(rel)
        except ValueError as exc:
            self._json_no_store({"ok": False, "error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json_no_store({"ok": False, "error": f"移动目录失败：{exc}"}, 500)
            return
        self._json_no_store({"ok": True, "name": name, "rel": rel, "count": count})

    def api_album_restore(self) -> None:
        """从回收站恢复整个目录（相册/普通目录通用）。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        rel = str(body.get("rel") or "").replace("\\", "/").strip("/")
        if not rel:
            self._json_no_store({"ok": False, "error": "请选择目录"}, 400)
            return
        try:
            with self._index_tx():
                name, orig_rel = self._restore_dir_common(rel)
        except LookupError as exc:
            self._json_no_store({"ok": False, "error": str(exc)}, 404)
            return
        except FileExistsError as exc:
            self._json_no_store({"ok": False, "error": str(exc)}, 409)
            return
        except (ValueError, OSError) as exc:
            self._json_no_store({"ok": False, "error": f"恢复目录失败：{exc}"}, 500)
            return
        self._json_no_store({"ok": True, "name": name, "rel": orig_rel})

    def api_album_purge(self) -> None:
        """永久删除回收站里的目录，写墓碑防止旧索引里复活。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        rel = str(body.get("rel") or "").replace("\\", "/").strip("/")
        if not rel:
            self._json_no_store({"ok": False, "error": "请选择目录"}, 400)
            return
        try:
            with self._index_tx():
                name = self._purge_dir_common(rel)
        except LookupError as exc:
            self._json_no_store({"ok": False, "error": str(exc)}, 404)
            return
        self._json_no_store({"ok": True, "name": name, "rel": rel})

    def api_album_move(self) -> None:
        """把选中照片移入已存在的相册（albums/<name>/），不新建目录。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        want = body.get("album")
        rels = self._clean_rels(body.get("rels"))
        if not isinstance(want, str) or not want.strip():
            self._json_no_store({"ok": False, "error": "请选择相册"}, 400)
            return
        if not rels:
            self._json_no_store({"ok": False, "error": "没有选中照片"}, 400)
            return
        root_name = self._album_root_name()
        root = self.photos / root_name
        with self._index_tx():
            # 只接受 albums/ 下的直接子目录，按大小写不敏感匹配到磁盘真实名字
            actual = self._find_album_dir(root, want)
            if actual is None:
                self._json_no_store({"ok": False, "error": "相册不存在"}, 404)
                return
            moved, missing = self._move_photos_into_album(root_name, actual, root / actual, rels)
        self._json_no_store({"ok": True, "name": actual, "rel": f"{root_name}/{actual}",
                             "moved": moved, "missing": missing})

    def api_download(self) -> None:
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        body = self._body_json()
        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        ids = list(dict.fromkeys(
            int(x) for x in ids
            if isinstance(x, int) or (isinstance(x, str) and x.isdigit())
        ))[:MAX_BATCH]
        if not ids:
            self._json_no_store({"ok": False, "error": "没有选中照片"})
            return
        try:
            strings = json.loads((self.cache / "strings.json").read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._json_no_store({"ok": False, "error": f"读 strings.json 失败：{exc}"}, 500)
            return
        paths = strings.get("paths") or []
        lives = strings.get("liveVideos") or []
        moves = self._read_moves().get("moves", {})
        # 回收站里的不下载（原图已被移走，本来也读不到）
        trashed = {str(d.get("rel", "")) for d in self._read_delete()["items"] if isinstance(d, dict)}

        tmp = tempfile.NamedTemporaryFile(prefix="pa-zip-", suffix=".zip",
                                          dir=str(self.data), delete=False)
        tmp_path = Path(tmp.name)
        added = 0
        total = 0
        skipped: list[str] = []
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
                for rid in ids:
                    if rid < 0 or rid >= len(paths):
                        continue
                    rel = str(paths[rid] or "")
                    real_rel = moves.get(rel, rel)
                    src = self._safe_rel(real_rel) if real_rel and rel not in trashed else None
                    if not src or not src.is_file():
                        skipped.append(rel)
                        continue
                    if total + src.stat().st_size > MAX_ZIP_BYTES:
                        skipped.append(f"{rel} (超过 {MAX_ZIP_BYTES // 1024**3} GB 上限)")
                        continue
                    zf.write(src, arcname=rel)
                    total += src.stat().st_size
                    added += 1
                    # 动态照片把配对视频一起打包
                    if rid < len(lives) and lives[rid]:
                        extra_rel = moves.get(str(lives[rid]), str(lives[rid]))
                        extra = self._safe_rel(extra_rel)
                        if extra and extra.is_file() and total + extra.stat().st_size <= MAX_ZIP_BYTES:
                            zf.write(extra, arcname=extra_rel.replace("\\", "/"))
                            total += extra.stat().st_size
            tmp.flush()
            tmp.close()
            if added == 0:
                self._json_no_store({"ok": False, "error": "没有可下载的原图", "skipped": skipped})
                return
            size = tmp_path.stat().st_size
            name = "TimeEcho_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".zip"
            quoted = urllib.parse.quote(name)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with tmp_path.open("rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 1024 * 256)
        except Exception as exc:  # noqa: BLE001
            try:
                self._json_no_store({"ok": False, "error": f"打包失败：{exc}"}, 500)
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:  # noqa: BLE001
                pass

    def _json_no_store(self, obj: dict, code: int = 200, extra: list | None = None) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        routes = {
            "/api/admin/session": self.api_session,
            "/api/admin/login": self.api_login,
            "/api/admin/logout": self.api_logout,
            "/api/admin/recycle": self.api_recycle,
            "/api/admin/restore": self.api_restore,
            "/api/admin/purge": self.api_purge,
            "/api/admin/trash-empty": self.api_trash_empty,
            "/api/admin/cover": self.api_cover,
            "/api/admin/album-create": self.api_album_create,
            "/api/admin/dir-create": self.api_dir_create,
            "/api/admin/album-move": self.api_album_move,
            "/api/admin/album-delete": self.api_album_delete,
            "/api/admin/dir-delete": self.api_dir_delete,
            "/api/admin/album-restore": self.api_album_restore,
            "/api/admin/album-purge": self.api_album_purge,
            "/api/admin/download": self.api_download,
            "/api/favorites": self.api_favorites_set,
            "/api/admin/private": self.api_private_set,
            "/api/tools/start": self.api_tools_start,
            "/api/tools/cancel": self.api_tools_cancel,
            "/api/tools/transcode-start": self.api_transcode_start,
            "/api/tools/transcode-cancel": self.api_transcode_cancel,
            "/api/tools/backup-scan": self.api_backup_scan,
            "/api/tools/backup-cancel": self.api_backup_cancel,
            "/api/tools/backup-move": self.api_backup_move,
            "/api/tools/backup-export": self.api_backup_export,
            "/api/tools/classify-start": self.api_classify_start,
            "/api/tools/classify-cancel": self.api_classify_cancel,
            "/api/tools/install-deps-start": self.api_install_deps_start,
            "/api/tools/download-model-start": self.api_download_model_start,
            "/api/tools/setup-cancel": self.api_setup_cancel,
            "/api/admin/upload-file": self.api_upload_file,
            "/api/admin/upload-start": self.api_upload_start,
            "/api/admin/upload-cancel": self.api_upload_cancel,
        }
        fn = routes.get(path)
        if fn is None:
            self.send_error(404)
            return
        try:
            fn()
        except IndexLockBusy:
            self._json_no_store({
                "ok": False,
                "error": "相册生成或其他管理操作进行中，请稍后重试",
            }, 409)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            try:
                self._json_no_store({"ok": False, "error": f"操作失败：{type(exc).__name__}: {exc}"}, 500)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # ---------- 收藏（持久化到 .albumdata/favorites.txt） ----------
    def _favorites_read(self) -> list[str]:
        """读收藏清单：每行一个稳定 rel，忽略空行/注释，按首次出现去重。"""
        try:
            lines = self.favorites_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        out: list[str] = []
        seen: set[str] = set()
        for line in lines:
            rel = line.strip().replace("\\", "/")
            if not rel or rel.startswith("#") or rel in seen:
                continue
            seen.add(rel)
            out.append(rel)
        return out

    def _favorites_write(self, rels: list[str]) -> None:
        """原子写回；Windows 下并行读偶发占用，重试几次。"""
        payload = "".join(r + "\n" for r in rels)
        for i in range(40):
            tmp = self.favorites_path.with_name(
                f"{self.favorites_path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.favorites_path)
                return
            except PermissionError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                time.sleep(0.05)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        raise OSError("favorites.txt 被占用，写入失败")

    def api_favorites_get(self) -> None:
        with _FAV_LOCK:
            rels = self._favorites_read()
        self._json_no_store({"ok": True, "rels": rels})

    def api_favorites_set(self) -> None:
        body = self._body_json()
        rel = body.get("rel")
        add = body.get("add")
        if not isinstance(rel, str) or not isinstance(add, bool):
            self._json_no_store({"ok": False, "error": "参数错误"}, 400)
            return
        rel = rel.strip().replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/") or rel.startswith("/"):
            self._json_no_store({"ok": False, "error": "收藏路径不合法"}, 400)
            return
        with _FAV_LOCK, IndexLock(self.data):
            rels = self._favorites_read()
            if add and rel not in rels:
                rels.append(rel)
            elif not add and rel in rels:
                rels.remove(rel)
            self._favorites_write(rels)
        self._json_no_store({"ok": True, "rels": rels})

    # ---------- 隐藏照片（private.txt：只记 rel，不改原图位置与索引） ----------
    def _private_read(self, moves: dict | None = None) -> list[str]:
        """每行一个稳定 rel；按 moves 链归一，去重，非法路径忽略。"""
        try:
            lines = self.private_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        if moves is None:
            moves = self._read_moves().get("moves", {})
        out: list[str] = []
        seen: set[str] = set()
        for line in lines:
            rel = line.strip().replace("\\", "/").lstrip("/")
            if not rel or rel.startswith("#") or ".." in rel.split("/"):
                continue
            rel = canonical_rel(rel, moves)
            if rel and rel not in seen:
                seen.add(rel)
                out.append(rel)
        return out

    def _private_write(self, rels: list[str]) -> None:
        """原子写回；Windows 下并行读偶发占用，重试几次。"""
        payload = "".join(r + "\n" for r in rels)
        for i in range(40):
            tmp = self.private_path.with_name(
                f"{self.private_path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.private_path)
                return
            except PermissionError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                time.sleep(0.05)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        raise OSError("private.txt 被占用，写入失败")

    def api_private_get(self) -> None:
        """供前端过滤用：只返回 rel 清单，不含任何照片元数据；隐藏/取消隐藏与管理入口仍需管理模式。"""
        with _PRIVATE_LOCK:
            rels = self._private_read()
        self._json_no_store({"ok": True, "rels": rels})

    def api_private_set(self) -> None:
        """管理模式批量隐藏 / 取消隐藏；只改 .albumdata/private.txt。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        add = body.get("add")
        if not isinstance(add, bool):
            self._json_no_store({"ok": False, "error": "参数错误"}, 400)
            return
        raw = body.get("rels") if isinstance(body.get("rels"), list) else []
        if not raw and isinstance(body.get("rel"), str):
            raw = [body["rel"]]
        rels = [str(x).strip().replace("\\", "/").lstrip("/") for x in raw if isinstance(x, str)][:MAX_BATCH]
        if not rels:
            self._json_no_store({"ok": False, "error": "没有选中照片"}, 400)
            return
        if any(".." in r.split("/") or not r for r in rels):
            self._json_no_store({"ok": False, "error": "照片路径不合法"}, 400)
            return
        with _PRIVATE_LOCK, IndexLock(self.data):
            moves = self._read_moves().get("moves", {})
            want = list(dict.fromkeys(canonical_rel(r, moves) for r in rels))
            cur = self._private_read(moves)
            s = set(cur)
            if add:
                s.update(want)
            else:
                s.difference_update(want)
            new_rels = [r for r in cur if r in s] + [r for r in want if add and r not in cur]
            self._private_write(new_rels)
        self._json_no_store({"ok": True, "rels": new_rels, "changed": len(want)})

    def is_admin(self) -> bool:
        raw = self.headers.get("Cookie", "")
        token = ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == ADMIN_COOKIE:
                token = v
                break
        if not token or "." not in token:
            return False
        exp_s, sig = token.split(".", 1)
        try:
            exp = int(exp_s)
        except ValueError:
            return False
        if exp < int(time.time()):
            return False
        admin = self._admin()
        if not admin:
            return False
        return _verify_token(admin, exp_s, sig)

    def _set_admin_cookie(self) -> None:
        admin = self._admin()
        exp = int(time.time()) + SESSION_HOURS * 3600
        exp_s = str(exp)
        sig = _token_sig(admin, exp_s)
        self._json_no_store({"ok": True, "hours": SESSION_HOURS}, extra=[
            ("Set-Cookie", f"{ADMIN_COOKIE}={exp_s}.{sig}; Path=/; "
                           f"Max-Age={SESSION_HOURS * 3600}; HttpOnly; SameSite=Lax"),
        ])


    # ---------- 相册生成工具 ----------
    def _tools_authorized(self) -> bool:
        # 没有设置管理密码时工具页开放（否则会死锁：没密码进不了页面设密码）。
        # 已设置密码后，所有工具接口都需要管理模式 Cookie。
        return (not self._admin_enabled()) or self.is_admin()

    def _tools_denied(self) -> None:
        self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)

    def tools_capabilities_payload(self) -> bytes:
        here = Path(__file__).resolve().parent
        generator = here / "gen_album.py"
        password_script = here / "initalbum.py"
        cfg: dict = {}
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
        try:
            workers = int((cfg.get("performance") or {}).get("max_workers") or 8)
        except Exception:  # noqa: BLE001
            workers = 8
        obj = {
            "ok": True,
            "os": platform.system(),
            "windows": os.name == "nt",
            "enabled": os.name == "nt" and generator.is_file(),
            "generator": str(generator),
            "passwordScript": str(password_script),
            "source": str(self.photos),
            "rawSource": _configured_raw_source(),
            "workers": workers,
            "cpuCores": os.cpu_count() or 1,
            "adminEnabled": self._admin_enabled(),
            "authed": self.is_admin(),
            "transcodeEnabled": os.name == "nt" and (here / "media_transcode.py").is_file()
                                and (here / "tools.json").is_file() and (here / "bin").is_dir(),
            "uploadEnabled": os.name == "nt" and (here / "media_transcode.py").is_file()
                             and (here / "upload_worker.py").is_file()
                             and (here / "tools.json").is_file() and (here / "bin").is_dir(),
            "classifyEnabled": os.name == "nt" and (here / "ai_classify.py").is_file()
                               and (here / "tags.json").is_file(),
            "depsReady": _classify_python(here)[1],
            "modelReady": _model_ready(here),
            "version": "0.1.2",
        }
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def tools_transcode_config_payload(self) -> bytes:
        """读取 tools.json，返回图片/视频的质量参数名与默认值。

        编码器的质量参数名（CRF / QUALITY / QP / CQ）和默认值完全由 tools.json
        的 template_parameters 决定；前端据此切换标签和默认值，不在 JS 里写死。
        """
        here = Path(__file__).resolve().parent
        cfg: dict = {}
        cfg_file = here / "tools.json"
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass

        def quality_of(params: dict) -> dict:
            # 优先识别常见质量键，否则取第一个模板参数；名字与默认值都来自配置。
            preferred = ("CRF", "QUALITY", "QP", "CQ", "Q")
            tpl = params.get("template_parameters") or {}
            name = next((k for k in preferred if k in tpl), None)
            if name is None and tpl:
                name = next(iter(tpl))
            if name is None:
                return {"name": "", "default": None}
            return {"name": name, "default": tpl[name]}

        tools = cfg.get("tools") or {}
        image_tools = []
        for name, spec in tools.items():
            if (spec.get("category") or "") != "image":
                continue
            q = quality_of(spec)
            image_tools.append({
                "name": name,
                "priority": spec.get("priority", 999),
                "formats": list(spec.get("format") or []),
                "quality": q,
            })
        image_tools.sort(key=lambda t: t["priority"])
        image_q = image_tools[0]["quality"] if image_tools else {"name": "QUALITY", "default": 85}

        def speed_default(mode: dict, param: str) -> str:
            for row in mode.get("parameters") or []:
                for i in range(len(row) - 1):
                    if row[i] == param:
                        return str(row[i + 1])
            return ""

        video_modes = []
        ffmpeg = tools.get("ffmpeg") or {}
        modes = ffmpeg.get("modes") or {}
        for mode_id, mode in modes.items():
            q = quality_of(mode)
            sp = mode.get("speed_param") or ""
            video_modes.append({
                "id": mode_id,
                "quality": q,
                "speedParam": sp,
                "speedDefault": speed_default(mode, sp) if sp else "",
                "speedMap": mode.get("speed_map") or {},
            })
        plist = _pick_photo_list(self.data)
        obj = {
            "ok": True,
            "imageExt": cfg.get("ImageOutputExt") or ".avif",
            "videoExt": cfg.get("VideoOutputExt") or ".venc.mp4",
            "imageQuality": image_q,
            "imageTools": image_tools,
            "videoModes": video_modes,
            "detectedEncoder": _video_encoder_detected(),
            "photoList": ({k: plist[k] for k in ("name", "count", "mapped", "generatedAt", "srcRoot")}
                          if plist else None),
        }
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def tools_browse_payload(self, raw: str) -> bytes:
        """列本机目录（只读）：只返回子目录名与路径，绝不返回文件内容。

        供「批量压缩转码工具」选择源目录或输出目录；只返回目录，不返回文件。
        """
        cur: Path | None = None
        if raw:
            try:
                cur = Path(raw).expanduser().resolve()
            except OSError:  # noqa: BLE001
                cur = Path(raw).expanduser()
        drives: list[str] = []
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                root = Path(f"{letter}:\\")
                if root.exists():
                    drives.append(str(root))
            start = cur if (cur is not None and cur.is_dir()) else None
        else:
            start = cur if (cur is not None and cur.is_dir()) else Path("/")
        dirs: list[dict] = []
        error = ""
        if start is not None:
            try:
                for child in sorted(start.iterdir(), key=lambda p: p.name.lower()):
                    try:
                        if child.is_dir():
                            dirs.append({"name": child.name, "path": str(child)})
                    except OSError:  # noqa: BLE001
                        pass
            except OSError as e:  # noqa: BLE001
                error = f"无法读取目录：{e}"
        parent = ""
        if start is not None and start.parent != start:
            parent = str(start.parent)
        obj = {
            "ok": not error,
            "error": error,
            "current": str(start) if start is not None else "",
            "parent": parent,
            "drives": drives,
            "dirs": dirs,
            "windows": os.name == "nt",
        }
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def api_transcode_start(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        here = Path(__file__).resolve().parent
        script = here / "media_transcode.py"
        if not (os.name == "nt" and script.is_file()
                and (here / "tools.json").is_file() and (here / "bin").is_dir()):
            self._json_no_store({"ok": False, "error": "当前服务端不具备转码环境（需 Windows + 脚本 + bin）"}, code=403)
            return
        body = self._body_json()
        raw_src = str(body.get("source") or "").strip() or _configured_raw_source()
        if not raw_src:
            self._json_no_store({"ok": False, "error": "请先选择 RAW 源目录"}, code=400)
            return
        try:
            source = Path(raw_src).expanduser().resolve()
        except OSError:
            self._json_no_store({"ok": False, "error": "源目录路径无效"}, code=400)
            return
        if not source.is_dir():
            self._json_no_store({"ok": False, "error": f"源目录不存在：{source}"}, code=400)
            return
        # 输出目录默认相册目录；管理员可以改成任意存在的本机目录（如电视剧/课件目录）。
        raw_dst = str(body.get("destination") or "").strip()
        if raw_dst:
            try:
                dst = Path(raw_dst).expanduser().resolve()
            except OSError:
                self._json_no_store({"ok": False, "error": "输出目录路径无效"}, code=400)
                return
            if not dst.is_dir():
                self._json_no_store({"ok": False, "error": f"输出目录不存在：{dst}"}, code=400)
                return
        else:
            dst = self.photos
        if not dst.is_dir():
            self._json_no_store({"ok": False, "error": f"配置的相册目录不存在：{dst}"}, code=400)
            return
        if source == dst:
            self._json_no_store({"ok": False, "error": "源目录与输出目录相同，请先选择其他目录"}, code=400)
            return

        kind = str(body.get("kind") or "all")
        command = {"all": "all", "image": "img", "video": "video"}.get(kind)
        if not command:
            self._json_no_store({"ok": False, "error": "处理类型无效"}, code=400)
            return
        encoder = str(body.get("encoder") or "auto")
        if encoder not in ("auto", "cpu", "qsv", "nvenc", "vcn"):
            encoder = "auto"

        def _q(value, lo, hi):
            try:
                n = int(value)
            except Exception:  # noqa: BLE001
                return None
            return n if lo <= n <= hi else None

        image_q = _q(body.get("imageQuality"), 1, 100)
        video_q = _q(body.get("videoQuality"), 0, 51)
        video_speed = str(body.get("videoSpeed") or "").strip()
        if video_speed not in ("fast", "normal", "slow"):
            video_speed = ""
        try:
            cfg_raw = json.loads((here / "tools.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cfg_raw = {}
        image_names = {
            name for name, spec in (cfg_raw.get("tools") or {}).items()
            if (spec.get("category") or "") == "image"
        }
        image_qualities: dict = {}
        raw_iq = body.get("imageQualities")
        if isinstance(raw_iq, dict):
            for name, value in raw_iq.items():
                if not isinstance(name, str) or name.strip() not in image_names:
                    self._json_no_store({"ok": False, "error": f"未知图片工具：{name}"}, code=400)
                    return
                q = _q(value, 1, 100)
                if q is None:
                    self._json_no_store({"ok": False, "error": f"图片质量需在 1..100：{name}"}, code=400)
                    return
                image_qualities[name.strip()] = q
        show_details = bool(body.get("showDetails"))
        # 默认勾选「跳过已存在的产物」：只有用户显式取消勾选才传 --overwrite。
        skip_existing = True if body.get("skipExisting") is None else bool(body.get("skipExisting"))
        try:
            workers = int(body.get("workers") or 0)
        except Exception:  # noqa: BLE001
            workers = 0
        if workers < 1:
            workers = _cpu_half_workers()
        workers = max(1, min(os.cpu_count() or 1, workers))

        # .albumdata 里有用户主动放入的文件列表时，每次启动都重新读取最新列表，
        # 只压缩列表里的源文件；是否覆盖已有产物由页面「跳过已存在的产物」决定。
        photo_list = _pick_photo_list(self.data, refresh=True)
        list_file = None
        if photo_list:
            tools_dir = self.cache / "tools"
            tools_dir.mkdir(parents=True, exist_ok=True)
            list_file = tools_dir / "compress_selected_list.txt"
            with list_file.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh, lineterminator="\n")
                for it in photo_list["items"]:
                    w.writerow([it["source_rel"], it.get("album_rel") or ""])

        with _TOOLS_LOCK:
            proc = _TRANS_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_no_store({"ok": False, "error": "已有转码任务在运行"}, code=409)
                return
            # 记录写进用户选的目标输出目录，产物与记录同处；每个目录只留最后一次。
            status_path, events_path, log_path = _transcode_paths(dst)
            cmd = [sys.executable, str(script), command, str(source), str(dst),
                   "--yes", "--no-pause", "--quiet",
                   "--mode", "list" if list_file else "all",
                   "--workers", str(workers),
                   "--encoder", encoder,
                   "--progress-jsonl", str(events_path),
                   "--progress-status", str(status_path)]
            if list_file:
                cmd += ["--list-file", str(list_file)]
            if not skip_existing:
                cmd += ["--overwrite"]
            if image_qualities:
                for name, q in image_qualities.items():
                    cmd += ["--image-quality-tool", f"{name}={q}"]
            elif image_q is not None:
                cmd += ["--image-quality", str(image_q)]
            if video_q is not None:
                cmd += ["--video-quality", str(video_q)]
            if video_speed:
                cmd += ["--video-speed", video_speed]
            if show_details:
                cmd += ["--show-details"]
            # 脚本自己写状态快照；这里先落一个 starting，前端立刻能看到。
            # started 回传给前端存 localStorage，重开页面时用它认出「自己的上次任务」。
            job_started = time.time()
            _atomic_json(status_path, {
                "version": 1, "state": "starting", "phase": "scan",
                "done": 0, "total": 0, "success": 0, "failed": 0,
                "cancelled": 0, "images": 0, "videos": 0,
                "src_bytes": 0, "out_bytes": 0, "saved": 0, "ratio": 0,
                "speed": 0, "eta": 0, "elapsed": 0, "current": {},
                "started": job_started, "finished": None,
            })
            log = open(log_path, "ab", buffering=0)
            kwargs = dict(cwd=str(here), stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT)
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(cmd, **kwargs)
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"启动失败：{exc}"}, code=500)
                return
            finally:
                log.close()
            # 用户已执行一次照片压缩：把这次的 RAW 源目录记进配置，供备份校验/修复复用
            _remember_raw_source(source)
            _TRANS_JOB.update(proc=proc, status_path=status_path,
                              events_path=events_path, log_path=log_path,
                              source=str(source), dst=str(dst),
                              finalized=False, cmd=cmd)
        self._json_no_store({"ok": True, "pid": proc.pid,
                             "source": str(source), "dst": str(dst),
                             "started": job_started,
                             "imageQualities": image_qualities,
                             "showDetails": show_details,
                             "photoList": ({k: photo_list[k] for k in ("name", "count")}
                                           if photo_list else None)})

    def api_transcode_cancel(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        with _TOOLS_LOCK:
            proc = _TRANS_JOB.get("proc")
            status_path = _TRANS_JOB.get("status_path")
            if proc is None or proc.poll() is not None:
                self._json_no_store({"ok": False, "error": "当前没有运行中的转码任务"}, code=400)
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:  # noqa: BLE001
                    proc.terminate()
            status = _read_json(status_path, {"version": 1})
            status.update(state="cancelled", phase="已停止", finished=time.time(),
                          message="用户已停止")
            if status_path:
                _atomic_json(status_path, status)
        self._json_no_store({"ok": True})

    def transcode_status_payload(self) -> bytes:
        with _TOOLS_LOCK:
            proc = _TRANS_JOB.get("proc")
            status_path = _TRANS_JOB.get("status_path")
            events_path = _TRANS_JOB.get("events_path")
            running = proc is not None and proc.poll() is None
            finalized = _TRANS_JOB.get("finalized")
        status = _read_json(status_path, {
            "version": 1, "state": "idle", "phase": "", "message": "",
            "done": 0, "total": 0, "success": 0, "failed": 0,
            "cancelled": 0, "images": 0, "videos": 0,
            "src_bytes": 0, "out_bytes": 0, "saved": 0, "ratio": 0,
            "speed": 0, "eta": 0, "elapsed": 0, "current": {},
            "started": None, "finished": None,
        })
        if proc is not None and not running and not finalized:
            rc = proc.returncode
            if rc not in (0, 130) and status.get("state") in ("starting", "running", "done"):
                status.update(state="error", phase="失败",
                              message=f"转码进程退出码 {rc}", finished=time.time())
                if status_path:
                    _atomic_json(status_path, status)
            with _TOOLS_LOCK:
                _TRANS_JOB["finalized"] = True
        status["running"] = running
        obj = {"ok": True, "status": status,
               "events": _tail_lines(events_path, limit=200),
               "files": _tail_events(events_path, 200, {"file"}),
               "notes": _tail_events(events_path, 200, {"note"}),
               "cmd": _TRANS_JOB.get("cmd"),
               "log": str(_TRANS_JOB.get("log_path") or "")}
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    # ---------- 网页上传（仅 Windows） ----------
    def _upload_paths(self, batch: str) -> tuple[Path, Path, Path, Path]:
        tools = self.cache / "tools"
        root = tools / "upload-staging"
        return (tools / "upload-status.json", root,
                root / batch, root / f"{batch}.json")

    @staticmethod
    def _upload_rel_valid(rel: str) -> bool:
        rel = str(rel or "").replace("\\", "/").lstrip("/")
        if not rel or len(rel) > 240 or "\x00" in rel:
            return False
        parts = rel.split("/")
        if len(parts) > 12:
            return False
        for seg in parts:
            if not seg or seg in (".", "..") or re.search(r'[<>:"|?*\x00-\x1f]', seg):
                return False
        return bool(_UPLOAD_EXT.search(parts[-1]))

    @staticmethod
    def _upload_kind(rel: str) -> str:
        return "video" if _UPLOAD_VID_EXT.search(str(rel)) else "image"

    @staticmethod
    def _upload_has_marker(path: Path) -> bool:
        """浏览器可显示 + TimeEcho:Transcoded=true -> 跳过转码。"""
        try:
            import te_metadata as tmd
            here = Path(__file__).resolve().parent
            kind = "video" if _UPLOAD_VID_EXT.search(path.name) else "image"
            probe = str(here / "bin" / "ffprobe.exe") if kind == "video" else ""
            return tmd.is_transcoded_displayable(path, kind, probe)
        except Exception:  # noqa: BLE001
            return False

    def _upload_enabled(self) -> bool:
        here = Path(__file__).resolve().parent
        return (os.name == "nt" and (here / "media_transcode.py").is_file()
                and (here / "upload_worker.py").is_file()
                and (here / "tools.json").is_file() and (here / "bin").is_dir())

    def api_upload_file(self) -> None:
        """接收单个上传文件（原始字节流），分块写入 staging，不整文件入内存。"""
        if not self._tools_authorized():
            self._tools_denied()
            return
        if not self._upload_enabled():
            self._json_no_store({"ok": False, "error": "上传仅支持 Windows 服务端"}, code=403)
            return
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        batch = (qs.get("batch") or [""])[0]
        rel = (qs.get("rel") or [""])[0].replace("\\", "/").lstrip("/")
        if not _UPLOAD_BATCH_RE.match(batch) or not self._upload_rel_valid(rel):
            self._json_no_store({"ok": False, "error": "非法文件路径或类型"}, code=400)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = -1
        if size <= 0 or size > _UPLOAD_MAX_FILE:
            self._json_no_store({"ok": False, "error": "文件为空或超过 4GB 限制"}, code=413)
            return
        _status, _root, staging, _manifest = self._upload_paths(batch)
        try:
            dst = safe_child(staging, rel)
        except PathTraversal:
            self._json_no_store({"ok": False, "error": "非法相对路径"}, code=403)
            return
        try:
            existing = _dir_size_bytes(staging) if staging.is_dir() else 0
            if existing + size > _UPLOAD_MAX_BATCH:
                self._json_no_store({"ok": False, "error": "单批次超过 8GB 限制"}, code=413)
                return
            dst.parent.mkdir(parents=True, exist_ok=True)
            left = size
            with open(dst, "wb") as fh:
                while left > 0:
                    chunk = self.rfile.read(min(1024 * 1024, left))
                    if not chunk:
                        raise OSError("上传连接提前中断")
                    fh.write(chunk)
                    left -= len(chunk)
        except (OSError, PathTraversal) as exc:
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass
            self._json_no_store({"ok": False, "error": f"写入暂存失败：{exc}"}, code=500)
            return
        self._json_no_store({"ok": True, "rel": rel, "size": size})

    def api_upload_start(self) -> None:
        """校验暂存与目标目录，落清单并拉起 upload_worker.py。"""
        if not self._tools_authorized():
            self._tools_denied()
            return
        if not self._upload_enabled():
            self._json_no_store({"ok": False, "error": "上传仅支持 Windows 服务端"}, code=403)
            return
        body = self._body_json()
        batch = str(body.get("batch") or "").strip()
        target = str(body.get("target") or "").replace("\\", "/").strip("/")
        # 与批量压缩转码工具同一个 workers 限制：检测到多少逻辑核心就用一半（至少 1）
        try:
            workers = int(body.get("workers") or 0)
        except (TypeError, ValueError):
            workers = 0
        cores = os.cpu_count() or 1
        workers = max(1, min(cores, workers or _cpu_half_workers()))
        if not _UPLOAD_BATCH_RE.match(batch):
            self._json_no_store({"ok": False, "error": "非法批次号"}, code=400)
            return
        status_path, _root, staging, manifest_path = self._upload_paths(batch)
        if not staging.is_dir():
            self._json_no_store({"ok": False, "error": "暂存为空，请先选择文件"}, code=400)
            return
        with _UPLOAD_LOCK:
            proc = _UPLOAD_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_no_store({"ok": False, "error": "已有上传处理任务在运行"}, code=409)
                return
        # 目标必须是照片根下已存在的真实目录，且不得落在内部目录。
        if target:
            tparts = target.split("/")
            if any(p in (".", "..", ".albumdata", ".cache") for p in tparts):
                self._json_no_store({"ok": False, "error": "非法目标目录"}, code=400)
                return
            tpath = self._safe_rel(target)
            if tpath is None or not tpath.is_dir():
                self._json_no_store({"ok": False, "error": f"目标目录不存在：{target}"}, code=400)
                return
        try:
            tcfg = json.loads((Path(__file__).resolve().parent / "tools.json").read_text(encoding="utf-8"))
            image_ext = str(tcfg.get("ImageOutputExt") or ".avif").lower()
            video_ext = str(tcfg.get("VideoOutputExt") or ".venc.mp4").lower()
        except Exception:  # noqa: BLE001
            image_ext, video_ext = ".avif", ".venc.mp4"
        files: list[dict] = []
        for fp in sorted(staging.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(staging).as_posix()
            if not self._upload_rel_valid(rel):
                self._json_no_store({"ok": False, "error": f"暂存中存在不支持的文件：{rel}"}, code=400)
                return
            kind = self._upload_kind(rel)
            # 带 TimeEcho 标记且可显示的文件保留原文件名，不换后缀
            keep = self._upload_has_marker(fp)
            ext = video_ext if kind == "video" else image_ext
            out_rel = (target + "/" if target else "") + (
                rel if keep else str(Path(rel).with_name(Path(rel).stem + ext)))
            pre = self._safe_rel(out_rel)
            files.append({
                "rel": rel, "size": fp.stat().st_size, "kind": kind,
                "pre_existed": bool(pre is not None and pre.is_file()),
            })
        if not files:
            self._json_no_store({"ok": False, "error": "暂存目录没有文件"}, code=400)
            return
        started = time.time()
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_json(manifest_path, {"version": 1, "batch": batch, "target": target,
                                     "created": started, "files": files})
        _atomic_json(status_path, {
            "version": 1, "state": "starting", "stage": 1, "stage_name": "转码",
            "done": 0, "total": len(files), "added": 0, "skipped": 0, "failed": 0,
            "started": started, "finished": None, "ts": started,
            "batch": batch, "target": target, "workers": workers,
            "error": "", "files": [], "notes": [],
        })
        here = Path(__file__).resolve().parent
        classify_py, _ready = _classify_python(here)
        cmd = [sys.executable, "-u", str(here / "upload_worker.py"),
               "--source", str(self.photos), "--project", str(here),
               "--batch", batch, "--target", target,
               "--status", str(status_path), "--config", str(self.config_path),
               "--classify-python", classify_py, "--workers", str(workers)]
        try:
            with open(self.cache / "tools" / "upload.log", "a", encoding="utf-8") as log:
                proc = subprocess.Popen(cmd, cwd=str(here), stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            self._json_no_store({"ok": False, "error": f"启动处理进程失败：{exc}"}, code=500)
            return
        with _UPLOAD_LOCK:
            _UPLOAD_JOB.update(proc=proc, status_path=status_path,
                               batch=batch, started=started, finalized=False)
        self._json_no_store({"ok": True, "started": started, "pid": proc.pid,
                             "total": len(files), "target": target, "batch": batch})

    def api_upload_cancel(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        with _UPLOAD_LOCK:
            proc = _UPLOAD_JOB.get("proc")
            status_path = _UPLOAD_JOB.get("status_path")
            batch = _UPLOAD_JOB.get("batch")
            if proc is None or proc.poll() is not None:
                self._json_no_store({"ok": False, "error": "当前没有运行中的上传任务"}, code=400)
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:  # noqa: BLE001
                    proc.terminate()
            if status_path:
                st = _read_json(status_path, {"version": 1, "batch": batch})
                st.update(state="cancelled", finished=time.time(), ts=time.time(),
                          error="用户已停止，暂存已保留可重试")
                _atomic_json(status_path, st)
            _UPLOAD_JOB["finalized"] = True
        self._json_no_store({"ok": True})

    def upload_status_payload(self) -> bytes:
        with _UPLOAD_LOCK:
            proc = _UPLOAD_JOB.get("proc")
            status_path = _UPLOAD_JOB.get("status_path")
            running_proc = proc is not None and proc.poll() is None
        status = _read_json(status_path, {
            "version": 1, "state": "idle", "stage": 0, "stage_name": "",
            "done": 0, "total": 0, "added": 0, "skipped": 0, "failed": 0,
            "started": None, "finished": None, "ts": 0, "error": "",
            "files": [], "notes": [],
        })
        fresh = (time.time() - float(status.get("ts") or 0)) < 15
        running = running_proc or (status.get("state") in ("starting", "running") and fresh)
        if proc is not None and not running_proc and not _UPLOAD_JOB.get("finalized"):
            rc = proc.returncode
            if rc not in (0, 130) and status.get("state") in ("starting", "running"):
                status.update(state="error", error=f"上传进程退出码 {rc}",
                              finished=time.time(), ts=time.time())
                if status_path:
                    _atomic_json(status_path, status)
            with _UPLOAD_LOCK:
                _UPLOAD_JOB["finalized"] = True
        status["running"] = running
        return json.dumps({"ok": True, "status": status, "running": running},
                          ensure_ascii=False).encode("utf-8")

    # ---------- AI 图片分类工具 ----------
    def api_classify_start(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        here = Path(__file__).resolve().parent
        if not (os.name == "nt" and (here / "ai_classify.py").is_file()):
            self._json_no_store({"ok": False, "error": "当前服务端不是 Windows 或缺少 ai_classify.py"}, code=403)
            return
        source = self.photos
        if not source.is_dir():
            self._json_no_store({"ok": False, "error": f"配置的相册目录不存在：{source}"}, code=400)
            return
        body = self._body_json()
        full = bool(body.get("full"))
        try:
            batch_size = max(1, int(body.get("batchSize") or 16))
        except Exception:  # noqa: BLE001
            batch_size = 16
        max_threads = os.cpu_count() or 1
        default_threads = max(1, max_threads // 2)
        try:
            # ONNX intra_op 线程数；1..全部逻辑核心，页面默认取一半。
            threads = max(1, min(max_threads, int(body.get("threads") or default_threads)))
        except Exception:  # noqa: BLE001
            threads = default_threads

        exe, deps_ready = _classify_python(here)
        if not deps_ready:
            self._json_no_store({"ok": False, "error":
                "分类依赖未就绪：请在上方「运行环境」点击「安装依赖」和「下载模型」。"}, code=412)
            return
        if not _model_ready(here):
            self._json_no_store({"ok": False, "error":
                "AI 模型未就绪：请在上方「运行环境」点击「下载模型」。"}, code=412)
            return

        with _CLASSIFY_LOCK:
            proc = _CLASSIFY_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_no_store({"ok": False, "error": "已有分类任务在运行"}, code=409)
                return
            status_path, events_path, log_path = _classify_paths(source)
            try:
                events_path.write_text("", encoding="utf-8")
            except OSError:
                pass
            cmd = [exe, str(here / "ai_classify.py"),
                   "--source", str(source),
                   "--tags", str(here / "tags.json"),
                   "--progress-jsonl", str(events_path),
                   "--status", str(status_path),
                   "--batch-size", str(batch_size),
                   "--threads", str(threads)]
            if full:
                cmd.append("--full")
            log = open(log_path, "ab", buffering=0)
            kwargs = dict(cwd=str(here), stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT)
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(cmd, **kwargs)
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"启动失败：{exc}"}, code=500)
                return
            finally:
                log.close()
            # 回传给前端存 localStorage：重开页面时用 started 认出「自己的上次任务」。
            job_started = time.time()
            _atomic_json(status_path, {
                "version": 1, "state": "starting", "stage": "启动",
                "pid": proc.pid, "started": job_started, "finished": None,
                "source": str(source), "full": full, "batchSize": batch_size, "threads": threads,
                "done": 0, "cached": 0, "failed": 0, "total": 0,
                "progress": 0, "speed": 0, "eta": 0,
                "message": "正在启动分类器…",
            })
            _CLASSIFY_JOB.update(proc=proc, status_path=status_path, events_path=events_path,
                                 log_path=log_path, source=source, finalized=False)
        self._json_no_store({"ok": True, "pid": proc.pid, "started": job_started})

    def api_classify_cancel(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        with _CLASSIFY_LOCK:
            proc = _CLASSIFY_JOB.get("proc")
            status_path = _CLASSIFY_JOB.get("status_path")
            if proc is None or proc.poll() is not None:
                self._json_no_store({"ok": False, "error": "当前没有运行中的分类任务"}, code=409)
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except OSError:
                    proc.terminate()
            status = _read_json(status_path, {"version": 1})
            status.update(state="cancelled", stage="已停止", finished=time.time(),
                          message="已停止；已完成清单保留，下次增量续跑")
            if status_path:
                _atomic_json(status_path, status)
        self._json_no_store({"ok": True})

    def classify_status_payload(self) -> bytes:
        if not self._tools_authorized():
            return json.dumps({"ok": False, "error": "需要管理模式密码"}, ensure_ascii=False).encode("utf-8")
        with _CLASSIFY_LOCK:
            proc = _CLASSIFY_JOB.get("proc")
            status_path = _CLASSIFY_JOB.get("status_path")
            events_path = _CLASSIFY_JOB.get("events_path")
            proc_running = proc is not None and proc.poll() is None
            finalized = _CLASSIFY_JOB.get("finalized")
        # 状态/进度文件始终从目标目录读：服务重启后内存作业槽丢了，页面仍能看到
        # 最后一次分类的进度和结果，直到下一次点击开始分类把它覆盖。
        if status_path is None and self.photos.is_dir():
            status_path, events_path, _ = _classify_paths(self.photos)
        status = _read_json(status_path, {
            "version": 1, "state": "idle", "stage": "待机", "message": "",
            "done": 0, "cached": 0, "failed": 0, "total": 0, "progress": 0,
            "speed": 0, "eta": 0, "started": None, "finished": None,
        })
        if proc is not None and not proc_running and not finalized:
            rc = proc.returncode
            if rc not in (0, 130) and status.get("state") in ("starting", "running"):
                status.update(state="error", stage="失败",
                              message=f"分类进程退出码 {rc}", finished=time.time())
                if status_path:
                    _atomic_json(status_path, status)
            with _CLASSIFY_LOCK:
                _CLASSIFY_JOB["finalized"] = True
        try:
            ts = float(status.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        # 兼容修复前启动、还没写 ts 字段的进程：用状态文件 mtime 判断新鲜度。
        if not ts and status_path:
            try:
                ts = status_path.stat().st_mtime
            except OSError:
                ts = 0.0
        fresh = ts > 0 and (time.time() - ts < 15)
        script_active = status.get("state") in ("starting", "running") and fresh
        running = proc_running or script_active
        start_ts = status.get("started") or time.time()
        end_ts = status.get("finished") or time.time()
        status["elapsed"] = max(0, int(end_ts - start_ts))
        status["running"] = running
        status["ts"] = ts
        # 已分类总数 = 本次新增 + 增量复用的清单条数
        done_total = max(0, int(status.get("done") or 0)) + max(0, int(status.get("cached") or 0))
        status["doneTotal"] = done_total
        # 待分类 = 缩略图总数 - 已完成清单；停止后重开这个数就是接下来要跑的量。
        total = max(0, int(status.get("total") or 0))
        status["pending"] = max(0, total - done_total)
        obj = {"ok": True, "status": status,
               "events": _tail_lines(events_path, limit=200),
               "log": str(_CLASSIFY_JOB.get("log_path") or "")}
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    # ---------- AI 分类运行环境：依赖安装 / 模型下载 ----------

    def runtime_status_payload(self) -> bytes:
        """检测依赖与模型是否就绪，供页面三态显示。"""
        here = Path(__file__).resolve().parent
        exe, deps_ready = _classify_python(here)
        model_ready = _model_ready(here)
        obj = {
            "ok": True,
            "depsReady": deps_ready,
            "modelReady": model_ready,
            "ready": deps_ready and model_ready,
            "python": exe,
            "modelDir": str(here / "models" / "siglip2-b16"),
            "deps": ["numpy", "Pillow", "onnxruntime", "tokenizers"],
        }
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def api_setup_start(self, kind: str) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        here = Path(__file__).resolve().parent
        if not (os.name == "nt" and (here / "ai_classify.py").is_file()):
            self._json_no_store({"ok": False, "error": "当前服务端不是 Windows 或缺少分类组件"}, code=403)
            return
        script = "install_runtime.py" if kind == "deps" else "download_model.py"
        if not (here / script).is_file():
            self._json_no_store({"ok": False, "error": f"缺少 {script}"}, code=403)
            return
        body = self._body_json()
        with _SETUP_LOCK:
            proc = _SETUP_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_no_store({"ok": False,
                                     "error": "已有安装/下载任务在运行，请等它结束"}, code=409)
                return
            status_path, events_path, log_path = _setup_paths(here, kind)
            try:
                events_path.write_text("", encoding="utf-8")
            except OSError:
                pass
            cmd = [sys.executable, str(here / script),
                   "--status", str(status_path), "--progress", str(events_path)]
            if kind == "deps":
                index_url = str(body.get("indexUrl") or "").strip()
                if index_url:
                    cmd += ["--index-url", index_url]
            log = open(log_path, "ab", buffering=0)
            kwargs = dict(cwd=str(here), stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT)
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(cmd, **kwargs)
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"启动失败：{exc}"}, code=500)
                return
            finally:
                log.close()
            _atomic_json(status_path, {
                "version": 1, "state": "starting", "stage": "启动",
                "pid": proc.pid, "started": time.time(), "finished": None,
                "current": "", "percent": 0, "file_percent": 0, "speed": 0,
                "done": 0, "total": 0, "message": "正在启动…", "error": "",
            })
            _SETUP_JOB.update(proc=proc, kind=kind, status_path=status_path,
                              events_path=events_path, log_path=log_path, finalized=False)
        self._json_no_store({"ok": True, "pid": proc.pid, "kind": kind})

    def api_install_deps_start(self) -> None:
        self.api_setup_start("deps")

    def api_download_model_start(self) -> None:
        self.api_setup_start("model")

    def api_setup_cancel(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        with _SETUP_LOCK:
            proc = _SETUP_JOB.get("proc")
            status_path = _SETUP_JOB.get("status_path")
            if proc is None or proc.poll() is not None:
                self._json_no_store({"ok": False, "error": "当前没有运行中的安装/下载任务"}, code=409)
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except OSError:
                    proc.terminate()
            status = _read_json(status_path, {"version": 1})
            kind = _SETUP_JOB.get("kind") or "deps"
            status.update(state="cancelled", stage="已停止", finished=time.time(),
                          message="已停止；已下载的文件保留，下次可续传")
            if status_path:
                _atomic_json(status_path, status)
        self._json_no_store({"ok": True, "kind": kind})

    def setup_status_payload(self, kind: str) -> bytes:
        if not self._tools_authorized():
            return json.dumps({"ok": False, "error": "需要管理模式密码"}, ensure_ascii=False).encode("utf-8")
        here = Path(__file__).resolve().parent
        status_path, events_path, _ = _setup_paths(here, kind)
        with _SETUP_LOCK:
            proc = _SETUP_JOB.get("proc")
            job_kind = _SETUP_JOB.get("kind")
            running = proc is not None and proc.poll() is None and job_kind == kind
            finalized = _SETUP_JOB.get("finalized")
        status = _read_json(status_path, {
            "version": 1, "state": "idle", "stage": "", "message": "",
            "current": "", "percent": 0, "file_percent": 0, "speed": 0,
            "done": 0, "total": 0, "started": None, "finished": None, "error": "",
        })
        if proc is not None and job_kind == kind and not running and not finalized:
            rc = proc.returncode
            if rc not in (0, 130) and status.get("state") in ("starting", "running"):
                status.update(state="error", stage="失败",
                              message=f"进程退出码 {rc}", finished=time.time())
                if status_path:
                    _atomic_json(status_path, status)
            with _SETUP_LOCK:
                _SETUP_JOB["finalized"] = True
        start_ts = status.get("started") or time.time()
        end_ts = status.get("finished") or time.time()
        status["elapsed"] = max(0, int(end_ts - start_ts))
        status["running"] = bool(running)
        # 就绪三态也一并返回，方便前端装完即时刷新
        exe, deps_ready = _classify_python(here)
        obj = {"ok": True, "status": status,
               "events": _tail_lines(events_path, limit=200),
               "depsReady": deps_ready, "modelReady": _model_ready(here),
               "log": str(_SETUP_JOB.get("log_path") or "")}
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def transcode_history_payload(self, dir_raw: str) -> bytes:
        """按目标输出目录查询该目录最后一次转码记录（与当前作业槽无关）。

        记录存在目标目录的 .transcode-history/ 下；前端选目录后用本接口探测
        「该目录是否转码过」，有已完成记录才展示最后一次的结果。路径由客户端给出
        但只读、不执行，和 /api/tools/browse 一样受 admin 鉴权保护。
        """
        obj: dict = {"ok": True, "hasRecord": False, "dir": dir_raw}
        try:
            target = Path(dir_raw).expanduser().resolve()
        except OSError:
            return json.dumps(obj, ensure_ascii=False).encode("utf-8")
        if not target.is_dir():
            return json.dumps(obj, ensure_ascii=False).encode("utf-8")
        history = target / ".transcode-history"
        status_path = history / "transcode-status.json"
        events_path = history / "transcode-progress.jsonl"
        st = _read_json(status_path, {})
        done_state = st.get("state") in ("done", "error", "cancelled")
        if not done_state or not st.get("finished"):
            return json.dumps(obj, ensure_ascii=False).encode("utf-8")
        st["running"] = False
        obj.update({
            "hasRecord": True,
            "dir": str(target),
            "status": st,
            "events": _tail_lines(events_path, limit=200),
            "files": _tail_events(events_path, 200, {"file"}),
            "notes": _tail_events(events_path, 200, {"note"}),
        })
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    # ---------- 备份校验 / 源文件同步移动 / 文本备份包 ----------

    def _backup_manager(self):
        key = str(self.data.resolve())
        with _BACKUP_MANAGER_LOCK:
            mgr = _BACKUP_MANAGERS.get(key)
            if mgr is None:
                import backup_sync
                mgr = backup_sync.BackupManager(self.photos, self.data, self.cache,
                                                getattr(self, "backup_dir", None))
                _BACKUP_MANAGERS[key] = mgr
            return mgr

    def backup_status_payload(self) -> bytes:
        st = self._backup_manager().status_payload()
        return json.dumps({"ok": True, "status": st}, ensure_ascii=False).encode("utf-8")

    def backup_result_payload(self) -> bytes:
        res = self._backup_manager().result_payload()
        res["ok"] = True
        return json.dumps(res, ensure_ascii=False).encode("utf-8")

    def api_backup_scan(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        import backup_sync
        mgr = self._backup_manager()
        with mgr.lock:
            if mgr.running():
                self._json_no_store({"ok": False, "error": "已有备份校验任务在运行"}, code=409)
                return
        body = self._body_json()
        raw_src = str(body.get("source") or "").strip() or _configured_raw_source()
        if not raw_src:
            self._json_no_store({"ok": False, "error": "请先选择 RAW 源目录"}, code=400)
            return
        try:
            src_root = Path(raw_src).expanduser().resolve()
        except OSError:
            self._json_no_store({"ok": False, "error": "源目录路径无效"}, code=400)
            return
        if not src_root.is_dir():
            self._json_no_store({"ok": False, "error": f"源目录不存在：{src_root}"}, code=400)
            return
        if src_root == self.photos.resolve():
            self._json_no_store({"ok": False, "error": "源目录与相册目录相同，无法校验"}, code=400)
            return
        ffprobe = str(Path(__file__).resolve().parent / "bin" / "ffprobe.exe")
        quick = bool(body.get("quick"))
        _remember_raw_source(src_root)

        def _run():
            try:
                mgr.scan(src_root, ffprobe, quick=quick)
            except Exception as exc:  # noqa: BLE001
                mgr._set_status(state="error", stoppable=False, finished=time.time(),
                                message="校验失败", error=str(exc))

        started = time.time()
        mgr.thread = threading.Thread(target=_run, name="timeecho-backup-scan", daemon=True)
        mgr.thread.start()
        self._json_no_store({"ok": True, "started": started,
                             "source": str(src_root), "quick": quick})

    def api_backup_cancel(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        ok = self._backup_manager().cancel()
        self._json_no_store({"ok": ok})

    def api_backup_move(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        mgr = self._backup_manager()
        body = self._body_json()
        selected = body.get("moves")
        if selected is not None and not isinstance(selected, list):
            self._json_no_store({"ok": False, "error": "移动列表格式无效"}, code=400)
            return
        out = mgr.execute_moves(selected)
        self._json_no_store(out, code=200 if out.get("ok") else 400)

    def api_backup_export(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        out = self._backup_manager().export_backup()
        self._json_no_store(out, code=200 if out.get("ok") else 400)

    def api_backup_download(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        name = str((qs.get("name") or [""])[0])
        if not name or "/" in name or "\\" in name or not name.endswith(".zip"):
            self.send_error(400)
            return
        mgr = self._backup_manager()
        p = mgr.backup_dir / name
        if not p.is_file():
            p = self.data / name  # 兼容旧版放在 .albumdata 的备份包
        if not p.is_file() or p.parent.resolve() not in (mgr.backup_dir.resolve(), self.data.resolve()):
            self.send_error(404)
            return
        data = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition",
                         f'attachment; filename="{urllib.parse.quote(name)}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def api_tools_start(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        here = Path(__file__).resolve().parent
        if not (os.name == "nt" and (here / "gen_album.py").is_file()):
            self._json_no_store({"ok": False, "error": "当前服务端不是 Windows，相册生成工具不可用"}, code=403)
            return
        body = self._body_json()
        # 相册目录只能来自服务端配置（timeecho.env 的 ALBUM_DIR → self.photos），
        # 绝不读客户端 source：否则伪造 POST 可换目录，绕过 admin.json 鉴权。
        source = self.photos
        if not source.is_dir():
            self._json_no_store({"ok": False, "error": f"配置的相册目录不存在：{source}"}, code=400)
            return

        mode = body.get("mode") or "incremental"
        if mode not in ("incremental", "full"):
            mode = "incremental"
        try:
            workers = int(body.get("workers") or 0)
        except Exception:  # noqa: BLE001
            workers = 0
        if workers < 1:
            workers = 8

        with _TOOLS_LOCK:
            proc = _TOOLS_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_no_store({"ok": False, "error": "已有导入任务在运行"}, code=409)
                return
            # 与管理操作互斥：子进程启动后会全程持有同一把跨进程文件锁
            from index_lock import try_index_lock
            probe_lock = try_index_lock(self.data)
            if probe_lock is None:
                self._json_no_store({"ok": False, "error": "其他管理操作进行中，请稍后重试"}, code=409)
                return
            status_path, events_path, log_path = _tool_paths(source)
            try:
                events_path.write_text("", encoding="utf-8")
            except OSError:
                pass
            cmd = [sys.executable, str(here / "gen_album.py"),
                   "--source", str(source), "--no-serve",
                   "--workers", str(workers),
                   "--progress-jsonl", str(events_path)]
            if mode == "full":
                cmd.append("--force")
            # 完整重建默认复用已有缩略图；只有勾选「强制刷新缩略图」才全量重画
            if body.get("regenThumbs"):
                cmd.append("--regen-thumbs")
            if body.get("refreshExif"):
                cmd.append("--refresh-exif")
            log = open(log_path, "ab", buffering=0)
            kwargs = dict(cwd=str(here), stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT)
            if os.name == "nt":
                # 只建独立进程组用于整组终止；不要 CREATE_NO_WINDOW，
                # 某些无控制台的父进程下会导致子进程启动异常。
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(cmd, **kwargs)
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"启动失败：{exc}"}, code=500)
                return
            finally:
                log.close()
            # 子进程已启动，锁由它自己接力持有（启动阶段有 10s 宽限重试）
            probe_lock.release()
            started_ts = time.time()
            _atomic_json(status_path, {
                "version": 1, "state": "starting", "phase": "start", "stage": "启动",
                "pid": proc.pid, "started": started_ts, "finished": None,
                "ts": started_ts, "source": str(source), "mode": mode, "workers": workers,
                "done": 0, "cached": 0, "failed": 0, "total": 0,
                "reused": 0, "progress": 0, "process_started": None,
                "pre_done": 0, "pre_total": 0, "scan_done": 0, "slow": None,
                "message": "正在启动生成器…",
            })
            _TOOLS_JOB.update(proc=proc, status_path=status_path, events_path=events_path,
                              log_path=log_path, source=str(source), finalized=False, cmd=cmd)
        self._json_no_store({"ok": True, "pid": proc.pid,
                             "source": str(source), "started": started_ts})

    def api_tools_cancel(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        with _TOOLS_LOCK:
            proc = _TOOLS_JOB.get("proc")
            status_path = _TOOLS_JOB.get("status_path")
            if proc is None or proc.poll() is not None:
                self._json_no_store({"ok": False, "error": "当前没有运行中的任务"}, code=400)
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:  # noqa: BLE001
                    proc.terminate()
            status = _read_json(status_path, {"version": 1})
            status.update(state="cancelled", stage="已停止",
                          finished=time.time(), message="用户已停止，已完成的部分会被复用")
            if status_path:
                _atomic_json(status_path, status)
        self._json_no_store({"ok": True})

    def tools_status_payload(self) -> bytes:
        with _TOOLS_LOCK:
            proc = _TOOLS_JOB.get("proc")
            status_path = _TOOLS_JOB.get("status_path")
            events_path = _TOOLS_JOB.get("events_path")
            source = _TOOLS_JOB.get("source")
            running = proc is not None and proc.poll() is None
            finalized = _TOOLS_JOB.get("finalized")
        status = _read_json(status_path, {
            "version": 1, "state": "idle", "phase": "", "stage": "", "message": "",
            "done": 0, "cached": 0, "failed": 0, "total": 0,
            "reused": 0, "progress": 0, "process_started": None,
            "pre_done": 0, "pre_total": 0, "scan_done": 0, "slow": None,
            "started": None, "finished": None, "source": "", "ts": None,
        })
        now = time.time()
        ts = float(status.get("ts") or 0)
        if not ts and status_path:
            try:
                ts = status_path.stat().st_mtime
            except OSError:
                ts = 0.0
        # 服务重启后内存作业槽为空，但生成器进程可能仍在跑：用状态快照新鲜度识别。
        if proc is None and status.get("state") in ("starting", "running") and (now - ts) < 15:
            running = True
        if proc is not None and not running and not finalized:
            rc = proc.returncode
            if rc == 0:
                if status.get("state") in ("starting", "running"):
                    status.update(state="done", stage="完成", message="导入完成")
                elif status.get("state") == "done":
                    status.update(stage="完成", message="导入完成")
            else:
                # 生成器可能在索引落盘前就提前写了 done；非 0 退出必须纠正为失败。
                status.update(state="error", stage="失败",
                              message=f"生成器退出码 {rc}")
            status["finished"] = time.time()
            if status_path:
                _atomic_json(status_path, status)
            with _TOOLS_LOCK:
                _TOOLS_JOB["finalized"] = True
            if source and rc == 0:
                _reload_album_paths()
        now = time.time()
        start = status.get("started") or now
        end = status.get("finished") or now
        status["elapsed"] = max(0, int(end - start))

        # 速度按「真正处理的张数 / 处理耗时」算，缓存复用不计入处理速度；
        # 进度则把处理数与纯缓存复用数相加，避免断点复用被重复计数。
        done = max(0, int(status.get("done") or 0))
        cached = max(0, int(status.get("cached") or 0))
        reused = max(0, int(status.get("reused") or 0))
        total = max(0, int(status.get("total") or 0))
        progress = status.get("progress")
        if progress is None:
            progress = done + max(0, cached - reused)
        progress = max(0, int(progress))
        if total:
            progress = min(progress, total)
        pstart = status.get("process_started")
        work_sec = max(0.001, (status.get("finished") or now) - pstart) if pstart else 0
        speed = done / work_sec if work_sec and done else 0.0
        eta = ((total - progress) / speed) if (speed and running and total > progress) else 0.0
        # 预处理/扫描阶段还没有进入逐文件处理，用已核对文件数估算速度与剩余时间。
        # 注意 pre_done=0 是合法值，不能用 `or scan_done` 回退：扫描数等于总数，
        # 会把「刚开始预处理」误算成几千万张/秒的假速度。
        if status.get("phase") == "scan":
            pre_total = max(0, int(status.get("pre_total") or 0))
            pre_done = max(0, int(status.get("scan_done") or 0))
            pre_sec = max(0.001, now - float(status.get("started") or now))
            if pre_done:
                speed = pre_done / pre_sec
                eta = ((pre_total - pre_done) / speed) if (running and pre_total > pre_done) else 0.0
        elif status.get("phase") == "preprocess":
            pre_total = max(0, int(status.get("pre_total") or 0))
            pre_done = max(0, int(status.get("pre_done") or 0))
            pre_sec = max(0.001, now - float(status.get("started") or now))
            if pre_done:
                speed = pre_done / pre_sec
                eta = ((pre_total - pre_done) / speed) if (running and pre_total > pre_done) else 0.0
        status.update(total=total, reused=reused, progress=progress,
                      speed=round(speed, 2), eta=round(eta, 1))
        status["running"] = running
        status["ts"] = ts
        obj = {"ok": True, "status": status, "events": _tail_lines(events_path),
               "cmd": _TOOLS_JOB.get("cmd"), "log": str(_TOOLS_JOB.get("log_path") or "")}
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def send_head(self):
        parsed = urllib.parse.urlsplit(self.path)
        # 管理凭据绝不外泄；回收站原图也只对登录态开放（缩略图可公开，便于回收站展示）。
        decoded = urllib.parse.unquote(parsed.path)
        if decoded.endswith("/" + ADMIN_FILE) or decoded == "/data/" + ADMIN_FILE:
            self.send_error(404)
            return None
        if decoded == "/data/" + PRIVATE_FILE:
            self.send_error(404)
            return None
        if parsed.path == "/api/private":
            self.api_private_get()
            return None
        if ("/" + RECYCLE_DIR + "/") in decoded or decoded.endswith("/" + RECYCLE_DIR):
            self.send_error(404)
            return None
        if parsed.path == "/api/favorites":
            self.api_favorites_get()
            return None
        if parsed.path == "/api/tools/capabilities":
            payload = self.tools_capabilities_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/transcode-config":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.tools_transcode_config_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/browse":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            qs = urllib.parse.parse_qs(parsed.query)
            raw = (qs.get("path") or [""])[0]
            payload = self.tools_browse_payload(raw)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/transcode-status":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.transcode_status_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/backup-status":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.backup_status_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/backup-result":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.backup_result_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/backup-download":
            self.api_backup_download()
            return None
        if parsed.path == "/api/tools/transcode-history":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            qs = urllib.parse.parse_qs(parsed.query)
            raw = (qs.get("dir") or [""])[0]
            payload = self.transcode_history_payload(raw)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/status":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.tools_status_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/admin/upload-status":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.upload_status_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/classify-status":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.classify_status_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tools/runtime-status":
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.runtime_status_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path in ("/api/tools/deps-status", "/api/tools/model-status"):
            if not self._tools_authorized():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            kind = "deps" if parsed.path.endswith("deps-status") else "model"
            payload = self.setup_status_payload(kind)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/admin/trash-list":
            if not self.is_admin():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            payload = self.trash_list_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/admin/trash-thumb":
            if not self.is_admin():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            qs = urllib.parse.parse_qs(parsed.query)
            rel = (qs.get("rel") or [""])[0]
            path = (qs.get("path") or [""])[0]
            thumb = None
            if path:
                cand = self._recycle_sub(".thumbs/" + path.lstrip("/"))
                if cand is not None and cand.is_file():
                    thumb = cand
            elif rel:
                ddata = self._read_delete()
                d = self._trash_entry_for(rel, ddata)
                if d is not None:
                    thumb = self._photo_thumb_path(rel, d)
                    if thumb is None or not thumb.is_file():
                        thumb = self._ensure_trash_thumb(rel, data=ddata)
                if thumb is None or not thumb.is_file():
                    # 可能是某个已删目录的封面 rel（兼容旧记录只存裸文件名）
                    for e in ddata.get("deleted_dirs") or []:
                        if not isinstance(e, dict):
                            continue
                        cr = str(e.get("cover_rel") or "")
                        drel = str(e.get("rel") or "").rstrip("/")
                        if cr == rel or (drel and cr == drel + "/" + rel):
                            _, cand = self._dir_cover_thumb(e)
                            if cand is not None:
                                thumb = cand
                                break
                    if thumb is None or not thumb.is_file():
                        thumb = self._ensure_trash_thumb(rel, data=ddata)
            if thumb is None or not thumb.is_file():
                self.send_error(404)
                return None
            data = thumb.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            return io.BytesIO(data)
        if parsed.path == "/api/admin/trash-photo":
            if not self.is_admin():
                self._json_no_store({"ok": False, "error": "需要管理模式密码"}, code=401)
                return None
            qs = urllib.parse.parse_qs(parsed.query)
            rel = (qs.get("rel") or [""])[0]
            src = None
            if rel:
                ddata = self._read_delete()
                d = self._trash_entry_for(rel, ddata)
                src = self._photo_trash_path(rel, d)
                if src is None or not src.is_file():
                    src = self._trash_resolve(rel)
            if src is None or not src.is_file():
                self.send_error(404)
                return None
            data = src.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", self.guess_type(str(src)))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return io.BytesIO(data)
        if parsed.path == "/api/admin/session":
            self._json_no_store({"ok": True, "enabled": self._admin_enabled(),
                                 "authed": self.is_admin()})
            return None
        if parsed.path == "/api/info":
            code, payload = self.info_payload(parsed.query)
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/storage":
            payload = self.storage_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/dirs":
            payload = self.dirs_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/albums":
            payload = self.albums_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tags":
            payload = self.tags_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/api/tags/list":
            payload = self.tag_list_payload(parsed.query)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        if parsed.path == "/data/ui.json":
            payload = self.ui_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return io.BytesIO(payload)
        try:
            path = self.translate_path(self.path)
        except PathTraversal:
            self.send_error(403, "Forbidden")
            return None
        if not os.path.isfile(path):
            return super().send_head()
        content_type = self.guess_type(path)
        range_header = self.headers.get("Range")
        file_size = os.path.getsize(path)

        if range_header:
            m = RANGE_RE.match(range_header.strip())
            if m:
                start_s, end_s = m.group(1), m.group(2)
                if start_s:
                    start = int(start_s)
                    end = int(end_s) if end_s else file_size - 1
                else:
                    length = int(end_s) if end_s else 1024 * 1024
                    start = max(0, file_size - length)
                    end = file_size - 1
                start = min(start, file_size - 1)
                end = min(end, file_size - 1)
                if start > end:
                    self.send_error(416, "Range Not Satisfiable")
                    return None
                with open(path, "rb") as fh:
                    fh.seek(start)
                    chunk = fh.read(end - start + 1)
                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                return io.BytesIO(chunk)

        f = open(path, "rb")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(file_size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        # 代码/数据必须每次校验，否则改了前端或缩略图尺寸后浏览器还跑旧版。
        # 缩略图带 ?v=<指纹> 版本号，可安全长缓存；文件名不变则内容不变。
        if (path.endswith(("/index.html", ".js", ".css", ".html"))
                or self.path == "/"
                or "/.albumdata" in path
                or path.endswith((".bin", ".json"))):
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        return f


def build_handler(site, data, cache, thumb, photos, prefix, cfg_path):
    """统一由 AlbumPaths 组合 handler 所需目录。"""
    class H(AlbumHandler):
        pass
    paths = pc.AlbumPaths.compose(
        Path(cfg_path).parent, photos,
        cfg=pc.load_config(Path(cfg_path)))
    H.site, H.data, H.cache, H.thumb, H.photos = (
        paths.site, paths.data, paths.cache, paths.thumb, paths.album_dir)
    H.photos_prefix = prefix
    H.config_path = cfg_path
    H.admin_path = paths.data_file(ADMIN_FILE)
    H.delete_path = paths.data_file(DELETE_FILE)
    H.cover_path = paths.data_file(COVER_FILE)
    H.favorites_path = paths.data_file(FAVORITES_FILE)
    H.private_path = paths.data_file(PRIVATE_FILE)
    H.moves_path = paths.data_file(MOVES_FILE)
    H.created_path = paths.data_file(ALBUM_CREATED_FILE)
    H.recycle_path = paths.recycle
    H.backup_dir = paths.backup_dir
    return H


def main():
    here = Path(__file__).resolve().parent
    cfg_path = here / pc.CONFIG_FILE
    cfg = pc.load_config(cfg_path)
    srv = cfg.get("server", {})
    env = pc.read_runtime_env(here)

    parser = argparse.ArgumentParser(description="静态相册 HTTP 服务")
    parser.add_argument("--port", type=int, default=int(srv.get("port", 50001)))
    parser.add_argument("--host", default=srv.get("host", "0.0.0.0"))
    parser.add_argument("--source", metavar="DIR",
                        help="相册数据根目录（含原图以及 .cache/thumbnail、.albumdata 子目录）。"
                             "传入时会同步 timeecho.env 的 ALBUM_DIR，之后直接启动无需再传。")
    parser.add_argument("--write-env", "--write-config", dest="write_env", action="store_true",
                        help="只把 --source 写入 timeecho.env 的 ALBUM_DIR 后退出，不启动服务。")
    args = parser.parse_args()

    # --source：同步 timeecho.env 的 ALBUM_DIR（相册目录的唯一真相）。
    # 其余派生路径由 AlbumPaths 按 config.json 组合，site 始终用程序目录下的 site/。
    if args.source:
        src = Path(args.source).expanduser()
        if not src.is_absolute():
            src = (Path.cwd() / src).resolve()
        env_file = pc.write_runtime_env(here, {pc.ENV_ALBUM_KEY: str(src)})
        env = pc.read_runtime_env(here)
        new_paths = pc.AlbumPaths.from_config(cfg_path, cfg=cfg, env=env)
        print(f"\n  已写入 {env_file}  {pc.ENV_ALBUM_KEY}={src}")
        for key, val in (("source", new_paths.album_dir), ("thumb", new_paths.thumb),
                         ("data", new_paths.data), ("cache", new_paths.cache),
                         ("site", new_paths.site)):
            print(f"    {key:<7} {val}")
            if not val.exists():
                print(f"    [警告] {key} 路径不存在：{val}")
        if args.write_env:
            print("\n  仅写入运行配置，服务未启动。\n")
            return
        print()
    elif args.write_env:
        parser.error("--write-env 需要同时指定 --source")

    # 统一由 AlbumPaths 按 timeecho.env + config.json 组合派生目录。
    paths = pc.AlbumPaths.from_config(cfg_path, cfg=cfg, env=env)
    site, photos, data, cache, thumb = paths.site, paths.album_dir, paths.data, paths.cache, paths.thumb
    prefix = srv.get("photos_url_prefix", "/photos")

    # 状态文件里若还是电脑上的 Windows 路径，在 Linux 上会拼出奇怪的相对路径，直接给出明确提示。
    missing = [p for p in (site, data, cache, thumb, photos) if not p.exists()]
    if missing:
        print("\n  [警告] 以下路径不存在，服务可能无法正常显示相册：")
        for p in missing:
            print(f"    {p}")
        print("  若在路由器上首次部署，请执行一次：")
        print(f"    python {Path(__file__).name} --source <相册数据根目录>\n")

    # 前端启动时会读 /data/delete.json；老数据没有这个文件就补一个空的。
    try:
        delete_file = paths.data_file(DELETE_FILE)
        if not delete_file.exists():
            delete_file.write_text(json.dumps({"version": 1, "items": [], "purged": []},
                                              ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    handler = build_handler(site, data, cache, thumb, photos, prefix, cfg_path)
    handler.info_cache_path = paths.cache_file("info_cache.json")
    _TOOLS_JOB["handler"] = handler
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"\n  TimeEcho 服务已启动")
    print(f"    首页       http://localhost:{args.port}/")
    print(f"    原图       {prefix}/ <-> {photos}")
    print(f"    静态站点   {site}")
    print(f"    持久化     {data}")
    print(f"    缓存       {cache}\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  已停止")
        httpd.shutdown()


if __name__ == "__main__":
    main()
