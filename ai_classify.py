#!/usr/bin/env python3
"""相册 AI 图片分类（多标签 · 增量 · 断点续跑）。

输入是相册已有的缩略图（.cache/thumbnail），不读原图、不联网。
用 SigLIP ONNX 双塔模型做 zero-shot，每个标签独立打分、独立过阈值，
一张图可以同时命中多个标签。

结果分两部分，都落在相册的持久目录 .albumdata/ai-classify/：
  done.jsonl        已完成清单（每行一个 rel，含命中的 tags），追加写、逐条 flush。
                    这是"哪些图片已分类"的唯一真相；重启后读它跳过已完成。
  lists/<tag>.list  每个标签一个文件，内容是该标签所有图片的相对路径。
                    由 done.jsonl 派生，启动时重建一次以修复中途强杀留下的半行。

进度通过 --progress-jsonl / --status 写文件，供 serve.py 网页工具轮询。

默认只读：不改文件名、不动原图、不写 .albumdata 以外的地方。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from classify_engine.model_adapter import OnnxEmbeddingAdapter, l2_normalize  # noqa: E402


def _atomic_json(path: Path, obj) -> None:
    """原子写状态文件。

    Windows 下网页轮询可能正好打开着目标文件，此时 os.replace 会偶发
    WinError 5 / 32。分类是长时间任务，不能因为一次读竞争就整个退出，
    所以这里带短重试；临时文件名带 pid+时间戳，避免和别的写入者撞车。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(obj, ensure_ascii=False, indent=2)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    last_error: OSError | None = None
    for _ in range(40):
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
            return
        except PermissionError as exc:  # WinError 5 / 32 都是文件被短暂占用
            last_error = exc
            time.sleep(0.05)
    if last_error:
        raise last_error


def _emit_event(path: Path | None, event: dict) -> None:
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _read_ledger(path: Path) -> dict[str, dict]:
    """读已完成清单；坏行（强杀留下的半行）跳过。返回 rel -> record。"""
    done: dict[str, dict] = {}
    if not path.is_file():
        return done
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                rel = rec.get("rel")
                if rel:
                    done[rel] = rec
            except (ValueError, TypeError):
                continue
    return done


def _rebuild_lists(lists_dir: Path, done: dict[str, dict], tag_ids: list[str]) -> None:
    """从清单重建每个标签的 .list，保证强杀后列表与清单一致。"""
    lists_dir.mkdir(parents=True, exist_ok=True)
    buckets: dict[str, list[str]] = {tid: [] for tid in tag_ids}
    for rel, rec in done.items():
        for tid in rec.get("tags") or []:
            if tid in buckets:
                buckets[tid].append(rel)
    for tid, rels in buckets.items():
        rels.sort()
        target = lists_dir / f"{tid}.list"
        target.write_text("\n".join(rels) + ("\n" if rels else ""), encoding="utf-8")


def _build_work(source: Path) -> tuple[list[tuple[str, str]], int]:
    """返回 [(rel, thumb_rel)]，以及因缺缩略图跳过的数量。

    用 layout.bin 的有效 id 取 strings.json 的 paths/thumbs，避免数组空槽。
    """
    cache = source / ".cache"
    strings = json.loads((cache / "strings.json").read_text(encoding="utf-8"))
    paths = strings.get("paths") or []
    thumbs = strings.get("thumbs") or []

    buf = (cache / "layout.bin").read_bytes()
    rec_size = 40
    work: list[tuple[str, str]] = []
    missing = 0
    thumb_dir = cache / "thumbnail"
    for offset in range(0, len(buf) - rec_size + 1, rec_size):
        rid = int.from_bytes(buf[offset:offset + 4], "little")
        if rid >= len(paths) or rid >= len(thumbs):
            missing += 1
            continue
        rel = paths[rid]
        thumb_rel = thumbs[rid]
        if not rel or not thumb_rel:
            missing += 1
            continue
        if not (thumb_dir / thumb_rel).is_file():
            missing += 1
            continue
        work.append((rel, thumb_rel))
    return work, missing


def _sigmoid(values):
    values = np.asarray(values, dtype=np.float32)
    return 1.0 / (1.0 + np.exp(-np.clip(values, -30.0, 30.0)))


def main() -> int:
    ap = argparse.ArgumentParser(description="相册 AI 图片分类（多标签 · 增量）")
    ap.add_argument("--source", required=True, help="相册源目录（含 .cache / .albumdata）")
    ap.add_argument("--tags", default=str(HERE / "tags.json"), help="标签配置 tags.json")
    ap.add_argument("--model-dir", default="", help="ONNX 模型目录；留空则自动探测")
    ap.add_argument("--out-dir", default="", help="结果目录；留空为 <source>/.albumdata/ai-classify")
    ap.add_argument("--progress-jsonl", default="", help="进度事件 JSONL")
    ap.add_argument("--status", default="", help="状态 JSON")
    ap.add_argument("--full", action="store_true", help="忽略已完成清单，从头全量分类")
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                    help="ONNX intra_op 线程数；默认取逻辑核心数的一半，0=用满所有核心")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 张（冒烟测试用）")
    args = ap.parse_args()

    source = Path(args.source).resolve()
    status_path = Path(args.status).resolve() if args.status else None
    events_path = Path(args.progress_jsonl).resolve() if args.progress_jsonl else None
    out_dir = Path(args.out_dir).resolve() if args.out_dir else source / ".albumdata" / "ai-classify"
    lists_dir = out_dir / "lists"
    ledger_path = out_dir / "done.jsonl"
    started = time.time()

    def status(state: str, stage: str, **kw) -> None:
        obj = {
            "version": 1, "state": state, "stage": stage,
            "ts": time.time(),  # 供服务端判断脚本是否仍在写快照（服务重启后也能认领）
            "started": started, "finished": None, "pid": os.getpid(),
            "source": str(source), "full": bool(args.full),
        }
        obj.update(kw)
        if status_path:
            _atomic_json(status_path, obj)

    try:
        cfg = json.loads(Path(args.tags).read_text(encoding="utf-8"))
        cls_cfg = cfg.get("classification") or {}
        all_tags = [t for t in (cfg.get("tags") or []) if t.get("enabled", True)]
    except Exception as exc:  # noqa: BLE001
        status("error", "配置错误", message=f"读取 tags.json 失败：{exc}", failed=1)
        print(f"[错误] 读取 tags.json 失败：{exc}", file=sys.stderr)
        return 2

    tag_ids = [str(t["id"]) for t in all_tags]
    default_threshold = float(cls_cfg.get("default_threshold", 0.002))
    per_tag_threshold = {}
    for t in all_tags:
        if "threshold" in t:
            per_tag_threshold[str(t["id"])] = float(t["threshold"])

    # 模型目录：显式 > 相册 models > ImageClassifier 恢复出的 models
    if args.model_dir:
        model_dir = Path(args.model_dir)
    else:
        candidates = [
            HERE / "models" / "siglip2-b16",
            HERE.parent / "ImageClassifier" / "models" / "siglip2-b16",
        ]
        model_dir = next((c for c in candidates if (c / "meta.json").is_file()), candidates[0])

    if not (model_dir / "meta.json").is_file():
        msg = (f"模型不存在：{model_dir}。请先在程序目录同级的 ImageClassifier 恢复模型，"
               f"或用 --model-dir 指定模型目录。")
        status("error", "模型缺失", message=msg, failed=1)
        print(f"[错误] {msg}", file=sys.stderr)
        return 3

    if events_path:
        try:
            events_path.write_text("", encoding="utf-8")
        except OSError:
            pass

    status("running", "扫描缩略图", done=0, cached=0, failed=0, total=0,
           progress=0, message="正在扫描缩略图…")
    try:
        work, missing = _build_work(source)
    except Exception as exc:  # noqa: BLE001
        status("error", "扫描失败", message=f"扫描缩略图失败：{exc}", failed=1)
        print(f"[错误] 扫描失败：{exc}", file=sys.stderr)
        return 4

    total = len(work)
    _emit_event(events_path, {"stage": "scan", "status": "info",
                              "message": f"扫描到 {total} 张缩略图，跳过 {missing} 个无效项"})

    out_dir.mkdir(parents=True, exist_ok=True)
    done: dict[str, dict] = {}
    if args.full:
        ledger_path.write_text("", encoding="utf-8")
        for tid in tag_ids:
            (lists_dir / f"{tid}.list").write_text("", encoding="utf-8")
    else:
        done = _read_ledger(ledger_path)
        _rebuild_lists(lists_dir, done, tag_ids)

    cached = len(done)
    pending = [item for item in work if item[0] not in done]
    if args.limit > 0:
        pending = pending[:args.limit]

    status("running", "加载模型", done=0, cached=cached, failed=0, total=total,
           progress=cached, message=f"已分类 {cached} 张，待分类 {len(pending)} 张")
    try:
        adapter = OnnxEmbeddingAdapter(str(model_dir), batch_size=max(1, args.batch_size),
                                       threads=max(0, args.threads))
        # 一次性编码所有 prompt，按标签分组。
        prompt_texts: list[str] = []
        spans: list[tuple[str, int, int]] = []
        for t in all_tags:
            start = len(prompt_texts)
            prompt_texts.extend(str(p) for p in (t.get("prompts") or []))
            spans.append((str(t["id"]), start, len(prompt_texts)))
        if not prompt_texts:
            raise ValueError("tags.json 里没有任何 prompt")
        text_emb = l2_normalize(adapter.encode_texts(prompt_texts))
        scale = adapter.logit_scale
        bias = adapter.logit_bias
    except Exception as exc:  # noqa: BLE001
        status("error", "模型加载失败", message=f"加载模型失败：{exc}", failed=1)
        print(f"[错误] 加载模型失败：{exc}", file=sys.stderr)
        return 5

    status("running", "分类中", done=0, cached=cached, failed=0, total=total,
           progress=cached, message=f"共 {len(pending)} 张待分类")
    _emit_event(events_path, {"stage": "classify", "status": "info",
                              "message": f"模型已加载：{adapter.name}，{len(tag_ids)} 个标签"})

    done_count = 0
    failed_count = 0
    batch_size = max(1, args.batch_size)
    ledger_fh = open(ledger_path, "a", encoding="utf-8")
    list_fhs = {tid: open(lists_dir / f"{tid}.list", "a", encoding="utf-8") for tid in tag_ids}

    try:
        for start in range(0, len(pending), batch_size):
            chunk = pending[start:start + batch_size]
            thumb_abs = [str(source / ".cache" / "thumbnail" / t) for _, t in chunk]
            embeds, ok, errors = adapter.encode_images(thumb_abs)
            for i, (rel, _thumb) in enumerate(chunk):
                if not ok[i]:
                    failed_count += 1
                    _emit_event(events_path, {"stage": "classify", "status": "failed",
                                              "file": rel, "message": (errors.get(i) or "解码失败")[:160]})
                    continue
                logits = (embeds[i:i + 1] @ text_emb.T) * scale + bias
                probs = _sigmoid(logits)[0]
                hit: list[str] = []
                scores: dict[str, float] = {}
                for tid, s, e in spans:
                    best = float(np.max(probs[s:e]))
                    scores[tid] = round(best, 6)
                    if best >= per_tag_threshold.get(tid, default_threshold):
                        hit.append(tid)
                rec = {"rel": rel, "tags": hit, "scores": scores, "ts": int(time.time())}
                ledger_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                ledger_fh.flush()
                for tid in hit:
                    list_fhs[tid].write(rel + "\n")
                    list_fhs[tid].flush()
                done[rel] = rec
                done_count += 1
                _emit_event(events_path, {"stage": "classify", "status": "done",
                                          "file": rel, "message": ",".join(hit) or "无标签"})
            elapsed = max(0.001, time.time() - started)
            speed = done_count / elapsed
            eta = (len(pending) - done_count) / speed if speed else 0.0
            status("running", "分类中", done=done_count, cached=cached, failed=failed_count,
                   total=total, progress=cached + done_count, speed=speed, eta=eta,
                   message=f"已分类 {done_count}/{len(pending)}")
    finally:
        for fh in list_fhs.values():
            fh.close()
        ledger_fh.close()

    # 收尾再重建一次列表，保证与清单完全一致。
    _rebuild_lists(lists_dir, done, tag_ids)
    finished = time.time()
    _emit_event(events_path, {"stage": "done", "status": "done",
                              "message": f"分类完成：新增 {done_count} 张，失败 {failed_count} 张"})
    status("done", "完成", done=done_count, cached=cached, failed=failed_count,
           total=total, progress=cached + done_count, finished=finished,
           speed=done_count / max(0.001, finished - started), eta=0.0,
           message=f"分类完成：新增 {done_count} 张，失败 {failed_count} 张")
    print(f"完成：新增 {done_count} 张，复用 {cached} 张，失败 {failed_count} 张，"
          f"结果目录 {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
