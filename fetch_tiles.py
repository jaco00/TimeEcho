#!/usr/bin/env python3
"""下载离线地图瓦片（Esri World Street Map）。

产出标准 XYZ 目录：site/maps/<z>/<x>/<y>.jpg，供前端 MapLibre 的
raster source 直接读取（/maps/{z}/{x}/{y}.jpg）。Esri 街道图返回 JPEG，
按真实格式存 .jpg（不转码、体积更小、MIME 正确）。

- 默认下载 z1–z5 全球共 1364 块（约 12 MB）；z6 全球 4096 块另下。
- 已存在的瓦片会跳过，可安全重跑（断点续传）。
- 想补 z6：用 --only-zoom 6 只下第 6 级，不动已有瓦片。
- 前端最大缩放级别由 app.js 的 MAP_MAX_Z 常量控制（当前 6），需与已下载的最高层级一致。
- 数据源 Esri World Street Map 仅供个人离线使用，请遵守其服务条款。

用法：
    python fetch_tiles.py                       # z1-z5
    python fetch_tiles.py --only-zoom 6         # 只补 z6
    python fetch_tiles.py --bbox -180 -90 180 90 --max-zoom 6
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Street_Map/MapServer/tile/{z}/{y}/{x}"
)
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
)
DEFAULT_OUT = Path(__file__).resolve().parent / "site" / "maps"


def _dest_path(out: Path, z: int, x: int, y: int) -> Path:
    return out / str(z) / str(x) / f"{y}.jpg"


def download_one(z: int, x: int, y: int, out: Path, retries: int = 3) -> str:
    dest = _dest_path(out, z, x, y)
    if dest.exists() and dest.stat().st_size > 100:
        return "skip"
    url = TILE_URL.format(z=z, y=y, x=x)  # Esri 用 tile/{z}/{row}/{col} = {z}/{y}/{x}
    last = ""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            if len(data) < 100:
                raise ValueError("瓦片过小，疑似占位图")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".jpg.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return "ok"
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
            if attempt < retries - 1:
                time.sleep(0.6 * (attempt + 1))
    print(f"  失败 z{z}/x{x}/y{y}: {last}", file=sys.stderr)
    return "fail"


def tiles_for_zoom(z: int, bbox: tuple[float, float, float, float] | None):
    n = 2 ** z
    if bbox is None:
        yield from ((x, y) for x in range(n) for y in range(n))
        return
    west, south, east, north = bbox

    def lon2x(lon: float) -> int:
        return max(0, min(n - 1, int((lon + 180.0) / 360.0 * n)))

    def lat2y(lat: float) -> int:
        import math
        lat = max(-85.05112878, min(85.05112878, lat))
        r = math.radians(lat)
        return max(0, min(n - 1, int((1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n)))

    x0, x1 = lon2x(west), lon2x(east)
    y0, y1 = lat2y(north), lat2y(south)
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            yield x, y


def main() -> int:
    ap = argparse.ArgumentParser(description="下载 Esri 街道图瓦片到 site/maps（标准 XYZ）")
    ap.add_argument("--min-zoom", type=int, default=1)
    ap.add_argument("--max-zoom", type=int, default=5)
    ap.add_argument("--only-zoom", type=int, nargs="*", help="只下载指定层级（如 6）")
    ap.add_argument("--bbox", type=float, nargs=4, metavar=("W", "S", "E", "N"),
                    help="只下载该经纬度范围内的瓦片")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    zooms = args.only_zoom if args.only_zoom else list(range(args.min_zoom, args.max_zoom + 1))
    bbox = tuple(args.bbox) if args.bbox else None
    jobs = [(z, x, y) for z in zooms for x, y in tiles_for_zoom(z, bbox)]
    print(f"目标：{len(jobs)} 块瓦片，层级 {zooms}，输出 {args.out}", flush=True)

    counts = {"ok": 0, "skip": 0, "fail": 0}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(download_one, z, x, y, args.out) for z, x, y in jobs]
        for i, fut in enumerate(as_completed(futures), 1):
            counts[fut.result()] += 1
            if i % 100 == 0:
                print(f"  进度 {i}/{len(jobs)}  新增 {counts['ok']}  跳过 {counts['skip']}  "
                      f"失败 {counts['fail']}  {time.time()-t0:.0f}s", flush=True)

    dt = time.time() - t0
    size = sum(p.stat().st_size for p in args.out.rglob("*.jpg")) / 1024 / 1024
    print(f"完成：新增 {counts['ok']}，跳过 {counts['skip']}，失败 {counts['fail']}，"
          f"耗时 {dt:.0f}s，累计 {size:.1f} MB", flush=True)
    return 1 if counts["fail"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
