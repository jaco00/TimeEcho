#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共享的详细 EXIF 读取：相机 / 镜头 / ISO / 快门 / 光圈 / 焦距 / GPS / 海拔 / 时区。

生成器（gen_album.py）在电脑上把每张原图的详细 EXIF 提取好、写进静态 exif.json；
serve.py 只做静态文件服务，不再需要在路由器上跑 Pillow。保留本模块给服务端做兜底。

返回字典的键与前端 renderInfo() 用到的字段一一对应：
  taken, taken_source, tz, camera, lens, lens_spec, iso, exposure,
  aperture, focal, focal35, lat, lon, alt, width, height, file_type
"""
from __future__ import annotations

import re
import math
from datetime import datetime, timedelta
from pathlib import Path

# 与生成器保持同一套容错策略：老 JPEG 可尾部损坏，手机全景 AVIF 可超 1 亿像素。
# 本模块在路由器上通常不会被调用（前端直接读静态 exif.json），这里是 serve.py
# 的兜底路径；Pillow 不存在时静默跳过，不影响 import。
try:
    from PIL import Image as _PILImage, ImageFile as _PILImageFile

    _PILImageFile.LOAD_TRUNCATED_IMAGES = True
    if (_PILImage.MAX_IMAGE_PIXELS is not None
            and _PILImage.MAX_IMAGE_PIXELS < 300_000_000):
        _PILImage.MAX_IMAGE_PIXELS = 300_000_000
except Exception:  # noqa: BLE001
    pass


def clean_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        for enc in ("utf-8", "utf-16", "latin-1"):
            try:
                return value.decode(enc).strip("\x00 ").strip()
            except UnicodeDecodeError:
                pass
        return ""
    return str(value).strip("\x00 ").strip()


def exif_dt(value: str) -> datetime | None:
    m = re.match(r"(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", value or "")
    if not m:
        return None
    try:
        return datetime(*(int(x) for x in m.groups()))
    except ValueError:
        return None


def to_float(value):
    try:
        v = float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    # NaN/Infinity 不是合法 JSON，浏览器 JSON.parse 会整表失败。
    return v if math.isfinite(v) else None


def dms_to_deg(value, ref: str) -> float | None:
    try:
        deg = float(value[0]) + float(value[1]) / 60 + float(value[2]) / 3600
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        return None
    if not math.isfinite(deg):
        return None
    if str(ref).upper().startswith(("S", "W")):
        deg = -deg
    return round(deg, 6)


def fmt_offset(offset: timedelta | None) -> str:
    if offset is None:
        return ""
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    h, rem = divmod(total, 3600)
    m = rem // 60
    return f"GMT{sign}{h}" + (f":{m:02d}" if m else "")


def fmt_exposure(value) -> str:
    sec = to_float(value)
    if sec is None or sec <= 0:
        return ""
    if sec < 1:
        den = round(1 / sec)
        return f"1/{den}" if den > 0 else ""
    return f"{sec:g}s"


def fmt_lens_spec(value) -> str:
    if not isinstance(value, (tuple, list)) or len(value) < 4:
        return ""
    vals = [to_float(x) for x in value[:4]]
    if any(v is None for v in vals):
        return ""
    lo, hi, f_lo, f_hi = vals
    focal = f"{lo:g}mm" if abs(hi - lo) < 0.01 else f"{lo:g}–{hi:g}mm"
    aperture = f"f/{f_lo:g}" if abs(f_hi - f_lo) < 0.01 else f"f/{f_lo:g}–{f_hi:g}"
    return f"{focal} {aperture}"


def read_detail(path: Path, rel: str, size: int, image=None) -> dict:
    """读一张原图的详细 EXIF；Pillow 不可用或文件异常时安全降级。

    image: 可选，已经用 Pillow 打开的图像对象。生成器里缩略图流程已经打开过原图，
           传进来可以避免再解码一次（6 万张照片时省一半解码时间）。
    """
    if image is None:
        try:
            from PIL import Image  # 延迟导入：无 Pillow 的服务端也能 import 本模块
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Pillow 不可用：{exc}"}

    result: dict = {
        "ok": True, "name": Path(rel).name, "path": rel, "size": size,
        "file_type": Path(rel).suffix.lstrip(".").upper() or "FILE",
        "width": 0, "height": 0,
        "taken": "", "taken_source": "", "tz": "", "camera": "",
        "lens": "", "lens_spec": "", "iso": "", "exposure": "",
        "aperture": "", "focal": "", "focal35": "", "lat": None,
        "lon": None, "alt": "",
    }
    if result["file_type"] == "JPG":
        result["file_type"] = "JPEG"
    try:
        if image is not None:
            result["width"], result["height"] = image.size
            exif = image.getexif()
            _collect_exif_into(result, exif)
        else:
            with Image.open(path) as im:
                result["width"], result["height"] = im.size
                exif = im.getexif()
                _collect_exif_into(result, exif)
    except Exception as exc:  # noqa: BLE001 - 单张坏图不能拖垮整次生成
        result["ok"] = False
        result["error"] = f"读取元数据失败：{exc}"
    return result


def _collect_exif_into(result: dict, exif) -> None:
    """把 exif 对象的各字段填进 result（调用方负责打开/关闭图片）。"""
    try:
            exif_ifd: dict = {}
            gps_ifd: dict = {}
            try:
                exif_ifd = exif.get_ifd(34665) or {}
            except Exception:  # noqa: BLE001
                pass
            try:
                gps_ifd = exif.get_ifd(34853) or {}
            except Exception:  # noqa: BLE001
                pass

            def pick(tag, default=""):
                v = exif_ifd.get(tag, exif.get(tag, default))
                return clean_text(v) if not isinstance(v, (tuple, list)) else v

            taken_raw = clean_text(pick(36867) or pick(36868) or exif.get(306, ""))
            dt = exif_dt(taken_raw)
            if dt:
                result["taken"] = dt.strftime("%Y-%m-%d %H:%M:%S")
                result["taken_source"] = "exif"
            else:
                result["taken_source"] = "file_mtime"

            offset = None
            off_text = clean_text(pick(36881) or pick(36880) or pick(36882))
            m = re.match(r"([+-])(\d{1,2}):?(\d{2})?", off_text)
            if m:
                sign = 1 if m.group(1) == "+" else -1
                offset = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0)) * sign
            elif dt:
                gps_date = clean_text(gps_ifd.get(29, ""))
                gps_time = gps_ifd.get(7)
                gps_dt = None
                if re.match(r"\d{4}:\d{2}:\d{2}", gps_date) and isinstance(gps_time, (tuple, list)) and len(gps_time) >= 3:
                    try:
                        h, mi, s = (to_float(x) or 0 for x in gps_time[:3])
                        gps_dt = datetime.strptime(gps_date, "%Y:%m:%d") + timedelta(hours=h, minutes=mi, seconds=s)
                    except Exception:  # noqa: BLE001
                        gps_dt = None
                if gps_dt:
                    offset = dt - gps_dt
                    # 只保留分钟级精度，避免几秒误差显示成 GMT+2:59:58
                    offset = timedelta(minutes=round(offset.total_seconds() / 60))
            result["tz"] = fmt_offset(offset)

            make = clean_text(pick(271))
            model = clean_text(pick(272))
            camera = " ".join(x for x in (make, model) if x and x.lower() not in ("unknown", "none"))
            if model and model.lower() in make.lower():
                camera = make
            result["camera"] = camera

            lens = clean_text(pick(42036))
            lens_make = clean_text(pick(42035))
            if lens and lens_make and lens_make.lower() not in lens.lower():
                lens = f"{lens_make} {lens}"
            result["lens"] = lens
            result["lens_spec"] = fmt_lens_spec(pick(42037))

            iso = pick(34855)
            if isinstance(iso, (tuple, list)):
                iso = iso[0] if iso else ""
            result["iso"] = f"ISO {int(iso)}" if iso else ""
            result["exposure"] = fmt_exposure(pick(33434))
            fn = to_float(pick(33437))
            result["aperture"] = f"f/{fn:g}" if fn else ""
            focal = to_float(pick(37386))
            result["focal"] = f"{focal:g}mm" if focal else ""
            f35 = pick(41989)
            if isinstance(f35, (tuple, list)):
                f35 = f35[0] if f35 else ""
            try:
                result["focal35"] = f"{int(f35)}mm" if f35 else ""
            except (TypeError, ValueError):
                result["focal35"] = ""

            lat = dms_to_deg(gps_ifd.get(2), gps_ifd.get(1, ""))
            lon = dms_to_deg(gps_ifd.get(4), gps_ifd.get(3, ""))
            result["lat"], result["lon"] = lat, lon
            alt = to_float(gps_ifd.get(6))
            if alt is not None:
                ref = gps_ifd.get(5, 0)
                if str(ref) == "1":
                    alt = -alt
                result["alt"] = f"{alt:g} m"
    except Exception as exc:  # noqa: BLE001 - 坏 EXIF 不能拖垮整次生成
        result["ok"] = False
        result["error"] = f"读取元数据失败：{exc}"
