#!/bin/sh
# TimeEcho 统一启动器：所有系统共用，读取同目录 timeecho.env。
# 服务管理器也可以在环境变量里覆盖 ALBUM_DIR / PYTHON / PORT。

SELF_DIR=$(cd "$(dirname "$0")" && pwd)

_ENV_ALBUM="$ALBUM_DIR"
_ENV_PYTHON="$PYTHON"
_ENV_PORT="$PORT"
[ -f "$SELF_DIR/timeecho.env" ] && . "$SELF_DIR/timeecho.env"
ALBUM_DIR="${_ENV_ALBUM:-$ALBUM_DIR}"
PYTHON="${_ENV_PYTHON:-$PYTHON}"
PORT="${_ENV_PORT:-$PORT}"

PYTHON="${PYTHON:-/usr/bin/python3}"
ALBUM_DIR="${ALBUM_DIR:-$SELF_DIR}"

cd "$SELF_DIR" || exit 1
set -- "$PYTHON" "$SELF_DIR/serve.py" --source "$ALBUM_DIR"
[ -n "$PORT" ] && set -- "$@" --port "$PORT"
exec "$@"
