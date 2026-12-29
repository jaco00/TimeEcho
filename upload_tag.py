#!/usr/bin/env python3
"""上传流水线 3/4 阶段：对新入库的 rel 做增量 SigLIP2 多标签分类。

用带 onnxruntime / numpy / tokenizers 的解释器运行（与 ai_classify.py 同一套环境）。
复用 classify_engine 与 ai_classify 的分类规则，结果追加到
.albumdata/ai-classify/done.jsonl 与 lists/<tag>.list，不重写历史清单。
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
from ai_classify import _read_ledger, _sigmoid  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="上传照片增量分类")
    ap.add_argument("--source", required=True)
    ap.add_argument("--project", default=str(HERE))
    ap.add_argument("--rels-file", required=True)
    ap.add_argument("--threads", type=int, default=0,
                    help="ONNX 推理线程数（默认 CPU 核心数一半，上传时按 workers 限制）")
    args = ap.parse_args()

    source = Path(args.source).resolve()
    project = Path(args.project).resolve()
    out_dir = source / ".albumdata" / "ai-classify"
    lists_dir = out_dir / "lists"
    ledger_path = out_dir / "done.jsonl"
    thumb_dir = source / ".cache" / "thumbnail"

    cfg = json.loads((project / "tags.json").read_text(encoding="utf-8"))
    cls_cfg = cfg.get("classification") or {}
    all_tags = [t for t in (cfg.get("tags") or []) if t.get("enabled", True)]
    tag_ids = [str(t["id"]) for t in all_tags]
    default_threshold = float(cls_cfg.get("default_threshold", 0.002))
    per_tag_threshold = {
        str(t["id"]): float(t["threshold"]) for t in all_tags if "threshold" in t
    }
    raw = json.loads(Path(args.rels_file).read_text(encoding="utf-8"))
    # 上传的 rel 在第 4 阶段才写入 strings.json，因此这里必须由上传流水线直接传
    # {rel: thumb_rel} 映射（兼容旧的纯 rel 列表），不能依赖尚未提交的索引。
    if isinstance(raw, dict):
        pairs = [(str(r), str(th)) for r, th in raw.items() if r and th]
    else:
        pairs = [(str(r), str(r) + ".thumb.webp") for r in (raw or []) if r]

    model_dir = project / "models" / "siglip2-b16"
    if not (model_dir / "meta.json").is_file():
        print(f"模型不存在：{model_dir}", file=sys.stderr)
        return 3

    done = _read_ledger(ledger_path)
    pending = [(r, th) for r, th in pairs
               if r not in done and (thumb_dir / th).is_file()]
    if not pending:
        return 0

    threads = args.threads or max(1, (os.cpu_count() or 2) // 2)
    adapter = OnnxEmbeddingAdapter(str(model_dir), batch_size=1,
                                   threads=max(1, min(os.cpu_count() or 1, threads)))
    prompt_texts: list[str] = []
    spans: list[tuple[str, int, int]] = []
    for t in all_tags:
        start = len(prompt_texts)
        prompt_texts.extend(str(p) for p in (t.get("prompts") or []))
        spans.append((str(t["id"]), start, len(prompt_texts)))
    if not prompt_texts:
        return 4
    text_emb = l2_normalize(adapter.encode_texts(prompt_texts))
    scale = adapter.logit_scale
    bias = adapter.logit_bias

    out_dir.mkdir(parents=True, exist_ok=True)
    lists_dir.mkdir(parents=True, exist_ok=True)
    ledger_fh = open(ledger_path, "a", encoding="utf-8")
    list_fhs = {tid: open(lists_dir / f"{tid}.list", "a", encoding="utf-8") for tid in tag_ids}
    ok = 0
    try:
        for rel, thumb_rel in pending:
            embeds, flags, _errors = adapter.encode_images([str(thumb_dir / thumb_rel)])
            if not flags[0]:
                continue
            logits = (embeds[0:1] @ text_emb.T) * scale + bias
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
                if tid in list_fhs:
                    list_fhs[tid].write(rel + "\n")
                    list_fhs[tid].flush()
            ok += 1
    finally:
        ledger_fh.close()
        for fh in list_fhs.values():
            fh.close()
    print(json.dumps({"ok": ok, "pending": len(pending)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
