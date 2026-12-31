#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backfill_transcode_meta.py —— 给存量转码产物补写 TimeEcho:* 来源元数据。

背景
    原图库（raw_dir）与精选相册（album_dir，.avif + .h265.mp4）分处两个目录。
    早期转码的产物没有写 TimeEcho:Transcoded=true 等标记，导致重新上传或跑
    批量转码工具时无法识别「已转码」，可能重复转码。

本脚本做什么
    1. 只读扫描，把相册里的产物与原图库里的源文件逐个匹配（图片/视频严格分开）；
       优先复用 <raw_dir>/selected_list.txt 里已经算好的精确映射和指纹，
       清单外的产物再按「同相对目录 + 同主体名」现场回查。
    2. 打印匹配统计和样例，**等待用户明确输入 yes 才真正写入**。
    3. 图片用纯 Python 注入 AVIF XMP（不改像素）；视频用 ffmpeg -c copy 只改容器
       metadata（不重编码）。可反复运行：已带标记的自动跳过；中途停止可续跑。

写入字段（与 media_transcode.py / te_metadata.py 完全一致）
    TimeEcho:Transcoded   = true
    TimeEcho:Profile      = "avif-q80" / "avif-q85" / "hevc-qsv-21" ...
    TimeEcho:Version      = "1"
    TimeEcho:SourceFormat = "HEIC" / "JXL" / "MOV" ...
    TimeEcho:SourceSize   = <原图字节数>
    TimeEcho:Hash         = <BLAKE3 四段采样，64 hex，默认写入>
    TimeEcho:HashAlgorithm = "blake3-sample-v1-25-50-75-90-16384"

用法
    python backfill_transcode_meta.py --raw <原图库> --album <相册目录>   # 预览匹配，输入 yes 才写
    python backfill_transcode_meta.py --no-hash             # 只写前 5 个字段，不写 hash
    python backfill_transcode_meta.py --limit 20            # 先试写 20 个
    python backfill_transcode_meta.py --workers 8           # 调整并发
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import blake3_sample as b3
import te_metadata as tmd


class Bar:
    """单行简单进度条（\r 刷新，非 TTY 也安全；total=0 为不确定态）。"""

    def __init__(self, label: str, total: int = 0, width: int = 20):
        self.label = label
        self.total = max(0, int(total))
        self.width = width
        self.t0 = time.time()
        self.last = -500 if not self.total else -1
        self.last_t = 0.0

    def update(self, n: int) -> None:
        el = max(0.001, time.time() - self.t0)
        if n != self.total and el - self.last_t < 0.4:
            return
        self.last_t = el
        if self.total:
            n = min(n, self.total)
            pct = int(n * 100 / self.total)
            throttle = max(1, self.total // 200)
            if pct == self.last and n != self.total and n % throttle:
                return
            self.last = pct
            filled = round(self.width * n / self.total)
            bar = "#" * filled + "-" * (self.width - filled)
            tail = f"{n}/{self.total} ({n / el:.0f}/s)"
            print(f"\r{self.label} [{bar}] {pct:3d}% {tail}" + " " * 6,
                  end="", flush=True)
        else:
            if n - self.last < 500:
                return
            self.last = n
            print(f"\r{self.label} {n} 个（{el:.1f}s）" + " " * 10,
                  end="", flush=True)

    def close(self, extra: str = "") -> None:
        if self.total:
            self.update(self.total)
        print(f"  {extra} ({time.time() - self.t0:.1f}s)", flush=True)


def default_dirs() -> tuple[str, str]:
    """默认目录从统一配置读取：raw_dir 取 config.json，album_dir 取 timeecho.env。"""
    import path_config as pc
    cfg = pc.load_config(HERE / pc.CONFIG_FILE)
    raw = str(cfg.get("raw_source_dir") or "")
    album = str(pc.read_runtime_env(HERE).get(pc.ENV_ALBUM_KEY) or "")
    return raw, album

# 源原图扩展名（图片 / 视频严格分开，JXL 当成图片母版）
PHOTO_EXTS = frozenset({
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".heic", ".heif", ".hif",
    ".jxl", ".webp", ".bmp", ".tif", ".tiff", ".jp2", ".jpx", ".j2k",
    ".jpc", ".jpm", ".jpt", ".dng", ".cr2", ".cr3", ".nef", ".arw",
    ".orf", ".rw2", ".raf", ".gif",
})
VIDEO_EXTS = frozenset({
    ".mp4", ".mov", ".m4v", ".webm", ".wmv", ".avi", ".mkv", ".3gp",
    ".3g2", ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".vob",
})
# 压缩产物的视频中缀（与 photo_selection_sync.py / make_selection_list.py 一致）
VIDEO_TAGS = (".venc", ".h265", ".h264")
OUTPUT_PHOTO_EXT = ".avif"
OUTPUT_VIDEO_EXT = ".mp4"


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _walk_media(root: Path, out_exts: frozenset[str]):
    """遍历目录，产出 (Path, 相对路径, 小写后缀, 字节数)。跳过点目录/点文件。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            ext = Path(fn).suffix.lower()
            if ext not in out_exts:
                continue
            p = Path(dirpath) / fn
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size <= 0:
                continue
            yield p, _rel(p, root), ext, size


def classify_output(name: str) -> tuple[str, str]:
    """判断相册产物是图片还是视频，并返回用于配对的主体名。

    aaa.avif       -> ("photo", "aaa")
    aaa.h265.mp4   -> ("video", "aaa")
    aaa.venc.mp4   -> ("video", "aaa")
    aaa.mp4        -> ("video", "aaa")
    """
    stem, ext = os.path.splitext(name)
    low = stem.lower()
    if ext.lower() == OUTPUT_VIDEO_EXT:
        for tag in VIDEO_TAGS:
            if low.endswith(tag):
                return "video", stem[: -len(tag)]
        return "video", stem
    return "photo", stem


def source_key(rel: str, kind: str, stem: str = "") -> tuple[str, str]:
    p = Path(rel.replace("\\", "/"))
    # 产物可能是 aaa.h265.mp4，Path.stem 只会剥掉 .mp4；调用方传入 classify_output
    # 剥完中缀的主体名，统一按纯文件名取小写。
    name = Path(stem).name if stem else p.stem
    return (str(p.parent).lower(), name.lower())


def load_selection_list(list_path: Path, progress=None):
    """读取 photo_selection_sync.py 生成的 8 列清单（第一行无表头）。

    返回 {产物相对路径: {"src_rel", "src_size", "src_hash"}}。
    兼容早期 1 列纯路径清单（无 hash/size）。
    """
    out: dict[str, dict] = {}
    if not list_path.is_file():
        return out
    with list_path.open("r", encoding="utf-8-sig", errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            if progress is not None and n % 4000 == 0:
                progress(n)
            cols = [c.strip() for c in line.rstrip("\r\n").split(",")]
            if not cols or not cols[0]:
                continue
            src_rel = cols[0].replace("\\", "/")
            src_size = int(cols[1]) if len(cols) > 1 and cols[1].isdigit() else 0
            src_hash = cols[6] if len(cols) > 6 else ""
            cur_name = cols[5].replace("\\", "/") if len(cols) > 5 else ""
            if not cur_name:
                stem, _ext = os.path.splitext(src_rel)
                cur_name = stem + OUTPUT_PHOTO_EXT
            if "/" in cur_name:
                cur_rel = cur_name.lstrip("/")
            else:
                # 必须用 posix 路径拼接：Windows 下 str(Path(...).parent) 是反斜杠，
                # 会和 candidates 的 posix rel 不匹配，导致原样透传的文件漏打 tag。
                parent = src_rel.rsplit("/", 1)[0] if "/" in src_rel else ""
                cur_rel = f"{parent}/{cur_name}" if parent else cur_name
            out[cur_rel.lower()] = {
                "src_rel": src_rel, "src_size": src_size, "src_hash": src_hash,
            }
    return out


def build_source_index(raw: Path, progress=None):
    """建两套原图索引（photo / video），键 = (相对目录小写, 主体小写)。"""
    idx: dict[str, dict[tuple[str, str], list[tuple[Path, str, int]]]] = {
        "photo": {}, "video": {},
    }
    n = 0
    for n, (p, rel, ext, size) in enumerate(_walk_media(raw, PHOTO_EXTS | VIDEO_EXTS), 1):
        if progress is not None and n % 4000 == 0:
            progress(n)
        kind = "video" if ext in VIDEO_EXTS else "photo"
        key = source_key(rel, kind)
        idx[kind].setdefault(key, []).append((p, ext, size))
    if progress is not None:
        progress(n if n else 0)
    return idx


def calc_source_hash(path: Path, enabled: bool, list_hash: str) -> str:
    """统一 BLAKE3 四段采样：优先复用 selected_list.txt 的 src_hash，否则现算。

    清单里的 src_hash 由 photo_selection_sync.partial_hash 生成，算法与本模块的
    blake3_sample.sample_hash 完全一致，因此两种来源的 hash 可直接互换。
    """
    if not enabled:
        return ""
    if list_hash and len(list_hash) == 64 and all(c in "0123456789abcdef" for c in list_hash.lower()):
        return list_hash.lower()
    return b3.sample_hash(path)


def image_profile(tools_cfg: dict, src_ext: str) -> str:
    """与 media_transcode.image_profile 一致：按源格式选 avifenc / magick 的质量。"""
    tools = tools_cfg.get("tools") or {}
    avif_formats = {str(e).lower() for e in (tools.get("avifenc") or {}).get("format", [])}
    name = "avifenc" if src_ext.lower() in avif_formats else "magick"
    q = ((tools.get(name) or {}).get("template_parameters") or {}).get("QUALITY", "auto")
    return f"avif-q{q}"


def video_profile(tools_cfg: dict) -> str:
    """与 media_transcode.video_profile 一致：默认 qsv，读 tools.json 的 QUALITY。"""
    modes = ((tools_cfg.get("tools") or {}).get("ffmpeg") or {}).get("modes") or {}
    params = (modes.get("qsv") or {}).get("template_parameters") or {}
    q = params.get("QUALITY", "auto")
    return f"hevc-qsv-{q}"


def write_meta(item: dict, ffprobe: str, ffmpeg: str, with_hash: bool) -> tuple[bool, str]:
    """给单个产物写 TimeEcho:* 元数据；返回 (ok, error)。"""
    src: Path = item["src"]
    dst: Path = item["dst"]
    kind = item["kind"]
    sh = calc_source_hash(src, with_hash, item.get("list_hash", ""))
    args = tmd.video_metadata_args(
        item["profile"], item["source_format"], item["source_size"], tmd.MARK_VERSION, sh)
    if kind == "photo":
        if not tmd.stamp_avif_xmp(dst, item["profile"], item["source_format"],
                                  item["source_size"], tmd.MARK_VERSION, sh):
            return False, "AVIF/ISOBMFF XMP 注入失败"
    else:
        tmp = dst.with_name(f".{dst.name}.te-meta-{os.getpid()}-{threading.get_ident()}.tmp.mp4")
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(dst), "-map", "0", "-c", "copy", "-map_metadata", "0",
            "-movflags", "+use_metadata_tags+faststart",
            *args, str(tmp),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=300)
            if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= 0:
                return False, (proc.stderr or proc.stdout or "ffmpeg 返回非零").strip()[-200:]
            os.replace(tmp, dst)
        finally:
            tmp.unlink(missing_ok=True)
    # 视频写入后可用 ffprobe 复核（图片由 stamp_avif_xmp 自己保证可读）
    if kind == "video":
        fields = tmd.read_video_fields(dst, ffprobe)
        if not tmd.is_true(fields.get("Transcoded")):
            return False, "写入后 ffprobe 未读到 TimeEcho:Transcoded=true"
    return True, ""


def main() -> int:
    ap = argparse.ArgumentParser(description="给存量转码产物补写 TimeEcho:* 来源元数据")
    def_raw, def_album = default_dirs()
    ap.add_argument("--raw", default=def_raw, help="原图库目录（默认取 config.json 的 raw_source_dir）")
    ap.add_argument("--album", default=def_album, help="精选相册目录（默认取 timeecho.env 的 ALBUM_DIR）")
    ap.add_argument("--list", default="", help="selected_list.txt 路径（默认 <raw>/selected_list.txt）")
    ap.add_argument("--config", default=str(HERE / "tools.json"), help="tools.json 路径")
    ap.add_argument("--ffprobe", default=str(HERE / "bin" / "ffprobe.exe"))
    ap.add_argument("--ffmpeg", default=str(HERE / "bin" / "ffmpeg.exe"))
    ap.add_argument("--video-profile", default="", help="覆盖视频 Profile（默认按 tools.json 取 hevc-qsv-21）")
    ap.add_argument("--no-hash", action="store_true",
                    help="不写 TimeEcho:Hash / HashAlgorithm（默认写入统一 BLAKE3 四段采样）")
    ap.add_argument("--workers", type=int, default=4, help="并发写入数（默认 4）")
    ap.add_argument("--limit", type=int, default=0, help="本次最多写入多少个（0=全部，用于试跑）")
    ap.add_argument("--force", action="store_true", help="已有 Transcoded=true 也强制重写")
    ap.add_argument("--skip-log", action="append", default=[],
                    help="已有审计 TSV：status=ok 的文件直接跳过，只处理剩余项（可多次指定）")
    ap.add_argument("--yes", action="store_true", help="跳过交互确认（慎用）")
    args = ap.parse_args()
    with_hash = not args.no_hash

    raw = Path(args.raw).resolve()
    album = Path(args.album).resolve()
    list_path = Path(args.list).resolve() if args.list else raw / "selected_list.txt"
    tools_cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    img_prof_default = image_profile(tools_cfg, ".jpg")
    vid_prof_default = args.video_profile or video_profile(tools_cfg)
    ffprobe = args.ffprobe if Path(args.ffprobe).is_absolute() else str(HERE / args.ffprobe)
    ffmpeg = args.ffmpeg if Path(args.ffmpeg).is_absolute() else str(HERE / args.ffmpeg)

    if not raw.is_dir() or not album.is_dir():
        raise SystemExit(f"目录不存在：raw={raw} album={album}")

    print("=" * 76)
    print("TimeEcho 存量转码元数据补写（先匹配预览，确认后才写入）")
    print(f"  原图库  : {raw}")
    print(f"  精选相册: {album}")
    print(f"  清单    : {list_path} {'✓' if list_path.is_file() else '（不存在，现场扫描）'}")
    print(f"  视频Profile: {vid_prof_default}  |  Hash: {'关闭' if not with_hash else b3.HASH_ALGORITHM}")
    print("=" * 76, flush=True)

    t0 = time.time()
    bar = Bar("扫描相册")
    candidates = {}
    n = 0
    for p, rel, ext, size in _walk_media(album, {".avif", ".mp4", ".m4v", ".webm"}):
        n += 1
        bar.update(n)
        candidates[rel.lower()] = (p, rel, ext, size)
    bar.close(f"候选产物 {len(candidates)} 个")

    skip_ok: set[str] = set()
    if args.skip_log and not args.force:
        for lp in args.skip_log:
            with Path(lp).open("r", encoding="utf-8", newline="") as sf:
                for row in csv.DictReader(sf, delimiter="\t"):
                    if row.get("status") == "ok":
                        skip_ok.add(str(row.get("album_rel") or "").lower())
        before = len(candidates)
        candidates = {k: v for k, v in candidates.items() if k not in skip_ok}
        print(f"跳过上次日志已成功的 {before - len(candidates)} 个，剩余 {len(candidates)} 个",
              flush=True)

    bar = Bar("读取清单")
    selection = load_selection_list(list_path, bar.update)
    bar.close(f"映射 {len(selection)} 条")

    bar = Bar("扫描原图")
    src_index = build_source_index(raw, bar.update)
    n_photo_src = sum(len(v) for v in src_index["photo"].values())
    n_video_src = sum(len(v) for v in src_index["video"].values())
    bar.close(f"图片 {n_photo_src} / 视频 {n_video_src}")

    # 读取产物已有标记：全量跑用 16 线程并发、带进度；
    # --limit 试跑时改为按需逐个读取，凑够 limit 个待写项就停，避免空等全量扫描。
    field_cache: dict[str, dict] = {}
    trial = args.limit > 0
    if not trial:
        bar = Bar("读取已有标记", len(candidates))
        with ThreadPoolExecutor(max_workers=16) as pool:
            futs = {
                pool.submit(tmd.read_fields, p,
                            "video" if classify_output(rel)[0] == "video" else "image", ffprobe): key_l
                for key_l, (p, rel, _ext, _size) in candidates.items()
            }
            done = 0
            for f in as_completed(futs):
                try:
                    field_cache[futs[f]] = f.result()
                except Exception:  # noqa: BLE001
                    field_cache[futs[f]] = {}
                done += 1
                bar.update(done)
        bar.close()
    else:
        print(f"试跑模式（--limit {args.limit}）：按需读取标记，凑够即停", flush=True)

    def fields_for(key_l: str, p: Path, rel: str) -> dict:
        cached = field_cache.get(key_l)
        if cached is not None:
            return cached
        try:
            fields = tmd.read_fields(
                p, "video" if classify_output(rel)[0] == "video" else "image", ffprobe)
        except Exception:  # noqa: BLE001
            fields = {}
        field_cache[key_l] = fields
        return fields

    matched: list[dict] = []
    unmatched: list[str] = []
    already = 0
    from_list = 0
    from_scan = 0
    scanned = 0
    early_stop = False
    bar = Bar("匹配原图", args.limit if trial else len(candidates))

    for key_l, (dst, dst_rel, dst_ext, _dst_size) in sorted(candidates.items()):
        scanned += 1
        bar.update(len(matched) if trial else scanned)
        kind, stem = classify_output(dst_rel)
        sel = selection.get(key_l)
        src: Path | None = None
        src_rel = ""
        src_size = 0
        list_hash = ""
        if sel:
            cand = raw / sel["src_rel"]
            if cand.is_file():
                c_kind = "video" if cand.suffix.lower() in VIDEO_EXTS else "photo"
                if c_kind == kind:
                    src = cand
                    src_rel = sel["src_rel"]
                    src_size = sel["src_size"] or cand.stat().st_size
                    list_hash = sel["src_hash"]
                    from_list += 1
        if src is None:
            # 先按剥掉 .h265/.venc 中缀的主体找（转码产物），
            # 再按完整文件名主干找（原样透传的 .h265.mp4 等）。
            keys = [source_key(dst_rel, kind, stem)]
            full_stem = Path(dst_rel.replace("\\", "/")).stem.lower()
            full_key = source_key(dst_rel, kind, full_stem)
            if full_key != keys[0]:
                keys.append(full_key)
            hits: list[tuple[Path, str, int]] = []
            for k in keys:
                hits = sorted(src_index[kind].get(k) or [], key=lambda h: -h[2])
                if hits:
                    break
            if hits:
                src, src_ext, src_size = hits[0]
                src_rel = _rel(src, raw)
                from_scan += 1
        if src is None:
            unmatched.append(dst_rel)
            continue

        src_ext = src.suffix.lower()
        fields = fields_for(key_l, dst, dst_rel)
        marked = tmd.is_true(fields.get("Transcoded"))
        want_hash = calc_source_hash(src, with_hash, list_hash) if with_hash else ""
        need_hash = with_hash and (fields.get("HashAlgorithm") != b3.HASH_ALGORITHM
                                   or fields.get("Hash") != want_hash)
        if marked and not args.force and not need_hash:
            already += 1
            continue

        matched.append({
            "dst": dst, "dst_rel": dst_rel, "src": src, "src_rel": src_rel,
            "kind": kind, "source_format": src_ext.lstrip(".").upper(),
            "source_size": int(src_size or src.stat().st_size),
            "profile": (vid_prof_default if kind == "video"
                        else image_profile(tools_cfg, src_ext)),
            "list_hash": list_hash,
        })
        if trial and len(matched) >= args.limit:
            early_stop = True
            break

    bar.close(f"待写 {len(matched)} 个")
    from collections import Counter
    by_kind = Counter(m["kind"] for m in matched)
    by_fmt = Counter(m["source_format"] for m in matched)
    by_prof = Counter(m["profile"] for m in matched)
    print("-" * 76)
    if early_stop:
        print(f"试跑提前结束：只扫描了 {scanned}/{len(candidates)} 个产物，下列统计仅为前段样本")
    else:
        print(f"相册产物总数  : {len(candidates)}")
    print(f"  已匹配原图  : {from_list + from_scan + already}（清单 {from_list} / 现场扫描 {from_scan}）")
    print(f"  已带标记    : {already}（跳过，幂等）")
    print(f"  本次待写入  : {len(matched)}  图片 {by_kind['photo']} / 视频 {by_kind['video']}")
    print(f"  未匹配原图  : {len(unmatched)}")
    print(f"  原图格式    : {by_fmt.most_common(10)}")
    print(f"  Profile     : {by_prof.most_common(10)}")
    if unmatched:
        print("  未匹配样例  : " + ", ".join(unmatched[:8]))
    if matched:
        print("  待写样例    :")
        for m in matched[:5]:
            print(f"    {m['dst_rel']}  <-  {m['src_rel']}"
                  f"  [{m['source_format']} {m['source_size']}B  {m['profile']}]")
    print("-" * 76, flush=True)

    if not matched:
        print("没有需要写入的文件。")
        return 0

    if not args.yes:
        try:
            answer = input("确认开始写入元数据？输入 yes 继续，其它任意输入取消：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("yes", "y"):
            print("已取消，未修改任何文件。")
            return 0

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = raw / f"meta_backfill_{stamp}.tsv"
    lock = threading.Lock()
    ok_n = 0
    fail_n = 0
    t1 = time.time()
    fail_samples: list[str] = []
    bar = Bar("写入元数据", len(matched))

    with log_path.open("w", encoding="utf-8", newline="") as lf:
        writer = csv.writer(lf, delimiter="\t")
        writer.writerow(["time", "album_rel", "src_rel", "kind", "profile",
                         "source_format", "source_size", "hash", "status", "error"])

        def task(m: dict):
            ok, err = write_meta(m, ffprobe, ffmpeg, with_hash)
            with lock:
                nonlocal ok_n, fail_n
                now = datetime.now().isoformat(timespec="seconds")
                writer.writerow([now, m["dst_rel"], m["src_rel"], m["kind"], m["profile"],
                                 m["source_format"], m["source_size"],
                                 calc_source_hash(m["src"], with_hash, m.get("list_hash", "")),
                                 "ok" if ok else "failed", err])
                if ok:
                    ok_n += 1
                else:
                    fail_n += 1
                    if len(fail_samples) < 10:
                        fail_samples.append(f"{m['dst_rel']}: {err}")
                bar.update(ok_n + fail_n)
                if (ok_n + fail_n) % 100 == 0:
                    lf.flush()

        workers = max(1, min(16, args.workers))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(task, m): m for m in matched}
            for f in as_completed(futs):
                try:
                    f.result()
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        m = futs[f]
                        now = datetime.now().isoformat(timespec="seconds")
                        writer.writerow([now, m["dst_rel"], m["src_rel"], m["kind"], m["profile"],
                                         m["source_format"], m["source_size"], "", "failed",
                                         f"线程异常: {exc}"])
                        lf.flush()
                        fail_n += 1
                        if len(fail_samples) < 10:
                            fail_samples.append(f"{m['dst_rel']}: 线程异常: {exc}")

    bar.close(f"成功 {ok_n} 失败 {fail_n}")
    print("=" * 76)
    print(f"写入完成：成功 {ok_n}，失败 {fail_n}，耗时 {time.time() - t1:.1f}s")
    print(f"日志：{log_path}")
    if fail_samples:
        print("失败样例：")
        for s in fail_samples:
            print("  ", s)
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
