# AGENTS.md — TimeEcho 项目开发指南

项目名称：**TimeEcho（岁月拾影）**，静态离线相册。

本文件供 AI Agent 在修改代码前阅读。文档描述的是**当前源码的真实实现**；如与代码冲突，以代码为准并修正文档。

---

## 1. 项目定位（最重要的约束）

一套个人照片相册：**Windows 上生成一次，把整个相册目录复制到展示端只读浏览**。展示端可以是 Windows 本机、NAS、路由器或任意能跑 Python 的设备。

**完整数据流图和目录结构见 `ARCHITECTURE.md` §1（架构唯一真相）。** 这里只列 AI 改代码时必须遵守的硬约束：

- **职责边界**：所有重活（扫描照片、EXIF/Pillow、缩略图、数据生成）只在 Windows 生成期完成；展示端不扫描、不装 Pillow、不解析 EXIF、不重算数据。
- **两类数据分离（核心约束）**：`.albumdata/` = **持久化数据**（`delete.json`、`cover.json`、`admin.json`、`favorites.txt`、`recyclebin/`），用户操作产生，**生成端只读不覆盖，必须备份**；`.cache/` = **可重建派生数据**（`thumbnail/` 缩略图 + `layout.bin`/`*.json`/`cache.json`/`errors.log` 等），**整个删掉重跑 `gen_album.py` 即恢复**。改代码时严格分清哪些写 data、哪些写 cache。
- **相册数据的唯一真相在服务端，不在浏览器（用户 2026-12-20 明确要求）**：收藏、删除、封面、回收站、AI 标签清单等**相册业务数据**必须以服务端持久化文件（`<相册>/.albumdata/`，如 `favorites.txt`、`delete.json`、`cover.json`）为权威，并通过 `serve.py` 的 API 读写；**绝不能把 localStorage 当相册数据的存储终点**，否则换浏览器/清缓存就丢（收藏功能最初只写 `localStorage.pa_fav`，后已改为 `GET/POST /api/favorites` 落 `favorites.txt`，这个错误不要重犯）。浏览器的 `localStorage` 只允许放 UI 偏好与临时状态——主题 `pa_theme`、任务认领 `pa_trans_job`/`pa_cls_job`、用户手改过的输入值等——这些丢了不影响相册内容。新增任何需要持久化的用户数据时，一律先加服务端接口写 `.albumdata/`，前端只做展示与调用。
- **缩略图位置**：生成期写进**`.cache/thumbnail/`**（mirror 布局，文件名 = 原图路径去扩展名 + `.webp`）；展示端经 `/thumb/` URL 映射读它。
- **`/data/` 一拆二**：前端 URL 不变，服务端先查 `.albumdata/<file>`、不存在再回退 `.cache/<file>`。
- **复制粒度**：复制的是**整个相册目录**（原图 + `.albumdata/` + `.cache/`），程序文件（serve.py、site/）单独部署。换设备数据原样搬，不用重新生成。
- **离线**：地图用 **MapLibre + 本地 PMTiles 单文件存档**（`site/map.pmtiles`，Esri 街道图 z1–6，由 `fetch_tiles.py` 下载的瓦片转换而成），运行时不加载在线瓦片、不请求外部 API；**服务端必须支持 HTTP Range**（本项目 `serve.py` 已支持，默认 `python -m http.server` 不支持）。地名来自本地 `geo_data/`（GeoNames）。
- **无数据库、无构建**：前端是原生三件套，数据是一次性生成的 JSON + 定长二进制；目标约 6 万张照片，展示端可能是低功耗 ARM 路由器。
- **磁盘进度条**：**左侧栏底部**双色条由 `/api/storage` 提供数据——绿=相册目录占用、蓝=同盘其他文件、剩余=空闲，文字显示「已用 / 总容量」。用标准库 `shutil.disk_usage`（跨平台），目录 walk 累加结果缓存 5 分钟（十几万文件约 1–2 秒），接口失败前端自动隐藏，不影响相册。
- **布局与主题**：视图导航在**左侧固定侧栏**（时间线/相册/收藏/地图/回收站）；顶栏只有搜索、信息开关、黑夜模式开关、缩放、管理；两个开关共用 `.pill-toggle` 胶囊（描边 SVG 图标 + 文字 + 蓝色小开关，信息开关常驻不隐藏），图标风格统一、不用 emoji；照片计数与磁盘占用在侧栏底部，共用图标列、文字与进度条左对齐，其下是无外框的服务端状态行（上方同款 1px 分隔线，绿点与上方图标同列对齐、TimeEcho + Ver 0.0.1，版本号改 `site/index.html` 的 `.status-ver`）。黑夜/白天由 `html.light` + CSS 变量切换，默认黑夜，选择记在 localStorage `pa_theme`；`head` 内同步脚本防闪屏。品牌图深浅两版同尺寸（`brand.png` / `brand-light.png`），灯箱恒暗。改布局时记得同步 `--sidebar-w`（窄屏 62px）与 `.map-wrap` 的 left。
- **双模式是全局约定**：以后每个页面、每个新面板都必须同时支持黑夜/白天，沿用 `html.light` + CSS 变量，不要做只能单色显示的界面。
- **相册生成工具**：侧栏「工具」下的网页面板只在服务端 Windows 时可点。`serve.py` 独占 HTTP 并用 `Popen` 启动 `gen_album.py --no-serve`；两者之间只用命令行参数 + `.cache/tools/import-status.json` / `import-progress.jsonl` 文件交接，不用管道、不开第二个端口、不做自定义协议。网页启动的实例**绝不能**触发 `auto_start_server()` 杀掉服务。相册目录由独立 `initalbum.py` 初始化（写 timeecho.env 的 ALBUM_DIR + 建目录骨架 + 设密码），不经过网页；`/api/tools/start` 忽略请求体 `source`，只认服务端 `self.photos`，工具页目录框只读——因为 admin.json 在相册目录内、Cookie 用其 hash 签名，网页改目录等于绕过鉴权。无密码时工具页不拦截，避免死锁。状态卡的进度用 `progress`（= `done + reused`，不能 `done + cached`，断点复用会重复计数）；速度/剩余时间由 serve.py 算好后下发，运行轮询 0.8s、待机 2.5s。生成器在所有照片处理完即写 `done`，索引写入期间保持该状态但 message 说明在收尾，非 0 退出由 serve.py 纠正为 `error`。

---

## 2. 技术栈与目录结构

**前端**：原生 HTML + CSS + JavaScript，**没有** Svelte / React / Vue / Vite / webpack，也**没有** `package.json`。浏览器直接加载 `site/index.html`。第三方库是 **MapLibre GL JS** 和 **pmtiles.js**（都在 `site/vendor/`，地图底图），本地引入不走 CDN。

**后端**：Python 3。生成器依赖 Pillow 13+（AVIF 解码）和 Rich（进度条），缺失时自动 pip 安装；HTTP 服务 `serve.py` **只用标准库**（`http.server`），展示端不需要任何第三方包。ffmpeg/ffprobe 由用户放在 `bin/`，不自动下载。

**目录树见 `ARCHITECTURE.md` §1**，此处只强调两条：

- `site/` 是**唯一前端真相**，直接改它，改完立即生效；`templates/` 目录已废弃删除，生成器不会再覆盖前端。
- 数据都写在**相册源目录**下：持久化在 `.albumdata/`、派生在 `.cache/`，不落在程序目录；程序目录只放代码、`site/`、`timeecho.env` 和 `config.json`。

---

## 3. 配置与路径约定

**目录术语（全项目统一，定义详见 `ARCHITECTURE.md` §0）**：
- `album_dir` = **TimeEcho 读取并展示的目录**（含照片产物、`.albumdata/`、`.cache/`）；配置键为 `timeecho.env` 的 `ALBUM_DIR`，命令行 `--source`，Linux UCI `album_dir`。
- `raw_dir` = **原始文件目录**（未压缩的 RAW 照片/视频，批量压缩输入与备份校验比对源）；配置键为 `raw_source_dir`。
- `album_rel` 相对 `album_dir`，`source_rel` 相对 `raw_dir`；两者可以不同（源文件移动过），压缩时按 `source_rel` 找输入、按 `album_rel` 写产物。

- 配置只有根目录一个 `config.json`，**没有** `config/config.local.json` 机制。改路径请改配置或命令行 `--source`，不要改源码。
- 目录组合统一走 `path_config.py` 的 `AlbumPaths`（`from_config` / `compose`）；`timeecho.env` 的 `ALBUM_DIR` 是相册目录的唯一真相，`config.json` 只配行为参数、程序目录自动推导；`initalbum.py`、`gen_album.py`、`serve.py` 都从其取 `album_dir`、`raw_dir`、`.albumdata`、`.cache`、`.cache/thumbnail`、`.cache/backup`、`site` 等，不要在新代码里再手写路径拼接。备份包 `backup_*.zip` 放 `.cache/backup` 且只保留最新；`photo_list_*.json` 留在 `.albumdata` 供批量压缩使用。
- `ALBUM_DIR`（`album_dir`，写在 `timeecho.env`）是唯一需要配置的路径：持久化写进 `<album_dir>/.albumdata`，派生写进 `<album_dir>/.cache`（含 `thumbnail/`）。`output` 与 `favorites_file` 里的相对路径直接相对 `album_dir`，如 `.cache/thumbnail`、`.albumdata/recyclebin`，不要重复写目录名；旧配置首段带源目录名（如 `05.photo/.cache/thumbnail`）仍兼容，解析时自动去掉。
- `serve.py --source DIR` 把相册目录原子写入 `timeecho.env` 的 `ALBUM_DIR`（`--write-env` 只写不启动），之后直接 `python3 serve.py` 即可；路由器上由 init 脚本每次带 `--source` 启动以跟随 UCI 的 `album_dir`。
- 路径处理用 `pathlib`；相对路径一律以程序目录为基准；不假设 Windows/Linux 分隔符相同。
- **不要在源码里硬编码个人路径、盘符或路由器 IP。** 配置里的示例路径属于本机状态，见 §10。

生成器常用命令（写文档/回答用户时以此为准）：

```
python gen_album.py                        # 增量生成 + 自动起服务
python gen_album.py --no-serve              # 只生成
python gen_album.py --source DIR            # 指定相册根目录
python gen_album.py --refresh-exif          # 只重解析 EXIF，复用缩略图
python gen_album.py --regen-thumbs          # 强制重生成缩略图
python gen_album.py --force                 # 全量重建
python initalbum.py                         # 初始化相册目录 + 写配置 + 设置管理密码（唯一推荐入口）
python gen_album.py --set-pwd               # 旧版兼容入口，不建议再用
python gen_album.py --purge-recycle         # 把相册回收站里的条目移入系统回收站
python gen_album.py --keep-recycle          # 跳过删除提示，保留记录
```

---

## 4. 数据格式契约

**完整字段表和数据文件说明见 `ARCHITECTURE.md` §2（架构唯一真相），不要在本文件复制一份。**

要点速记：`layout.bin` 定长 40 字节/条、小端序、按 `ts` 倒序、schema v3（`thumbId` 为 u32），前端唯一加载它。`albums.json` 的封面默认 = 相册里 `ts` 最新的一张，若持久化文件 `cover.json` 有手动指定则被覆盖（见 ARCHITECTURE §6.4）。

**任何二进制字段或池索引的改动，必须同时改** `gen_album.py` 的打包/解包、`site/app.js` 的解析、`schema.json`、`ARCHITECTURE.md` §2 四处，保证唯一真相同步。

**转码产物防重复标记（见 `te_metadata.py`）**：图片转码后由纯 Python ISOBMFF 盒子注入 XMP（不重编码像素），视频转码时由 ffmpeg `-metadata` 写容器标签，均为 `TimeEcho:Transcoded=true`、`TimeEcho:Profile`（图片 `avif-q85`、视频 `hevc-qsv-21` 等）、`TimeEcho:Version=1`、`TimeEcho:SourceFormat`、`TimeEcho:SourceSize`。批量转码与网页上传只要遇到「浏览器可显示格式 + `TimeEcho:Transcoded=true`」就原样保留/复制，不再转码；不要为此引入 exiftool 等外部依赖。

---

## 5. AI Agent 工作流

1. **理解**：读本文件 + README.md + 相关源码。前端只认 `site/`，别去找 `templates/`。
2. **分析**：定位模块、确认真实实现、判断影响范围（尤其是否动到数据格式和前后端契约）。不要只凭文档推断代码。
3. **实现**：最小改动，复用现有函数，不换技术栈，不加依赖，不碰无关文件。
4. **验证**：`python -m py_compile *.py`、`node --check site/app.js`；能起本地服务就实测。无法测试要明确说明。
5. **汇报**：改了什么 / 哪些文件 / 为什么 / 测了什么 / 结果 / 遗留问题。

`site/index.html` 里的资源带 `?v=YYYYMMDDx` 版本号。**每次改前端都要升版本号**，否则浏览器缓存旧文件。

---

## 6. 前端开发规则（site/）

- **改 UI 前先读 `UI_DESIGN.md`**：视觉 Token、已确认的 PC 顶栏方案、公共组件约定、响应式与性能验收基线都在那里；本文件只管架构与开发流程硬约束。
- 纯原生 JS，无框架、无打包。一个 `app.js` + 一个 `style.css`。
- 照片墙是**真虚拟滚动**：预计算分组行坐标，只绘制视口附近图块（`updateVirtualWall`）。不要改回一次性渲染全量 DOM。
- 多选态在每次重绘时重新套用（`refreshTileSelection`），不能只在创建时设置。
- 点图片 = 进灯箱；点左上角圆圈 = 选择；点日期标题圆圈 = 全选当天。圆圈默认隐藏、悬停显示。
- 删除/恢复/下载调用同源管理 API；Cookie 鉴权，前端状态不能当安全边界。
- 虚拟滚动下注意布局稳定（图块尺寸预先算好）、图片懒加载、无横向滚动、移动端适配。
- 品牌字「TimeEcho 岁月拾影」和 favicon 在 `index.html` / `style.css`，改前端时别覆盖掉。

---

## 7. 后端开发规则

- `serve.py` 只用标准库，保持展示端（含路由器）零依赖。任何新接口都要能在没有 Pillow 的机器上跑。
- 静态映射：`/data/` 先查 `.albumdata/<file>`、不存在再回退 `.cache/<file>`（前端 URL 不变）；`/thumb/` → `.cache/thumbnail/`；`/photos/` → 原图。`admin.json` 静态访问 404，`delete.json`/`cover.json` 走 no-cache。
- 任何含 `/recyclebin/` 的路径一律 404；命中 `delete.json` 的原图也不下发。
- 管理接口：`/api/admin/{session,login,logout,download,recycle,restore,cover}`。密码 PBKDF2 + 随机盐，`hmac.compare_digest` 校验，签名 Cookie 12 小时，错 5 次锁 60 秒。
- 下载：ZIP_STORED 流式打包（不压缩 AVIF/JPG），上限 500 张 / 4 GB，临时 zip 用系统 tempfile、发完即删；动态照片带配对 mp4。
- 写持久化文件（`delete.json` / `cover.json`）要加锁（`ThreadingHTTPServer` 多线程）+ 原子替换；启动时扫描 `.albumdata/recyclebin` 补登记，防崩溃中途。
- 删除是**软删除**：原图移进 `.albumdata/recyclebin/<原相对路径>`，缩略图一起搬进 `.albumdata/recyclebin/.thumbs/`，元数据保留。真正删除只在 Windows 上做。

---

## 8. 照片数据安全

- 原图默认**只读**访问；生成期不改动原图内容、不写 EXIF、不往原图目录根塞中间文件（派生数据在 `.cache/`、持久化数据在 `.albumdata/`，都是源目录下的专用子目录）。
- 只有用户明确授权，才能移动/删除照片；软删除与彻底删除的范围和后果要说清楚。
- 不上传照片到任何外部服务；地名反查走本地 GeoNames。
- 网页管理态可「清空回收站」；命令行 `gen_album.py --purge-recycle`（或交互答 `y`）是把 `.albumdata/recyclebin` 中记录在案的条目**移入系统回收站**（Windows 可恢复），不直接 unlink、不触碰相册原图目录；只有全部关联产物移入成功才从 `delete.json` 移除对应记录。

---

## 9. 性能要求

- 生成期：多进程（默认 8，CPU 核少自动降）、增量缓存 + 断点续传、指纹分离（`_thumb_fp`/`_exif_fp`/`_video_fp`），缩略图和 EXIF 独立刷新。
- 服务期：标准库线程服务 + Range 支持；不缓存整张大图到内存；ZIP 分块流式发送。
- 前端：虚拟滚动 + 懒加载，避免一次性渲染 6 万个 DOM。
- 不为微小优化引入明显复杂度。

---

## 10. 文档维护

项目实际存在的文档（就这五份，不要为凑模板新建空文件）：

| 文件 | 职责 | 谁维护 |
|---|---|---|
| `README.md` | 快速入口：功能、启动、常用命令、管理模式、部署链接、FAQ 摘要。保持简短 | 面向所有访客（GitHub 首页渲染它） |
| `ARCHITECTURE.md` | **架构与实现的唯一真相**：数据流图、目录结构、`layout.bin` 字段契约、生成流程、GPS、管理模式实现、配置参考 | 改代码时同步这里 |
| `UI_DESIGN.md` | **前端 UI/UX 设计唯一真相**：Quiet Gallery 定位、双主题设计 Token、PC 顶栏方案 B、公共组件与交互规范、响应式与性能验收基线、AI 改前端 SOP | 改前端样式/交互时同步这里 |
| `AGENTS.md`（本文件） | AI 开发约定、工作流、规则、优先级 | 规则变更时更新 |
| `deploy/linux/README.md` | 跨平台部署细节（自动识别系统、`/opt/timeecho`、procd/systemd/OpenRC、UCI/环境配置、排查） | 部署相关 |

**唯一真相原则**：架构、数据格式、实现细节只在 `ARCHITECTURE.md` 写一份。README 只放链接和使用摘要，本文件 §4 只放速记并指向架构文档。不要在多处复制同一张字段表——过去就出现过 README 写 "schema v2" 而代码是 v3 的不一致。改二进制字段时同步：`gen_album.py`、`site/app.js`、`schema.json`、`ARCHITECTURE.md` §2。

---

## 11. 发布到 GitHub 前必做

当前 `timeecho.env`（`ALBUM_DIR=<本机相册目录>`）与 `config.json` 含本机路径，`serve.log`、`gen_fix.log`、`admin.json`（若在仓库内）含本地信息或密码哈希。`bin/` 下的可执行文件不入库；`bin/vmaf.json` 是文本配置例外入库。给终端用户分发时，用 `python build_release.py` 默认同时生成 Windows zip（自带 `bin/` 工具，解压即用）与 Linux tar.gz（`TimeEcho-linux.tar.gz`，白名单只含 `serve.py` 及其运行时依赖模块、`timeecho.env.example`、`config.example.json`、`tags.json`、`site/`、`deploy/linux/`、文档/LICENSE；不含 exe/DLL/模型/GeoNames/生成期脚本，tar 内 shell 脚本保留 755 权限与 LF 换行）。该脚本会排除 `config.json`、`timeecho.env`、`admin.json`、`.cache/`、`.albumdata/`、`models/`、`site/maps.bak/` 等隐私/可重建数据，并校验包内无隐私文件与危险权限。

发布前需要：

1. 仓库已提供 `config.example.json`（路径是占位示例）。Windows 端 `python initalbum.py` 首次运行会自动从模板生成 `config.json` 并填入用户所选 `album_dir`（已有配置不覆盖）；Linux 端 `deploy/linux/install.sh` 同样自动复制模板；也可手工复制后修改。真实 `config.json` 已被 `.gitignore` 排除。
2. `.gitignore` 至少包含：`config.json`、`timeecho.env`、`admin.json`、`*.log`、`bin/`、`__pycache__/`、`.albumdata/`、`.cache/`、原图目录（`.albumdata/` 含回收站和封面等个人数据，`.cache/` 含全部派生数据，都不入库）。`bin/` 里只例外保留 `bin/vmaf.json`；avifenc / avifdec / magick / ffmpeg / ffprobe 的二进制不提交到仓库，只通过 `build_release.py` 打进 release zip。`site/maps/` 与 `site/maps.bak/` 原始瓦片可由 `fetch_tiles.py` 重新下载，已排除；`site/map.pmtiles`（约 40 MB）与 `site/vendor/` 的 MapLibre、pmtiles.js 需入库（离线依赖）。
3. 确认仓库里没有 `admin.json`、真实照片、GeoNames 数据以外的个人数据。
4. README 顶部的本地路径改成示例写法，并说明首次使用如何复制 example 配置。
5. 自动发布由 `.github/workflows/release.yml` 负责：推送 `v*` 标签或手动触发时，在 CI 中从 npmmirror 下载并校验 `ffmpeg.exe` / `ffprobe.exe` 的 SHA-256（主源 BtbN 9.0.3 tar.xz，备用源 Gyan 6.1.1 gz），再调用 `build_release.py` 产出 Windows zip 与 Linux tar.gz，用 `gh release create` 发布。不要把 ffmpeg 提交进仓库，也不要在仓库里另建下载脚本。

---

## 12. 优先级规则

要求冲突时依次服从：

1. 用户当前明确提出的要求。
2. 用户已确认的产品需求（尤其"路由器只展示、Windows 才生成"这条职责边界）。
3. 本文件的开发规范。
4. 现有代码和架构约定。
5. AI 自行提出的优化建议。

需求有歧义时先问清楚，不做不可逆的决定（尤其涉及删除原图、改数据格式、换技术栈）。

- **批量压缩转码工具**：`media_transcode.py` 默认命令行优先——保留 `ConsoleUI` 两行 shell 进度条，网页调用才加 `--quiet --progress-jsonl --progress-status --image-quality-tool TOOL=N --video-quality`，勾选显示命令时再加 `--show-details`。`--quiet` 用 `_NullWriter` 吞 stdout（stderr 错误照常），JSONL sink 写自己的文件。脚本先图片后视频；图片只有整体进度，视频有整体 + 单个（`video_update`）。图片并发由页面「图片并发线程」（默认 8，1–16）经 `workers` → `--workers` 控制，视频固定串行。`JsonlProgress.video_start` 只传 `**self.current`，不要额外传 `name=`，否则 `_event` 重复关键字会让所有视频失败。质量参数名和默认值必须从 `tools.json` 的 `template_parameters` 读，覆盖只改本次运行不写回配置；网页分别提交 `imageQualities: {avifenc, magick}`，avifenc 的 `--jobs` 固定 1、并发只由 `--workers` 控制。图片工具只留 `avifenc` + `magick`（nconvert 从配置移除，exe 留 bin 备用），magick 负责 HEIC/HEIF/JXL/JPX/JP2/RAW/TIFF/WebP；`--show-details` 经 `emit_detail_note()` 写成 JSONL `note` 事件，页面在明细下显示命令。`serve.py` 用 `_TRANS_JOB` 独立槽管进程，`POST /api/tools/transcode-start|cancel` + `GET /api/tools/transcode-status`，状态在相册目录 `.cache/tools/transcode-*.json|jsonl`；产物目录默认 `self.photos`，管理态可通过 `destination` 改成任意已存在的服务端目录（服务端校验、拒绝与源相同），状态文件不跟着漂移。网页按钮默认可用（未设密码时开放），空状态显示「等待任务开始」。生成工具目录仍固定 `self.photos`，完成后无需重启 serve.py；前端检测 done 后，用户离开工具页回相册时自动 reload 一次。

---

End of TimeEcho AI Agent Development Guide.
