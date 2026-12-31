#!/usr/bin/env python3
"""TimeEcho 转码产物标记（图片 XMP / 视频容器 metadata）。

目的：产物一旦「格式浏览器可显示」且带 TimeEcho:Transcoded=true，
再次上传或跑批量转码时直接跳过，避免反复上传/转码。

图片写入的是符合 ISO/IEC 23008-12 (HEIF/AVIF) 的 XMP item：
  TimeEcho:Transcoded = true
  TimeEcho:Profile    = "avif-q90"
  TimeEcho:Version    = "1"
  TimeEcho:SourceFormat = "HEIC"
  TimeEcho:SourceSize = 12582912
可选（传入 source_hash 时）：
  TimeEcho:Hash = <BLAKE3 四段采样，64 hex>
  TimeEcho:HashAlgorithm = "blake3-sample-v1-25-50-75-90-16384"
直接用纯 Python 操作 ISOBMFF 盒子追加/覆盖 XMP item，**不重新编码像素**，
画质/字节级保持原样，也不需要额外安装 exiftool。

视频由 ffmpeg -metadata 写入同名 TimeEcho:* 标签（MP4 udta 自定义原子），
用 ffprobe 读取。
"""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import time
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

import blake3_sample as _b3

MARK_VERSION = "1"
XMP_NS = "https://timeecho.app/xmp/1/"
HASH_ALGORITHM = _b3.HASH_ALGORITHM
FIELD_NAMES = ("Transcoded", "Profile", "Version", "SourceFormat", "SourceSize",
               "Hash", "HashAlgorithm")

# 浏览器可直接显示的目标格式；只有「格式可显示 + 标记为真」才允许跳过转码
DISPLAY_IMAGE_EXT = frozenset({".avif", ".webp", ".jpg", ".jpeg", ".png"})
DISPLAY_VIDEO_EXT = frozenset({".mp4", ".m4v", ".webm"})

_FIELD_RE = re.compile(
    r"<TimeEcho:(" + "|".join(FIELD_NAMES) + r")\s*>([^<]*)</TimeEcho:\1>")
_TAG_RE = re.compile(r"^TimeEcho:(" + "|".join(FIELD_NAMES) + r")$", re.I)


# ---------------------------------------------------------------- 基本工具

def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _fullbox(typ: bytes, version: int, payload: bytes, flags: int = 0) -> bytes:
    return _box(typ, struct.pack(">B3s", version, flags.to_bytes(3, "big")) + payload)


def _uint(data: bytes, pos: int, n: int) -> int:
    return int.from_bytes(data[pos:pos + n], "big") if n else 0


def _sint(data: bytes, pos: int, n: int) -> int:
    return int.from_bytes(data[pos:pos + n], "big", signed=True) if n else 0


def _put(value: int, n: int) -> bytes:
    return (value & ((1 << (8 * n)) - 1)).to_bytes(n, "big") if n else b""


def _cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.find(b"\x00", pos)
    if end < 0:
        return data[pos:].decode("utf-8", "replace"), len(data)
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _iter_boxes(data: bytes, start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", data[pos:pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            break
        yield typ.decode("latin1"), pos, size, hdr
        pos += size


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.te_{os.getpid()}_{time.time_ns()}.tmp")
    last: OSError | None = None
    for _ in range(40):
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            time.sleep(0.05)
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    if last:
        raise last


# ---------------------------------------------------------------- XMP 内容

def build_xmp(profile: str, source_format: str, source_size: int,
              version: str = MARK_VERSION, source_hash: str = "") -> bytes:
    fields = {
        "Profile": profile or "",
        "Version": str(version),
        "SourceFormat": str(source_format or ""),
        "SourceSize": str(int(source_size or 0)),
        "Transcoded": "true",
    }
    if source_hash:
        fields["Hash"] = str(source_hash)
        fields["HashAlgorithm"] = HASH_ALGORITHM
    desc = "".join(
        f"\n   <TimeEcho:{k}>{_xml_escape(v)}</TimeEcho:{k}>"
        for k, v in fields.items())
    xml = (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        f'  <rdf:Description rdf:about="" xmlns:TimeEcho="{XMP_NS}">{desc}\n'
        '  </rdf:Description>\n'
        ' </rdf:RDF>\n'
        '</x:xmpmeta>\n'
        '<?xpacket end="w"?>\n')
    return xml.encode("utf-8")


def parse_xmp_fields(blob: bytes | str) -> dict[str, str]:
    """用标准 XML 解析器读取 XMP 里的 <TimeEcho:*> 字段。"""
    import xml.etree.ElementTree as ET
    text = blob.decode("utf-8", "replace") if isinstance(blob, bytes) else blob
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return {}
    out: dict[str, str] = {}
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag in FIELD_NAMES and el.text is not None:
            out[tag] = el.text.strip()
    return out


def read_image_fields(path: Path | str) -> dict[str, str]:
    """用 Pillow 读取图片的 XMP 包，再交给 XML 解析器取 TimeEcho 字段。"""
    try:
        from PIL import Image
    except ImportError:
        return {}
    try:
        with Image.open(path) as im:
            blob = im.info.get("xmp")
            if blob:
                return parse_xmp_fields(blob)
            xmp = im.getxmp() if hasattr(im, "getxmp") else None
            if xmp:
                return {k: str(v).strip()
                        for ns, fields in xmp.items()
                        if "timeecho" in ns.lower()
                        for k, v in (fields or {}).items()
                        if k in FIELD_NAMES}
    except Exception:  # noqa: BLE001
        return {}
    return {}


def read_video_fields(path: Path | str, ffprobe_exe: str | Path = "") -> dict[str, str]:
    exe = str(ffprobe_exe) if ffprobe_exe else "ffprobe"
    try:
        proc = subprocess.run(
            [exe, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, check=False)
        if proc.returncode != 0:
            return {}
        tags = (json.loads(proc.stdout).get("format") or {}).get("tags") or {}
        return {m.group(1): str(v).strip()
                for k, v in tags.items() if (m := _TAG_RE.match(str(k)))}
    except Exception:  # noqa: BLE001
        return {}


def read_fields(path: Path | str, kind: str, ffprobe_exe: str | Path = "") -> dict[str, str]:
    return read_video_fields(path, ffprobe_exe) if kind == "video" else read_image_fields(path)


def is_displayable(path: Path | str, kind: str) -> bool:
    ext = Path(str(path)).suffix.lower()
    return ext in (DISPLAY_VIDEO_EXT if kind == "video" else DISPLAY_IMAGE_EXT)


def is_true(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("true", "1", "yes")


def is_transcoded_displayable(path: Path | str, kind: str,
                              ffprobe_exe: str | Path = "") -> bool:
    """核心判定：格式符合（能显示）且 TimeEcho:Transcoded=true -> 不再转码。

    图片用 Pillow + XML 解析器，视频用 ffprobe 读取容器标签，均为正规元数据读取。
    """
    if not is_displayable(path, kind):
        return False
    return is_true(read_fields(path, kind, ffprobe_exe).get("Transcoded"))


def video_metadata_args(profile: str, source_format: str, source_size: int,
                        version: str = MARK_VERSION,
                        source_hash: str = "") -> list[str]:
    """ffmpeg 输出参数：写入 TimeEcho:* 自定义 metadata。"""
    args = [
        "-metadata", f"TimeEcho:Transcoded=true",
        "-metadata", f"TimeEcho:Profile={profile}",
        "-metadata", f"TimeEcho:Version={version}",
        "-metadata", f"TimeEcho:SourceFormat={source_format}",
        "-metadata", f"TimeEcho:SourceSize={int(source_size or 0)}",
    ]
    if source_hash:
        args += ["-metadata", f"TimeEcho:Hash={source_hash}",
                 "-metadata", f"TimeEcho:HashAlgorithm={HASH_ALGORITHM}"]
    return args


# ---------------------------------------------------------------- ISOBMFF 解析

def _parse_iloc(data: bytes, pos: int, size: int, hdr: int) -> dict:
    """解析 iloc；不同编码器对 v0 的 base_offset_size / data_reference_index
    是否出现有差异，因此枚举头部布局，取恰好消费完整盒体的那一种。"""
    ver = data[pos + hdr]
    end = pos + size
    start = pos + hdr + 4
    head = data[start:start + 4]
    if not head:
        raise ValueError("iloc 头部过短")
    off_sz, len_sz = head[0] >> 4, head[0] & 0x0F
    if off_sz not in (0, 4, 8) or len_sz not in (4, 8):
        raise ValueError("iloc offset/length size 不支持")
    id_sz = 2 if ver < 2 else 4

    def try_layout(head_extra: int, cnt_sz: int, has_dref: bool,
                   base_sz: int, idx_sz: int):
        p = start + head_extra
        if p + cnt_sz > end:
            return None
        count = _uint(data, p, cnt_sz)
        p += cnt_sz
        items = []
        for _ in range(count):
            if p + id_sz + (2 if has_dref else 0) + (2 if ver >= 2 else 0) + 2 > end:
                return None
            item_id = _uint(data, p, id_sz); p += id_sz
            dref = _uint(data, p, 2) if has_dref else 0
            if has_dref:
                p += 2
            method = _uint(data, p, 2) if ver >= 2 else 0
            if ver >= 2:
                p += 2
            base = _sint(data, p, base_sz) if base_sz else 0
            p += base_sz
            ec = _uint(data, p, 2); p += 2
            extents = []
            for _ in range(ec):
                idx = _uint(data, p, idx_sz) if idx_sz else 0
                p += idx_sz
                off = _sint(data, p, off_sz); p += off_sz
                ln = _uint(data, p, len_sz); p += len_sz
                extents.append([idx, off, ln])
            items.append({"id": item_id, "method": method, "dref": dref,
                          "base": base, "extents": extents})
        return (p == end), {"version": ver, "head_extra": head_extra,
                            "offset_size": off_sz, "length_size": len_sz,
                            "base_size": base_sz, "index_size": idx_sz,
                            "count_size": cnt_sz, "has_dref": has_dref,
                            "items": items}

    base_candidates = [head[1] >> 4] if len(head) > 1 else [0]
    idx_candidates = [head[2] >> 4] if ver >= 2 and len(head) > 2 else [0]
    for base_sz in dict.fromkeys(base_candidates + [0, 4, 8]):
        for idx_sz in dict.fromkeys(idx_candidates + [0]) if ver >= 2 else [0]:
            for head_extra in (1 if base_sz else 0, 2 if base_sz else 1,
                               2 if base_sz else 2, 3 if ver >= 2 else 1):
                if head_extra < 1 or head_extra > len(head):
                    continue
                for cnt_sz in (2, 4) if ver < 2 else (4,):
                    for has_dref in (True, False):
                        got = try_layout(head_extra, cnt_sz, has_dref, base_sz, idx_sz)
                        if got and got[0]:
                            got[1]["head_raw"] = data[start:start + head_extra]
                            return got[1]
    raise ValueError("无法解析 iloc 布局")


def _encode_iloc(info: dict, delta: int) -> bytes:
    """按原布局重写 iloc，并给 construction_method=0 的旧条目加 delta。

    delta = meta 盒长度变化（插入位置在 mdat 之前），因此后续 mdat 的绝对偏移
    整体平移 delta；construction_method=1(idat)/2(item) 的条目不受影响。
    """
    ver = info["version"]
    off_sz, len_sz = info["offset_size"], info["length_size"]
    base_sz, idx_sz = info["base_size"], info["index_size"]
    cnt_sz, id_sz = info["count_size"], (2 if ver < 2 else 4)
    body = bytearray(info["head_raw"])
    body += _put(len(info["items"]), cnt_sz)
    for item in info["items"]:
        body += _put(item["id"], id_sz)
        if info["has_dref"]:
            body += _put(item["dref"], 2)
        if ver >= 2:
            body += _put(item["method"], 2)
        base = item["base"]
        shift_extents = item["method"] == 0 and not base
        if base_sz:
            if item["method"] == 0 and base:
                base += delta
            body += _put(base, base_sz)
        exts = item["extents"]
        if shift_extents:
            exts = [[idx, off + delta, ln] for idx, off, ln in exts]
        body += _put(len(exts), 2)
        for idx, off, ln in exts:
            if idx_sz:
                body += _put(idx, idx_sz)
            body += _put(off, off_sz) + _put(ln, len_sz)
    return _fullbox(b"iloc", ver, bytes(body))


def _parse_iinf(data: bytes, pos: int, size: int, hdr: int) -> dict:
    ver = data[pos + hdr]
    p = pos + hdr + 4
    cnt_sz = 2 if ver == 0 else 4
    count = _uint(data, p, cnt_sz)
    p += cnt_sz
    infes = []
    for typ, cp, csz, chdr in _iter_boxes(data, p, pos + size):
        if typ != "infe":
            continue
        iv = data[cp + chdr]
        q = cp + chdr + 4
        id_sz = 2 if iv == 2 else 4
        item_id = _uint(data, q, id_sz); q += id_sz
        q += 2  # item_protection_index
        item_type = data[q:q + 4].decode("latin1"); q += 4
        name, q = _cstr(data, q)
        ctype = ""
        if item_type == "mime":
            ctype, q = _cstr(data, q)
        infes.append({"version": iv, "id": item_id, "type": item_type,
                      "name": name, "content_type": ctype, "raw": data[cp:cp + csz]})
    return {"version": ver, "count": count, "infes": infes, "head_end": p}


def _parse_iref(data: bytes, pos: int, size: int, hdr: int) -> dict:
    """iref 子盒是 SingleItemTypeReferenceBox（没有内层 FullBox 版本字段）。"""
    ver = data[pos + hdr]
    id_sz = 2 if ver == 0 else 4
    refs = []
    for typ, cp, csz, chdr in _iter_boxes(data, pos + hdr + 4, pos + size):
        q = cp + chdr
        from_id = _uint(data, q, id_sz); q += id_sz
        n = _uint(data, q, 2); q += 2
        to_ids = [_uint(data, q + i * id_sz, id_sz) for i in range(n)]
        refs.append({"type": typ, "from": from_id, "to": to_ids})
    return {"version": ver, "refs": refs}


def _encode_iref(refs: list[dict], version: int = 0) -> bytes:
    id_sz = 2 if version == 0 else 4
    body = bytearray()
    for r in refs:
        payload = bytearray(_put(r["from"], id_sz) + _put(len(r["to"]), 2))
        for tid in r["to"]:
            payload += _put(tid, id_sz)
        body += _box(r["type"].encode("latin1"), bytes(payload))
    return _fullbox(b"iref", version, bytes(body))


def _parse_pitm(data: bytes, pos: int, size: int, hdr: int) -> int:
    ver = data[pos + hdr]
    return _uint(data, pos + hdr + 4, 2 if ver == 0 else 4)


# ---------------------------------------------------------------- XMP 注入

def stamp_avif_xmp(path: Path | str, profile: str, source_format: str,
                   source_size: int, version: str = MARK_VERSION,
                   source_hash: str = "") -> bool:
    """给 AVIF/HEIF 写入或更新 TimeEcho XMP；像素字节完全不变。

    返回 True 表示已写入，False 表示不是可识别的 ISOBMFF/AVIF（不改动文件）。
    """
    path = Path(path)
    try:
        data = path.read_bytes()
        boxes = list(_iter_boxes(data))
        meta = next((b for b in boxes if b[0] == "meta"), None)
        if meta is None:
            return False
        _, mpos, msize, mhdr = meta
        children = list(_iter_boxes(data, mpos + mhdr + 4, mpos + msize))
        by_type = {t: (p, s, h) for t, p, s, h in children}
        if "iloc" not in by_type or "iinf" not in by_type:
            return False

        iloc = _parse_iloc(data, *by_type["iloc"])
        iinf = _parse_iinf(data, *by_type["iinf"])
        iref = _parse_iref(data, *by_type["iref"]) if "iref" in by_type else None
        pitm = _parse_pitm(data, *by_type["pitm"]) if "pitm" in by_type else (
            iinf["infes"][0]["id"] if iinf["infes"] else 1)

        xmp = build_xmp(profile, source_format, source_size, version, source_hash)
        xmp_item = next(
            (i for i in iinf["infes"]
             if i["type"] == "mime" and "rdf+xml" in i["content_type"].lower()),
            None)
        has_iloc = any(i["id"] == xmp_item["id"] for i in iloc["items"]) if xmp_item else False
        adding = xmp_item is None or not has_iloc
        new_id = xmp_item["id"] if (xmp_item and has_iloc) else (
            max([i["id"] for i in iinf["infes"]]
                + [i["id"] for i in iloc["items"]] + [pitm]) + 1)

        # 已有 XMP item 且新内容能放进原 extent：直接原位覆盖（右侧空格补齐），
        # 不追加新 mdat、不改任何偏移，保证 --force / 补写 SourceHash 反复运行也不留孤儿包。
        if not adding:
            old = next((it for it in iloc["items"] if it["id"] == new_id), None)
            if old and old["method"] == 0 and len(old["extents"]) == 1:
                idx, off, ln = old["extents"][0]
                abs_off = old["base"] + off
                if (idx == 0 and abs_off >= 0 and ln >= len(xmp)
                        and abs_off + ln <= len(data)
                        and (b"<?xpacket begin" in data[abs_off:abs_off + min(ln, 128)]
                             or b"<x:xmpmeta" in data[abs_off:abs_off + min(ln, 128)])):
                    _atomic_write(path, data[:abs_off] + xmp + b" " * (ln - len(xmp))
                                  + data[abs_off + ln:])
                    return True

        if adding:
            id_sz = 2 if new_id <= 65535 else 4
            infe_ver = 2 if id_sz == 2 else 3
            new_infe = _fullbox(
                b"infe", infe_ver,
                _put(new_id, id_sz) + b"\x00\x00" + b"mime" + b"XMP\x00"
                + b"application/rdf+xml\x00")
            new_iinf = (_fullbox(b"iinf", iinf["version"],
                                 _put(iinf["count"] + 1,
                                      2 if iinf["version"] == 0 else 4)
                                 + b"".join(i["raw"] for i in iinf["infes"])
                                 + new_infe))
        else:
            new_iinf = data[by_type["iinf"][0]:by_type["iinf"][0] + by_type["iinf"][1]]

        # cdsc（content describes）：从描述性 item（XMP）指向被描述 item（pitm）
        wide = new_id > 65535 or pitm > 65535
        if iref is None:
            new_iref = _encode_iref(
                [{"type": "cdsc", "from": new_id, "to": [pitm]}],
                version=1 if wide else 0)
        else:
            refs = [dict(r, to=list(r["to"])) for r in iref["refs"]]
            cdsc = next((r for r in refs if r["type"] == "cdsc" and r["from"] == new_id), None)
            if cdsc and pitm not in cdsc["to"]:
                cdsc["to"].append(pitm)
            elif not cdsc:
                refs.append({"type": "cdsc", "from": new_id, "to": [pitm]})
            new_iref = _encode_iref(refs, version=1 if wide or iref["version"] else 0)

        base_items = list(iloc["items"])
        # 先在偏移不变的情况下算 meta 长度增量；iloc 用定长 8 字节字段，
        # 所以增量与具体偏移值无关，一轮即可收敛。
        def build_iloc(delta: int) -> bytes:
            items = [dict(it, extents=[list(e) for e in it["extents"]])
                     for it in base_items]
            # _encode_iloc 会给 method=0 的 extent 统一加 delta，这里先填原始绝对偏移
            xmp_ext = [0, len(data) + 8, len(xmp)]
            if adding:
                items.append({"id": new_id, "method": 0, "dref": 0,
                              "base": 0, "extents": [xmp_ext]})
            else:
                for it in items:
                    if it["id"] == new_id:
                        it["base"] = 0
                        it["method"] = 0
                        it["extents"] = [xmp_ext]
                        break
            return _encode_iloc(dict(iloc, items=items), delta)

        old_children = [(t, data[p:p + s]) for t, p, s, _ in children]
        new_children: list[tuple[str, bytes]] = []
        for typ, raw in old_children:
            if typ == "iloc":
                new_children.append((typ, b""))       # 占位，稍后填
            elif typ == "iinf":
                new_children.append((typ, new_iinf))
            elif typ == "iref":
                new_children.append((typ, new_iref))
            else:
                new_children.append((typ, raw))
        if iref is None:
            new_children.append(("iref", new_iref))

        def meta_bytes(iloc_raw: bytes) -> bytes:
            body = bytearray(data[mpos + mhdr + 4:mpos + mhdr + 8])  # version/flags
            for typ, raw in new_children:
                full = iloc_raw if typ == "iloc" else raw
                body += _box(typ.encode("latin1"), full[8:])
            return _box(b"meta", bytes(body))

        delta = len(meta_bytes(build_iloc(0))) - msize
        final_iloc = build_iloc(delta)
        new_meta = meta_bytes(final_iloc)
        if len(new_meta) - msize != delta:
            delta = len(new_meta) - msize
            final_iloc = build_iloc(delta)
            new_meta = meta_bytes(final_iloc)
            if len(new_meta) - msize != delta:
                delta = len(new_meta) - msize
                final_iloc = build_iloc(delta)
                new_meta = meta_bytes(final_iloc)

        # 新 XMP 挂在文件末尾的新 mdat 中，绝对偏移 = 原长度 + delta + 8
        expected = len(data) + delta + 8
        parsed = _parse_iloc(final_iloc, 0, len(final_iloc), 8)
        target = next((it for it in parsed["items"] if it["id"] == new_id), None)
        if not target or not target["extents"] or target["extents"][0][1] != expected:
            raise ValueError("XMP iloc 偏移校验失败")
        tail = _box(b"mdat", xmp)
        _atomic_write(path, data[:mpos] + new_meta + data[mpos + msize:] + tail)
        return True
    except Exception:  # noqa: BLE001
        if os.environ.get("TE_DEBUG"):
            import traceback
            traceback.print_exc()
        return False
