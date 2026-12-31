#!/bin/sh
# TimeEcho 跨平台一键安装（OpenWrt / Debian·Ubuntu / Alpine / Fedora·Arch）
#
# 设计原则：不同系统共享同一套 Python 程序（serve.py + config.json + site/），
# 统一安装到 /opt/timeecho；只替换服务管理部分：
#   OpenWrt          -> procd   (/etc/init.d/timeecho + /etc/config/timeecho)
#   Debian/Ubuntu    -> systemd (/etc/systemd/system/timeecho.service)
#   Alpine           -> OpenRC  (/etc/init.d/timeecho)
#   Fedora/Arch      -> systemd (/etc/systemd/system/timeecho.service)
#
# 用法（在解压出的 TimeEcho 目录里可直接执行，install.sh 会向上找程序文件）：
#   sh deploy/linux/install.sh                        # 交互式
#   sh deploy/linux/install.sh /mnt/sda1/05.photo     # 指定相册目录
#   ALBUM_DIR=/mnt/sda1/05.photo sh deploy/linux/install.sh
#
# 可选环境变量：APP_DIR=/opt/timeecho PYTHON=/usr/bin/python3 PORT=50002 SRC_DIR=<程序源目录>

set -e

SELF_DIR=$(cd "$(dirname "$0")" && pwd)
APP_DIR="${APP_DIR:-/opt/timeecho}"
ALBUM_DIR="${ALBUM_DIR:-${1:-}}"
PYTHON="${PYTHON:-}"
PORT="${PORT:-}"
SRC_DIR="${SRC_DIR:-}"
SM=""
OS_NAME=""

say() { printf '\n  %s\n' "$*"; }
fail() { printf '\n  [错误] %s\n\n' "$*" >&2; exit 1; }

# 把字符串包成单引号安全的 shell 字面量
sh_quote() {
    _s=$1
    _out="'"
    while :; do
        case $_s in
            *\'*)
                _pre=${_s%%\'*}
                _s=${_s#*\'}
                _out="$_out$_pre'\\''"
                ;;
            *)
                _out="$_out$_s'"
                break
                ;;
        esac
    done
    printf '%s' "$_out"
}

# ---------- 1. 自动识别系统与服务管理器 ----------
detect_system() {
    if [ -f /etc/openwrt_release ] || [ -f /etc/immortalwrt_release ]; then
        OS_NAME="OpenWrt"; SM="procd"; return
    fi
    if [ -f /etc/alpine-release ]; then
        OS_NAME="Alpine"; SM="openrc"; return
    fi
    if [ -f /etc/os-release ]; then
        ID_VAL=$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"' | head -n1)
        case "$ID_VAL" in
            debian|ubuntu|fedora|arch|rhel|centos|rocky|almalinux|linuxmint|pop)
                OS_NAME="$ID_VAL"; SM="systemd"; return ;;
        esac
    fi
    if command -v systemctl >/dev/null 2>&1; then
        OS_NAME="systemd"; SM="systemd"; return
    fi
    fail "未识别的系统：仅支持 OpenWrt / Debian·Ubuntu / Alpine / Fedora·Arch"
}

# ---------- 2. 定位共享程序文件 ----------
# release 包不含 config.json（隐私配置），只带 config.example.json，因此二者任一即可。
find_payload() {
    if [ -n "$SRC_DIR" ]; then
        if [ -f "$SRC_DIR/serve.py" ] && [ -d "$SRC_DIR/site" ]; then
            (cd "$SRC_DIR" && pwd)
            return
        fi
        fail "SRC_DIR=$SRC_DIR 下找不到 serve.py 或 site/"
    fi
    for cand in "$SELF_DIR" "$SELF_DIR/../.." "$SELF_DIR/.." "$SELF_DIR/../../.."; do
        if [ -f "$cand/serve.py" ] && [ -d "$cand/site" ] \
           && { [ -f "$cand/config.json" ] || [ -f "$cand/config.example.json" ]; }; then
            (cd "$cand" && pwd)
            return
        fi
    done
    echo ""
}

detect_system

printf '\n========================================\n'
printf '  TimeEcho 安装（%s / %s）\n' "$OS_NAME" "$SM"
printf '========================================\n'

[ "$(id -u)" = "0" ] || fail "请用 root 执行（或 sudo）"
[ -z "$PYTHON" ] && PYTHON=/usr/bin/python3
command -v "$PYTHON" >/dev/null 2>&1 || PYTHON=$(command -v python3 || true)
[ -n "$PYTHON" ] || fail "找不到 python3，请先安装 Python 3"

if [ -z "$ALBUM_DIR" ]; then
    printf '\n相册数据目录（原图 + .cache/thumbnail + .albumdata）\n'
    printf '  直接回车与程序目录相同 [%s]：' "$APP_DIR"
    read -r ALBUM_DIR
fi
[ -n "$ALBUM_DIR" ] || ALBUM_DIR="$APP_DIR"

# ---------- 3. 拷贝共享程序（不覆盖已有文件） ----------
PAYLOAD_SRC=$(find_payload)
mkdir -p "$APP_DIR"
if [ -n "$PAYLOAD_SRC" ]; then
    say "程序来源：$PAYLOAD_SRC"
    for f in serve.py config.json config.example.json tags.json run.sh; do
        if [ -f "$PAYLOAD_SRC/$f" ] && [ ! -f "$APP_DIR/$f" ]; then
            cp "$PAYLOAD_SRC/$f" "$APP_DIR/$f"
            say "已拷贝 $f -> $APP_DIR/"
        fi
    done
    if [ ! -f "$APP_DIR/config.json" ] && [ -f "$PAYLOAD_SRC/config.example.json" ]; then
        cp "$PAYLOAD_SRC/config.example.json" "$APP_DIR/config.json"
        say "已拷贝 config.example.json -> $APP_DIR/config.json"
    fi
    if [ -d "$PAYLOAD_SRC/site" ]; then
        mkdir -p "$APP_DIR/site"
        cp -r "$PAYLOAD_SRC/site/." "$APP_DIR/site/"
        say "已拷贝 site/ -> $APP_DIR/site/"
    fi
else
    say "未在 $SELF_DIR 及其上级找到完整程序文件，将使用 $APP_DIR 里已有的程序"
fi
if [ ! -f "$APP_DIR/run.sh" ] && [ -f "$SELF_DIR/run.sh" ]; then
    cp "$SELF_DIR/run.sh" "$APP_DIR/run.sh"
fi
chmod +x "$APP_DIR/run.sh" 2>/dev/null || true

[ -f "$APP_DIR/serve.py" ]     || fail "$APP_DIR 下缺 serve.py，请把程序文件放到 $APP_DIR"
[ -f "$APP_DIR/config.json" ]  || fail "$APP_DIR 下缺 config.json"
[ -d "$APP_DIR/site" ]         || fail "$APP_DIR 下缺 site/ 前端目录"
[ -d "$ALBUM_DIR/.albumdata" ] || fail "$ALBUM_DIR 下缺 .albumdata，请先在电脑上用 gen_album.py 生成"
[ -d "$ALBUM_DIR/.cache/thumbnail" ] || fail "$ALBUM_DIR 下缺 .cache/thumbnail，请先在电脑上用 gen_album.py 生成"

# ---------- 4. 写共享运行配置 ----------
write_env() {
    env_file="$APP_DIR/timeecho.env"
    {
        printf '# TimeEcho 运行配置（由 install.sh 生成，改完重启服务生效）\n'
        printf 'ALBUM_DIR=%s\n' "$(sh_quote "$ALBUM_DIR")"
        printf 'PYTHON=%s\n' "$(sh_quote "$PYTHON")"
        printf 'PORT=%s\n' "$(sh_quote "$PORT")"
    } > "$env_file"
    say "已写入 $env_file"
}

# ---------- 5. 安装服务管理（各系统唯一不同的部分） ----------
install_procd() {
    command -v uci >/dev/null 2>&1 || fail "找不到 uci，这不是 OpenWrt 环境？"
    [ -f "$SELF_DIR/timeecho" ] || fail "找不到 $SELF_DIR/timeecho（procd 脚本）"
    # libuci 要求 /etc/config/<包名> 文件已存在：首次安装时该文件不存在，
    # 直接 uci set 会报 "uci: Entry not found" 并导致写入失败。先建空配置文件。
    mkdir -p /etc/config
    [ -f /etc/config/timeecho ] || : > /etc/config/timeecho
    # 首次安装时 timeecho.main 还不存在，uci -q delete 会返回非 0，
    # 不能让它触发 set -e 静默中止。
    uci -q delete timeecho.main || true
    uci set timeecho.main=timeecho || fail "写入 UCI 配置失败"
    uci set timeecho.main.app_dir="$APP_DIR" || fail "写入 UCI 配置失败"
    uci set timeecho.main.album_dir="$ALBUM_DIR" || fail "写入 UCI 配置失败"
    uci set timeecho.main.python="$PYTHON" || fail "写入 UCI 配置失败"
    if [ -n "$PORT" ]; then
        uci set timeecho.main.port="$PORT" || fail "写入 UCI 配置失败"
    else
        uci -q delete timeecho.main.port || true
    fi
    uci commit timeecho || fail "uci commit 失败"
    say "已写入 /etc/config/timeecho："
    uci show timeecho
    cp "$SELF_DIR/timeecho" /etc/init.d/timeecho
    chmod +x /etc/init.d/timeecho
    /etc/init.d/timeecho enable || true
    say "已安装 /etc/init.d/timeecho（procd）并开启自启"
}

install_systemd() {
    command -v systemctl >/dev/null 2>&1 || fail "找不到 systemctl"
    [ -f "$SELF_DIR/timeecho.service" ] || fail "找不到 $SELF_DIR/timeecho.service"
    cp "$SELF_DIR/timeecho.service" /etc/systemd/system/timeecho.service
    systemctl daemon-reload || fail "systemctl daemon-reload 失败"
    systemctl enable timeecho >/dev/null 2>&1 || true
    say "已安装 /etc/systemd/system/timeecho.service 并开启自启"
}

install_openrc() {
    command -v rc-update >/dev/null 2>&1 || fail "找不到 rc-update，这不是 OpenRC 环境？"
    [ -f "$SELF_DIR/timeecho.openrc" ] || fail "找不到 $SELF_DIR/timeecho.openrc"
    cp "$SELF_DIR/timeecho.openrc" /etc/init.d/timeecho
    chmod +x /etc/init.d/timeecho
    rc-update add timeecho default >/dev/null 2>&1 || true
    say "已安装 /etc/init.d/timeecho（OpenRC）并开启自启"
}

write_env
say "正在安装 $SM 服务..."
case "$SM" in
    procd)   install_procd ;;
    systemd) install_systemd ;;
    openrc)  install_openrc ;;
esac

# ---------- 6. 落盘路径并启动 ----------
cd "$APP_DIR"
"$PYTHON" serve.py --source "$ALBUM_DIR" --write-env || fail "写入 timeecho.env 的 ALBUM_DIR 失败"

case "$SM" in
    procd)
        /etc/init.d/timeecho restart || fail "启动 procd 服务失败"
        /etc/init.d/timeecho status || true
        ;;
    systemd)
        systemctl restart timeecho || fail "启动 systemd 服务失败"
        systemctl --no-pager status timeecho || true
        ;;
    openrc)
        rc-service timeecho restart || fail "启动 OpenRC 服务失败"
        rc-service timeecho status || true
        ;;
esac

say "安装完成。"
say "浏览器访问 http://设备IP:${PORT:-50002}/"
printf '\n'
