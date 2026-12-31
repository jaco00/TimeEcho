# UI_DESIGN.md — TimeEcho 前端 UI/UX 设计指导

本文件供**后续 AI 会话继续开发前端时阅读**，描述的是**已落地的当前实现 + 必须遵守的设计约定**。与代码冲突时以 `site/` 源码为准，并顺手修正本文件。

- 架构、数据流、`layout.bin` 字段契约、后端接口见 `ARCHITECTURE.md`（架构唯一真相）；开发流程与硬约束见 `AGENTS.md`。
- 本文件只负责 **UI 视觉规范、组件约定、交互与响应式不变量、性能红线**，不复制架构与数据字段表。
- 原始只读审查报告（含 P0/P1/P2 定位与证据）生成于 2026-12-30 会话工作区 `UI.md`；其 P0/P1 与大部分 P2 已按「先修 bug、后优化」实施，结论沉淀在本文件。

---

## 1. 设计定位：Quiet Gallery（静默影像档案）

照片是主角，界面是安静的辅助层。所有 UI 决策服从三条原则：

1. **克制**：不用大面积高饱和色块抢视觉；蓝色只做「状态与焦点信号」，不做装饰。顶栏、侧栏、分组头一律退为中性色。
2. **一致**：双主题共用同一套 CSS 变量与规则，只换变量值；图标统一 1.8px 线性 SVG；圆角、间距、字号收敛到固定档位。
3. **稳定**：照片墙是真虚拟滚动，所有改动不得破坏预计算坐标与布局稳定性；按钮与控件在 390px～1440px 全宽度内可达、不重叠、不横向溢出。

---

## 2. 技术约束（不可突破）

- 原生 `HTML + CSS + JavaScript`，无框架、无构建、无 `package.json`、不新增第三方依赖。第三方库仅 `site/vendor/` 的 MapLibre GL JS 与 pmtiles.js，供离线地图使用。
- `site/` 是唯一前端真相；每次改前端必须升 `site/index.html` 的 `?v=YYYYMMDDx`（当前 `20261230i`），否则浏览器缓存旧文件。
- 双模式是全局约定：任何新页面、新面板、新弹窗都必须同时支持黑夜/白天（`html.light` + CSS 变量），灯箱恒暗。
- 相册业务数据唯一真相在服务端 `.albumdata/`，经 `serve.py` API 读写；`localStorage` 只允许存 UI 偏好（`pa_theme` 等）与任务认领，不得作为相册数据终点。
- 展示端可能在低功耗 ARM 路由器上跑、数据量约 6 万张照片；不做 O(n²) 碰撞避让、不做未经验证的复杂 DOM 回收机制。
- 离线优先：不请求在线瓦片、不加载外部字体/CDN、不引入 emoji 图标。

---

## 3. 设计令牌（当前实际值）

定义在 `site/style.css` 的 `:root` 与 `html.light`（第 1–15 行）。**新增样式一律引用变量，不写裸 hex**；确需新增语义色时同时补两套主题。

### 3.1 颜色

| Token | 深色 | 浅色 | 语义与用法 |
|---|---|---|---|
| `--bg` | `#0f1115` | `#f5f6f8` | 页面/照片墙底色 |
| `--panel` | `#171a21` | `#ffffff` | 侧栏、卡片、搜索框、弹层底 |
| `--panel2` | `#1e222b` | `#eef1f5` | 抬升表面、次要容器、选中态底 |
| `--line` | `#2a2f3a` | `#dfe3ea` | 1px 分隔线与控件边界 |
| `--fg` | `#e8ebf2` | `#1f2430` | 主文字（对比度 15.83:1 / 14.35:1） |
| `--muted` | `#929bad` | `#5b6475` | 次级文字（6.76:1 / 5.51:1），均达 AA |
| `--muted-foreground` | `var(--muted)` | `var(--muted)` | 兼容别名，不得缺失 |
| `--accent` | `#6ba3ff` | `#1d4ed8` | **文字/图标/焦点环专用**，不用于实心按钮底 |
| `--accent-solid` | `#2563eb` | `#2563eb` | **实心主按钮背景专用**（白字 5.17:1） |
| `--on-accent` | `#ffffff` | `#ffffff` | 实心主按钮前景，配 `--accent-solid` 使用 |
| `--accent-soft` | `#243449` | `#e3ebfd` | 激活态淡色底（信息/主题图标块）；配 `--accent` 文字 5.00:1 / 5.61:1 |
| `--danger` | `#e05263` | `#d93b4d` | 删除、危险操作 |
| `--toast-bg` / `--toast-ok` | `#1e3532` / `#3aa798` | `#e6f4f1` / `#2f8d7e` | 提示条与成功态 |
| `--upload-live` | `#46d47b` | `#1f9d55` | 上传进行中指示 |
| `--topbar-bg` | `rgba(15,17,21,.92)` | `rgba(255,255,255,.92)` | 顶栏半透明毛玻璃底 |
| `--toolbar-bg` | `#171a21` | `#eef1f5` | 顶栏右侧一体化托盘底 |
| `--toolbar-btn` | `#1e222b` | `#ffffff` | 托盘内抬升按钮底 |
| `--toolbar-btn-hover` | `#272c36` | `#f7f9fc` | 托盘按钮悬停底 |
| `--admin-ok` | `#37cf90` | `#0b8057` | 管理模式绿点与开锁图标（图标/状态用，非正文色） |
| `--topbar-h` | `58px`（≤620px 为 `90px`） | 同左 | 联动 `.topbar`/`.group-head`/`.year-rail`/`.map-wrap` |
| `--sidebar-w` | `232px`（≤900px 为 `62px`） | 同左 | 侧栏宽度，改时同步 `.map-wrap` 的 left |

**强调色三条铁律**：
1. `--accent` 只用于文字、图标、焦点环、细边框与激活淡底上的前景。
2. `--accent-solid` 只用于实心主按钮（`.zoom-btn.active` 历史用法已废弃；现有 `.setup-btn.primary`、`.modal-actions .primary`、`.imp-actions .primary`、`.setup-card-main .setup-num`）；若新加实心主按钮，必须 `background:var(--accent-solid);border-color:var(--accent-solid);color:var(--on-accent)`。
3. 顶栏不再有整块实心蓝；选中态一律「表面抬升 + 淡蓝底 + 1px 蓝边」。

**灯箱独立主题陷阱（务必保留）**：`html.light .lightbox`（`style.css:753-757`）把 `--fg/--muted/--panel2/--line/--accent` 锁回暗色，**必须同时写 `color:var(--fg)` 显式重算继承色**——只覆盖自定义属性不会改变已继承的 `color`，否则白天模式灯箱信息面板标题会变成浅字浅底（1.18:1）。当前标题 15.30:1、次级文字 6.53:1。

### 3.2 字体与排版

- 字体栈：`-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif`（系统字体，零网络请求）。
- 字号档位：11 / 12 / 13 / 14 / 17 / 19 / 20px；可读正文与标签下限 **11px**，核心信息 12–13px，标题 17–20px。避免再引入 9px / 10px 文本。
- 计数、日期、时长、容量统一 `font-variant-numeric:tabular-nums`。

### 3.3 间距、圆角、阴影

| 类别 | 规范 |
|---|---|
| 间距 | 托盘内组间距 8px、分隔线两侧 6px；顶栏内边距 `0 20px`（≤620px `8px 12px`）；卡片间距 12–16px |
| 圆角 | 控件 8–10px；托盘/图标块/缩放段 12px；托盘外框 14px；卡片面板 12–16px；侧栏导航 22px；胶囊与圆点 999px |
| 阴影 | 顶栏、侧栏、分组头**无阴影**，靠 1px 边框分隔；阴影仅用于弹层（`.more-menu`、`.modal-card`、`toast`、`.task-hud`） |
| 分隔线 | `.tray-sep` 1px × 24px，仅 PC 托盘内出现；窄屏 `display:none` |

### 3.4 图标

- 全部为 `index.html` 内联 `<svg><use href="#i-..."/></svg>` symbol；基底样式 `svg{fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}`（`style.css:42`）。
- 尺寸 16 / 20 / 24 三档，空态 32 / 40；**禁止使用 emoji 或 Unicode 字符充当图标**（历史 `🔒/🔓/▶/✓/×/›` 已全部替换）。
- 锁语义：合锁 `#i-lock`（未登录）、开锁 `#i-lock-open`（管理模式），另加绿色状态点 `.admin-dot`；**不得再用眼睛图标或黄色 emoji 表示开锁**。
- 小图标控件通过 `::before{content:'';position:absolute;inset:-6px}` 扩大热区至约 44px，视觉尺寸不变。

---

## 4. PC 顶栏规范（用户已确认：方案 B · 一体化长托盘）

结构：`[ 搜索 ] ... [ 一体化托盘：信息 | 主题 │ 缩放 │ 管理 | EN | ⋯ ]`，**整组靠右**（`.tools-tray{display:flex;flex:0 1 auto;margin-left:auto;height:44px;padding:4px;border-radius:14px}`）。1440×900 下托盘右边界距视口 20px，与搜索框之间留白约 312px。

| 区块 | 元素 / id | 规格 |
|---|---|---|
| 搜索 | `#search` | `flex:0 1 auto; width:clamp(180px,26vw,340px)`，36px 高视觉、圆角 9px；聚焦 1px `--accent` 边框 + 2px 轮廓 |
| 信息 / 主题 | `#capToggle`、`#darkToggle` | 36×36 纯图标按钮，12px 圆角；文字 `.pill-text` 用 sr-only 保留给读屏；`aria-pressed` 与 `.on` 同步；激活态 `--accent-soft` 底 + `--accent` 图标 |
| 缩放 | `#zoomTools`、`#zoomSeg`、`.zoom-label` | 36px 高缩放段；选中态 `--toolbar-btn` 抬升 + 1px `--line`，取消实心蓝；仅照片墙视图显示 |
| 管理 | `#adminBtn` | 36px 高抬升按钮；内含 `<svg><use href="#i-lock"/></svg>`、`.admin-dot`、`.admin-label`；悬停蓝边 + `cursor:pointer`；管理模式换 `#i-lock-open` + 绿点 + 淡绿底 |
| 语言 | `#langBtn` | 36px 高抬升按钮，CN/EN 切换 |
| 更多 | `#albumMoreWrap` / `#albumMoreBtn` | 36×36 抬升按钮，仅在相册/目录/回收站等对应视图出现；菜单含上传、返回相册、全选、删除相册/目录、清空回收站 |

**必须保留的 DOM 契约**：
- 所有控件 id 不变，`app.js` 事件绑定依赖它们；改结构时不要改 id。
- `syncAdminButton()`（`app.js:496-507`）**只更新 `.admin-label` 与 `use[href]`**，绝不能用 `btn.querySelector('span')`——第一个 span 是 `.admin-dot`，曾因此把文案写进绿点造成「管理管理」重复。
- `syncTopbarHeight()`（`app.js:16-19`）动态读取 `.topbar` 实测高度写进 `TOPBAR_H`，年份轨道与虚拟滚动起点依赖它；调整顶栏高度/换行后必须调用（resize 与初始化已调用）。
- 工具页隐藏搜索（`body.tool-view #search{display:none}`），托盘靠右不变。

**窄屏（≤620px）**：`:root{--topbar-h:90px}`；`.tools-tray{display:contents}` 让托盘子元素直接参与两行顶栏流；`.tray-sep{display:none}`；第 1 行 `#search`（216px）+ 信息 + 主题，第 2 行缩放 + 管理 + EN + 更多；信息/主题仍用 36×36 紧凑图标按钮（恢复旧胶囊文字会挤成三行并裁切首行）。

---

## 5. 公共组件约定

| 组件 | 当前约定 |
|---|---|
| 侧栏 | 左侧固定 `--sidebar-w`；导航项 `.tab` 与 `.tab.active`；底部照片计数、磁盘进度条（绿=相册、蓝=同盘其他）、无外框服务端状态行；≤900px 收成 62px 图标栏，`html.light .brand-light` 在 ≤900px 必须显式隐藏，避免压顶栏 |
| 照片墙 | 真虚拟滚动（`updateVirtualWall`），预计算 `g.y` 与行坐标，只绘制视口附近图块；`wallWidth()` 下限 `160`（`app.js:1963`，原 320 会让 390px 照片格压年份条）；分组外壳 `mountWallShells()` 用 `textContent` + `space` 事件委托，禁止退回逐组 `innerHTML` 与 3,439 个监听器 |
| 选择圆圈 | `.sel-box` 默认隐藏、悬停显现、选中深蓝底白勾；图片缩小 `scale(.92)` 露淡蓝底；每次重绘 `refreshTileSelection()` 重新套用选中态；分组全选 `.grp-sel` 用事件委托的 `data-gi` |
| 相册/文件夹卡片 | 相册页与目录页共用 `.gallery-card`（圆角 14px 轻玻璃 + 4:3 圆角封面）；右下角 `.cnt-badge` 用 `rgba(0,0,0,.36)` + `backdrop-filter:blur(6px)` + 文字微阴影，比早期 `.72` 更透；标题单行省略、溢出才挂 `title`。**目录卡片（层级态与平铺态）一律显示从相片根目录起的相对路径**（`2009/iphone`，绝不带磁盘绝对路径），父级 `.card-path` 用 `--muted` 小字（12px / ≤620px 11px）与 500 字重，末级 `.card-leaf` 保持 16px（≤620px 14px）暗色纯白 / 浅色 `--fg` 且 700 加粗；此分色分号规则只作用于目录名字，相册卡片仍整名同字号、顶部面包屑不受影响 |
| 目录面包屑 | `.dir-crumb .cb` 无边框无底色、纯白字体（浅色 `--fg`）、14px/600，每段（含当前段）都可点击返回对应层级，悬停改 `--accent` 并出下划线；分隔符 `.sep` 用 `--muted` |
| 分组头与年份轨道 | `.group-head` 实底 `var(--bg)`（不能半透明渐变，否则滚动透底）；`position:sticky;top:var(--topbar-h)`；年份标签 `top` 钳制在 `[14, H-14]` 并参与密度判定，避免首末标签裁切 |
| 灯箱 | 恒暗；`html.light .lightbox` 重算变量 + `color`；原图加载前用模糊缩略图占位再淡入；信息面板 `.info-panel` 与 `.info-head h3` 显式绑定 `var(--fg)`；键盘 `Esc` 关闭、`←/→` 切换、`i` 开关信息 |
| 弹窗 | 7 个 `.modal` 共享统一键盘/焦点行为（`app.js:5243` 起）：Escape 关闭、遮罩点击兜底（先触发各弹窗自己的 `close()` 以收尾 `askConfirm` 的 Promise）、Tab/Shift+Tab 焦点陷阱、关闭后焦点还原；新增弹窗必须带 `.modal-backdrop` 与 `role="dialog" aria-modal="true"` |
| Toast 与多选条 | `.toast-host` 在 `body.has-selection` 时上移至多选条上方，避免遮挡 |
| 备份校验与恢复 | 挂在「批量压缩转码工具」页内，由 `#cmpBackupEntry` 进入、`#bkBack` 返回，加 `.backup-open` 隐藏压缩页头，两个跳转按钮用 `.nav-btn` 深色描边 + `→ / ←` 箭头与 hover 高亮明确可点击；状态徽标置于标题右侧而非按钮旁；备份包导出区独立成块并带「备份包导出（仅文本）」小标题，生成后「↓ 下载备份包」以蓝色主按钮显眼呈现；状态分级 `EXACT / MATCHED / MISSING / AMBIGUOUS / CONFLICT / INVALID`，**仅 `MATCHED` 进移动列表**，异常行红色展示且不可勾选；移动需二次点击确认，执行前逐条复核并在 `.albumdata` 写 `backup-move-undo-*.json`；`album_manifest.jsonl` 由批量压缩写入输出目录；图片 `TimeEcho:*` 读 XMP 头尾、视频读 MP4 容器标签（`ffprobe -show_format`，不能用 XMP 正则）；`photo_list_*.json` 与 `favorites.txt / cover.json / private.txt` 打包成纯文本备份 zip；点击「开始校验」立即清空移动/异常列表与计数，并按 `started` 时间戳拦截上一轮结果回灌；页面进度条与通用双环 `#taskHud`（内环 done/total、外环当前文件名）共用 `/api/tools/backup-status`，粘性表头必须保持不透明背景，避免滚动时与首行文字重叠；`#bkQuick` 勾选「快速校验（同 rel 且后缀符合）」时，源文件与压缩文件目录+主名一致且后缀为合法转换对（`.jxl/.HEIC/.JPG… → .avif`、`.MOV/.AVI/.mp4/.3gp… → .*.mp4`）且候选唯一即直接判 `EXACT`，跳过 EXIF/Hash，其余自动回退完整校验逻辑 |
| 地图 | 离线 MapLibre + `map.pmtiles`；暗色底图加滤镜避免割裂，`.map-hint` 带描边底板。聚合圆直径 30–56px（`26 + log2(n+1)*3.6`），内嵌随机 1–4 张**现成 `/thumb/` 缩略图**经 CSS grid 裁圆拼贴（`loading="lazy"`，不改导入程序、不生成额外小图），右上角紫色 `#7c3aed` 张数角标 `19px`；不做碰撞避让，避免低配端 O(n²)。点击分工：**角标 = 该区域全部照片入口**（`enterMapCellWall()` 直接进入虚拟照片墙），**圆圈内拼贴图 = 打开被点的那一张**（`mapMosaicHtml()` 返回与 `<img>` 顺序一致的 `ids`，`mosaicHitId()` 按落点反推 m1/m2/m3/m4 宫格，`showCell(c, startId)` 用 `state.current.indexOf(startId)` 精确定位灯箱索引）；点圆圈进灯箱时记 `state.lbFromMap`，灯箱工具条显示 `#lbMapAll`「查看该区域全部 N 张照片」，点击后以 `state.mapCellIds` 集合复用虚拟照片墙，顶部 `#mapCellHead` 显示主要地名与「返回地图」；离开灯箱或切换视图自动清除，普通照片墙进灯箱不显示该入口 |

---

## 6. 交互与可访问性

- **全局 `:focus-visible`**：`outline:2px solid var(--accent);outline-offset:2px`；`#search:focus` 同样显式给轮廓。
- **图标按钮**：必须有 `title`、多语言 `data-i18n-title`、状态按钮带 `aria-pressed`；热区 ≥44px。
- **动效**：仅 0.12–0.3s 透明度/底色/位移过渡，不做大幅弹性动画；`@media (prefers-reduced-motion:reduce)` 全局关闭动画与过渡（`style.css:1049`）。
- **悬停视频**：同时最多 1 个实例（`activeHoverVideo`），延迟 250ms，`pointer:coarse` 触屏或 `prefers-reduced-motion` 下不自动播放；离开时销毁并释放 `src`。
- **键盘**：`/` 聚焦搜索（如现有实现）、`Esc` 关闭弹窗/灯箱、弹窗内 Tab 循环；输入态下的按键不被全局快捷键劫持。

---

## 7. 响应式不变量与验收基线

每次改前端后，在真实 Chrome 中至少跑 **1440×900 与 390×844 × 深色/浅色** 四组，对照下表：

| 指标 | 期望值 |
|---|---|
| 控制台错误 / 横向溢出（`body.scrollWidth`） | **0 / 0** |
| 390px 搜索框宽度 | ≥144px（当前 216px），可输入 |
| 390px 顶栏按钮 | 全部在视口内、无重叠、两行排布 |
| 390px 照片格右边界 vs 年份轨道起点 | 326px < 332px（不得压轨道） |
| 实心主按钮白字对比度 | ≥4.5:1（当前 5.17:1） |
| 灯箱信息面板标题 / 次级文字 | 15.30:1 / 6.53:1（双主题） |
| 搜索输入首键同步耗时 | 0ms（120ms 防抖，合并为一次渲染） |
| 7 个弹窗 | Escape / 遮罩 / Tab 焦点陷阱 / 焦点还原全部通过 |
| 地区卡片（188 张） | 0 处省略号截断 |
| 年份轨道首末标签 | 不被裁切 |

---

## 8. 性能红线

- 搜索输入 **120ms 防抖**（`app.js:5184`）；非搜索触发的 `render()` 会 `clearTimeout(searchTimer)`，避免视图切换与待执行渲染重复。
- 保留虚拟滚动与预计算坐标；`mountWallShells()` 用 `textContent` + 事件委托；不在滚动中做全量 DOM 重建。
- 悬停视频单实例、有延迟；地图圆圈不引入 O(n²) 碰撞算法。
- 不为微小收益新增依赖、构建步骤或复杂 DOM 回收机制。

---

## 9. 后续 AI 开发 SOP

1. **先读**：`AGENTS.md`（硬约束与工作流）→ 本文件（UI 规范）→ `ARCHITECTURE.md`（涉及数据/接口时）→ 对应 `site/` 源码。**不要只凭文档推断代码**。
2. **改动最小化**：只改相关文件，优先复用现有 class 与函数；新增视觉元素先查是否有对应语义 Token；“先修 bug，再谈优化”。
3. **升版本号**：改 `index.html` 的 `?v=`（如 `20261230i` → `20261230j`），否则浏览器缓存旧资源。
4. **校验**：`node --check site/app.js`；本地服务 `http://127.0.0.1:50002/` 可用时，用无头 Chrome / CDP 实测双主题 × 双尺寸 × 主要视图，对照 §7 验收基线，并核对控制台错误。
5. **同步文档**：规则或设计变更时同步本文件与 `AGENTS.md`；涉及锁头、顶栏状态的实现变更还要同步 `ARCHITECTURE.md` 与 `README.md` 中的相关描述。
6. **汇报**：改了哪些文件、为什么、测了什么、遗留问题。

**特别提醒**：原始审查报告中的 P0/P1 与大部分 P2 已完成，不要把已修复项当成待办重复实施；当前真实待办（有意未做，避免风险）仅剩：断点体系统一、品牌图 SVG 化、地图圆圈碰撞避让、复杂 DOM 回收机制。

---

## 10. 变更记录

| 日期 | 版本 | 内容 |
|---|---|---|
| 2026-12-30 | `20261230c` | P0 修复：390px 两行顶栏 + `wallWidth()` 下限 160；灯箱白天信息面板对比度；拆分 `--accent`/`--accent-solid`；搜索 120ms 防抖 + `mountWallShells` 事件委托 |
| 2026-12-30 | `20261230f` | P1/P2：弹窗统一 Escape/遮罩/焦点陷阱；`--muted-foreground`；动态 `TOPBAR_H`；年份标签钳制；吸顶实底；Toast 避让；单色 SVG 图标替换 emoji；悬停视频并发限制；灯箱占位淡入；字号下限与 i18n 补齐 |
| 2026-12-30 | `20261230i` | PC 顶栏方案 B 一体化长托盘、整组靠右；单色 `#i-lock`/`#i-lock-open` + 绿点管理态；修复 `.admin-label` 文案重复；同步 `ARCHITECTURE.md`、`README.md` |
