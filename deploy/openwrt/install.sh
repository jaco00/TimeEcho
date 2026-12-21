#!/bin/sh
# TimeEcho 一键安装脚本（OpenWrt / ImmortalWrt）
#
# 把本目录整体拷到路由器任意位置后执行：
#   sh install.sh                           # 交互式，逐项确认
#   sh install.sh /data/photo               # 程序目录；相册目录默认同它
#   sh install.sh /data/photo /mnt/sda1/05.photo
#
# 可选环境变量：PYTHON=/usr/bin/python3 PORT=50002
# 也可以用 UCI 直接装：uci set photoalbum.main.album_dir=... 等，见 README。

set -e

SELF_DIR=$(cd "$(dirname "$0")" && pwd)
INIT_SRC="$SELF_DIR/photoalbum"

say() { printf '\n  %s\n' "$*"; }
fail() { printf '\n  [错误] %s\n\n' "$*" >&2; exit 1; }

printf '\n========================================\n'
printf '  TimeEcho 安装\n'
printf '========================================\n'

# 1. 收集参数（命令行 > 环境变量 > 交互 > 默认值）
APP_DIR="${1:-}"
ALBUM_DIR="${2:-}"
PYTHON="${PYTHON:-/usr/bin/python3}"
PORT="${PORT:-}"

if [ -z "$APP_DIR" ]; then
    printf '\n程序目录（放 serve.py / config.json / site/）\n'
    printf '  直接回车用 /data/photo：'
    read -r APP_DIR
fi
[ -n "$APP_DIR" ] || APP_DIR=/data/photo

if [ -z "$ALBUM_DIR" ]; then
    printf '\n相册数据目录（原图 + .cache/thumbnail + .albumdata）\n'
    printf '  直接回车与程序目录相同 [%s]：' "$APP_DIR"
    read -r ALBUM_DIR
fi
[ -n "$ALBUM_DIR" ] || ALBUM_DIR="$APP_DIR"

# 2. 基本检查
[ "$(id -u)" = "0" ] || fail "请用 root 执行（或 sudo）"
[ -f "$INIT_SRC" ] || fail "找不到 $INIT_SRC，请把 deploy/openwrt 整个目录拷过来"
command -v uci >/dev/null 2>&1 || fail "找不到 uci，这不是 OpenWrt 环境？"

# 3. 准备程序目录：优先从安装包拷贝；若目标已存在则保留用户现有文件
mkdir -p "$APP_DIR"
for f in serve.py config.json; do
    if [ -f "$SELF_DIR/$f" ] && [ ! -f "$APP_DIR/$f" ]; then
        cp "$SELF_DIR/$f" "$APP_DIR/$f"
        say "已拷贝 $f -> $APP_DIR/"
    fi
done
if [ -d "$SELF_DIR/site" ]; then
    mkdir -p "$APP_DIR/site"
    cp -r "$SELF_DIR/site/." "$APP_DIR/site/"
    say "已拷贝 site/ -> $APP_DIR/site/"
fi

[ -f "$APP_DIR/serve.py" ]   || fail "$APP_DIR 下缺 serve.py，请先拷贝程序文件"
[ -f "$APP_DIR/config.json" ] || fail "$APP_DIR 下缺 config.json"
[ -d "$APP_DIR/site" ]        || fail "$APP_DIR 下缺 site/ 前端目录"
[ -d "$ALBUM_DIR/.albumdata" ] || fail "$ALBUM_DIR 下缺 .albumdata，请先在电脑上用 gen_album.py 生成"
[ -d "$ALBUM_DIR/.cache/thumbnail" ] || fail "$ALBUM_DIR 下缺 .cache/thumbnail，请先在电脑上用 gen_album.py 生成"

# 4. 写 UCI 配置（OpenWrt 标准做法）
uci -q delete photoalbum.main
uci set photoalbum.main=photoalbum
uci set photoalbum.main.app_dir="$APP_DIR"
uci set photoalbum.main.album_dir="$ALBUM_DIR"
uci set photoalbum.main.python="$PYTHON"
if [ -n "$PORT" ]; then
    uci set photoalbum.main.port="$PORT"
else
    uci -q delete photoalbum.main.port
fi
uci commit photoalbum
say "已写入 /etc/config/photoalbum："
uci show photoalbum

# 5. 安装 init 脚本并设为开机自启
cp "$INIT_SRC" /etc/init.d/photoalbum
chmod +x /etc/init.d/photoalbum
/etc/init.d/photoalbum enable || true
say "已安装 /etc/init.d/photoalbum 并开启自启"

# 6. 先把路径落盘一次，再启动服务
cd "$APP_DIR"
"$PYTHON" serve.py --source "$ALBUM_DIR" --write-state || fail "写入 serve_state.json 失败"
/etc/init.d/photoalbum restart
/etc/init.d/photoalbum status || true

say "安装完成。"
say "浏览器访问 http://路由器IP:${PORT:-50002}/"
printf '\n'
