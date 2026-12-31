# 在 Linux / OpenWrt 设备上部署 TimeEcho

设备只跑静态 HTTP 服务，不需要 Pillow、不需要 `exif_read.py`、不需要联网。详细 EXIF、GPS 地名都在电脑上由 `gen_album.py` 生成好，写进相册目录的 `.cache/`，设备只负责把文件发出去。

## 设计原则

**所有系统共享同一套 Python 程序，统一安装到 `/opt/timeecho`；只替换服务管理部分。**

| 系统 | 服务管理器 | 服务文件 | 配置文件 |
|---|---|---|---|
| OpenWrt / ImmortalWrt | procd | `/etc/init.d/timeecho` | `/etc/config/timeecho`（UCI） |
| Debian / Ubuntu | systemd | `/etc/systemd/system/timeecho.service` | `/opt/timeecho/timeecho.env` |
| Alpine | OpenRC | `/etc/init.d/timeecho` | `/opt/timeecho/timeecho.env` |
| Fedora / Arch | systemd | `/etc/systemd/system/timeecho.service` | `/opt/timeecho/timeecho.env` |

各系统都通过 `/opt/timeecho/run.sh` 启动同一份 `serve.py`；`run.sh` 读取 `/opt/timeecho/timeecho.env` 获得相册目录、Python 路径和端口。

本目录文件：

| 文件 | 作用 |
|---|---|
| `install.sh` | 跨平台一键安装：自动识别系统、拷程序、写配置、装服务、启动 |
| `run.sh` | 统一启动器，所有服务管理器共用 |
| `timeecho` | procd init 脚本（OpenWrt，从 UCI 读配置） |
| `uci-timeecho` | OpenWrt UCI 配置样例 |
| `timeecho.service` | systemd unit（Debian/Ubuntu/Fedora/Arch） |
| `timeecho.openrc` | OpenRC 服务脚本（Alpine） |

## 一、设备准备

只需 Python 3（标准库足够，无第三方依赖）：

```sh
# OpenWrt / ImmortalWrt
opkg update && opkg install python3

# Debian / Ubuntu
apt update && apt install -y python3

# Alpine
apk add python3

# Fedora
dnf install -y python3

# Arch
pacman -S --noconfirm python3
```

> 不需要 pip、Pillow、ffmpeg。`serve.py` 对 `exif_read.py` 是可选导入，缺了也能正常启动。

## 二、目录规划（路径由你决定）

程序目录固定 `/opt/timeecho`，相册目录可以相同，也可以分开（例如相册在 U 盘）：

```
/opt/timeecho/                ← 程序目录（所有系统一致）
  serve.py
  config.json
  run.sh                      ← 统一启动器
  timeecho.env                ← 运行配置（install.sh 生成）
  site/                       ← 前端页面
/etc/init.d/timeecho          ← OpenWrt(procd) / Alpine(OpenRC) 服务脚本
/etc/config/timeecho          ← OpenWrt UCI 配置（仅 OpenWrt）
/etc/systemd/system/timeecho.service  ← systemd 服务（仅 systemd 系统）

/mnt/sda1/05.photo/           ← 相册数据根目录（常见：U 盘/移动硬盘）
  *.avif / *.jpg / ...        ← 原图
  .albumdata/                 ← 持久化数据（用户操作产生）
                                ├─ admin.json    （管理密码哈希，前端拿不到）
                                ├─ delete.json   （回收站清单，随移入/恢复更新）
                                └─ recyclebin/   （用户移入回收站时创建：原图 + .thumbs/ 缩略图）
  .cache/                     ← 可重建派生数据（生成期产出）
    ├── thumbnail/            ← 缩略图
    ├── exif.json             ← EXIF 数据（Info 面板用）
    └── layout.bin / *.json
```

> 管理模式所需的 `admin.json` 随 `.albumdata/` 一起拷过去即可，路由器不需要 `--set-pwd`（那一步在 Windows 上做）。用户点「移入回收站」时，网页会把原图和缩略图搬进 `.albumdata/recyclebin/`，并更新 `delete.json`；恢复时搬回。定期把 `delete.json`（必要时连同 `recyclebin`）同步回 Windows，才能在彻底删除时保留完整记录。

## 三、一键安装

Windows 上执行 `python build_release.py` 会同时生成 `TimeEcho-linux.tar.gz`（约 34 MB，只含 `serve.py`、`config.example.json`、`tags.json`、`site/`、`deploy/linux/` 和文档，不含 exe/DLL/模型/GeoNames，shell 脚本保留可执行权限与 LF 换行）。把该包传到设备解压后进入 `TimeEcho/`：

```sh
tar -xzf TimeEcho-linux.tar.gz
cd TimeEcho
sh deploy/linux/install.sh /mnt/sda1/05.photo
```

在解压出的 TimeEcho 目录里可直接执行（脚本会自动向上找到 `serve.py` / `config.json` / `site/`），也可以把 `deploy/linux/` 整个目录拷到设备上执行：

```sh
# 方式 A：交互式，按提示输入相册目录
sh deploy/linux/install.sh

# 方式 B：命令行直接给相册目录
sh deploy/linux/install.sh /mnt/sda1/05.photo

# 可选：指定端口 / python / 程序目录（默认 /opt/timeecho）
PORT=50003 PYTHON=/usr/bin/python3 sh deploy/linux/install.sh /mnt/sda1/05.photo
```

`install.sh` 会依次完成：识别系统与服务管理器 → 拷贝共享程序到 `/opt/timeecho` → 写 `timeecho.env` → 安装对应服务并开启自启 → 同步 `timeecho.env` 的 `ALBUM_DIR` → 启动并打印状态。

> 脚本不会覆盖目标目录里已有的 `serve.py` / `config.json`，但会同步刷新 `site/`；请确认相册目录已包含 `.albumdata/` 与 `.cache/thumbnail/`。
>
> **程序文件从哪来**：`install.sh` 会从自身所在目录及上级目录自动寻找 `serve.py` + `site/`（以及 `config.json` 或 `config.example.json`），找到后拷到 `/opt/timeecho`。release 包不含 `config.json`，脚本会自动把 `config.example.json` 复制为 `/opt/timeecho/config.json`。若程序放在别处，用 `SRC_DIR=/data/TimeEcho sh install.sh /mnt/sda1/05.photo` 指定来源目录。

## 四、改配置（以后换路径 / 换端口）

**非 OpenWrt 系统**：编辑 `/opt/timeecho/timeecho.env`，然后重启服务：

```sh
cat /opt/timeecho/timeecho.env
# ALBUM_DIR='/mnt/sdb1/05.photo'
# PYTHON='/usr/bin/python3'
# PORT='50002'

vi /opt/timeecho/timeecho.env      # 改 ALBUM_DIR 或 PORT
systemctl restart timeecho         # systemd（Debian/Ubuntu/Fedora/Arch）
rc-service timeecho restart        # OpenRC（Alpine）
```

**OpenWrt**：用标准 `uci` 命令改（UCI 优先，`timeecho.env` 只是兜底）：

```sh
uci show timeecho
uci set timeecho.main.album_dir=/mnt/sdb1/05.photo
uci set timeecho.main.port=50003
uci commit timeecho
/etc/init.d/timeecho restart
```

`port` 留空时由程序目录里 `config.json` 的 `server.port` 决定（默认 50002）。每次启动都会带 `--source "$album_dir"`，`serve.py` 会把真实路径同步进 `/opt/timeecho/timeecho.env` 的 `ALBUM_DIR`，不用手改那个文件。

> 这里的 `album_dir` 即 **TimeEcho 读取并展示的相册目录**（对应 `timeecho.env` 的 `ALBUM_DIR`，唯一真相）；原始文件目录称为 `raw_dir`（对应 `config.json` 的 `raw_source_dir`），仅用于压缩与备份校验，详见 `ARCHITECTURE.md` §0。

## 五、服务管理

```sh
# systemd（Debian/Ubuntu/Fedora/Arch）
systemctl start|stop|restart|status timeecho
systemctl enable|disable timeecho

# OpenRC（Alpine）
rc-service timeecho start|stop|restart|status
rc-update add|del timeecho default

# procd（OpenWrt）
/etc/init.d/timeecho start|stop|restart|status|enable|disable
```

崩溃会自动拉起：systemd 用 `Restart=always`，procd 用 `respawn 3600 5 0`。

浏览器访问：

```
http://设备IP:50002/
```

端口以你配置的为准；若改过 `port`，用新端口。

## 六、也可手动启动（不走服务）

先用 `--source` 写一次路径配置再启动：

```sh
cd /opt/timeecho
python3 serve.py --source /mnt/sda1/05.photo --write-env     # 只写运行配置，不启动
python3 serve.py                                             # 正式启动（可选 --port）
```

或直接用统一启动器：`/opt/timeecho/run.sh`。`--source` 传相册根目录，会自动推导 `.cache/thumbnail` 和 `.albumdata`；`site/` 始终取 `serve.py` 同级的 `site/`。`--write-env` 只把 `ALBUM_DIR` 写入 `timeecho.env` 后退出，方便先确认。建议用 `python3`，部分系统上 `python` 不一定是 Python 3。

## 七、看日志 / 排查

```sh
# systemd
journalctl -u timeecho -f
systemctl status timeecho --no-pager

# OpenRC
tail -f /var/log/timeecho.log
rc-service timeecho status

# OpenWrt
logread -f | grep timeecho
uci show timeecho
/etc/init.d/timeecho status
```

浏览器打不开时按顺序查：

1. `python3 --version` 是否可用；
2. 相册目录配置（`timeecho.env` 或 `uci show timeecho`）是否指向真实存在的目录；
3. `$album_dir/.cache/exif.json` 是否存在（前端 Info 面板靠它）；
4. `ss -lntp | grep 50002` 或 `netstat -lntp | grep 50002` 端口是否在监听（若改过端口，用你配置的端口）；
5. 设备防火墙是否放行该端口（如 `iptables -I INPUT -p tcp --dport 50002 -j ACCEPT` 或 `ufw allow 50002`）。

## 八、职责边界：Windows 生成，设备只展示

| 环节 | 在哪做 | 涉及文件 |
|---|---|---|
| 扫描原图、解码 AVIF/WebP、生成缩略图 | **Windows** | `gen_album.py`、`bin/ffmpeg.exe` 等 |
| 提取 EXIF / GPS、离线地名反查、写 sidecar / `exif.json` | **Windows** | `gen_album.py`、`exif_read.py`、`geo_names.py`、`geo_data/` |
| 静态文件服务（原图 / 缩略图 / JSON / Range） | **设备** | 仅 `serve.py` + `config.json` + `site/` + 相册数据目录 |

**设备上不要带、也不需要带**：`gen_album.py`、`exif_read.py`、`geo_names.py`、`geo_data/`、`bin/`、任何测试截图。`serve.py` 只用 Python 标准库，`site/` 是纯静态 html/js/css。即使前端万一调到 `/api/info`，服务端也会直接返回提示，不在设备上解析原图、不写任何缓存。

## 九、常见注意点

- **U 盘挂载点会变**：重启后若从 `sda1` 变成 `sdb1`，改一下 `ALBUM_DIR`（或 `uci set timeecho.main.album_dir=...`）再 restart。更稳妥是在 `/etc/fstab` 里按 UUID 固定挂载。
- **相册目录要拷全**：`.cache/thumbnail/` 和 `.albumdata/` 是隐藏目录，拷贝时别漏掉（`scp -r` 整个目录）。
- **不带 `exif_read.py` 完全没问题**：前端只读静态 `exif.json`；万一某张旧图缺条目，`/api/info` 会返回明确提示而不是让服务崩掉。
- **配置改了要刷新浏览器**：`config.json` 里的缩放档位由 `serve.py` 实时读取，改完强刷页面即可。
