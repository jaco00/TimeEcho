"""在线安装 AI 图片分类的运行依赖（不需要 torch）。

设计要点：
- 必须用「启动服务的那个 Python」运行本脚本（sys.executable），装到正确环境；
- 先用 pip 生成安装计划（--dry-run --report），拿到全部传递依赖及 wheel URL；
- 自己逐个下载 wheel，实时上报「当前包名 / 下载速度 / 百分比 / 第几个」到 status JSON
  与 progress JSONL，供网页精确显示；
- 下载完成后用 pip install --no-index --find-links 从本地 wheel 离线安装，避免二次联网；
- wheel 缓存在 .cache/tools/deps-wheels，重跑会复用，pip 缓存也生效。

用法：
  python install_runtime.py --status <status.json> --progress <events.jsonl> [--index-url URL]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

# tokenizers 必须 <1.0：1.0 移除了 enable_truncation/enable_padding，
# 会把适配器逼到 transformers 兜底（未安装）而失败。0.23.3 的 cp310-abi3 wheel 兼容 3.13。
PKGS = ["numpy", "Pillow", "onnxruntime", "tokenizers<1.0"]
UA = "pa-runtime-installer/1.0"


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


def venv_python(here: Path) -> Path:
    """分类依赖装在项目自己的 .venv 里，不污染系统 Python、也不依赖外部目录。"""
    return here / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_venv(here: Path) -> Path:
    """确保项目内 .venv 存在，返回其解释器路径。"""
    py = venv_python(here)
    if py.is_file():
        return py
    if sys.version_info >= (3, 14):
        raise RuntimeError(
            "onnxruntime 尚无 Python 3.14+ 的 wheel；请用 Python 3.10–3.13 启动服务后重试安装依赖")
    subprocess.run([sys.executable, "-m", "venv", str(here / ".venv")], check=True, timeout=300)
    if not py.is_file():
        raise RuntimeError("创建项目内 .venv 失败")
    return py


def build_plan(index_url: str, py: Path) -> list[dict]:
    """用 pip 生成安装计划，返回 [{name, version, url, filename}]。"""
    with tempfile.TemporaryDirectory() as td:
        report = Path(td) / "report.json"
        cmd = [str(py), "-m", "pip", "install", "--dry-run",
               "--quiet", "--report", str(report)]
        if index_url:
            cmd += ["--index-url", index_url]
        cmd += PKGS
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE, timeout=600)
        data = json.loads(report.read_text(encoding="utf-8"))
    out = []
    for item in data.get("install", []):
        meta = item.get("metadata") or {}
        dl = item.get("download_info") or {}
        url = dl.get("url") or ""
        if not url:
            continue
        filename = url.split("?")[0].rsplit("/", 1)[-1]
        out.append({"name": meta.get("name", "?"), "version": meta.get("version", ""),
                    "url": url, "filename": filename,
                    "sha256": (dl.get("archive_info") or {}).get("hashes", {}).get("sha256", "")})
    return out


def download_one(url: str, dst: Path, progress_cb) -> None:
    """下载单个 wheel，按块回调 (downloaded_bytes, total_bytes, instant_speed)。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    tmp = dst.with_suffix(dst.suffix + ".part")
    start = time.time()
    last_t = start
    last_b = 0
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            t = time.time()
            dt = t - last_t
            if dt >= 0.2:
                speed = (done - last_b) / dt
                progress_cb(done, total, speed)
                last_t, last_b = t, done
        progress_cb(done, total, (done - last_b) / max(0.001, time.time() - last_t))
    os.replace(tmp, dst)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", required=True)
    ap.add_argument("--progress", required=True)
    ap.add_argument("--index-url", default="")
    ap.add_argument("--cache", default="")
    args = ap.parse_args()

    status_path = Path(args.status)
    events = Path(args.progress)
    here = Path(__file__).resolve().parent
    cache = Path(args.cache) if args.cache else here / ".cache" / "tools" / "deps-wheels"
    cache.mkdir(parents=True, exist_ok=True)
    events.write_text("", encoding="utf-8")

    started = now()
    write_status(status_path, state="running", stage="生成安装计划",
                 current="", percent=0, speed=0, done=0, total=0,
                 message="正在解析依赖…", started=started, finished=None, error="")
    emit(events, "stage", stage="生成安装计划")

    try:
        py = ensure_venv(here)
        plan = build_plan(args.index_url, py)
    except Exception as exc:
        msg = f"生成安装计划失败：{exc}"
        write_status(status_path, state="error", stage="失败", message=msg,
                     error=str(exc), finished=now())
        emit(events, "error", message=msg)
        return 2

    total = len(plan)
    write_status(status_path, total=total, stage="下载依赖",
                 message=f"共 {total} 个包", done=0)
    emit(events, "plan", total=total,
         packages=[f"{p['name']}=={p['version']}" for p in plan])

    downloaded = 0
    for i, pkg in enumerate(plan, 1):
        dst = cache / pkg["filename"]
        label = f"{pkg['name']}=={pkg['version']}"
        write_status(status_path, stage="下载依赖", current=label, index=i,
                     message=f"下载 {label}（{i}/{total}）", speed=0,
                     file_percent=0)
        emit(events, "file_start", index=i, total=total, name=label,
             filename=pkg["filename"])

        def cb(done_b: int, total_b: int, speed: float, _label=label) -> None:
            pct = int(done_b * 100 / total_b) if total_b else 0
            write_status(status_path, current=_label, file_percent=pct,
                         speed=round(speed, 1), speed_text=human_speed(speed),
                         bytes_done=done_b, bytes_total=total_b)

        if dst.is_file() and dst.stat().st_size > 0:
            emit(events, "file_skip", name=label, filename=pkg["filename"])
        else:
            try:
                download_one(pkg["url"], dst, cb)
            except Exception as exc:
                msg = f"下载 {label} 失败：{exc}"
                write_status(status_path, state="error", stage="失败", message=msg,
                             error=str(exc), finished=now())
                emit(events, "error", message=msg)
                return 3
        downloaded += 1
        overall = int(downloaded * 100 / total)
        write_status(status_path, done=downloaded, percent=overall,
                     file_percent=100, speed=0)
        emit(events, "file_done", index=i, total=total, name=label, overall=overall)

    # 离线安装
    write_status(status_path, stage="安装依赖", current="", file_percent=100,
                 speed=0, message="正在安装…", percent=100)
    emit(events, "stage", stage="安装依赖")
    cmd = [str(py), "-m", "pip", "install", "--no-index",
           "--find-links", str(cache)] + PKGS
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=900)
        output = proc.stdout.decode("utf-8", "replace")
    except Exception as exc:
        msg = f"安装失败：{exc}"
        write_status(status_path, state="error", stage="失败", message=msg,
                     error=str(exc), finished=now())
        emit(events, "error", message=msg)
        return 4
    if proc.returncode != 0:
        msg = "安装失败：" + output[-800:]
        write_status(status_path, state="error", stage="失败", message=msg,
                     error=output[-800:], finished=now())
        emit(events, "error", message=msg)
        return 5

    # 校验
    probe = subprocess.run(
        [str(py), "-c", "import numpy,PIL,onnxruntime,tokenizers; print('ok')"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if probe.returncode != 0:
        msg = "安装后校验失败：" + probe.stdout.decode("utf-8", "replace")[-500:]
        write_status(status_path, state="error", stage="失败", message=msg,
                     error=msg, finished=now())
        emit(events, "error", message=msg)
        return 6

    write_status(status_path, state="done", stage="完成", current="", percent=100,
                 file_percent=100, speed=0, message="依赖安装完成", finished=now(), error="")
    emit(events, "done", message="依赖安装完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
