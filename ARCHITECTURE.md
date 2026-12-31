# TimeEcho 架构说明

本文是**架构与实现的唯一真相**。README 只做快速入口；改数据格式或核心机制时，同步改本文 + 对应源码，不要在 README 里重复。

---

## 0. 术语规范：album_dir 与 raw_dir

文档、代码注释、工具界面与备份清单统一使用以下两个目录术语：

| 术语 | 定义 | 代码 / 配置中的对应 |
|---|---|---|
| `album_dir`（相册目录） | **TimeEcho 读取并展示的目录**。含原图/压缩产物、`.albumdata/`（持久化）与 `.cache/`（派生）；`/photos/`、`/thumb/`、`/data/` 均从该目录取数。生成端一次性生成后整目录复制到展示端。 | `timeecho.env` 的 `ALBUM_DIR`（唯一真相）、`gen_album.py --source`、`serve.py --source`、Linux UCI `album_dir` |
| `raw_dir`（原始文件目录 / RAW 源目录） | **未压缩的原始照片/视频所在目录**，是批量压缩的输入、备份校验的比对源。展示端不读取也不写入它（仅当用户确认「移动文件」时，源片会被移入 `raw_dir` 内）。 | `config.json` 的 `raw_source_dir`、`/api/tools/capabilities` 的 `rawSource`、压缩页 `#cmpSource`、备份页 `#bkSource` |

配套相对路径术语：

- `album_rel`：相对 `album_dir` 的路径，例如 `2011/IMG_1289.h265.mp4`，是相册内文件的唯一路径。
- `source_rel`：相对 `raw_dir` 的路径，例如 `2026/iphone17/UCNV5711.MP4`，是原始文件在 RAW 目录内的位置。
- **两者不要求相同**：批量压缩按 `--list-file` 第一列 `source_rel` 在 `raw_dir` 找输入，按可选第二列 `album_rel` 决定 `album_dir` 内的产物路径；备份校验中 `EXACT` 通常是同目录同主名（仅扩展名不同），`MATCHED` 则是源文件移动过、`album_rel` 与 `source_rel` 目录或主名不同的情况。

> 约定：新文档与注释一律用 `album_dir` / `raw_dir`；`ALBUM_DIR` 是 `timeecho.env` 中的实际键名，`raw_source_dir` 是 `config.json` 中的实际键名。

---

## 1. 架构总览

一套个人照片相册：**Windows 上生成一次，把整个相册目录复制到展示端只读浏览**。展示端可以是 Windows 本机、NAS、路由器或任意能跑 Python 的设备。

```
生成端（Windows）                                  展示端（Windows / NAS / 路由器…）
─────────────────                                  ─────────────────────────────
程序目录                                            程序目录
  gen_album.py                                        serve.py + site/（静态前端）
  config.json                                         config.json

相册目录 <源>                                       相册目录 <源>（整个目录复制过去）
  ├─ 原图  2015/…  albums/…      ← 只读扫描              ├─ 原图
  ├─ .albumdata/  ← 持久化数据（用户操作产生）            ├─ .albumdata/  ← 持久化数据
  │    delete / cover / admin / favorites / recyclebin  │
  └─ .cache/      ← 可重建派生数据（gen_album 写）        └─ .cache/      ← 派生数据
       thumbnail/ / layout.bin / *.json / cache.json         thumbnail/ / *.bin / *.json
                                                              ▲
              └──────── 整个相册目录一次复制 ────────────────┘
                                                  serve.py --source <源目录>
                                                    /             → site/       静态前端
                                                    /thumb/…      → <源>/.cache/thumbnail/  缩略图
                                                    /data/…       → <源>/.albumdata/ 优先，回退 <源>/.cache/
                                                    /photos/…     → <源>/原图（Range）
                                                    /api/admin/…  → 管理接口
                                                    /api/storage  → 磁盘/相册占用（首页双色进度条）
```

- **两类数据分离**：`.albumdata/` 存**持久化数据**（`delete.json` 回收站、`cover.json` 相册封面、`admin.json` 密码、`favorites.txt` 收藏、`recyclebin/`），由用户操作产生，生成端只读不覆盖，必须备份。`.cache/` 存**全部可重建的派生数据**（缩略图 `thumbnail/`、`layout.bin/json`、`strings.json`、`exif.json`、`albums.json`、`schema.json`、`manifest.json`、`cache.json`、`errors.log` 等），整个删掉重跑生成器即可恢复。
- **`/data/` 一拆二**：前端 URL 全部保持 `/data/xxx` 不变；服务端先查 `.albumdata/xxx`（持久化），没有再回退 `.cache/xxx`（派生）。持久化位置对前端透明。
- **缩略图位置**：生成期写进**`.cache/thumbnail/`**（与源目录同构的 mirror 布局），不是程序目录里。展示端通过 `/thumb/` 这个 URL 映射去读它。
- **复制粒度**：复制的是**整个相册目录**（原图 + `.albumdata/` + `.cache/`），程序文件（serve.py、site/）单独部署。换设备时数据原样搬过去即可，不用重新生成。
- **职责边界**：展示端不扫描照片、不装 Pillow、不解析 EXIF、不重算数据。所有重活只在 Windows 生成期完成。
- **离线**：不加载在线地图瓦片、不上传照片、不请求外部 API。地图存档与 MapLibre / pmtiles.js 库随 `site/` 一起部署，运行时零联网、零 Key；服务端需支持 HTTP Range（`serve.py` 已支持）；地名来自本地 `geo_data/`（GeoNames）。
- **无数据库、无构建步骤**：前端是原生三件套，数据是一次性生成的 JSON + 定长二进制。
- 目标规模约 6 万张照片；展示端也可能是低功耗 ARM 路由器。
- **磁盘占用条**：左侧栏底部显示 `已用 / 总容量`。数据来自 `/api/storage`：总/已用/空闲用标准库 `shutil.disk_usage(<相册目录>)` 取所在分区（Windows/Linux 通用），相册占用 = walk 累加目录内文件大小。进度条总长 = 分区总容量，**绿色段 = 相册目录占用，蓝色段 = 同一分区上其他文件**（`已用 − 相册`），剩余 = 空闲；这样"其他文件"不会让 album 占比显得虚高。目录扫描约 1–2 秒，服务端按 5 分钟缓存（换盘或增删大量照片后最多等 5 分钟刷新）；API 失败时前端静默隐藏，不影响相册。窄屏（≤760px）隐藏该条。

### 目录结构

```
项目根\
├── ARCHITECTURE.md               本文件：架构与实现的唯一真相
├── README.md                     快速入口：功能、启动、使用
├── AGENTS.md                     AI Agent 开发约定
├── config.json                   工具配置（路径、尺寸、地点库、相册规则）
├── gen_album.py                  生成器：扫描 → 解析 → 缩略图 → 数据
├── serve.py                      Python HTTP 服务（标准库）+ 管理接口 / 生成工具接口
├── initalbum.py                  独立 CLI：初始化相册目录 + 写配置 + 设置 / 清空管理密码（不经过网页）
├── exif_read.py                  详细 EXIF 解析（生成期写 exif.json，服务端兜底共用）
├── geo_names.py                  离线 GPS → 城市
├── geo_data\                     GeoNames 数据 + 手工修正规则
│   ├── cities15000.txt
│   ├── admin1CodesASCII.txt
│   ├── countryInfo.txt
│   └── location_rules.json
├── bin\                          ffmpeg.exe / ffprobe.exe（本地工具，不入库）
├── site\                         前端静态站点，唯一前端真相，直接改它
└── deploy\linux\                 跨平台一键部署（install.sh / run.sh / timeecho / timeecho.service / timeecho.openrc / uci-timeecho / README.md）

<相册目录>\                        源数据目录，所有派生/持久数据都写在它下面
├── <年>\ …                       原图（只读）
├── albums\<相册名>\ …            已有相册，每个子目录 = 一个相册
├── .albumdata\                   【持久化】用户操作产生，生成端只读不覆盖，必须备份
│   ├── delete.json               回收站清单（软删除记录）
│   ├── cover.json                相册封面：{version, albums:{相册名: 原图相对路径}}
│   ├── admin.json                管理密码哈希（禁止静态访问）
│   ├── favorites.txt             收藏清单（每行一个相对路径）
│   ├── recyclebin\<原相对路径>   回收站里的原图（用户移入回收站时创建）
│   ├── recyclebin\.thumbs\        回收站里对应的缩略图（与原图一起搬入）
│   └── purge-list.txt            彻底删除时的核对清单（临时产物）
└── .cache\                       【可重建】全部派生数据，删掉重跑 gen_album.py 即恢复
    ├── thumbnail\                生成的 WebP 缩略图（默认镜像源目录）
    ├── layout.bin / layout.json / schema.json
    ├── strings.json / exif.json / albums.json / manifest.json
    ├── cache.json                增量缓存（指纹 + 逐文件元数据）
    ├── checkpoint.jsonl          断点续传记录（成功后自动删除）
    ├── errors.log                失败/警告明细
    ├── info_cache.json           服务端 Info 兜底缓存
    └── tools\                    【可重建】工具运行时状态
        ├── import-status.json    导入任务状态（原子替换）
        ├── import-progress.jsonl 导入逐文件进度事件（JSONL）
        ├── import.log            生成器 stdout/stderr
        ├── transcode-status.json / transcode-progress.jsonl
        │                          压缩转码任务状态与明细
        ├── classify-status.json / classify-progress.jsonl
        │                          AI 分类任务状态与进度
        └── runtime-status.json / deps-status.json / model-status.json
                                   运行环境在线安装状态

注：`timeecho.env` 与 `config.json` 在**程序目录**（不在相册目录）；`timeecho.env` 的 `ALBUM_DIR` 是相册目录的唯一真相。
```

---

## 2. 数据格式契约

### 2.1 `layout.bin`（浏览器唯一加载的主数据）

定长 **40 字节 / 条**，小端序，按拍摄时间倒序排列。时间线分组因此是连续区间，无需额外索引。**schema v3**：`thumbId` 用 u32（v1 是 u16）——照片数超过 65535 时 id 会溢出，v1 打包直接报 `struct.error`。记录总长不变，v3 只是把 u16 换成 u32 并相应调整后面字段偏移，前端 `app.js` 已同步。

| 偏移 | 长度 | 类型 | 字段 | 说明 |
|---:|---:|---|---|---|
| 0 | 4 | u32 | id | 稳定记录 id |
| 4 | 4 | u32 | ts | 拍摄时间 Unix 秒 |
| 8 | 2 | u16 | tw | thumb 宽 |
| 10 | 2 | u16 | th | thumb 高 |
| 12 | 2 | u16 | albumId | 0 = 不属于任何相册 |
| 14 | 2 | u16 | placeId | 地点池索引 |
| 16 | 2 | u16 | camId | 相机池索引 |
| 18 | 4 | u32 | thumbId | 复用缩略图的源 id（视频指向配对图片），支持 >65535 |
| 22 | 4 | u32 | size | 原图字节数 |
| 26 | 4 | f32 | lat | 纬度，十进制 |
| 30 | 4 | f32 | lon | 经度，十进制 |
| 34 | 1 | u8 | flags | bit0 视频 / bit1 有GPS / bit2 收藏 / bit3 配对视频 / bit4 Live Photo |
| 35 | 5 | — | reserved | 保留，补位到 40 字节 |

7 万条约 **2.8 MB**。`layout.json` 是同序同 id 的格式化镜像，两份由同一次扫描产出，header 里放版本 + count + 校验值防止不同步。`schema.json` 是字段契约的机器可读版本。**改二进制字段必须同步 `gen_album.py` 打包/解包、`site/app.js` 解析、本节表格、`schema.json` 四处。**

### 2.2 其他数据文件

全部数据文件按"持久化 / 可重建"分置于 `.albumdata/` 与 `.cache/`。前端统一用 `/data/<文件名>` 访问，服务端先查 `.albumdata` 再回退 `.cache`，位置对前端透明。

**.albumdata/（持久化，生成端只读不覆盖）**

| 文件 | 用途 |
|---|---|
| `delete.json` | 回收站清单：`id / rel / extras / deleted_at`。前端据此隐藏照片并渲染回收站；恢复时移除条目 |
| `cover.json` | 相册封面：`{version:1, albums:{相册名: 原图相对路径}}`。管理模式设置；前端读取即时显示，生成端据此覆盖 `albums.json` 的默认封面 |
| `admin.json` | 盐 + PBKDF2 哈希 + 迭代次数。服务端静态访问返回 404，不下发前端 |
| `favorites.txt` | 收藏清单，每行一个相对路径；生成期读取并把 favorite 标记写进 layout.bin |

**.cache/（可重建，删掉重跑生成器即恢复）**

| 文件 | 用途 |
|---|---|
| `strings.json` | 名字/路径/相机/地点字符串池，前端按下标取；另有 `durations`、`liveVideos`、`geoPlaces`、`thumb_version` |
| `exif.json` | `{version:1,count,items}`，下标 = 照片 id。Info 面板的数据源，严格 JSON（`allow_nan=False`），前端首次点 Info 时懒加载 |
| `albums.json` | 相册列表：id、名称、封面 id、数量。封面默认 = 该相册里 `ts` 最新的一张；若 `cover.json` 有手动指定则被其覆盖 |
| `manifest.json` | 生成统计、耗时、校验值、geo 开关与命中数 |
| `info_cache.json` | 旧版按需解析缓存，仅 `/api/info` 兜底用，新前端不写 |
| `cache.json` | 增量缓存：全局指纹 + 逐文件 id/元数据，决定哪些文件复用、哪些重解析 |
| `checkpoint.jsonl` | 生成中的断点记录，全部成功后自动删除 |
| `errors.log` | 失败/警告明细，按图片路径逐条记录 |

`timeecho.env` 在**程序目录**，其 `ALBUM_DIR` 是相册目录的唯一真相，不随相册数据存放；`config.json` 只放行为参数，程序目录自动取两者所在目录。

### 2.3 一份主数据，三个视图

照片墙、相册、地图不是三份数据，而是**同一份主数据的三种取法**。浏览器启动只加载一次 `layout.bin`（常驻内存，`DataView` 零解析读取），之后所有切换都在内存里做，零网络请求。

| 视图 | 取数方式 | 新增数据 |
|---|---|---|
| 照片墙 | 主数组按天分组 → justified 布局 | 无 |
| 相册 | 按 `albumId` 过滤 → 同一个布局器 | `albums.json`（几十 KB） |
| 地图 | 取有 GPS 的子集 → 按缩放分级聚合，叠在 MapLibre 底图上 | GPS 已在 bin 内，聚合运行时算；底图在 `site/map.pmtiles` |

相册不复制数据：就是给同一个渲染函数传一个 `albumId` 过滤条件。封面直接引用某张照片的 thumb，不另生成图片。默认封面是该相册里 `ts` 最新的一张；手动封面由 `cover.json`（持久化）指定，生成端与前端都会应用它，详见 §6.4。

---

## 3. 图片与布局

### 3.1 两层图片

| 层 | 用途 | 规格 |
|---|---|---|
| thumb | 照片墙格子、相册封面 | WebP q82，长边按宽高比分档，从 AVIF 原图生成；地图气泡只显示张数，不读缩略图 |
| 原图 | 点开灯箱直接看 | 原始 AVIF，走 `/photos/` 按 Range 取，不复制 |

不做 1440px preview，不做 thumbhash。局域网本地访问，灯箱直接拉原图。Immich 设置里的 "720p" 指 large preview（大图预览）的降配选项，不是照片墙缩略图；本项目没有 preview 层，那个设置不适用。

### 3.2 缩略图自适应尺寸

```
缩略图长边 = max(宽高比, 1) × 目标行高 × (1 + 容差) × dpr
           = max(ar, 1) × 300 × 1.5 × dpr
```

- **CSS 尺寸与物理尺寸要分清**：页面布局用 CSS 像素，屏幕缩放不改变它——150% 屏上 300 CSS px 的格子仍是 300 CSS px，布局/换行完全不受影响。但 1 CSS px 在 150% 屏上占 1.5 个物理像素，所以缩略图要多带 `dpr` 倍像素才不糊。`dpr = Windows 显示缩放百分比 ÷ 100`。
- 当前 `dpr = 1.5`：标准横图(ar≈1.33)约 900px、竖图约 675px，超宽图封顶 `max_edge = 3000`。50k 约 **3.6 GB**（dpr=1 约 1.5 GB，dpr=2 约 6 GB）。
- `target_row_height` 决定格子大小上限（当前 300px）。`serve.py` 通过 `/data/ui.json` 把该值传给前端，改配置刷新页面即生效，不用改 `app.js`。前端按窗口宽度自适应：大屏 300px，窄屏按比例缩到最小 170px 并减少每行张数；缩略图按最大行高生成，缩小显示只会更清晰。
- 改尺寸参数后再次运行会自动检测指纹变化并**只重建缩略图**（EXIF 不动）。固定单一尺寸可设 `sizing: "fixed"` 并调 `size`。

**关键实现约束**：

- **行高必须封顶**（前端 `flush()`）：justified 布局里若只给末行封顶、满行不封，一张超宽图提前换行时行高会被拉到 600–700px，远超缩略图分辨率而发糊。因此满行也封顶到 `当前行高 × (1 + 容差)`（大屏 `300 × 1.5 = 450px`），超出部分右侧留白，与 Immich `heightTolerance` 语义一致。
- **不要横向滚动条**：每行整数像素必须精确分配完可用宽度（余数按小数部分补齐），否则几万张照片四舍五入多出的 1–2px 会累积成横向溢出。前端强制预留垂直滚动条宽度（`html{overflow-y:scroll}`），避免首屏无滚动条、插入照片后滚动条出现导致最右侧被裁掉。窗口缩放防抖重排（宽度变化 > 1% 或 6px 才重建），地图同步重绘。
- **缩略图发虚排查**：`serve.py` 对 `/thumb/` 发 `Cache-Control: max-age=86400`。改尺寸时 URL 不变会一直拿缓存旧小图放大。现已给每张缩略图 URL 加版本号 `?v=<生成器指纹>`（`strings.json` 的 `thumb_version`），配置变化自动换 URL；旧页面按 Ctrl+F5 强刷一次即可。

### 3.3 缩略图目录布局

`.cache/thumbnail/` 默认与源文件**相同的相对目录结构**（`thumb_layout: "mirror"`）：源目录已按年/相册分好、层级浅，5 万张分散后单目录文件数可控；与源 1:1 对应，定位、调试、增量更新直观。缩略图文件名 = 原图相对路径去扩展名 + `.webp`，所以只要原图文件名不变，缩略图路径就稳定。相册目录整体搬迁时缩略图随源一起走。

若节点数极不均衡，可改 `thumb_layout: "hashed"` 按 id 哈希分两级目录打散。数据里记的是缩略图相对路径，两种布局前端无需改动。

### 3.4 照片墙交互细节

- **缩放档位**：`config.json` 的 `wall` 段控制顶栏分段按钮，档位任意改（10–200，最多 8 个），刷新即生效。100% = 当前比例，80% = 基准行高 × 0.8。用户点选后记在浏览器 localStorage（`pa_zoom`），`default_zoom` 只对首次访问有效。地图视图自动隐藏该组按钮；窄屏依次收起文字、缩小按钮和搜索框。
- **图下信息条**：顶栏「信息」胶囊开关切换（`ⓘ` 描边图标 + 文字 + 状态小开关），状态记在 localStorage（`pa_caption`）。开关常驻顶栏：地图 / 相册封面页没有图下文字，只置灰禁用，不再隐藏按钮。三档缩放都显示，由开关统一控制；按图块宽度自动选详略（年 / 年.月 / 加城市），末尾是文件大小。完整文字只在悬停**文字行**时显示，悬停图片不弹提示。日期取 `layout.bin` 的 ts，设备由相机/路径缩短为系列名，地名取 `geoPlaces`（港澳台按规范显示）。不新增 sidecar 字段，只改前端。
- **布局与主题**：视图导航从顶部移到左侧固定侧栏（时间线 / 相册 / 收藏 / 地图 / 回收站，图标 + 文字；磁盘进度条在侧栏底部）。顶栏只留搜索、`信息` 开关、**黑夜模式**开关、缩放档位和管理按钮（照片计数在侧栏底部，与磁盘占用共用同一图标列并左对齐，占用文字居中于进度条上方；进度条下另有一行无外框的服务端状态（上方用与计数行同样的 1px 分隔线）：绿点（中心与上方图标同列对齐）+ `TimeEcho` + `Ver 0.0.1`，版本号写在 `site/index.html` 的 `.status-ver`。状态不是写死的：前端复用 `/api/storage` 作 60s 心跳，`setServerStatus(r.ok/异常)` 切 `.offline`（绿点变灰、动画停止、title 改「服务端离线」），顺带刷新磁盘占用。主题是纯前端切换：`html.light` 类覆盖 CSS 变量，默认黑夜；`head` 里的同步脚本先读 localStorage（`pa_theme`）打 class 避免刷新闪屏。「信息」与「黑夜模式」共用 `.pill-toggle` 一套中性胶囊（描边 SVG 图标 + 文字 + 状态小开关，开=蓝色）：信息用 `#i-info`，黑夜模式按状态切 `#i-moon` / `#i-sun`；窄屏 ≤860px 两者都只留图标+开关。品牌图有深浅两版（`brand.png` / `brand-light.png`，同尺寸，白天版把紫色文字压深），灯箱恒暗并单独锁住配色变量；窄屏 ≤900px 侧栏收成 62px 图标条、品牌换 `favicon-32.png`。地图层 `inset` 左边距跟随 `--sidebar-w`。
- **年份拖动条**：只在时间线和收藏的照片墙出现。原生滚动条隐藏，滚轮/触控板/方向键照常滚动。轨道按「该年份第一段在页面中的滚动高度」排布年份标签和月份刻度，蓝色短横线是当前位置把手，拖动时气泡显示「年 + 两位月」。刻度索引在 `render()` 后一次读取各分组 `offsetTop` 建立，之后二分查找；切换缩放或窗口变化会重建索引，不新增数据文件。
- **虚拟滚动**：`buildWall()` 预计算分组和行高，`mountWallShells()` 建外壳，`updateVirtualWall()` 只绘制可见图块并回收。切换信息条不会重建整个照片墙。

---

## 4. 生成流程

### 4.1 扫描与 EXIF

- 拍摄时间一律取 EXIF：优先级 `DateTimeOriginal` → `DateTime` → 文件名时间戳 → 文件 mtime。最后一项只作兜底，保证任何文件都能进时间线。实测 372 张图中 371 张有 `DateTimeOriginal`。
- 详细 EXIF 全部在生成期提取好，写进静态 `exif.json`（下标 = 照片 id）。前端首次点 Info 时整表懒加载。**路由器上只需 `serve.py` + 静态文件，不需要 Pillow**；现场解析的 `/api/info` 仅作旧数据兜底。
- 字段：拍摄时间、相机、镜头、ISO、快门、光圈、焦距/等效焦距、GPS、海拔、时区、原图宽高。转码 AVIF 常丢 `DateTimeOriginal`：有 EXIF 用 EXIF 时间，没有就退回 `layout.bin` 的文件时间并标注「文件时间（原图未含拍摄时间）」；有 `OffsetTimeOriginal` 或 GPS 时间时才显示 `GMT+8`，不猜时区。
- 视频没有 EXIF 条目，Info 面板只显示文件信息和文件时间；Live Photo 的静态原图仍走正常解析。`exif_read.py` 是唯一的 EXIF 解析实现，生成器与服务端共用，保证字段一致。
- 老 JPEG 尾部数据不完整：`LOAD_TRUNCATED_IMAGES = True` 按可解码部分生成缩略图，不再丢照片。原图本身不改写。

### 4.2 视频与动态图（Live Photo）

- **真视频**（找不到同名图片）：单独一格，显示 ▶ + 时长，封面由 `bin/ffmpeg.exe` 从 0.4s 处抽帧生成 WebP；悬停直接播放原视频（已压缩，不转码），点亮箱播放原视频。
- **动态图**（`IMG_1234.avif` + `IMG_1234.h265.mp4` / `.venc.mp4`）：视频**不单独成格**，挂到图片那格。图片有 LIVE 角标、悬停播配套 mp4、点亮箱先显示静态大图并有「播放动态」按钮。配对后缀在 `config.scan.video_pair_suffixes`。
- 时长和配对写进 `strings.json` 的 `durations` / `liveVideos`（与 `names/paths/thumbs` 同下标）；`layout.bin` 仍是 40 字节，flags bit4(16) = Live Photo。
- 归档规则：同名配对优先，视频继承配对图片的 EXIF 时间/GPS/相册归属并复用缩略图；无配对视频从文件名解析时间、mtime 兜底，GPS 在**全局时间线**上找时间差最小的图片继承。判断依据是全局时间戳 + 经纬度，与文件在哪个目录无关；跨目录、跨设备都能归位。
- ffmpeg/ffprobe 用项目 `bin/` 里的，**不联网下载**；缺失时封面回退播放图标占位图，时长回退 mvhd/ffmpeg 解析。
- `cache.json` 的 `_video_fp` 单独记视频配置指纹：改抽帧设置只重处理视频，图片照旧复用。HEVC(h265) 播放依赖浏览器/系统解码支持，不支持时悬停停在封面。

### 4.3 增量、断点与并发

- **增量键**：`(相对路径, mtime, size)`。mtime 没变的文件连 EXIF 都不重读，整条复用。
- **断点续传**：处理每张照片时主进程立即把解析结果追加到 `.cache/checkpoint.jsonl` 并 flush，缩略图逐个写盘。中断后重跑（**不带 `--force`**）直接复用，只处理剩下的文件；视频配对、GPS 补全、相册归属等全局关联照常重跑（纯内存，很快）。断电顶多损坏最后一行，读取时跳过。全部成功后自动删除断点文件。
- **id 稳定**：用"最小空闲位"分配且**跟着文件走**——同一张图无论增量、续传、补 EXIF、重生成缩略图都复用上次 id，不会洗牌，`layout.bin` 与 checksum 保持不变。
- **指纹分离**：`cache.json` 的 `_thumb_fp` / `_exif_fp` / `_video_fp` 独立。EXIF/GPS 配置变化只重解析 EXIF，缩略图配置变化只重生成缩略图，视频配置变化只重处理视频。
- **缩略图重生成条件**：`--force` / `--regen-thumbs`、文件 mtime 或大小变了、缩略图文件丢失、尺寸/质量/dpr 配置指纹变了。其余一律复用。
- **多进程**：默认 8 进程，CPU < 8 核时自动降为 `max(1, cpu//2)`。注意"8 进程 ≠ 8 核"：Pillow 解码 AVIF 时 libavif 默认开满 `os.cpu_count()` 线程，8×20 实测吃 13 核；生成器在每个子进程里把 `AvifImagePlugin.DEFAULT_MAX_THREADS` 设为 `codec_threads`（默认 1），峰值降到约 8 核。设 0 跟随核心数会吃满 CPU。
- **进度条**：Rich 实现（转圈 + 进度条 + 百分比 + 计数 + 耗时 + ETA），自动处理终端宽度、刷新节流，重定向到日志时降级为静态条。多进程下只由主进程在 `imap_unordered` 里 `tick()`。

### 4.4 出错日志

每张失败图片在进度条运行时实时打印到屏幕（进度条上方一行，不打断进度），并追加写入 `<相册目录>/.cache/errors.log`。Pillow 警告（DecompressionBombWarning、调色板透明警告）同样按路径逐条记录。

- 每行格式：`时间 [ERROR|WARN] 相对路径 :: 内容`；ERROR 附 traceback。
- 每次运行开头写 `===== 时间 run =====` 分隔，追加写、每条 flush，中断也保留。
- 出错文件不写断点、不进最终数据，下次运行重试；警告不影响入册。
- 末尾汇总 `N 个错误 / M 个警告`，屏幕只列前 5 个错误，完整清单看日志。

### 4.5 输出路径规则

`timeecho.env` 的 `ALBUM_DIR`（即 `album_dir`，也可通过 `--source` 同步写入）指向哪个目录，数据就写在那个目录的 `.albumdata/`（持久化）和 `.cache/`（含 `thumbnail/` 缩略图），不会留在项目根。用户只需配置 `ALBUM_DIR` 这一个路径；`output` 与 `favorites_file` 的相对路径直接相对 `album_dir`（如 `.cache/thumbnail`、`.albumdata/recyclebin`），不要重复写目录名。只有写成**绝对路径**时才固定不动。`site/` 始终留在项目根，不随源目录移动。

备份校验生成的文本备份包（`backup_*.zip`）属于非持久化派生数据，落在 `<album_dir>/.cache/backup`（`AlbumPaths.backup_dir`），且只保留最新一个；`photo_list_*.json` 仍留在 `.albumdata`，供批量压缩按列表导入。

所有目录组合统一走 `path_config.AlbumPaths`（`from_config` / `compose`，附 `data_file()` / `cache_file()` / `tool_file()` / `ensure_dirs()`），`initalbum.py`、`gen_album.py`、`serve.py` 都通过它取目录，不再各自拼接 `.albumdata` / `.cache`；旧配置首段带源目录名（如 `05.photo/.cache/thumbnail`）仍兼容，解析时自动去掉。`timeecho.env` 的 `ALBUM_DIR` 是相册目录的唯一真相，其余路径全部由它按 `config.json` 派生；程序目录由 `__file__` 自动推导，无需配置。

生成器在 `--source` 覆盖时同步 `timeecho.env` 的 `ALBUM_DIR`，服务启动只读这一处，因此原图、缩略图、数据三处路径始终一致。

---

## 5. GPS 与地名

- EXIF GPS 是 WGS-84 度分秒，生成器转成十进制存入 bin。是否转 GCJ-02 由 `config.exif.gps_datum` 决定：接国内底图设 `gcj02`，纯离线点位展示设 `wgs84`。
- `geo_names.py` 从 auto-album 项目移植，数据在 `geo_data/`：**不联网、不需要地图 Key**。规则：2° 网格索引、15 km 内优先同国主城市、200 km 以外返回空；`overrides` 先于最近城市匹配，`aliases` 合并卫星城镇。
- 生成时把 GPS（若 `gps_datum=gcj02` 则先反解回 WGS-84）转成 `cc.province.city` 城市键，叠加中文显示名。`layout.bin` 不变，新增 `strings.json` 的并行数组 `geoPlaces`，与 `places` 下标对齐，含 `key / zh / en / zh_full / en_full / country / province / source`。
- `config.places` 手工地点优先；`geo.enabled=false` 关闭反查。信息面板位置行显示「中文 / English」，搜索同时匹配中英文。
### 5.1 离线地图底图（MapLibre）

- **底图**：MapLibre GL JS（库在 `site/vendor/maplibre-gl.{js,css}`，本地加载不走 CDN）+ `site/vendor/pmtiles.js`，raster source 指向 `pmtiles:///map.pmtiles/{z}/{x}/{y}`，映射到单文件存档 `site/map.pmtiles`（约 39 MB）。瓦片是 **Esri World Street Map**（JPEG），z1–5 全球 1364 块，加上 z6 全球 4096 块，共 5460 块，由 `fetch_tiles.py` 在联网环境下载一次后转换成 PMTiles，随 `site/` 部署。若 pmtiles.js 缺失，前端退回 `/maps/{z}/{x}/{y}.jpg` 目录（兼容旧部署）。前端最大级别由 `MAP_MAX_Z` 常量统一控制（当前 = 6）。
- **Range 依赖**：PMTiles 靠 HTTP 字节服务按需取块，`serve.py` 的静态响应已实现 `206 / Content-Range / Accept-Ranges`；换成 `python -m http.server` 等不支持 Range 的服务会直接报 "Server returned no content-length header or content-length exceeding request"。部署到别的服务前用 `curl -H "Range: bytes=0-127" -D - <url>` 确认返回 206。
- **运行时零联网、零 Key**：底图、库、照片数据全在本地；GPS 基准 `config.exif.gps_datum` 须为 `wgs84`（Esri 是 WGS-84 / Web Mercator，配 `gcj02` 会让点位整体偏移）。
- **地图默认世界视角**：中心 `[0,20]`、zoom 2，不做 `fitBounds` 自动定位（否则一进地图就跳到北美）；maxZoom = `MAP_MAX_Z`（当前 6），瓦片已下到 z6，不再 overzoom。
- **照片点位**：用 DOM 圆圈叠加，坐标改用 `map.project([lon,lat])` 做墨卡托投影（高纬度地区用线性经纬度映射会严重错位）。每个圆圈显示该格的照片张数，**不加载缩略图/封面**，因此地图视图不依赖 `/thumb/`。
  - **圆圈是纯视觉层**：`.map-canvas` / `.map-cell` 一律 `pointer-events:none`，不拦截指针——否则鼠标按在圆圈上时 MapLibre 收不到 mousedown，拖动会失效（滚轮缩放因走 wheel 事件不受影响，曾误判为"按钮/拖动全坏"）。平移时只更新圆圈位置，缩放跨档才重建聚合。
  - **交互全交给 MapLibre**：拖动、滚轮走地图本身；加减号用 `zoomTo(整数级)` 缩放，基于 `state.mapZoom` 步进并用目标值直接同步标签与聚合。缩放上限、聚合档位、`maxzoom`、`syncMapZoom` clamp 全部读 `MAP_MAX_Z`，改一级只需动这一个常量。
    - **缩放踩坑**：`map.on('zoom', syncMapZoom)` 会把 zoom 事件对象当参数传入，而 `syncMapZoom(zOverride)` 把首参当级别 → `Math.round(事件对象)=NaN`，级别被改成 NaN 导致按钮失效，必须包成 `map.on('zoom', () => syncMapZoom())` 不传参。加减号用不带 duration 的 `zoomTo(n)`（带 duration 会走动画管线，个别环境不推进）。
  - **损坏 GPS 会冻住地图（关键）**：`layout.bin` 里若有 `hasGps=true` 但经纬度是 `NaN` 的记录（损坏的 EXIF 度分秒解析出 NaN），它们会进入聚合，导致 `positionCells()` 每次 move/zoom 都对它调用 `mapBase.project([NaN,NaN])` 抛 `Invalid LngLat (NaN,NaN)`，中断整条渲染链——表现为**加号只改标签、底图不刷新、拖动和滚轮全部失效**。三重防御：① 生成器 `parse_gps()` 丢弃非有限/越界坐标，不再写入 NaN；② 前端 `rebuildCells()` 过滤掉 `hasGps` 但坐标非有限或越界的记录；③ `positionCells()` 对非有限坐标continue兜底，绝不让 NaN 进 `project()`。
  - **点击圆圈**看照片由 `map.on('click')` 计算点击点与各圆圈的屏幕距离（缓存 `c.x/c.y`）命中，`showCell(ids)` 进灯箱。
- **瓦片更新**：`python fetch_tiles.py`（全量 z1–6，断点续传，已存在跳过）；`--only-zoom 6` 只补某一级，`--bbox W S E N` 只下指定范围。更新后需重新生成 `site/map.pmtiles`（Python `pmtiles-convert site/maps site/map.pmtiles --format jpeg --scheme zxy --maxzoom 6 --overwrite`，输入目录根部需有 `metadata.json`），并给前端资源版本号加后缀防缓存。`.gitignore` 已忽略 `site/maps/` 与 `site/maps.bak/`（瓦片可重新下载），`site/map.pmtiles` 需入库。

---

## 6. 管理模式实现

### 6.1 鉴权

- `python initalbum.py` 是初始化的**唯一推荐入口**：独立 CLI、必须 tty。依次做三件事：① 交互输入相册目录（回车沿用当前），校验存在；② 缺少 `config.json` 时先从 `config.example.json` 生成，再把 `ALBUM_DIR` 原子写入 `timeecho.env`（已有配置的其他字段/注释保留）；建 `.albumdata` / `.cache/thumbnail` 骨架；③ 交互输两次密码，PBKDF2-HMAC-SHA256 + 随机盐原子写 `<相册目录>/.albumdata/admin.json`，直接回车 = 不设密码 = 管理模式关闭。`gen_album.py --set-pwd` 仅作旧版兼容保留，网页从不调用它（该参数明确拒绝非 tty / 管道）。
- 未设置密码时 `_admin_enabled()` 为 false，工具页不拦截（否则会死锁：没密码进不了页面设密码），并提示运行 `python initalbum.py`；已设置后所有工具接口都要管理模式 Cookie。
- 登录校验用 `hmac.compare_digest`；签名 Cookie 12 小时有效，错 5 次锁 60 秒。前端状态不能当安全边界，所有接口在服务端校验。
- 接口：`/api/admin/{session,login,logout,download,recycle,restore,cover}`，同源 Cookie 鉴权。`admin.json` 静态访问返回 404。写持久化文件（`delete.json` / `cover.json`）都要加锁（`ThreadingHTTPServer` 多线程）并原子替换。
- 顶栏锁头是模式状态指示：未登录为单色线性合锁 `#i-lock` +「管理」（title「管理模式 · 需输入密码」），登录后为单色线性开锁 `#i-lock-open` + 绿色状态点 +「管理」（title「退出管理模式」、`aria-pressed=true`、回收站 tab 出现）；不再使用黄色 emoji 锁头，也不用眼睛图标表示开锁状态。再点同一个按钮直接 `doLogout()` 退出（合上锁头、清除选择、隐藏回收站），下次进入仍要密码。`syncAdminButton()` 必须在登录/退出/会话恢复三处都调用，仅更新 `.admin-label` 文案与 `use[href]`，避免把文字写进绿色状态点或让锁头与 `state.admin` 不同步。

### 6.2 软删除与回收站

- 「移入回收站」把**原图**移到 `<相册目录>/.albumdata/recyclebin/<原相对路径>`，缩略图一起搬进 `.albumdata/recyclebin/.thumbs/`，元数据保留；动态照片配对 mp4 一起搬。写 `delete.json` 记录 `id / rel / extras / deleted_at`。
- 前端据此在正常视图（含地图）隐藏照片，回收站视图显示；服务端对命中黑名单的 `/photos/` 和任何 `/recyclebin/` 路径返回 404，防绕过。
- 回收站只有查看和恢复，没有清空和彻底删除。恢复 = 原图搬回 + 缩略图从 `.thumbs/` 搬回 `.cache/thumbnail/` + 从 `delete.json` 移除条目。写 `delete.json` 加锁，启动时扫 `recyclebin` 补登记，防崩溃中途。
- `delete.json`、`cover.json` 等持久化文件是数据包的一部分，重新打包/重建 `.cache` 时**不要覆盖它们**，否则回收站和手动封面丢失。

### 6.3 彻底删除（只在 Windows）

把展示端的 `delete.json`（必要时连同 `recyclebin`）同步回 Windows 相册目录，运行 `gen_album.py`：

- 若 `delete.json` 有内容，生成前先列出相册回收站内每项对应的实际位置（按新版 `trash_rel` / `meta_rel` 定位，兼容旧命名）；
- 输入 `y` 确认后，把相册回收站里的文件/目录（含归档包与缩略图）**移入 Windows 系统回收站**，可恢复；不直接删除、不触碰相册原图目录。只有某条记录关联的所有现存产物都移入成功，才从 `delete.json` 移除该条记录，再按删除后的目录重新扫描生成；
- `--purge-recycle` 免交互执行；`--keep-recycle` 保留记录跳过提示；非交互终端默认跳过；非 Windows 系统无系统回收站时跳过且不改 `delete.json`。

因为 Windows 源目录的照片从没被移动过，生成器始终能拿到完整元数据，回收站也就能一直展示已删项目。`scan` 跳过点开头目录，`recyclebin` 位于 `.albumdata` 内、本就不会被当原图扫进来。

### 6.4 设置相册封面

封面默认取该相册里 `ts` 最新的一张。手动封面存在持久化文件 `cover.json`，结构：

```json
{"version": 1, "albums": {"2015.陕西.西安": "albums/2015.陕西.西安/IMG_1234.jpg"}}
```

- 键是相册名（`albums.json` 里的 `name`），值是**原图相对路径**。用路径而非 thumbId 是为了可读、可手工编辑；mirror 布局下缩略图路径即原图路径去扩展名 + `.webp`，稳定不变。
- **设置**：管理模式进入某相册，选中恰好一张照片，点底部「设为相册封面」→ `POST /api/admin/cover {album, rel}`，服务端写 `cover.json`（加锁 + 原子替换），前端即时更新显示。传空 `rel` 可清除该相册封面。
- **生成端应用**：`gen_album.py` 算完默认封面后读 `cover.json`，按相册名匹配原图相对路径（去扩展名比对），把 `albums.json` 的 `coverId` 覆盖成手选那张。
- **为什么不会丢**：`cover.json` 在 `.albumdata/`（持久化），删 `.cache/` 重建也不影响；前端启动时读它，所以展示端无需重新生成就能显示手动封面。

### 6.5 批量下载

ZIP_STORED 流式打包（不压缩 AVIF/JPG，省路由器 CPU），上限 500 张 / 4 GB，动态照片带配对 mp4。临时 zip 用系统临时目录（`tempfile`），发完即删；256 KB 分块发送，不把整个 zip 读进内存。

---

## 7. 相册生成工具（网页）

侧栏「工具 → 相册生成工具」把生成器搬进网页，但**职责边界不变**：

- **进程边界**：`serve.py` 是唯一 HTTP 监听者，常驻；`gen_album.py` 是它用 `subprocess.Popen` 拉起的独立进程，负责扫描 / EXIF / 缩略图 / 写索引。网页启动的实例**必须带 `--no-serve`**——命令行直接跑生成器仍会 `auto_start_server()` 杀掉旧 `serve.py` 再拉起新的，网页绝不能走这条路径。
- **能力检测**：`GET /api/tools/capabilities` 返回服务端 `platform.system()`、生成器路径、是否可用、当前源目录、默认进程数、管理状态。置灰依据是**服务端系统**，不是浏览器 UA；接口缺失（例如只拷了静态页）同样置灰。
- **启动**：`POST /api/tools/start {source,mode,workers,regenThumbs,refreshExif}`。服务端先校验源目录存在，再 `Popen([sys.executable, gen_album.py, --source …, --no-serve, --workers …, --progress-jsonl …])`；Windows 用 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`，stdout/stderr 进 `.cache/tools/import.log`。单例锁，重复启动返回 409。
- **通信不用管道**：浏览器 ↔ serve.py 是 HTTP JSON；serve.py ↔ gen_album.py 是**命令行参数 + 文件交接**。生成器写 `<源目录>/.cache/tools/import-status.json`（原子替换）和 `import-progress.jsonl`（每完成 5 张写一条，含 stage / file / status / size），前端只在任务运行时每 0.8 秒轮询 `GET /api/tools/status`（未登录 / 空闲 / 离开面板 / 切后台都不发，401 立即停表），serve.py 读文件并回传尾部 200 条事件。管道无人读取会写满阻塞、服务重启即断、页面刷新无法回放历史，所以不用管道，也不需要自定义协议。
- **统计口径**：`status` 里的 `done` = 本次真正处理（含断点恢复），`cached` = 复用缓存（也含断点恢复），所以 `progress = done + reused`（`reused` 是纯缓存复用数），不能直接 `done + cached`，否则断点复用会把进度算超 100%。`speed = done / (finished - process_started)`（缓存复用不计入处理速度），`eta = (total - progress) / speed`；均由 serve.py 在状态接口里算好回传，前端只格式化显示「张/秒」「分 秒」。
- **停止**：`POST /api/tools/cancel` 终止整个进程组（Windows `taskkill /T /F`，POSIX `killpg`），状态写 `cancelled`。checkpoint + 缩略图 mtime/size 复用保证下次增量续跑，不会重复处理已完成照片。
- **完成**：生成器在**处理循环结束的瞬间**就写 `state=done`（此时仍在写索引，message 显示「正在写入索引…」），避免进度条满了还显示「正在处理」；若随后索引落盘失败、进程非 0 退出，serve.py 会把状态纠正为 `error`。进程退出后清 `/api/storage` 与 Info 缓存，前端刷新计数与磁盘条。相册目录由 `initalbum.py` 固定，生成器只会用 `self.photos`，不会换目录。新索引落盘后 serve.py 每次请求都直接读 `.cache` 文件，**无需重启**；当前页内存里的旧列表则在用户离开工具页回相册时由前端自动 reload 一次。
- **权限**：已设密码时全部工具接口需管理模式 Cookie；未设密码时工具页开放并显示 `python initalbum.py` 引导，避免死锁。密码设置只在独立 CLI，绝不经过网页。
- **目录锁定**：`/api/tools/start` 只认服务端 `self.photos`（来自 `timeecho.env` 的 `ALBUM_DIR`），忽略请求体里的 `source`；`capabilities.source` 回传前端仅作只读展示。原因是 `admin.json` 在相册目录内、Cookie 用它的 hash 签名——允许网页改目录等于绕过鉴权（换到无密码目录即关闭管理模式，换到别的目录即当前 Cookie 失效）。工具页输入框 `readonly`，更换目录必须重新运行 `python initalbum.py`。

### 7.1 批量压缩转码工具（网页）

侧栏「工具 → 批量压缩转码工具」把 `media_transcode.py` 搬进网页，同样遵守「serve.py 独占 HTTP」：

- **双模式**：脚本默认就是命令行工具，默认输出 shell 进度条（`ConsoleUI` 两行原地刷新，视频另有胶囊进度）。网页调用额外传 `--quiet --progress-jsonl <path> --progress-status <path>`：`--quiet` 吞掉常规 stdout（只留 stderr 错误），JSONL sink 写自己的文件不受影响；不传这些参数时脚本行为与纯命令行完全一致。
- **顺序**：脚本 `execute()` 先并发跑图片，再串行跑视频，与页面「阶段 1 图片 → 阶段 2 视频」一致。图片阶段只有整体进度条，视频阶段有整体进度 + 当前视频单独进度（`ffmpeg -stats` → `PROGRESS_RE` → `video_update`）。图片并发由页面「图片并发线程」（默认 8，1–16）经 `workers` → `--workers` 控制，与生成工具一致；视频固定串行 1 路。`JsonlProgress.video_start` 不能同时传 `name=` 和 `**self.current`，否则 `_event` 会因重复关键字让所有视频失败（已修复）。
- **质量参数**：编码器的参数名与默认值全部来自 `tools.json` 的 `template_parameters`（cpu=CRF 23 / qsv=QUALITY 21 / nvenc=CQ 25 / vcn=QP 25；图片 avifenc=QUALITY 85 / magick=QUALITY 80）。`/api/tools/transcode-config` 读配置回传前端；网页分别提交 `imageQualities: {avifenc, magick}`，`serve.py` 转成可重复的 `--image-quality-tool TOOL=N`，`Config.set_param_overrides()` 只改本次运行的命令表，绝不写回 `tools.json`。旧的 `--image-quality N` 仍保留为覆盖所有图片工具的兼容入口。`--jobs 1` 写死在 avifenc 模板里，并发只由 `--workers` 控制。
- **图片工具链**：`tools.json` 只保留 `avifenc` 与 `magick`，`nconvert` 已从配置移除（exe 留在 bin 备用）。`magick.format` 覆盖 HEIC/HEIF/JXL/JPX/JP2/J2K/JPC/JPM/JPT/TIFF/WebP/BMP 与 RAW；`GEN_PHOTO_EXTS` 同步登记 JPX 家族，避免反查清单时漏掉。
- **执行命令**：勾选「显示执行命令」后，`--show-details` 让 `emit_detail_note()` 把命令预览和每条实际命令写进 JSONL `note` 事件；`--quiet` 只吞 stdout，不影响 JSONL，页面据此在明细下方展示命令日志。
- **进程与状态**：`serve.py` 用 `Popen` 启脚本，`--yes --no-pause --quiet --mode all`，stdout/stderr 进 `.cache/tools/transcode.log`。脚本原子写 `transcode-status.json`（含 `started` 与每次刷新的 `ts`）+ 追加 `transcode-progress.jsonl`（事件：start / phase / file / video / done），前端轮询 `/api/tools/transcode-status` 回传状态 + 尾部 200 条事件；停止走 `taskkill /T /F`。状态文件在相册目录 `.cache/tools/`，不污染 `.albumdata/`，所以重启服务后仍会存在。任务在独立进程跑，**关页面不中断**。启动接口回传 `started`，前端存 `localStorage.pa_trans_job`；重开页面时按 `started` 认领自己的上次任务（`isMyLastJob`），已结束也回显最终结果。服务端重启会丢进程句柄，此时用状态快照 `ts` 是否新鲜（<15 秒）判断脚本仍活跃，避免把在跑的任务误判成结束。不认识且没在跑的旧任务不显示，避免把上次结果当成本次运行。
- **权限与目录**：与管理工具共用鉴权；源目录和输出目录都由用户在页面选（服务端只读扫描，不读客户端文件）。输出目录默认 `self.photos`，允许管理态传入 `destination` 改成任意已存在的服务端目录，服务端 `resolve()` 后校验存在性并拒绝与源目录相同；状态文件仍固定写相册目录 `.cache/tools/`，避免前端轮询路径漂移。生成工具的 `source` 依旧强制取 `self.photos`，不可网页改。

### 7.2 备份校验与恢复工具（`backup_sync.py`）

入口在批量压缩工具页内（`#cmpBackupEntry`），仅文本数据与源文件目录结构调整，不碰照片内容与索引：

- **产物清单**：`JsonlProgress.file()` 在网页转码每成功一个文件时，向**输出目录**追加 `album_manifest.jsonl`（每行：`album_rel / source_rel / source_size / source_hash / source_ext / out_size / tool / ts`）；`source_hash` 是 `blake3_sample.sample_hash(t.src)`，与原图采样指纹一致。旧文件没有清单时走 EXIF 链路。
- **源索引**：`BackupManager.build_source_index()` 只 `stat` 建 `(文件名小写, 大小) -> [Path]` 与 `rel_lower -> Path`；仅冲突键或后续精确验证时才算 `blake3-sample-v1-25-50-75-90-16384` 并缓存到 `hash_cache`。
- **EXIF 读取**：图片用 `read_xmp_fields()` 读文件头尾各 96KB 的 `<TimeEcho:*>` XMP；视频由 `ffmpeg -metadata` 写入 MP4 `udta` 自定义原子，不是 XMP 文本，必须用 `read_meta_fields()` 在 XMP 字段不完整时回退 `read_video_tags()`（`bin/ffprobe.exe -show_format`）。缺了这一步会把全部转码视频误判为 `INVALID`。
- **匹配链路**：EXIF（`TimeEcho:Hash / SourceSize / SourceFormat`）优先，按相册 rel 同目录 + 同主名 + `SourceFormat` 推导源路径，先查同路径再查全局 `(文件名, 大小)` 索引；若推导名落空（如源目录里已是同名 `.h265.mp4`），再用 `by_size` 大小桶懒算采样指纹兜底；EXIF 缺失时按 `album_rel` 查 `album_manifest.jsonl` 走独立链路；两者身份不同记 `CONFLICT`。对未转码、无元数据的原样文件，另用「同相对路径 + 同大小 + 同采样指纹」判 `EXACT`（`match_basis=同路径同指纹（原样文件）`），不做任何移动。状态分 `EXACT / MATCHED / MISSING / AMBIGUOUS / CONFLICT / INVALID`，只有 `MATCHED` 入移动列表，目标 = 相册相对目录 + 命中源文件名；`_finalize()` 判同路径时主名也会剥掉 `.h265 / .venc / .h264` 尾巴。
- **移动与备份**：`execute_moves()` 执行前逐条复核（源存在、大小/hash 未变、目标不存在、无重复目标、无链式冲突、不越界），用 `os.rename` 绝不覆盖，并写 `.albumdata/backup-move-undo-*.json`；`write_photo_list()` 输出 `.albumdata/photo_list_*.json`；`export_backup()` 只打包 `photo_list_*.json` + `favorites.txt / cover.json / private.txt` 为纯文本 zip，不含照片、缩略图、`layout.bin` 或临时 `moves.json`。
- **快速校验模式**：`POST /api/tools/backup-scan` 可传 `quick=true`（`#bkQuick`）。源索引后按 `(目录小写, 去编码尾巴主名小写)` 建 `quick_index`，相册文件若为 `.avif` 或 `.venc/.h265/.h264.mp4` 标准产物，且同 rel 下恰有一个合法输入后缀的源文件（`.jxl/.HEIC/.JPG… → .avif`、`.MOV/.AVI/.mp4/.3gp… → .*.mp4`；同后缀或同编码尾巴不算转换对），直接判 `EXACT`（`match_basis=快速校验（同 rel + 后缀符合）`，`source_hash` 留空），跳过 EXIF 读取与指纹计算；多候选、无候选或非标准产物全部回退完整逻辑。全量真实库 70,963 相册文件实测 13.3 秒（完整模式 464.6 秒），快速命中 70,254、完整回退 709、异常 0。
- **进度与接口**：状态写 `.albumdata/backup-status.json`；`POST /api/tools/backup-scan|cancel|move|export`、`GET /api/tools/backup-status|result|download`；页面内进度条与双环 `#taskHud` 共用同一状态。
- **INVALID 修复（`repair_invalid.py`）**：独立两阶段 CLI，不动相册生成工具职责。阶段 1 读 `backup-result.json` 的 INVALID 项，按「同主名」在 RAW 源目录建索引并列出全部候选（同目录、同类型优先；无不同扩展名候选时，允许「同相对路径、同扩展名」的原样源文件兜底，如 `File003.3gp → File003.venc.mp4`，`tools.json` 已为 ffmpeg 注册 `.3gp`），命令行输出 OSC 8 可点击链接 + 生成 `.cache/tools/repair-review.html` 鼠标核对页与 `repair-plan.json`；阶段 2 `--run` 用户确认后复用 `media_transcode.cmds_for()` 转成 `.avif` / `.venc.mp4`，用 `te_metadata.stamp_avif_xmp()` 或 `add_video_metadata()` 写 `TimeEcho:*`，校验产物 Hash 完整后追加 `album_manifest.jsonl`，最后才通过 `/api/admin/recycle`（或本地 `.albumdata/recyclebin` + `delete.json` 兜底）把旧 `.JPG / .3gp` 移入回收站；失败或目标已存在时绝不动原文件。

---

## 8. 配置参考

`timeecho.env` 与 `config.json` 都在项目根（程序目录）：`timeecho.env` 只保存 `ALBUM_DIR`（即 `album_dir`，唯一真相），模板为 `timeecho.env.example`；`config.json` 只保存行为参数，其中除 `serve.py` 在用户执行照片压缩或备份校验后自动写入 `raw_source_dir`（即 `raw_dir`）外，`gen_album.py` 与 `serve.py` 只读不写，可以放心改。术语定义见 §0。仓库提供 `config.example.json` 作为脱敏模板：Windows 端由 `initalbum.py` 首次运行时自动复制生成 `config.json`，Linux/路由器端由 `deploy/linux/install.sh` 自动复制；发布时不要把真实的 `timeecho.env` 或 `config.json` 入库，见 README。

| 改的字段 | 生效方式 |
|---|---|
| `raw_source_dir`（`raw_dir`） | 最初为空；与 `ALBUM_DIR`（`album_dir`）对应，记录 RAW 源目录，`api_transcode_start` / `api_backup_scan` 成功后由 `_remember_raw_source()` 原子写入本次所选源目录，保持上一次操作的目录；经 `/api/tools/capabilities` 的 `rawSource` 下发给压缩页 `#cmpSource` 与备份校验页 `#bkSource` 作为默认值，备份校验/修复工具在前端未传或结果缺失时回退读取，也可手工修改 |
| `wall.zoom_levels` / `wall.default_zoom` / `thumb.target_row_height` | `/data/ui.json` 每次请求都重读，**刷新页面即生效**，不用重跑生成器或重启服务 |
| `thumb.dpr` / `quality` / `min_edge` 等 | 下次 `gen_album.py` 检测指纹变化，只重建缩略图，不动 EXIF |
| `scan.image_max_pixels` | 下次生成生效；默认 3 亿，放宽 Pillow 默认限制；设 0 关闭检查 |
| `server.port` / `host` | 重启 `serve.py` |
| `ALBUM_DIR`（`timeecho.env`，`album_dir`） | 相册目录唯一真相；改完重启服务即生效（也可通过 `initalbum.py`、`gen_album.py --source` 或 `serve.py --source` 同步写入） |
| `output.data_dir` / `cache_dir` / `thumb_dir` / `recyclebin_dir` | 数据落点：持久化在 `.albumdata`、派生在 `.cache`（含 `thumbnail/`）、回收站在 `.albumdata/recyclebin`。相对路径基于 `album_dir`，改 `timeecho.env` 的 `ALBUM_DIR` 时自动跟着走 |

依赖只有两个 Python 包：**Pillow 13+**（AVIF）和 **Rich**（进度条），脚本启动逐个检测、缺失自动 `pip install`。HTTP 服务、二进制解析、EXIF 读取全用标准库。ffmpeg/ffprobe 由用户放在 `bin/`，不自动下载。

---

## 9. 常用命令

```bash
python gen_album.py                       # 增量生成 + 自动起服务
python gen_album.py --no-serve             # 只生成
python gen_album.py --source DIR           # 指定相册根目录
python gen_album.py --refresh-exif         # 只重解析 EXIF，复用缩略图
python gen_album.py --regen-thumbs         # 强制重生成缩略图
python gen_album.py --force                # 全量重建
python initalbum.py                        # 初始化相册目录 + 写配置 + 设置管理密码（推荐入口）
python gen_album.py --set-pwd              # 旧版兼容入口，不建议再用
python gen_album.py --purge-recycle        # 确认并彻底删除回收站记录里的文件
python serve.py [--host 0.0.0.0] [--port 50002] [--source DIR] [--write-env]
```

**自动启动**：`gen_album.py` 生成完成后按 `server.auto_start` / `port` 拉起 `serve.py`，先停掉本相册上次启动的旧进程以加载新代码。`--no-serve` 可关闭，日志写到 `serve.log`。端口被别的程序占用时不会误杀，只提示查看日志。

---

End of Architecture.
