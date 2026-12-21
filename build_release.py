"""打包 TimeEcho 为 Windows x64 release zip：工具全部内置，用户解压即用。

默认从项目自身收集源码 + site/ + bin/ 工具，按规则排除隐私/可重建数据。
ffmpeg/ffprobe 可用 --ffmpeg-src 指定目录（例如刚下载的 BtbN 9.0.3），
不传则用项目 bin/ 里现有的 exe。

用法：
  python build_release.py                            # 直接打包到上级目录
  python build_release.py --dry-run                  # 只列清单，不生成 zip
  python build_release.py --ffmpeg-src D:/some/dir   # 该目录需含 ffmpeg.exe/ffprobe.exe
  python build_release.py --out D:/TimeEcho-xxx.zip
"""

from __future__ import annotations

import argparse
import os
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 整目录排除（相对项目根）
SKIP_DIRS = {
    ".git", ".cache", ".albumdata", "models", "__pycache__",
    "site/maps.bak", "site/.preview",
}
# 整文件排除（相对项目根）
SKIP_FILES = {
    "config.json", "serve_state.json", "admin.json",
}
# 后缀排除
SKIP_SUFFIX = {".log", ".pyc", ".pyo"}
# bin/ 内排除（不需要分发）
BIN_SKIP = {"ffplay.exe", "setup-bin.manifest.json"}

TOP = "TimeEcho"


def should_skip_dir(rel: str) -> bool:
    return rel in SKIP_DIRS or any(rel.startswith(d + "/") for d in SKIP_DIRS)


def collect(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirs = []
        for d in dirnames:
            sub = (Path(dirpath) / d).relative_to(root).as_posix()
            if not should_skip_dir(sub):
                dirs.append(d)
        dirnames[:] = dirs
        for fn in filenames:
            p = Path(dirpath) / fn
            rel = p.relative_to(root).as_posix()
            if rel in SKIP_FILES or p.suffix.lower() in SKIP_SUFFIX:
                continue
            if rel.startswith("bin/") and fn in BIN_SKIP:
                continue
            yield rel, p, p.stat().st_size


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打包 TimeEcho Windows x64 release zip")
    ap.add_argument("--out", default=str(ROOT.parent / "TimeEcho-windows-x64.zip"),
                    help="输出 zip 路径")
    ap.add_argument("--ffmpeg-src", default="", help="含 ffmpeg.exe/ffprobe.exe 的目录（可选）")
    ap.add_argument("--dry-run", action="store_true", help="只列文件清单，不生成 zip")
    args = ap.parse_args(argv)

    out = Path(args.out).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_src = Path(args.ffmpeg_src).expanduser().resolve() if args.ffmpeg_src else None

    files = list(collect(ROOT))
    # 若指定外部 ffmpeg 源，替换 zip 内这两个文件
    override = {}
    if ffmpeg_src:
        for exe in ("ffmpeg.exe", "ffprobe.exe"):
            src = ffmpeg_src / exe
            if not src.is_file():
                print(f"错误：--ffmpeg-src 目录缺少 {src}")
                return 2
            override[f"bin/{exe}"] = (src, src.stat().st_size)

    total = sum(override.get(rel, (p, size))[1] for rel, p, size in files)
    print(f"打包 {len(files)} 个文件，约 {total / 1024 / 1024:.0f} MB → {out}")

    if args.dry_run:
        for rel, _, size in files:
            print(f"  {size / 1024 / 1024:8.2f} MB  {rel}")
        print(f"覆盖 ffmpeg：{ffmpeg_src or '(用项目 bin/ 现有文件)'}")
        return 0

    t = time.time()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for i, (rel, path, size) in enumerate(files, 1):
            src, _ = override.get(rel, (path, size))
            zf.write(src, f"{TOP}/{rel}")
            if i % 20 == 0 or i == len(files):
                done = sum(override.get(r, (p, s))[1] for r, p, s in files[:i])
                pct = done * 100 / total if total else 0
                print(f"\r  压缩 {i}/{len(files)}  {pct:5.1f}%", end="", flush=True)
    print()
    print(f"完成：{out}  {out.stat().st_size / 1024 / 1024:.0f} MB  用时 {time.time() - t:.0f}s")

    # 校验：关键文件是否都在包里
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
    must = [f"{TOP}/serve.py", f"{TOP}/gen_album.py", f"{TOP}/initalbum.py",
            f"{TOP}/bin/ffmpeg.exe", f"{TOP}/bin/ffprobe.exe",
            f"{TOP}/bin/avifenc.exe", f"{TOP}/bin/magick.exe",
            f"{TOP}/bin/vmaf.json", f"{TOP}/site/map.pmtiles",
            f"{TOP}/site/index.html", f"{TOP}/config.example.json"]
    missing = [m for m in must if m not in names]
    leak = [n for n in names if n.endswith("/config.json") or n.endswith("/serve_state.json")
            or n.endswith("/admin.json") or "/.cache/" in n or "/models/" in n
            or "/ffplay.exe" in n]
    print("关键文件缺失：", missing or "无")
    print("不应出现的隐私/大文件：", leak or "无")
    return 0 if not missing and not leak else 3


if __name__ == "__main__":
    raise SystemExit(main())
