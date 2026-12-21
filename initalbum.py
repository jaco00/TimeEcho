#!/usr/bin/env python3
"""TimeEcho 相册初始化：配置相册目录 → 写入配置 → 设置管理密码。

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

PBKDF2_ITERATIONS = 200_000
ADMIN_FILE = "admin.json"
STATE_FILE = "serve_state.json"
CONFIG_FILE = "config.json"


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


def state_paths(here: Path, source: Path) -> dict:
    """与 serve.py --source / gen_album.write_serve_state 完全一致的五条路径。

    site 永远用程序目录下的 site/，与相册数据目录无关。
    """
    return {
        "source": str(source),
        "thumb": str(source / ".cache" / "thumbnail"),
        "data": str(source / ".albumdata"),
        "cache": str(source / ".cache"),
        "site": str(here / "site"),
    }


def default_source(here: Path) -> Path:
    """当前生效的相册目录：优先 serve_state.json，退回 config.json。"""
    state_path = here / STATE_FILE
    if state_path.is_file():
        try:
            value = json.loads(state_path.read_text(encoding="utf-8")).get("source")
            if value:
                return Path(value).expanduser()
        except Exception:  # noqa: BLE001
            pass
    cfg_path = here / CONFIG_FILE
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    source = Path(cfg.get("source_dir", "05.photo")).expanduser()
    return source if source.is_absolute() else (here / source).resolve()


def ask_source(here: Path) -> Path:
    current = default_source(here)
    prompt = f"  相册目录（直接回车用当前 {current}）: "
    for _ in range(3):
        try:
            raw = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return current
        if not raw:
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


def update_config_source(here: Path, source: Path) -> None:
    """同步 config.json 的 source_dir，让命令行直接跑 gen_album.py 也用同一目录。"""
    cfg_path = here / CONFIG_FILE
    if not cfg_path.is_file():
        return
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    if cfg.get("source_dir") == str(source):
        return
    cfg["source_dir"] = str(source)
    write_atomic_json(cfg_path, cfg)


def main() -> int:
    if not sys.stdin.isatty():
        print("  [error] 请在交互终端运行本脚本，不能通过管道或网页调用。", file=sys.stderr)
        return 2

    here = Path(__file__).resolve().parent
    print("\n  TimeEcho 相册初始化")
    print("  ① 配置相册目录  ② 写入配置  ③ 设置管理密码\n")

    source = ask_source(here)
    state = state_paths(here, source)
    write_atomic_json(here / STATE_FILE, state)
    update_config_source(here, source)

    # 目录骨架：源目录必须已存在且有照片；工作子目录不存在就建好。
    Path(state["data"]).mkdir(parents=True, exist_ok=True)
    Path(state["thumb"]).mkdir(parents=True, exist_ok=True)

    print(f"\n  已写入 {here / STATE_FILE}")
    for key in ("source", "thumb", "data", "cache", "site"):
        print(f"    {key:<7} {state[key]}")

    admin_path = Path(state["data"]) / ADMIN_FILE
    ask_password(admin_path)

    print("\n  初始化完成。下一步：")
    print("    python gen_album.py     # 生成索引与缩略图（自动启动 serve.py）")
    print("  或 python serve.py        # 只启动服务（索引已存在时）")
    print("  注意：相册目录已固定。以后要换目录，请重新运行本脚本，\n"
          "        不要试图在网页工具页里改（工具页目录为只读）。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
