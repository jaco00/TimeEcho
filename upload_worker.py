#!/usr/bin/env python3
"""网页上传的四阶段单进程流水线：转码 → 缩略图 → 生成tag → 写入索引。

由 serve.py 以独立进程拉起，状态写 .cache/tools/upload-status.json，
前端只轮询这一个文件即可驱动右下角环形进度。

流程：
  1. 转码严格分两段串行：先用 media_transcode.py img 以 workers 并发把图片转 AVIF，
     等图片全部完成后，再用单个 media_transcode.py video 进程串行把视频按当前机器
     实测最快的硬件编码器（Intel 核显自动 QSV，失败回退 CPU）转成 .venc.mp4，
     复用 tools.json 命令模板，保留原有相对子目录结构；
  2. 复用 gen_album.process_file 生成 WebP 缩略图并解析 EXIF/GPS/拍摄时间/视频时长；
  3. 调 upload_tag.py 对新图片 rel 做增量 SigLIP2 分类（追加 done.jsonl / lists）；
  4. 持跨进程索引锁，识别同名动态图（图片 stem == 视频去掉 .venc.mp4/.mp4 等后缀），
     把视频挂到图片记录（LIVE 标志 + liveVideo/liveDuration），视频不单独成格，
     再用 IndexStore 追加记录并 commit。

全部成功后自动清理 staging 批次；中途失败保留暂存供重试，绝不误删原图。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import index_lock as ix_lock
import index_store as ix

STAGES = ("转码", "缩略图", "生成tag", "写入索引")
VIDEO_EXT = frozenset({".mp4", ".mov", ".m4v", ".webm", ".wmv", ".avi", ".mkv"})


def _atomic_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(obj, ensure_ascii=False, indent=2)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    last: OSError | None = None
    for _ in range(40):
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            last = exc
            time.sleep(0.05)
    if last:
        raise last


def _safe_child(root: Path, rel: str) -> Path | None:
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    root_r = root.resolve()
    try:
        cand = (root / rel).resolve()
    except OSError:
        return None
    if cand != root_r and root_r not in cand.parents:
        return None
    return cand


def _media_kind(rel: str) -> str:
    return "video" if Path(str(rel)).suffix.lower() in VIDEO_EXT else "image"


def _transcode_status(status_path: Path) -> dict:
    try:
        obj = json.loads(status_path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _transcode_encoder(jsonl_path: Path) -> str:
    try:
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                obj = json.loads(line)
                if obj.get("type") == "start" and obj.get("encoder"):
                    return str(obj["encoder"])
    except Exception:  # noqa: BLE001
        pass
    return ""


def _source_ts(path: Path, kind: str, ffprobe: str) -> int:
    """转码前从原始上传文件取拍摄时间（EXIF 或视频 creation_time）。"""
    try:
        if kind == "video":
            import datetime as _dt
            proc = subprocess.run(
                [ffprobe, "-v", "quiet", "-print_format", "json",
                 "-show_entries", "format_tags=creation_time:stream_tags=creation_time",
                 str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, check=False)
            if proc.returncode == 0:
                obj = json.loads(proc.stdout)
                tags = (obj.get("format") or {}).get("tags") or {}
                if not tags.get("creation_time"):
                    for st in (obj.get("streams") or []):
                        tags = st.get("tags") or {}
                        if tags.get("creation_time"):
                            break
                raw = str(tags.get("creation_time") or "").strip()
                if raw:
                    dt = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=_dt.timezone.utc)
                    return int(dt.timestamp())
            return 0
        from PIL import Image
        import gen_album as _ga
        with Image.open(path) as im:
            dt = _ga.exif_pick_datetime(im.getexif())
        return int(_ga.parse_datetime(dt) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _pool_index(pool: list, value: str) -> int:
    """在 strings.json 的字符串池里找或追加，返回 u16 索引。"""
    if not value:
        return 0
    for i, v in enumerate(pool):
        if v == value:
            return i
    if len(pool) >= 65535:
        return 0
    pool.append(value)
    return len(pool) - 1


def plan_live_pairs(store, good: list[dict], pair_suffixes: tuple[str, ...]):
    """识别动态图配对，返回 (配对视频的 id(p) 集合, 新增图片映射, 已有图片映射)。

    映射值为 {id(p) 或已有图片 id: (video_rel, duration)}；后缀剥离规则与
    gen_album.video_stem 一致（.venc.mp4 / .h265.mp4 / .mp4 等）。
    """
    import gen_album as ga

    paths = store.strings.get("paths") or []
    existing_image_by_stem: dict[str, int] = {}
    for r in ix.records_from_buf(store.buf):
        if r["flags"] & 1:  # 视频不参与图片 stem 匹配
            continue
        i = int(r["id"])
        if i < len(paths) and paths[i]:
            existing_image_by_stem[os.path.splitext(paths[i].lower())[0]] = i
    new_image_by_stem = {
        os.path.splitext(p["rel"].lower())[0]: p
        for p in good if p.get("kind") != "video"
    }
    live_video_ids: set[int] = set()
    new_image_live: dict[int, tuple[str, float]] = {}
    existing_image_live: dict[int, tuple[str, float]] = {}
    for vp in good:
        if vp.get("kind") != "video":
            continue
        stem = ga.video_stem(vp["rel"], pair_suffixes).lower()
        target = new_image_by_stem.get(stem)
        dur = float(vp["meta"].get("duration") or 0)
        if target is not None:
            new_image_live[id(target)] = (vp["rel"], dur)
            live_video_ids.add(id(vp))
        elif stem in existing_image_by_stem:
            existing_image_live[existing_image_by_stem[stem]] = (vp["rel"], dur)
            live_video_ids.add(id(vp))
    return live_video_ids, new_image_live, existing_image_live


def main() -> int:
    ap = argparse.ArgumentParser(description="网页上传四阶段流水线")
    ap.add_argument("--source", required=True, help="相册根目录")
    ap.add_argument("--project", default=str(HERE), help="TimeEcho 程序目录")
    ap.add_argument("--batch", required=True, help="批次 id")
    ap.add_argument("--target", default="", help="目标相对目录（相册或目录）")
    ap.add_argument("--status", required=True, help="状态 JSON 路径")
    ap.add_argument("--config", default="", help="config.json 路径")
    ap.add_argument("--classify-python", default="", help="带分类依赖的 Python 解释器")
    ap.add_argument("--workers", type=int, default=0,
                    help="图片转码并发/CPU 核心上限，与批量压缩转码工具一致（默认逻辑核心数 50%%，1..全部核心）")
    args = ap.parse_args()

    source = Path(args.source).resolve()
    project = Path(args.project).resolve()
    batch = args.batch
    target = str(args.target or "").replace("\\", "/").strip("/")
    status_path = Path(args.status).resolve()
    config_path = Path(args.config).resolve() if args.config else project / "config.json"
    cache = source / ".cache"
    data = source / ".albumdata"
    tools = cache / "tools"
    staging_root = tools / "upload-staging"
    staging = staging_root / batch
    manifest_path = staging_root / f"{batch}.json"

    started = time.time()
    state: dict = {
        "version": 1, "state": "running", "stage": 1,
        "stage_name": STAGES[0], "done": 0, "total": 0,
        "added": 0, "skipped": 0, "failed": 0,
        "encoder": "", "current": {},
        "started": started, "finished": None, "ts": started,
        "pid": os.getpid(), "batch": batch, "target": target,
        "error": "", "files": [], "notes": [],
    }

    def emit(stage: int = 0, done: int | None = None, total: int | None = None,
             **kw) -> None:
        if stage:
            state["stage"] = stage
            state["stage_name"] = STAGES[stage - 1]
        if done is not None:
            state["done"] = int(done)
        if total is not None:
            state["total"] = int(total)
        state.update(kw)
        state["ts"] = time.time()
        _atomic_json(status_path, state)

    try:
        if ".." in batch.split("/") or "/" in batch or "\\" in batch or not batch:
            raise ValueError("非法批次号")
        if not staging.is_dir():
            raise FileNotFoundError("上传暂存目录不存在")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"读取上传清单失败：{exc}") from exc
        files = manifest.get("files") or []
        if not isinstance(files, list) or not files:
            raise ValueError("上传清单为空")
        total = len(files)
        emit(1, 0, total)

        target_dir = _safe_child(source, target) if target else source
        if target_dir is None:
            raise ValueError("非法目标目录")
        target_dir.mkdir(parents=True, exist_ok=True)
        target_rel_root = target

        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        # 与批量压缩转码工具共用同一并发上限：默认检测到的逻辑核心数取 50%，可手动调高至全部核心
        cores = os.cpu_count() or 1
        workers = max(1, min(cores, args.workers or max(1, cores // 2)))
        state["workers"] = workers
        tcfg = json.loads((project / "tools.json").read_text(encoding="utf-8"))
        image_ext = str(tcfg.get("ImageOutputExt") or ".avif").lower()
        video_ext = str(tcfg.get("VideoOutputExt") or ".venc.mp4").lower()
        if not image_ext.startswith("."):
            image_ext = "." + image_ext
        if not video_ext.startswith("."):
            video_ext = "." + video_ext
        ffprobe = str(project / (cfg.get("video") or {}).get("ffprobe_path", "bin/ffprobe.exe"))

        # ---------------- 1/4 转码（单进程，图片 + 视频分别复用 media_transcode.py）
        import te_metadata as tmd

        t_status = tools / f"upload-transcode-{batch}.json"
        t_jsonl = tools / f"upload-transcode-{batch}.jsonl"
        v_status = tools / f"upload-transcode-vid-{batch}.json"
        v_jsonl = tools / f"upload-transcode-vid-{batch}.jsonl"
        produced: list[dict] = []
        skipped = 0
        failed = 0
        pending_img = 0
        pending_vid = 0

        # 先记录原始文件的拍摄时间：转码产物（AVIF / .venc.mp4）可能丢 EXIF / creation_time。
        orig_ts: dict[str, int] = {}
        for item in files:
            srel = str(item.get("rel") or "").replace("\\", "/").lstrip("/")
            src_staging = _safe_child(staging, srel)
            if src_staging is None or not src_staging.is_file():
                continue
            ts = _source_ts(src_staging, _media_kind(srel), ffprobe)
            if ts:
                orig_ts[srel] = ts

        # 预检：格式浏览器可显示 且 TimeEcho:Transcoded=true 的文件直接原样入库，
        # 从 staging 移出，不进转码流程，避免反复上传/转码。
        for item in files:
            srel = str(item.get("rel") or "").replace("\\", "/").lstrip("/")
            src_staging = _safe_child(staging, srel)
            if src_staging is None or not src_staging.is_file():
                item["_missing"] = True
                continue
            kind = _media_kind(srel)
            item["_kind"] = kind
            probe = ffprobe if kind == "video" else ""
            keep = tmd.is_transcoded_displayable(src_staging, kind, probe)
            ext = video_ext if kind == "video" else image_ext
            out_rel = (target_rel_root + "/" if target_rel_root else "") + (
                srel if keep else str(
                    Path(srel).with_name(Path(srel).stem + ext)).replace("\\", "/"))
            item["_out_rel"] = out_rel
            item["_keep"] = keep
            if not keep:
                if kind == "video":
                    pending_vid += 1
                else:
                    pending_img += 1
                continue
            dst = _safe_child(source, out_rel)
            if dst is None:
                failed += 1
                item["_status"] = {"rel": out_rel, "status": "failed", "error": "非法目标路径"}
            elif dst.is_file() and dst.stat().st_size > 0:
                skipped += 1
                item["_status"] = {"rel": out_rel, "status": "skipped"}
            else:
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src_staging, dst)
                    produced.append({"rel": out_rel, "src_rel": srel, "kind": kind,
                                     "size": dst.stat().st_size,
                                     "orig_ts": orig_ts.get(srel, 0)})
                    item["_status"] = {"rel": out_rel, "status": "kept"}
                except OSError as exc:
                    failed += 1
                    item["_status"] = {"rel": out_rel, "status": "failed",
                                       "error": str(exc)[:120]}
            src_staging.unlink(missing_ok=True)

        base_done = sum(1 for it in files if it.get("_status") is not None)
        emit(1, base_done, total)

        # 顺序：先图片（workers 并发），图片全部结束后再单进程串行处理视频。
        # 这样图片和视频不会同时抢 CPU / 核显，前端绿圈只在视频段出现。
        img_proc: subprocess.Popen | None = None
        vid_proc: subprocess.Popen | None = None
        img_done = 0
        vid_done = 0
        try:
            if pending_img:
                cmd = [
                    sys.executable, "-u", str(project / "media_transcode.py"), "img",
                    str(staging), str(target_dir), "--yes", "--quiet",
                    "--workers", str(workers),
                    "--progress-jsonl", str(t_jsonl),
                    "--progress-status", str(t_status),
                ]
                img_proc = subprocess.Popen(
                    cmd, cwd=str(project), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
                last_img_done = -1
                while img_proc.poll() is None:
                    d = int(_transcode_status(t_status).get("done") or 0)
                    if d != last_img_done:
                        last_img_done = d
                        emit(1, min(base_done + d, max(0, total - 1)), total, current={})
                    time.sleep(0.35)
                out, err = img_proc.communicate()
                if img_proc.returncode != 0:
                    err = (err or out or "").strip()[-600:]
                    raise RuntimeError(f"图片转码脚本退出码 {img_proc.returncode}：{err}")
                img_done = int(_transcode_status(t_status).get("done") or 0)
                emit(1, min(base_done + img_done, max(0, total - 1)), total, current={})

            if pending_vid:
                # 单个 video 进程内部严格串行；--encoder auto 实测当前机器：
                # Intel 核显用 hevc_qsv（无独显也远快于 CPU），硬编失败自动回退 CPU；
                # --stats-period 1 让当前视频的百分比/速度每秒上报。
                cmd = [
                    sys.executable, "-u", str(project / "media_transcode.py"), "video",
                    str(staging), str(target_dir), "--yes", "--quiet",
                    "--encoder", "auto", "--stats-period", "1",
                    "--progress-jsonl", str(v_jsonl),
                    "--progress-status", str(v_status),
                ]
                vid_proc = subprocess.Popen(
                    cmd, cwd=str(project), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
                last_extra = None
                while vid_proc.poll() is None:
                    vp = _transcode_status(v_status)
                    vd = int(vp.get("done") or 0)
                    encoder = _transcode_encoder(v_jsonl)
                    current = vp.get("current") or {}
                    if current:
                        # 当前视频在全部视频中的序号，供前端显示「第 x/y 个」；图片没有单文件进度
                        current = dict(current)
                        vtotal = int(vp.get("total") or 0)
                        if vtotal:
                            current["vno"] = min(vd + 1, vtotal)
                            current["vtotal"] = vtotal
                    extra = (vd, encoder, current.get("pct"), current.get("speed"),
                             current.get("name") or current.get("file"), current.get("vno"))
                    if extra != last_extra:
                        last_extra = extra
                        kw = {}
                        if encoder:
                            kw["encoder"] = encoder
                        if current:
                            kw["current"] = current
                        emit(1, min(base_done + img_done + vd, max(0, total - 1)), total, **kw)
                    time.sleep(0.35)
                out, err = vid_proc.communicate()
                if vid_proc.returncode != 0:
                    err = (err or out or "").strip()[-600:]
                    raise RuntimeError(f"视频转码脚本退出码 {vid_proc.returncode}：{err}")
                vid_done = int(_transcode_status(v_status).get("done") or 0)
                encoder = _transcode_encoder(v_jsonl)
                if encoder:
                    state["encoder"] = encoder
                    state["notes"].append(f"视频编码器：{encoder}")
            # 转码阶段结束立刻清空 current，后续阶段不沿用旧视频百分比
            emit(1, done=min(base_done + img_done + vid_done, total),
                 total=total, current={})
        finally:
            for p in (img_proc, vid_proc):
                if p is not None and p.poll() is None:
                    p.terminate()

        # 按清单核对实际落盘的产物：图片 stem.avif / 视频 stem.venc.mp4
        for idx, item in enumerate(files, 1):
            if item.get("_status") is not None:
                state["files"].append(item["_status"])
                emit(1, idx, total, skipped=skipped, failed=failed)
                continue
            if item.get("_missing"):
                failed += 1
                state["files"].append({"rel": str(item.get("rel") or ""),
                                       "status": "failed", "error": "暂存文件缺失"})
                emit(1, idx, total, skipped=skipped, failed=failed)
                continue
            srel = str(item.get("rel") or "").replace("\\", "/").lstrip("/")
            src_staging = _safe_child(staging, srel)
            out_rel = item["_out_rel"]
            kind = item.get("_kind") or _media_kind(srel)
            target_ext = video_ext if kind == "video" else image_ext
            dst = _safe_child(source, out_rel)
            # 无标记但已经是目标格式（如 .avif）的图片/已命名 .venc.mp4 无需重编码，直接复制。
            if (dst is None or not dst.is_file() or dst.stat().st_size <= 0) \
                    and srel.lower().endswith(target_ext) and src_staging is not None:
                try:
                    dst = _safe_child(source, out_rel)
                    if dst is not None:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(src_staging, dst)
                except OSError:
                    dst = None
            if dst is None or not dst.is_file() or dst.stat().st_size <= 0:
                failed += 1
                state["files"].append({"rel": out_rel, "status": "failed", "error": "转码未生成产物"})
                emit(1, idx, total, skipped=skipped, failed=failed)
                continue
            if item.get("pre_existed"):
                skipped += 1
                state["files"].append({"rel": out_rel, "status": "skipped"})
            else:
                produced.append({"rel": out_rel, "src_rel": srel, "kind": kind,
                                 "size": dst.stat().st_size,
                                 "orig_ts": orig_ts.get(srel, 0)})
                state["files"].append({"rel": out_rel, "status": "transcoded"})
            emit(1, idx, total, skipped=skipped, failed=failed)

        if not produced:
            emit(4, 0, total, skipped=skipped, failed=failed,
                 state="done", finished=time.time(),
                 notes=["没有新增照片（全部已存在或失败）"])
            _cleanup(staging, manifest_path, t_status, t_jsonl, v_status, v_jsonl)
            return 0

        n_prod = len(produced)
        emit(2, 0, n_prod)

        # ---------------- 2/4 缩略图 + EXIF
        import gen_album as ga

        thumb_cfg = cfg.get("thumb") or {}
        video_cfg = cfg.get("video") or {}
        scan_cfg = cfg.get("scan") or {}
        perf_cfg = cfg.get("performance") or {}
        params = {
            "thumb_layout": thumb_cfg.get("layout", "mirror"),
            "thumb_dir_abs": str(cache / "thumbnail"),
            "thumb_size": int(thumb_cfg.get("size", 1024)),
            "thumb_sizing": thumb_cfg.get("sizing", "adaptive"),
            "thumb_min_edge": int(thumb_cfg.get("min_edge", 512)),
            "thumb_max_edge": int(thumb_cfg.get("max_edge", 3000)),
            "target_row_height": int(thumb_cfg.get("target_row_height", 300)),
            "dpr": float(thumb_cfg.get("dpr", 1.5)),
            "thumb_quality": int(thumb_cfg.get("quality", 82)),
            "regen_thumb": False,
            "gps_datum": (cfg.get("exif") or {}).get("gps_datum", "wgs84"),
            "image_max_pixels": int(scan_cfg.get("image_max_pixels", 300_000_000)),
            "codec_threads": int(perf_cfg.get("codec_threads", 1)),
            # 上传允许的视频格式比 config.json 更宽，这里直接对齐，避免 process_file 误判。
            "video_ext": tuple(sorted(VIDEO_EXT)),
            "video_pair_suffixes": tuple(scan_cfg.get("video_pair_suffixes") or [".mp4", ".mov"]),
            "live_stems": set(),
            "need_live_cover": False,
            "video_cover_enabled": bool(video_cfg.get("cover_enabled", True)),
            "video_cover_seek": float(video_cfg.get("cover_seek", 0.4)),
            "ffmpeg_exe": str(project / video_cfg.get("ffmpeg_path", "bin/ffmpeg.exe")),
            "ffprobe_exe": ffprobe,
        }
        # 本批次内部的动态图 stem：同名视频可复用图片封面，不必抽帧。
        # （与库中已有图片配对的情况在阶段 4 持锁时统一处理。）
        pair_suffixes = tuple(scan_cfg.get("video_pair_suffixes") or [".mp4", ".mov"])
        batch_image_stems = {
            os.path.splitext(p["rel"].lower())[0]
            for p in produced if p.get("kind") != "video"
        }
        params["live_stems"] = {
            ga.video_stem(p["rel"], pair_suffixes).lower() for p in produced
            if p.get("kind") == "video"
            and ga.video_stem(p["rel"], pair_suffixes).lower() in batch_image_stems
        }
        # process_file 开头有一处读全局 params 的兜底，这里显式设上以尊重配置。
        ga.params = params

        for idx, p in enumerate(produced, 1):
            abs_path = source / p["rel"]
            res = ga.process_file((str(abs_path), p["rel"], 0, params))
            p["meta"] = res
            if res.get("error"):
                p["error"] = res["error"]
                failed += 1
                state["notes"].append(f"解析失败 {p['rel']}: {res['error']}")
            emit(2, idx, n_prod, failed=failed)

        good = [p for p in produced if not p.get("error") and p.get("meta", {}).get("thumb")]
        if not good:
            raise RuntimeError("所有照片的缩略图或 EXIF 解析均失败")

        # ---------------- 3/4 生成 tag（仅图片，增量分类，模型不可用时跳过不阻断）
        tag_good = [p for p in good if p.get("kind") != "video"]
        emit(3, 0, len(tag_good))
        tag_rels_file = tools / f"upload-rels-{batch}.json"
        tag_done = 0
        if tag_good:
            tag_script = project / "upload_tag.py"
            tag_py = args.classify_python or sys.executable
            tag_rels_file.write_text(json.dumps(
                {p["rel"]: (p["meta"].get("thumb") or (p["rel"] + ".thumb.webp"))
                 for p in tag_good}, ensure_ascii=False), encoding="utf-8")
            if tag_script.is_file():
                tag_cmd = [
                    tag_py, "-u", str(tag_script),
                    "--source", str(source),
                    "--project", str(project),
                    "--rels-file", str(tag_rels_file),
                    "--threads", str(workers),
                ]
                tp = subprocess.run(tag_cmd, cwd=str(project), capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", check=False)
                if tp.returncode == 0:
                    tag_done = len(tag_good)
                else:
                    err = (tp.stderr or tp.stdout or "").strip()
                    if "ModuleNotFoundError" in err:
                        msg = "标签生成跳过：分类依赖未安装（可在工具页在线安装）"
                    elif "模型不存在" in err:
                        msg = "标签生成跳过：分类模型未下载"
                    else:
                        msg = "标签生成跳过：" + (err.splitlines()[-1] if err else "未知错误")[:160]
                    state["notes"].append(msg)
            else:
                state["notes"].append("标签生成跳过：缺少 upload_tag.py")
        else:
            state["notes"].append("标签生成跳过：本次仅含视频")
        emit(3, tag_done, len(tag_good))

        # ---------------- 4/4 写入索引（跨进程锁，一次性追加提交）
        emit(4, 0, len(good))
        live_groups = 0
        with ix_lock.IndexLock(data):
            store = ix.IndexStore(cache, data).load()
            strings = store.strings
            albums_pool = strings.get("albums") or []
            cameras_pool = strings.get("cameras") or []
            if "albums" not in strings:
                strings["albums"] = albums_pool
            if "cameras" not in strings:
                strings["cameras"] = cameras_pool

            # 动态图配对（与 gen_album.py 一致）：视频去掉 .venc.mp4/.h265.mp4/.mp4
            # 等配对后缀后的 stem 若与图片相同，则挂到该图片记录，视频不单独成格。
            # 图片可以是本批新增，也可以是库中已有（先传图后传同名视频）。
            live_video_ids, new_image_live, existing_image_live = plan_live_pairs(
                store, good, pair_suffixes)
            live_groups = len(live_video_ids)

            # 已有图片被本批视频配对：补 LIVE 标志位与 strings 的 liveVideos/durations
            if existing_image_live:
                recs = ix.records_from_buf(store.buf)
                for r in recs:
                    if int(r["id"]) in existing_image_live:
                        r["flags"] = int(r.get("flags") or 0) | 16
                store.buf = b"".join(ix.pack_record(r) for r in recs)
                strings.setdefault("liveVideos", [])
                strings.setdefault("durations", [])
                for i, (vrel, dur) in existing_image_live.items():
                    store._ensure_len(i)
                    strings["liveVideos"][i] = vrel
                    strings["durations"][i] = dur

            used_ids: set[int] = set()
            records: list[dict] = []
            for idx, p in enumerate(good, 1):
                if id(p) in live_video_ids:
                    # 动态图视频已挂到图片上：不单独入库，清掉本批生成的无用封面缩略图
                    t = p.get("meta", {}).get("thumb")
                    if t:
                        tp = _safe_child(cache, t)
                        if tp is not None and tp.is_file():
                            tp.unlink(missing_ok=True)
                    continue
                rid = store.alloc_id(used_ids)
                used_ids.add(rid)
                m = p["meta"]
                rel = p["rel"]
                ts = int(m.get("ts") or p.get("orig_ts") or 0)
                if not ts:
                    try:
                        ts = int((source / rel).stat().st_mtime)
                    except OSError:
                        pass
                parts = rel.split("/")
                album_name = ""
                if len(parts) >= 3 and parts[0] == "albums":
                    album_name = parts[1]
                gps = m.get("gps")
                flags = 0
                if m.get("is_video") or p.get("kind") == "video":
                    flags |= 1
                if gps:
                    flags |= 2
                live_video, live_duration = new_image_live.get(id(p), ("", 0.0))
                if live_video:
                    flags |= 16
                camera = str(m.get("camera") or "").strip()
                rec = {
                    "id": rid,
                    "ts": ts,
                    "tw": int(m.get("tw") or 0),
                    "th": int(m.get("th") or 0),
                    "albumId": _pool_index(albums_pool, album_name),
                    "placeId": 0,
                    "camId": _pool_index(cameras_pool, camera),
                    "thumbId": rid,
                    "size": int(m.get("size") or p.get("size") or 0),
                    "flags": flags,
                    "gps": tuple(gps) if gps else (0.0, 0.0),
                    "name": Path(rel).name,
                    "rel": rel,
                    "thumb": m.get("thumb") or (rel + ".thumb.webp"),
                    "duration": live_duration if live_video else float(m.get("duration") or 0),
                    "liveVideo": live_video,
                    "exif": m.get("exif_detail"),
                }
                records.append(rec)
                p["id"] = rid
                emit(4, idx, len(good))
            store.insert_records(records)
            store.commit()
            added = len(records)

        if live_groups:
            state["notes"].append(f"动态图配对 {live_groups} 组")
        emit(4, len(good), len(good), added=added, state="done", finished=time.time())
        _cleanup(staging, manifest_path, t_status, t_jsonl, v_status, v_jsonl, tag_rels_file)
        return 0
    except Exception as exc:  # noqa: BLE001
        import traceback
        state["error"] = f"{type(exc).__name__}: {exc}"
        state["notes"].append(traceback.format_exc(limit=5).strip()[-800:])
        state["state"] = "error"
        state["finished"] = time.time()
        state["ts"] = time.time()
        try:
            _atomic_json(status_path, state)
        except Exception:  # noqa: BLE001
            pass
        print(state["error"] + "\n" + state["notes"][-1], file=sys.stderr)
        return 1


def _cleanup(*paths: Path) -> None:
    """只在全部成功后清理暂存与中间文件；清理失败不视为上传失败。"""
    for p in paths:
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.is_file():
                p.unlink(missing_ok=True)
        except OSError:  # noqa: BLE001
            pass
    try:
        root = paths[0].parent
        if root.is_dir() and not any(root.iterdir()):
            root.rmdir()
    except OSError:  # noqa: BLE001
        pass


if __name__ == "__main__":
    raise SystemExit(main())
