"""打包 TimeEcho release：Windows zip（含 bin/ 工具）+ Linux tar.gz（纯静态服务）。

默认从项目自身收集源码 + site/ + bin/ 工具，按规则排除隐私/可重建数据。
ffmpeg/ffprobe 可用 --ffmpeg-src 指定目录（例如刚下载的 BtbN 9.0.3），
不传则用项目 bin/ 里现有的 exe。

Linux/路由器端只跑静态 HTTP 服务：不带 bin/ 里的 exe/DLL、不带 models/、
不带 geo_data/ 与 Windows 生成期脚本，也不带隐私配置。用 --target linux 只打 tar.gz。

用法：
  python build_release.py                            # 同时生成 zip + tar.gz
  python build_release.py --target windows           # 只生成 Windows zip
  python build_release.py --target linux             # 只生成 Linux tar.gz
  python build_release.py --dry-run                  # 只列清单，不生成包
  python build_release.py --ffmpeg-src D:/some/dir   # 该目录需含 ffmpeg.exe/ffprobe.exe
  python build_release.py --out D:/TimeEcho-xxx.zip
  python build_release.py --linux-out D:/TimeEcho-linux.tar.gz
"""

from __future__ import annotations

import argparse
import io
import os
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 整目录排除（相对项目根）
SKIP_DIRS = {
    ".git", ".cache", ".albumdata", "models", "__pycache__",
    "site/maps.bak", "site/.preview", "docs/images/demo",
}
# 整文件排除（相对项目根）
SKIP_FILES = {
    "config.json", "timeecho.env", "admin.json",
    "make_demo_gif.py", "docs/images/timeecho-demo-30s.gif",
    "docs/images/timeecho-demo-30s.mp4",
}
# 后缀排除
SKIP_SUFFIX = {".log", ".pyc", ".pyo"}
# bin/ 内排除（不需要分发）
BIN_SKIP = {"ffplay.exe", "setup-bin.manifest.json"}

TOP = "TimeEcho"

# Linux/设备端白名单：只放静态服务运行所需文件（不含模型、exe、生成期脚本）
LINUX_TOP_FILES = (
    "serve.py", "index_lock.py", "index_store.py", "blake3_sample.py",
    "path_config.py", "backup_sync.py", "te_metadata.py",
    "config.example.json", "timeecho.env.example", "tags.json",
    "LICENSE", "THIRD_PARTY_NOTICES.md", "README.md",
)
LINUX_DIRS = ("deploy/linux", "site")
LINUX_SKIP_SUFFIX = {".miora"}
LINUX_EXEC = {"install.sh", "run.sh", "timeecho", "timeecho.openrc"}
LINUX_TEXT_SUFFIX = {
    ".sh", ".py", ".json", ".md", ".html", ".css", ".js", ".txt",
    ".service", ".openrc", ".example",
}
LINUX_TEXT_NAMES = {"LICENSE", "timeecho", "uci-timeecho"}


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


def collect_linux(root: Path):
    """Linux 包按白名单收集：顶层文件 + deploy/linux/ + site/。"""
    for rel in LINUX_TOP_FILES:
        p = root / rel
        if p.is_file():
            yield rel, p, p.stat().st_size
    for d in LINUX_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirs = []
            for name in dirnames:
                sub = (Path(dirpath) / name).relative_to(root).as_posix()
                if not should_skip_dir(sub):
                    dirs.append(name)
            dirnames[:] = dirs
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                rel = p.relative_to(root).as_posix()
                if p.suffix.lower() in SKIP_SUFFIX | LINUX_SKIP_SUFFIX:
                    continue
                yield rel, p, p.stat().st_size


def build_zip(files, out: Path, override: dict, ffmpeg_src: Path | None) -> int:
    total = sum(override.get(rel, (p, size))[1] for rel, p, size in files)
    print(f"打包 {len(files)} 个文件，约 {total / 1024 / 1024:.0f} MB → {out}")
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

    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
    must = [f"{TOP}/serve.py", f"{TOP}/gen_album.py", f"{TOP}/initalbum.py",
            f"{TOP}/bin/ffmpeg.exe", f"{TOP}/bin/ffprobe.exe",
            f"{TOP}/bin/avifenc.exe", f"{TOP}/bin/magick.exe",
            f"{TOP}/bin/vmaf.json", f"{TOP}/site/map.pmtiles",
            f"{TOP}/site/index.html", f"{TOP}/config.example.json"]
    missing = [m for m in must if m not in names]
    leak = [n for n in names if n.endswith("/config.json") or n.endswith("/timeecho.env")
            or n.endswith("/admin.json") or "/.cache/" in n or "/models/" in n
            or "/ffplay.exe" in n]
    print("关键文件缺失：", missing or "无")
    print("不应出现的隐私/大文件：", leak or "无")
    return 0 if not missing and not leak else 3


def build_tar(files, out: Path) -> int:
    total = sum(size for _, _, size in files)
    print(f"打包 {len(files)} 个文件，约 {total / 1024 / 1024:.0f} MB → {out}")
    t = time.time()
    with tarfile.open(out, "w:gz", compresslevel=6) as tf:
        for i, (rel, path, _) in enumerate(files, 1):
            data = path.read_bytes()
            name = path.name
            if path.suffix.lower() in LINUX_TEXT_SUFFIX or name in LINUX_TEXT_NAMES:
                data = data.replace(b"\r\n", b"\n")  # BusyBox sh / Linux 用 LF
            ti = tarfile.TarInfo(f"{TOP}/{rel}")
            ti.size = len(data)
            ti.mode = 0o755 if name in LINUX_EXEC else 0o644
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = "root"
            ti.mtime = int(path.stat().st_mtime)
            tf.addfile(ti, io.BytesIO(data))
            if i % 20 == 0 or i == len(files):
                print(f"\r  压缩 {i}/{len(files)}", end="", flush=True)
    print()
    print(f"完成：{out}  {out.stat().st_size / 1024 / 1024:.1f} MB  用时 {time.time() - t:.0f}s")

    with tarfile.open(out, "r:gz") as tf:
        members = {m.name: m for m in tf.getmembers()}
        names = set(members)
        sh_modes = {n: oct(members[n].mode & 0o777) for n in names if n.endswith(".sh")}
        sh_crlf = [n for n, m in members.items()
                   if n.endswith(".sh") and b"\r\n" in tf.extractfile(m).read()]
    must = [f"{TOP}/serve.py", f"{TOP}/path_config.py", f"{TOP}/backup_sync.py",
            f"{TOP}/te_metadata.py", f"{TOP}/config.example.json",
            f"{TOP}/timeecho.env.example", f"{TOP}/tags.json",
            f"{TOP}/site/index.html", f"{TOP}/site/map.pmtiles",
            f"{TOP}/site/i18n/zh.json", f"{TOP}/site/vendor/maplibre-gl.js",
            f"{TOP}/deploy/linux/install.sh", f"{TOP}/deploy/linux/run.sh",
            f"{TOP}/deploy/linux/timeecho", f"{TOP}/deploy/linux/uci-timeecho",
            f"{TOP}/deploy/linux/timeecho.service", f"{TOP}/deploy/linux/timeecho.openrc"]
    missing = [m for m in must if m not in names]
    forbidden = (".exe", ".dll", ".pyc", ".pyo", ".miora")
    leak = [n for n in names
            if n.endswith(forbidden) or "/bin/" in n or "/models/" in n
            or "/geo_data/" in n or "/.cache/" in n or "/.albumdata/" in n
            or "/deploy/openwrt/" in n
            or n.endswith("/config.json") or n.endswith("/timeecho.env")
            or n.endswith("/admin.json")
            or n.endswith(("/gen_album.py", "/media_transcode.py", "/ai_classify.py",
                           "/install_runtime.py", "/download_model.py",
                           "/exif_read.py", "/geo_names.py", "/fetch_tiles.py"))]
    bad_sh = [n for n, mode in sh_modes.items() if mode != "0o755"]
    print("关键文件缺失：", missing or "无")
    print("不应出现的 exe/模型/隐私文件：", leak or "无")
    print("shell 权限/换行异常：", (bad_sh + sh_crlf) or "无")
    return 0 if not (missing or leak or bad_sh or sh_crlf) else 3


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打包 TimeEcho Windows zip + Linux tar.gz")
    ap.add_argument("--target", choices=("all", "windows", "linux"), default="all",
                    help="生成目标，默认 all（同时生成 zip 与 tar.gz）")
    ap.add_argument("--out", default=str(ROOT.parent / "TimeEcho-windows-x64.zip"),
                    help="Windows zip 输出路径")
    ap.add_argument("--linux-out", default=str(ROOT.parent / "TimeEcho-linux.tar.gz"),
                    help="Linux tar.gz 输出路径")
    ap.add_argument("--ffmpeg-src", default="", help="含 ffmpeg.exe/ffprobe.exe 的目录（可选）")
    ap.add_argument("--dry-run", action="store_true", help="只列文件清单，不生成包")
    args = ap.parse_args(argv)

    ffmpeg_src = Path(args.ffmpeg_src).expanduser().resolve() if args.ffmpeg_src else None
    rc = 0

    if args.target in ("all", "windows"):
        out = Path(args.out).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        files = list(collect(ROOT))
        override = {}
        if ffmpeg_src:
            for exe in ("ffmpeg.exe", "ffprobe.exe"):
                src = ffmpeg_src / exe
                if not src.is_file():
                    print(f"错误：--ffmpeg-src 目录缺少 {src}")
                    return 2
                override[f"bin/{exe}"] = (src, src.stat().st_size)
        if args.dry_run:
            print(f"\n=== Windows zip → {out} ===")
            for rel, _, size in files:
                print(f"  {size / 1024 / 1024:8.2f} MB  {rel}")
            print(f"覆盖 ffmpeg：{ffmpeg_src or '(用项目 bin/ 现有文件)'}")
        else:
            rc |= build_zip(files, out, override, ffmpeg_src)

    if args.target in ("all", "linux"):
        out = Path(args.linux_out).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        files = list(collect_linux(ROOT))
        if args.dry_run:
            print(f"\n=== Linux tar.gz → {out} ===")
            for rel, _, size in files:
                print(f"  {size / 1024 / 1024:8.2f} MB  {rel}")
        else:
            rc |= build_tar(files, out)

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
