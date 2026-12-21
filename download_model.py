"""在线下载现成的 SigLIP2 ONNX 模型（不需要 torch / 不需要导出）。

模型源：hf-mirror 上 aynad/siglip2-base-excavate（Immich 导出的 fp16 精简版，
与 Immich 原版 cosine 相似度 0.999999，体积约一半）。下载三个文件：
  visual/model.onnx   ~177MB
  textual/model.onnx  ~515MB
  textual/tokenizer.json ~33MB
下载后按本适配器约定生成 meta.json（输入输出名、letterbox 预处理、logit 值）。

支持断点续传：未完成的 .part 文件用 HTTP Range 续传；已完成文件校验大小跳过。
逐文件上报「当前文件 / 下载速度 / 百分比」，供网页显示。

用法：
  python download_model.py --status <status.json> --progress <events.jsonl>
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.request
from pathlib import Path

BASE = "https://hf-mirror.com/aynad/siglip2-base-excavate/resolve/main"
FILES = [
    {"key": "visual", "url": f"{BASE}/visual/model.onnx", "dest": "image_encoder.onnx"},
    {"key": "textual", "url": f"{BASE}/textual/model.onnx", "dest": "text_encoder.onnx"},
    {"key": "tokenizer", "url": f"{BASE}/textual/tokenizer.json", "dest": "tokenizer.json"},
]
UA = "pa-model-downloader/1.0"

# 与 classify_engine 适配器约定一致。现成 Immich 导出的张量名：
#   visual: input=image(float32[1,3,224,224]) output=embedding(float32[1,768])
#   textual: input=input(int32[1,64]) output=embedding(float32[1,768])
# 预处理与 logit 值沿用本项目调好的参数（同 webli 权重）。
META = {
    "arch": "openclip_siglip2",
    "source_model_id": "ViT-B-16-SigLIP2__webli",
    "image_model": "image_encoder.onnx",
    "text_model": "text_encoder.onnx",
    "image_input": "image",
    "image_output": "embedding",
    "text_inputs": ["text"],
    "text_output": "embedding",
    "text_input_dtype": "int32",
    "max_length": 64,
    "eos_token_id": 1,
    "pad_token_id": 0,
    "tokenizer_file": "tokenizer.json",
    "embedding_dim": 768,
    "logit_scale": 112.66889953613281,
    "logit_bias": -16.771724700927734,
    # 现成 Immich 导出用「拉伸到 224×224（不保比例）」+ (x-0.5)/0.5 归一化，
    # 必须和模型训练方式一致，否则分类不准。原项目 letterbox 是针对它自己的导出。
    "preprocess": {
        "size": 224,
        "resize_mode": "stretch",
        "mean": [0.5, 0.5, 0.5],
        "std": [0.5, 0.5, 0.5],
        "resample": "bicubic",
    },
}


def now() -> float:
    return time.time()


def write_status(path: Path, **kw) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "ts": now()}
    try:
        if path.is_file():
            data.update(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        pass
    data.update(kw)
    payload = json.dumps(data, ensure_ascii=False)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    last_error: OSError | None = None
    for _ in range(40):
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
            return
        except PermissionError as exc:  # Windows 页面轮询读文件时偶发占用
            last_error = exc
            time.sleep(0.05)
    if last_error:
        raise last_error


def emit(events: Path, event: str, **kw) -> None:
    events.parent.mkdir(parents=True, exist_ok=True)
    rec = {"event": event, "ts": now()}
    rec.update(kw)
    with open(events, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def human_speed(bps: float) -> str:
    if bps >= 1024 * 1024:
        return f"{bps/1024/1024:.1f} MB/s"
    return f"{bps/1024:.0f} KB/s"


def head_size(url: str, ctx: ssl.SSLContext) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
        return int(r.headers.get("Content-Length") or 0)


def download_resume(url: str, dst: Path, expected: int, ctx: ssl.SSLContext, cb) -> None:
    """带断点续传的下载；cb(done, total, speed)。"""
    tmp = dst.with_suffix(dst.suffix + ".part")
    have = tmp.stat().st_size if tmp.is_file() else 0
    if have > expected:
        have = 0
    headers = {"User-Agent": UA}
    if have > 0:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    last_t = now()
    last_b = have
    with urllib.request.urlopen(req, timeout=180, context=ctx) as resp, open(tmp, "ab") as fh:
        total = expected or (have + int(resp.headers.get("Content-Length") or 0))
        done = have
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            t = now()
            if t - last_t >= 0.2:
                speed = (done - last_b) / (t - last_t)
                cb(done, total, speed)
                last_t, last_b = t, done
        cb(done, total, (done - last_b) / max(0.001, now() - last_t))
    if expected and done < expected:
        raise RuntimeError(f"下载不完整：{done}/{expected}")
    os.replace(tmp, dst)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", required=True)
    ap.add_argument("--progress", required=True)
    ap.add_argument("--model-dir", default="")
    args = ap.parse_args()

    status_path = Path(args.status)
    events = Path(args.progress)
    here = Path(__file__).resolve().parent
    model_dir = Path(args.model_dir) if args.model_dir else here / "models" / "siglip2-b16"
    model_dir.mkdir(parents=True, exist_ok=True)
    events.write_text("", encoding="utf-8")
    ctx = ssl.create_default_context()

    started = now()
    write_status(status_path, state="running", stage="探测文件",
                 current="", percent=0, file_percent=0, speed=0,
                 done=0, total=len(FILES), message="正在连接下载源…",
                 started=started, finished=None, error="")
    emit(events, "stage", stage="探测文件")

    # 先探测三个文件大小
    sizes = {}
    for f in FILES:
        try:
            sizes[f["key"]] = head_size(f["url"], ctx)
        except Exception as exc:
            msg = f"连接下载源失败：{exc}"
            write_status(status_path, state="error", stage="失败", message=msg,
                         error=str(exc), finished=now())
            emit(events, "error", message=msg)
            return 2

    total_bytes = sum(sizes.values())
    write_status(status_path, stage="下载模型", totalBytes=total_bytes,
                 message=f"共 {len(FILES)} 个文件，{total_bytes/1024/1024:.0f} MB")
    emit(events, "plan", total=len(FILES), totalBytes=total_bytes,
         files=[{"key": f["key"], "name": f["dest"], "bytes": sizes[f["key"]]} for f in FILES])

    done_bytes = 0
    for i, f in enumerate(FILES, 1):
        dst = model_dir / f["dest"]
        size = sizes[f["key"]]
        label = f["dest"]
        write_status(status_path, stage="下载模型", current=label, index=i,
                     file_percent=0, speed=0, message=f"下载 {label}（{i}/{len(FILES)}）")
        emit(events, "file_start", index=i, total=len(FILES), name=label, bytes=size)

        def cb(d: int, t: int, s: float, _label=label) -> None:
            pct = int(d * 100 / t) if t else 0
            write_status(status_path, current=_label, file_percent=pct,
                         speed=round(s, 1), speed_text=human_speed(s),
                         bytes_done=d, bytes_total=t)

        if dst.is_file() and (not size or dst.stat().st_size == size):
            emit(events, "file_skip", name=label)
        else:
            try:
                download_resume(f["url"], dst, size, ctx, cb)
            except Exception as exc:
                msg = f"下载 {label} 失败：{exc}"
                write_status(status_path, state="error", stage="失败", message=msg,
                             error=str(exc), finished=now())
                emit(events, "error", message=msg)
                return 3
        done_bytes += size
        overall = int(done_bytes * 100 / total_bytes) if total_bytes else int(i * 100 / len(FILES))
        write_status(status_path, percent=overall, file_percent=100, speed=0)
        emit(events, "file_done", index=i, total=len(FILES), name=label, overall=overall)

    # 写 meta.json
    (model_dir / "meta.json").write_text(
        json.dumps(META, ensure_ascii=False, indent=2), encoding="utf-8")
    emit(events, "stage", stage="校验")

    # 校验文件齐全
    need = ["image_encoder.onnx", "text_encoder.onnx", "tokenizer.json", "meta.json"]
    missing = [n for n in need if not (model_dir / n).is_file()]
    if missing:
        msg = "模型文件缺失：" + ", ".join(missing)
        write_status(status_path, state="error", stage="失败", message=msg,
                     error=msg, finished=now())
        emit(events, "error", message=msg)
        return 4

    write_status(status_path, state="done", stage="完成", current="", percent=100,
                 file_percent=100, speed=0, message="模型下载完成", finished=now(), error="")
    emit(events, "done", message="模型下载完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
