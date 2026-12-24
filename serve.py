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

import io
import os
import re
import sys
import json
import time
import hmac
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
from collections import OrderedDict
from datetime import datetime, timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")

# 管理端常量
ADMIN_FILE = "admin.json"
DELETE_FILE = "delete.json"
COVER_FILE = "cover.json"
FAVORITES_FILE = "favorites.txt"  # 位于 .albumdata，生成器据此写 layout.json 的 favorite
MOVES_FILE = "moves.json"  # 位于 .albumdata，记录网页把照片移入新相册后的 rel 映射
RECYCLE_DIR = "recyclebin"  # 位于 .albumdata/recyclebin
ADMIN_COOKIE = "pa_admin"
SESSION_HOURS = 12
MAX_BATCH = 500
MAX_ZIP_BYTES = 4 * 1024 * 1024 * 1024
_WIN_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                       *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

_ADMIN_LOCK = threading.Lock()      # 保护 delete.json 的读-改-写
_FAV_LOCK = threading.Lock()        # 保护 favorites.txt 的读-改-写
_LOGIN_FAILS: dict[str, tuple[int, float]] = {}
_LOGIN_LOCK = threading.Lock()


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

# ---------- 相册导入工具（serve.py 启动独立 gen_album.py） ----------
# 只有 serve.py 监听 HTTP；生成器是独立进程，进度通过 .cache/tools/ 文件交接。
_TOOLS_LOCK = threading.Lock()
_TOOLS_JOB: dict = {
    "proc": None, "handler": None, "status_path": None, "events_path": None,
    "log_path": None, "source": None, "finalized": False,
}
# 批量压缩转码工具：独立作业槽（可与导入工具并存），进度由脚本自己写 JSON/JSONL。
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


def _tool_paths(source: Path) -> tuple[Path, Path, Path]:
    """导入任务的运行时状态放在所选相册目录的 .cache/tools/ 下。"""
    tools = source / ".cache" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    return (tools / "import-status.json",
            tools / "import-progress.jsonl",
            tools / "import.log")


def _transcode_paths(target: Path) -> tuple[Path, Path, Path]:
    """转码记录放目标输出目录下的 .transcode-history/，与相册/导入工具解耦。

    目标目录由管理员在页面选，转码产物写哪里、记录就写哪里；每个目录只保留
    最后一次任务的记录（状态文件覆盖式、JSONL 每次清空），天然无需淘汰。
    """
    history = target / ".transcode-history"
    history.mkdir(parents=True, exist_ok=True)
    return (history / "transcode-status.json",
            history / "transcode-progress.jsonl",
            history / "transcode.log")


def _classify_python(here: Path) -> tuple[str, bool]:
    """分类脚本用的解释器：优先 ImageClassifier 的 venv（有 onnxruntime），否则系统 python。

    返回 (解释器路径, 是否具备依赖)。依赖检查只探测 import，不启动模型。
    """
    venv = Path("D:/ImageClassifier/.venv/Scripts/python.exe")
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


def _reload_album_paths(source: Path) -> None:
    """生成完切换相册目录后，让运行中的服务热加载新路径，无需重启。"""
    global _INFO_CACHE_PATH
    here = Path(__file__).resolve().parent
    state: dict = {}
    try:
        state = json.loads((here / "serve_state.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass

    def pick(key: str, fallback: Path) -> Path:
        value = state.get(key)
        return Path(value) if value else fallback

    site = pick("site", here / "site")
    data = pick("data", source / ".albumdata")
    cache = pick("cache", source / ".cache")
    thumb = pick("thumb", source / ".cache" / "thumbnail")
    photos = pick("source", source)

    H = _TOOLS_JOB.get("handler")
    if H is not None:
        H.site, H.data, H.cache, H.thumb, H.photos = site, data, cache, thumb, photos
        H.admin_path = data / ADMIN_FILE
        H.delete_path = data / DELETE_FILE
        H.cover_path = data / COVER_FILE
        H.favorites_path = data / FAVORITES_FILE
        H.moves_path = data / MOVES_FILE
        H.recycle_path = data / RECYCLE_DIR
        H.info_cache_path = cache / "info_cache.json"
    with _STORAGE_LOCK:
        _STORAGE_CACHE.clear()
    with _INFO_CACHE_LOCK:
        _INFO_CACHE.clear()
        _INFO_CACHE_PATH = None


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
    moves_path: Path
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
            return str(self.photos / rel)
        if path.startswith("/data/"):
            rel = path[len("/data/"):]
            # /data/ 一拆二：先查持久化目录（delete/cover/admin），
            # 没有再回退到 .cache（layout/strings/exif/albums 等派生数据）。
            # 前端 URL 保持 /data/xxx 不变，物理位置对前端透明。
            persistent = self.data / rel
            if persistent.exists():
                return str(persistent)
            return str(self.cache / rel)
        if path.startswith("/thumb/"):
            return str(self.thumb / path[len("/thumb/"):])
        return str(self.site / path.lstrip("/"))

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

    def tags_payload(self) -> bytes:
        """只返回有照片的标签：id / name / count（count 为 .list 有效行数）。"""
        d = self._tag_lists_dir()
        sig: tuple = ()
        if d.is_dir():
            try:
                sig = tuple(sorted((p.stem, p.stat().st_mtime_ns, p.stat().st_size)
                                   for p in d.glob("*.list") if p.is_file()))
            except OSError:
                sig = ()
        with _TAGS_LOCK:
            if sig == _TAGS_CACHE.get("sig") and _TAGS_CACHE.get("payload") is not None:
                return _TAGS_CACHE["payload"]
        names = self._tag_names()
        items = []
        if d.is_dir():
            for p in sorted(d.glob("*.list")):
                if not p.is_file() or not _TAG_ID_RE.fullmatch(p.stem):
                    continue
                try:
                    with p.open("r", encoding="utf-8", errors="replace") as fh:
                        n = sum(1 for line in fh if line.strip())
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
        # rel 稳定，直接按 rel 的哈希命名，避免非法字符；去扩展名改 .webp
        import hashlib
        key = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:24]
        return self._trash_thumb_dir() / (key + ".webp")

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

    def _move_into_trash_thumb(self, rel: str, thumb_rel: str) -> bool:
        """删除时把现成缩略图搬进回收站 .thumbs/，垃圾站直接读，不再实时压缩。

        优先搬 .cache/thumbnail/<thumb_rel> 的现成文件（零压缩）；源不存在时
        降级从回收站原图现场生成一次（仅此一次，之后都读现成的）。
        """
        dst = self._trash_thumb_path(rel)
        if dst.is_file():
            return True
        src = self._safe_thumb_dest(thumb_rel)
        try:
            if src is not None and src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                return True
        except OSError:  # noqa: BLE001
            pass
        # 源缩略图缺失（旧数据/重建后）：从回收站原图生成一次兜底
        return self._ensure_trash_thumb(rel) is not None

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

    def _ensure_trash_thumb(self, rel: str) -> Path | None:
        """从回收站原图现场生成 webp 缩略图（带缓存）。失败返回 None。"""
        src = self._trash_resolve(rel)
        if src is None:
            return None
        rel = str(rel or "").replace("\\", "/").lstrip("/")
        dst = self._trash_thumb_path(rel)
        if dst.is_file():
            return dst
        try:
            from PIL import Image, ImageOps
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((600, 600), Image.LANCZOS)
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.save(dst, "WEBP", quality=78, method=4)
            return dst
        except Exception:  # noqa: BLE001
            return None

    def _restore_thumb_from_trash(self, rel: str, thumb_rel: str) -> None:
        """恢复照片时把回收站里的缩略图搬回 .cache/thumbnail/<thumb_rel>。"""
        src = self._trash_thumb_path(rel)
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
            src = self.recycle_path / rel
            if not src.is_file():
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
            cover_rel = str(d.get("cover_rel") or "")
            deleted_at = str(d.get("deleted_at") or "")
            dirs.append({
                "name": str(d.get("name") or Path(rel).name),
                "rel": rel,
                "deleted_at": deleted_at,
                "day": deleted_at[:10],
                "count": int(d.get("count") or 0),
                "thumb": ("/api/admin/trash-thumb?rel=" + urllib.parse.quote(cover_rel, safe="")) if cover_rel else "",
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
        try:
            strings = json.loads((self.cache / "strings.json").read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._json_no_store({"ok": False, "error": f"读 strings.json 失败：{exc}"}, 500)
            return
        paths = strings.get("paths") or []
        names = strings.get("names") or []
        lives = strings.get("liveVideos") or []
        thumbs = strings.get("thumbs") or []
        # rel -> (id, name, extra_rel, thumb_rel)，用 rel 反查当前 layout 信息
        info_by_rel: dict[str, tuple[int, str, str, str]] = {}
        for i, p in enumerate(paths):
            p = str(p or "")
            if p:
                info_by_rel.setdefault(p, (i, str(names[i] or "") if i < len(names) else "",
                                           str(lives[i] or "") if i < len(lives) else "",
                                           str(thumbs[i] or "") if i < len(thumbs) else ""))
        # 照片移入相册后前端按新 rel 操作；给映射补上新 rel 的索引信息。
        moves = self._read_moves().get("moves", {})
        for p, info in list(info_by_rel.items()):
            to = moves.get(p)
            if to and to != p:
                info_by_rel.setdefault(to, info)
        targets: list[tuple[str, int, str, str, str]] = []
        if rels:
            for rel in rels:
                rid, name, extra, thumb = info_by_rel.get(rel, (-1, Path(rel).name, "", ""))
                targets.append((rel, rid, name, extra, thumb))
        else:
            for rid in ids:
                if 0 <= rid < len(paths) and str(paths[rid] or ""):
                    rel = str(paths[rid])
                    targets.append((rel, rid,
                                    str(names[rid] or "") if rid < len(names) else Path(rel).name,
                                    str(lives[rid] or "") if rid < len(lives) else "",
                                    str(thumbs[rid] or "") if rid < len(thumbs) else ""))
        with _ADMIN_LOCK:
            data = self._read_delete()
            existing = {str(d.get("rel", "")) for d in data["items"] if isinstance(d, dict)}
            moved: list[str] = []
            missing: list[str] = []
            for rel, rid, name, extra_rel, thumb_rel in targets:
                if not rel or rel in existing:
                    continue
                src = self._safe_rel(rel)
                if src is None or not src.is_file():
                    missing.append(rel)
                    continue
                dst = self.recycle_path / rel
                extras: list[str] = []
                if extra_rel:
                    extra_rel = moves.get(extra_rel, extra_rel)
                    extra_src = self._safe_rel(extra_rel)
                    if extra_src and extra_src.is_file():
                        extras.append(extra_rel)
                # 尺寸快照：搬走前从原图读一次，之后垃圾站不再打开原图
                w = h = 0
                try:
                    from PIL import Image
                    with Image.open(src) as im:
                        w, h = im.size
                except Exception:  # noqa: BLE001
                    pass
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    # 目标重名时加后缀，绝不覆盖已有回收站文件
                    if dst.exists():
                        dst = dst.with_name(f"{dst.stem}~{int(time.time())}{dst.suffix}")
                    shutil.move(str(src), str(dst))
                    for extra_rel in extras:
                        esrc = self._safe_rel(extra_rel)
                        edst = self.recycle_path / extra_rel
                        if esrc and esrc.is_file():
                            edst.parent.mkdir(parents=True, exist_ok=True)
                            if edst.exists():
                                edst = edst.with_name(f"{edst.stem}~{int(time.time())}{edst.suffix}")
                            shutil.move(str(esrc), str(edst))
                    # 缩略图跟着进回收站：垃圾站直接读现成的，不再实时压缩原图
                    self._move_into_trash_thumb(rel, thumb_rel)
                    data["items"].append({
                        "rel": rel, "name": name or Path(rel).name, "extras": extras,
                        "thumb_rel": thumb_rel, "w": w, "h": h,
                        "deleted_at": datetime.now().isoformat(timespec="seconds"),
                    })
                    existing.add(rel)
                    moved.append(rel)
                except OSError as exc:  # noqa: BLE001
                    missing.append(f"{rel} ({exc})")
            if moved:
                self._write_delete(data)
        self._json_no_store({"ok": True, "moved": moved, "missing": missing,
                             "trash_count": len(data["items"])})

    def api_restore(self) -> None:
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        body = self._body_json()
        # rel 是稳定主键；ids 仅为旧前端兼容（重建后 id 会漂移，不可靠）。
        rels = body.get("rels") if isinstance(body.get("rels"), list) else []
        wanted_rels = {str(x).replace("\\", "/").lstrip("/") for x in rels if isinstance(x, str)}
        ids = body.get("ids") if isinstance(body.get("ids"), list) else []
        wanted_ids = {int(x) for x in ids if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
        with _ADMIN_LOCK:
            data = self._read_delete()
            keep: list[dict] = []
            restored: list[str] = []
            missing: list[str] = []
            for d in data["items"]:
                if not isinstance(d, dict):
                    keep.append(d)
                    continue
                rel = str(d.get("rel") or "")
                hit = (rel in wanted_rels) if wanted_rels else (int(d.get("id", -1)) in wanted_ids)
                if not hit:
                    keep.append(d)
                    continue
                src = self.recycle_path / rel
                dst = self.photos / rel
                if src.is_file() and self._safe_rel(rel) is not None:
                    try:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        if dst.exists():
                            dst = dst.with_name(f"{dst.stem}~restored{int(time.time())}{dst.suffix}")
                        shutil.move(str(src), str(dst))
                        for extra_rel in d.get("extras") or []:
                            esrc = self.recycle_path / str(extra_rel)
                            if esrc.is_file():
                                edst = self.photos / str(extra_rel)
                                edst.parent.mkdir(parents=True, exist_ok=True)
                                if edst.exists():
                                    edst = edst.with_name(f"{edst.stem}~restored{int(time.time())}{edst.suffix}")
                                shutil.move(str(esrc), str(edst))
                        # 缩略图跟着搬回相册 .cache/thumbnail/<rel>.thumb.webp，恢复后立即显示；
                        # 移入相册后的照片 rel 已变，不能用删除时记下的旧 thumb_rel。
                        self._restore_thumb_from_trash(rel, rel + ".thumb.webp")
                        restored.append(rel)
                    except OSError as exc:  # noqa: BLE001
                        missing.append(f"{rel} ({exc})")
                        keep.append(d)
                else:
                    # 回收站里文件已不在（例如同步时漏了），仍清掉记录，避免卡死
                    restored.append(rel)
            data["items"] = keep
            self._write_delete(data)
        self._json_no_store({"ok": True, "restored": restored, "missing": missing,
                             "trash_count": len(keep)})

    def api_purge(self) -> None:
        """永久删除回收站照片：删原图 + 缩略图，exif 附属文件先保留。"""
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
        with _ADMIN_LOCK:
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
                # 原图与回收站缩略图彻底删除；.cache 里可能残留的旧缩略图也一并清掉。
                # extras（XMP/EXIF 附属文件）暂不删，避免误伤难以恢复的元数据。
                try:
                    src = self._trash_resolve(rel)
                    if src is not None:
                        src.unlink()
                    thumb = self._trash_thumb_path(rel)
                    if thumb.is_file():
                        thumb.unlink()
                    cached = self._safe_thumb_dest(str(d.get("thumb_rel") or ""))
                    if cached is not None and cached.is_file():
                        cached.unlink()
                except OSError as exc:  # noqa: BLE001
                    missing.append(f"{rel} ({exc})")
                    keep.append(d)
                    continue
                purged.append(rel)
                purged_set.add(rel)
            if purged:
                data["items"] = keep
                data["purged"] = sorted(purged_set)
                self._write_delete(data)
                self._prune_empty_trash_dirs()
            else:
                data["items"] = keep
        self._json_no_store({"ok": True, "purged": purged, "missing": missing,
                             "trash_count": len(data["items"])})

    def api_trash_empty(self) -> None:
        """永久清空回收站：所有照片 + 已删除相册目录及其缩略图，写墓碑防止旧索引复活。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "未登录"}, 401)
            return
        with _ADMIN_LOCK:
            data = self._read_delete()
            purged_set = {str(x) for x in data.get("purged", []) if isinstance(x, str)}
            failures: list[str] = []
            purged_photos = 0
            for d in data.get("items", []):
                if not isinstance(d, dict):
                    continue
                rel = str(d.get("rel") or "")
                if not rel:
                    continue
                try:
                    src = self._trash_resolve(rel)
                    if src is not None:
                        src.unlink()
                    thumb = self._trash_thumb_path(rel)
                    if thumb.is_file():
                        thumb.unlink()
                    cached = self._safe_thumb_dest(str(d.get("thumb_rel") or ""))
                    if cached is not None and cached.is_file():
                        cached.unlink()
                except OSError as exc:  # noqa: BLE001
                    failures.append(f"{rel} ({exc})")
                    continue
                purged_set.add(rel)
                purged_photos += 1
            data["items"] = []
            purged_albums = 0
            for entry in list(data.get("deleted_dirs", [])):
                if not isinstance(entry, dict):
                    continue
                rel = str(entry.get("rel") or "").replace("\\", "/").rstrip("/")
                src = self._trash_dir_resolve(str(entry.get("trash_rel") or ""))
                if src is not None:
                    prefix = str(entry.get("rel") or rel).rstrip("/")
                    for f in src.rglob("*"):
                        if f.is_file():
                            try:
                                p_rel = f.resolve().relative_to(src.resolve()).as_posix()
                                tp = self._trash_thumb_path(prefix + "/" + p_rel)
                                if tp.is_file():
                                    tp.unlink()
                            except (OSError, ValueError):  # noqa: BLE001
                                pass
                    if entry.get("cover_rel"):
                        tp = self._trash_thumb_path(str(entry["cover_rel"]))
                        if tp.is_file():
                            try:
                                tp.unlink()
                            except OSError:  # noqa: BLE001
                                pass
                    shutil.rmtree(src, ignore_errors=True)
                if rel:
                    purged_set.add(rel + "/")
                purged_albums += 1
            data["deleted_dirs"] = []
            data["purged"] = sorted(purged_set)
            self._write_delete(data)
            # 彻底清空回收站目录：清掉已彻底删除照片遗留的附属文件（.h265.mp4 / .note.avif 等）、
            # 孤立缩略图，以及删除/清空过程中留下的空目录。按路径深度倒序，先删文件再删空目录。
            root = self.recycle_path.resolve()
            if root.is_dir():
                for p in sorted(root.rglob("*"), key=lambda x: len(x.parts), reverse=True):
                    try:
                        if p.is_file() or p.is_symlink():
                            p.unlink()
                        elif p.is_dir() and not any(p.iterdir()):
                            p.rmdir()
                    except OSError as exc:  # noqa: BLE001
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
        with _ADMIN_LOCK:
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
        return json.dumps({"ok": True, "albums": names, "moves": moves,
                           "albumRoot": root_name}, ensure_ascii=False).encode("utf-8")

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
        """把选中照片搬到 albums/<name>/：原图 + 附属视频 + 缩略图 + rel 映射 + 收藏。

        调用方须持 _ADMIN_LOCK 且 target 已存在。新建相册与移入已有相册共用此逻辑。
        """
        # 读旧索引的 liveVideos / thumbs，搬家时一起带上附属文件与现成缩略图。
        info_by_rel: dict[str, tuple[str, str]] = {}
        try:
            strings = json.loads((self.cache / "strings.json").read_text(encoding="utf-8"))
            paths = strings.get("paths") or []
            lives = strings.get("liveVideos") or []
            thumbs = strings.get("thumbs") or []
            for i, p in enumerate(paths):
                p = str(p or "").replace("\\", "/")
                if p:
                    info_by_rel.setdefault(p, (
                        str(lives[i] or "") if i < len(lives) else "",
                        str(thumbs[i] or "") if i < len(thumbs) else "",
                    ))
        except Exception:  # noqa: BLE001
            pass

        moved: list[dict] = []
        missing: list[str] = []
        stamp = int(time.time())
        moves_data = self._read_moves()
        moves = moves_data["moves"]
        target_resolved = target.resolve()
        for rel in rels:
            src = self._safe_rel(rel)
            if src is None or not src.is_file() or target_resolved in src.parents:
                missing.append(rel)
                continue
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
            extra_rel, thumb_rel = info_by_rel.get(rel, ("", ""))
            # 动态照片的附属视频跟着搬，并同步 rel 映射
            if extra_rel:
                esrc = self._safe_rel(extra_rel)
                if esrc is not None and esrc.is_file():
                    edst = target / esrc.name
                    if edst.exists():
                        edst = edst.with_name(f"{edst.stem}~{stamp}{edst.suffix}")
                    try:
                        shutil.move(str(esrc), str(edst))
                        moves[extra_rel] = f"{root_name}/{name}/{edst.name}"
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
            moves[rel] = new_rel
            moved.append({"from": rel, "to": new_rel, "thumb": new_thumb_rel})

        if moved:
            self._write_moves(moves_data)
            # 收藏清单以 rel 为主键，同步改到新位置，避免收藏夹丢图
            fav_map = {m["from"]: m["to"] for m in moved}
            with _FAV_LOCK:
                favs = self._favorites_read()
                new_favs = list(dict.fromkeys(fav_map.get(r, r) for r in favs))
                if new_favs != favs:
                    self._favorites_write(new_favs)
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
        with _ADMIN_LOCK:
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

    def api_album_delete(self) -> None:
        """把整个相册目录（原图、附属文件、缩略图）移入回收站，记录成一张相册卡片。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        root_name = self._album_root_name()
        root = self.photos / root_name
        with _ADMIN_LOCK:
            actual = self._find_album_dir(root, body.get("album"))
            if actual is None:
                self._json_no_store({"ok": False, "error": "相册不存在"}, 404)
                return
            src_dir = root / actual
            rel = f"{root_name}/{actual}"
            dst = self.recycle_path / root_name / actual
            if dst.exists():
                dst = dst.with_name(f"{actual}~{int(time.time())}")
            # 收集 .cache/thumbnail 下该相册的镜像缩略图：(照片 rel, 缩略图 rel)
            thumb_root = self._safe_thumb_dest(rel)
            thumb_map: list[tuple[str, str]] = []
            if thumb_root is not None and thumb_root.is_dir():
                for tp in thumb_root.rglob("*"):
                    if tp.is_file() and tp.name.endswith(".thumb.webp"):
                        t_rel = tp.resolve().relative_to(self.thumb.resolve()).as_posix()
                        thumb_map.append((t_rel[:-len(".thumb.webp")], t_rel))
            count = sum(1 for f in src_dir.rglob("*") if f.is_file())
            # 封面优先手动封面，其次目录里第一张有缩略图的图片
            in_thumbs = sorted(p for p, _ in thumb_map if p.startswith(rel + "/"))
            cover_rel = str(self._read_cover().get("albums", {}).get(actual) or "").replace("\\", "/").lstrip("/")
            if cover_rel not in in_thumbs:
                cover_rel = next((p for p in in_thumbs
                                  if p.lower().endswith((".jpg", ".jpeg", ".png", ".avif", ".webp", ".heic"))), "")
                if not cover_rel:
                    cover_rel = in_thumbs[0] if in_thumbs else ""
            if cover_rel.startswith(rel + "/") and dst.name != actual:
                cover_rel = f"{root_name}/{dst.name}/" + cover_rel[len(rel) + 1:]
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_dir), str(dst))
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"移动相册失败：{exc}"}, 500)
                return
            # 缩略图跟着进回收站 .thumbs/（与照片 rel 哈希对应），并清掉 .cache 里的旧目录
            for p_rel, t_rel in thumb_map:
                tp = self._safe_thumb_dest(t_rel)
                if tp is None or not tp.is_file():
                    continue
                tdst = self._trash_thumb_path(p_rel)
                try:
                    tdst.parent.mkdir(parents=True, exist_ok=True)
                    if not tdst.exists():
                        shutil.move(str(tp), str(tdst))
                    else:
                        tp.unlink()
                except OSError:  # noqa: BLE001
                    pass
            if thumb_root is not None and thumb_root.is_dir():
                shutil.rmtree(thumb_root, ignore_errors=True)
            trash_rel = dst.resolve().relative_to(self.recycle_path.resolve()).as_posix()
            data = self._read_delete()
            data["deleted_dirs"].append({
                "name": actual, "rel": rel, "trash_rel": trash_rel,
                "deleted_at": datetime.now().isoformat(timespec="seconds"),
                "count": count, "cover_rel": cover_rel,
            })
            self._write_delete(data)
        self._json_no_store({"ok": True, "name": actual, "rel": rel, "count": count})

    def api_album_restore(self) -> None:
        """从回收站恢复整个相册目录与缩略图。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        rel = str(body.get("rel") or "").replace("\\", "/").lstrip("/")
        if not rel:
            self._json_no_store({"ok": False, "error": "请选择相册"}, 400)
            return
        with _ADMIN_LOCK:
            data = self._read_delete()
            idx = next((i for i, d in enumerate(data["deleted_dirs"])
                        if isinstance(d, dict) and str(d.get("rel") or "") == rel), -1)
            if idx < 0:
                self._json_no_store({"ok": False, "error": "回收站里没有这个相册"}, 404)
                return
            entry = data["deleted_dirs"][idx]
            src = self._trash_dir_resolve(str(entry.get("trash_rel") or ""))
            if src is None:
                data["deleted_dirs"].pop(idx)
                self._write_delete(data)
                self._json_no_store({"ok": False, "error": "回收站目录已丢失"}, 404)
                return
            root_name = self._album_root_name()
            root = self.photos / root_name
            dst = root / str(entry.get("name") or src.name)
            if dst.exists():
                self._json_no_store({"ok": False, "error": "同名相册已存在"}, 409)
                return
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
            except OSError as exc:  # noqa: BLE001
                self._json_no_store({"ok": False, "error": f"恢复相册失败：{exc}"}, 500)
                return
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
            data["deleted_dirs"].pop(idx)
            self._write_delete(data)
        self._json_no_store({"ok": True, "name": dst.name, "rel": f"{root_name}/{dst.name}"})

    def api_album_purge(self) -> None:
        """永久删除回收站里的相册目录与缩略图，写墓碑防止旧索引里复活。"""
        if not self.is_admin():
            self._json_no_store({"ok": False, "error": "需要管理模式密码"}, 401)
            return
        body = self._body_json()
        rel = str(body.get("rel") or "").replace("\\", "/").lstrip("/")
        if not rel:
            self._json_no_store({"ok": False, "error": "请选择相册"}, 400)
            return
        with _ADMIN_LOCK:
            data = self._read_delete()
            idx = next((i for i, d in enumerate(data["deleted_dirs"])
                        if isinstance(d, dict) and str(d.get("rel") or "") == rel), -1)
            if idx < 0:
                self._json_no_store({"ok": False, "error": "回收站里没有这个相册"}, 404)
                return
            entry = data["deleted_dirs"][idx]
            src = self._trash_dir_resolve(str(entry.get("trash_rel") or ""))
            if src is not None:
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
            purged = set(str(x) for x in data.get("purged", []) if isinstance(x, str))
            purged.add(str(entry.get("rel") or rel).rstrip("/") + "/")
            data["purged"] = sorted(purged)
            data["deleted_dirs"].pop(idx)
            self._write_delete(data)
            self._prune_empty_trash_dirs()
        self._json_no_store({"ok": True, "name": str(entry.get("name") or ""), "rel": rel})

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
        with _ADMIN_LOCK:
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
            "/api/admin/album-move": self.api_album_move,
            "/api/admin/album-delete": self.api_album_delete,
            "/api/admin/album-restore": self.api_album_restore,
            "/api/admin/album-purge": self.api_album_purge,
            "/api/admin/download": self.api_download,
            "/api/favorites": self.api_favorites_set,
            "/api/tools/start": self.api_tools_start,
            "/api/tools/cancel": self.api_tools_cancel,
            "/api/tools/transcode-start": self.api_transcode_start,
            "/api/tools/transcode-cancel": self.api_transcode_cancel,
            "/api/tools/classify-start": self.api_classify_start,
            "/api/tools/classify-cancel": self.api_classify_cancel,
            "/api/tools/install-deps-start": self.api_install_deps_start,
            "/api/tools/download-model-start": self.api_download_model_start,
            "/api/tools/setup-cancel": self.api_setup_cancel,
        }
        fn = routes.get(path)
        if fn is None:
            self.send_error(404)
            return
        try:
            fn()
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
        with _FAV_LOCK:
            rels = self._favorites_read()
            if add and rel not in rels:
                rels.append(rel)
            elif not add and rel in rels:
                rels.remove(rel)
            self._favorites_write(rels)
        self._json_no_store({"ok": True, "rels": rels})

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


    # ---------- 相册导入工具 ----------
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
            "workers": workers,
            "cpuCores": os.cpu_count() or 1,
            "adminEnabled": self._admin_enabled(),
            "authed": self.is_admin(),
            "transcodeEnabled": os.name == "nt" and (here / "media_transcode.py").is_file()
                                and (here / "tools.json").is_file() and (here / "bin").is_dir(),
            "classifyEnabled": os.name == "nt" and (here / "ai_classify.py").is_file()
                               and (here / "tags.json").is_file(),
            "depsReady": _classify_python(here)[1],
            "modelReady": _model_ready(here),
            "version": "0.0.1",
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
        obj = {
            "ok": True,
            "imageExt": cfg.get("ImageOutputExt") or ".avif",
            "videoExt": cfg.get("VideoOutputExt") or ".venc.mp4",
            "imageQuality": image_q,
            "imageTools": image_tools,
            "videoModes": video_modes,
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
        raw_src = str(body.get("source") or "").strip()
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
        try:
            workers = int(body.get("workers") or 0)
        except Exception:  # noqa: BLE001
            workers = 0
        if workers < 1:
            workers = 8

        with _TOOLS_LOCK:
            proc = _TRANS_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_no_store({"ok": False, "error": "已有转码任务在运行"}, code=409)
                return
            # 记录写进用户选的目标输出目录，产物与记录同处；每个目录只留最后一次。
            status_path, events_path, log_path = _transcode_paths(dst)
            cmd = [sys.executable, str(script), command, str(source), str(dst),
                   "--yes", "--no-pause", "--quiet",
                   "--mode", "all", "--workers", str(workers),
                   "--encoder", encoder,
                   "--progress-jsonl", str(events_path),
                   "--progress-status", str(status_path)]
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
            _TRANS_JOB.update(proc=proc, status_path=status_path,
                              events_path=events_path, log_path=log_path,
                              source=str(source), dst=str(dst),
                              finalized=False, cmd=cmd)
        self._json_no_store({"ok": True, "pid": proc.pid,
                             "source": str(source), "dst": str(dst),
                             "started": job_started,
                             "imageQualities": image_qualities,
                             "showDetails": show_details})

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

    def api_tools_start(self) -> None:
        if not self._tools_authorized():
            self._tools_denied()
            return
        here = Path(__file__).resolve().parent
        if not (os.name == "nt" and (here / "gen_album.py").is_file()):
            self._json_no_store({"ok": False, "error": "当前服务端不是 Windows，导入工具不可用"}, code=403)
            return
        body = self._body_json()
        # 相册目录只能来自服务端配置（serve_state.json → self.photos），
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
            else:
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
            _atomic_json(status_path, {
                "version": 1, "state": "starting", "stage": "启动",
                "pid": proc.pid, "started": time.time(), "finished": None,
                "source": str(source), "mode": mode, "workers": workers,
                "done": 0, "cached": 0, "failed": 0, "total": 0,
                "reused": 0, "progress": 0, "process_started": None,
                "message": "正在启动生成器…",
            })
            _TOOLS_JOB.update(proc=proc, status_path=status_path, events_path=events_path,
                              log_path=log_path, source=str(source), finalized=False, cmd=cmd)
        self._json_no_store({"ok": True, "pid": proc.pid, "source": str(source)})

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
            "version": 1, "state": "idle", "stage": "", "message": "",
            "done": 0, "cached": 0, "failed": 0, "total": 0,
            "reused": 0, "progress": 0, "process_started": None,
            "started": None, "finished": None, "source": "",
        })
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
                _reload_album_paths(Path(source))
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
        status.update(total=total, reused=reused, progress=progress,
                      speed=round(speed, 2), eta=round(eta, 1))
        status["running"] = running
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
            thumb = self._ensure_trash_thumb(rel) if rel else None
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
            src = self._trash_resolve(rel) if rel else None
            if src is None:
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
        path = self.translate_path(self.path)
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
    class H(AlbumHandler):
        pass
    H.site = site
    H.data = data
    H.cache = cache
    H.thumb = thumb
    H.photos = photos
    H.photos_prefix = prefix
    H.config_path = cfg_path
    H.admin_path = data / ADMIN_FILE
    H.delete_path = data / DELETE_FILE
    H.cover_path = data / COVER_FILE
    H.favorites_path = data / FAVORITES_FILE
    H.moves_path = data / MOVES_FILE
    H.recycle_path = data / RECYCLE_DIR
    return H


def _write_state(path: Path, state: dict) -> None:
    """原子写 serve_state.json，避免写到一半被守护进程重启读坏。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def main():
    here = Path(__file__).resolve().parent
    cfg_path = here / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}

    def resolve(value, default):
        p = Path(value if value else default)
        return p if p.is_absolute() else (here / p)

    out = cfg.get("output", {})
    srv = cfg.get("server", {})
    state_path = here / "serve_state.json"

    parser = argparse.ArgumentParser(description="静态相册 HTTP 服务")
    parser.add_argument("--port", type=int, default=int(srv.get("port", 50001)))
    parser.add_argument("--host", default=srv.get("host", "0.0.0.0"))
    parser.add_argument("--source", metavar="DIR",
                        help="相册数据根目录（含原图以及 .thumb / .albumdata 子目录）。"
                             "首次在路由器上部署时传一次，路径会写入 serve_state.json，之后无需再传。")
    parser.add_argument("--write-state", action="store_true",
                        help="只把 --source 解析出的路径写入 serve_state.json 后退出，不启动服务。")
    args = parser.parse_args()

    # --source：把相册根目录及其派生路径落到状态文件，实现"输入一次就记住"。
    # site（前端静态文件）始终用程序目录下的 site/，与相册数据目录无关。
    if args.source:
        src = Path(args.source).expanduser()
        if not src.is_absolute():
            src = (Path.cwd() / src).resolve()
        site = here / "site"
        state = {
            "source": str(src),
            "thumb": str(src / ".cache" / "thumbnail"),
            "data": str(src / ".albumdata"),
            "cache": str(src / ".cache"),
            "site": str(site),
        }
        _write_state(state_path, state)
        print(f"\n  已写入 {state_path}")
        for key in ("source", "thumb", "data", "cache", "site"):
            print(f"    {key:<7} {state[key]}")
        # 顺手提示每一项是否存在，部署时少走弯路
        for key in ("source", "thumb", "data", "cache", "site"):
            if not Path(state[key]).exists():
                print(f"    [警告] {key} 路径不存在：{state[key]}")
        if args.write_state:
            print("\n  仅写入配置，服务未启动。\n")
            return
        print()
    elif args.write_state:
        parser.error("--write-state 需要同时指定 --source")

    # 读取状态文件（由 gen_album.py 或上面的 --source 写入），退回 config 默认值。
    state: dict = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}

    def state_path_or(key: str, fallback: Path) -> Path:
        value = state.get(key)
        return Path(value) if value else fallback

    site = state_path_or("site", resolve(out.get("site_dir"), "site"))
    photos = state_path_or("source", Path(cfg.get("source_dir", "05.photo")))
    if not photos.is_absolute():
        photos = here / photos
    # data/cache/thumb 都在源目录内部，fallback 直接基于 photos 构造，
    # 与 gen_album.resolve_paths 的"去首段源目录名"规则保持一致。
    data = state_path_or("data", photos / ".albumdata")
    cache = state_path_or("cache", photos / ".cache")
    thumb = state_path_or("thumb", photos / ".cache" / "thumbnail")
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
        delete_file = data / DELETE_FILE
        if not delete_file.exists():
            delete_file.write_text(json.dumps({"version": 1, "items": [], "purged": []},
                                              ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    handler = build_handler(site, data, cache, thumb, photos, prefix, cfg_path)
    handler.info_cache_path = cache / "info_cache.json"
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
