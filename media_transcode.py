#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
media_transcode.py —— D:\\media-transcode-main 的 Python 实现（全套命令 + selected_list 过滤）

与原工具的关键差异（按需求确认过）
    1. src / dst 规则改了：
         只给 src   -> 压缩产物写在源文件同目录，源文件保留，方便对比画质；
                       之后用 clean 命令清掉源文件。
         给 src dst -> 压缩产物写到 dst（保持相对子目录结构），src 一个文件都不动；
                       dst 不再是「备份原文件」的目录。
    2. 并发简化：图片用 ThreadPoolExecutor 并发（默认 CPU-2，--workers 可覆盖），
       视频严格串行；不再判断 PowerShell 版本、不再要进程亲和性掩码 / Mutex /
       并行队列+串行队列两段式。subprocess 直接传 argv 列表，不用拼字符串和引号。
       结果统一回主线程汇总，日志也由主线程写，天然不需要锁。
    3. 列表过滤（--list-file）：列表第一列是「源目录内的源文件相对路径」，
       精确匹配（大小写、/ 与 \\ 不敏感）；可选第二列是 album_rel，用于把产物
       写到备份清单记录的相册路径（源文件移动后仍能还原相册结构）。
       不再自动扫描源目录里的 selected_list.txt；
       网页工具把 .albumdata 的 photo_list 转成列表文件后显式传入 --list-file。
         zip    -> 交互询问「按列表压缩 / 遍历全部」，默认按列表；
         其它   -> 自动：指定 --list-file 就用列表，否则全量（--mode list|all 可显式指定）。
    4. src 里【不压缩】的两类文件：
         压缩产物 .avif / VideoOutputExt（默认 .venc.mp4）；
         SkipExt 标记的跳过源片 x.skip.mp4 / x.av1.mkv / x.h265.mov ...
       给了 dst -> 原样直接复制到 dst（保留相对目录与文件名），不二次压缩；
         没给 dst -> 跳过，不产出任何文件。
       SkipExt 标记是「源片」而不是产物：clean 不拿它配对删原片，反查清单
       按完整文件名精确回查。两者都受 selected_list.txt 的「全量/部分」约束。
       【例外】.jxl 不是压缩产物：它是 tjxl.py 用 cjxl -d 0 做的无损 JPEG
       重封装（djxl 可字节级还原），属于原图母版，按普通图片源压缩；
       tools.json 的 magick.format 已登记 .jxl（本机 magick 带 libjxl），
       genlist 反查原图时也认它。
    5. genlist 反向生成清单：扫描 dst 精选目录里还剩的图片/视频，回查 src
       同目录的未压缩原件，找不到再兜底查同名压缩产物，写进
       src/selected_list.txt + src/selected_manifest.csv。
    6. Ctrl+C 分级中断（第一次）：
         图片 -> 正在处理的这一批跑完（很快），排队任务全部取消，不再开始新的；
         视频 -> 立即终止当前 ffmpeg（长视频不等），后续视频全部不跑。
       子进程用 CREATE_NEW_PROCESS_GROUP 启动，避免 Windows 的 Ctrl+C 广播
       把正在处理的图片工具也一起杀掉；视频改由看门狗显式终止。
       已完成的产物不受影响，被打断的只留下半截 *.tmp，会被立即清掉；
       汇总照常输出（标「已中断」），退出码 130。第二次 Ctrl+C 强制退出。
       clean / genlist 只在文件边界停，绝不会生成半截清单或删一半文件。
    7. 移植原版 TOOLCHAIN PREVIEW（zip 专属）：扫描完成后按【本次真正会执行的
       工具 + 编码器模式】列出 tools.json 命令模板里的 $XXX$ 变量，输入 M 可
       临时修改，改完打印最终参数总览。用 qsv 就只问 qsv 的 QUALITY，没扫到
       .heic 就不会问 nconvert。改动仅本次运行生效，绝不写回 tools.json。
       all/img/video/qsv 保留原版 10 秒倒计时（按任意键立即开始，Ctrl+C 退出）。
    8. 视频编码按 tools.json 的 VideoPolicy 工作（本工具只产生产物，不删源）：
       * 模板去掉 -hwaccel qsv / -pix_fmt yuv420p / 失效的 look_ahead，
         显式 -autorotate；不写死 pix_fmt/profile，让编码器自动协商位深。
         8-bit -> Main/yuv420p，10-bit HDR -> Main10/yuv420p10le 保留
         HLG/BT.2020 并自动转正；12-bit 由 CPU 回退产出 Rext/yuv420p12le。
       * FallbackToCpu=true：QSV 失败自动用同一 ffmpeg 的 cpu 模板重试一次，
         尽量把产物做出来（12-bit、DOVI、显存不足等都靠它兜底）。
       * 杜比视界：允许转码（DV 动态元数据 RPU 会丢，退化为普通 HLG HDR），
         但 clean 默认跳过这些源片，需 --allow-dovi-clean 才允许清理。
         首轮务必先抽 5~10 个夜景/逆光/天空/高亮场景做 A/B 验片。

命令（保持原来的调用习惯：media.bat <cmd> <src> [dst]）
    zip     交互压缩：选处理类型(图片/视频/所有)、编码器、列表或全量、扫描子目录、
            是否跳过已存在、是否显示命令；扫描后展示并允许修改压缩参数，最后 Y 确认
    all     自动压缩全部图片+视频（执行前 10 秒倒计时）
    img     自动只压图片（执行前 10 秒倒计时）
    video   自动只压视频（自动检测的编码器，执行前 10 秒倒计时）
    qsv     自动只压视频，强制 Intel QSV（执行前 10 秒倒计时）
    filter  按后缀过滤压缩（后缀可交互输入，也可 --ext-filter 给）
    comp    画质对比：完整移植 VMAF(视频) / SSIM(图片)，输出评分、评级与 TOP10
    clean   同目录配对清理已压缩的源文件；clean src 删除，clean src 备份目录 移动归档
    genlist src dst  扫描 dst 精选目录，在 src 根目录生成 selected_list.txt
    check   工具体检（等价于 --check-tools）

常用参数
    --workers N          图片并发数（默认 CPU 核数 - ReservedCores）
    --encoder auto|cpu|qsv|vcn|nvenc
    --mode list|all      覆盖列表/全量选择（脚本化用）
    --list-file PATH     指定列表文件（默认 <src>/selected_list.txt）
    --config PATH        tools.json 路径（默认脚本同目录）
    --bin PATH           额外 exe 查找目录，可多次；默认也会找 D:\\media-transcode-main\\bin
    --overwrite          不跳过已存在且非空的产物
    --show-details       打印每条实际执行的命令
    --dry-run            只列任务和命令，不执行
    --yes                所有交互都取默认值（脚本化不阻塞）：跳过参数确认与倒计时
    --limit N            最多处理 N 个文件（调试用）
    --include-dirs A,B   只扫描 src 下这些一级子目录
    --ext-filter .jpg,.mov   filter 命令用；也可给其它命令
    --recycle            clean 删除时走 Windows 回收站（默认永久删除）
    --allow-dovi-clean   允许 clean 清理杜比视界源片（默认保护、跳过不删）
    --kill-tree          Ctrl+C 时用 taskkill /T 连子进程树一起杀（默认只杀直接子进程）
    --video-tag TAG      genlist/压缩：额外识别的视频压缩产物中缀，可多次
                         （默认只取 VideoOutputExt；SkipExt 是源片标记）
    --csv-name NAME      genlist 明细 CSV 文件名，默认 selected_manifest.csv
    --split-list         genlist 另出 photo / video 两份分类清单

示例
    media.bat zip "E:\\手机相册"
    media.bat img "E:\\手机相册"
    media.bat zip "E:\\raw_photos" "F:\\精选"       :: 按 selected_list.txt 压到 F:\\精选
    media.bat all "E:\\raw_photos" "F:\\压缩库" --workers 8
    media.bat comp "E:\\手机相册"
    media.bat clean "E:\\手机相册"
    media.bat clean "E:\\手机相册" "F:\\原始归档"
    media.bat genlist "E:\\raw_photos" "F:\\精选"   :: 精选删过之后，把剩下的记回清单
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import (CancelledError, FIRST_COMPLETED,
                               ThreadPoolExecutor, wait)
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import blake3_sample as b3  # noqa: E402  统一原图采样指纹
import te_metadata as tmd  # noqa: E402  转码产物的 TimeEcho 标记（图片 XMP / 视频 metadata）
DEFAULT_BIN = Path(r"D:\media-transcode-main\bin")
DEFAULT_LIST_NAME = "selected_list.txt"
LOG_DIR = HERE / "logs"
COMMANDS = ("zip", "all", "img", "video", "qsv", "filter", "comp", "clean",
            "check", "genlist")
ENCODERS = ("cpu", "qsv", "vcn", "nvenc")
KIND_IMAGE, KIND_VIDEO = "image", "video"
# 原版 zip.ps1 的「自动化模式」：执行前给 10 秒反悔窗口。
# zip / filter 属交互模式，走 Y 确认，不倒计时。
AUTO_COMMANDS = ("all", "img", "video", "qsv")
AUTO_COUNTDOWN_SEC = 10

# genlist 用：src 里认可为「未压缩原件」的后缀。比 tools.json 的格式表宽，
# 因为清单只负责把名字映射回原件，不要求当前工具有能力压缩它。
GEN_PHOTO_EXTS = (
    ".jpg", ".jpeg", ".jpe", ".jfif", ".heic", ".heif", ".hif",
    ".png", ".tif", ".tiff", ".webp", ".bmp", ".dng",
    ".raw", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf",
    # .jxl = tjxl.py 的 cjxl -d 0 无损 JPEG 重封装；genlist 反查原图时同等对待。
    # 真正压缩由 tools.json 里支持 JXL / JPEG-2000 解码的 magick 承担。
    ".jxl", ".jpx", ".jp2", ".j2k", ".jpc", ".jpm", ".jpt",
)
GEN_VIDEO_EXTS = (
    ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".mts", ".m2ts",
    ".mpg", ".mpeg", ".ts", ".webm", ".flv", ".3gp",
)
GEN_SKIP_FILES = {"thumbs.db", ".ds_store", "desktop.ini", ".localized",
                  "selected_list.txt", "selected_manifest.csv"}
DEFAULT_CSV_NAME = "selected_manifest.csv"
# tools.json 里形如 bin/vmaf.json 的相对资源（前面不能是盘符/目录，避免改到绝对路径）
ASSET_RE = re.compile(r"(?<![\w/\\.])bin[\\/]([A-Za-z0-9_.\-]+)")

# ---- 中断控制 --------------------------------------------------------------
# 第一次 Ctrl+C：STOP 置位 -> 图片当前批次跑完、排队任务取消；视频进程立即被杀。
# 第二次 Ctrl+C：直接 os._exit(130)，兜底防某个线程卡死。
STOP = threading.Event()
_in_prompt = False              # ask() 正在等 input()，此时 Ctrl+C 必须抛异常才能脱身
_interrupt_count = 0
_announced = False              # 中断提示只打一次
_watchdog_started = False
_kill_tree = False              # --kill-tree：连子进程树一起杀

# 正在跑的外部进程：Popen -> 是否「可立即中断」（视频 True，图片 / ffprobe False）
_active_procs: Dict[subprocess.Popen, bool] = {}
_active_lock = threading.Lock()


class Aborted(Exception):
    """交互提示里按 Ctrl+C，或中断后又要交互：直接中止本次运行。"""


class _NullWriter:
    """--quiet：吞掉所有常规 stdout，只保留 stderr 错误与 JSONL 进度。

    JsonlProgress 写自己的文件句柄，不受 stdout 重定向影响。
    """

    def write(self, s):
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False

    def fileno(self):
        raise OSError("quiet stdout has no fileno")
# 子进程 PATH 前面要插入的 bin 目录（随拷贝的文件夹走，保证 DLL / 兄弟 exe 可解析）
_child_bin_dirs: List[Path] = []
# 本次运行的参数；__main__ 用它决定结束时是否保留独立控制台窗口
_last_opts = None
# ffmpeg -stats_period（秒）：从源头降低进度行频率；0 = 不改命令
_stats_period = 1
_STATS_PERIOD_SUPPORT: Dict[str, bool] = {}


# ---------------------------------------------------------------- 基础工具

def human(n: float) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return f"{int(f)}B" if unit == "B" else f"{f:.1f}{unit}"
        f /= 1024
    return f"{f:.1f}TB"


def norm_ext(e: str) -> str:
    e = e.strip().lower()
    return e if e.startswith(".") else "." + e


def norm_rel(s: str) -> str:
    """相对路径归一化：统一分隔符、去前导 ./ 与 /、大小写不敏感。"""
    s = s.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/").casefold()


def parse_ext_filter(text: str) -> Set[str]:
    if not text:
        return set()
    parts = re.split(r"[,|\s]+", text)
    out = set()
    for p in parts:
        p = p.strip().lstrip("*")
        if p:
            out.add(norm_ext(p))
    return out


def walk_files(root: Path, skip_dir: Optional[Path] = None) -> List[Path]:
    out: List[Path] = []
    skip = skip_dir.resolve() if skip_dir else None
    for dirpath, dirs, files in os.walk(root):
        if skip is not None:
            dirs[:] = [d for d in dirs
                       if (Path(dirpath) / d).resolve() != skip]
        for fn in files:
            out.append(Path(dirpath) / fn)
    out.sort(key=lambda p: str(p).lower())
    return out


# --------------------------------------------- 命名规则（tools.json 是唯一来源）
# VideoOutputExt = ".venc.mp4" -> 唯一的压缩产物后缀（中缀 .venc + 容器 .mp4）。
#
# SkipExt = ".skip,.av1,.h265" 不是产物后缀，而是「源文件名里的中缀标记」：
#   x.skip.mp4 / x.skip.mov / x.av1.mkv / x.h265.mov / x.h265.mkv /
#   x.skip.h265.mp4 ...
# 这些是历史压缩件或明确不压的源片。所有场景都不再压缩：
#   A→B 压缩 -> 原样复制到 B（保持相对目录与文件名）；就地压缩 -> 直接跳过。
# 在 clean / 反查清单里它们一律按「源文件」对待，绝不拿来配对删除其它原片。
def split_video_ext(video_ext: str) -> Tuple[str, str]:
    parts = video_ext.lower().split(".")
    if len(parts) >= 3:
        return "." + parts[-2], "." + parts[-1]
    return "", video_ext.lower()


def video_product_suffixes(video_ext: str,
                           extra: Sequence[str] = ()) -> Tuple[str, ...]:
    """压缩视频的完整产物后缀。默认只有 VideoOutputExt（.venc.mp4）。

    extra 来自 --video-tag，供老库里其它自定义产物中缀显式追加。
    SkipExt 不再派生产物后缀：它们是源片标记，不是产物。
    """
    marker, container = split_video_ext(video_ext)
    tags: List[str] = []
    if marker:
        tags.append(marker)
    for t in extra:
        t = str(t).strip().lower().lstrip(".")
        if t:
            tags.append("." + t)
    return tuple(dict.fromkeys(t + container for t in tags if t))


def norm_skip_markers(skip_exts: Iterable[str]) -> Tuple[str, ...]:
    """SkipExt -> 规范化的中缀标记，如 ('.skip', '.av1', '.h265')。"""
    return tuple(dict.fromkeys(
        norm_ext(str(x)) for x in skip_exts if str(x).strip()))


def has_skip_marker(name: str, markers: Sequence[str]) -> bool:
    """文件名里是否带 SkipExt 中缀标记（不区分大小写，可叠加）。

    x.h265.mp4 / x.skip.mov / x.av1.mkv / x.skip.h265.mp4 -> True
    x.h265 / x.skip（末级后缀本身就是标记）-> True
    x.mp4 / x.venc.mp4 -> False
    """
    parts = name.lower().split(".")
    ms = set(markers)
    if len(parts) < 2:
        return False
    if len(parts) == 2:
        return ("." + parts[-1]) in ms
    return any(("." + seg) in ms for seg in parts[1:-1])


def skip_base(name: str, markers: Sequence[str]) -> str:
    """剥掉结尾连续的 SkipExt 标记，得到主体名：x.skip.h265.mp4 -> x。"""
    ms = set(markers)
    parts = Path(name).stem.split(".")
    while len(parts) > 1 and ("." + parts[-1].lower()) in ms:
        parts.pop()
    return ".".join(parts)


def is_skip_video(name: str, markers: Sequence[str],
                  video_exts: Iterable[str]) -> bool:
    """带 SkipExt 标记、且末级后缀是视频容器 —— 才算「跳过源片」。

    非视频后缀（如 x.skip.txt）不算，保持旧行为：不压缩、也不复制。
    """
    ext = Path(name.lower()).suffix
    return ext in set(video_exts) and has_skip_marker(name, markers)


# 跳过源片只做「复制 / 跳过」，不进编码器，所以容器识别范围比
# cfg.video_exts（由 tools.json 的编码器 format 决定）更宽。
SKIP_VIDEO_CONTAINERS: frozenset[str] = frozenset(GEN_VIDEO_EXTS) | frozenset({
    ".m4v", ".3gp", ".3g2", ".ts", ".mts", ".m2ts", ".m2t", ".mpg",
    ".mpeg", ".mpe", ".mpv", ".m2v", ".vob", ".f4v", ".asf", ".rm",
    ".rmvb", ".webm", ".ogv", ".divx", ".mxf", ".qt", ".tod", ".mod",
})


def soft_naming(config_path: Path) -> Tuple[str, str, Set[str]]:
    """genlist 用：只读 tools.json 的命名字段，不构造 Config、不找 exe、不探测显卡。
    配置缺失/损坏时回退到内置默认值。"""
    image_ext, video_ext = ".avif", ".venc.mp4"
    skip_exts: Set[str] = {".skip", ".av1", ".h265"}
    try:
        if config_path.is_file():
            raw = json.loads(config_path.read_text(encoding="utf-8-sig"))
            image_ext = norm_ext(raw.get("ImageOutputExt") or image_ext)
            video_ext = norm_ext(raw.get("VideoOutputExt") or video_ext)
            s = raw.get("SkipExt")
            if s is not None:
                skip_exts = {norm_ext(x) for x in str(s).split(",") if x.strip()}
    except Exception:  # noqa: BLE001
        pass
    return image_ext, video_ext, skip_exts


def compressed_kind(name: str, image_ext: str,
                    video_suffixes: Sequence[str]) -> Optional[str]:
    """判断一个文件是不是「已经是压缩产物」，返回 image / video / None。"""
    low = name.lower()
    if image_ext and low.endswith(image_ext):
        return KIND_IMAGE
    for suf in video_suffixes:
        if suf and low.endswith(suf):
            return KIND_VIDEO
    return None


def relstr(path: Path, root: Path) -> str:
    """相对路径，统一 / 分隔，供清单与 CSV 使用。"""
    return os.path.relpath(path, root).replace(os.sep, "/")


def ask(prompt: str, default: str, yes: bool = False) -> str:
    global _in_prompt
    if STOP.is_set():
        raise Aborted()
    if yes:
        return default
    _in_prompt = True
    try:
        ans = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        # 不再吞成默认值：genlist 的覆盖确认默认是 y，吞掉会真的覆盖清单
        print()
        raise Aborted()
    finally:
        _in_prompt = False
    if STOP.is_set():
        raise Aborted()
    return ans or default


def confirm(prompt: str, yes: bool = False, default_no: bool = True) -> bool:
    if yes:
        return True
    hint = "输入 y 确认，直接回车取消" if default_no else "Y/n"
    ans = ask(f"{prompt}（{hint}）： ", "n" if default_no else "y").strip().lower()
    ok = ans in ("y", "yes", "是", "确认")
    return ok if default_no else (ans not in ("n", "no", "否"))


def tail(text: str, limit: int = 20) -> str:
    lines = [x for x in (text or "").splitlines() if x.strip()]
    return "\n".join(lines[-limit:])


def display_cmd(argv: Sequence[str]) -> str:
    """生成可复制的 Windows 命令行（仅用于显示）。"""
    return subprocess.list2cmdline(list(argv))


def _popen_kw() -> dict:
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE,
              text=True, encoding="utf-8", errors="replace", bufsize=1)
    if _child_bin_dirs:
        # 让子进程优先在随包携带的 bin 里找 DLL / 依赖工具；
        # Windows 本来就会搜 exe 所在目录，这里是再加一层保险。
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join(
            [str(d) for d in _child_bin_dirs] + [env.get("PATH", "")])
        kw["env"] = env
    if os.name == "nt":
        # CREATE_NEW_PROCESS_GROUP 禁用子进程对控制台 Ctrl+C 的响应。
        # Windows 的 Ctrl+C 是「广播给所有附着进程」，不加这个 flag 会连
        # 正在处理的图片工具一起杀掉；加上之后，图片能跑完当前批次，
        # 视频则由看门狗显式 p.kill() 立即终止。
        kw["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return kw


def _register_proc(p, interruptible: bool) -> None:
    with _active_lock:
        _active_procs[p] = interruptible
    # 补上 Popen 与登记之间的竞态：STOP 已置位的可中断进程立刻杀掉
    if STOP.is_set() and interruptible:
        _kill_one(p)


def _unregister_proc(p) -> None:
    with _active_lock:
        _active_procs.pop(p, None)


def _kill_one(p) -> None:
    try:
        if p.poll() is not None:
            return
        if _kill_tree and os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           timeout=3)
        else:
            p.kill()
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass


def kill_active(all_procs: bool = False) -> int:
    """杀掉「可立即中断」的子进程（默认只视频）；all_procs=True 时全杀。"""
    with _active_lock:
        items = [(p, hard) for p, hard in _active_procs.items()
                 if all_procs or hard]
    n = 0
    for p, _ in items:
        _kill_one(p)
        _unregister_proc(p)
        n += 1
    return n


def _interrupt_watchdog() -> None:
    """守护线程：STOP 后立刻杀视频进程，并持续清掉之后新注册的可中断进程。

    STOP 一旦置位就永不 clear，所以必须先阻塞等待一次，再进入带 sleep 的
    循环。旧写法是 STOP.wait(0.1) + if STOP.is_set()：置位后 wait 立即返回、
    循环里又没有休眠，守护线程会满速反复调用 kill_active()，白烧一个 CPU
    核心直到进程退出。
    """
    STOP.wait()                       # 阻塞到第一次 Ctrl+C
    while True:
        kill_active()
        time.sleep(0.2)               # 仍需周期性清理之后新注册的可中断进程


def _on_sigint(signum, frame) -> None:
    # 信号处理器里只做轻活，杀进程交给看门狗，避免锁重入 / 阻塞
    global _interrupt_count
    _interrupt_count += 1
    if _interrupt_count >= 2:
        try:
            kill_active(all_procs=True)
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        os._exit(130)
    STOP.set()
    if _in_prompt:
        # input() 阻塞时自定义 handler 不会让它返回，必须抛异常才能脱身
        raise KeyboardInterrupt


def install_interrupt(kill_tree: bool = False) -> None:
    global _watchdog_started, _kill_tree
    _kill_tree = kill_tree
    if _watchdog_started:
        return
    _watchdog_started = True
    try:
        signal.signal(signal.SIGINT, _on_sigint)
    except (ValueError, OSError):
        pass               # 非主线程 / 嵌入式环境：退回默认行为
    threading.Thread(target=_interrupt_watchdog, daemon=True,
                     name="interrupt-watchdog").start()


def announce_stop(stage: str = "", ui=None) -> None:
    """中断提示只打一次；UI 走 note()（内部带锁），进度条样式一行不改。"""
    global _announced
    if _announced:
        return
    _announced = True
    if stage == KIND_VIDEO:
        msg = "⛔ 已收到中断：立即终止当前视频（再按一次 Ctrl+C 强制退出）"
    elif stage == KIND_IMAGE:
        msg = "⛔ 已收到中断：当前图片跑完即停，不再开始新任务（再按一次 Ctrl+C 强制退出）"
    else:
        msg = "⛔ 已收到中断：停止后续任务（再按一次 Ctrl+C 强制退出）"
    try:
        ui.note(msg) if ui else print(msg, flush=True)
    except Exception:  # noqa: BLE001
        print(msg, flush=True)


def spawn(argv: Sequence[str], interruptible: bool = False) -> Tuple[int, str, str]:
    """跑外部命令；interruptible=True 的进程会在 Ctrl+C 时被立即杀掉。"""
    p = subprocess.Popen(list(argv), **_popen_kw())
    _register_proc(p, interruptible)
    try:
        out, err = p.communicate()
    finally:
        _unregister_proc(p)
    return p.returncode, out or "", err or ""


def _progress_lines(stream) -> Iterable[str]:
    """ffmpeg -stats 既可能用 \\r 也可能用 \\n 分隔，两种都要切开。"""
    buf = ""
    while True:
        ch = stream.read(1)
        if not ch:
            break
        if ch in "\r\n":
            if buf.strip():
                yield buf
            buf = ""
        else:
            buf += ch
    if buf.strip():
        yield buf


def spawn_stream(argv: Sequence[str], on_line=None,
                 interruptible: bool = True) -> Tuple[int, str, str]:
    """视频专用：流式读 stderr 交给 on_line；Ctrl+C 时可立即中断。

    stderr 的 read(1) 会阻塞，所以放到守护线程里读、主线程用带超时的队列取。
    这样即使子进程派生了孙进程占着管道句柄，也不会把工作线程永久卡住。
    """
    p = subprocess.Popen(list(argv), **_popen_kw())
    _register_proc(p, interruptible)
    out_lines: List[str] = []
    err_tail: List[str] = []
    q: "queue.Queue[Tuple[str, object]]" = queue.Queue()
    END = object()

    def drain(stream, tag: str) -> None:
        try:
            for line in _progress_lines(stream):
                q.put((tag, line))
        except Exception:  # noqa: BLE001
            pass
        finally:
            q.put((tag, END))

    threads = [threading.Thread(target=drain, args=(p.stdout, "out"), daemon=True),
               threading.Thread(target=drain, args=(p.stderr, "err"), daemon=True)]
    for th in threads:
        th.start()
    try:
        ended = 0
        stop_at = None
        while ended < 2:
            try:
                tag, item = q.get(timeout=0.15)
            except queue.Empty:
                if STOP.is_set() and interruptible:
                    if stop_at is None:
                        stop_at = time.time()
                    _kill_one(p)
                    # 孙进程可能还占着管道写句柄，读线程永远等不到 EOF；
                    # 给 3 秒宽限后强制收尾，避免工作线程空转。
                    if time.time() - stop_at > 3:
                        break
                continue
            if item is END:
                ended += 1
                continue
            if tag == "out":
                out_lines.append(str(item))
            else:
                line = str(item)
                err_tail.append(line)
                if len(err_tail) > 40:
                    err_tail.pop(0)
                if on_line:
                    on_line(line)
        if ended < 2:
            _kill_one(p)
        try:
            rc = p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_one(p)
            rc = p.wait()
    finally:
        _unregister_proc(p)
    return rc, "".join(out_lines), "\n".join(err_tail)


def video_duration(src: Path, opts: argparse.Namespace) -> float:
    """ffprobe 取时长；失败返回 0，进度条自动退化为不确定态。"""
    cache = getattr(opts, "_durations", None)
    if cache is None:
        cache = {}
        opts._durations = cache
    key = str(src)
    if key in cache:
        return cache[key]
    cfg = getattr(opts, "cfg", None)
    exe = cfg.resolve_exe("ffprobe") if cfg else shutil.which("ffprobe")
    dur = 0.0
    if exe:
        try:
            rc, out, _ = spawn([exe, "-v", "error", "-show_entries",
                                "format=duration", "-of",
                                "default=noprint_wrappers=1:nokey=1", str(src)])
            if rc == 0:
                dur = float((out or "").strip().splitlines()[0])
        except Exception:  # noqa: BLE001
            dur = 0.0
    cache[key] = dur
    return dur


_DOVI_CACHE: Dict[str, bool] = {}


def is_dovi_source(src: Path, cfg: Optional["Config"]) -> bool:
    """源视频是否带 DOVI configuration record（杜比视界动态元数据）。

    只在 clean 判定「要不要删源」时调用，带进程级缓存；压缩阶段不逐个探测，
    避免上万视频多跑一遍 ffprobe。读不出来一律返回 False（按普通文件处理）。
    """
    key = str(src)
    if key in _DOVI_CACHE:
        return _DOVI_CACHE[key]
    exe = cfg.resolve_exe("ffprobe") if cfg else shutil.which("ffprobe")
    flag = False
    if exe:
        try:
            rc, out, _ = spawn([
                str(exe), "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream_side_data=side_data_type",
                "-of", "json", str(src)])
            if rc == 0:
                flag = "DOVI" in (out or "").upper()
        except Exception:  # noqa: BLE001
            flag = False
    _DOVI_CACHE[key] = flag
    return flag


# kill_active() 已移到 _popen_kw() 之后的「中断控制」区块统一实现。


def recycle_or_delete(path: Path, recycle: bool) -> None:
    if not recycle:
        path.unlink()
        return
    if os.name != "nt":
        raise RuntimeError("--recycle 只在 Windows 上可用")
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION = 3, 0x0004, 0x0010
    FOF_ALLOWUNDO, FOF_NOERRORUI = 0x0040, 0x0400
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(path.resolve()) + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        raise OSError(f"移入回收站失败（code={rc}）")
    # rc=0 也可能被系统/用户中途取消；不检查会把「没删掉」误报成成功。
    if op.fAnyOperationsAborted:
        raise OSError("删除操作被系统中止（文件可能仍在原处）")
    if path.exists():
        raise OSError("文件仍然存在，删除未生效")


def detect_encoder(ffmpeg_exe: str = "") -> str:
    """自动检测并实测硬件编码器，挑当前机器上真正可用的最快编码器。

    无独显但有 Intel 核显时 hevc_qsv 仍远快于 libx265 CPU；但仅凭显卡名称
    不够（驱动/ffmpeg 可能不支持），所以用 2 帧 lavfi 实测一次，失败才回退 cpu。
    """
    codec = {"qsv": "hevc_qsv", "nvenc": "hevc_nvenc", "vcn": "hevc_amf"}

    def probe(enc: str) -> bool:
        exe = ffmpeg_exe or "ffmpeg"
        try:
            rc, _, _ = spawn([
                exe, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=320x240:r=10:d=0.2",
                "-frames:v", "2", "-c:v", codec[enc], "-f", "null", "-",
            ])
            return rc == 0
        except Exception:
            return False

    candidates: list[str] = []
    if os.name == "nt":
        try:
            rc, out, _ = spawn([
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue "
                "| Select-Object -ExpandProperty Name) -join \"`n\"",
            ])
            names = out.lower()
            for kw, enc in (("nvidia", "nvenc"), ("intel", "qsv"), ("amd", "vcn")):
                if kw in names:
                    candidates.append(enc)
        except Exception:
            pass
    for enc in ("nvenc", "qsv", "vcn"):
        if enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        if probe(enc):
            return enc
    return "cpu"


# ---------------------------------------------------------------- 配置

@dataclass
class ToolCmd:
    name: str
    exe: str
    argv: List[str]          # 模板参数已替换，仍保留 $IN$ / $OUT$
    priority: int
    category: str


@dataclass
class Checker:
    name: str
    tool: str
    category: str
    formats: Set[str]
    metric: str
    regex: str
    transform: str
    grading: List[dict]
    argv: List[str]


@dataclass
class VideoPolicy:
    """tools.json 的 VideoPolicy 段；三项都有安全默认值，配置缺失也能跑。"""
    fallback_to_cpu: bool = True       # 硬编失败自动用同一 ffmpeg 的 cpu 模板重试
    protect_dovi_source: bool = True   # clean 默认跳过杜比视界源片
    force_main10: bool = False         # 全局强制 p010le/Main10（默认关，见下方说明）


def _policy_bool(v, default: bool) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(v)


class Config:
    def __init__(self, path: Path, bin_dirs: Sequence[Path], encoder: str):
        self.path = path
        if not path.is_file():
            raise RuntimeError(f"配置文件不存在：{path}")
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        self.raw = raw
        for key in ("ImageOutputExt", "VideoOutputExt", "SkipExt"):
            if key not in raw:
                raise RuntimeError(f"tools.json 缺少 {key}")
        self.image_ext: str = norm_ext(raw["ImageOutputExt"])
        self.video_ext: str = norm_ext(raw["VideoOutputExt"])
        self.skip_exts: Set[str] = {
            norm_ext(x) for x in raw["SkipExt"].split(",") if x.strip()}
        # SkipExt 是源文件名中缀标记，不是压缩产物后缀
        self.skip_markers = norm_skip_markers(self.skip_exts)
        # 压缩产物的完整后缀（.avif 走 image_ext；视频只有 VideoOutputExt）
        self.video_suffixes = video_product_suffixes(self.video_ext)
        self.reserved: int = int(raw.get("ReservedCores", 2))
        vp = raw.get("VideoPolicy") or {}
        self.video_policy = VideoPolicy(
            fallback_to_cpu=_policy_bool(vp.get("FallbackToCpu"), True),
            protect_dovi_source=_policy_bool(vp.get("ProtectDoviSource"), True),
            force_main10=_policy_bool(vp.get("QsvForceMain10"), False))
        self.tools: dict = raw.get("tools", {})
        self.speed_override: str = ""   # 本次运行的编码速度档（fast/normal/slow），不写回配置
        self.bin_dirs = [p for p in bin_dirs if p]
        self._exe_cache: Dict[str, Optional[str]] = {}
        # zip 交互里临时改的模板变量：{工具名: {mode: {VAR: value}}}
        # mode：图片为 "default"，视频为当前编码器名。只影响本次运行，不写回 json。
        # 必须在 _build_map() 之前初始化。
        self.param_overrides: Dict[str, Dict[str, Dict[str, str]]] = {}

        self.auto_encoder = encoder not in ENCODERS
        enc = detect_encoder(self.resolve_exe("ffmpeg") or "") if self.auto_encoder else encoder
        self.encoder = enc
        self.command_map, self.image_exts, self.video_exts = self._build_map(enc)
        self.checkers = self._build_checkers()
        # 自动探测选出的编码器统一用 medium 速度（各编码器 speed_map.normal），
        # 不沿用 qsv 模板的 slower；手动指定编码器仍按 tools.json 模板默认值。
        if self.auto_encoder:
            apply_speed_override(self, "normal")

    def set_param_overrides(self, ov) -> None:
        """应用 zip 交互里的临时参数并重算命令表（不写 tools.json）。"""
        self.param_overrides = ov or {}
        self.command_map, self.image_exts, self.video_exts = \
            self._build_map(self.encoder)
        # 重算命令表会覆盖掉之前写入 argv 的速度档，这里按 tools.json 重新映射。
        if self.speed_override:
            apply_speed_override(self, self.speed_override)

    def template_for(self, name: str,
                     mode: str = "default") -> Tuple[list, dict]:
        """取某工具某模式的原始参数行与变量值（含已覆盖值），供预览用。
        视频模式不存在时跟 _build_map() 一样回退到 cpu。"""
        tool = self.tools.get(name) or {}
        if mode != "default":
            modes = tool.get("modes") or {}
            m = modes.get(mode) or modes.get("cpu") or {}
            rows = m.get("parameters", tool.get("parameters", []))
            base = m.get("template_parameters",
                         tool.get("template_parameters", {})) or {}
        else:
            rows = tool.get("parameters", [])
            base = tool.get("template_parameters", {}) or {}
        vals = {str(k).upper(): str(v) for k, v in dict(base).items()}
        vals.update(self.param_overrides.get(name, {}).get(mode, {}))
        return rows or [], vals

    # -- 工具定位 ----------------------------------------------------------
    def abs_asset(self, text: str) -> str:
        """把 checker 命令里的相对资源（libvmaf=model='path=bin/vmaf.json'）
        换成绝对路径。原 PowerShell 靠 Set-Location 到工具根目录才成立，
        Python 版不能依赖调用者当前目录。"""
        def repl(m: "re.Match") -> str:
            name = Path(m.group(0).replace("\\", "/")).name
            for d in self.bin_dirs:
                cand = Path(d) / name
                if cand.is_file():
                    return cand.as_posix()      # 保持正斜杠，ffmpeg 过滤器里更安全
            return m.group(0)
        return ASSET_RE.sub(repl, text)

    def resolve_exe(self, spec: str) -> Optional[str]:
        """spec 为 tools.json 的 path（空则用工具名）。查找：给定路径 / bin 目录 / PATH。"""
        if not spec:
            return None
        if spec in self._exe_cache:
            return self._exe_cache[spec]
        if os.path.isabs(spec) or "/" in spec or "\\" in spec:
            found = spec if Path(spec).is_file() else None
        else:
            found = None
            exe = spec if spec.lower().endswith(".exe") else spec + ".exe"
            for d in self.bin_dirs:
                cand = Path(d) / exe
                if cand.is_file():
                    found = str(cand)
                    break
            if not found:
                found = shutil.which(spec) or shutil.which(exe)
        self._exe_cache[spec] = found
        return found

    def missing_tools(self) -> List[str]:
        out = []
        for name, tool in self.tools.items():
            if self.resolve_exe(tool.get("path") or name) is None:
                out.append(name)
        return out

    # -- 命令模板 ----------------------------------------------------------
    @staticmethod
    def _flat_args(rows: Iterable, tpl: dict) -> List[str]:
        out: List[str] = []
        for row in rows or []:
            for item in (row if isinstance(row, (list, tuple)) else [row]):
                val = str(item)
                for k, v in (tpl or {}).items():
                    val = val.replace(f"${k.upper()}$", str(v))
                out.append(val)
        return out

    def _build_map(self, encoder: str) -> Tuple[Dict[str, List[ToolCmd]], Set[str], Set[str]]:
        cmap: Dict[str, List[ToolCmd]] = {}
        image_exts: Set[str] = set()
        video_exts: Set[str] = set()
        for name, tool in self.tools.items():
            category = tool.get("category")
            if category not in (KIND_IMAGE, KIND_VIDEO):
                continue
            fmts = [norm_ext(e) for e in tool.get("format", [])]
            (image_exts if category == KIND_IMAGE else video_exts).update(fmts)
            exe = self.resolve_exe(tool.get("path") or name)
            if not exe:
                continue
            priority = int(tool.get("priority", 99))
            if category == KIND_VIDEO:
                modes = tool.get("modes", {})
                mode = modes.get(encoder) or modes.get("cpu")
                if not mode:
                    continue
                mode_key = encoder
                rows = mode.get("parameters", [])
                tpl = dict(mode.get("template_parameters",
                                    tool.get("template_parameters", {})) or {})
                keys = [f"{e}_{encoder}" for e in fmts]
            else:
                mode_key = "default"
                rows = tool.get("parameters", [])
                tpl = dict(tool.get("template_parameters", {}) or {})
                keys = list(fmts)
            # zip 交互里改过的变量在这里生效；键不存在也能新增，
            # 因为 _flat_args() 遍历的是 tpl 的键。
            tpl.update(self.param_overrides.get(name, {}).get(mode_key, {}))
            argv = self._flat_args(rows, tpl)
            # QsvForceMain10：仅当用户明确要求时，才把 8-bit 源也升成
            # Main10/p010le。默认关闭 —— 实测 10-bit 源自动协商本来就会
            # 得到 Main10/yuv420p10le，与强制 p010le 的产物字节级一致；
            # 全局强制只会把 95% 的 8-bit 素材无谓升位、降低老设备兼容性。
            if (category == KIND_VIDEO and encoder == "qsv"
                    and self.video_policy.force_main10 and "-c:v" in argv):
                pos = argv.index("-c:v") + 2
                argv[pos:pos] = ["-pix_fmt", "p010le",
                                 "-profile:v", "main10"]
            for key in keys:
                cmap.setdefault(key, []).append(
                    ToolCmd(name=name, exe=exe, argv=list(argv),
                            priority=priority, category=category))
        for key in cmap:
            cmap[key].sort(key=lambda c: c.priority)
        return cmap, image_exts, video_exts

    def speed_value(self, mode: str) -> Optional[tuple]:
        """返回当前模式下 (speed_param, 目标值)；配置或档位缺失时返回 None。"""
        modes = ((self.tools.get("ffmpeg") or {}).get("modes") or {})
        m = modes.get(mode) or {}
        val = (m.get("speed_map") or {}).get(self.speed_override)
        param = m.get("speed_param") or ""
        return (param, val) if (param and val) else None

    def cpu_fallback_cmd(self, t: "Task") -> Optional["Cmd"]:
        """硬编失败时，用同一个 ffmpeg 的 cpu 模板现场构造一条重试命令。

        不改 t.cmds（扫描阶段的参数预览仍只显示本次选中的编码器），也不写回
        tools.json。CPU 模板同样没有 -pix_fmt，10-bit HDR / 12-bit 都能保住。
        """
        if self.encoder == "cpu":
            return None
        tool = self.tools.get("ffmpeg") or {}
        cpu = (tool.get("modes") or {}).get("cpu")
        if not cpu:
            return None
        exe = self.resolve_exe(tool.get("path") or "ffmpeg")
        if not exe:
            return None
        tpl = dict(cpu.get("template_parameters",
                           tool.get("template_parameters", {})) or {})
        # 与 _build_map() 保持一致：zip 交互里对 cpu 模式改过的变量也要生效，
        # 否则「预览参数」和真正执行的回退命令会不一致。
        tpl.update(self.param_overrides.get("ffmpeg", {}).get("cpu", {}))
        argv = self._flat_args(cpu.get("parameters", []), tpl)
        argv = [a.replace("$IN$", str(t.src)).replace("$OUT$", str(t.tmp))
                for a in argv]
        argv = with_stats_period(argv, exe)
        sv = self.speed_value("cpu")
        if sv:
            argv = replace_speed_arg(argv, *sv)
        argv = add_video_metadata(argv, t, video_profile(self, "cpu"))
        return Cmd(tool="ffmpeg(cpu)", argv=[exe] + argv)

    def _build_checkers(self) -> List[Checker]:
        out = []
        for c in self.raw.get("checker", []) or []:
            out.append(Checker(
                name=c.get("name", ""),
                tool=c.get("tool", ""),
                category=c.get("category", ""),
                formats={norm_ext(e) for e in c.get("format", [])},
                metric=c.get("metric_name", ""),
                regex=c.get("result_regex", ""),
                transform=c.get("value_transform", "") or "",
                grading=c.get("grading", []) or [],
                argv=[self.abs_asset(a) for a in
                      self._flat_args(c.get("parameters", []), {})],
            ))
        return out

    def checker_for(self, ext: str) -> Optional[Checker]:
        for c in self.checkers:
            if ext in c.formats:
                return c
        return None

    def default_workers(self) -> int:
        return max(1, (os.cpu_count() or 2) - self.reserved)


def replace_speed_arg(argv: List[str], param: str, val: str) -> List[str]:
    """替换命令模板里速度参数后面的字面量（如 -preset medium -> -preset slow）。"""
    out = list(argv)
    for i in range(len(out) - 1):
        if out[i] == param:
            out[i + 1] = val
    return out


def apply_speed_override(cfg: Config, speed: str) -> None:
    """按 tools.json 的 speed_map 把 fast/normal/slow 映射为当前编码器的真实参数值。

    与 --video-quality 一致：只改内存中的命令表，绝不写回 tools.json。
    """
    if speed not in ("fast", "normal", "slow"):
        return
    modes = ((cfg.tools.get("ffmpeg") or {}).get("modes") or {})
    mode = cfg.encoder if cfg.encoder in modes else ("cpu" if "cpu" in modes else "")
    if not mode:
        return
    sv = ((modes.get(mode) or {}).get("speed_map") or {}).get(speed)
    param = (modes.get(mode) or {}).get("speed_param") or ""
    if not sv or not param:
        return
    cfg.speed_override = speed
    for key, cmds in list(cfg.command_map.items()):
        if not any(c.category == KIND_VIDEO for c in cmds):
            continue
        cfg.command_map[key] = [
            ToolCmd(name=c.name, exe=c.exe,
                    argv=replace_speed_arg(c.argv, param, sv),
                    priority=c.priority, category=c.category)
            for c in cmds
        ]


# ---------------------------------------------------------------- 任务

@dataclass
class Cmd:
    tool: str
    argv: List[str]


@dataclass
class Task:
    src: Path
    rel: str
    kind: str
    ext: str
    dst: Path
    tmp: Path
    size: int
    copy: bool = False          # True = 源已是压缩产物，直接原样复制，不调外部工具
    cmds: List[Cmd] = field(default_factory=list)
    cmd_cfg: Optional["Config"] = None   # 延迟构建命令时使用的配置
    probe_mark: bool = False             # 处理到本文件时才做 XMP/容器标记解析


@dataclass
class Result:
    task: Task
    ok: bool
    tool: str = ""
    new_size: int = 0
    elapsed: float = 0.0
    error: str = ""
    note: str = ""
    dry: bool = False
    cancelled: bool = False      # Ctrl+C 中断：不算失败、不重试、不写错误日志


@dataclass
class Scan:
    tasks: List[Task]
    total_files: int
    skipped_transcoded: int      # 压缩产物、且没给 dst（同目录只能跳过）
    skipped_marked: int
    skipped_existing: int
    skipped_kind: int
    copy_count: int              # 压缩产物、给了 dst -> 直接复制任务
    missing_list: List[str]
    all_rels: Set[str]
    mode_desc: str


def load_selected_list(path: Optional[Path]) -> Optional[Set[str]]:
    """读 selected_list.txt 的【第一列】作为源相对路径。

    photo_selection_sync.py 现在会在每行追加 5 列 size/ctime 指纹供 sync_moved.py 用；
    这里只取第一列，且用 csv.reader 正确还原带逗号/引号的路径。
    旧的纯路径格式（每行一列）没有逗号，csv 读出来仍是单列，完全兼容。
    """
    if not path or not path.is_file():
        return None
    entries = set()
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if not row:
                continue
            s = row[0].strip()
            if not s or s.startswith("#"):
                continue
            entries.add(norm_rel(s))
    return entries


def load_rel_map(path: Optional[Path]) -> Dict[str, str]:
    """读列表文件的【第二列】作为产物目标相对路径 album_rel（可选）。

    第一列 source_rel 仍由 load_selected_list 负责过滤；第二列存在时，
    产物按 album_rel 的目录与主体名输出，从而还原源文件移动前的相册结构。
    """
    if not path or not path.is_file():
        return {}
    out: Dict[str, str] = {}
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            sr = norm_rel(row[0])
            ar = row[1].strip()
            if sr and ar and not ar.startswith("#"):
                out[sr] = ar.replace("\\", "/")
    return out


_TARGET_VIDEO_TAILS = (".venc", ".h265", ".h264")


def safe_rel_path(rel: str) -> Optional[Path]:
    """把列表里的相对路径转成安全的 Path；拒绝绝对路径、盘符与 .. 越界。"""
    s = str(rel or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    s = s.lstrip("/")
    if not s or Path(s).is_absolute() or (":" in s.split("/")[0]):
        return None
    parts = [p for p in s.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    return Path(*parts)


def out_rel_for_target(target_rel: str, kind: str, cfg: Config) -> Optional[Path]:
    """按 album_rel 计算产物相对路径：保留目录与主体名，仅替换输出后缀。"""
    p = safe_rel_path(target_rel)
    if p is None:
        return None
    stem = p.stem
    if kind == KIND_VIDEO:
        while True:
            low = stem.lower()
            tail = next((t for t in _TARGET_VIDEO_TAILS if low.endswith(t)), None)
            if not tail:
                break
            stem = stem[:-len(tail)]
        suffix = cfg.video_ext
    else:
        suffix = cfg.image_ext
    return p.with_name(stem + suffix)


def choose_list_mode(list_path: Optional[Path], selected: Optional[Set[str]],
                     opts: argparse.Namespace) -> Tuple[str, Optional[Set[str]]]:
    """zip 交互询问；其它命令自动：指定了 --list-file 用列表，否则全量。--mode 可覆盖。"""
    if selected is None:
        print("未指定 --list-file -> 全量扫描")
        if opts.mode == "list":
            print(f"[警告] 指定了 --mode list，但没找到列表文件：{list_path}，已回退全量")
        return "all", None

    if opts.mode in ("list", "all"):
        return opts.mode, (selected if opts.mode == "list" else None)

    if opts.command == "zip" and not opts.yes:
        print(f"\n发现清单：{list_path}（{len(selected)} 条）")
        print("  [L] 按列表压缩：只处理清单里列出的源文件")
        print("  [A] 遍历全部：忽略清单，处理目录下所有支持的图片/视频")
        ans = ask("请选择 [L=按列表(默认) / A=全量]： ", "l").strip().lower()
        return ("all", None) if ans in ("a", "all", "全量") else ("list", selected)

    print(f"发现清单：{list_path}（{len(selected)} 条）-> 自动按列表处理"
          + ("（--mode all 可改为全量）" if opts.command != "zip" else ""))
    return "list", selected


def out_path(src_root: Path, dst_root: Optional[Path], rel: str,
             kind: str, cfg: Config) -> Path:
    p = Path(rel)
    suffix = cfg.image_ext if kind == KIND_IMAGE else cfg.video_ext
    out_rel = p.with_name(p.stem + suffix)
    return (dst_root or src_root) / out_rel


def ffmpeg_has_stats_period(exe: str) -> bool:
    """-stats_period 是 ffmpeg 5.0+ 才有的全局选项；老版本别加，免得命令直接失败。"""
    if exe not in _STATS_PERIOD_SUPPORT:
        ok = False
        try:
            rc, out, _ = spawn([exe, "-version"])
            m = re.search(r"ffmpeg version (\d+)\.", out)
            ok = bool(m and int(m.group(1)) >= 5)
        except Exception:  # noqa: BLE001
            ok = False
        _STATS_PERIOD_SUPPORT[exe] = ok
    return _STATS_PERIOD_SUPPORT[exe]


def with_stats_period(argv: List[str], exe: str) -> List[str]:
    """在 -stats 后面插 -stats_period N，把 ffmpeg 的进度输出从 0.5s 降到 N 秒。"""
    if (_stats_period <= 0 or "-stats" not in argv
            or "-stats_period" in argv or not ffmpeg_has_stats_period(exe)):
        return argv
    out = list(argv)
    out[out.index("-stats") + 1:out.index("-stats") + 1] = [
        "-stats_period", str(_stats_period)]
    return out


def image_profile(cfg: Config, tool_name: str) -> str:
    """图片产物标记：avif-q<quality>。"""
    try:
        _, vals = cfg.template_for(tool_name, "default")
        q = vals.get("QUALITY") or vals.get("Q") or "auto"
        return f"avif-q{q}"
    except Exception:  # noqa: BLE001
        return "avif-q?"


def video_profile(cfg: Config, encoder: str) -> str:
    """视频产物标记：hevc-<encoder>-<quality>，如 hevc-qsv-21。"""
    mode = encoder if encoder in ENCODERS else "cpu"
    try:
        _, vals = cfg.template_for("ffmpeg", mode)
        q = next((vals[k] for k in ("QUALITY", "CRF", "QP", "CQ") if k in vals), "auto")
        return f"hevc-{mode}-{q}"
    except Exception:  # noqa: BLE001
        return f"hevc-{mode}"


def source_hash_of(t: Task) -> str:
    """原图 BLAKE3 四段采样指纹；源文件已不在时返回空串，不影响转码。"""
    if getattr(t, "copy", False):
        return ""
    try:
        return b3.sample_hash(t.src)
    except OSError:
        return ""


def add_video_metadata(argv: List[str], t: Task, profile: str) -> List[str]:
    """把 TimeEcho:* 自定义 metadata 插到 ffmpeg 输出文件名之前。"""
    args = tmd.video_metadata_args(profile, t.ext.lstrip(".").upper(), t.size,
                                   source_hash=source_hash_of(t))
    return list(argv[:-1]) + args + list(argv[-1:])


def cmds_for(t: Task, cfg: Config) -> List[Cmd]:
    """按当前 command_map 生成任务的执行命令（$IN$ / $OUT$ 已代入）。
    单独抽出来，是因为 zip 里临时改过模板参数后要能原地刷新已扫描的任务。"""
    key = t.ext if t.kind == KIND_IMAGE else f"{t.ext}_{cfg.encoder}"
    out: List[Cmd] = []
    for c in cfg.command_map.get(key, []):
        argv = [a.replace("$IN$", str(t.src)).replace("$OUT$", str(t.tmp))
                for a in c.argv]
        if t.kind == KIND_VIDEO:
            argv = with_stats_period(argv, c.exe)
            argv = add_video_metadata(argv, t, video_profile(cfg, cfg.encoder))
        tool = c.name
        if t.kind == KIND_VIDEO:
            codec = next((argv[i + 1] for i in range(len(argv) - 1)
                          if argv[i] == "-c:v"), "")
            if codec:
                tool = f"{c.name}({codec})"
        out.append(Cmd(tool=tool, argv=[c.exe] + argv))
    return out


def ensure_cmds(t: Task) -> List[Cmd]:
    """真正要执行/预览某条任务时才构建命令（含视频 BLAKE3 采样哈希）。"""
    if not t.cmds and t.cmd_cfg is not None:
        t.cmds = cmds_for(t, t.cmd_cfg)
    return t.cmds


def refresh_task_cmds(tasks: Sequence[Task], cfg: Config) -> None:
    """参数改动后重算所有任务的命令，不用重新扫描文件（src/dst/tmp 已确定）。"""
    for t in tasks:
        if not t.copy:
            t.cmds = cmds_for(t, cfg)


def build_task(p: Path, src_root: Path, dst_root: Optional[Path],
               kind: str, cfg: Config, target_rel: Optional[str] = None,
               rel: Optional[str] = None,
               probe_mark: bool = False) -> Optional[Task]:
    rel = rel if rel is not None else str(p.relative_to(src_root))
    ext = p.suffix.lower()
    key = ext if kind == KIND_IMAGE else f"{ext}_{cfg.encoder}"
    if not cfg.command_map.get(key):
        return None
    out_rel = out_rel_for_target(target_rel, kind, cfg) if target_rel else None
    dst = (dst_root or src_root) / out_rel if out_rel else out_path(src_root, dst_root, rel, kind, cfg)
    tmp = dst.with_name(dst.name + ".tmp")
    return Task(src=p, rel=rel, kind=kind, ext=ext, dst=dst, tmp=tmp,
                size=p.stat().st_size, cmd_cfg=cfg, probe_mark=probe_mark)


class ScanSpinner:
    """扫描阶段的 ⠋ 旋转符，跟原 New-ConsoleSpinner 一样用 \r 原地刷新。"""
    CH = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, enabled: bool = True, out=None):
        self.enabled = bool(enabled) and sys.stdout.isatty()
        self.out = out or sys.stdout
        self.i = 0

    def tick(self, n: int) -> None:
        if not self.enabled:
            return
        self.out.write(f"\r{self.CH[self.i % len(self.CH)]} 扫描目录中  [{n} 个文件]     ")
        self.out.flush()
        self.i += 1

    def done(self, n: int) -> None:
        if self.enabled:
            self.out.write(f"\r扫描完成  [{n} 个文件]          \n")
            self.out.flush()


def build_copy_task(p: Path, src_root: Path, dst_root: Path,
                    kind: str, target_rel: Optional[str] = None,
                    rel: Optional[str] = None) -> Task:
    """src 里的文件本身已经是压缩产物：原样复制到 dst，保持相对目录与文件名。"""
    rel = rel if rel is not None else str(p.relative_to(src_root))
    out_rel = safe_rel_path(target_rel) if target_rel else None
    dst = dst_root / out_rel if out_rel else dst_root / rel
    return Task(src=p, rel=rel, kind=kind, ext=p.suffix.lower(), dst=dst,
                tmp=dst.with_name(dst.name + ".tmp"),
                size=p.stat().st_size, copy=True, cmds=[])


def scan_tasks(src: Path, dst_root: Optional[Path], cfg: Config,
               mode: str, include_dirs: Set[str], ext_filter: Set[str],
               selected: Optional[Set[str]], overwrite: bool,
               limit: int, video_suffixes: Sequence[str],
               progress_cb=None,
               rel_map: Optional[Dict[str, str]] = None) -> Scan:
    tasks: List[Task] = []
    all_rels: Set[str] = set()
    n_trans = n_marked = n_exist = n_kind = n_copy = 0
    total = 0

    for p in walk_files(src):
        if STOP.is_set():
            break                     # 只读扫描，中断后交给 cmd_compress 收尾
        rel = str(p.relative_to(src))
        nrel = norm_rel(rel)
        mapped = rel_map.get(nrel) if rel_map else None
        all_rels.add(nrel)
        total += 1
        if progress_cb and total % 50 == 0:
            progress_cb(total)

        parts = Path(rel).parts
        if include_dirs and (len(parts) < 2 or parts[0].casefold() not in include_dirs):
            continue
        # 列表模式下先过滤：不在列表里的文件不必做任何产物探测/元数据检查。
        if selected is not None and nrel not in selected:
            continue

        name = p.name.lower()
        ext = p.suffix.lower()

        # ---- 「不压缩」的两类文件：压缩产物 + SkipExt 标记的跳过源片 ----
        # 统一规则：给了 dst 就原样复制过去（保持相对目录/文件名，不二次压缩），
        # 没给 dst（就地）就直接跳过。两类都遵守 mode / ext_filter / selected 约束。
        ckind = compressed_kind(p.name, cfg.image_ext, video_suffixes)
        skip_video = (not ckind and is_skip_video(
            p.name, cfg.skip_markers, SKIP_VIDEO_CONTAINERS))
        # 格式可显示（浏览器能直接打开）且带 TimeEcho:Transcoded=true 的产物，
        # 即使后缀不是 .avif/.venc.mp4 也不再重复转码。
        # 这种 XMP / 容器标签解析延迟到 run_task 处理到该文件时才做，
        # 扫描阶段只读文件名与 stat，保证预处理极短。
        if ckind or skip_video:
            kind = ckind or KIND_VIDEO
            if ext_filter and ext not in ext_filter:
                continue
            if mode == KIND_IMAGE and kind != KIND_IMAGE:
                n_kind += 1
                continue
            if mode == KIND_VIDEO and kind != KIND_VIDEO:
                n_kind += 1
                continue
            if selected is not None and nrel not in selected:
                continue
            if dst_root is None:
                # 同目录：产物没法再生成一份，跳过源片也不产出任何东西
                if skip_video:
                    n_marked += 1
                else:
                    n_trans += 1
                continue
            t = build_copy_task(p, src, dst_root, kind, mapped, rel)
            if not overwrite and t.dst.exists() and t.dst.stat().st_size > 0:
                n_exist += 1
                continue
            tasks.append(t)
            n_copy += 1
            if limit and len(tasks) >= limit:
                break
            continue

        # 非视频的 SkipExt 标记文件（如 x.skip.txt）：保持旧行为，不压缩也不复制
        if has_skip_marker(p.name, cfg.skip_markers):
            n_marked += 1
            continue
        if ext_filter and ext not in ext_filter:
            continue
        if ext in cfg.image_exts:
            kind = KIND_IMAGE
        elif ext in cfg.video_exts:
            kind = KIND_VIDEO
        else:
            continue
        if mode == KIND_IMAGE and kind != KIND_IMAGE:
            n_kind += 1
            continue
        if mode == KIND_VIDEO and kind != KIND_VIDEO:
            n_kind += 1
            continue
        if selected is not None and nrel not in selected:
            continue

        probe_mark = (not ckind and not skip_video
                      and (ext in tmd.DISPLAY_IMAGE_EXT or ext in tmd.DISPLAY_VIDEO_EXT))
        t = build_task(p, src, dst_root, kind, cfg, mapped, rel, probe_mark)
        if t is None:
            continue
        if not overwrite and t.dst.exists() and t.dst.stat().st_size > 0:
            n_exist += 1
            continue
        tasks.append(t)
        if limit and len(tasks) >= limit:
            break

    missing = sorted(selected - all_rels) if selected else []
    desc = ("按指定列表过滤" if selected is not None else "全量扫描")
    return Scan(tasks=tasks, total_files=total, skipped_transcoded=n_trans,
                skipped_marked=n_marked, skipped_existing=n_exist,
                skipped_kind=n_kind, copy_count=n_copy,
                missing_list=missing, all_rels=all_rels, mode_desc=desc)


# ---------------------------------------------------------------- 执行

PROGRESS_RE = re.compile(
    r"time=(\d{2}):(\d{2}):(\d{2})\.(\d+).*?speed=\s*([\d.]+)x")


def make_video_cb(ui: ConsoleUI, duration: float, progress=None):
    """把 ffmpeg -stats 的一行换算成视频胶囊条的百分比 / 倍速 / ETA。"""
    def cb(line: str) -> None:
        m = PROGRESS_RE.search(line)
        if not m:
            return
        h, mi, s, frac, sp = m.groups()
        cur = int(h) * 3600 + int(mi) * 60 + int(s) + float("0." + frac)
        speed = float(sp)
        pct = min(100.0, cur / duration * 100) if duration > 0 else None
        eta = ((duration - cur) / speed
               if duration > 0 and speed > 0.05 else None)
        ui.video_update(pct, cur, duration or None, speed, eta)
        if progress:
            progress.video_update(pct, cur, duration or None, speed, eta)
    return cb


def run_copy_task(t: Task, opts: argparse.Namespace) -> Result:
    """源已是压缩产物：原样复制，保留 mtime；先写 .tmp 再原子替换。"""
    start = time.time()
    if opts.dry_run:
        return Result(task=t, ok=True, dry=True, tool="copy")
    try:
        t.dst.parent.mkdir(parents=True, exist_ok=True)
        if t.tmp.exists():
            t.tmp.unlink()
        shutil.copy2(t.src, t.tmp)
        os.replace(t.tmp, t.dst)
        return Result(task=t, ok=True, tool="copy",
                      new_size=t.dst.stat().st_size,
                      elapsed=time.time() - start,
                      note="源已是压缩文件，直接复制")
    except Exception as e:  # noqa: BLE001
        return Result(task=t, ok=False, tool="copy",
                      elapsed=time.time() - start, error=str(e))
    finally:
        try:
            if t.tmp.exists():
                t.tmp.unlink()
        except OSError:
            pass


def perform_copies(tasks: List[Task], opts: argparse.Namespace) -> List[Result]:
    """复制任务不进 ConsoleUI（既不改进度条样式，也不让 0% 压缩率混进统计）。"""
    if not tasks:
        return []
    print(f"\n▶ 直接复制 {len(tasks)} 个不压缩文件"
          "（压缩产物 + SkipExt 跳过源片，原样复制，不二次压缩）")
    results: List[Result] = []
    for i, t in enumerate(tasks, 1):
        if STOP.is_set():
            announce_stop()
            opts.copy_not_started = len(tasks) - i + 1
            break
        r = run_copy_task(t, opts)
        results.append(r)
        if i <= 20:
            if r.dry:
                print(f"  [待复制] {t.rel}  ->  {t.dst}")
            elif r.ok:
                print(f"  [已复制] {t.rel}  ->  {t.dst}  {human(r.new_size)}")
            else:
                print(f"  [失败]   {t.rel}  {r.error}")
        elif i == 21:
            print("  …… 其余复制结果见下方汇总")
    return results


def run_task(t: Task, opts: argparse.Namespace) -> Result:
    start = time.time()

    def cancelled(not_started: bool = False) -> Result:
        return Result(task=t, ok=False, cancelled=True,
                      elapsed=time.time() - start,
                      error="未开始" if not_started else "已中断")

    if STOP.is_set():
        return cancelled(not_started=True)
    # 处理到本文件时才做 XMP / 容器元数据解析：若已是 TimeEcho 转码产物，
    # 则按原样复制处理（同目录则跳过），不进入转码与命令构建流程。
    if t.probe_mark:
        try:
            hint = "image" if t.kind == KIND_IMAGE else "video"
            cfg = getattr(opts, "cfg", None)
            probe = cfg.resolve_exe("ffprobe") if hint == "video" and cfg else ""
            if tmd.is_transcoded_displayable(t.src, hint, probe):
                if t.dst == t.src:
                    return Result(task=t, ok=True, tool="skip",
                                  note="源已是压缩产物，同目录跳过")
                return run_copy_task(t, opts)
        except Exception:  # noqa: BLE001
            pass
    ensure_cmds(t)
    if opts.dry_run:
        return Result(task=t, ok=True, dry=True,
                      tool=t.cmds[0].tool if t.cmds else "")
    if not t.cmds:
        return Result(task=t, ok=False, error="没有可用的工具命令")

    t.dst.parent.mkdir(parents=True, exist_ok=True)
    ui = getattr(opts, "ui", None)
    progress = getattr(opts, "progress", None)
    cfg = getattr(opts, "cfg", None)
    cmds = list(t.cmds)
    n_primary = len(cmds)
    # 视频硬编失败 -> 自动补一条 CPU 命令，尽量把「压缩产物」做出来。
    # 这里不动 t.cmds，ZIP 的参数预览仍只展示本次选中的编码器模板。
    if (t.kind == KIND_VIDEO and cfg is not None
            and getattr(cfg, "video_policy", None)
            and cfg.video_policy.fallback_to_cpu and cfg.encoder != "cpu"):
        fb = cfg.cpu_fallback_cmd(t)
        if fb:
            cmds.append(fb)
    last_error = ""
    for idx, cmd in enumerate(cmds):
        if STOP.is_set():
            break
        try:
            if t.tmp.exists():
                t.tmp.unlink()
        except OSError:
            pass
        if opts.show_details:
            emit_detail_note(f"CMD [{cmd.tool}] {display_cmd(cmd.argv)}", opts)
        try:
            if t.kind == KIND_VIDEO and ui:
                duration = video_duration(t.src, opts)
                ui.video_start(t.rel, duration)
                if progress:
                    progress.video_start(t.rel, duration)
                try:
                    rc, out, err = spawn_stream(
                        cmd.argv, make_video_cb(ui, duration, progress),
                        interruptible=True)
                finally:
                    ui.video_done()
                    if progress:
                        progress.video_done()
            else:
                # --plain 下视频也走 spawn()，所以按任务类型显式传标记，
                # 不能靠「用了 spawn_stream 就是视频」来判断。
                rc, out, err = spawn(
                    cmd.argv, interruptible=(t.kind == KIND_VIDEO))
            if STOP.is_set() and t.kind == KIND_VIDEO:
                # 视频已被 kill，退出码非 0，绝不能当失败去换下一个方案重试。
                # 图片进程不会被杀，输出是完整的，必须照常判定成功 / 失败。
                break
            output = out + err
            if rc == 0 and t.tmp.exists() and t.tmp.stat().st_size > 0:
                new_size = t.tmp.stat().st_size
                note = ""
                try:
                    os.replace(t.tmp, t.dst)
                except OSError:
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S%f")
                    alt = t.dst.with_name(f"conflict_{stamp}_{t.dst.name}")
                    os.replace(t.tmp, alt)
                    note = f"目标被占用，已另存为 {alt.name}"
                # 图片 XMP 标记：纯盒子注入，像素不变，失败不影响转码结果。
                if (t.kind == KIND_IMAGE and cfg is not None
                        and t.dst.suffix.lower() == cfg.image_ext):
                    try:
                        tmd.stamp_avif_xmp(
                            t.dst, image_profile(cfg, cmd.tool),
                            t.ext.lstrip(".").upper(), t.size,
                            source_hash=source_hash_of(t))
                    except Exception:  # noqa: BLE001
                        pass
                return Result(task=t, ok=True, tool=cmd.tool, new_size=new_size,
                              elapsed=time.time() - start, note=note)
            last_error += f"[{cmd.tool}] exit={rc}\n{tail(output)}\n"
        except Exception as e:  # noqa: BLE001
            last_error += f"[{cmd.tool}] {e}\n"
        finally:
            try:
                if t.tmp.exists():
                    t.tmp.unlink()
            except OSError:
                pass
        if STOP.is_set():
            break
        if idx < len(cmds) - 1:
            if idx + 1 >= n_primary:
                msg = (f"  [回退] {t.rel}：{cmd.tool} 失败，"
                       "自动回退 CPU (libx265 / CRF=23) 重试一次")
            else:
                msg = f"  [重试] {t.rel}：{cmd.tool} 失败，换下一个方案"
            ui.note(msg) if ui else print(msg)
    if STOP.is_set():
        return cancelled()
    return Result(task=t, ok=False, elapsed=time.time() - start, error=last_error)


def write_err_log(results: Sequence[Result]) -> Optional[Path]:
    bad = [r for r in results if not r.ok and not r.cancelled]
    if not bad:
        return None
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_root: Path = LOG_DIR
    except OSError:
        # 脚本被拷到只读位置（U 盘 / Program Files）时，日志退到临时目录
        log_root = Path(tempfile.gettempdir()) / "media_transcode_py" / "logs"
        log_root.mkdir(parents=True, exist_ok=True)
    path = log_root / f"err-{datetime.now():%Y-%m-%d}.log"
    with open(path, "a", encoding="utf-8") as f:
        for r in bad:
            f.write(f"\n[{datetime.now():%H:%M:%S}] 失败: {r.task.rel}\n"
                    f"源: {r.task.src}\n错误: {r.error}\n{'-' * 60}")
    return path


# ---------------------------------------------------------------- 终端进度 UI

FG = {
    "green":  "\x1b[38;2;62;207;142m",
    "amber":  "\x1b[38;2;240;173;78m",
    "red":    "\x1b[38;2;241;76;76m",
    "blue":   "\x1b[38;2;74;158;255m",
    "purple": "\x1b[38;2;162;119;255m",
    "gray":   "\x1b[38;2;92;92;92m",
    "muted":  "\x1b[38;2;139;139;139m",
}
RST = "\x1b[0m"


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def display_width(s: str) -> int:
    """终端显示列数：ANSI 序列不计宽，中文 / emoji 记 2 列，组合符记 0。"""
    w = 0
    for ch in ANSI_RE.sub("", s):
        o = ord(ch)
        if o < 32 or ch in ("\ufe0e", "\ufe0f", "\u200d") or 0x300 <= o <= 0x36f:
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def paint(text: str, color: str, on: bool) -> str:
    return f"{FG[color]}{text}{RST}" if on and color in FG else text


def enable_vt() -> bool:
    """Windows 控制台打开 VT/ANSI（Windows Terminal 默认已开）。"""
    if os.name != "nt":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint()
        if not k.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        return bool(k.SetConsoleMode(h, mode.value | 0x0004))
    except Exception:  # noqa: BLE001
        return False


def _parent_exe_name() -> str:
    """父进程的可执行文件名（小写）；拿不到就返回空串。纯 ctypes，零依赖。"""
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_wchar_p,
            ctypes.POINTER(wintypes.DWORD)]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k.OpenProcess(0x1000, False, os.getppid())   # QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            b = ctypes.create_unicode_buffer(1024)
            sz = wintypes.DWORD(1024)
            if not k.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(sz)):
                return ""
            return os.path.basename(b.value).lower()
        finally:
            k.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return ""


# 这些父进程说明「不是用户在已打开的终端里敲的命令」：
# 直接执行 xxx.py / 双击 .py 会走文件关联 -> py.exe；快捷方式 -> explorer.exe。
# 这类窗口背后没有交互式 shell 撑着，脚本一退出整个窗口就被系统销毁。
_LAUNCHER_PARENTS = {"py.exe", "pyw.exe", "pythonw.exe", "explorer.exe"}


def owns_console() -> bool:
    """判断「这个控制台窗口会不会随本脚本退出而自动关闭」。

    会关 -> 必须暂停，否则汇总一闪而过：
      * 控制台里只有本进程（GetConsoleProcessList == 1，双击/快捷方式）
      * 父进程是 py.exe / pyw.exe / explorer.exe（xxx.py 走文件关联）
    不会关 -> 不打扰用户：
      * 在已打开的 cmd / PowerShell / Windows Terminal 里敲 python xxx.py
        （父进程是交互式 shell，n >= 2）

    注意：进程数本身区分不了「临时窗口」和「已有终端」，两者都 >= 2，
    所以补上了父进程判据。拿不准时返回 True —— 误判只是多按一次回车，
    漏判是直接丢结果。
    """
    if os.name != "nt" or not (sys.stdout.isatty() and sys.stdin.isatty()):
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        buf = (wintypes.DWORD * 64)()
        n = k.GetConsoleProcessList(buf, 64)
        if 0 < n <= 1:
            return True
        return _parent_exe_name() in _LAUNCHER_PARENTS
    except Exception:  # noqa: BLE001
        return True


def hold_console(opts, rc: int) -> None:
    """独立控制台窗口跑完后不自动关，留给用户看汇总结果。

    --no-pause 立即退出；--pause 强制等待（无条件）；--hold N 保留 N 秒自动关。
    已有交互式终端 / 输出重定向 / CI 默认不暂停，避免打扰脚本化调用。
    """
    if opts is None:
        return
    if getattr(opts, "no_pause", False):
        return
    if not getattr(opts, "pause", False) and not owns_console():
        return
    secs = max(0, int(getattr(opts, "hold", 0) or 0))
    try:
        print(f"\n{'─' * 60}")
        if STOP.is_set():
            print("⛔ 已中断：上方是已完成部分的汇总，未处理的源文件均未被改动。")
        if secs:
            print(f"执行结束（退出码 {rc}）。窗口保留 {secs} 秒后自动关闭…")
            time.sleep(secs)
        else:
            print(f"执行结束（退出码 {rc}）。结果见上方，按回车键关闭窗口…")
            try:
                input()
            except (EOFError, KeyboardInterrupt):
                pass
    except Exception:  # noqa: BLE001
        pass


def fmt_clock(sec: Optional[float]) -> str:
    if sec is None or sec < 0:
        return "--:--"
    s = int(sec)
    if s >= 3600:
        return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"


def ratio_tier(pct: float) -> Tuple[str, str]:
    """三档分色：<20% 差(红) / 20-50% 一般(黄) / >=50% 优(绿)。"""
    if pct < 20:
        return "red", "差"
    if pct < 50:
        return "amber", "一般"
    return "green", "优"


def dot_meter(pct: float, on: bool, cells: int = 12) -> str:
    n = max(0, min(cells, int(round(cells * pct / 100.0))))
    col, _ = ratio_tier(pct)
    return paint("●" * n, col, on) + paint("○" * (cells - n), "gray", on)


def global_bar(pct: float, on: bool, width: int = 24) -> str:
    n = int(round(width * max(0.0, min(100.0, pct)) / 100.0))
    if n >= width:
        return paint("━" * width, "purple", on)
    if n > 0:
        return (paint("━" * n + "╸", "purple", on)
                + paint("─" * (width - n - 1), "gray", on))
    return paint("─" * width, "gray", on)


def capsule_bar(pct: Optional[float], on: bool, width: int = 24) -> str:
    """视频动态胶囊：●━━━╸────●；pct 为 None 时显示不确定态跑马灯。"""
    if pct is None:
        pos = int(time.time() * 3) % max(1, width - 2)
        return (paint("●", "blue", on) + paint("─" * pos, "gray", on)
                + paint("◆", "blue", on)
                + paint("─" * (width - 2 - pos), "gray", on)
                + paint("●", "gray", on))
    n = int(round(width * max(0.0, min(100.0, pct)) / 100.0))
    lead = "━" * max(0, n - 1) + ("╸" if n > 0 else "")
    tail = "─" * (width - len(lead))
    return (paint("●" + lead, "blue", on) + paint(tail, "gray", on)
            + paint("●", "blue" if n >= width else "gray", on))


def short_name(s: str, width: int = 30) -> str:
    return s if len(s) <= width else "…" + s[-(width - 1):]


def emit_detail_note(text: str, opts) -> None:
    """--show-details：网页走 JSONL note，命令行走控制台 UI。"""
    progress = getattr(opts, "progress", None)
    if progress is not None:
        progress.note(text)
        return
    ui = getattr(opts, "ui", None)
    if ui is not None:
        ui.note(text)
        return
    print(text)


class JsonlProgress:
    """结构化进度输出（网页调用用）：写 JSONL 事件 + 原子状态快照。

    与 ConsoleUI 完全独立：默认 CLI 不放这条 sink，行为与以前一致；
    只有传 --progress-jsonl 时才启用。事件类型：
      start  任务开始（total / images / videos / src / dst / encoder）
      phase  阶段切换（image / video，action=start|done）
      file   单文件完成（含单文件压缩率、原始/输出字节、工具、耗时）
      video  单个视频的进度（start / update / done，pct / cur / dur / speed / eta）
      done   任务结束（rc / state / 汇总）
    同时把聚合状态原子写进 status 文件，供前端轮询。
    """

    def __init__(self, jsonl_path: Path, status_path: Path):
        self.jsonl_path = jsonl_path
        self.status_path = status_path
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        jsonl_path.write_text("", encoding="utf-8")
        # album_manifest.jsonl 写在目标输出目录（压缩文件所在目录），供备份校验工具
        # 在 EXIF 缺失时作为独立匹配链路；每行对应一个成功转码的产物。
        self.dst_root = jsonl_path.parent.parent
        self.manifest_path = self.dst_root / "album_manifest.jsonl"
        self.manifest_fh = None
        try:
            self.dst_root.mkdir(parents=True, exist_ok=True)
            self.manifest_fh = self.manifest_path.open("a", encoding="utf-8")
        except OSError:
            self.manifest_fh = None
        self.lock = threading.Lock()
        self.start_t = time.time()
        self.total = 0
        self.images_total = 0
        self.videos_total = 0
        self.done = 0
        self.success = 0
        self.failed = 0
        self.cancelled = 0
        self.src_bytes = 0
        self.new_bytes = 0
        self.phase = "scan"
        self.current: dict = {}
        self.state = "running"

    def _event(self, event_type: str, **kw) -> None:
        obj = {"type": event_type, "ts": round(time.time(), 3)}
        obj.update(kw)
        line = json.dumps(obj, ensure_ascii=False)
        with self.lock:
            try:
                with self.jsonl_path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass
            self._snapshot()

    def _snapshot(self) -> None:
        elapsed = max(0.0, time.time() - self.start_t)
        rate = self.done / elapsed if elapsed > 0.2 else 0.0
        eta = ((self.total - self.done) / rate) if rate > 0 and self.state == "running" else 0.0
        saved = max(0, self.src_bytes - self.new_bytes)
        ratio = (1 - self.new_bytes / self.src_bytes) * 100 if self.src_bytes else 0.0
        obj = {
            "version": 1,
            "state": self.state,
            "ts": time.time(),  # 最近一次快照时间；服务重启后据此判断任务是否仍在跑
            "phase": self.phase,
            "done": self.done,
            "total": self.total,
            "success": self.success,
            "failed": self.failed,
            "cancelled": self.cancelled,
            "images": self.images_total,
            "videos": self.videos_total,
            "src_bytes": self.src_bytes,
            "out_bytes": self.new_bytes,
            "saved": saved,
            "ratio": round(ratio, 2),
            "speed": round(rate, 2),
            "eta": round(eta, 1),
            "elapsed": round(elapsed, 1),
            "current": dict(self.current),
            "started": self.start_t,
            "finished": None if self.state == "running" else time.time(),
        }
        try:
            tmp = self.status_path.with_suffix(self.status_path.suffix + ".tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.status_path)
        except OSError:
            pass

    def start(self, total: int, images: int, videos: int, src: str,
              dst: str, encoder: str) -> None:
        self.total, self.images_total, self.videos_total = total, images, videos
        self._event("start", total=total, images=images, videos=videos,
                    src=src, dst=dst, encoder=encoder)

    def set_phase(self, name: str, action: str) -> None:
        # action=start -> 当前阶段切到 name；action=done -> 保持 name 直到下一阶段 start
        if action == "start":
            self.phase = name
        self._event("phase", phase=name, action=action)

    def note(self, text: str) -> None:
        self._event("note", text=text)

    def file(self, r: Result) -> None:
        with self.lock:
            self.done += 1
            if r.cancelled:
                self.cancelled += 1
            elif r.ok:
                self.success += 1
                self.src_bytes += r.task.size
                self.new_bytes += r.new_size
            else:
                self.failed += 1
        pct = (1 - r.new_size / r.task.size) * 100 if r.ok and r.task.size else 0.0
        self._event("file", name=r.task.rel, kind=r.task.kind,
                    ok=bool(r.ok), cancelled=bool(r.cancelled),
                    tool=r.tool, src_bytes=r.task.size, out_bytes=r.new_size,
                    ratio=round(pct, 2), saved=max(0, r.task.size - r.new_size),
                    elapsed=round(r.elapsed, 2), error=r.error[:400] if r.error else "")
        if self.manifest_fh and r.ok and not r.cancelled:
            try:
                album_rel = relstr(r.task.dst, self.dst_root)
                rec = {
                    "version": 1,
                    "album_rel": album_rel,
                    "source_rel": norm_rel(r.task.rel),
                    "source_size": r.task.size,
                    "source_hash": source_hash_of(r.task),
                    "source_ext": r.task.ext,
                    "out_size": r.new_size,
                    "tool": r.tool,
                    "ts": round(time.time(), 3),
                }
                self.manifest_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self.manifest_fh.flush()
            except (OSError, ValueError):
                pass

    def video_start(self, name: str, duration: float) -> None:
        self.current = {"name": name, "pct": 0.0 if duration else None,
                        "cur": 0.0, "dur": duration or None,
                        "speed": 0.0, "eta": None}
        # current 已包含 name，不能同时再传 name=，否则 _event 收到重复关键字。
        self._event("video", action="start", **self.current)

    def video_update(self, pct, cur, dur, speed, eta) -> None:
        if not self.current:
            return
        self.current.update({"pct": pct, "cur": cur, "dur": dur,
                             "speed": speed, "eta": eta})
        self._event("video", action="update", name=self.current.get("name", ""),
                    pct=pct, cur=cur, dur=dur, speed=speed, eta=eta)

    def video_done(self) -> None:
        if self.current:
            self._event("video", action="done", name=self.current.get("name", ""))
        self.current = {}

    def finish(self, rc: int, message: str = "") -> None:
        if self.manifest_fh:
            try:
                self.manifest_fh.close()
            except OSError:
                pass
            self.manifest_fh = None
        if rc == 0 or rc == 130:
            self.state = "cancelled" if rc == 130 else "done"
        else:
            self.state = "error"
        self._event("done", rc=rc, state=self.state, message=message,
                    done=self.done, total=self.total,
                    success=self.success, failed=self.failed,
                    cancelled=self.cancelled,
                    src_bytes=self.src_bytes, out_bytes=self.new_bytes)


class ConsoleUI:
    """两行常驻状态区：第 1 行总进度(B 风格)，第 2 行视频动态胶囊；
    完成的图片行插在状态区上方往下滚。所有输出走同一把锁。

    防闪烁：全程不发 ESC[2K 清行，改成「光标回退 + 原地覆盖 + 空格补齐」，
    任何一次刷新都不会出现整块空白帧。同时按三个来源分别节流：
      - 视频胶囊    ui_rate 秒一次，且只覆盖第 2 行
      - 顶部总进度  ui_rate*3 秒一次（两行一起覆盖）
      - 完成/注记行 ui_rate*0.6 秒攒一批，一次插入只重绘一次
    """

    def __init__(self, enabled: bool, total: int, color: bool = True,
                 out=None, ui_rate: float = 0.4):
        self.enabled = bool(enabled)
        self.total = max(1, total)
        self.color = bool(color)
        self.out = out or sys.stdout
        self.lock = threading.RLock()
        self.done = 0
        self.start_t = time.time()
        self.drawn = 0
        self.video = None
        self.tot_src = 0
        self.tot_new = 0
        self._last_video_paint = 0.0
        self._last_plain_bucket = -1
        self.prev_w = [0, 0]           # 状态区两行上一次的显示宽度
        self.pending: List[str] = []   # 攒起来批量插入的完成行 / 注记
        # 必须是真实时间戳：若置 0，第一次 completed 会被误判成「早就该刷了」，
        # 批量窗口从头到尾形同虚设。
        self.last_flush = time.time()
        self.last_global = 0.0
        self.video_interval = max(0.05, float(ui_rate))
        self.batch_interval = max(0.05, self.video_interval * 0.6)
        self.global_interval = max(0.3, self.video_interval * 3)

    def _line_global(self, final: bool = False) -> str:
        pct = 100.0 * self.done / self.total
        elapsed = time.time() - self.start_t
        rate = self.done / elapsed if elapsed > 0.2 else 0.0
        eta = (self.total - self.done) / rate if rate > 0 and not final else None
        bar = global_bar(pct, self.color)
        head = paint("完成  " if final else "压缩中", "purple", self.color)
        if final:
            saved = self.tot_src - self.tot_new
            return (f"{head}  {bar}  {pct:3.0f}%  {self.done}/{self.total}  "
                    f"耗时 {fmt_clock(elapsed)}  "
                    f"节省 {human(max(0, saved))}")
        return (f"{head}  {bar}  {pct:3.0f}%  {self.done}/{self.total}  "
                f"剩余 {fmt_clock(eta)}  {rate:.1f} 文件/s")

    def _line_video(self) -> str:
        if not self.video:
            return paint("🎬 视频：等待中", "muted", self.color)
        v = self.video
        pct = v.get("pct")
        bar = capsule_bar(pct, self.color)
        pct_s = "  --.-%" if pct is None else f"  {pct:5.1f}%"
        cur = fmt_clock(v.get("cur"))
        dur = fmt_clock(v.get("dur")) if v.get("dur") else "--:--"
        speed = f"{v.get('speed', 0):.1f}x" if v.get("speed") else "--"
        eta = fmt_clock(v.get("eta"))
        return (f"🎬 {short_name(v['name'], 24):<24}  {bar}"
                f"{paint(pct_s, 'blue', self.color)}  "
                f"{cur}/{dur}  {speed}  ETA {eta}")

    def _cover_locked(self, text: str, old_w: int) -> int:
        """原地覆盖一行：写新内容 + 空格补齐到旧宽度，绝不发清行指令。

        多补 4 列余量，抵消中文 / emoji / 框线字符宽度估计误差；
        上限取终端宽度，避免行尾空格触发自动换行。
        """
        w = display_width(text)
        cols = max(40, shutil.get_terminal_size((120, 30)).columns - 1)
        target = min(max(old_w, w) + 4, cols)
        self.out.write(text + " " * max(0, target - w))
        return w

    def _rewind_locked(self, n: int = 2) -> None:
        """光标回到状态区第 1 行行首（n=1 回第 2 行），不清任何一行。"""
        if self.drawn:
            self.out.write(f"\x1b[{n}A\r")

    def _paint_locked(self, full: bool = True) -> None:
        """重画状态区。full=False 只覆盖视频行，顶部总进度一个字符都不动。"""
        g, v = self._line_global(), self._line_video()
        if not self.drawn:                       # 首帧：直接写两行
            self.out.write(g + "\n")
            self.out.write(v + "\n")
            self.prev_w = [display_width(g), display_width(v)]
            self.drawn = 2
            self.last_global = time.time()
            self.out.flush()
            return
        if full:
            self._rewind_locked(2)
            self.prev_w[0] = self._cover_locked(g, self.prev_w[0])
            self.out.write("\r\n")
            self.prev_w[1] = self._cover_locked(v, self.prev_w[1])
            self.last_global = time.time()
        else:
            self._rewind_locked(1)
            self.prev_w[1] = self._cover_locked(v, self.prev_w[1])
        self.out.write("\r\n")                    # 光标回到状态区下方
        self.drawn = 2
        self.out.flush()

    def _flush_locked(self) -> None:
        """把攒起来的完成行一次性插到状态区上方，整批只重绘一次。"""
        if not self.pending:
            return
        lines = self.pending
        self.pending = []
        self.last_flush = time.time()
        if not self.enabled:
            for line in lines:
                self.out.write(line + "\n")
            self.out.flush()
            return
        self._rewind_locked(2)
        j = 0

        def cover(text: str) -> int:
            nonlocal j
            old_w = self.prev_w[0] if j == 0 else (
                self.prev_w[1] if j == 1 else 0)
            j += 1
            w = self._cover_locked(text, old_w)
            self.out.write("\r\n")
            return w

        for line in lines:
            cover(line)
        w1 = cover(self._line_global())
        w2 = cover(self._line_video())
        self.prev_w = [w1, w2]
        self.drawn = 2
        self.last_global = time.time()
        self.out.flush()

    def start(self) -> None:
        if not self.enabled:
            return
        with self.lock:
            self._paint_locked()

    def note(self, text: str) -> None:
        with self.lock:
            if self.enabled:
                self.pending.append(text)
                self._flush_locked()      # 注记很少，立刻出，顺序不乱
            else:
                self.out.write(text + "\n")
                self.out.flush()

    def completed(self, r: Result) -> None:
        with self.lock:
            self.done += 1
            icon = "🖼️" if r.task.kind == KIND_IMAGE else "🎬"
            if r.cancelled:
                tag = "○ 未开始" if r.error == "未开始" else "⏹ 已中断"
                line = paint(f"{tag} [{self.done}/{self.total}] {r.task.rel}",
                             "gray", self.color)
            elif not r.ok:
                line = paint(f"✖ 失败 [{self.done}/{self.total}] {r.task.rel}",
                             "red", self.color)
            else:
                self.tot_src += r.task.size
                self.tot_new += r.new_size
                pct = (1 - r.new_size / r.task.size) * 100 if r.task.size else 0.0
                col, grade = ratio_tier(pct)
                idx = f"[{self.done:>{len(str(self.total))}}/{self.total}]"
                line = (f"{icon} {idx} {short_name(r.task.rel, 30):<30}  "
                        f"{dot_meter(pct, self.color)}  "
                        f"{paint(f'{pct:5.1f}%', col, self.color)}  "
                        f"{human(r.task.size)} → {human(r.new_size)}  "
                        f"{r.elapsed:4.1f}s  "
                        f"{paint('[' + grade + ']', col, self.color)}")
            if self.enabled:
                self.pending.append(line)
                if time.time() - self.last_flush >= self.batch_interval:
                    self._flush_locked()
            else:
                self.out.write(line + "\n")
                self.out.flush()

    def video_start(self, name: str, duration: float) -> None:
        with self.lock:
            self.video = {"name": name, "dur": duration,
                          "pct": 0.0 if duration else None,
                          "cur": 0.0, "speed": 0.0, "eta": None}
            self._last_plain_bucket = -1
            if self.enabled:
                self._flush_locked()
                self._paint_locked(full=True)
                self._last_video_paint = time.time()

    def video_update(self, pct, cur, dur, speed, eta) -> None:
        with self.lock:
            if not self.video:
                return
            self.video.update({"pct": pct, "cur": cur, "dur": dur,
                               "speed": speed, "eta": eta})
            now = time.time()
            if self.enabled:
                if self.pending and now - self.last_flush >= self.batch_interval:
                    self._flush_locked()          # 顺带把完成行一起刷出去
                    self._last_video_paint = now
                elif now - self._last_video_paint >= self.video_interval:
                    full = now - self.last_global >= self.global_interval
                    self._paint_locked(full=full)
                    self._last_video_paint = now
            else:
                bucket = -1 if pct is None else int(pct // 10)
                if bucket != self._last_plain_bucket:
                    self._last_plain_bucket = bucket
                    self.out.write(self._line_video() + "\n")
                    self.out.flush()

    def video_done(self) -> None:
        with self.lock:
            self.video = None
            if self.enabled:
                self._flush_locked()
                self._paint_locked(full=True)
                self._last_video_paint = time.time()

    def finish(self) -> None:
        with self.lock:
            if self.enabled:
                self._flush_locked()              # 收尾先把缓存的行全吐出来
                self._rewind_locked(2)
                self._cover_locked(self._line_global(final=True), self.prev_w[0])
                self.out.write("\r\n")
                self._cover_locked("", self.prev_w[1])   # 视频行用空格抹掉
                self.out.write("\r\n")
                self.drawn = 0
                self.out.flush()
            else:
                self.out.write(self._line_global(final=True) + "\n")
                self.out.flush()


def print_result(r: Result, idx: int, total: int) -> None:
    kind = "🖼️" if r.task.kind == KIND_IMAGE else "🎬"
    width = len(str(total))
    head = f" {kind} [{idx:>{width}}/{total:>{width}}]"
    if r.dry:
        print(f"{head} [待压] {r.task.rel}  ->  {r.task.dst.name}")
        return
    if r.cancelled:
        tag = "○ 未开始" if r.error == "未开始" else "⏹ 已中断"
        print(f"{head} {tag} {r.task.rel}")
        return
    if not r.ok:
        print(f"{head} ✖ 失败 {r.task.rel}")
        return
    pct = (1 - r.new_size / r.task.size) * 100 if r.task.size else 0
    extra = f"  {r.note}" if r.note else ""
    print(f"{head} {human(r.task.size):>9} → {human(r.new_size):>9} "
          f"[{pct:6.1f}%] [{r.elapsed:5.1f}s] [{r.tool}] {r.task.rel}{extra}")


def execute(tasks: List[Task], cfg: Config, opts: argparse.Namespace) -> List[Result]:
    images = [t for t in tasks if t.kind == KIND_IMAGE]
    videos = [t for t in tasks if t.kind == KIND_VIDEO]
    workers = opts.workers or cfg.default_workers()
    results: List[Result] = []
    total = len(tasks)
    idx = 0

    progress = getattr(opts, "progress", None)
    live = (not opts.plain and not opts.dry_run and not getattr(opts, "quiet", False)
            and (opts.force_ui or sys.stdout.isatty()))
    if progress:
        progress.start(total, len(images), len(videos),
                       str(opts.src), str(opts.dst or opts.src),
                       getattr(cfg, "encoder", "auto"))
    if live and os.name == "nt" and sys.stdout.isatty() and not opts.force_ui:
        if not enable_vt():
            # 老控制台不支持 VT 光标控制会疯狂闪烁，直接退回逐行输出
            print("[提示] 当前控制台不支持 ANSI 光标控制，已切换为逐行输出")
            live = False
    ui = None
    if not opts.dry_run:
        ui = ConsoleUI(enabled=live, total=total, color=not opts.no_color,
                       ui_rate=opts.ui_rate)
        ui.start()
    opts.ui = ui

    def emit(r: Result) -> None:
        nonlocal idx
        idx += 1
        results.append(r)
        if progress:
            progress.file(r)
        if ui:
            ui.completed(r)
        else:
            print_result(r, idx, total)

    try:
        if images and not STOP.is_set():
            msg = f"▶ 图片并发：{len(images)} 个任务 / {workers} 线程"
            if progress:
                progress.set_phase(KIND_IMAGE, "start")
            ui.note(msg) if ui else print(msg)
            pool = ThreadPoolExecutor(max_workers=workers)
            window = max(1, workers)

            # 滑动窗口：一次只提交 window 个，完成一个补一个。STOP 之后不补新的，
            # 于是根本不存在「已提交但要取消」的 future —— cancel_futures 造出的
            # CANCELLED 状态既不会通知 as_completed 的 waiter、也不被 wait() 认作
            # 完成，两者都会把主线程永久挂住。不制造它，问题就不存在。
            submitted = 0
            pending: Set = set()

            def pump() -> None:
                nonlocal submitted
                while (not STOP.is_set() and submitted < len(images)
                       and len(pending) < window):
                    pending.add(pool.submit(run_task, images[submitted], opts))
                    submitted += 1

            try:
                pump()
                while pending:
                    done, pending = wait(pending, timeout=0.2,
                                         return_when=FIRST_COMPLETED)
                    for fut in done:
                        try:
                            emit(fut.result())
                        except CancelledError:
                            pass
                    if STOP.is_set():
                        announce_stop(KIND_IMAGE, ui)
                    else:
                        pump()
            finally:
                pool.shutdown(wait=False)
                if progress:
                    progress.set_phase(KIND_IMAGE, "done")

        if videos and not STOP.is_set():
            msg = f"▶ 视频串行：{len(videos)} 个任务（不并发，实时进度）"
            if progress:
                progress.set_phase(KIND_VIDEO, "start")
            ui.note(msg) if ui else print(msg)
            for t in videos:
                if STOP.is_set():
                    announce_stop(KIND_VIDEO, ui)
                    break
                emit(run_task(t, opts))
            if progress:
                progress.set_phase(KIND_VIDEO, "done")
    finally:
        if ui:
            ui.finish()
        opts.ui = None
        # 未派发 = 总任务数 - 已产出结果数；「派发了但没执行命令」的那部分
        # 由 print_summary 依据 Result.cancelled / error="未开始" 补计。
        opts.not_started = total - len(results)
    return results


def print_summary(results: Sequence[Result], elapsed: float, dry: bool,
                  not_started: int = 0) -> int:
    stats = {KIND_IMAGE: [0, 0, 0, 0], KIND_VIDEO: [0, 0, 0, 0]}
    copies = [r for r in results if r.task.copy]
    cancelled = [r for r in results if r.cancelled and r.error != "未开始"]
    not_started += sum(1 for r in results
                       if r.cancelled and r.error == "未开始")
    for r in results:
        if r.task.copy or r.cancelled:
            continue                      # 复制 / 中断不参与压缩率统计
        s = stats[r.task.kind]
        if r.ok:
            s[0] += 1
            s[2] += r.task.size
            s[3] += r.new_size
        else:
            s[1] += 1
    print("\n" + "=" * 70)
    if STOP.is_set():
        announce_stop()                   # 兜底：中断可能发生在 execute 之前
        print("⛔ 已中断：以下仅为已完成部分的统计。")
    print(("处理统计（已中断）" if STOP.is_set() else "处理完成统计")
          + ("（演练，未执行）" if dry else ""))
    for kind, label in ((KIND_IMAGE, "📸 图片"), (KIND_VIDEO, "🎬 视频")):
        ok, fail, old, new = stats[kind]
        if ok + fail == 0:
            continue
        print(f"  {label}: 成功 {ok} / 失败 {fail}")
        if ok and not dry:
            saved = old - new
            pct = (1 - new / old) * 100 if old else 0
            print(f"    {human(old)} → {human(new)} ｜ 节省 {human(saved)} ({pct:.1f}%)")
    if copies:
        c_ok = sum(1 for r in copies if r.ok)
        c_fail = sum(1 for r in copies if not r.ok and not r.cancelled)
        print(f"  直接复制不压缩文件: {c_ok} 个{'（演练）' if dry else ''}"
              + (f" / 失败 {c_fail}" if c_fail else ""))
    tot_ok = sum(s[0] for s in stats.values()) + sum(
        1 for r in copies if r.ok)
    tot_fail = sum(s[1] for s in stats.values()) + sum(
        1 for r in copies if not r.ok and not r.cancelled)
    if cancelled:
        print(f"  ⏹ 已中断（不计失败）: {len(cancelled)} 个")
    if not_started:
        print(f"  ○ 未开始（已取消）  : {not_started} 个")
    if STOP.is_set():
        print("  未处理的源文件均未被改动；已完成的产物保持原样。")
    print(f"  合计成功 {tot_ok} / 失败 {tot_fail} ｜ 耗时 {elapsed:.1f}s")
    log = write_err_log(results)
    if log:
        print(f"  失败明细：{log}")
    print("=" * 70)
    return 130 if STOP.is_set() else (1 if tot_fail else 0)


# ---------------------------------------------------------------- 压缩命令

# --- zip：压缩参数预览与临时修改 --------------------------------------------
# 对应原 PowerShell 的 tools-cfg.ps1 / Invoke-ParameterInteraction()：
#   TOOLCHAIN PREVIEW -> 输入 M 修改 -> 逐个变量提问 -> 仅本次运行生效（不写 json）
# 与原版的差别（按需求）：
#   1. 可改变量直接从 tools.json 命令模板里出现的 $XXX$ 派生，不硬编码名单；
#   2. 只列本次扫描结果里真正会执行的「工具 + 编码器模式」——用 qsv 就只问
#      qsv 的 QUALITY，没扫到 .heic 就不会问 nconvert，不列用不到的参数。

TPL_VAR_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)\$")
RESERVED_VARS = {"IN", "OUT"}          # 输入/输出路径由脚本代入，不给人改


@dataclass
class ParamSpec:
    tool: str
    mode: str                 # 图片 "default"；视频 = 当前编码器
    category: str
    formats: List[str]
    rows: list
    keys: List[str]           # 模板里出现的 $XXX$（去重、保序）
    values: Dict[str, str]    # 当前值（默认值 or 已覆盖值）


def collect_param_specs(cfg: Config,
                        tasks: Sequence[Task]) -> List[ParamSpec]:
    """只收集本次扫描结果里真正会被调用的工具链（含失败重试链）。"""
    used: Set[Tuple[str, str]] = set()
    for t in tasks:
        if t.copy:
            continue
        mode = "default" if t.kind == KIND_IMAGE else cfg.encoder
        for c in ensure_cmds(t):
            used.add((c.tool, mode))
    order = {name: i for i, name in enumerate(cfg.tools)}
    specs: List[ParamSpec] = []
    for name, mode in sorted(used,
                             key=lambda x: (order.get(x[0], 999), x[1])):
        tool = cfg.tools.get(name) or {}
        rows, vals = cfg.template_for(name, mode)
        keys: List[str] = []
        for row in rows:
            for item in (row if isinstance(row, (list, tuple)) else [row]):
                for m in TPL_VAR_RE.finditer(str(item)):
                    k = m.group(1).upper()
                    if k not in RESERVED_VARS and k not in keys:
                        keys.append(k)
        specs.append(ParamSpec(
            tool=name, mode=mode, category=tool.get("category", ""),
            formats=[norm_ext(f) for f in tool.get("format", [])],
            rows=rows, keys=keys,
            values={k: vals.get(k, "") for k in keys}))
    return specs


def _aligned(label: str, width: int = 18) -> str:
    """仿原版 Get-AlignedLabel：中文按 2 列算，标签右补空格。"""
    pad = width - display_width(label)
    return "  " + label + " " * max(1, pad) + ": "


def toolchain_preview(specs: Sequence[ParamSpec], title: str,
                      color: bool, final: bool = False) -> None:
    """仿原版 TOOLCHAIN PREVIEW 的对齐版式；final=True 时把变量代入指令展示。"""
    print()
    print(paint(" " + title, "blue", color))
    print(paint(" " + "─" * 19, "gray", color))
    for s in specs:
        icon = "🎬" if s.category == KIND_VIDEO else "📸"
        suffix = "" if s.mode == "default" else f" ({s.mode})"
        print(f" {icon} " + paint(f"[{s.tool}{suffix}]", "amber", color))
        print(paint(_aligned("工具分类"), "gray", color)
              + paint(s.category, "green", color))
        if s.formats:
            print(paint(_aligned("支持格式"), "gray", color)
                  + paint(" ".join(s.formats), "green", color))
        if s.keys:
            print(paint(_aligned("变量配置"), "gray", color)
                  + paint(" | ".join(
                      f"{k}={s.values[k] or '(未设置)'}" for k in s.keys),
                      "green", color))
        if s.rows:
            cmd = " ".join(
                str(x) for row in s.rows
                for x in (row if isinstance(row, (list, tuple)) else [row]))
            if final:
                for k, v in s.values.items():
                    cmd = cmd.replace(f"${k}$", v)
            print(paint(_aligned("执行指令"), "gray", color)
                  + paint(cmd, "blue" if final else "muted", color))
        print()
    print(paint("  " + "─" * 52, "gray", color))


def interactive_params(cfg: Config, tasks: Sequence[Task],
                       opts: argparse.Namespace) -> Config:
    """zip 独有：展示本次真正会用到的参数，输入 M 可临时修改。
    改过则重建 command_map、刷新已扫描任务的命令，并打印最终参数总览。"""
    specs = collect_param_specs(cfg, tasks)
    color = bool(not opts.no_color and sys.stdout.isatty() and enable_vt())
    if not specs:
        print("\n本次没有需要调用外部工具的任务，跳过参数确认。")
        return cfg
    toolchain_preview(specs, "TOOLCHAIN PREVIEW", color)
    ans = ask("\n确认使用以上默认值请按 [回车] 继续，如需修改参数请输入 [M]： ",
              "", opts.yes).strip().lower()
    if ans not in ("m", "modify", "改"):
        return cfg

    overrides: Dict[str, Dict[str, Dict[str, str]]] = {}
    print()
    for s in specs:
        if not s.keys:
            continue
        label = s.tool if s.mode == "default" else f"{s.tool} ({s.mode})"
        print(paint(f"  ── 修改参数: [{label}] ──", "amber", color))
        changed: Dict[str, str] = {}
        for k in s.keys:
            cur = s.values[k]
            changed[k] = ask(
                f"  > {k} (当前: {cur or '(未设置)'}，回车保留)： ",
                cur, opts.yes)
        overrides[s.tool] = {s.mode: changed}
    if not overrides:
        return cfg
    cfg.set_param_overrides(overrides)
    refresh_task_cmds(tasks, cfg)
    opts.cfg = cfg
    toolchain_preview(collect_param_specs(cfg, tasks),
                      "TOOLCHAIN PREVIEW（最终参数 · 仅本次运行生效）",
                      color, final=True)
    return cfg


def auto_countdown(seconds: Optional[int] = None) -> bool:
    """原版 zip.ps1 L472-481：自动模式执行前给 10 秒反悔窗口。
    按任意键立即开始；Ctrl+C 由 SIGINT 处理器置 STOP，这里检测到就取消。"""
    seconds = AUTO_COUNTDOWN_SEC if seconds is None else seconds
    if os.name == "nt":
        import msvcrt

        def key_ready() -> bool:
            try:
                return bool(msvcrt.kbhit())
            except Exception:  # noqa: BLE001
                return False

        def eat_key() -> None:
            try:
                msvcrt.getch()
            except Exception:  # noqa: BLE001
                pass
    else:
        import select

        def key_ready() -> bool:
            try:
                return bool(select.select([sys.stdin], [], [], 0)[0])
            except Exception:  # noqa: BLE001
                return False

        def eat_key() -> None:
            try:
                sys.stdin.read(1)
            except Exception:  # noqa: BLE001
                pass

    tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    print(paint("\n[等待] 自动化倒计时：按任意键立即开始，Ctrl+C 退出",
                "amber", tty and enable_vt()))
    end = time.monotonic() + max(0, seconds)
    last = -1
    pad = " " * 12
    while True:
        if STOP.is_set():
            print("\n⛔ 倒计时阶段已中断，没有开始处理任何文件。")
            return False
        if tty and key_ready():
            eat_key()
            print(f"\r>>> 已按键，立即开始...{pad}")
            return True
        remain = max(0, int(round(end - time.monotonic())))
        if remain != last:
            line = f">>> 任务将在 {remain} 秒后开始...{pad}"
            if tty:
                print("\r" + line, end="", flush=True)
            else:
                print(line.rstrip())
            last = remain
        if remain <= 0:
            print(f"\r>>> 正在启动任务...{pad}")
            return True
        time.sleep(0.05)


def cmd_compress(opts: argparse.Namespace, cfg: Config) -> int:
    src: Path = opts.src.resolve()
    dst: Optional[Path] = opts.dst.resolve() if opts.dst else None
    if not src.is_dir():
        print(f"[错误] 源目录不存在：{src}", file=sys.stderr)
        return 2
    if dst and dst == src:
        print("[错误] src 和 dst 不能是同一个目录", file=sys.stderr)
        return 2

    enc = cfg.encoder
    if opts.command == "qsv":
        enc = "qsv"
    elif opts.encoder != "auto":
        enc = opts.encoder
    if enc != cfg.encoder:
        cfg = Config(cfg.path, cfg.bin_dirs, enc)
    opts.cfg = cfg            # run_task 里 ffprobe 取视频时长要用

    mode = "all"
    include_dirs: Set[str] = {
        x.strip().casefold() for x in opts.include_dirs.split(",") if x.strip()}
    ext_filter: Set[str] = set(opts.ext_filter or set())
    show_details = opts.show_details
    overwrite = opts.overwrite

    if opts.command == "img":
        mode = KIND_IMAGE
    elif opts.command in ("video", "qsv"):
        mode = KIND_VIDEO

    if opts.command == "zip":
        print("\n--- zip 交互模式 ---")
        t = ask("请选择处理类型 [0=仅图片 / 1=仅视频 / 2=所有]（默认 2）： ", "2", opts.yes)
        mode = {"0": KIND_IMAGE, "1": KIND_VIDEO}.get(t, "all")
        detected = cfg.encoder
        print("可用编码器：" + "  ".join(ENCODERS) + f"（自动检测：{detected}）")
        e = ask(f"请输入编码模式（回车用 {detected}）： ", detected, opts.yes).strip().lower()
        if e in ENCODERS and e != cfg.encoder:
            cfg = Config(cfg.path, cfg.bin_dirs, e)
        inc = ask("只扫描指定一级子目录？（逗号分隔，留空=全部/沿用 --include-dirs）： ",
                  "", opts.yes)
        if inc.strip():
            include_dirs = {x.strip().casefold() for x in inc.split(",") if x.strip()}
        se = ask("跳过已存在且非空的产物？[Y/n]（默认 Y）： ", "y", opts.yes).strip().lower()
        overwrite = se in ("n", "no", "否")
        sd = ask("输出详细执行命令？[y/N]（默认 N）： ", "n", opts.yes).strip().lower()
        show_details = show_details or sd in ("y", "yes", "是")
        # 交互里改过的值要写回 opts，run_task / 命令预览都从这里读
        opts.show_details = show_details
        opts.overwrite = overwrite
        opts.cfg = cfg                # 编码器可能被重新构造成新的 Config
    elif opts.command == "filter" and not ext_filter:
        ext_filter = parse_ext_filter(ask(
            "请输入要处理的文件后缀（如 .jpg,.mov，留空=不过滤）： ", "", opts.yes))

    # 不再自动从源目录找 selected_list.txt；列表只来自显式 --list-file（.albumdata 的 photo_list）
    list_path = opts.list_file
    selected = load_selected_list(list_path)
    rel_map = load_rel_map(list_path)
    list_mode, selected = choose_list_mode(list_path, selected, opts)
    if list_mode == "all":
        selected = None
        rel_map = {}

    print("\n" + "-" * 70)
    print(f"命令        : {opts.command}")
    print(f"源目录      : {src}")
    print(f"产物目录    : {dst or src}（{('写到 dst，src 不动' if dst else '同目录，源文件保留')}）")
    print(f"不压缩文件  : 产物 .avif/.venc.mp4 与 SkipExt 跳过源片 "
          f"{'-> 原样复制到 dst' if dst else '-> 同目录直接跳过（不产出文件）'}")
    print(f"跳过源标记  : {' '.join(sorted(cfg.skip_markers))}（视频容器内任意，不参与压缩）")
    print(f"处理类型    : {mode}")
    print(f"编码器      : {cfg.encoder}")
    print(f"文件范围    : {'按列表' if selected is not None else '全量扫描'}"
          + (f"（{len(selected)} 条{('，其中 ' + str(len(rel_map)) + ' 条按 album_rel 输出') if rel_map else ''}）"
             if selected is not None else ""))
    print(f"图片后缀    : {' '.join(sorted(cfg.image_exts))}")
    print(f"视频后缀    : {' '.join(sorted(cfg.video_exts))}")
    print(f"输出后缀    : 图片 {cfg.image_ext} ／ 视频 {cfg.video_ext}")
    print(f"并发        : 图片 {opts.workers or cfg.default_workers()} 线程 ／ 视频串行")
    print(f"跳过已存在  : {'否（覆盖）' if overwrite else '是'}")
    print(f"演练        : {'是（--dry-run）' if opts.dry_run else '否'}")
    missing = cfg.missing_tools()
    if missing:
        print(f"[警告] 以下工具没找到（对应格式会被跳过）：{', '.join(missing)}")
        print(f"        可用 --bin 指定目录，例如 --bin \"{DEFAULT_BIN}\"")
    print("-" * 70)

    vsfx = video_product_suffixes(
        cfg.video_ext, getattr(opts, "video_tag", None) or ())
    spinner = ScanSpinner(enabled=not opts.plain and not opts.dry_run)
    sc = scan_tasks(src, dst, cfg, mode, include_dirs, ext_filter,
                    selected, overwrite, opts.limit, vsfx, spinner.tick, rel_map)
    spinner.done(sc.total_files)
    if STOP.is_set():
        announce_stop()
        print("\n⛔ 扫描阶段已中断，没有开始处理任何文件。")
        return 130
    real = [t for t in sc.tasks if not t.copy]
    print(f"扫描文件 {sc.total_files} 个 ｜ 待压缩 图片 "
          f"{sum(1 for t in real if t.kind == KIND_IMAGE)} / 视频 "
          f"{sum(1 for t in real if t.kind == KIND_VIDEO)}"
          f" ｜ 直接复制 {sc.copy_count}")
    print(f"已跳过：产物(同目录) {sc.skipped_transcoded} ／ 跳过源片(同目录) "
          f"{sc.skipped_marked} ／ 产物已存在 {sc.skipped_existing} ／ 类型不符 {sc.skipped_kind}")
    if sc.missing_list:
        print(f"[警告] 清单里有 {len(sc.missing_list)} 条在源目录找不到，已忽略：")
        for x in sc.missing_list[:10]:
            print(f"    - {x}")
        if len(sc.missing_list) > 10:
            print(f"    …… 其余 {len(sc.missing_list) - 10} 条")
    if not sc.tasks:
        print("\n没有需要处理的文件。")
        return 0

    # 参数确认放在扫描之后：只有真正要调用的工具（及当前编码器模式）才会被问到。
    # --yes 是脚本化入口，整段跳过；改动只影响本次运行，不写回 tools.json。
    if opts.command == "zip" and not opts.yes:
        cfg = interactive_params(cfg, sc.tasks, opts)
        opts.cfg = cfg

    if opts.show_details or opts.dry_run:
        emit_detail_note("前 5 条任务的执行命令预览：", opts)
        for t in sc.tasks[:5]:
            if t.copy:
                emit_detail_note(f"[复制] {t.rel} -> {t.dst}", opts)
                continue
            emit_detail_note(f"[{t.kind}] {t.rel} -> {t.dst}", opts)
            for c in ensure_cmds(t):
                emit_detail_note(f"  [{c.tool}] {display_cmd(c.argv)}", opts)

    if opts.command == "zip":
        if not opts.dry_run and not confirm(
                f"\n确认处理这 {len(sc.tasks)} 个文件？", opts.yes):
            print("已取消，没有改动任何文件。")
            return 0
    elif (not opts.dry_run and not opts.yes
          and opts.command in AUTO_COMMANDS):
        # 原版自动化模式的 10 秒反悔窗口；演练 / 脚本化不等。
        if not auto_countdown(AUTO_COUNTDOWN_SEC):
            return 130

    t0 = time.time()
    # zip 交互里改过的两个值要回传给执行器
    opts.show_details = show_details
    copy_tasks = [t for t in sc.tasks if t.copy]
    todo = [t for t in sc.tasks if not t.copy]
    copy_results = perform_copies(copy_tasks, opts)
    if todo and not STOP.is_set():
        results = execute(todo, cfg, opts)   # execute 自己会统计未开始数
    else:
        results = []
        if todo and STOP.is_set():
            opts.not_started = getattr(opts, "not_started", 0) + len(todo)
    not_started = (getattr(opts, "not_started", 0)
                   + getattr(opts, "copy_not_started", 0))
    return print_summary(copy_results + results, time.time() - t0,
                         opts.dry_run, not_started)


# ---------------------------------------------------------------- comp

def safe_transform(expr: str, x: float) -> float:
    if not expr or not expr.strip():
        return x
    e = expr.strip()
    if not re.fullmatch(r"[xX0-9\.\+\-\*\/\(\)\s]+", e):
        return x
    try:
        return float(eval(re.sub(r"\bx\b", repr(float(x)), e),
                          {"__builtins__": {}}, {}))
    except Exception:
        return x


@dataclass
class CompResult:
    src: Path
    dst: Path
    kind: str
    checker: Checker
    src_size: int
    dst_size: int
    value: float
    grade: str
    success: bool
    output: str = ""


def measure(src: Path, dst: Path, kind: str, chk: Checker,
            cfg: Config, ffprobe: Optional[str]) -> CompResult:
    r = CompResult(src=src, dst=dst, kind=kind, checker=chk,
                   src_size=src.stat().st_size, dst_size=dst.stat().st_size,
                   value=0.0, grade="F", success=False)
    start, duration, subsample = "0", "10", "1"
    if kind == KIND_VIDEO and ffprobe:
        try:
            rc, out, _ = spawn([ffprobe, "-v", "error", "-show_entries",
                                "format=duration", "-of",
                                "default=noprint_wrappers=1:nokey=1", str(src)])
            real = float((out or "").strip())
            if real > 10:
                start, subsample = "5", "6"
            else:
                duration = f"{real:.3f}"
        except Exception:
            pass
    exe = cfg.resolve_exe(chk.tool)
    if not exe:
        r.output = f"找不到检测工具 {chk.tool}"
        return r
    argv = [exe]
    for a in chk.argv:
        a = (a.replace("$SRC$", str(src)).replace("$DST$", str(dst))
              .replace("$START_TIME$", start).replace("$DURATION$", duration)
              .replace("$SUBSAMPLE$", subsample))
        argv.append(a)
    try:
        # 视频对比同样跑 ffmpeg，也允许被 Ctrl+C 立即终止；图片/ffprobe 不打断
        rc, out, err = spawn(argv, interruptible=(kind == KIND_VIDEO))
        if STOP.is_set():
            r.output = "已中断"
            return r
        text = tail(out + err, 20)
        r.output = text
        m = re.search(chk.regex, text)
        if m:
            raw = float(m.group(1))
            val = safe_transform(chk.transform, raw)
            r.value = round(val, 4)
            r.success = True
            for g in chk.grading:
                if float(g["min"]) <= raw < float(g["max"]):
                    r.grade = g.get("grade", "?")
                    break
    except Exception as e:  # noqa: BLE001
        r.output = str(e)
    return r


def cmd_comp(opts: argparse.Namespace, cfg: Config) -> int:
    src: Path = opts.src.resolve()
    if not src.is_dir():
        print(f"[错误] 目录不存在：{src}", file=sys.stderr)
        return 2
    if not cfg.checkers:
        print("[错误] tools.json 里没有 checker 配置", file=sys.stderr)
        return 2
    ffprobe = cfg.resolve_exe("ffprobe")
    ext_filter = set(opts.ext_filter or set())
    tasks: List[Tuple[Path, Path, str, Checker]] = []
    # 与 clean / scan_tasks 同一套规则：产物只有 .avif / VideoOutputExt；
    # SkipExt 跳过源片没有对应产物，不参与画质对比，也不被当成未压缩源。
    video_prod_suffixes = tuple(sorted(
        set(video_product_suffixes(cfg.video_ext,
                                    getattr(opts, "video_tag", None) or ())),
        key=len, reverse=True))

    for p in walk_files(src):
        name = p.name.lower()
        if (name.endswith(cfg.image_ext)
                or any(name.endswith(s) for s in video_prod_suffixes)
                or is_skip_video(p.name, cfg.skip_markers,
                                 SKIP_VIDEO_CONTAINERS)):
            continue
        ext = p.suffix.lower()
        if ext_filter and ext not in ext_filter:
            continue
        chk = cfg.checker_for(ext)
        if not chk:
            continue
        if chk.category == "image_quality":
            kind, suffixes = KIND_IMAGE, (cfg.image_ext,)
        elif chk.category == "video_quality":
            kind, suffixes = KIND_VIDEO, video_prod_suffixes
        else:
            continue
        dst = next((q for q in (p.with_name(p.stem + s) for s in suffixes)
                    if q.is_file()), None)
        if dst is not None:
            tasks.append((p, dst, kind, chk))
    if opts.limit:
        tasks = tasks[:opts.limit]
    if not tasks:
        print("没有找到「源文件 + 同目录压缩产物」的配对，无法对比。")
        return 0

    print(f"画质对比：{len(tasks)} 组（图片并发 / 视频串行）")
    print(f"checker  : {', '.join(c.name + '(' + c.metric + ')' for c in cfg.checkers)}")
    workers = opts.workers or cfg.default_workers()
    results: List[CompResult] = []
    imgs = [t for t in tasks if t[2] == KIND_IMAGE]
    vids = [t for t in tasks if t[2] == KIND_VIDEO]

    def show(r: CompResult, idx: int, total: int) -> None:
        icon = "🖼️" if r.kind == KIND_IMAGE else "🎬"
        ratio = (1 - r.dst_size / r.src_size) * 100 if r.src_size else 0
        if r.success:
            print(f" {icon} [{idx}/{total}] {human(r.src_size):>9} → "
                  f"{human(r.dst_size):>9} [{ratio:6.1f}%] | "
                  f"{r.checker.metric}={r.value:8.4f} [{r.grade}] | {r.src}")
        else:
            print(f" {icon} [{idx}/{total}] ✖ 检测失败 {r.src}  {tail(r.output, 2)}")

    idx = 0
    if imgs and not STOP.is_set():
        pool = ThreadPoolExecutor(max_workers=workers)
        window = max(1, workers)
        submitted = 0
        pending: Set = set()

        def pump() -> None:
            nonlocal submitted
            while (not STOP.is_set() and submitted < len(imgs)
                   and len(pending) < window):
                s, d, k, c = imgs[submitted]
                submitted += 1
                pending.add(pool.submit(measure, s, d, k, c, cfg, ffprobe))

        try:
            pump()
            while pending:
                done, pending = wait(pending, timeout=0.2,
                                     return_when=FIRST_COMPLETED)
                for fut in done:
                    try:
                        r = fut.result()
                    except CancelledError:
                        continue
                    idx += 1
                    show(r, idx, len(tasks))
                    results.append(r)
                if STOP.is_set():
                    announce_stop(KIND_IMAGE)
                else:
                    pump()
        finally:
            pool.shutdown(wait=False)
    for s, d, k, c in vids:
        if STOP.is_set():
            announce_stop(KIND_VIDEO)
            break
        r = measure(s, d, k, c, cfg, ffprobe)
        idx += 1
        show(r, idx, len(tasks))
        results.append(r)

    if STOP.is_set():
        announce_stop()
        print("\n⛔ 画质对比已中断，已完成的结果如上；未开始的组未运行。")
        return 130

    for kind, label in ((KIND_IMAGE, "图片"), (KIND_VIDEO, "视频")):
        group = [r for r in results if r.kind == kind and r.success]
        if not group:
            continue
        print(f"\n=== TOP10 {label}（数值升序，SSIM 已转成 1-x 差异值，越小越好）===")
        for r in sorted(group, key=lambda x: x.value)[:10]:
            ratio = (1 - r.dst_size / r.src_size) * 100 if r.src_size else 0
            print(f"  {r.value:9.4f}  {ratio:6.1f}%  "
                  f"{human(r.src_size):>9} → {human(r.dst_size):<9}  {r.src}")
    return 0


# ---------------------------------------------------------------- clean

@dataclass
class CleanPair:
    src: Path
    rel: str
    dst: Path
    kind: str
    src_size: int
    dst_size: int


def cmd_clean(opts: argparse.Namespace, cfg: Config) -> int:
    src: Path = opts.src.resolve()
    backup: Optional[Path] = opts.dst.resolve() if opts.dst else None
    if not src.is_dir():
        print(f"[错误] 目录不存在：{src}", file=sys.stderr)
        return 2
    if backup and not backup.is_dir():
        print(f"[错误] 备份目录不存在：{backup}（请先创建）", file=sys.stderr)
        return 2
    ext_filter = set(opts.ext_filter or set())

    # 压缩产物后缀只有 VideoOutputExt（外加显式 --video-tag 追加的老库中缀）。
    # SkipExt 是源片标记，绝不能被当成产物来配对删除原片。
    video_prod_suffixes = tuple(sorted(
        set(video_product_suffixes(cfg.video_ext,
                                    getattr(opts, "video_tag", None) or ())),
        key=len, reverse=True))
    skip_bases: Set[Tuple[str, str, str]] = set()
    skip_sources = 0

    # 同目录 + 同主体 + 同类别 分组（不跨目录、不跨类）
    groups: Dict[Tuple[str, str, str], dict] = {}
    for p in walk_files(src):
        if STOP.is_set():
            announce_stop()
            print("⛔ 扫描阶段已中断，没有删除或移动任何文件。")
            return 130
        if p.stat().st_size <= 10:
            continue
        name = p.name.lower()
        ext = p.suffix.lower()
        key_dir = str(p.parent.resolve()).casefold()
        vsuf = next((s for s in video_prod_suffixes
                     if s and name.endswith(s)), None)
        # 产物优先：x.skip.venc.mp4 是压缩产物；只有非产物才判断跳过源片
        if not vsuf and is_skip_video(p.name, cfg.skip_markers,
                                      SKIP_VIDEO_CONTAINERS):
            # 历史压缩件 / 明确不压的源片：不参与配对，也永不进删除清单。
            # 只登记主体名，用于保护同主体的 xxx.mp4。
            skip_sources += 1
            skip_bases.add((key_dir, KIND_VIDEO,
                            skip_base(p.name, cfg.skip_markers).casefold()))
            continue
        if vsuf:
            stem = p.name[: -len(vsuf)]
            key, converted, kind = (key_dir, KIND_VIDEO, stem.casefold()), True, KIND_VIDEO
        elif name.endswith(cfg.image_ext):
            stem = p.name[: -len(cfg.image_ext)]
            key, converted, kind = (key_dir, KIND_IMAGE, stem.casefold()), True, KIND_IMAGE
        elif ext in cfg.image_exts:
            key, converted, kind = (key_dir, KIND_IMAGE, p.stem.casefold()), False, KIND_IMAGE
        elif ext in cfg.video_exts:
            key, converted, kind = (key_dir, KIND_VIDEO, p.stem.casefold()), False, KIND_VIDEO
        else:
            continue
        g = groups.setdefault(key, {"orig": [], "conv": None,
                                    "conv_conflict": False})
        if converted:
            # 同一主体存在多个压缩产物（如 --video-tag 追加了老库中缀）时
            # 无法判断哪份有效：标记冲突，源文件一律保留，不进删除清单。
            if g["conv"] is not None:
                g["conv_conflict"] = True
            else:
                g["conv"] = p
        else:
            g["orig"].append(p)

    # 后缀过滤只作用于源文件（跟原 clean.ps1 一致），压缩产物不受影响
    pairs: List[CleanPair] = []
    ambiguous = 0
    conv_conflicts = 0
    protected_skip = 0
    unconverted: List[Path] = []
    done_only = 0
    for (d, kind, stem), g in groups.items():
        if g["conv"] and not g["orig"]:
            done_only += 1
            continue
        if not g["orig"]:
            continue
        if (d, kind, stem) in skip_bases:
            # 同主体存在 SkipExt 兄弟：无法断定哪份才是母版，源片一律保留
            protected_skip += 1
            continue
        if g["conv_conflict"]:
            ambiguous += 1
            conv_conflicts += 1
            continue
        if ext_filter and g["orig"][0].suffix.lower() not in ext_filter:
            continue
        if len(g["orig"]) > 1:
            ambiguous += 1
            continue
        if g["conv"]:
            o, c = g["orig"][0], g["conv"]
            pairs.append(CleanPair(src=o, rel=str(o.relative_to(src)), dst=c,
                                  kind=kind, src_size=o.stat().st_size,
                                  dst_size=c.stat().st_size))
        else:
            unconverted.append(g["orig"][0])

    # 杜比视界源片保护：产物重编码后已丢 DV 动态元数据，原片必须留着做
    # 画质对比，未经明确允许绝不进清理清单。zip / qsv 等压缩命令本身从不
    # 删源，所以这道闸只放在 clean 就够了。
    dovi_kept: List[CleanPair] = []
    if (cfg.video_policy.protect_dovi_source
            and not getattr(opts, "allow_dovi_clean", False)):
        rest: List[CleanPair] = []
        for x in pairs:
            if x.kind == KIND_VIDEO and is_dovi_source(x.src, cfg):
                dovi_kept.append(x)
            else:
                rest.append(x)
        pairs = rest

    print("-" * 70)
    print("clean：只清理「源文件和压缩产物在同一目录」且一一对应的源文件")
    print(f"  src   : {src}")
    print(f"  模式  : {'移动到备份目录 ' + str(backup) if backup else ('删除 → 回收站' if opts.recycle else '删除 → 永久删除')}")
    for kind, label in ((KIND_IMAGE, "📸 图片"), (KIND_VIDEO, "🎬 视频")):
        ps = [x for x in pairs if x.kind == kind]
        if not ps:
            print(f"  {label}: 无可清理文件")
            continue
        old = sum(x.src_size for x in ps)
        new = sum(x.dst_size for x in ps)
        pct = (1 - new / old) * 100 if old else 0
        print(f"  {label}: 已压缩 {len(ps)} 个 ｜ {human(old)} → {human(new)} "
              f"｜ 节省 {human(old - new)} ({pct:.1f}%)")
    print(f"  未转换源文件: {len(unconverted)} 个 ｜ 同名冲突跳过: {ambiguous} 组 "
          f"（其中多个压缩产物冲突、源保留 {conv_conflicts} 组）"
          f"｜ 只剩压缩版: {done_only} 组")
    print(f"  🛡 SkipExt 跳过源片 {skip_sources} 个（不参与配对、永不删除）"
          f"｜ 同主体受保护源片 {protected_skip} 组")
    if not backup and not opts.recycle:
        print("  ⚠ 当前默认是【永久删除】；建议加 --recycle 走回收站，留一条退路。")
    if dovi_kept:
        print(f"  🛡 杜比视界保护：{len(dovi_kept)} 个源片【不参与清理】"
              "（产物已丢 DV 动态元数据，原片必须留着对比）")
        for x in dovi_kept[:10]:
            print(f"      🎬 {x.rel}")
        if len(dovi_kept) > 10:
            print(f"      …… 其余 {len(dovi_kept) - 10} 个")
        print("      验片满意后：clean 加 --allow-dovi-clean，"
              "或把 tools.json 的 VideoPolicy.ProtectDoviSource 设为 false")
    if pairs:
        print("\n待清理文件（前 10 个）：")
        for x in pairs[:10]:
            print(f"  {'🖼️' if x.kind == KIND_IMAGE else '🎬'} {x.rel}")
        if len(pairs) > 10:
            print(f"  …… 其余 {len(pairs) - 10} 个")
    print("-" * 70)
    if not pairs:
        print("\n没有发现可清理的文件。")
        return 0

    if opts.dry_run:
        print("\n--dry-run：只列清单，未删除任何文件。")
        return 0
    verb = f"移动到 {backup}" if backup else ("移入回收站" if opts.recycle else "永久删除")
    print(f"\n⚠️  即将{verb} {len(pairs)} 个源文件；"
          + ("" if backup else "这些原始文件删除后不可恢复，请确认压缩效果已满意。"))
    if not confirm("确认清理？", opts.yes):
        print("已取消，没有改动任何文件。")
        return 0

    ok = fail = 0
    for i, x in enumerate(pairs):
        # clean 是删除/移动：只在两个文件之间停，绝不打断单次 move
        if STOP.is_set():
            announce_stop()
            print(f"\n⛔ 已中断：已处理 {ok + fail} 个，"
                  f"剩余 {len(pairs) - i} 个保持原样（未删除、未移动）。")
            break
        try:
            if backup:
                dest = backup / x.rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(x.src), str(dest))
            else:
                recycle_or_delete(x.src, opts.recycle)
            ok += 1
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"  ✖ 失败 {x.rel}: {e}")
    processed = ok + fail
    print(f"\n{'中断' if STOP.is_set() else '完成'}：成功 {ok} / 失败 {fail}"
          f" ｜ 已处理部分释放 {human(sum(x.src_size for x in pairs[:processed]))}")
    return 130 if STOP.is_set() else (1 if fail else 0)


# ---------------------------------------------------------------- CLI

# ---------------------------------------------------------------- genlist

def gen_norm_exts(items, default) -> Tuple[str, ...]:
    src = items if items else default
    return tuple(dict.fromkeys(
        (e.lower() if e.startswith(".") else "." + e.lower()) for e in src))


def gen_classify(name: str, image_out: str, video_full: Sequence[str],
                 photo_exts: Sequence[str], video_exts: Sequence[str]
                 ) -> Tuple[Optional[str], str, bool]:
    """返回 (kind, 主体, 是否压缩产物)；非媒体文件返回 (None, '', False)。"""
    low = name.lower()
    for suf in sorted(video_full, key=len, reverse=True):
        if suf and low.endswith(suf):
            return KIND_VIDEO, name[:-len(suf)], True
    if image_out and low.endswith(image_out):
        return KIND_IMAGE, name[:-len(image_out)], True
    ext = Path(name).suffix.lower()
    if ext in video_exts:
        return KIND_VIDEO, Path(name).stem, False
    if ext in photo_exts:
        return KIND_IMAGE, Path(name).stem, False
    return None, "", False


def gen_index_source(root: Path, image_out: str, video_full: Sequence[str],
                     photo_exts: Sequence[str], video_exts: Sequence[str],
                     comp_photo_exts: Sequence[str],
                     skip_dir: Optional[Path],
                     skip_markers: Sequence[str]) -> dict:
    """src 端索引：未压缩 photo/video、已压缩 cphoto/cvideo、精确同名 exact、
    以及 SkipExt 历史压缩件的主体兜底 legacy。

    SkipExt 跳过源片是「源文件」，所以既按完整文件名进 exact，也按完整 stem
    进普通 video 池；只额外登记一份按剥掉标记后的主体名，供精选里仍是
    x.venc.mp4、而 src 的 x.mp4 已不存在时兜底。绝不拿它去删除任何源片。
    """
    idx: Dict[str, dict] = {"photo": {}, "video": {}, "cphoto": {},
                            "cvideo": {}, "exact": {}, "legacy": {}}
    vsorted = sorted(video_full, key=len, reverse=True)
    for p in walk_files(root, skip_dir):
        if STOP.is_set():
            # 只读索引阶段中断：没写过任何文件，直接交给 main() 收尾
            raise Aborted()
        low = p.name.lower()
        if low in GEN_SKIP_FILES or low.endswith(".tmp") or low.startswith("conflict_"):
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size <= 0:                       # 0 字节视为转码失败残留
            continue
        rd = os.path.relpath(p.parent, root).lower()
        comp = next((e for e in comp_photo_exts if low.endswith(e)), None)
        vid = next((s for s in vsorted if s and low.endswith(s)), None)
        legacy_key = None
        if (not comp and not vid
                and is_skip_video(p.name, skip_markers, SKIP_VIDEO_CONTAINERS)):
            legacy_key = (rd, skip_base(p.name, skip_markers).lower())
        if comp:
            stem = p.name[:-len(comp)]
            idx["cphoto"].setdefault((rd, stem.lower()), []).append((p, size))
        elif vid:
            stem = p.name[:-len(vid)]
            idx["cvideo"].setdefault((rd, stem.lower()), []).append((p, size))
        else:
            ext = p.suffix.lower()
            if ext in video_exts:
                pool, stem = "video", p.stem
            elif ext in photo_exts:
                pool, stem = "photo", p.stem
            else:
                continue
            idx[pool].setdefault((rd, stem.lower()), []).append((p, size))
        idx["exact"].setdefault((rd, low), []).append((p, size))
        if legacy_key:
            idx["legacy"].setdefault(legacy_key, []).append((p, size))
    return idx


def gen_pick(cands, pick_mode: str):
    """返回 (chosen, status, note, ambiguous_candidates)。"""
    if not cands:
        return None, "", "", []
    if len(cands) > 1 and pick_mode == "error":
        return None, "AMBIGUOUS", "多个候选，未选择", list(cands)
    if pick_mode == "first":
        ordered = sorted(cands, key=lambda x: str(x[0]).lower())
        how = "名称排序"
    else:
        ordered = sorted(cands, key=lambda x: (-x[1], str(x[0]).lower()))
        how = "体积最大"
    note = ""
    if len(ordered) > 1:
        note = f"多个候选，按{how}取：{ordered[0][0].name}；其余 " + ", ".join(
            c[0].name for c in ordered[1:])
    return ordered[0], ("PICKED" if len(ordered) > 1 else "OK"), note, []


def cmd_genlist(opts: argparse.Namespace) -> int:
    if opts.src is None or opts.dst is None:
        print("[错误] genlist 需要两个目录：genlist <src原图目录> <dst精选目录>",
              file=sys.stderr)
        return 2
    src: Path = opts.src.resolve()
    curated: Path = opts.dst.resolve()
    if not src.is_dir():
        print(f"[错误] 原图目录不存在：{src}", file=sys.stderr)
        return 2
    if not curated.is_dir():
        print(f"[错误] 精选目录不存在：{curated}", file=sys.stderr)
        return 2
    if src == curated:
        print("[错误] 两个目录不能相同", file=sys.stderr)
        return 2

    # 命名规则：有 tools.json 就读它的字段，没有就用内置默认；不需要任何 exe / 显卡
    image_out, video_out, skip_exts = soft_naming(opts.config)
    skip_markers = norm_skip_markers(skip_exts)
    _, container = split_video_ext(video_out)
    if getattr(opts, "video_tag", None):
        tags = ["." + t.strip().lower().lstrip(".")
                for t in opts.video_tag if t.strip()]
    else:
        marker, _ = split_video_ext(video_out)
        tags = [marker] if marker else []
    tags += ["." + t.strip().lower().lstrip(".")
             for t in (opts.strip_marker or ()) if t.strip()]
    # 压缩产物中缀只来自 VideoOutputExt / --video-tag；SkipExt 是源片标记
    video_full = tuple(dict.fromkeys(t + container for t in tags if t))

    comp_photo_exts = gen_norm_exts(opts.compressed_photo_ext, (image_out,))
    photo_exts = tuple(e for e in GEN_PHOTO_EXTS if e not in comp_photo_exts)
    video_exts = GEN_VIDEO_EXTS
    for e in gen_norm_exts(opts.photo_ext, ()):
        if e not in photo_exts and e not in video_exts:
            photo_exts += (e,)
    for e in gen_norm_exts(opts.video_ext, ()):
        if e not in video_exts:
            video_exts += (e,)

    list_path = (opts.list_file.resolve() if opts.list_file
                 else src / DEFAULT_LIST_NAME)
    csv_path = Path(opts.csv_name)
    if not csv_path.is_absolute():
        csv_path = src / csv_path

    print("=" * 70)
    print("genlist —— 由精选目录反查原图，生成可随身携带的清单")
    print(f"原图目录  : {src}")
    print(f"精选目录  : {curated}")
    print(f"压缩产物  : 图片 {' '.join(comp_photo_exts)} ／ 视频 {' '.join(video_full)}")
    print(f"跳过源标记: {' '.join(skip_markers)}（按完整文件名精确回查，不剥离标记）")
    print(f"匹配方式  : 同相对目录 + 同主体，图片↔图片、视频↔视频，不跨目录兜底")
    print(f"兜底      : {'开启（src 只剩压缩产物也算找到）' if not opts.no_compressed_source else '关闭'}")
    print(f"清单输出  : {list_path}")
    print(f"明细输出  : {csv_path}")
    print("=" * 70)

    try:
        nested = curated.is_relative_to(src)
    except AttributeError:
        nested = str(curated).lower().startswith(str(src).lower())
    skip_dir = curated if nested else None
    if nested:
        print("注意：精选目录位于原图目录内，索引原图时已跳过该子树")

    idx = gen_index_source(src, image_out, video_full, photo_exts,
                           video_exts, comp_photo_exts, skip_dir, skip_markers)
    print(f"原图索引  : 图片 {sum(len(v) for v in idx['photo'].values())} / "
          f"视频 {sum(len(v) for v in idx['video'].values())} 个未压缩原件；"
          f"图片 {sum(len(v) for v in idx['cphoto'].values())} / "
          f"视频 {sum(len(v) for v in idx['cvideo'].values())} 个已压缩产物；"
          f"SkipExt 历史压缩件 {sum(len(v) for v in idx['legacy'].values())} 个")

    stat = {
        KIND_IMAGE: dict(total=0, ok=0, picked=0, compressed=0,
                         ambiguous=0, missing=0),
        KIND_VIDEO: dict(total=0, ok=0, picked=0, compressed=0,
                         ambiguous=0, missing=0),
    }
    rows: List[dict] = []
    listed: List[str] = []
    by_kind: Dict[str, List[str]] = {KIND_IMAGE: [], KIND_VIDEO: []}
    seen: Set[str] = set()
    ignored = 0
    samples: Dict[str, List[str]] = {"missing": [], "compressed": [],
                                     "ambiguous": []}

    aborted = False
    for p in walk_files(curated):
        if STOP.is_set():
            announce_stop()
            aborted = True
            break
        low = p.name.lower()
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        if (low in GEN_SKIP_FILES or low.endswith(".tmp")
                or low.startswith("conflict_") or sz <= 0):
            ignored += 1
            continue
        kind, stem, is_prod = gen_classify(
            p.name, image_out, video_full, photo_exts, video_exts)
        if kind is None:                    # aaa.txt / aaa.exe 等非媒体，不参与配对
            ignored += 1
            continue
        s = stat[kind]
        s["total"] += 1
        curated_rel = relstr(p, curated)
        rd = os.path.relpath(p.parent, curated).lower()
        key = (rd, stem.lower())
        pool = "photo" if kind == KIND_IMAGE else "video"
        cpool = "cphoto" if kind == KIND_IMAGE else "cvideo"

        decision = None
        # 1) 精选里留的是未压缩文件（如手工放进去的 a.jpg）-> 先精确同名
        if not is_prod:
            decision = gen_pick(idx["exact"].get((rd, low), []), opts.pick)
            if decision[0] and compressed_kind(
                    decision[0][0].name, image_out, video_full):
                decision = (decision[0], "COMPRESSED_SOURCE",
                            "src 同名原件本身已是压缩版；重建时直接复制", [])
        # 2) 未压缩原件优先
        if decision is None or (not decision[0] and not decision[3]):
            decision = gen_pick(idx[pool].get(key, []), opts.pick)
        # 3) 兜底：同目录只剩同名压缩产物，或只剩 SkipExt 历史压缩件
        if (not decision[0] and not decision[3]
                and not opts.no_compressed_source):
            d = gen_pick(idx[cpool].get(key, []), opts.pick)
            if not d[0]:
                d = gen_pick(idx["legacy"].get(key, []), opts.pick)
            if d[0]:
                decision = (d[0], "COMPRESSED_SOURCE",
                            "同目录找不到未压缩原件，只有压缩版/历史压缩件；"
                            "重建时直接复制", [])
            else:
                decision = d

        chosen, status, note, amb = decision
        if amb:
            s["ambiguous"] += 1
            names = ", ".join(relstr(c[0], src) for c in amb)
            rows.append(dict(curated_rel=curated_rel, source_rel="",
                             kind=kind, size_source="", status="AMBIGUOUS",
                             note=f"多个候选，未选择：{names}"))
            if len(samples["ambiguous"]) < 15:
                samples["ambiguous"].append(f"[{kind}] {curated_rel} -> {names}")
            continue
        if not chosen:
            s["missing"] += 1
            rows.append(dict(curated_rel=curated_rel, source_rel="",
                             kind=kind, size_source="", status="MISSING",
                             note="src 同目录找不到未压缩原件，也没有同名压缩产物"))
            if len(samples["missing"]) < 15:
                samples["missing"].append(f"[{kind}] {curated_rel}")
            continue

        if status == "COMPRESSED_SOURCE":
            s["compressed"] += 1
        elif status == "PICKED":
            s["picked"] += 1
        else:
            s["ok"] += 1
        source_rel = relstr(chosen[0], src)
        nrel = norm_rel(source_rel)
        if nrel not in seen:
            seen.add(nrel)
            listed.append(source_rel)
            by_kind[kind].append(source_rel)
        rows.append(dict(curated_rel=curated_rel, source_rel=source_rel,
                         kind=kind, size_source=chosen[1], status=status,
                         note=note))
        if (status == "COMPRESSED_SOURCE"
                and len(samples["compressed"]) < 15):
            samples["compressed"].append(
                f"[{kind}] {curated_rel} -> {source_rel}")

    if aborted:
        # 扫描不完整就绝不能写清单，否则会生成一份「半截」的 selected_list.txt
        print("\n⛔ 已中断：扫描未完成，没有写入清单 / CSV，原有文件保持不变。")
        return 130

    print("-" * 70)
    for kind, label in ((KIND_IMAGE, "照片精选"), (KIND_VIDEO, "视频精选")):
        s = stat[kind]
        print(f"{label}: 共 {s['total']} → 未压缩原件 {s['ok'] + s['picked']}"
              f"（多候选 {s['picked']}）｜src 也已压缩 {s['compressed']}"
              f"｜未选 {s['ambiguous']}｜缺源 {s['missing']}")
    print(f"忽略非媒体/残留文件 : {ignored}")
    print(f"清单行数(去重后)    : {len(listed)}"
          f"（图片 {len(by_kind[KIND_IMAGE])} / 视频 {len(by_kind[KIND_VIDEO])}）")
    for key, title in (("missing", "找不到源文件的样例（前 15，明细见 CSV）"),
                       ("ambiguous", "多个候选需人工判断（前 15）"),
                       ("compressed", "源文件也已是压缩版的样例（前 15）")):
        if samples[key]:
            print(f"\n{title}：")
            for x in samples[key]:
                print("  -", x)

    if opts.dry_run:
        print("\n--dry-run：未写入任何文件。")
        return 0

    old = load_selected_list(list_path)
    new_set = {norm_rel(x) for x in listed}
    if old is not None:
        added, removed = new_set - old, old - new_set
        print(f"\n已有清单 {list_path}：{len(old)} 行 → 新增 {len(added)} / "
              f"删除 {len(removed)} / 不变 {len(new_set & old)}")
        for x in sorted(added)[:5]:
            print("  +", x)
        for x in sorted(removed)[:5]:
            print("  -", x)
        if not confirm("确认覆盖已有清单？", opts.yes, default_no=False):
            print("已取消，没有改动任何文件。")
            return 0

    list_path.parent.mkdir(parents=True, exist_ok=True)
    list_path.write_text("\n".join(listed) + ("\n" if listed else ""),
                         encoding="utf-8")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["curated_rel", "source_rel", "kind",
                                           "size_source", "status", "note"])
        w.writeheader()
        w.writerows(rows)

    extra = ""
    if opts.split_list:
        stem = list_path.stem
        suffix = list_path.suffix or ".txt"
        names = ((KIND_IMAGE, f"{stem}_photo{suffix}"),
                 (KIND_VIDEO, f"{stem}_video{suffix}"))
        for kind, name in names:
            lines = by_kind[kind]
            (list_path.parent / name).write_text(
                "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        extra = f"，另出 {names[0][1]} / {names[1][1]}"
    print(f"\n清单已写入：{list_path}（{len(listed)} 行，源相对路径 / 分隔）{extra}")
    print(f"明细已写入：{csv_path}（{len(rows)} 行，status 列标明 COMPRESSED_SOURCE / MISSING）")
    print("提示：之后对同一 src 跑 zip/all/img/video 会自动按此清单处理"
          "（--mode all 可改回全量）；src 里已是压缩产物的条目会直接复制到 dst。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="媒体批量压缩/对比/清理（media-transcode-main 的 Python 实现）",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=COMMANDS,
                   help="zip/all/img/video/qsv/filter/comp/clean/check/genlist")
    p.add_argument("src", nargs="?", type=Path, default=None,
                   help="源目录；genlist=原图库（--check-tools 时可省略）")
    p.add_argument("dst", nargs="?", type=Path, default=None,
                   help="压缩命令=产物目录；clean=备份归档目录；genlist=精选（压缩）目录")
    p.add_argument("--workers", type=int, default=None, help="图片并发数，默认 CPU-ReservedCores")
    p.add_argument("--encoder", default="auto", choices=("auto",) + ENCODERS)
    p.add_argument("--mode", choices=("auto", "list", "all"), default="auto",
                   help="按列表/全量；auto=zip 询问、其它命令自动")
    p.add_argument("--list-file", type=Path, default=None,
                   help="列表文件：第1列 source_rel 过滤，可选第2列 album_rel 指定产物路径；"
                        "不指定则全量扫描，不再自动读取源目录的 selected_list.txt")
    p.add_argument("--config", type=Path, default=HERE / "tools.json")
    p.add_argument("--bin", action="append", default=None, help="额外 exe 目录，可多次")
    p.add_argument("--no-default-bin", action="store_true",
                   help="不回退到 D:\\media-transcode-main\\bin（拷到别的机器时可用，强制只用随包 bin/PATH）")
    p.add_argument("--check-tools", action="store_true",
                   help="只体检：打印 exe 搜索目录和每个工具/资源的解析结果，然后退出")
    p.add_argument("--plain", action="store_true",
                   help="关闭原地刷新，改成一行一条（重定向到日志 / CI / 老控制台用）")
    p.add_argument("--no-color", action="store_true", help="关闭 ANSI 颜色")
    p.add_argument("--quiet", action="store_true",
                   help="关闭所有常规 stdout（只保留 stderr 错误与 JSONL 进度），网页调用用；命令行默认关闭")
    p.add_argument("--progress-jsonl", type=Path, default=None,
                   help="写结构化进度事件到该 JSONL（网页调用用；不传则无副作用）")
    p.add_argument("--progress-status", type=Path, default=None,
                   help="写聚合状态快照到该 JSON 文件（需同时给 --progress-jsonl）")
    p.add_argument("--image-quality", type=int, default=None, metavar="N",
                   help="覆盖所有图片工具模板里的质量变量（本次运行，不写 tools.json）")
    p.add_argument("--image-quality-tool", action="append", default=[], metavar="TOOL=N",
                   help="只覆盖指定图片工具的质量变量，可重复；优先于 --image-quality")
    p.add_argument("--video-quality", type=int, default=None, metavar="N",
                   help="覆盖当前编码器模板里的质量变量（本次运行，不写 tools.json）")
    p.add_argument("--video-speed", choices=("fast", "normal", "slow"), default=None,
                   help="按 tools.json 的 speed_map 覆盖视频编码速度档（本次运行，不写 tools.json）")
    p.add_argument("--force-ui", action="store_true",
                   help="非终端也强制实时重绘（调试用）")
    p.add_argument("--ui-rate", type=float, default=0.4, metavar="SEC",
                   help="视频进度刷新间隔，默认 0.4 秒；完成行批量与总进度按其倍数节流")
    p.add_argument("--stats-period", type=int, default=1, metavar="SEC",
                   help="ffmpeg -stats_period 间隔，默认 1 秒；0=不改命令（老版本 ffmpeg 用）")
    p.add_argument("--overwrite", action="store_true", help="不跳过已存在且非空的产物")
    p.add_argument("--show-details", action="store_true", help="打印每条执行命令")
    p.add_argument("--dry-run", action="store_true", help="只列任务和命令，不执行")
    p.add_argument("--yes", action="store_true",
                   help="所有交互取默认值（脚本化不阻塞）：跳过 zip 参数确认与自动命令倒计时")
    p.add_argument("--pause", action="store_true",
                   help="结束时按回车再关窗口（双击/新建控制台时默认自动开启）")
    p.add_argument("--no-pause", dest="no_pause", action="store_true",
                   help="结束立即退出，不等回车（自动化/脚本化调用用）")
    p.add_argument("--hold", type=int, default=0, metavar="SEC",
                   help="结束时保留窗口 N 秒自动关闭，不等按键（0=等回车）")
    p.add_argument("--limit", type=int, default=0, help="最多处理 N 个（调试用）")
    p.add_argument("--include-dirs", default="", help="只扫描这些一级子目录，逗号分隔")
    p.add_argument("--ext-filter", default="", help="后缀过滤，如 .jpg,.mov")
    p.add_argument("--recycle", action="store_true", help="clean 删除时走回收站")
    p.add_argument("--allow-dovi-clean", action="store_true",
                   help="clean 时允许清理杜比视界源片（默认保护、跳过不删）")
    p.add_argument("--kill-tree", action="store_true",
                   help="Ctrl+C 时用 taskkill /T 连子进程树一起杀（默认只杀直接子进程）")
    p.add_argument("--video-tag", action="append", default=None,
                   help="额外识别的视频压缩产物中缀，可多次；默认只由 VideoOutputExt 派生"
                        "（SkipExt 是源片标记，不产生产物后缀）")
    # ---- genlist 专用 ----
    g = p.add_argument_group("genlist 专用参数")
    g.add_argument("--csv-name", default=DEFAULT_CSV_NAME,
                   help="明细 CSV 文件名（放在 src 根目录），默认 selected_manifest.csv")
    g.add_argument("--split-list", action="store_true",
                   help="另出 selected_list_photo.txt / selected_list_video.txt")
    g.add_argument("--pick", choices=("largest", "first", "error"),
                   default="largest", help="同类原件有多个候选时如何选，默认取最大")
    g.add_argument("--no-compressed-source", action="store_true",
                   help="genlist 关掉兜底：src 只剩压缩产物时记 MISSING（默认启用兜底）")
    g.add_argument("--strip-marker", action="append", default=None,
                   help="额外追加视频压缩中缀，可多次（不覆盖默认）")
    g.add_argument("--compressed-photo-ext", action="append", default=None,
                   help="src 里代表已压缩图片的后缀，可多次；默认取 ImageOutputExt")
    g.add_argument("--photo-ext", action="append", default=None,
                   help="追加认可为图片原件的后缀，可多次")
    g.add_argument("--video-ext", action="append", default=None,
                   help="追加认可为视频原件的后缀，可多次")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    global _last_opts, _stats_period
    opts = build_parser().parse_args(argv)
    _last_opts = opts
    # --quiet：吞掉常规 stdout，只留 stderr 错误；JSONL sink 写自己的文件不受影响。
    if getattr(opts, "quiet", False):
        sys.stdout = _NullWriter()
    # 装 SIGINT 处理器 + 守护看门狗；必须早于任何扫描 / 交互 / 子进程
    install_interrupt(getattr(opts, "kill_tree", False))
    opts.ui_rate = max(0.05, min(5.0, float(opts.ui_rate)))
    _stats_period = max(0, int(opts.stats_period))
    if opts.command == "check":
        opts.check_tools = True
    opts.ext_filter = parse_ext_filter(opts.ext_filter)
    if opts.limit < 0:
        opts.limit = 0

    # genlist 是纯文件操作：不加载 Config、不找 exe、不探测显卡，
    # 只拷一个 .py 且没带 tools.json 时照样能用。
    if opts.command == "genlist":
        return cmd_genlist(opts)

    # 查找顺序：脚本目录\bin → 脚本目录本身 → --bin 指定 → 原工具 bin → PATH
    # 所以「把 exe 复制到脚本旁边」和「复制整个 bin 子目录」两种方式都能用
    global _child_bin_dirs
    bin_dirs: List[Path] = [HERE / "bin", HERE]
    if opts.bin:
        bin_dirs += [Path(x) for x in opts.bin]
    # 只要随包带了 bin 子目录，就视为自包含：不再偷偷回退到原机器的 D:\ 安装，
    # 避免拷到别的电脑后混用两套版本。没带 bin 才用 DEFAULT_BIN 兜底。
    if (not opts.no_default_bin and not (HERE / "bin").is_dir()
            and DEFAULT_BIN.is_dir()):
        bin_dirs.append(DEFAULT_BIN)
    _child_bin_dirs = [d for d in bin_dirs if d.is_dir()]

    try:
        cfg = Config(opts.config, bin_dirs, opts.encoder)
    except Exception as e:  # noqa: BLE001
        print(f"[错误] 配置加载失败：{e}", file=sys.stderr)
        return 2

    # 编码速度档：先记下档位，待所有参数覆盖完成后再映射到命令表（仅本次运行生效）。
    # auto 默认 normal(medium)，显式 --video-speed 优先。
    cfg.speed_override = getattr(opts, "video_speed", None) or (
        "normal" if cfg.auto_encoder else "")

    # 网页调用可覆盖质量：变量名从 tools.json 的 template_parameters 里取，
    # 这里只改本次运行的命令表，绝不写回配置文件。
    image_tool_q = getattr(opts, "image_quality_tool", []) or []
    if getattr(opts, "image_quality", None) is not None or \
            getattr(opts, "video_quality", None) is not None or image_tool_q:
        ov: Dict[str, Dict[str, Dict[str, str]]] = {}

        def _qname(tpl: dict) -> str:
            preferred = ("CRF", "QUALITY", "QP", "CQ", "Q")
            return next((k for k in preferred if k in tpl),
                        next(iter(tpl)) if tpl else "")

        if opts.image_quality is not None:
            for name, tool in cfg.tools.items():
                if (tool.get("category") or "") == KIND_IMAGE:
                    key = _qname(tool.get("template_parameters") or {})
                    if key:
                        ov.setdefault(name, {}).setdefault("default", {})[key] = str(opts.image_quality)
        for spec in image_tool_q:
            if "=" not in spec:
                print(f"[错误] --image-quality-tool 需要 TOOL=N 格式：{spec}", file=sys.stderr)
                return 2
            tool_name, raw = spec.split("=", 1)
            tool_name = tool_name.strip()
            try:
                val = int(raw)
            except ValueError:
                print(f"[错误] --image-quality-tool 质量不是整数：{spec}", file=sys.stderr)
                return 2
            if not 1 <= val <= 100:
                print(f"[错误] --image-quality-tool 质量需在 1..100：{spec}", file=sys.stderr)
                return 2
            tool = cfg.tools.get(tool_name) or {}
            if (tool.get("category") or "") != KIND_IMAGE:
                print(f"[错误] 不是图片工具：{tool_name}", file=sys.stderr)
                return 2
            key = _qname(tool.get("template_parameters") or {})
            if not key:
                print(f"[错误] 工具 {tool_name} 没有质量变量", file=sys.stderr)
                return 2
            ov.setdefault(tool_name, {}).setdefault("default", {})[key] = str(val)
        if opts.video_quality is not None:
            ff = cfg.tools.get("ffmpeg") or {}
            mode = cfg.encoder
            mtpl = ((ff.get("modes") or {}).get(mode) or {}).get("template_parameters") or {}
            key = _qname(mtpl)
            if key:
                ov.setdefault("ffmpeg", {}).setdefault(mode, {})[key] = str(opts.video_quality)
        cfg.set_param_overrides(ov)

    # 编码速度档必须在命令表最终确定后应用，避免被质量覆盖重建的命令表冲掉。
    if cfg.speed_override:
        apply_speed_override(cfg, cfg.speed_override)

    opts.progress = None
    if opts.progress_jsonl:
        status_path = opts.progress_status or opts.progress_jsonl.with_name(
            opts.progress_jsonl.stem.replace("progress", "status") + ".json")
        try:
            opts.progress = JsonlProgress(opts.progress_jsonl, status_path)
        except OSError as e:  # noqa: BLE001
            print(f"[错误] 无法创建进度文件：{e}", file=sys.stderr)
            return 2

    if opts.check_tools:
        print(f"脚本目录  : {HERE}")
        print(f"配置文件  : {cfg.path}")
        print("exe 搜索目录（按优先级）：")
        for i, d in enumerate(bin_dirs, 1):
            print(f"  {i}. {d}" + ("" if d.is_dir() else "   [不存在]"))
        print("\n工具解析：")
        for name, tool in cfg.tools.items():
            exe = cfg.resolve_exe(tool.get("path") or name)
            print(f"  {name:<12} {'OK    ' if exe else '缺失  '}{exe or ''}")
        print("\n检测工具 / 资源：")
        for c in cfg.checkers:
            exe = cfg.resolve_exe(c.tool)
            print(f"  {c.name:<16} {c.tool} -> {exe or '缺失'}")
            for a in c.argv:
                if "path=" in a or a.endswith((".json", ".icc", ".icm")):
                    print(f"      资源参数: {a}")
        missing = cfg.missing_tools()
        print("\n结论：" + ("全部就绪 ✅" if not missing
                          else f"缺少 {', '.join(missing)} ❌"))
        return 0 if not missing else 1

    if opts.src is None:
        print("[错误] 缺少源目录（或用 --check-tools 做工具体检）", file=sys.stderr)
        return 2

    rc = 1
    try:
        if opts.command == "comp":
            rc = cmd_comp(opts, cfg)
        elif opts.command == "clean":
            rc = cmd_clean(opts, cfg)
        else:
            rc = cmd_compress(opts, cfg)
    except KeyboardInterrupt:
        # 只有「SIGINT 处理器没装上」或交互提示阶段才会走到这里
        STOP.set()
        print("\n\n已中断，正在终止外部进程…")
        kill_active(all_procs=True)
        rc = 130
    finally:
        if opts.progress:
            opts.progress.finish(rc, message=f"退出码 {rc}")
    return rc


if __name__ == "__main__":
    _rc = 1
    try:
        _rc = main()
    except SystemExit:
        raise                       # --help / 参数错误：照常退出，不暂停
    except Aborted:
        # ask()/confirm() 里的 Ctrl+C、genlist 索引中断，都从这里统一收尾。
        # 必须放在 except Exception 之前（Aborted 继承 Exception）。
        if STOP.is_set():
            announce_stop()
            print("\n⛔ 已中断：未完成的操作未执行，已改动的文件见上方输出。")
        else:
            print("\n已取消，未改动任何文件。")
        _rc = 130
    except KeyboardInterrupt:
        STOP.set()
        kill_active(all_procs=True)
        print("\n已中断")
        _rc = 130
    except Exception:               # 异常也要留住窗口，否则报错一闪而过
        import traceback
        traceback.print_exc()
        _rc = 1
    hold_console(_last_opts, _rc)
    sys.exit(_rc)
