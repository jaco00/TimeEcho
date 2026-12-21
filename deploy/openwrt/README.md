# 在 OpenWrt 路由器上部署静态相册

路由器只跑静态 HTTP 服务，不需要 Pillow、不需要 `exif_read.py`、不需要联网。详细 EXIF、GPS 地名都在电脑上由 `gen_album.py` 生成好，写进相册目录的 `.cache/`，路由器只负责把文件发出去。

部署采用 OpenWrt 标准三件套：

| 文件 | 作用 | 装到哪 |
|---|---|---|
| `install.sh` | 一键安装：拷文件、写配置、装服务、启动 | 路由器任意目录，执行即可 |
| `photoalbum` | procd init 脚本，**不写死路径**，从 UCI 读 | `/etc/init.d/photoalbum` |
| `uci-photoalbum` | UCI 配置样例 | 由安装脚本生成 `/etc/config/photoalbum` |

## 一、路由器上要装什么

只需 Python3（标准库足够，无第三方依赖）：

```sh
opkg update
opkg install python3
```

> 不需要 pip、Pillow、ffmpeg。`serve.py` 对 `exif_read.py` 是可选导入，缺了也能正常启动。

## 二、目录规划（路径由你决定）

程序目录和相册目录可以相同，也可以分开（例如相册在 U 盘）：

```
/data/photo/              ← 程序目录（serve.py / config.json / site/）
  serve.py
  config.json
  site/                   ← 前端页面
/etc/init.d/photoalbum    ← 服务脚本（安装脚本生成）
/etc/config/photoalbum    ← UCI 配置（安装脚本生成）

/mnt/sda1/05.photo/       ← 相册数据根目录（常见：U 盘/移动硬盘）
  *.avif / *.jpg / ...    ← 原图
  .albumdata/             ← 持久化数据（用户操作产生）
                            ├─ admin.json    （管理密码哈希，前端拿不到）
                            ├─ delete.json   （回收站清单，随移入/恢复更新）
                            └─ recyclebin/   （用户移入回收站时创建：原图 + .thumbs/ 缩略图）
  .cache/                 ← 可重建派生数据（生成期产出）
    ├── thumbnail/        ← 缩略图
    ├── exif.json         ← EXIF 数据（Info 面板用）
    └── layout.bin / *.json
```

这两个路径**不存在任何写死的硬编码**，装的时候告诉安装脚本即可。

> 管理模式所需的 `admin.json` 随 `.albumdata/` 一起拷过去即可，路由器不需要 `--set-pwd`（那一步在 Windows 上做）。用户点「移入回收站」时，网页会把原图和缩略图搬进 `.albumdata/recyclebin/`，并更新 `delete.json`；恢复时搬回。路由器只是执行用户在网页上的操作，并不自己产生回收站目录。定期把 `delete.json`（必要时连同 `recyclebin`）同步回 Windows，才能在彻底删除时保留完整记录。

## 三、一键安装

先把程序文件 `serve.py`、`config.json`、`site/` 拷到路由器的程序目录（如 `/data/photo/`），再把 `deploy/openwrt/` 整个目录（含 `install.sh`、`photoalbum`、`uci-photoalbum`）拷到路由器，比如 `/tmp/photoalbum/`，然后：

```sh
cd /tmp/photoalbum

# 方式 A：交互式，按提示输入两个路径
sh install.sh

# 方式 B：命令行直接给路径（第一个=程序目录，第二个=相册目录，可省略表示相同）
sh install.sh /data/photo /mnt/sda1/05.photo

# 可选：指定端口 / python
PORT=50003 PYTHON=/usr/bin/python3 sh install.sh /data/photo /mnt/sda1/05.photo
```

安装脚本会依次完成：检查参数 → 写 UCI 配置 → 安装 init 脚本 → 设开机自启 → 写 `serve_state.json` → 启动并打印状态。程序文件需事先放到程序目录，脚本不会替你拷贝或覆盖它们。

> 安装脚本不会覆盖目标目录里已有的程序文件；请先把 `serve.py` / `config.json` / `site/` 放到程序目录，并确认相册目录已包含 `.albumdata/` 与 `.cache/thumbnail/`。

## 四、改配置（以后换路径 / 换端口）

所有部署参数集中在 `/etc/config/photoalbum`，用标准 `uci` 命令改：

```sh
# 查看
uci show photoalbum

# 改相册目录（比如 U 盘挂载点变了）
uci set photoalbum.main.album_dir=/mnt/sdb1/05.photo
uci commit photoalbum
/etc/init.d/photoalbum restart

# 改程序目录 / 端口 / python 同理
uci set photoalbum.main.app_dir=/data/photo
uci set photoalbum.main.port=50003
uci set photoalbum.main.python=/usr/bin/python3
uci commit photoalbum
/etc/init.d/photoalbum restart
```

也可以直接编辑 `/etc/config/photoalbum`，格式见本目录的 `uci-photoalbum`：

```
config photoalbum 'main'
	option app_dir '/data/photo'
	option album_dir '/mnt/sda1/05.photo'
	option python '/usr/bin/python3'
	option port '50002'
```

`port` 那一行删掉时，端口由程序目录里 `config.json` 的 `server.port` 决定（默认 50002）。服务脚本每次启动都会带 `--source "$album_dir"`，`serve.py` 会把真实路径写进 `$app_dir/serve_state.json`，所以不用手改那个文件。

## 五、服务管理

```sh
/etc/init.d/photoalbum start      # 启动
/etc/init.d/photoalbum stop       # 停止
/etc/init.d/photoalbum restart    # 重启
/etc/init.d/photoalbum status     # 看是否在运行（同时打印程序/相册路径）
/etc/init.d/photoalbum enable     # 开机自启
/etc/init.d/photoalbum disable    # 取消自启
```

崩溃会自动拉起：脚本里 `respawn 3600 5 0` 表示 5 秒后重启、无限重试。

浏览器访问：

```
http://路由器IP:50002/
```

端口以你配置的为准；若改过 `port`，用新端口。

## 六、也可手动启动（不走服务）

先用 `--source` 写一次路径配置再启动：

```sh
cd /data/photo
python3 serve.py --source /mnt/sda1/05.photo --write-state   # 只写配置，不启动
python3 serve.py                                             # 正式启动（可选 --port）
```

`--source` 传相册根目录，会自动推导 `.thumb` 和 `.albumdata`；`site/` 始终取 `serve.py` 同级的 `site/`。`--write-state` 只落盘路径后退出，方便先确认。建议用 `python3`，OpenWrt 上 `python` 不一定是 Python 3。

## 七、看日志 / 排查

```sh
logread -f | grep photoalbum          # 服务日志
uci show photoalbum                   # 确认当前配置
/etc/init.d/photoalbum status         # 确认进程与路径
```

浏览器打不开时按顺序查：

1. `python3 --version` 是否可用；
2. `uci show photoalbum` 的两个路径是否指向真实存在的目录；
3. `$album_dir/.cache/exif.json` 是否存在（前端 Info 面板靠它）；
4. `netstat -lntp | grep 50002` 端口是否在监听（若改过端口，用你配置的端口）；
5. 路由器防火墙是否放行该端口（Luci → 网络 → 防火墙 → 通信规则，或 `iptables -I INPUT -p tcp --dport 50002 -j ACCEPT`）。

## 八、职责边界：Windows 生成，路由器只展示

| 环节 | 在哪做 | 涉及文件 |
|---|---|---|
| 扫描原图、解码 AVIF/WebP、生成缩略图 | **Windows** | `gen_album.py`、`bin/ffmpeg.exe` 等 |
| 提取 EXIF / GPS、离线地名反查、写 sidecar / `exif.json` | **Windows** | `gen_album.py`、`exif_read.py`、`geo_names.py`、`geo_data/` |
| 静态文件服务（原图 / 缩略图 / JSON / Range） | **路由器** | 仅 `serve.py` + `config.json` + `site/` + 相册数据目录 |

**路由器上不要带、也不需要带**：`gen_album.py`、`exif_read.py`、`geo_names.py`、`geo_data/`、`bin/`、任何测试截图。`serve.py` 只用 Python 标准库，`site/` 是纯静态 html/js/css。即使前端万一调到 `/api/info`，服务端也会直接返回提示，不在路由器上解析原图、不写任何缓存。

## 九、常见注意点

- **U 盘挂载点会变**：重启后若从 `sda1` 变成 `sdb1`，只要 `uci set photoalbum.main.album_dir=...` 再 restart。更稳妥是在 `/etc/config/fstab` 里按 UUID 固定挂载。
- **相册目录要拷全**：`.cache/thumbnail/` 和 `.albumdata/` 是隐藏目录，拷贝时别漏掉（`scp -r` 整个目录）。
- **不带 `exif_read.py` 完全没问题**：前端只读静态 `exif.json`；万一某张旧图缺条目，`/api/info` 会返回明确提示而不是让服务崩掉。
- **配置改了要刷新浏览器**：`config.json` 里的缩放档位由 `serve.py` 实时读取，改完强刷页面即可。
