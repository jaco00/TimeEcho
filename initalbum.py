#!/usr/bin/env python3
"""TimeEcho 相册初始化：配置相册目录 → 从模板生成/更新配置 → 设置管理密码。

用法（在 Windows 终端交互运行）：
    python initalbum.py

只在交互终端运行；相册目录与管理密码都通过交互输入，不把密码写进命令行
历史。做完这一步，serve.py 与工具页的相册目录就固定下来，工具页不再允许
改目录（否则会绕过管理密码：见 ARCHITECTURE.md §7）。
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

import path_config as pc

PBKDF2_ITERATIONS = 200_000
ADMIN_FILE = pc.ADMIN_FILE
CONFIG_FILE = pc.CONFIG_FILE
CONFIG_EXAMPLE = pc.CONFIG_EXAMPLE


def hash_password(password: str, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "version": 1,
        "salt": salt.hex(),
        "hash": digest.hex(),
        "iterations": PBKDF2_ITERATIONS,
    }


def write_atomic_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def default_source(here: Path) -> Path | None:
    """当前生效的相册目录：只读 timeecho.env 的 ALBUM_DIR；未配置返回 None。"""
    value = pc.read_runtime_env(here).get(pc.ENV_ALBUM_KEY)
    if not value:
        return None
    source = Path(value).expanduser()
    return source if source.is_absolute() else (here / source).resolve()


def ask_source(here: Path) -> Path:
    current = default_source(here)
    prompt = "  相册目录: " if current is None else f"  相册目录（直接回车用当前 {current}）: "
    for _ in range(3):
        try:
            raw = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            if current is None:
                raise SystemExit("  [error] 未指定相册目录，已取消。")
            return current
        if not raw:
            if current is None:
                print("  [提示] 尚未配置相册目录，请输入已存在的目录。\n")
                continue
            return current
        path = Path(raw.replace('"', "")).expanduser()
        if not path.is_absolute():
            path = (here / path).resolve()
        if path.is_dir():
            return path
        print(f"  [提示] 目录不存在：{path}，请重新输入。\n")
    raise SystemExit("  [error] 三次输入都不是有效目录，已取消。")


def ask_password(admin_path: Path) -> None:
    print("\n  管理密码（直接回车 = 不设密码 / 关闭管理模式）")
    for _ in range(3):
        try:
            first = getpass.getpass("  设置管理密码: ")
            if not first:
                if admin_path.exists():
                    admin_path.unlink()
                    print("  已清空管理密码（管理模式关闭）。")
                else:
                    print("  未设置密码。")
                return
            second = getpass.getpass("  再输入一次确认: ")
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if first == second:
            write_atomic_json(admin_path, hash_password(first))
            print(f"  已写入 {admin_path}")
            return
        print("  两次输入不一致，请重试。\n")
    raise SystemExit("  [error] 三次输入均不一致，已取消。")


def ensure_config(here: Path) -> Path:
    """首次使用时从脱敏模板生成 config.json；已有配置绝不覆盖。"""
    cfg_path = here / CONFIG_FILE
    if cfg_path.is_file():
        return cfg_path
    tpl = here / CONFIG_EXAMPLE
    if not tpl.is_file():
        raise SystemExit(f"  [error] 缺少模板 {tpl}，无法生成 {cfg_path}。")
    cfg = json.loads(tpl.read_text(encoding="utf-8"))
    pc.write_config(cfg_path, cfg)
    print(f"\n  已从模板生成 {cfg_path}")
    return cfg_path


def update_env_album(here: Path, source: Path) -> Path:
    """同步 timeecho.env 的 ALBUM_DIR，让所有入口都从同一处取得相册目录。"""
    return pc.write_runtime_env(here, {pc.ENV_ALBUM_KEY: str(source)})


def main() -> int:
    if not sys.stdin.isatty():
        print("  [error] 请在交互终端运行本脚本，不能通过管道或网页调用。", file=sys.stderr)
        return 2

    here = Path(__file__).resolve().parent
    print("\n  TimeEcho 相册初始化")
    print("  ① 配置相册目录  ② 从模板生成/更新配置  ③ 设置管理密码\n")

    source = ask_source(here)
    ensure_config(here)
    env_file = update_env_album(here, source)
    cfg = pc.load_config(here / CONFIG_FILE)
    paths = pc.AlbumPaths.compose(here, source, cfg=cfg)

    # 目录骨架：源目录必须已存在且有照片；工作子目录不存在就建好（统一由 AlbumPaths 组合）。
    paths.ensure_dirs()

    print(f"\n  已写入 {env_file}")
    for key, val in (("source", paths.album_dir), ("thumb", paths.thumb),
                     ("data", paths.data), ("cache", paths.cache), ("site", paths.site)):
        print(f"    {key:<7} {val}")

    admin_path = paths.data / ADMIN_FILE
    ask_password(admin_path)

    print("\n  初始化完成。下一步：")
    print("    python gen_album.py     # 生成索引与缩略图（自动启动 serve.py）")
    print("  或 python serve.py        # 只启动服务（索引已存在时）")
    print("  注意：相册目录已固定。以后要换目录，请重新运行本脚本，\n"
          "        不要试图在网页工具页里改（工具页目录为只读）。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
