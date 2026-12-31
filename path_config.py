#!/usr/bin/env python3
"""TimeEcho 统一目录接口（目录组合的单一真相）。

术语（与 ARCHITECTURE.md §0 一致）：
  home_dir  = 程序目录（serve.py / timeecho.env / config.json 所在目录），自动推导，无需配置
  album_dir = TimeEcho 读取并展示的相册目录（timeecho.env 的 ALBUM_DIR，唯一真相）
  raw_dir   = 原始文件目录（config.json 的 raw_source_dir），可为空

timeecho.env 只配置相册目录；config.json 只配置行为参数（缩略图、缩放、转码等），
不再保存相册目录或程序目录。所有派生目录都由 album_dir 组合：
    .cache/thumbnail、.albumdata、.albumdata/recyclebin、albums ...
旧配置首段带源目录名（如 05.photo/.cache/thumbnail）仍兼容，解析时自动去掉。
其他模块不要再自行拼接 .albumdata / .cache，统一走 AlbumPaths。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

CONFIG_FILE = "config.json"
CONFIG_EXAMPLE = "config.example.json"
ENV_FILE = "timeecho.env"
ENV_EXAMPLE = "timeecho.env.example"
ENV_ALBUM_KEY = "ALBUM_DIR"
ADMIN_FILE = "admin.json"
FAVORITES_FILE = "favorites.txt"

DEFAULT_OUTPUT = {
    "thumb_dir": ".cache/thumbnail",
    "data_dir": ".albumdata",
    "cache_dir": ".cache",
    "recyclebin_dir": ".albumdata/recyclebin",
    "site_dir": "site",
}
DEFAULT_ALBUM_ROOT = "albums"
DEFAULT_FAVORITES = ".albumdata/favorites.txt"
LEGACY_ALBUM_NAME = "05.photo"


def resolve(base: Path, value: str | Path | None, default: str = "") -> Path:
    """相对路径基于 base；绝对路径原样保留。"""
    p = Path(str(value if value else default)).expanduser()
    return p if p.is_absolute() else (base / p)


def under_album(album_dir: Path, value: str | Path | None, default: str,
                legacy_names: tuple[str, ...] = ()) -> Path:
    """相对 album_dir 组合路径；兼容旧配置首段的源目录名。"""
    p = Path(str(value if value else default)).expanduser()
    if p.is_absolute():
        return p
    parts = p.parts
    if len(parts) > 1 and parts[0] in {n for n in legacy_names if n}:
        return album_dir.joinpath(*parts[1:])
    return album_dir / p


def read_runtime_env(home: Path) -> dict[str, str]:
    """读取程序目录的 timeecho.env（KEY=VALUE，支持 # 整行注释与单/双引号）。

    路径原样保留反斜杠，不做 shell 转义；行内 # 不截断（Windows 路径可能含 #）。
    """
    path = Path(home) / ENV_FILE
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key:
                out[key] = val
    except OSError:
        pass
    return out


def write_runtime_env(home: Path, values: dict[str, str]) -> Path:
    """原子更新 timeecho.env 中的指定键，保留注释与其他键。"""
    path = Path(home) / ENV_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = ["# TimeEcho 运行配置：相册目录的唯一真相，改完重启服务生效",
                 "# 模板见 timeecho.env.example；Windows 示例 ALBUM_DIR=D:\\Photos"]

    for key, val in values.items():
        clean = str(val).strip()
        if len(clean) >= 2 and clean[0] == clean[-1] and clean[0] in ("'", '"'):
            clean = clean[1:-1]
        new_line = f"{key}={clean}"
        replaced = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("#") or "=" not in stripped:
                continue
            k = stripped.split("=", 1)[0].strip()
            if k == key:
                lines[i] = new_line
                replaced = True
                break
        if not replaced:
            lines.append(new_line)

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


@dataclass(frozen=True)
class AlbumPaths:
    """一处定义、组合并分发 TimeEcho 的全部目录。"""

    home: Path
    album_dir: Path
    data: Path
    cache: Path
    thumb: Path
    recycle: Path
    tools: Path
    backup_dir: Path
    site: Path
    album_root: Path
    favorites: Path
    config_file: Path
    env_file: Path
    raw_dir: Path | None = None

    @classmethod
    def compose(cls, home: Path, album_dir: Path, *,
                raw_dir: Path | None = None,
                cfg: dict | None = None) -> "AlbumPaths":
        """按 config.json 组合所有目录。site 始终位于程序目录的 site/。"""
        cfg = cfg or {}
        home = Path(home).resolve()
        album_dir = Path(album_dir).expanduser()
        if not album_dir.is_absolute():
            album_dir = (home / album_dir).resolve()
        raw = Path(raw_dir).expanduser() if raw_dir else None
        if raw is not None and not raw.is_absolute():
            raw = (home / raw).resolve()

        out = cfg.get("output") or {}
        legacy = (album_dir.name, LEGACY_ALBUM_NAME)

        data = under_album(album_dir, out.get("data_dir"), DEFAULT_OUTPUT["data_dir"], legacy)
        cache = under_album(album_dir, out.get("cache_dir"), DEFAULT_OUTPUT["cache_dir"], legacy)
        thumb = under_album(album_dir, out.get("thumb_dir"), DEFAULT_OUTPUT["thumb_dir"], legacy)

        return cls(
            home=home,
            album_dir=album_dir,
            raw_dir=raw,
            data=data,
            cache=cache,
            thumb=thumb,
            recycle=under_album(album_dir, out.get("recyclebin_dir"), DEFAULT_OUTPUT["recyclebin_dir"], legacy),
            tools=cache / "tools",
            backup_dir=cache / "backup",  # 文本备份包（非持久化，只保留最新）
            site=resolve(home, out.get("site_dir"), DEFAULT_OUTPUT["site_dir"]),
            album_root=album_dir / Path(str((cfg.get("album") or {}).get("root") or DEFAULT_ALBUM_ROOT)).name,
            favorites=under_album(album_dir, cfg.get("favorites_file"), DEFAULT_FAVORITES, legacy),
            config_file=home / CONFIG_FILE,
            env_file=home / ENV_FILE,
        )

    @classmethod
    def from_config(cls, cfg_path: Path, *, cfg: dict | None = None,
                    source_override: str | Path | None = None,
                    raw_override: str | Path | None = None,
                    env: dict | None = None) -> "AlbumPaths":
        """从 timeecho.env + config.json 构造统一目录（ALBUM_DIR 为唯一真相）。"""
        cfg_path = Path(cfg_path).resolve()
        home = cfg_path.parent
        if cfg is None:
            cfg = load_config(cfg_path)
        env = env if env is not None else read_runtime_env(home)
        source = source_override or env.get(ENV_ALBUM_KEY) or ""
        if not source:
            raise SystemExit(f"  [error] 未配置 {ENV_ALBUM_KEY}（相册目录）：请运行 python initalbum.py，"
                             f"或复制 {ENV_EXAMPLE} 为 {ENV_FILE} 并填写相册目录。")
        raw = raw_override or cfg.get("raw_source_dir") or None
        return cls.compose(home, Path(source), cfg=cfg,
                           raw_dir=Path(raw) if raw else None)

    def as_generator_dict(self) -> dict:
        """gen_album.resolve_paths 的兼容字典结构。"""
        return {
            "root": self.home,
            "source": self.album_dir,
            "thumb_dir": self.thumb,
            "data_dir": self.data,
            "cache_dir": self.cache,
            "recycle_dir": self.recycle,
            "site_dir": self.site,
            "favorites_file": self.favorites,
        }

    def data_file(self, name: str) -> Path:
        return self.data / name

    def cache_file(self, name: str) -> Path:
        return self.cache / name

    def tool_file(self, name: str) -> Path:
        return self.tools / name

    def ensure_dirs(self) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.thumb.mkdir(parents=True, exist_ok=True)
        self.tools.mkdir(parents=True, exist_ok=True)


def load_config(cfg_path: Path) -> dict:
    """统一读取 config.json（不存在时返回空字典）。"""
    try:
        return json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def write_config(cfg_path: Path, cfg: dict) -> None:
    """原子写 config.json。"""
    cfg_path = Path(cfg_path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, cfg_path)
