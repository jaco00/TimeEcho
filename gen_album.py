#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_album.py — 静态相册生成器

扫描照片源目录，从 EXIF 提取拍摄时间与 GPS，把同名视频归入对应照片，
生成缩略图（WebP，自适应尺寸）与静态数据（二进制 layout.bin + 人看的 layout.json），
供前端照片墙 / 相册 / 地图使用。缩略图与 EXIF 分开处理：默认复用已有缩略图，
补 EXIF 只重解析元数据；只有配置变更 / --regen-thumbs / --force 才重生成缩略图。

用法：
    python gen_album.py                          # 增量生成；完成后自动启动 serve.py
    python gen_album.py --source D:\\photos       # 直接指定照片源目录（覆盖 config）
    python gen_album.py --regen-thumbs           # 只强制重新生成全部缩略图（EXIF 走增量）
    python gen_album.py --refresh-exif           # 只重新解析 EXIF，复用已有缩略图
    python gen_album.py --force                  # 强制全量重建所有数据（清断点）
    python gen_album.py --source D:\\photos --force  # 换目录并全量重建
    python gen_album.py --workers 4              # 覆盖进程数
    python gen_album.py --no-serve               # 生成后不自动启动服务
    python gen_album.py --config xxx.json        # 换配置文件
    python initalbum.py                          # 初始化相册目录 + 写配置 + 设置管理密码（推荐入口）
    python gen_album.py --set-pwd                # 旧版兼容入口，建议改用上面的脚本
    python gen_album.py --purge-recycle          # 确认删除 delete.json 里的文件并重新扫描
    python gen_album.py --keep-recycle           # 保留 delete.json 记录，跳过删除提示
"""
from __future__ import annotations

import os
import sys
import re
import io
import json
import math
import time
import struct
import shutil
import argparse
import getpass
import hashlib
import secrets
import subprocess
import zlib
import warnings
import traceback
from datetime import datetime
from pathlib import Path

from geo_names import GeoNames  # 离线 GPS -> 城市（GeoNames 规则）
from exif_read import read_detail as extract_exif_detail  # 详细 EXIF（生成期写入静态 exif.json）

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- 依赖自举
def ensure_dependencies() -> bool:
    """依赖 Pillow（13+ 支持 AVIF）与 Rich（进度条）。缺失则自动 pip 安装。"""
    need: list[str] = []
    try:
        import PIL  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        need.append("Pillow>=13")
    try:
        import rich  # noqa: F401
    except ImportError:
        need.append("rich>=13")
    # ffmpeg/ffprobe 由用户放在项目 bin/ 目录，不再自动下载。
    if not need:
        return True
    print(f"[deps] 缺少依赖：{', '.join(need)}，正在自动安装 ...")
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--quiet", *need]
        )
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[deps] 自动安装失败：{exc}")
        print(f"      请手动执行：pip install {' '.join(need)}")
        return False


# ---------------------------------------------------------------- 进度条
class Progress:
    """Rich 驱动的进度条：转圈 + 细长条 + 百分比 + 计数 + 速度 + ETA。

    对外保留 tick()/done()/close() 三个方法，调度代码无需改动。
    Rich 自动处理终端宽度、刷新节流、非 TTY（日志重定向）降级。
    """

    def __init__(self, total: int, label: str, width: int = 26):
        from rich.progress import (
            BarColumn,
            MofNCompleteColumn,
            Progress as RichProgress,
            SpinnerColumn,
            TaskProgressColumn,
            TextColumn,
            TimeElapsedColumn,
            TimeRemainingColumn,
        )

        self.total = max(total, 1)
        self.label = label
        self._rp = RichProgress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(bar_width=width),
            TaskProgressColumn(),
            MofNCompleteColumn(),
            TextColumn("·"),
            TimeElapsedColumn(),
            TextColumn("eta"),
            TimeRemainingColumn(),
            transient=False,
        )
        self._task = self._rp.add_task(label, total=self.total)
        self._rp.start()
        self.closed = False

    def tick(self, k: int = 1) -> None:
        if self.closed:
            return
        self._rp.update(self._task, advance=k)

    def log(self, message: str) -> None:
        """在进度条上方打印一行（Rich 会暂停 Live 再恢复，不冲乱进度条）。"""
        if self.closed:
            print(message)
        else:
            self._rp.console.print(message)

    def done(self) -> None:
        if self.closed:
            return
        self._rp.update(self._task, completed=self.total)
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._rp.stop()


# ---------------------------------------------------------------- 管理模式 / 回收站
ADMIN_FILE = "admin.json"
DELETE_FILE = "delete.json"
COVER_FILE = "cover.json"
RECYCLE_DIR = "recyclebin"  # 位于 .albumdata/recyclebin，随持久化数据一起备份
PBKDF2_ITERATIONS = 200_000


def hash_password(password: str, salt: bytes | None = None) -> dict:
    """PBKDF2-HMAC-SHA256，盐随机；结果只写进 .albumdata/admin.json，不下发前端。"""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "version": 1,
        "salt": salt.hex(),
        "hash": digest.hex(),
        "iterations": PBKDF2_ITERATIONS,
    }


def prompt_new_password() -> str | None:
    """交互输入两次密码；空串 = 跳过，不一致 = 返回 None 让调用方重试。"""
    try:
        first = getpass.getpass("  设置管理密码（直接回车跳过）: ")
        if not first:
            return ""
        second = getpass.getpass("  再输入一次确认: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return ""
    return first if first == second else None


def write_admin(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_delete(path: Path) -> dict:
    """读 delete.json；坏文件按空表处理，不让生成流程崩掉。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            return raw
    except Exception:  # noqa: BLE001
        pass
    return {"version": 1, "items": []}


def write_delete(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_cover(path: Path) -> dict[str, str]:
    """读 cover.json：{version, albums: {相册名: 原图相对路径}}。

    坏文件按空表处理，不让生成流程崩掉。值统一规范成 '/' 分隔、去扩展名，
    与记录的 rel 去扩展名后比对，兼容用户填 .webp / .avif 等任意扩展名。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        albums = raw.get("albums") if isinstance(raw, dict) else None
        if isinstance(albums, dict):
            out: dict[str, str] = {}
            for name, rel in albums.items():
                if isinstance(name, str) and isinstance(rel, str):
                    key = os.path.splitext(rel.strip().replace("\\", "/").lstrip("/"))[0]
                    if key:
                        out[name] = key
            return out
    except Exception:  # noqa: BLE001
        pass
    return {}


def file_uri(p: Path) -> str:
    try:
        return p.resolve().as_uri()
    except Exception:  # noqa: BLE001
        return p.as_posix()


def _console():
    from rich.console import Console
    return Console()


def purge_recycle(source: Path, data_dir: Path, recycle_dir: Path,
                  assume_yes: bool, assume_no: bool) -> bool:
    """扫描前询问是否彻底删除 delete.json 里的文件。

    每个 id 同时检查 A=相册原位置、B=回收站位置，列出到底在哪；
    确认后两个位置存在的都删，并清空 delete.json。
    返回 True 表示已经清空（调用方应重新扫描）。
    """
    delete_path = data_dir / DELETE_FILE
    if not delete_path.exists():
        return False
    data = read_delete(delete_path)
    items = data["items"]
    if not items:
        return False

    recycle = recycle_dir
    console = _console()
    # 路径 -> 存在位置集合
    rows: list[tuple[object, str, str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        rel = str(it.get("rel") or "").strip().replace("\\", "/").lstrip("/")
        if not rel:
            continue
        a = source / rel
        b = recycle / rel
        a_ok, b_ok = a.is_file(), b.is_file()
        mark = "相册+垃圾桶" if a_ok and b_ok else ("相册" if a_ok else ("垃圾桶" if b_ok else "仅元数据"))
        rows.append((it, rel, mark, ("A" if a_ok else "") + ("B" if b_ok else "")))

    if not rows:
        return False

    from rich.text import Text
    from rich.table import Table
    table = Table(title="回收站待彻底删除清单", expand=False)
    table.add_column("位置")
    table.add_column("id", justify="right")
    table.add_column("原路径（点击可在资源管理器中打开）")

    counts = {"相册+垃圾桶": 0, "相册": 0, "垃圾桶": 0, "仅元数据": 0}
    for it, rel, mark, _ in rows:
        counts[mark] = counts.get(mark, 0) + 1

    console.print()
    console.print(f"  [bold]delete.json 记录了 {len(rows)} 项待彻底删除：[/bold] "
                  f"相册+垃圾桶 {counts.get('相册+垃圾桶', 0)} · "
                  f"仅相册 {counts.get('相册', 0)} · "
                  f"仅垃圾桶 {counts.get('垃圾桶', 0)} · "
                  f"仅元数据 {counts.get('仅元数据', 0)}")

    for it, rel, mark, _ in rows[:20]:
        target_a, target_b = source / rel, recycle / rel
        parts: list[Text] = []
        if target_a.exists():
            parts.append(Text("相册", style="bold cyan"))
            parts.append(Text(" ", style=""))
            parts.append(Text(target_a.as_posix(), style=f"link {file_uri(target_a)}"))
        if target_b.exists():
            if parts:
                parts.append(Text("  |  ", style=""))
            parts.append(Text("垃圾桶", style="bold magenta"))
            parts.append(Text(" ", style=""))
            parts.append(Text(target_b.as_posix(), style=f"link {file_uri(target_b)}"))
        if not parts:
            parts.append(Text("（两个位置都没有文件，仅清理元数据）", style="dim"))
        combined = Text()
        for p in parts:
            combined.append(p)
        table.add_row(mark, str(it.get("id", "")), combined)
    console.print(table)
    if len(rows) > 20:
        console.print(f"  … 其余 {len(rows) - 20} 项见 {data_dir / 'purge-list.txt'}")

    # 完整清单落盘，方便核对
    try:
        list_path = data_dir / "purge-list.txt"
        with list_path.open("w", encoding="utf-8") as fh:
            for it, rel, mark, _ in rows:
                fh.write(f"[{mark}] id={it.get('id', '')}  {rel}\n")
    except Exception:  # noqa: BLE001
        pass

    if assume_no:
        console.print("  [dim]--keep-recycle：保留 delete.json，跳过删除。[/dim]")
        return False

    if not assume_yes:
        if not sys.stdin.isatty():
            console.print("  [yellow]非交互终端，跳过彻底删除；需要删除请加 --purge-recycle。[/yellow]")
            return False
        try:
            answer = input(f"  是否彻底删除以上 {len(rows)} 项？[y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if answer not in ("y", "yes"):
            console.print("  [dim]已取消，delete.json 保持不变。[/dim]")
            return False

    removed_files = 0
    for it, rel, mark, _ in rows:
        for base in (source, recycle):
            target = base / rel
            if target.is_file():
                try:
                    target.unlink()
                    removed_files += 1
                except OSError as exc:  # noqa: BLE001
                    console.print(f"  [red]删除失败 {target}：{exc}[/red]")
        # 配对视频 / 附带文件（extras 与真实文件同时存在时一起清）
        for extra in it.get("extras") or []:
            erel = str(extra).strip().replace("\\", "/").lstrip("/")
            if not erel:
                continue
            for base in (source, recycle):
                target = base / erel
                if target.is_file():
                    try:
                        target.unlink()
                        removed_files += 1
                    except OSError:  # noqa: BLE001
                        pass

    write_delete(delete_path, {"version": 1, "items": []})
    console.print(f"  [green]已彻底删除 {removed_files} 个文件，清空 delete.json。[/green]")
    # 空目录顺手清掉（只删空的，非空保留）
    try:
        if recycle.is_dir() and not any(recycle.iterdir()):
            recycle.rmdir()
    except OSError:
        pass
    return True


# ---------------------------------------------------------------- EXIF 工具
DATE_RE = re.compile(
    r"(20\d{2})[-_:./]?(\d{2})[-_:./]?(\d{2})[T _\-]?(\d{2})[:-]?(\d{2})[:-]?(\d{2})"
)


def parse_datetime(value: str) -> int | None:
    """把 'YYYY:MM:DD HH:MM:SS' 或文件名里的日期串解析为 Unix 秒。"""
    if not value:
        return None
    m = DATE_RE.search(str(value))
    if not m:
        return None
    try:
        y, mo, d, h, mi, s = (int(x) for x in m.groups())
        import datetime as _dt
        return int(_dt.datetime(y, mo, d, h, mi, s).timestamp())
    except (ValueError, OverflowError):
        return None


def exif_pick_datetime(exif) -> str | None:
    """DateTimeOriginal 在 ExifIFD(34665)->36867；顶层 306 兜底。"""
    try:
        eifd = exif.get_ifd(34665)
    except Exception:
        eifd = {}
    for source in (eifd, exif):
        for tag in (36867, 36868, 306):
            value = source.get(tag)
            if value:
                return str(value)
    return None


def dms_to_float(dms, ref: str) -> float:
    try:
        d, m, s = float(dms[0]), float(dms[1]), float(dms[2])
        value = d + m / 60.0 + s / 3600.0
    except Exception:
        return 0.0
    return -value if str(ref).upper() in ("S", "W") else value


def parse_gps(exif) -> tuple[float, float] | None:
    try:
        gps = exif.get_ifd(34853)
    except Exception:
        return None
    if not gps or 2 not in gps or 4 not in gps:
        return None
    lat = dms_to_float(gps[2], gps.get(1, "N"))
    lon = dms_to_float(gps[4], gps.get(3, "E"))
    # 损坏的 EXIF（NaN/inf）不能当作有效 GPS：写进 layout.bin 后前端
    # cellKey/project 会因 NaN 抛错，中断地图渲染链。这里直接丢弃。
    import math as _math
    if not (_math.isfinite(lat) and _math.isfinite(lon)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if lat == 0.0 and lon == 0.0:
        return None
    return round(lat, 6), round(lon, 6)


# WGS-84 -> GCJ-02（火星坐标），海外坐标原样保留
_PI = math.pi
_A = 6378245.0
_EE = 0.00669342162296594323


def _out_of_china(lat: float, lon: float) -> bool:
    return not (73.66 < lon < 135.05 and 3.86 < lat < 53.55)


def _trans_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * _PI) + 40.0 * math.sin(y / 3.0 * _PI)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * _PI) + 320 * math.sin(y * _PI / 30.0)) * 2.0 / 3.0
    return ret


def _trans_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * _PI) + 40.0 * math.sin(x / 3.0 * _PI)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * _PI) + 300.0 * math.sin(x / 30.0 * _PI)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    if _out_of_china(lat, lon):
        return lat, lon
    dlat = _trans_lat(lon - 105.0, lat - 35.0)
    dlon = _trans_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * _PI
    magic = 1.0 - _EE * math.sin(radlat) ** 2
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sqrtmagic) * _PI)
    dlon = (dlon * 180.0) / (_A / sqrtmagic * math.cos(radlat) * _PI)
    return round(lat + dlat, 6), round(lon + dlon, 6)


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """GCJ-02 反解回 WGS-84：GeoNames 是 WGS-84，反查城市前要用。"""
    if _out_of_china(lat, lon):
        return lat, lon
    wlat, wlon = lat, lon
    for _ in range(5):
        glat, glon = wgs84_to_gcj02(wlat, wlon)
        wlat -= glat - lat
        wlon -= glon - lon
    return round(wlat, 6), round(wlon, 6)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def thumb_edge_for(w: int, h: int, params: dict) -> int:
    """按宽高比 + 屏幕像素比决定缩略图长边，保证照片墙里物理像素 1:1 且不浪费空间。

    justified 布局里一张图的显示尺寸是 CSS 像素：宽 = ar × 行高，高 = 行高。
    行高浮动上限 = 目标行高 × (1 + 容差) = row_h × 1.5。
    CSS 像素不等于物理像素：150% 缩放屏上 1 CSS px = 1.5 物理像素，
    因此缩略图要按 dpr 放大才不糊。

    缩略图按长边等比缩放（存 edge × edge/ar）：
      横图(ar≥1) 长边=宽，需 edge ≥ ar × 行高上限 × dpr
      竖图(ar<1) 长边=高，需 edge ≥ 行高上限 × dpr
    统一为 edge = max(ar, 1) × row_h × 1.5 × dpr，夹在 [min_edge, max_edge]。

    dpr=1 时标准横图(ar=1.33, row_h=300)约 600px；
    dpr=1.5 时约 900px；竖图分别是 450/675px。
    """
    if params.get("thumb_sizing", "fixed") == "fixed":
        return int(params["thumb_size"])
    ar = (w or 1) / (h or 1)
    row_h = int(params.get("target_row_height", 300))
    dpr = float(params.get("dpr", 1.0))
    max_row_h = row_h * 1.5                      # 行高浮动上限（CSS px）
    edge = math.ceil(max(ar, 1.0) * max_row_h * dpr)
    return max(int(params["thumb_min_edge"]), min(int(params["thumb_max_edge"]), edge))


def match_place(gps, places: list[dict]) -> int:
    if not gps:
        return 0
    lat, lon = gps
    best, best_d = 0, float("inf")
    for idx, place in enumerate(places, start=1):
        d = haversine_km(lat, lon, place["lat"], place["lon"])
        if d <= place.get("radius_km", 50) and d < best_d:
            best, best_d = idx, d
    return best


# ---------------------------------------------------------------- 视频工具
def resolve_bin_tool(cfg: dict, key: str, name: str, root: Path) -> str | None:
    """解析外部工具路径：config 显式路径（可相对项目根）> 项目 bin/ > PATH。不下载。"""
    explicit = cfg.get("video", {}).get(key, "")
    candidates = []
    if explicit:
        candidates.append(resolve(root, explicit))
    candidates.append(root / "bin" / name)
    for p in candidates:
        if p.is_file():
            return str(p)
    found = shutil.which(name)
    return found


def probe_duration(abs_path: str, ffprobe: str | None, ffmpeg: str | None) -> float:
    """读取视频时长（秒）：ffprobe（最准）> mvhd 解析 > ffmpeg -i stderr。"""
    if ffprobe:
        try:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", abs_path],
                capture_output=True, text=True, errors="replace", timeout=20,
            )
            if r.returncode == 0 and r.stdout.strip():
                return round(float(r.stdout.strip().splitlines()[0]), 2)
        except Exception:  # noqa: BLE001
            pass
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in (".mp4", ".m4v", ".mov"):
        try:
            with open(abs_path, "rb") as fh:
                head = fh.read(min(os.path.getsize(abs_path), 2 * 1024 * 1024))
            idx = head.find(b"mvhd")
            if idx >= 0:
                ver = head[idx + 4]
                if ver == 0:
                    ts = int.from_bytes(head[idx + 16:idx + 20], "big")
                    du = int.from_bytes(head[idx + 20:idx + 24], "big")
                else:
                    ts = int.from_bytes(head[idx + 24:idx + 28], "big")
                    du = int.from_bytes(head[idx + 28:idx + 36], "big")
                if ts:
                    return round(du / ts, 2)
        except Exception:  # noqa: BLE001
            pass
    if ffmpeg:
        try:
            r = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", abs_path],
                capture_output=True, text=True, errors="replace", timeout=20,
            )
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", r.stderr)
            if m:
                return round(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), 2)
        except Exception:  # noqa: BLE001
            pass
    return 0.0


def extract_video_cover(abs_path: str, thumb_abs: str, params: dict) -> tuple[int, int] | None:
    """用 ffmpeg 抽一帧 → WebP 封面。失败返回 None（调用方回退占位图）。"""
    ffmpeg = params.get("ffmpeg_exe")
    if not ffmpeg:
        return None
    from PIL import Image as _Image
    seek = float(params.get("video_cover_seek", 0.4))
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", str(seek),
             "-i", abs_path, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True, timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        with _Image.open(io.BytesIO(proc.stdout)) as frame:
            edge = thumb_edge_for(frame.width, frame.height, params)
            im = frame.convert("RGB")
            im.thumbnail((edge, edge), _Image.LANCZOS)
            im.save(thumb_abs, "WEBP", quality=params["thumb_quality"])
            return im.size
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- worker
def process_file(task: tuple) -> dict:
    """在子进程里处理单个文件：解析 EXIF + 生成缩略图。返回紧凑元数据。"""
    from PIL import Image, ImageOps, ImageDraw, ImageFile

    # 部分老 JPEG 的尾部数据不完整：系统看图软件会容错打开，但 Pillow 默认严格
    # 模式在 load() 时抛 "broken data stream when reading image file"。
    # 开启容错后按可解码部分生成缩略图，避免整张照片被丢掉。
    ImageFile.LOAD_TRUNCATED_IMAGES = True

    # 手机全景 AVIF 很容易超过 Pillow 默认 8947 万像素阈值（本库有一张
    # 19000×7362 = 139,878,000 像素），会刷 DecompressionBombWarning。
    # 按配置抬高阈值，既消除噪音，又保留一个明确的防爆上限；设 0 可关闭检查。
    try:
        Image.MAX_IMAGE_PIXELS = int(params.get("image_max_pixels", 300_000_000)) or None
    except Exception:  # noqa: BLE001
        Image.MAX_IMAGE_PIXELS = 300_000_000

    abs_path, rel_path, rid, params = task
    # 限制 AVIF 解码器内部线程：默认它用满 os.cpu_count()，
    # 8 进程 × 20 线程会吃满全部核心。设为 1 才让"8 进程=8 核"名副其实。
    try:
        import PIL.AvifImagePlugin as _avif_plugin

        _avif_plugin.DEFAULT_MAX_THREADS = max(0, int(params.get("codec_threads", 1)))
    except Exception:  # noqa: BLE001
        pass
    is_video = rel_path.lower().endswith(tuple(params["video_ext"]))
    result = {
        "id": rid,
        "rel": rel_path,
        "name": os.path.basename(rel_path),
        "ts": None,
        "gps": None,
        "camera": "",
        "tw": 0,
        "th": 0,
        "size": 0,
        "is_video": is_video,
        "duration": 0.0,
        "is_live": False,
        "thumb": None,
        "error": None,
    }
    recorded: list = []

    try:
        result["size"] = os.path.getsize(abs_path)
        # 缩略图目标路径
        if params["thumb_layout"] == "hashed":
            thumb_rel = f"{rid >> 8:03x}/{rid & 0xFF:02x}/{rid}.webp"
        else:
            # 保留完整文件名（含原扩展名）+ .thumb.webp，避免撞名：
            # 旧规则 aaa.avif → aaa.webp，若同目录另有 aaa.webp 原图则两者缩略图
            # 都指向 aaa.webp 互相覆盖（实际数据里已有 8 组这种情况）。
            # 新规则 aaa.avif → aaa.avif.thumb.webp、aaa.webp → aaa.webp.thumb.webp，
            # 两者互不冲突；缩略图与原图也不再同名。
            thumb_rel = rel_path + ".thumb.webp"
        thumb_abs = os.path.join(params["thumb_dir_abs"], thumb_rel)
        os.makedirs(os.path.dirname(thumb_abs), exist_ok=True)
        result["thumb"] = thumb_rel

        # 缩略图与 EXIF 解耦：默认复用磁盘上已有的缩略图，只有强制时才重画。
        # 补 EXIF 只会改文件元数据、不改像素，所以没必要重新编码 WebP。
        regen = bool(params.get("regen_thumb", False))
        thumb_exists = os.path.isfile(thumb_abs)

        def existing_thumb_size():
            try:
                with Image.open(thumb_abs) as t:
                    return t.size
            except Exception:  # noqa: BLE001
                return None

        # Pillow 的 DecompressionBombWarning / 调色板透明警告等原本直接打在
        # stderr 上、不带文件名。这里连同文件路径一起收进 result，
        # 由主进程实时输出屏幕日志并写入 errors.log。
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always")

            if is_video:
                # 视频：用文件名解析时间，探测时长；真视频抽帧做封面，
                # 同名动态图（.h265/.venc + 同名图片）复用图片封面，不抽帧。
                result["ts"] = parse_datetime(result["name"])
                result["duration"] = probe_duration(
                    abs_path, params.get("ffprobe_exe"), params.get("ffmpeg_exe"))
                stem = video_stem(rel_path, params["video_pair_suffixes"]).lower()
                result["is_live"] = stem in params.get("live_stems", set())
                reuse = (not regen and thumb_exists
                         and not (result["is_live"] and params.get("need_live_cover")))
                size = existing_thumb_size() if reuse else None
                if size:
                    result["tw"], result["th"] = size
                elif result["is_live"]:
                    # 动态图的封面由配对图片提供；这里只放一张透明占位，
                    # 前端在配对后把 thumbId 指向图片，永远看不到它。
                    w, h = params["thumb_size"], int(params["thumb_size"] * 0.75)
                    im = Image.new("RGB", (w, h), (40, 44, 52))
                    im.save(thumb_abs, "WEBP", quality=params["thumb_quality"])
                    result["tw"], result["th"] = w, h
                else:
                    cover = (extract_video_cover(abs_path, thumb_abs, params)
                             if params.get("video_cover_enabled") else None)
                    if cover:
                        result["tw"], result["th"] = cover
                    else:
                        w, h = params["thumb_size"], int(params["thumb_size"] * 0.75)
                        im = Image.new("RGB", (w, h), (40, 44, 52))
                        draw = ImageDraw.Draw(im)
                        cx, cy, r = w // 2, h // 2, min(w, h) // 5
                        draw.polygon(
                            [(cx - r // 2, cy - r), (cx - r // 2, cy + r), (cx + r, cy)],
                            fill=(224, 228, 236),
                        )
                        im.save(thumb_abs, "WEBP", quality=params["thumb_quality"])
                        result["tw"], result["th"] = w, h
            else:
                with Image.open(abs_path) as raw:
                    exif = raw.getexif()
                    dt_raw = exif_pick_datetime(exif)
                    result["ts"] = parse_datetime(dt_raw)
                    gps = parse_gps(exif)
                    if gps and params["gps_datum"] == "gcj02":
                        gps = wgs84_to_gcj02(*gps)
                    result["gps"] = gps
                    make = str(exif.get(271, "")).strip("\x00 ")
                    model = str(exif.get(272, "")).strip("\x00 ")
                    result["camera"] = " ".join(x for x in (make, model) if x)

                    # 详细 EXIF 在生成期一次性提取，写进静态 exif.json。
                    # 复用已打开的 raw，不再解码第二次。路由器上无 Pillow 时
                    # 前端直接读这个静态文件，不依赖 serve.py 现场解析。
                    result["exif_detail"] = extract_exif_detail(
                        abs_path, rel_path, result["size"], raw)

                    # EXIF 每次都重新读；缩略图仅在强制或文件缺失时生成
                    size = existing_thumb_size() if (not regen and thumb_exists) else None
                    if size:
                        result["tw"], result["th"] = size
                    else:
                        im = ImageOps.exif_transpose(raw)
                        edge = thumb_edge_for(im.width, im.height, params)
                        im.thumbnail((edge, edge), Image.LANCZOS)
                        if im.mode != "RGB":
                            im = im.convert("RGB")
                        im.save(thumb_abs, "WEBP", quality=params["thumb_quality"])
                        result["tw"], result["th"] = im.size
                        result["edge"] = edge
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["detail"] = traceback.format_exc(limit=8).strip()

    if recorded:
        result["warnings"] = [f"{w.category.__name__}: {w.message}" for w in recorded]
    return result


# ---------------------------------------------------------------- 主流程
def load_config(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def resolve(root: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (root / p)


def resolve_paths(cfg_path: Path, cfg: dict, source_override: str | None = None) -> dict[str, Path]:
    """解析所有路径。

    关键规则：thumb / data / cache / recyclebin 都是"源目录内部的工作子目录"，
    必须跟着实际源目录走。无论用 `--source` 覆盖还是改 config 的 `source_dir`，
    它们都落在 `<实际源目录>/.cache/thumbnail`、`<实际源目录>/.albumdata` 等，
    不会再留在旧的项目根下。

    配置惯例：相对路径首段是源目录名（如 `05.photo`），解析时去掉首段，
    其余拼到实际源目录上，从而支持 `.cache/thumbnail`、`.albumdata/recyclebin`
    这类多级路径。写成绝对路径则视为用户显式指定，原样保留。
    """
    here = cfg_path.parent
    root = resolve(here, cfg.get("project_root", "."))
    source = resolve(here, source_override or cfg["source_dir"])
    out = cfg.get("output", {})

    def under_source(value: str | None, default: str) -> Path:
        raw = value or default
        p = Path(raw)
        if p.is_absolute():
            return p  # 用户显式指定的绝对路径，尊重配置
        parts = p.parts
        if len(parts) <= 1:
            return source / p
        return source.joinpath(*parts[1:])  # 去掉首段（源目录名）

    data_dir = under_source(out.get("data_dir"), "05.photo/.albumdata")
    cache_dir = under_source(out.get("cache_dir"), "05.photo/.cache")
    favorites_file = under_source(
        cfg.get("favorites_file"), "05.photo/.albumdata/favorites.txt"
    )

    return {
        "root": root,
        "source": source,
        "thumb_dir": under_source(out.get("thumb_dir"), "05.photo/.cache/thumbnail"),
        "data_dir": data_dir,
        "cache_dir": cache_dir,
        "recycle_dir": under_source(out.get("recyclebin_dir"), "05.photo/.albumdata/recyclebin"),
        "site_dir": resolve(root, out.get("site_dir") or "site"),
        "favorites_file": favorites_file,
    }


def pick_workers(cfg: dict, cli_workers: int | None) -> int:
    if cli_workers:
        return max(1, cli_workers)
    want = int(cfg.get("performance", {}).get("max_workers", 8))
    cpu = os.cpu_count() or 1
    if cpu < want:
        want = max(1, cpu // 2)
    return max(1, want)


def decide_workers(cfg: dict, cli_workers: int | None) -> tuple[int, str]:
    cpu = os.cpu_count() or 1
    if cli_workers:
        return max(1, cli_workers), "命令行指定"
    want = int(cfg.get("performance", {}).get("max_workers", 8))
    if cpu < want:
        return max(1, cpu // 2), f"CPU {cpu} 核 < {want}，降至一半"
    return want, f"CPU {cpu} 核，使用默认 {want}"


def scan_files(source: Path, cfg: dict) -> list[tuple[str, Path]]:
    scan = cfg["scan"]
    images = {e.lower() for e in scan["image_ext"]}
    videos = {e.lower() for e in scan["video_ext"]}
    exclusions = set(scan.get("exclude_dirs", []))
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = [d for d in dirnames if d not in exclusions and not d.startswith(".")]
        for name in filenames:
            ext = Path(name).suffix.lower()
            if ext in images or ext in videos:
                abs_path = Path(dirpath) / name
                rel = abs_path.relative_to(source).as_posix()
                found.append((rel, abs_path))
    found.sort(key=lambda x: x[0])
    return found


def video_stem(rel: str, suffixes: list[str]) -> str:
    low = rel.lower()
    for suf in sorted(suffixes, key=len, reverse=True):
        if low.endswith(suf):
            return rel[: -len(suf)]
    return os.path.splitext(rel)[0]


def write_outputs(
    data_dir: Path,
    cache_dir: Path,
    records: list[dict],
    strings: dict,
    albums: list[dict],
    params: dict,
) -> dict:
    # data_dir 存持久化数据，cache_dir 存全部可重建的派生数据。
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 按时间倒序排列（无时间的排最后），同时间戳按 id 排，保证多进程下输出可复现
    ordered = sorted(
        records,
        key=lambda r: (r["ts"] is not None, r["ts"] or 0, r["id"]),
        reverse=True,
    )

    buf = bytearray()
    for r in ordered:
        flags = 0
        if r["is_video"]:
            flags |= 1
        if r["gps"]:
            flags |= 2
        if r.get("favorite"):
            flags |= 4
        if r.get("paired"):
            flags |= 8
        if r.get("isLive"):
            flags |= 16  # 动态图（Live Photo）：图片 + 同名 mp4
        lat, lon = r["gps"] if r["gps"] else (0.0, 0.0)
        buf += struct.pack(
            # 40 字节定长。thumbId 必须 u32：5 万以上照片时 id 会超过 65535，
            # 用 H 打包会抛 struct.error（实际 71093 张时 5950 个 id 溢出）。
            "<II5HIIffB5x",
            r["id"],
            r["ts"] or 0,
            r["tw"],
            r["th"],
            r.get("albumId", 0),
            r.get("placeId", 0),
            r.get("camId", 0),
            r.get("thumbId", r["id"]),
            r["size"],
            float(lat),
            float(lon),
            flags,
        )

    (cache_dir / "layout.bin").write_bytes(buf)
    checksum = zlib.crc32(buf) & 0xFFFFFFFF

    # 人看的镜像：同序同 id
    mirror = []
    for r in ordered:
        mirror.append(
            {
                "id": r["id"],
                "name": r["name"],
                "src": r["rel"],
                "thumb": r["thumb"],
                "ts": r["ts"],
                "date": (
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))
                    if r["ts"]
                    else None
                ),
                "w": r["tw"],
                "h": r["th"],
                "gps": list(r["gps"]) if r["gps"] else None,
                "place": strings["places"][r.get("placeId", 0)]
                if r.get("placeId", 0) < len(strings["places"])
                else None,
                "place_key": r.get("placeKey", ""),
                "place_zh": (
                    (strings.get("geoPlaces") or [None])[r.get("placeId", 0)] or {}
                ).get("zh", ""),
                "place_en": (
                    (strings.get("geoPlaces") or [None])[r.get("placeId", 0)] or {}
                ).get("en", ""),
                "camera": strings["cameras"][r.get("camId", 0)]
                if r.get("camId", 0) < len(strings["cameras"])
                else None,
                "album": strings["albums"][r.get("albumId", 0)]
                if r.get("albumId", 0) < len(strings["albums"])
                else None,
                "is_video": r["is_video"],
                "paired": bool(r.get("paired")),
                "is_live": bool(r.get("isLive")),
                "live_video": r.get("liveVideo", ""),
                "duration": float(r.get("duration") or 0) if (r["is_video"] or r.get("isLive")) else 0.0,
                "favorite": bool(r.get("favorite")),
                "size": r["size"],
                "thumbId": r.get("thumbId", r["id"]),
            }
        )
    with open(cache_dir / "layout.json", "w", encoding="utf-8") as fh:
        json.dump(
            {
                "version": 3,
                "count": len(ordered),
                "checksum": checksum,
                "record_size": 40,
                "items": mirror,
            },
            fh,
            ensure_ascii=False,
            indent=1,
        )

    with open(cache_dir / "strings.json", "w", encoding="utf-8") as fh:
        json.dump(strings, fh, ensure_ascii=False)

    # 详细 EXIF 静态表：下标 = 照片 id，前端按 id 直接取。
    # 这是路由器上无 Pillow 时信息面板的唯一数据来源，必须随每次生成写出。
    # 只保留 renderInfo 用到的字段，避免把(size/path/name)重复写一遍撑大文件。
    detail_keys = ("taken", "taken_source", "tz", "camera", "lens", "lens_spec",
                   "iso", "exposure", "aperture", "focal", "focal35",
                   "lat", "lon", "alt", "width", "height", "file_type", "ok", "error")
    max_id = max((r["id"] for r in ordered), default=-1)
    exif_items: list[dict | None] = [None] * (max_id + 1)
    exif_count = 0
    for r in ordered:
        d = r.get("exif_detail")
        if not isinstance(d, dict):
            continue
        slim = {k: d[k] for k in detail_keys if k in d}
        if slim.get("ok") is False and not slim.get("error"):
            continue
        # 双保险：任何非有限浮点都置空，保证浏览器能 JSON.parse 整张表。
        for k, v in slim.items():
            if isinstance(v, float) and not math.isfinite(v):
                slim[k] = None
        exif_items[r["id"]] = slim
        exif_count += 1
    with open(cache_dir / "exif.json", "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "count": exif_count, "items": exif_items},
                  fh, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    with open(cache_dir / "albums.json", "w", encoding="utf-8") as fh:
        json.dump({"albums": albums}, fh, ensure_ascii=False, indent=1)

    # 视频墙列表：真视频（is_video 且非动态图），按时间倒序，供前端直接渲染视频墙。
    # 每条带稳定 rel 与展示所需字段，前端不必再从 6.4 万条 layout 里逐条判断 isVideo。
    video_items = []
    for r in ordered:
        if not r["is_video"] or r.get("isLive"):
            continue
        video_items.append({
            "id": r["id"],
            "rel": r["rel"],
            "name": r["name"],
            "ts": r["ts"] or 0,
            "duration": float(r.get("duration") or 0),
            "w": r["tw"],
            "h": r["th"],
            "size": r["size"],
            "albumId": r.get("albumId", 0),
        })
    with open(cache_dir / "videos.json", "w", encoding="utf-8") as fh:
        json.dump(
            {"version": 1, "count": len(video_items), "items": video_items},
            fh, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )

    schema = {
        "version": 3,
        "record_size": 40,
        "byte_order": "little",
        "count": len(ordered),
        "checksum": checksum,
        "fields": [
            {"name": "id", "offset": 0, "size": 4, "type": "u32"},
            {"name": "ts", "offset": 4, "size": 4, "type": "u32"},
            {"name": "tw", "offset": 8, "size": 2, "type": "u16"},
            {"name": "th", "offset": 10, "size": 2, "type": "u16"},
            {"name": "albumId", "offset": 12, "size": 2, "type": "u16"},
            {"name": "placeId", "offset": 14, "size": 2, "type": "u16"},
            {"name": "camId", "offset": 16, "size": 2, "type": "u16"},
            {"name": "thumbId", "offset": 18, "size": 4, "type": "u32"},
            {"name": "size", "offset": 22, "size": 4, "type": "u32"},
            {"name": "lat", "offset": 26, "size": 4, "type": "f32"},
            {"name": "lon", "offset": 30, "size": 4, "type": "f32"},
            {"name": "flags", "offset": 34, "size": 1, "type": "u8",
             "bits": {"video": 1, "hasGps": 2, "favorite": 4, "paired": 8, "livePhoto": 16}},
            {"name": "reserved", "offset": 35, "size": 5, "type": "bytes"},
        ],
    }
    with open(cache_dir / "schema.json", "w", encoding="utf-8") as fh:
        json.dump(schema, fh, ensure_ascii=False, indent=1)

    stats = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "records": len(ordered),
        "images": sum(1 for r in ordered if not r["is_video"]),
        "videos": sum(1 for r in ordered if r["is_video"]),
        "with_gps": sum(1 for r in ordered if r["gps"]),
        "paired_videos": sum(1 for r in ordered if r.get("paired")),
        "live_photos": sum(1 for r in ordered if r.get("isLive")),
        "videos_with_duration": sum(1 for r in ordered if (r["is_video"] or r.get("isLive")) and (r.get("duration") or 0) > 0),
        "albums": len(albums),
        "layout_bin_bytes": len(buf),
        "checksum": checksum,
        "gps_datum": params["gps_datum"],
        "geo_enabled": bool(params.get("geo_enabled")),
        "geo_resolved": int(params.get("geo_resolved") or 0),
        "exif_records": exif_count,
    }
    with open(cache_dir / "manifest.json", "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=1)

    return stats


def _listener_pid(port: int) -> int | None:
    """返回占用 port 的进程 pid（跨平台尽力而为）。"""
    try:
        if os.name == "nt":
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "TCP"], text=True, errors="replace"
            )
            for line in out.splitlines():
                cols = line.split()
                if (len(cols) >= 5 and cols[1].endswith(f":{port}")
                        and cols[3].upper() == "LISTENING"):
                    return int(cols[-1])
        else:
            out = subprocess.check_output(
                ["sh", "-c", f"lsof -ti tcp:{port} 2>/dev/null || fuser -n tcp {port} 2>/dev/null"],
                text=True, errors="replace",
            )
            for token in out.split():
                if token.isdigit():
                    return int(token)
    except Exception:  # noqa: BLE001
        pass
    return None


def _cmdline_of(pid: int) -> str:
    try:
        if os.name == "nt":
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command",
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                text=True, errors="replace",
            )
            return out.strip()
        return Path(f"/proc/{pid}/cmdline").read_text(errors="replace")
    except Exception:  # noqa: BLE001
        return ""


def write_serve_state(root: Path, source: Path, thumb_dir: Path, data_dir: Path,
                      cache_dir: Path, site_dir: Path) -> Path:
    """把本次生成解析出的真实路径写盘，供 serve.py 读取。

    这样即使 `--source` 换了目录，手动 `python serve.py` 也能找到对应的
    原图 / 缩略图 / 数据 / 缓存，不必每次重复传参。
    """
    state = {
        "source": str(source),
        "thumb": str(thumb_dir),
        "data": str(data_dir),
        "cache": str(cache_dir),
        "site": str(site_dir),
    }
    path = root / "serve_state.json"
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def auto_start_server(root: Path, cfg: dict) -> None:
    """生成完成后自动拉起 serve.py；先停掉本相册旧进程以加载新代码/缓存头。"""
    srv = cfg.get("server", {})
    if not srv.get("auto_start", True):
        return
    port = int(srv.get("port", 50001))
    serve_script = root / "serve.py"
    if not serve_script.exists():
        print("  [serve] 未找到 serve.py，跳过自动启动")
        return

    # 找到端口上已有的进程；只停确实是 serve.py 的那个，避免误杀别的程序
    old_pid = _listener_pid(port)
    if old_pid and "serve.py" in _cmdline_of(old_pid):
        print(f"  [serve] 停止旧服务进程 PID {old_pid} ...")
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(old_pid), "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                os.kill(old_pid, 15)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.6)

    log_path = root / "serve.log"
    log = open(log_path, "ab", buffering=0)
    kwargs = dict(
        cwd=str(root), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
    )
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([sys.executable, str(serve_script), "--port", str(port)], **kwargs)
    log.close()

    # 等服务真正起来
    import urllib.request as _url
    ready = False
    for _ in range(40):
        if proc.poll() is not None:
            break
        try:
            _url.urlopen(f"http://127.0.0.1:{port}/", timeout=0.4).close()
            ready = True
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.15)
    if ready:
        print(f"  服务已自动启动：http://localhost:{port}/  (PID {proc.pid}，日志 serve.log)")
    else:
        print(f"  [serve] 进程已拉起但未响应，请查看 {log_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="静态相册生成器")
    here = Path(__file__).resolve().parent
    parser.add_argument("--config", default=str(here / "config.json"), help="配置文件路径")
    parser.add_argument("--source", default=None, help="照片源目录（覆盖 config.json 的 source_dir，相对路径相对 config 所在目录）")
    parser.add_argument("--force", action="store_true", help="强制重建：重新解析全部 EXIF + 重新生成全部缩略图 + 重建 bin/json")
    parser.add_argument("--regen-thumbs", action="store_true", help="只强制重新生成全部缩略图（EXIF 仍走增量，省时间）")
    parser.add_argument("--refresh-exif", action="store_true", help="只重新解析全部 EXIF，复用已有缩略图（补了 EXIF 元数据时用）")
    parser.add_argument("--workers", type=int, default=None, help="进程数（覆盖配置）")
    parser.add_argument("--no-serve", action="store_true", help="生成后不自动启动 serve.py")
    parser.add_argument("--progress-jsonl", default=None, metavar="FILE",
                        help="把逐文件进度写成 JSONL（供网页导入工具轮询；不影响正常生成）")
    parser.add_argument("--set-pwd", "--set_pwd", dest="set_pwd", action="store_true",
                        help="交互设置管理密码（输入两次；不接任何参数，避免特殊字符被 shell 解释）")
    parser.add_argument("--purge-recycle", action="store_true",
                        help="确认彻底删除 delete.json 里的文件：相册目录 + 回收站两个位置都删")
    parser.add_argument("--keep-recycle", action="store_true",
                        help="保留 delete.json 记录，跳过彻底删除提示")
    args = parser.parse_args(argv)

    # 网页导入工具进度通道：只在显式传 --progress-jsonl 时启用，不影响命令行常规运行。
    progress_path = Path(args.progress_jsonl).resolve() if args.progress_jsonl else None
    status_path = progress_path.with_name("import-status.json") if progress_path else None
    if progress_path:
        try:
            progress_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def emit_event(event: dict) -> None:
        if not progress_path:
            return
        try:
            rec = dict(event)
            rec.setdefault("t", time.time())
            with progress_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def emit_status(**fields) -> None:
        if not status_path:
            return
        try:
            cur = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
        except Exception:  # noqa: BLE001
            cur = {}
        cur.update(fields)
        tmp = status_path.with_suffix(status_path.suffix + ".tmp")
        try:
            tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, status_path)
        except OSError:
            pass

    if not ensure_dependencies():
        return 2

    cfg_path = Path(args.config).resolve()
    cfg = load_config(cfg_path)
    paths = resolve_paths(cfg_path, cfg, args.source)
    root = paths["root"]
    source = paths["source"]
    if not source.is_dir():
        print(f"[error] 照片源目录不存在：{source}")
        return 1

    thumb_dir = paths["thumb_dir"]
    data_dir = paths["data_dir"]
    cache_dir = paths["cache_dir"]
    recycle_dir = paths["recycle_dir"]
    site_dir = paths["site_dir"]
    thumb_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    admin_path = data_dir / ADMIN_FILE
    delete_path = data_dir / DELETE_FILE
    cover_path = data_dir / COVER_FILE

    # cover.json 是持久化用户数据：首次运行建空表，避免前端 fetch 404 报错。
    # 已存在时绝不覆盖（用户手选的封面只存这里）。
    if not cover_path.exists():
        try:
            cover_path.write_text(
                json.dumps({"version": 1, "albums": {}}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:  # noqa: BLE001
            print(f"  [warn] 创建 {cover_path} 失败：{exc}")

    # --set-pwd：只设密码，不扫描、不改任何相册数据。
    if args.set_pwd:
        print("\n  设置管理模式密码（兼容入口）")
        print("  推荐改用独立脚本：python initalbum.py（本参数仅为旧版兼容保留）")
        print("  （两次输入；密码不会出现在命令行历史里）\n")
        if not sys.stdin.isatty():
            print("  [error] 需要在交互终端里运行，不能在脚本/管道里设置密码。")
            return 2
        for attempt in range(3):
            pwd = prompt_new_password()
            if pwd == "":
                if admin_path.exists():
                    try:
                        admin_path.unlink()
                        print("  已清空管理密码（管理模式关闭）。")
                    except OSError as exc:  # noqa: BLE001
                        print(f"  [error] 删除 {admin_path} 失败：{exc}")
                        return 1
                else:
                    print("  未设置密码，管理模式保持关闭。")
                return 0
            if pwd is not None:
                write_admin(admin_path, hash_password(pwd))
                print(f"\n  管理密码已保存到 {admin_path}")
                print("  提示：把这个文件一起打包到相册数据目录即可，前端不会下载它。\n")
                return 0
            print("  两次输入不一致，请重试。")
        print("  [error] 三次都输入不一致，未设置密码。")
        return 2

    # 扫描前：根据同步回来的 delete.json 询问是否彻底删除。
    if args.purge_recycle and args.keep_recycle:
        print("  [error] --purge-recycle 与 --keep-recycle 不能同时使用。")
        return 2
    # 先记下要删的 rel：purge_recycle 成功后会清空 delete.json。
    purged_rels = [str(d.get("rel", "")) for d in read_delete(delete_path).get("items", [])
                   if isinstance(d, dict)] if delete_path.exists() else []
    if purge_recycle(source, data_dir, recycle_dir, args.purge_recycle, args.keep_recycle):
        # 文件已删除，下面按删除后的目录重新扫描，删掉的条目自然不再进 sidecar。
        try:
            cache_path = cache_dir / "cache.json"
            if cache_path.exists():
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(cache, dict) and isinstance(cache.get("files"), dict):
                    for rel in purged_rels:
                        cache["files"].pop(rel, None)
                    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    workers, reason = decide_workers(cfg, args.workers)
    places = cfg.get("places", [])
    gps_datum = cfg.get("exif", {}).get("gps_datum", "wgs84")
    geocoder = None
    if (cfg.get("geo") or {}).get("enabled", True):
        try:
            geocoder = GeoNames.load()
        except Exception as exc:  # 地点反查只是增强，缺数据不能让整次生成失败
            print(f"  [warn] 离线地名数据不可用，跳过城市反查：{exc}")
    favorites_file = paths["favorites_file"]
    favorites = set()
    if favorites_file.exists():
        for line in favorites_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                favorites.add(line.replace("\\", "/"))

    print(f"\n  TimeEcho generator")
    print(f"  源目录   {source}")
    print(f"  缩略图   {thumb_dir}")
    print(f"  持久化   {data_dir}")
    print(f"  缓存     {cache_dir}")
    print(f"  进程数   {workers}  ({reason})\n")

    files = scan_files(source, cfg)
    print(f"  扫描到 {len(files)} 个媒体文件")
    emit_status(state="running", stage="扫描完成", total=len(files),
                reused=0, progress=0, process_started=None, message="正在解析照片…")
    emit_event({"stage": "scan", "status": "info", "message": f"扫描到 {len(files)} 个媒体文件"})
    if not files:
        print("  没有可处理的文件，退出。")
        return 0

    # 动态图判定：视频去掉 .h265/.venc/.mp4 等后缀后的 stem 与某张图片相同。
    # 这类视频不是独立视频，前端把它挂在图片那一格上，悬停播放。
    pair_suffixes = cfg["scan"].get("video_pair_suffixes", [".mp4"])
    image_exts = {e.lower() for e in cfg["scan"]["image_ext"]}
    video_exts = {e.lower() for e in cfg["scan"]["video_ext"]}
    image_stems = {
        os.path.splitext(rel)[0].lower() for rel, _ in files
        if Path(rel).suffix.lower() in image_exts
    }
    live_stems = {
        video_stem(rel, pair_suffixes).lower() for rel, _ in files
        if Path(rel).suffix.lower() in video_exts
    } & image_stems
    ffmpeg = resolve_bin_tool(cfg, "ffmpeg_path", "ffmpeg.exe", root)
    ffprobe = resolve_bin_tool(cfg, "ffprobe_path", "ffprobe.exe", root)
    print(f"  动态图配对 {len(live_stems)} 组 · ffmpeg {'可用' if ffmpeg else '缺失（视频封面回退占位图）'}"
          f" · ffprobe {'可用' if ffprobe else '缺失'}\n")

    # 相册识别：albums/<名称>/... -> albumId
    album_root_name = Path(cfg.get("album", {}).get("root", "05.photo/albums")).name
    albums: list[dict] = [{"id": 0, "name": "", "coverId": 0, "count": 0}]
    album_index: dict[str, int] = {}
    albums_dir = source / album_root_name
    if albums_dir.is_dir():
        for sub in sorted(p for p in albums_dir.iterdir() if p.is_dir()):
            aid = len(albums)
            album_index[sub.relative_to(source).as_posix() + "/"] = aid
            albums.append({"id": aid, "name": sub.name, "coverId": 0, "count": 0})

    # 增量缓存：缩略图与 EXIF 是两件事，分开记指纹。
    #  - EXIF/GPS 配置变了 → 重新解析 EXIF，缩略图仍复用；
    #  - 缩略图配置变了 → 重新生成缩略图（否则 URL 版本变了内容却是旧尺寸）；
    #  - 平时补了 EXIF（mtime 变）→ 重新解析 EXIF，缩略图复用。
    # 缩略图的彻底重建只在配置变更、--regen-thumbs 或 --force 时发生。
    cache_path = cache_dir / "cache.json"
    thumb_cfg = cfg["thumb"]
    thumb_fingerprint = json.dumps(
        {k: thumb_cfg.get(k) for k in
         ("sizing", "size", "min_edge", "max_edge",
          "target_row_height", "dpr", "quality", "format", "layout")},
        sort_keys=True, ensure_ascii=False,
    )
    exif_fingerprint = json.dumps(
        {"gps_datum": gps_datum,
         "date_tags_priority": cfg.get("exif", {}).get("date_tags_priority")},
        sort_keys=True, ensure_ascii=False,
    )
    video_cfg = cfg.get("video", {})
    video_fingerprint = json.dumps({
        "cover_enabled": video_cfg.get("cover_enabled", True),
        "cover_seek": video_cfg.get("cover_seek", 0.4),
        "pair_suffixes": pair_suffixes,
    }, sort_keys=True, ensure_ascii=False)
    video_fp = zlib.crc32(video_fingerprint.encode("utf-8")) & 0xFFFFFFFF

    thumb_fp = zlib.crc32(thumb_fingerprint.encode("utf-8")) & 0xFFFFFFFF
    exif_fp = zlib.crc32(exif_fingerprint.encode("utf-8")) & 0xFFFFFFFF
    # fp 是缩略图 URL 的版本号：视频封面/时长逻辑变了也要让浏览器刷新缓存。
    fp = zlib.crc32(f"{thumb_fp}|{video_fp}".encode("utf-8")) & 0xFFFFFFFF

    need_exif_reparse = bool(args.force or args.refresh_exif)
    need_thumb_regen = bool(args.force or args.regen_thumbs)
    need_video_reparse = False  # 视频配置变化时只重解析视频（抽封面 + 时长）
    cache: dict[str, dict] = {}
    checkpoint_path = cache_dir / "checkpoint.jsonl"
    # raw_cache: rel -> {key, raw}，中断时已解析的逐文件结果（不含全局关联）
    raw_cache: dict[str, dict] = {}
    if args.force:
        if checkpoint_path.exists():
            checkpoint_path.unlink()  # --force 全部重来，清掉续传点
    else:
        if cache_path.exists():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                old_thumb = loaded.get("_thumb_fp", loaded.get("_fingerprint"))
                old_exif = loaded.get("_exif_fp", loaded.get("_fingerprint"))
                if old_thumb != thumb_fp:
                    need_thumb_regen = True
                    print("  检测到缩略图配置变更：将重新生成缩略图\n")
                if old_exif != exif_fp:
                    need_exif_reparse = True
                    print("  检测到 EXIF/GPS 配置变更：将重新解析 EXIF\n")
                if loaded.get("_video_fp") != video_fp:
                    need_video_reparse = True
                    print("  检测到视频配置变更：将重新提取视频封面与时长\n")
                # 无论是否要重解析 EXIF，都要加载缓存：里面存着每个文件的 id 与
                # 缩略图路径。丢掉它会导致所有文件被当成新文件、缩略图被误重生。
                cache = loaded.get("files", {})
            except Exception:
                cache = {}
        if checkpoint_path.exists():
            for line in checkpoint_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    raw_cache[rec["rel"]] = rec
                except Exception:
                    continue  # 断电可能损坏最后一行，跳过
            if need_thumb_regen or need_exif_reparse or need_video_reparse:
                raw_cache = {}  # 配置变了，旧断点结果不可信
            elif raw_cache:
                print(f"  从断点恢复 {len(raw_cache)} 条已解析记录（缩略图与 EXIF 复用）\n")
    if need_thumb_regen and not args.force:
        print("  本次强制重新生成缩略图（--regen-thumbs / 配置变更）\n")
    # 已占用的 id：来自完整缓存与断点记录。新文件从 0 起找最小空位，
    # 这样续传/增量/完整跑得到的 id 完全一致，checksum 可复现。
    used_ids: set[int] = set()
    for v in cache.values():
        used_ids.add(int(v.get("id", 0)))
    for v in raw_cache.values():
        raw = v.get("raw") or {}
        if raw:
            used_ids.add(int(raw.get("id", 0)))

    def alloc_id() -> int:
        i = 0
        while i in used_ids:
            i += 1
        used_ids.add(i)
        return i

    tasks: list[tuple] = []
    reused: list[dict] = []
    processed: list[dict] = []
    resumed = 0
    cached_count = 0
    done_count = 0
    failed_count = 0
    for rel, abs_path in files:
        st = abs_path.stat()
        key = f"{rel}|{st.st_mtime_ns}|{st.st_size}"
        cached = cache.get(rel)
        key_changed = (not cached) or (cached.get("key") != key)
        is_video = Path(rel).suffix.lower() in video_exts
        # 视频配置变了（封面/时长）：视频必须重解析，图片照旧复用。
        video_force = bool(is_video and need_video_reparse)

        # 缓存里记的缩略图相对路径；文件还在才叫"可复用"
        cached_thumb = (cached or {}).get("meta", {}).get("thumb") or ""
        thumb_ok = bool(cached_thumb) and (thumb_dir / cached_thumb).is_file()
        # 老缓存没有 duration/is_live 字段，也要重解析一次补齐
        meta_lacks_video = bool(is_video and cached and "duration" not in cached.get("meta", {}))
        # 老缓存没有 exif_detail（升级前生成的）：图片必须重解析一次补齐静态 EXIF。
        meta_lacks_detail = bool(not is_video and cached
                                 and "exif_detail" not in cached.get("meta", {}))

        # 完整缓存命中：EXIF 没变、缩略图文件还在、且没有全局强制 → 全部直接用，
        # 连 EXIF 都不重读。这是最常见的路径。
        if (cached and not key_changed and cached.get("meta")
                and not need_exif_reparse and not need_thumb_regen and thumb_ok
                and not video_force and not meta_lacks_video and not meta_lacks_detail):
            meta = dict(cached["meta"])
            meta["rel"] = rel
            meta["name"] = os.path.basename(rel)
            meta["size"] = st.st_size
            reused.append(meta)
            cached_count += 1
            if cached_count % 200 == 0:
                emit_status(cached=cached_count)
                emit_event({"stage": "cache", "status": "cached", "count": cached_count,
                            "message": "复用已有缓存"})
            continue
        raw_rec = raw_cache.get(rel)
        if (raw_rec and raw_rec.get("key") == key and raw_rec.get("raw")
                and not need_exif_reparse and not need_thumb_regen and not video_force):
            # 断点命中：复用已解析的 EXIF/缩略图，但全局关联照常重跑
            raw = dict(raw_rec["raw"])
            raw["rel"] = rel
            raw["name"] = os.path.basename(rel)
            raw["size"] = st.st_size
            processed.append(raw)
            resumed += 1
            cached_count += 1
            done_count += 1
            if cached_count % 200 == 0:
                emit_status(cached=cached_count, done=done_count)
                emit_event({"stage": "cache", "status": "cached", "count": cached_count,
                            "file": rel, "message": "断点复用"})
            continue
        # id 必须跟着文件走，不能跟着"这次有没有走缓存"走。
        # 否则 --regen-thumbs / 补 EXIF 后会重新分配 id，layout.bin 的
        # checksum 与前端 thumbId/path 映射全变，等于把数据重建了一遍。
        raw_here = raw_cache.get(rel)
        cached_id = cached.get("id") if cached else None
        raw_id = (raw_here.get("raw") or {}).get("id") if raw_here else None
        if isinstance(cached_id, int):
            rid = cached_id
        elif isinstance(raw_id, int):
            rid = raw_id
        else:
            rid = alloc_id()
        tasks.append(
            (
                str(abs_path),
                rel,
                rid,
                {
                    "video_ext": tuple(e.lower() for e in cfg["scan"]["video_ext"]),
                    "thumb_dir_abs": str(thumb_dir),
                    "thumb_sizing": cfg["thumb"].get("sizing", "fixed"),
                    "thumb_size": int(cfg["thumb"]["size"]),
                    "thumb_min_edge": int(cfg["thumb"].get("min_edge", 512)),
                    "thumb_max_edge": int(cfg["thumb"].get("max_edge", 3000)),
                    "target_row_height": int(cfg["thumb"].get("target_row_height", 300)),
                    "dpr": float(cfg["thumb"].get("dpr", 1.0)),
                    "thumb_quality": int(cfg["thumb"]["quality"]),
                    "thumb_layout": cfg["thumb"].get("layout", "mirror"),
                    "gps_datum": gps_datum,
                    "codec_threads": int(cfg.get("performance", {}).get("codec_threads", 1)),
                    "image_max_pixels": int(
                        cfg.get("scan", {}).get("image_max_pixels", 300_000_000)
                    ),
                    "video_ext": tuple(e.lower() for e in cfg["scan"]["video_ext"]),
                    "video_pair_suffixes": pair_suffixes,
                    "live_stems": live_stems,
                    "ffmpeg_exe": ffmpeg,
                    "ffprobe_exe": ffprobe,
                    "video_cover_enabled": bool(video_cfg.get("cover_enabled", True)),
                    "video_cover_seek": float(video_cfg.get("cover_seek", 0.4)),
                    # 逐文件决定：全局强制 或 该文件 mtime/size 变了 或 缩略图缺失 → 重生；
                    # 否则（例如只 --refresh-exif）沿用磁盘上已有的缩略图。
                    "regen_thumb": bool(need_thumb_regen or key_changed or not thumb_ok or video_force),
                },
            )
        )

    emit_status(cached=cached_count, done=done_count,
                reused=len(reused), progress=done_count + len(reused),
                process_started=time.time(),
                stage="解析 EXIF / 生成缩略图", message="正在处理照片…")
    emit_event({"stage": "process", "status": "info", "message": f"需处理 {len(tasks)} 个文件"})
    print(f"  完整缓存复用 {len(reused)} 个 · 断点恢复 {resumed} 个 · 需处理 {len(tasks)} 个")
    print(f"  缩略图：{'全部强制重生' if need_thumb_regen else 'mtime 变了才重生 / 否则复用'} · "
          f"EXIF：{'全部重新解析' if need_exif_reparse else '按文件变更增量'}\n")
    err_log_path = cache_dir / "errors.log"
    if tasks:
        bar = Progress(len(tasks), "解析 EXIF / 处理缩略图")
        from multiprocessing import Pool

        err_log = err_log_path.open("a", encoding="utf-8")
        err_header = False

        def log_issue(level: str, rel: str, msg: str, detail: str = "") -> None:
            """出错/警告的图片：实时打到进度条上方，并追加到 errors.log。"""
            nonlocal err_header
            if not err_header:
                err_log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} run =====\n")
                err_header = True
            stamp = time.strftime("%H:%M:%S")
            err_log.write(f"{stamp} [{level}] {rel} :: {msg}\n")
            if detail:
                err_log.write("    " + detail.replace("\n", "\n    ") + "\n")
            err_log.flush()  # 中途中断也保住这一行
            bar.log(f"  [{level}] {rel} -> {msg}")

        # 每完成一个文件就追加一行续传点：即使中途 Ctrl+C/断电，
        # 已完成的 EXIF + 缩略图都能在下次启动复用。
        with checkpoint_path.open("a", encoding="utf-8") as cp:
            with Pool(processes=workers) as pool:
                for result in pool.imap_unordered(process_file, tasks, chunksize=4):
                    processed.append(result)
                    done_count += 1
                    is_failed = bool(result.get("error"))
                    if is_failed:
                        failed_count += 1
                    if is_failed or done_count % 5 == 0:
                        emit_event({
                            "stage": "process",
                            "status": "failed" if is_failed else "done",
                            "file": result.get("rel", ""),
                            "name": os.path.basename(result.get("rel", "")),
                            "size": result.get("size", 0),
                            "message": result.get("error", ""),
                        })
                    if done_count % 20 == 0 or done_count == len(tasks):
                        emit_status(done=done_count, failed=failed_count,
                                    reused=len(reused), progress=done_count + len(reused))
                    if result.get("error"):
                        log_issue("ERROR", result["rel"], result["error"],
                                  result.get("detail", ""))
                    for w in result.get("warnings", []):
                        log_issue("WARN", result["rel"], w)
                    if not result.get("error"):
                        try:
                            src_abs = source / result["rel"]
                            s = src_abs.stat()
                            ck = f"{result['rel']}|{s.st_mtime_ns}|{s.st_size}"
                            cp.write(json.dumps(
                                {"rel": result["rel"], "key": ck, "raw": result},
                                ensure_ascii=False,
                            ) + "\n")
                            cp.flush()  # 立即可见，中断也保住这一行
                        except Exception:
                            pass
                    bar.tick()
        err_log.close()
        bar.close()

        # 所有照片已处理完毕，立刻标记完成，避免索引落盘期间界面一直显示「正在处理」。
        # 索引写入失败时进程会非 0 退出，serve.py 会把状态改回 error。
        emit_status(state="done", stage="完成", done=done_count, cached=cached_count,
                    failed=failed_count, reused=len(reused),
                    progress=done_count + len(reused), finished=time.time(),
                    message="照片处理完成，正在写入索引…")

        failed = [r for r in processed if r.get("error")]
        warned = [r for r in processed if r.get("warnings")]
        if failed or warned:
            print(f"  [warn] {len(failed)} 个错误 / {len(warned)} 个警告，明细见 {err_log_path}")
            for r in failed[:5]:
                print(f"         {r['rel']} -> {r['error']}")

    all_records = reused + [r for r in processed if not r.get("error")]
    records = list(all_records)
    emit_status(stage="写入索引", done=done_count, cached=cached_count,
                failed=failed_count, reused=len(reused),
                progress=done_count + len(reused), message="正在写入索引与缩略图映射…")
    emit_event({"stage": "index", "status": "info", "message": "正在写入索引"})

    # 视频配对分两类：
    #  1) 同名图片存在 → 这是 iPhone 动态图（Live Photo）。视频不作为独立照片，
    #     把它的路径挂到图片记录上（liveVideo），图片格显示 LIVE 角标、悬停播放。
    #  2) 没有同名图片 → 真视频，独立一格，显示时长 + 视频角标，封面已抽帧。
    by_stem: dict[str, dict] = {}
    for r in records:
        if not r["is_video"]:
            stem = os.path.splitext(r["rel"])[0].lower()
            by_stem[stem] = r
    suffixes = cfg["scan"].get("video_pair_suffixes", [".mp4"])
    live_count = 0
    for r in records:
        if not r["is_video"]:
            continue
        stem = video_stem(r["rel"], suffixes).lower()
        pair = by_stem.get(stem)
        if pair:
            pair["liveVideo"] = r["rel"]
            pair["liveDuration"] = r.get("duration", 0.0)
            pair["isLive"] = True
            pair["thumbId"] = pair["id"]
            r["drop"] = True  # 动态图视频不单独成格
            live_count += 1
    if live_count:
        records = [r for r in records if not r.get("drop")]

    # 时间兜底必须早于 GPS 最近邻：无配对、文件名为哈希的视频要靠 mtime 得到 ts
    for r in records:
        if r["ts"] is None:
            abs_p = source / r["rel"]
            if abs_p.exists():
                r["ts"] = int(abs_p.stat().st_mtime)
            else:
                r["ts"] = 0

    # GPS 最近邻兜底：无 GPS 的视频从时间最近的有 GPS 记录继承
    gps_pool = [r for r in records if r["gps"] and r["ts"]]
    for r in records:
        if r["is_video"] and not r["gps"] and r["ts"] and gps_pool:
            nearest = min(gps_pool, key=lambda p: abs(p["ts"] - r["ts"]))
            r["gps"] = nearest["gps"]

    # 缩略图 id 默认指向自己（配对视频在上面已改为指向源图片）
    for r in records:
        r.setdefault("thumbId", r["id"])

    # 相册归属 + 收藏
    for r in records:
        r["albumId"] = 0
        for prefix, aid in album_index.items():
            if r["rel"].startswith(prefix):
                r["albumId"] = aid
                break
        r["favorite"] = r["rel"] in favorites

    # 字符串池（id 作下标）。durations / liveVideos 与 names/paths/thumbs 同下标：
    # durations[id] = 真视频时长(秒)；liveVideos[id] = 动态图的 mp4 相对路径。
    max_id = max((r["id"] for r in records), default=0)
    names = [""] * (max_id + 1)
    paths = [""] * (max_id + 1)
    thumbs = [""] * (max_id + 1)
    durations = [0.0] * (max_id + 1)
    live_videos = [""] * (max_id + 1)
    for r in records:
        i = r["id"]
        names[i] = r["name"]
        paths[i] = r["rel"]
        thumbs[i] = r["thumb"] or ""
        if r["is_video"]:
            durations[i] = float(r.get("duration") or 0)
        if r.get("liveVideo"):
            live_videos[i] = r["liveVideo"]
            durations[i] = float(r.get("liveDuration") or 0)

    cam_names = sorted({r["camera"] for r in records if r["camera"]})
    cam_ids = {name: i + 1 for i, name in enumerate(cam_names)}
    cam_pool = [""] + cam_names
    album_pool = [""] + [a["name"] for a in albums[1:]]

    # 地点：先用 GeoNames 规则取城市键，再让 config.places 手工地点优先。
    # layout.bin 的 placeId 仍是 u16，只指向字符串池；双语细节放在并行的 geoPlaces 数组。
    place_pool = [""]
    geo_places: list[dict | None] = [None]
    place_ids: dict[tuple[str, str], int] = {}
    for r in records:
        r["camId"] = cam_ids.get(r["camera"], 0)
        latlon = r.get("gps")
        if latlon and not (math.isfinite(latlon[0]) and math.isfinite(latlon[1])):
            latlon = None
        geo_info = None
        if latlon and geocoder:
            lat, lon = latlon
            if gps_datum == "gcj02":
                lat, lon = gcj02_to_wgs84(lat, lon)
            geo_info = geocoder.resolve(lat, lon)

        manual_id = match_place(latlon, places) if latlon else 0
        if manual_id:
            display = places[manual_id - 1]["name"]
            r["placeKey"] = geo_info["key"] if geo_info else f"manual:{display}"
        elif geo_info:
            display = geo_info["zh"] or geo_info["en"]
            r["placeKey"] = geo_info["key"]
        else:
            display, r["placeKey"] = "", ""

        if display:
            dedup_key = (display, r["placeKey"])
            if dedup_key not in place_ids:
                place_ids[dedup_key] = len(place_pool)
                place_pool.append(display)
                geo_places.append(geo_info)
            r["placeId"] = place_ids[dedup_key]
        else:
            r["placeId"] = 0

    strings = {
        "names": names,
        "paths": paths,
        "thumbs": thumbs,
        "durations": durations,
        "liveVideos": live_videos,
        "cameras": cam_pool,
        "places": place_pool,
        "geoPlaces": geo_places,
        "albums": album_pool,
        # 缩略图 URL 加版本号：改了缩略图尺寸/质量后 URL 随之变化，
        # 避免浏览器用 max-age 缓存的旧小图导致照片墙发虚。
        "thumb_version": f"{fp:08x}",
    }

    # 相册计数 + 封面（该相册里时间最新的一张）
    for a in albums:
        a["count"] = 0
    for r in records:
        aid = r.get("albumId", 0)
        if aid:
            albums[aid]["count"] += 1
    for aid in range(1, len(albums)):
        members = [r for r in records if r.get("albumId") == aid]
        if members:
            newest = max(members, key=lambda r: r["ts"] or 0)
            albums[aid]["coverId"] = newest["thumbId"]

    # 手动封面覆盖：cover.json 是持久化数据，生成端只读不写，不会被重建冲掉。
    manual_covers = read_cover(cover_path)
    if manual_covers:
        by_rel_stem = {
            os.path.splitext(r["rel"].replace("\\", "/"))[0]: r
            for r in records
        }
        for aid in range(1, len(albums)):
            chosen = manual_covers.get(albums[aid]["name"])
            if not chosen:
                continue
            hit = by_rel_stem.get(chosen)
            if hit and hit.get("albumId") == aid:
                albums[aid]["coverId"] = hit.get("thumbId", hit["id"])

    bar2 = Progress(1, "写入静态数据")
    stats = write_outputs(
        data_dir, cache_dir, records, strings, albums,
        params={
            "gps_datum": gps_datum,
            "geo_resolved": sum(1 for r in records if r.get("placeKey")),
            "geo_enabled": bool(geocoder),
        },
    )
    bar2.done()

    # 更新缓存：用 all_records（含被合并的动态图视频），否则它们每次都会被当成新文件重处理。
    for r in all_records:
        st = source / r["rel"]
        if st.exists():
            s = st.stat()
            cache[r["rel"]] = {
                "id": r["id"],
                "key": f"{r['rel']}|{s.st_mtime_ns}|{s.st_size}",
                "meta": {
                    k: r.get(k)
                    for k in ("id", "ts", "gps", "camera", "tw", "th", "is_video", "thumb",
                              "thumbId", "paired", "duration", "is_live", "liveVideo", "liveDuration",
                              "exif_detail")
                },
            }
    cache_path.write_text(
        json.dumps(
            {"_fingerprint": fp, "_thumb_fp": thumb_fp, "_exif_fp": exif_fp,
             "_video_fp": video_fp, "files": cache},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # 全部成功，最终数据已进 cache.json，续传点使命完成。
    # 清续传点是非关键收尾：某些受限环境/回收站策略会让删除失败，
    # 不能因此让整次生成报错（残留文件下次会被当作新断点重放，结果不变）。
    try:
        if checkpoint_path.exists():
            checkpoint_path.unlink()
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] 清理 checkpoint.jsonl 失败（不影响本次结果）：{exc}")

    # site/ 是唯一的前端真相，直接改它即可；生成流程不再用模板覆盖，
    # 避免把用户对 site/ 的改动（品牌字 / UI 等）冲掉。
    site_dir.mkdir(parents=True, exist_ok=True)
    write_serve_state(root, source, thumb_dir, data_dir, cache_dir, site_dir)
    emit_status(state="done", stage="完成", done=done_count, cached=cached_count,
                failed=failed_count, reused=len(reused),
                progress=done_count + len(reused), finished=time.time(), message="导入完成")
    emit_event({"stage": "done", "status": "done", "message": "导入完成"})

    print("\n  生成完成：")
    print(f"    图片 {stats['images']} · 视频 {stats['videos']} · 有GPS {stats['with_gps']} · "
          f"动态图 {stats['live_photos']} · 有时长 {stats['videos_with_duration']}")
    print(f"    相册 {stats['albums']} · layout.bin {stats['layout_bin_bytes']:,} B · checksum {stats['checksum']:08x}")
    print(f"    站点输出：{site_dir}")
    if not args.no_serve:
        auto_start_server(root, cfg)
    else:
        print("  已跳过自动启动服务（--no-serve）")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
