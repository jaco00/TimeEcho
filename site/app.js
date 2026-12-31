/* TimeEcho 前端：零依赖，DataView 读 layout.bin，justified 照片墙，分级地图聚合 */
(() => {
  'use strict';

  const REC = 40;
  const FLAG = { VIDEO: 1, GPS: 2, FAV: 4, PAIRED: 8, LIVE: 16 };
  let TARGET_H = 300;        // 行高上限 CSS px；启动时由 /data/ui.json 读 config.json 的 thumb.target_row_height
  const MIN_H = 170;         // 窄屏最小行高，避免手机上仍按大屏尺寸铺图
  const WIDE_REF = 1600;     // 内容宽度达到该值时行高为 TARGET_H
  const GAP = 3;
  const TOLERANCE = 0.5;     // 行高浮动 ±50%
  const CAP_H = 28;          // 图下信息条高度；跟随「显示图片信息」开关，各缩放档均显示
  let HEAD_H = 38;           // .group-head 高度：相册详情页隐藏分组标题时置 0
  const GROUP_GAP = 26;      // .group 的 margin-bottom
  let TOPBAR_H = 58;         // 顶栏高度，年份条/分组头都贴在它下面；窄屏两行顶栏时同步实测值
  function syncTopbarHeight() {
    const tb = document.querySelector('.topbar');
    if (tb) TOPBAR_H = tb.getBoundingClientRect().height || TOPBAR_H;
  }
  const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)');
  const COARSE_POINTER = window.matchMedia('(pointer: coarse)');
  let activeHoverVideo = null;
  function stopHoverVideo() {
    if (!activeHoverVideo) return;
    const v = activeHoverVideo;
    activeHoverVideo = null;
    try { v.pause(); v.removeAttribute('src'); v.load(); } catch (_) {}
    v.remove();
  }

  // 预计算的 g.y 是相对 stage 顶部的；普通视图 stage 紧跟顶栏，标签页上方还有一整块标签面板。
  // 返回这段额外高度，让年份条和虚拟滚动在标签页也对得上；普通视图返回 0，行为不变。
  function wallOriginShift() {
    const top = stage.getBoundingClientRect().top + window.scrollY;
    return Math.max(0, top - TOPBAR_H);
  }

  const state = {
    view: 'timeline',
    items: [],          // 按 layout.bin 顺序（时间倒序）存，数组下标 ≠ id
    byId: null,         // Map<id, item>：按真实 id 取记录，凡用 id 索引都走这里
    noIndex: false,     // layout.bin 缺失/为空：初始化后还没跑过生成工具
    strings: null,
    videos: [],         // 视频墙：生成器产出的真视频列表（排除动态图），按时间倒序
    groups: [],         // 当前视图分组 [{label,count,items}]
    query: '',
    albumFilter: 0,
    current: [],        // 当前可见 rows 的扁平列表（灯箱导航用）
    mapZoom: 6,
    mapData: null,
    lbFromMap: null,    // 地图圆圈进入灯箱时记下整格 ids，供灯箱「查看该区域全部照片」入口使用
    mapCellIds: null,   // 非空时照片墙只显示这组 id（从地图区域进入）
    mapCellTitle: '',
    favSet: new Set(),
    favSnapshot: null,  // 收藏夹当前页的快照：进入时定格，取消收藏不立即移出列表
    regions: null,      // 地区卡片缓存（按当前语言生成）
    regionFilter: null, // 当前选中的地区 key，null 表示显示地区卡片墙
    ui: null,            // {zoom_levels, default_zoom, target_row_height}，来自 config.json
    zoom: 100,           // 照片墙缩放档位（百分比）
    cap: true,           // 是否显示图下信息（顶栏开关，localStorage 记忆）
    rail: null,          // 右侧年份拖动条的刻度索引 {H,total,offsets,years}
    wall: null,          // 虚拟滚动的预计算布局 {groups:[{label,rows,y,h,count}],totalH,width,topPad}
    exif: null,          // 静态 exif.json 的 items 数组（下标=照片 id），首次点 Info 时懒加载
    deleted: new Set(),  // 回收站里的 rel 相对路径（稳定主键，重建相册后依然对得上）
    private: new Set(),  // 隐藏照片的 rel 清单（.albumdata/private.txt，仅管理模式可见）
    deletedDirs: new Set(),  // 回收站里的相册目录前缀（albums/<name>/）
    trashItems: [],      // 回收站虚拟 item（来自 /api/admin/trash-list，按 rel）
    trashDirs: [],       // 回收站里的相册卡片（来自 trash-list 的 dirs）
    covers: {},          // 相册名 -> 原图相对路径（来自 /data/cover.json，手动封面）
    admin: false,        // 是否已进入管理模式
    adminEnabled: false, // 服务端是否设置了管理密码
    selected: new Set(), // 管理模式选中的 id
    lastAnchor: null,    // Shift 连选的起点 id
    diskAlbums: [],      // 磁盘上 albums/ 下的直接子目录名，来自 /api/albums
    albumCreated: {},    // 相册名 -> 创建时间，网页新建的相册按创建时间倒序排最前
    albumRoot: 'albums', // 相册根目录名（取 config.json 的 album.root 末段）
    moves: {},           // 旧 rel -> 移入新相册后的新 rel（来自 /api/albums，持久化在 .albumdata/moves.json）
    tags: [],            // 有照片的标签 [{id,name,count}]，来自 /api/tags
    tagId: '',           // 当前选中的标签 id
    tagRels: null,       // 当前标签的 rel 数组（稳定主键）
    tagLoaded: false,    // 标签清单是否已拉取过
    dirPath: '',         // 当前目录相对路径（''=根），按 rel 的前缀目录切分
    dirTree: null,       // 目录树：从 items 的 rel + 磁盘目录列表现场构建
    diskDirs: [],        // 磁盘上的全部目录 rel（含空目录），来自 /api/dirs
    dirCreated: {},      // 目录 rel -> 创建时间（Unix 秒，来自 /api/dirs；新建目录排最前）
    diskDirsLoaded: false,
    dirFlat: false,      // 目录页是否平铺显示全部子目录（带封面）；收起后按层级浏览
  };
  const TAG_ICO = {
    people: 'i-tag-person', portrait: 'i-tag-person', child: 'i-tag-person', group: 'i-tag-person',
    animal: 'i-tag-animal', macro: 'i-tag-animal',
    landscape: 'i-tag-nature', sea: 'i-tag-nature', mountain: 'i-tag-nature', sky: 'i-tag-nature',
    water: 'i-tag-nature', panorama: 'i-tag-pano',
    city: 'i-tag-city', building: 'i-tag-city', street: 'i-tag-city',
    food: 'i-tag-food', id: 'i-tag-doc', document: 'i-tag-doc', screenshot: 'i-tag-doc',
    receipt: 'i-tag-doc', oldphoto: 'i-tag-old',
  };
  let relToId = null;    // rel -> id：按稳定 rel 找照片，重建后依然对得上
  const importTool = { cap: null, status: null, events: [], timer: null, pollMs: 0,
    pending: false, pendingTask: null, pendingView: null, albumStale: false,
    runtime: null, rtKind: null, rtTimer: null, rtStatus: null, rtEvents: [] };
  const IMPORT_STAGES = ['扫描', '解析 EXIF / GPS', '生成缩略图', '写入索引', '完成'];
  const CLASSIFY_STAGES = ['扫描缩略图', '加载模型', '分类中', '写入清单', '完成'];
  const classifyTask = () => ($('#impTask')?.value === 'classify');

  // 分类进度和转码一样按目标目录持久化：状态文件写在 <相册>/.cache/tools/，
  // 页面重开直接从该文件回显；localStorage 只记「本浏览器启动过的最后一次」。
  const CLS_JOB_KEY = 'pa_cls_job';
  function rememberClsJob(started, source) {
    try {
      localStorage.setItem(CLS_JOB_KEY,
        JSON.stringify({ started: Number(started) || 0, source: source || '' }));
    } catch (_) { /* 隐私模式下不记忆，不影响运行 */ }
  }
  function myLastClsJob() {
    try { return JSON.parse(localStorage.getItem(CLS_JOB_KEY) || 'null'); }
    catch (_) { return null; }
  }
  function isMyClsJob(st) {
    if (!st || !st.started) return false;
    const j = myLastClsJob();
    if (!j || !j.started) return false;
    if (j.source && st.source && j.source !== st.source) return false;
    return Math.abs(Number(st.started) - Number(j.started)) <= 10;
  }

  const $ = (sel) => document.querySelector(sel);
  const stage = $('#stage');
  const importPanel = $('#importPanel');
  const compressPanel = $('#compressPanel');
  const setupPanel = $('#setupPanel');
  const counter = $('#counter');
  const capTools = $('#capTools');
  const capToggle = $('#capToggle');
  const lightbox = $('#lightbox');
  const mapWrap = $('#mapWrap');
  const selBar = $('#selBar');

  function thumbURL(id) {
    // 回收站虚拟 item：原图已不在 layout 里，缩略图走服务端现场生成接口（按 rel）。
    const vi = state.byId?.get(id);
    if (vi && vi.virtual && vi.thumbUrl) return vi.thumbUrl;
    const t = state.strings.thumbs[id];
    if (!t) return '';
    // 版本号来自生成器指纹：缩略图尺寸/质量变了 URL 就变，
    // 浏览器不会再拿 max-age 缓存的旧小图冒充新图（照片墙发虚的根因）。
    const v = state.strings.thumb_version || '';
    return `/thumb/${encodeURI(t)}${v ? '?v=' + v : ''}`;
  }
  // 手动封面：cover.json 里存原图相对路径，mirror 布局下缩略图 = 去扩展名 + .webp。
  // 用 strings.thumbs 里的现成路径更稳（兼容将来换 hashed 布局）。
  function coverURL(name, fallbackId) {
    const rel = state.covers[name];
    if (rel) {
      // 只从当前索引 state.items 查：回收站休眠封面不在索引里，自动回退默认封面，
      // 恢复插回索引后又自动复活，不会出现 404 破图。
      const stem = rel.replace(/\\/g, '/').replace(/\.[^.]+$/, '');
      for (const it of state.items || []) {
        if (it.src && it.src.replace(/\.[^.]+$/, '') === stem && !isHiddenRel(it.src)) return thumbURL(it.id);
      }
    }
    return fallbackId ? thumbURL(fallbackId) : '';
  }

  function photoURL(id) {
    const vi = state.byId?.get(id);
    if (vi && vi.virtual && vi.photoUrl) return vi.photoUrl;
    const p = state.strings.paths[id];
    return `/photos/${p.split('/').map(encodeURIComponent).join('/')}`;
  }
  function videoURL(rel) {
    if (!rel) return '';
    return `/photos/${rel.split('/').map(encodeURIComponent).join('/')}`;
  }

  // ---------- 磁盘占用双色条：绿=相册目录，蓝=盘上其他文件，剩余=空闲 ----------
  function fmtDisk(b) {
    const G = 1024 ** 3, T = 1024 ** 4;
    if (b >= T) return (b / T).toFixed(2) + ' TiB';
    return (b / G).toFixed(1) + ' GiB';
  }
  // ---------- 服务端在线状态：侧栏底部绿点，用 /api/storage 作轻量心跳 ----------
  function setServerStatus(online) {
    const el = $('#serverStatus');
    if (!el) return;
    el.classList.toggle('offline', !online);
    el.title = online ? t("Server online") : t("Server offline");
  }
  async function loadStorage() {
    const box = $('#storage');
    try {
      const r = await fetch('/api/storage?t=' + Date.now(), { cache: 'no-store' });
      setServerStatus(r.ok);
      const d = r.ok ? await r.json() : null;
      if (!d || !d.ok || !d.total) return;  // 读不到就不显示，绝不影响相册
      const pct = (b) => Math.max(0, Math.min(100, (b / d.total) * 100));
      const albumPct = pct(d.album), otherPct = pct(d.other);
      $('#storageAlbum').style.width = albumPct + '%';
      const other = $('#storageOther');
      other.style.left = albumPct + '%';
      other.style.width = otherPct + '%';
      $('#storageText').textContent = `${fmtDisk(d.used)} / ${fmtDisk(d.total)} used`;
      box.title = t("Album {0} (green) - Other files {1} (blue)\\n", fmtDisk(d.album), fmtDisk(d.other))
                + t("Used {0} / Total {1} - Free {2}", fmtDisk(d.used), fmtDisk(d.total), fmtDisk(d.free));
    } catch (_) { setServerStatus(false); /* 磁盘 API 失败时保持隐藏，不影响主流程 */ }
  }

  // ---------- 加载 ----------
  let storageTimer = null;
  async function load() {
    loadStorage();  // 与照片元数据并行，各自容错
    if (!storageTimer) storageTimer = setInterval(loadStorage, 60000);  // 60s 心跳
    try {
      const [binRes, strRes, uiRes, diskRes] = await Promise.all([
        fetch(`/data/layout.bin?t=${Date.now()}`),
        fetch(`/data/strings.json?t=${Date.now()}`),
        fetch(`/data/ui.json?t=${Date.now()}`),
        fetch('/api/albums', {cache: 'no-store'}),
      ]);
      try {
        const dj = diskRes.ok ? await diskRes.json() : {};
        state.diskAlbums = dj.albums || [];
        state.moves = dj.moves || {};
        state.albumCreated = dj.created || {};
        state.albumRoot = dj.albumRoot || 'albums';
      } catch (_) { state.diskAlbums = []; state.moves = {}; state.albumCreated = {}; }
      // 回收站清单与服务端管理状态：缺失时按空处理，不影响相册正常浏览。
      try {
        const delRes = await fetch(`/data/delete.json?t=${Date.now()}`);
        if (delRes.ok) {
          const del = await delRes.json();
          // rel 是稳定主键；Z 方案下被删照片已从索引真删，这里只作迁移前兜底。
          // purged 仅作审计，不再参与隐藏（否则同名新照片会被旧墓碑误杀）。
          state.deleted = new Set((del.items || [])
            .map((x) => (typeof x === 'string' ? x.replace(/\\/g, '/') : (typeof x?.rel === 'string' ? x.rel.replace(/\\/g, '/') : '')))
            .filter(Boolean));
        }
      } catch (_) { state.deleted = new Set(); }
      // 手动封面：cover.json 缺失时按空处理，相册回退到生成时的默认封面。
      try {
        const covRes = await fetch(`/data/cover.json?t=${Date.now()}`);
        if (covRes.ok) {
          const cov = await covRes.json();
          state.covers = (cov && typeof cov.albums === 'object' && cov.albums) || {};
        }
      } catch (_) { state.covers = {}; }
      // 初始化后还没跑生成工具时，layout/strings/albums 可能都不存在。
      // 这是正常的首次使用状态，交给 setup 面板引导，不要卡在「加载失败」。
      let buf = new ArrayBuffer(0);
      if (binRes.ok) buf = await binRes.arrayBuffer();
      state.noIndex = !binRes.ok || !strRes.ok || buf.byteLength === 0;
      if (state.noIndex) {
        state.strings = {
          thumbs: [], paths: [], names: [], cameras: [], albums: [], places: [],
          geoPlaces: {}, liveVideos: {}, durations: [],
        };
        state.albums = [];
      } else {
        state.strings = await strRes.json();
        state.albums = [];
      }
      mergeDiskAlbums();
      // UI 参数由 serve.py 直接读 config.json 提供，改配置刷新页面就生效，不用重跑生成器。
      try {
        state.ui = uiRes.ok ? await uiRes.json() : null;
      } catch (_) { state.ui = null; }
      state.ui = state.ui || { zoom_levels: [100, 80, 60], default_zoom: 100, target_row_height: 300 };
      TARGET_H = Math.max(80, Number(state.ui.target_row_height) || 300);
      const savedZoom = Number(localStorage.getItem('pa_zoom'));
      state.zoom = state.ui.zoom_levels.includes(savedZoom) ? savedZoom : state.ui.default_zoom;
      const savedCap = localStorage.getItem('pa_caption');
      state.cap = savedCap === null ? true : savedCap === '1';
      syncCapToggle();
      buildZoomBar();
      // 用 onclick 覆盖绑定：reloadIndex 会重新调用 load()，addEventListener 会逐次叠加
      capToggle.onclick = () => {
        state.cap = !state.cap;
        syncCapToggle();
        localStorage.setItem('pa_caption', state.cap ? '1' : '0');
        document.body.classList.toggle('cap-on', state.cap);
        if (!state.wall || !state.wall.groups.length) return;
        // 记住顶部可见分组，重算高度后把滚动位置对齐到同一分组，避免内容跳动。
        const anchor = groupIndexAt(window.scrollY);
        const anchorY = state.wall.groups[anchor].y;
        reflowWallHeights();
        applyWallHeights();          // 同步 spacer 高度、可见图块高度与分组位置
        const newY = state.wall.groups[anchor].y;
        window.scrollTo(0, Math.max(0, window.scrollY + (newY - anchorY)));
        if (state.rail) buildRail();
      };

      const dv = new DataView(buf);
      const count = Math.floor(buf.byteLength / REC);
      const items = [];
      for (let k = 0; k < count; k++) {
        const o = k * REC;
        const id = dv.getUint32(o, true);
        const ts = dv.getUint32(o + 4, true);
        const w = dv.getUint16(o + 8, true);
        const h = dv.getUint16(o + 10, true);
        const albumId = dv.getUint16(o + 12, true);
        const placeId = dv.getUint16(o + 14, true);
        const camId = dv.getUint16(o + 16, true);
        // schema v2：thumbId 由 u16 扩成 u32（5 万+照片 id 会超 65535），
        // 记录仍 40 字节；thumbId 之后各字段偏移整体后移 2 字节。
        const thumbId = dv.getUint32(o + 18, true);
        const size = dv.getUint32(o + 22, true);
        const lat = dv.getFloat32(o + 26, true);
        const lon = dv.getFloat32(o + 30, true);
        const flags = dv.getUint8(o + 34);
        const date = ts ? new Date(ts * 1000) : null;
        const day = date ? date.toISOString().slice(0, 10) : '未知日期';
        const geo = state.strings.geoPlaces?.[placeId] || null;
        const placeText = state.strings.places[placeId] || '';
        items.push({
          k, id, ts, w, h, albumId, placeId, camId, thumbId, size, lat, lon, flags, day,
          name: state.strings.names[id] || '',
          src: state.strings.paths[id] || '',
          thumb: state.strings.thumbs[thumbId] || state.strings.thumbs[id] || '',
          place: geo?.zh || placeText,
          placeGeo: geo,
          searchPlace: [geo?.zh, geo?.en, geo?.zh_full, geo?.en_full, placeText].filter(Boolean).join(' '),
          camera: state.strings.cameras[camId] || '',
          album: state.strings.albums[albumId] || '',
          isVideo: !!(flags & FLAG.VIDEO),
          isLive: !!(flags & FLAG.LIVE),
          liveVideo: state.strings.liveVideos?.[id] || '',
          duration: state.strings.durations?.[id] || 0,
          hasGps: !!(flags & FLAG.GPS),
          fav: !!(flags & FLAG.FAV),
        });
      }
      state.items = items;
      // id → item 映射：layout.bin 按时间倒序存，数组下标 ≠ 真实 id。
      // 凡是用 id 取记录（选中项、封面、大小统计）都必须走它，不能用 state.items[id]。
      state.byId = new Map(items.map((it) => [it.id, it]));
      // 回收站虚拟条目的 id 是 rel，不在这次 layout 里；重建 byId 时保留它们，
      // 否则在回收站视图里 reloadIndex() 会让缩略图 URL 瞬间变空（黑图）。
      if (state.trashItems?.length) {
        for (const it of state.trashItems) state.byId.set(it.id, it);
      }
      // rel -> id：标签清单存的是稳定相对路径，重建相册后 id 会漂移但 rel 不变。
      relToId = new Map(items.map((it) => [it.src, it.id]));
      // 视频墙从主索引现场过滤（真视频且排除动态图），不再单存 videos.json
      state.videos = items.filter((it) => it.isVideo && !it.isLive);
      await loadFavorites();
      syncAlbumStats();

      // 服务端已有有效 Cookie 时恢复管理模式（刷新页面不丢失）
      try {
        const ses = await fetch('/api/admin/session', {method: 'POST', credentials: 'same-origin'})
          .then((r) => r.json());
        state.admin = !!(ses.ok && ses.authed);
        state.adminEnabled = !!ses.enabled;
      } catch (_) {}
      await loadPrivate();
      syncAlbumStats();
      await loadToolCapabilities();  // 先拿工具能力，便于恢复正在运行的任务进度环
      $('#loading').classList.add('hidden');
      syncAdminUI();
      restoreHud();
      const hashAlbum = albumFromHash();
      const hashDir = dirFromHash();
      if (hashAlbum) {
        state.view = 'albums';
        state.albumFilter = hashAlbum.id;
        setActiveTab('albums');
      } else if (hashDir !== null) {
        state.view = 'dirs';
        state.dirPath = hashDir;
        setActiveTab('dirs');
      }
      render();
    } catch (e) {
      $('#loading').innerHTML = `<div style="color:#ff8a8a">${t("Load failed: ") + e.message}</div>`;
      console.error(e);
    }
  }

  // ---------- 管理模式 ----------
  async function api(path, body) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    try { return await res.json(); } catch (_) { return { ok: false, error: 'HTTP ' + res.status }; }
  }

  function refreshDeleted() {
    return fetch(`/data/delete.json?t=${Date.now()}`).then((r) => r.json()).then((del) => {
      // 只兜底仍在回收站里的条目；purged 墓碑仅作审计，不做隐藏
      state.deleted = new Set((del.items || [])
        .map((x) => (typeof x === 'string' ? x.replace(/\\/g, '/') : (typeof x?.rel === 'string' ? x.rel.replace(/\\/g, '/') : '')))
        .filter(Boolean));
    }).catch(() => {});
  }

  // 隐藏 rel 清单：非管理模式也必须加载，才能在所有视图里把隐藏照片挡住；
  // 只有管理模式能进入 hidden 入口与修改清单（/api/admin/private 需密码）。
  async function loadPrivate() {
    try {
      const r = await fetch('/api/private?t=' + Date.now(), { cache: 'no-store' });
      const d = r.ok ? await r.json() : { ok: false };
      state.private = new Set((d.ok && Array.isArray(d.rels) ? d.rels : [])
        .filter((s) => typeof s === 'string' && s)
        .map((s) => canonicalRel(s.replace(/\\/g, '/'))));
    } catch (_) { state.private = new Set(); }
  }

  function syncSelBar() {
    const n = state.selected.size;
    const trash = state.view === 'trash';
    $('#selCount').textContent = t("Selected {0}", n);
    let bytes = 0;
    if (n) for (const id of state.selected) bytes += state.byId?.get(id)?.size || 0;
    $('#selSize').textContent = bytes ? '· ' + fmtSize(bytes) : '';
    const privateView = state.view === 'private';
    $('#selAlbum').classList.toggle('hidden', trash);
    $('#selPrivate').classList.toggle('hidden', trash || privateView);
    $('#selUnprivate').classList.toggle('hidden', !privateView);
    $('#selRecycle').classList.toggle('hidden', trash);
    $('#selDownload').classList.toggle('hidden', trash); // 打包下载按数字 id 查主索引，回收站不支持
    $('#selPurge').classList.toggle('hidden', !trash);
    $('#selRestore').classList.toggle('hidden', !trash);
    // 设为封面：管理模式在相册内、恰好选中一张时可用。
    const inAlbum = state.view === 'albums' && !!currentAlbum()?.name;
    $('#selCover').classList.toggle('hidden', !(state.admin && inAlbum && n === 1));
    // 顶栏最右侧三点菜单：相册内收「全选 / 删除相册」，目录内收「全选 / 删除此目录」，
    // 回收站内收「清空垃圾桶」；与相册共用同一组三点菜单，不在页面里裸露醒目按钮。
    const inTrash = state.view === 'trash';
    const inDir = state.view === 'dirs' && !!state.dirPath;
    const showMore = state.admin && (inAlbum || inDir || inTrash);
    $('#albumMoreWrap').classList.toggle('hidden', !showMore);
    $('#uploadBtn').classList.toggle('hidden', !(state.uploadEnabled && (inAlbum || inDir)));
    $('#albumBackBtn').classList.toggle('hidden', !inAlbum);
    $('#albumSelectAllBtn').classList.toggle('hidden', !inAlbum);
    $('#albumMoreSep').classList.toggle('hidden', !inAlbum);
    $('#delAlbumBtn').classList.toggle('hidden', !inAlbum);
    $('#dirSelectAllBtn').classList.toggle('hidden', !inDir);
    $('#delDirBtn').classList.toggle('hidden', !inDir);
    if (inDir) $('#dirSelectAllBtn').disabled = !dirItems().length;
    $('#emptyTrashBtn').classList.toggle('hidden', !inTrash);
    if (inTrash) {
      const n = (state.trashItems?.length || 0) + (state.trashDirs?.length || 0);
      $('#emptyTrashBtn').disabled = !n;
    }
    if (!showMore) closeAlbumMore();
    const selOn = !(!state.admin || !n);
    selBar.classList.toggle('hidden', !selOn);
    document.body.classList.toggle('sel-on', selOn);
    if (selOn) document.body.style.setProperty('--sel-bar-h', selBar.getBoundingClientRect().height + 'px');
  }

  // 三点菜单「全选」：相册内选当前相册、目录内选当前目录直属照片，再点一次取消。
  function selectAllCurrent() {
    if (!state.admin) return;
    let ids;
    if (state.view === 'albums' && currentAlbum()?.name) ids = filtered().map((it) => it.id);
    else if (state.view === 'dirs' && state.dirPath) ids = dirItems().map((it) => it.id);
    else return;
    if (!ids.length) return;
    if (ids.every((id) => state.selected.has(id))) state.selected.clear();
    else for (const id of ids) state.selected.add(id);
    state.lastAnchor = null;
    syncSelBar();
    refreshTileSelection();
  }

  function toggleSelect(id, ev) {
    if (!state.admin) return;
    if (ev && ev.shiftKey && state.lastAnchor != null) {
      const list = filtered().map((it) => it.id);
      const a = list.indexOf(state.lastAnchor);
      const b = list.indexOf(id);
      if (a >= 0 && b >= 0) {
        const [lo, hi] = a < b ? [a, b] : [b, a];
        for (let i = lo; i <= hi; i++) state.selected.add(list[i]);
      }
    } else if (state.selected.has(id)) {
      state.selected.delete(id);
    } else {
      state.selected.add(id);
    }
    state.lastAnchor = id;
    syncSelBar();
    refreshTileSelection();  // 只更新已绘制图块，不重建整个照片墙
  }

  function clearSelection() {
    state.selected.clear();
    state.lastAnchor = null;
    syncSelBar();
    stage.querySelectorAll('.tile.selected').forEach((el) => el.classList.remove('selected'));
    syncGroupBoxes();
  }

  // 锁头状态：管理模式下开锁，退出后合上；必须跟着 state.admin 实时同步
  function syncAdminButton() {
    const btn = $('#adminBtn');
    document.body.classList.toggle('admin-mode', state.admin);
    const use = btn.querySelector('use');
    const label = btn.querySelector('.admin-label');
    if (use) use.setAttribute('href', state.admin ? '#i-lock-open' : '#i-lock');
    if (label) label.textContent = t("Admin");
    btn.title = state.admin ? t("Exit Admin Mode") : t("Admin Mode - password required");
    btn.setAttribute('aria-pressed', state.admin ? 'true' : 'false');
    // 管理专属入口（隐藏照片、回收站、工具分组及两个工具）：未登录完全隐藏，登录后显示
    document.querySelectorAll('.admin-only').forEach((el) => el.classList.toggle('hidden', !state.admin));
  }

  // 回收站入口未登录隐藏（见 .admin-only）；登录态下保持可点。
  function syncTrashTab() {
    const tab = $('#trashTab');
    tab.classList.toggle('disabled', !state.admin);
    tab.setAttribute('aria-disabled', state.admin ? 'false' : 'true');
    tab.title = state.admin ? t("Trash")
      : (state.adminEnabled ? t("Admin password required") : t("Set an admin password first"));
  }

  // 隐藏照片入口同样在未登录时隐藏；管理权限是必选项。
  function syncPrivateTab() {
    const tab = $('#privateTab');
    tab.classList.toggle('disabled', !state.admin);
    tab.setAttribute('aria-disabled', state.admin ? 'false' : 'true');
    tab.title = state.admin ? t("Private")
      : (state.adminEnabled ? t("Admin password required") : t("Set an admin password first"));
  }

  function syncAdminUI() {
    syncAdminButton();
    syncTrashTab();
    syncPrivateTab();
    syncLbTrash();
    if (!state.admin) {
      clearSelection();
      selBar.classList.add('hidden');
      document.body.classList.remove('sel-on');
      if (['trash', 'private', 'import', 'compress'].includes(state.view)) switchView('timeline');
      else syncAlbumStats();
    } else {
      selBar.classList.remove('hidden');
      syncAlbumStats();
      syncSelBar();
    }
  }

  // ---------- 相册 / 目录导航：顶栏返回按钮 + 浏览器后退（Alt+← / 鼠标侧键） ----------
  // 进入相册或下一级目录时压一条 history，浏览器后退回到相册列表 / 上一级目录，不跳出站点。
  function setActiveTab(view) {
    document.querySelectorAll('.tab').forEach((el) => el.classList.toggle('active', el.dataset.view === view));
  }

  function albumFromHash() {
    const m = /^#album=(.+)$/.exec(location.hash || '');
    if (!m) return null;
    let name;
    try { name = decodeURIComponent(m[1]); } catch (_) { return null; }
    return (state.albums || []).find((a) => a.id && a.name === name) || null;
  }

  function dirFromHash() {
    const m = /^#dir=(.*)$/.exec(location.hash || '');
    if (!m) return null;
    try { return decodeURIComponent(m[1]); } catch (_) { return null; }
  }

  function syncViewHash() {
    const inAlbum = state.view === 'albums' && !!state.albumFilter;
    const inDir = state.view === 'dirs' && !!state.dirPath;
    const hash = location.hash || '';
    if (!inAlbum && !inDir && (hash.startsWith('#album=') || hash.startsWith('#dir='))) {
      try { history.replaceState(null, '', location.pathname + location.search); } catch (_) {}
    }
  }

  function enterAlbum(a) {
    if (!a || !a.id) return;
    state.albumFilter = a.id;
    try {
      history.pushState({teAlbum: a.id}, '', '#album=' + encodeURIComponent(a.name));
    } catch (_) {}
    clearSelection();
    render();
  }

  // 顶栏「返回相册」常驻：相册内退回相册列表，其他视图也一键切回相册列表。
  function backToAlbums() {
    if (state.view === 'albums' && state.albumFilter) {
      // 只有我们自己压过历史才用 history.back()，浏览器后退也回到相册列表；
      // 直达 #album= 链接则用本地退出，避免 history.back() 跳出站点。
      if (history.state && history.state.teAlbum === state.albumFilter) {
        history.back();
        return;
      }
      state.albumFilter = 0;
    } else {
      state.view = 'albums';
      state.albumFilter = 0;
      setActiveTab('albums');
    }
    clearSelection();
    render();
  }

  window.addEventListener('popstate', () => {
    const a = albumFromHash();
    if (a) {
      state.view = 'albums';
      state.albumFilter = a.id;
      setActiveTab('albums');
      clearSelection();
      render();
      return;
    }
    const hash = location.hash || '';
    if (hash.startsWith('#dir=')) {
      let p = '';
      try { p = decodeURIComponent(hash.slice(5)); } catch (_) {}
      state.view = 'dirs';
      state.dirPath = p;
      setActiveTab('dirs');
      clearSelection();
      render();
      return;
    }
    if (state.view === 'dirs' && state.dirPath) {
      state.dirPath = '';
      clearSelection();
      render();
      return;
    }
    if (state.view === 'albums' && state.albumFilter) {
      state.albumFilter = 0;
      clearSelection();
      render();
    }
  });

  function switchView(view) {
    // 收藏夹用进入时的快照：本次停留期间取消收藏不重排，下次进入才按最新收藏刷新。
    if (view === 'favorites') state.favSnapshot = new Set(state.favSet);
    else if (state.view === 'favorites') state.favSnapshot = null;
    if (view === 'regions') { state.regionFilter = null; state.regions = null; }
    if (view === 'private') { state.query = ''; $('#search').value = ''; }
    if (state.mapCellIds) state.mapCellIds = null;
    state.view = view;
    syncAlbumStats();
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.view === view));
    clearSelection();
    render();
  }

  function showAdminModal() {
    if (state.admin) {
      // 已登录则直接退出
      doLogout();
      return;
    }
    $('#adminModal').classList.remove('hidden');
    $('#adminPwd').value = '';
    $('#adminMsg').textContent = '';
    $('#adminModalDesc').textContent = state.adminEnabled
      ? t("Enter the admin password to manage private photos, select photos, download in bulk, or move them to trash.")
      : t("Server has no admin password set. Run python initalbum.py in a Windows terminal first.");
    $('#adminPwd').focus();
  }

  async function doLogin() {
    const pwd = $('#adminPwd').value;
    if (!pwd) { $('#adminMsg').textContent = t("Please enter password"); return; }
    $('#adminSubmit').disabled = true;
    try {
      const res = await fetch('/api/admin/login', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({password: pwd}), credentials: 'same-origin',
      });
      const obj = await res.json();
      if (!obj.ok) { $('#adminMsg').textContent = obj.error || t("Login failed"); return; }
      state.admin = true;
      $('#adminModal').classList.add('hidden');
      syncAdminButton();
      syncTrashTab();
      syncPrivateTab();
      await loadPrivate();
      state.dirTree = null; state.diskDirsLoaded = false;
      state.regions = null;
      syncAlbumStats();
      selBar.classList.remove('hidden');
      syncLbTrash();
      if (importTool.pending) {
        importTool.pending = false;
        const pendingTask = importTool.pendingTask;
        const pendingView = importTool.pendingView || 'import';
        importTool.pendingTask = null;
        importTool.pendingView = null;
        switchView(pendingView);
        if (pendingTask === 'classify') { $('#impTask').value = 'classify'; applyImportTask(true); }
      } else { renderImportNotice(); render(); }
    } catch (e) {
      $('#adminMsg').textContent = t("Request failed: ") + e;
    } finally {
      $('#adminSubmit').disabled = false;
    }
  }

  async function doLogout() {
    try {
      await fetch('/api/admin/logout', {method: 'POST', credentials: 'same-origin'});
    } catch (_) {}
    state.admin = false;
    state.dirTree = null; state.diskDirsLoaded = false;
    state.regions = null;
    syncAdminButton();
    syncTrashTab();
    syncPrivateTab();
    clearSelection();
    selBar.classList.add('hidden');
    syncLbTrash();
    if (['trash', 'private', 'import', 'compress'].includes(state.view)) switchView('timeline');
    else { syncAlbumStats(); render(); }
    renderImportNotice();
  }

  function refreshTileSelection() {
    document.querySelectorAll('.tile').forEach((el) => {
      const raw = el.dataset.id;
      // 回收站虚拟 item 的 id 是 rel 字符串，正常照片是数字 id；按原类型还原再比对。
      const id = /^-?\d+$/.test(raw) ? Number(raw) : raw;
      el.classList.toggle('selected', state.selected.has(id));
    });
    syncGroupBoxes();
  }

  // 同步所有分组圆圈的三态：全选(实心勾) / 部分选中(实心勾但弱化) / 未选(空心)。
  // 按每组的 id 列表判断；拖拽渲染的 DOM 只在视口附近，这里按数据算、不依赖已绘制图块。
  function syncGroupBoxes() {
    if (!state.wall || !state.wall.space) return;
    const secs = state.wall.space.children;
    state.wall.groups.forEach((g, gi) => {
      const box = secs[gi]?.querySelector('.grp-sel');
      if (!box) return;
      const ids = g.rows.flat().map((t) => t.it.id);
      const n = ids.reduce((acc, id) => acc + (state.selected.has(id) ? 1 : 0), 0);
      box.classList.toggle('on', n > 0 && n === ids.length);
      box.classList.toggle('partial', n > 0 && n < ids.length);
    });
  }

  // 点分组圆圈：全选该天所有照片；若已全选则全部取消。
  function toggleGroup(gi) {
    if (!state.admin) return;
    const g = state.wall?.groups?.[gi];
    if (!g) return;
    const ids = g.rows.flat().map((t) => t.it.id);
    const allOn = ids.length > 0 && ids.every((id) => state.selected.has(id));
    for (const id of ids) {
      if (allOn) state.selected.delete(id);
      else state.selected.add(id);
    }
    state.lastAnchor = null;
    syncSelBar();
    refreshTileSelection();
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body), credentials: 'same-origin',
    });
    const ct = res.headers.get('content-type') || '';
    // 后端还是旧进程时，新接口会返回 HTML 404 页；别把 "<!DOCTYPE" 当 JSON 解析报错。
    if (!ct.includes('application/json')) {
      throw new Error(t('Backend is outdated. Please restart serve.py and refresh.'));
    }
    return await res.json();
  }

  // 新建相册：Google Photos 风格弹窗。空手创建 = 空目录；从选择条进入 = 建目录并把选中照片移入。
  function openAlbumModal(rels = null) {
    const modal = $('#albumModal');
    const input = $('#albumName');
    const msg = $('#albumMsg');
    const desc = $('#albumDesc');
    const submitBtn = $('#albumSubmit');
    const moving = Array.isArray(rels) && rels.length > 0;
    input.value = '';
    msg.textContent = '';
    submitBtn.disabled = false;
    desc.textContent = moving
      ? t('Move {0} selected photos into a new folder inside albums/.', rels.length)
      : t('Creates an empty folder inside albums/. You can move photos into it later from other views.');
    submitBtn.textContent = moving ? t('Create & move') : t('Create');
    modal.classList.remove('hidden');
    setTimeout(() => input.focus(), 0);
    const backdrop = modal.querySelector('.modal-backdrop');
    const cancel = $('#albumCancel');
    const close = () => {
      modal.classList.add('hidden');
      cancel.removeEventListener('click', close);
      submitBtn.removeEventListener('click', onSubmit);
      backdrop.removeEventListener('click', close);
      input.removeEventListener('keydown', onKey);
      document.removeEventListener('keydown', onEsc);
    };
    const onSubmit = async () => {
      const name = input.value.trim();
      if (!name) { msg.textContent = t('Please enter an album name'); input.focus(); return; }
      submitBtn.disabled = true;
      msg.textContent = '';
      try {
        const obj = await apiPost('/api/admin/album-create', moving ? {name, rels} : {name});
        if (!obj.ok) { msg.textContent = obj.error || t('Operation failed'); return; }
        close();
        await reloadIndex();
        state.dirTree = null; state.diskDirsLoaded = false; state.regions = null; state.favSnapshot = null;
        clearSelection();
        const movedCount = (obj.moved || []).length;
        if (moving && movedCount) {
          const created = state.albums.find((a) => a.name === name);
          if (created) {
            state.view = 'albums';
            document.querySelectorAll('.tab').forEach((el) => el.classList.toggle('active', el.dataset.view === 'albums'));
            enterAlbum(created);
          } else render();
          toast(t('Album "{0}" created with {1} photos', name, movedCount));
        } else {
          render();
          toast(t('Album "{0}" created', name));
        }
      } catch (e) { msg.textContent = t('Request failed: ') + e; }
      finally { submitBtn.disabled = false; }
    };
    const onKey = (e) => { if (e.key === 'Enter') onSubmit(); };
    const onEsc = (e) => { if (e.key === 'Escape') close(); };
    cancel.addEventListener('click', close);
    submitBtn.addEventListener('click', onSubmit);
    backdrop.addEventListener('click', close);
    input.addEventListener('keydown', onKey);
    document.addEventListener('keydown', onEsc);
  }

  // 目录页首格「+ 创建目录」：在当前目录下新建子目录（含空目录，立即出现在目录卡片里）。
  function openDirCreateModal() {
    const modal = $('#dirCreateModal');
    const input = $('#dirCreateName');
    const msg = $('#dirCreateMsg');
    const desc = $('#dirCreateDesc');
    const submitBtn = $('#dirCreateSubmit');
    const parent = state.dirPath || '';
    input.value = '';
    msg.textContent = '';
    submitBtn.disabled = false;
    desc.textContent = parent
      ? t('Create a subfolder inside "{0}". Empty folders are visible immediately.', parent)
      : t('Create a folder at the photo root. Empty folders are visible immediately.');
    modal.classList.remove('hidden');
    setTimeout(() => input.focus(), 0);
    const backdrop = modal.querySelector('.modal-backdrop');
    const cancel = $('#dirCreateCancel');
    const close = () => {
      modal.classList.add('hidden');
      cancel.removeEventListener('click', close);
      submitBtn.removeEventListener('click', onSubmit);
      backdrop.removeEventListener('click', close);
      input.removeEventListener('keydown', onKey);
      document.removeEventListener('keydown', onEsc);
    };
    const onSubmit = async () => {
      const name = input.value.trim();
      if (!name) { msg.textContent = t('Please enter a folder name'); input.focus(); return; }
      submitBtn.disabled = true;
      msg.textContent = '';
      try {
        const obj = await apiPost('/api/admin/dir-create', {parent, name});
        if (!obj.ok) { msg.textContent = obj.error || t('Operation failed'); return; }
        close();
        state.diskDirsLoaded = false;
        await loadDiskDirs();
        openDir(obj.rel);
        toast(t('Folder "{0}" created', name));
      } catch (e) { msg.textContent = t('Request failed: ') + e; }
      finally { submitBtn.disabled = false; }
    };
    const onKey = (e) => { if (e.key === 'Enter') onSubmit(); };
    const onEsc = (e) => { if (e.key === 'Escape') close(); };
    cancel.addEventListener('click', close);
    submitBtn.addEventListener('click', onSubmit);
    backdrop.addEventListener('click', close);
    input.addEventListener('keydown', onKey);
    document.addEventListener('keydown', onEsc);
  }

  // 把选中照片移入已存在的相册；与新建相册共用服务端搬文件逻辑。
  async function moveRelsToAlbum(name, rels) {
    try {
      const obj = await apiPost('/api/admin/album-move', {album: name, rels});
      if (!obj.ok) { toast(obj.error || t('Operation failed'), 'error'); return false; }
      await refreshDiskAlbums();
      syncAlbumStats();
      state.dirTree = null; state.diskDirsLoaded = false; state.regions = null; state.favSnapshot = null;
      clearSelection();
      render();
      toast(t('Moved {0} photos to "{1}"', (obj.moved || []).length, name));
      return true;
    } catch (e) { toast(t('Request failed: ') + e, 'error'); return false; }
  }

  // 选择条「添加到相册」：列出已有相册卡片（可搜索），首格可直达新建相册。
  function openAlbumPickModal(rels) {
    const modal = $('#albumPickModal');
    const grid = $('#albumPickGrid');
    const search = $('#albumPickSearch');
    const cancel = $('#albumPickCancel');
    const backdrop = modal.querySelector('.modal-backdrop');
    $('#albumPickDesc').textContent = t('Move {0} selected photos to an album', rels.length);
    search.value = '';
    let busy = false;
    let filteredAlbums = [];
    const close = () => {
      modal.classList.add('hidden');
      cancel.removeEventListener('click', close);
      backdrop.removeEventListener('click', close);
      search.removeEventListener('input', renderGrid);
      search.removeEventListener('keydown', onKey);
      document.removeEventListener('keydown', onEsc);
    };
    const pick = async (name) => {
      if (busy) return;
      busy = true;
      const ok = await moveRelsToAlbum(name, rels);
      busy = false;
      if (ok) close();
    };
    const renderGrid = () => {
      const q = search.value.trim().toLowerCase();
      filteredAlbums = (state.albums || []).slice(1)
        .filter((a) => a.name && (!q || a.name.toLowerCase().includes(q)))
        .sort(cmpAlbumNewest);
      grid.innerHTML = '';
      const create = document.createElement('button');
      create.type = 'button';
      create.className = 'album-pick-create';
      create.innerHTML = `<svg><use href="#i-plus"/></svg><span>${t('Create album')}</span>`;
      create.addEventListener('click', () => { close(); openAlbumModal(rels); });
      grid.appendChild(create);
      for (const a of filteredAlbums) {
        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'album-pick-item';
        const cover = coverURL(a.name, a.coverId);
        const coverHtml = cover
          ? `<img class="cover" loading="lazy" src="${cover}" alt="">`
          : `<div class="cover empty-cover"><svg><use href="#i-image"/></svg></div>`;
        item.innerHTML = coverHtml +
          `<span class="pick-info"><span class="pick-name">${escapeHtml(a.name)}</span>` +
          `<span class="pick-count">${t('{0} photos', a.count)}</span></span>`;
        item.addEventListener('click', () => pick(a.name));
        grid.appendChild(item);
      }
      if (!filteredAlbums.length) {
        const empty = document.createElement('div');
        empty.className = 'album-pick-empty';
        empty.textContent = t('No matching albums');
        grid.appendChild(empty);
      }
    };
    const onKey = (e) => {
      if (e.key === 'Enter' && filteredAlbums.length === 1) pick(filteredAlbums[0].name);
    };
    const onEsc = (e) => { if (e.key === 'Escape') close(); };
    cancel.addEventListener('click', close);
    backdrop.addEventListener('click', close);
    search.addEventListener('input', renderGrid);
    search.addEventListener('keydown', onKey);
    document.addEventListener('keydown', onEsc);
    modal.classList.remove('hidden');
    renderGrid();
    setTimeout(() => search.focus(), 0);
  }

  async function doSetCover() {
    if (!state.admin || state.view !== 'albums' || !currentAlbum()?.name) return;
    const ids = [...state.selected];
    if (ids.length !== 1) return;
    const it = state.byId?.get(ids[0]);
    const album = currentAlbum();
    if (!it || !album) return;
    try {
      const obj = await apiPost('/api/admin/cover', {album: album.name, rel: it.src});
      if (!obj.ok) { toast(obj.error || t("Setup failed"), 'error'); return; }
      state.covers[album.name] = it.src;
      clearSelection();
      toast(t("Cover of {0} set to the selected photo. It will be fixed after the next generation.", album.name));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }

  // 顶栏三点菜单：删除相册入口收在菜单里，不裸露在顶栏。
  function closeAlbumMore() {
    $('#albumMoreMenu').classList.add('hidden');
    $('#albumMoreBtn').setAttribute('aria-expanded', 'false');
  }

  function toggleAlbumMore() {
    const menu = $('#albumMoreMenu');
    const open = menu.classList.contains('hidden');
    menu.classList.toggle('hidden', !open);
    $('#albumMoreBtn').setAttribute('aria-expanded', String(open));
  }

  // 删除整个相册：把 albums/<name>/ 及缩略图一起移入回收站，回收站显示一张相册卡片。
  async function doDeleteAlbum() {
    const album = currentAlbum();
    if (!state.admin || state.view !== 'albums' || !album?.name) return;
    if (!await askConfirm({
      title: t('Delete album "{0}"?', album.name),
      message: t('The album folder and its photos will be moved to Trash. You can restore it later.'),
      okText: t('Delete album'),
      icon: '#i-trash', danger: true,
    })) return;
    try {
      const obj = await apiPost('/api/admin/album-delete', {album: album.name});
      if (!obj.ok) { toast(obj.error || t('Operation failed'), 'error'); return; }
      state.albumFilter = 0;
      state.dirTree = null; state.diskDirsLoaded = false; state.regions = null; state.favSnapshot = null;
      clearSelection();
      await reloadIndex();
      await loadTrash();
      syncAlbumStats();
      render();
      toast(t('Album "{0}" moved to Trash', album.name));
    } catch (e) { toast(t('Request failed: ') + e, 'error'); }
  }

  // 删除整个目录（相册或普通目录底层统一）：整体移入回收站，回收站显示一张目录卡片。
  async function doDeleteDir() {
    const rel = state.dirPath;
    if (!state.admin || state.view !== 'dirs' || !rel) return;
    const name = rel.split('/').pop();
    if (!await askConfirm({
      title: t('Delete folder "{0}"?', name),
      message: t('The folder and everything inside it will be moved to Trash. You can restore it later.'),
      okText: t('Delete folder'),
      icon: '#i-trash', danger: true,
    })) return;
    try {
      const obj = await apiPost('/api/admin/dir-delete', {rel});
      if (!obj.ok) { toast(obj.error || t('Operation failed'), 'error'); return; }
      const parent = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '';
      state.dirPath = parent;
      // 同步 URL hash，否则 reloadIndex()→load() 会从 #dir= 读回已删目录导致「目录不存在」
      try {
        history.replaceState(null, '', parent
          ? '#dir=' + encodeURIComponent(parent) : location.pathname + location.search);
      } catch (_) {}
      state.dirTree = null; state.diskDirsLoaded = false; state.regions = null; state.favSnapshot = null;
      clearSelection();
      await reloadIndex();
      await loadTrash();
      render();
      toast(t('Folder "{0}" moved to Trash', name));
    } catch (e) { toast(t('Request failed: ') + e, 'error'); }
  }

  async function doRestoreTrashDir(d) {
    try {
      const obj = await apiPost('/api/admin/album-restore', {rel: d.rel});
      if (!obj.ok) { toast(obj.error || t('Operation failed'), 'error'); return; }
      await reloadIndex();
      await loadTrash();
      syncAlbumStats();
      state.dirTree = null; state.diskDirsLoaded = false; state.regions = null; state.favSnapshot = null;
      render();
      toast(t('Album "{0}" restored', d.name));
    } catch (e) { toast(t('Request failed: ') + e, 'error'); }
  }

  async function doPurgeTrashDir(d) {
    if (!await askConfirm({
      title: t('Permanently delete album "{0}"?', d.name),
      message: t('The album folder and its thumbnails will be permanently removed from Trash. This cannot be undone.'),
      okText: t('Delete permanently'),
      icon: '#i-forever', danger: true,
    })) return;
    try {
      const obj = await apiPost('/api/admin/album-purge', {rel: d.rel});
      if (!obj.ok) { toast(obj.error || t('Operation failed'), 'error'); return; }
      await reloadIndex();
      await loadTrash();
      render();
      toast(t('Album "{0}" permanently deleted', d.name));
    } catch (e) { toast(t('Request failed: ') + e, 'error'); }
  }

  async function doEmptyTrash() {
    if (!state.admin || state.view !== 'trash') return;
    const photos = state.trashItems?.length || 0;
    const albums = state.trashDirs?.length || 0;
    if (!photos && !albums) { toast(t('Trash is empty')); return; }
    if (!await askConfirm({
      title: t('Empty trash?'),
      message: t('Permanently delete {0} photos and {1} albums from Trash. This cannot be undone.', photos, albums),
      okText: t('Empty trash'),
      icon: '#i-forever', danger: true,
    })) return;
    try {
      let obj;
      const res = await fetch('/api/admin/trash-empty', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: '{}', credentials: 'same-origin',
      });
      if ((res.headers.get('content-type') || '').includes('application/json')) {
        obj = await res.json();
      } else {
        // 旧后端还没有 /api/admin/trash-empty：分批走已有接口完成清空，无需先重启服务。
        const rels = (state.trashItems || []).map((it) => it.rel || it.id).filter(Boolean);
        let nPhotos = 0, nAlbums = 0;
        for (let i = 0; i < rels.length; i += 500) {
          const r = await apiPost('/api/admin/purge', {rels: rels.slice(i, i + 500), ids: []});
          if (!r.ok) { toast(r.error || t('Operation failed'), 'error'); return; }
          nPhotos += (r.purged || []).length;
        }
        for (const d of (state.trashDirs || [])) {
          const r = await apiPost('/api/admin/album-purge', {rel: d.rel});
          if (!r.ok) { toast(r.error || t('Operation failed'), 'error'); return; }
          nAlbums += 1;
        }
        obj = {ok: true, purged_photos: nPhotos, purged_albums: nAlbums};
      }
      if (!obj.ok) { toast(obj.error || t('Operation failed'), 'error'); return; }
      clearSelection();
      await loadTrash();
      await reloadIndex();
      syncAlbumStats();
      state.dirTree = null; state.diskDirsLoaded = false; state.regions = null; state.favSnapshot = null;
      render();
      toast(t('Trash emptied: {0} photos, {1} albums', obj.purged_photos, obj.purged_albums));
    } catch (e) { toast(t('Request failed: ') + e, 'error'); }
  }

  function renderTrashDirs() {
    const dirs = state.trashDirs || [];
    $('#trashDirPanel').classList.toggle('hidden', !dirs.length);
    $('#trashDirTotal').textContent = t('{0} albums', dirs.length);
    const grid = $('#trashDirGrid');
    grid.innerHTML = '';
    for (const d of dirs) {
      const card = document.createElement('div');
      card.className = 'album-card trash-dir-card';
      card.innerHTML = (d.thumb
        ? `<img class="cover" loading="lazy" src="${d.thumb}" alt="">`
        : `<div class="cover empty-cover"><svg><use href="#i-albums"/></svg></div>`)
        + `<div class="info"><h3>${escapeHtml(d.name)}</h3>`
        + `<span>${t('{0} photos', d.count || 0)} · ${escapeHtml(d.day || '')}</span>`
        + `<div class="trash-dir-actions">`
        + `<button type="button" class="td-restore">${t('Restore')}</button>`
        + `<button type="button" class="td-purge">${t('Delete permanently')}</button>`
        + `</div></div>`;
      card.querySelector('.td-restore').addEventListener('click', () => doRestoreTrashDir(d));
      card.querySelector('.td-purge').addEventListener('click', () => doPurgeTrashDir(d));
      grid.appendChild(card);
    }
  }

  // 底部轻提示：替代原生 alert，成功/失败共用，可手动关闭，自动消失。
  function toast(message, kind = 'success') {
    const host = $('#toastHost');
    const el = document.createElement('div');
    el.className = 'toast' + (kind === 'error' ? ' error' : '');
    el.innerHTML = '<span class="toast-ico"><svg><use href="#' + (kind === 'error' ? 'i-info' : 'i-check') + '"/></svg></span>'
      + '<span class="toast-msg"></span>'
      + '<button type="button" class="toast-close" aria-label="' + t('Close') + '"><svg><use href="#i-close"/></svg></button>';
    el.querySelector('.toast-msg').textContent = message;
    host.appendChild(el);
    let timer = setTimeout(dismiss, kind === 'error' ? 6000 : 3500);
    function dismiss() {
      clearTimeout(timer);
      el.classList.add('out');
      setTimeout(() => el.remove(), 200);
    }
    el.querySelector('.toast-close').addEventListener('click', dismiss);
    return el;
  }

  // 统一的确认弹框：替代原生 confirm，删除/恢复共用，主题与双语跟着站点走。
  function askConfirm({title, message = '', okText, icon = '#i-trash', danger = true}) {
    const modal = $('#confirmModal');
    $('#confirmTitle').textContent = title;
    $('#confirmMsg').textContent = message;
    const ok = $('#confirmOk');
    ok.textContent = okText || t('Confirm');
    ok.classList.toggle('danger', danger);
    ok.classList.toggle('primary', !danger);
    $('#confirmIconUse').setAttribute('href', icon);
    $('#confirmIcon').classList.toggle('danger', danger);
    modal.classList.remove('hidden');
    return new Promise((resolve) => {
      const backdrop = modal.querySelector('.modal-backdrop');
      const cancel = $('#confirmCancel');
      const close = (val) => {
        modal.classList.add('hidden');
        cancel.removeEventListener('click', onCancel);
        ok.removeEventListener('click', onOk);
        backdrop.removeEventListener('click', onCancel);
        document.removeEventListener('keydown', onKey);
        resolve(val);
      };
      const onCancel = () => close(false);
      const onOk = () => close(true);
      const onKey = (e) => { if (e.key === 'Escape') close(false); };
      cancel.addEventListener('click', onCancel);
      ok.addEventListener('click', onOk);
      backdrop.addEventListener('click', onCancel);
      document.addEventListener('keydown', onKey);
      ok.focus();
    });
  }

  async function doRecycle() {
    const ids = [...state.selected].filter((id) => !isHiddenRel(state.byId?.get(id)?.src));
    if (!ids.length) return;
    if (!await askConfirm({
      title: t("Move {0} photos to trash?", ids.length),
      message: t("Originals and thumbnails move together into .albumdata/recyclebin under the album folder; metadata is kept."),
      okText: t("Move to trash"),
    })) return;
    try {
      // rel 是稳定主键：删除按 rel 传，重建相册后也不会错位。
      const rels = ids.map((id) => state.byId?.get(id)?.src).filter(Boolean);
      const obj = await apiPost('/api/admin/recycle', {rels, ids});
      if (!obj.ok) { toast(obj.error || t("Operation failed"), 'error'); return; }
      clearSelection();
      await reloadIndex();
      toast(t("Moved {0} photos to trash{1}.", obj.moved.length, obj.missing.length ? `, ${obj.missing.length} failed` : ''));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }

  // 隐藏 / 取消隐藏：只写 .albumdata/private.txt，不动原图位置与索引。
  async function doPrivate(add) {
    if (!state.admin) return;
    const rels = [...new Set([...state.selected]
      .map((id) => state.byId?.get(id)?.src)
      .filter((r) => r && !state.deleted.has(canonicalRel(r))))];
    if (!rels.length) return;
    try {
      const obj = await apiPost('/api/admin/private', {rels, add});
      if (!obj.ok) { toast(obj.error || t("Operation failed"), 'error'); return; }
      await loadPrivate();
      clearSelection();
      state.dirTree = null; state.diskDirsLoaded = false;
      state.regions = null;
      state.tagLoaded = false;
      syncAlbumStats();
      render();
      toast(add ? t("Hidden {0} photos", rels.length) : t("Unhid {0} photos", rels.length));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }

  async function doRestore() {
    const ids = [...state.selected];
    if (!ids.length) return;
    if (!await askConfirm({
      title: t("Restore {0} photos?", ids.length),
      message: t("Restored photos return to their original folders; metadata is kept."),
      okText: t("Restore"),
      icon: '#i-restore', danger: false,
    })) return;
    try {
      // 垃圾站虚拟 item 的 id 就是 rel，恢复按 rel 传，重建后依然对得上。
      const obj = await apiPost('/api/admin/restore', {rels: ids, ids: []});
      if (!obj.ok) { toast(obj.error || t("Operation failed"), 'error'); return; }
      clearSelection();
      await reloadIndex();
      await loadTrash();
      toast(t("Restored {0} photos.", obj.restored.length));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }

  async function doPurge() {
    const ids = [...state.selected];
    if (!ids.length) return;
    if (!await askConfirm({
      title: t("Permanently delete {0} photos?", ids.length),
      message: t("Originals and thumbnails will be permanently removed from the trash. This cannot be undone."),
      okText: t("Delete permanently"),
      icon: '#i-forever', danger: true,
    })) return;
    try {
      const obj = await apiPost('/api/admin/purge', {rels: ids, ids: []});
      if (!obj.ok) { toast(obj.error || t("Operation failed"), 'error'); return; }
      clearSelection();
      await reloadIndex();
      await loadTrash();
      toast(t("Permanently deleted {0} photos.", obj.purged.length));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }

  async function doDownload() {
    const ids = [...state.selected];
    if (!ids.length) return;
    const btn = $('#selDownload');
    const label = btn.querySelector('span');
    btn.disabled = true;
    label.textContent = t("Packaging...");
    try {
      const res = await fetch('/api/admin/download', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ids}), credentials: 'same-origin',
      });
      if (!res.ok) {
        const obj = await res.json().catch(() => ({}));
        throw new Error(obj.error || ('HTTP ' + res.status));
      }
      const blob = await res.blob();
      const cd = res.headers.get('Content-Disposition') || '';
      const m = /filename\*=UTF-8''([^;]+)/.exec(cd);
      const name = m ? decodeURIComponent(m[1]) : 'TimeEcho.zip';
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    } catch (e) { toast(t("Download failed: ") + e, 'error'); }
    finally { btn.disabled = false; label.textContent = t("Download as ZIP"); }
  }

  async function loadTrash() {
    // 回收站清单来自服务端扫描 recyclebin + delete.json，按 rel 组织，
    // 完全不依赖 layout 的 id——重建相册后依然能显示被删照片。
    try {
      const res = await fetch('/api/admin/trash-list', {cache: 'no-store', credentials: 'same-origin'});
      if (res.status === 401) { state.trashItems = []; state.trashDirs = []; state.deletedDirs = new Set(); return; }
      const obj = res.ok ? await res.json() : {items: [], dirs: []};
      state.trashDirs = obj.dirs || [];
      state.deletedDirs = new Set(state.trashDirs
        .map((d) => String(d.rel || '').replace(/\\/g, '/').replace(/\/+$/, ''))
        .filter(Boolean)
        .map((rel) => rel + '/'));
      const rels = new Set();
      const virtual = (obj.items || []).map((d) => {
        const rel = String(d.rel || '').replace(/\\/g, '/');
        rels.add(rel);
        return {
          id: rel,                 // 虚拟 item 用 rel 作稳定 id
          rel, src: rel,
          name: d.name || rel.split('/').pop(),
          w: d.w || 400, h: d.h || 300,
          size: d.size || 0,
          ts: d.deleted_at ? Math.floor(Date.parse(d.deleted_at) / 1000) : 0,
          day: d.day || '',
          camera: '', place: '', placeGeo: {},
          isVideo: false, fav: false, favSet: false,
          virtual: true,
          thumbUrl: d.thumb || '',
          photoUrl: '/api/admin/trash-photo?rel=' + encodeURIComponent(rel),
        };
      });
      // 虚拟 item 注册进 byId，供灯箱/选中/URL 解析使用；先清掉已彻底删除的旧虚拟条目。
      if (!state.byId) state.byId = new Map();
      for (const [k, v] of state.byId) if (v && v.virtual) state.byId.delete(k);
      for (const it of virtual) state.byId.set(it.id, it);
      state.trashItems = virtual;
      // 用当前回收站集合覆盖，而不是累加：还原/清空后，已不在回收站的 rel
      // 必须立刻从隐藏集合移除，否则还原的照片会被 isHiddenRel 一直挡住到刷新。
      state.deleted = new Set([...rels].map(canonicalRel));
      // 常在 reloadIndex() 之后调用：load() 重建 byId 并渲染过一次，此处必须重绘，
      // 否则回收站墙上的 <img> 保持空 src（CSS 未 loaded → 全黑），要刷新才恢复。
      if (state.view === 'trash') render();
    } catch (_) { state.trashItems = []; }
  }

  // ---------- 过滤 & 分组 ----------
  // 磁盘新建的相册用负 id 并入 state.albums，不能用数组下标取；统一按 id 查找。
  function currentAlbum() {
    return state.albumFilter ? (state.albums || []).find((a) => a.id === state.albumFilter) || null : null;
  }

  // 历史 rel 沿 moves 链逐跳解析到当前 rel（带跳数上限防环）
  function canonicalRel(rel) {
    let cur = rel;
    for (let i = 0; i < 12; i++) {
      const next = state.moves && state.moves[cur];
      if (!next || next === cur) break;
      cur = next;
    }
    return cur;
  }

  function isPrivateRel(rel) {
    if (!rel || !state.private?.size) return false;
    return state.private.has(canonicalRel(rel));
  }

  // 隐藏照片只在管理模式下的「隐藏照片 / 原相册 / 原文件夹」入口可见；
  // 搜索、标签、地点（地图/地区）、时间线、收藏、视频在任何权限下都不显示。
  function privateVisibleHere() {
    if (!state.admin) return false;
    if (state.view !== 'private' && state.view !== 'albums' && state.view !== 'dirs') return false;
    if (state.query.trim()) return false;
    return true;
  }

  // 极简兜底：迁移前已进回收站、索引尚未真删的历史条目；purged 只作审计不隐藏。
  function isHiddenRel(rel) {
    if (!rel) return false;
    const cur = canonicalRel(rel);
    if (state.deleted.has(cur)) return true;
    for (const p of state.deletedDirs) if (cur.startsWith(p)) return true;
    if (state.private.has(cur) && !privateVisibleHere()) return true;
    return false;
  }

  function filtered() {
    // 回收站视图用独立数据源（虚拟 item，按 rel），不再从 layout 按 id 过滤——
    // 被删照片重建后已从 layout 消失，只能由服务端扫描 recyclebin 提供。
    if (state.view === 'trash') return state.trashItems || [];
    // 从地图圆圈进入的「该区域全部照片」：按聚合格 id 集合过滤，复用完整虚拟照片墙。
    if (state.mapCellIds) {
      const list = state.items.filter((it) => state.mapCellIds.has(it.id) && !isHiddenRel(it.src));
      const q = state.query.trim().toLowerCase();
      if (!q) return list;
      return list.filter((it) =>
        [it.name, it.src, it.searchPlace || it.place, it.camera, it.album].some((s) => s.toLowerCase().includes(q))
      );
    }
    // 隐藏照片入口：只列 private.txt 里的 rel；必须管理模式。
    if (state.view === 'private') {
      if (!state.admin) return [];
      return state.items.filter((it) => isPrivateRel(it.src) && !isHiddenRel(it.src));
    }
    // 标签视图用当前标签的 rel 映射回的 item（稳定主键，重建后依然对得上）。
    if (state.view === 'tags') {
      const list = tagItems().filter((it) => !isPrivateRel(it.src) && !isHiddenRel(it.src));
      const q = state.query.trim().toLowerCase();
      if (!q) return list;
      return list.filter((it) =>
        [it.name, it.src, it.searchPlace || it.place, it.camera, it.album].some((s) => s.toLowerCase().includes(q))
      );
    }
    // 视频视图用生成器产出的视频列表（真视频、非动态图），其余视图用全部照片。
    let list = state.view === 'videos' ? state.videos : state.items;
    // 正常视图隐藏 rel 在回收站里的照片（rel 稳定，重建后依然对得上）。
    list = list.filter((it) => !isHiddenRel(it.src));
    if (state.view === 'albums') {
      // 归属按 rel 的 albums/<name>/ 前缀判定（与生成端一致），这样刚移入/移出的照片
      // 在重建索引前也能立即出现在正确相册里。
      const a = currentAlbum();
      const prefix = a && a.name ? `${state.albumRoot}/${a.name}/` : '';
      list = prefix ? list.filter((it) => it.src.startsWith(prefix)) : [];
    } else if (state.view === 'favorites') {
      const favs = state.favSnapshot || state.favSet;
      list = list.filter((it) => favs.has(it.src));
    } else if (state.view === 'regions') {
      if (!state.regionFilter) return [];
      list = list.filter((it) => regionInfo(it).key === state.regionFilter);
    }
    const q = state.query.trim().toLowerCase();
    if (q) {
      list = list.filter((it) =>
        [it.name, it.src, it.searchPlace || it.place, it.camera, it.album].some((s) => s.toLowerCase().includes(q))
      );
    }
    return list;
  }

  function groupItems(list) {
    // 日期倒序；无日期的「未知日期」统一沉到最后，不因为中文字符排序跑到最前面。
    const byDateDesc = (a, b) => {
      if (a[0] === '未知日期') return 1;
      if (b[0] === '未知日期') return -1;
      return a[0] < b[0] ? 1 : -1;
    };
    if (state.view === 'albums') return [{ label: currentAlbum()?.name || t("Albums"), items: list }];
    // 视频墙按月分组：视频稀疏，按天会出现几百个只有 1 个视频的组，按月更紧凑。
    if (state.view === 'videos') {
      const vmap = new Map();
      for (const it of list) {
        const month = it.day && it.day.length >= 7 ? it.day.slice(0, 7) : '未知日期';
        if (!vmap.has(month)) vmap.set(month, []);
        vmap.get(month).push(it);
      }
      return [...vmap.entries()]
        .sort(byDateDesc)
        .map(([label, items]) => ({ label, items }));
    }
    const map = new Map();
    for (const it of list) {
      if (!map.has(it.day)) map.set(it.day, []);
      map.get(it.day).push(it);
    }
    return [...map.entries()]
      .sort(byDateDesc)
      .map(([label, items]) => ({ label, items }));
  }

  // ---------- justified 布局（按天独立，随窗口宽度自适应） ----------
  // 大屏保持 300px 行高；窗口变窄时按比例缩小行高，
  // 这样每行图片数量减少、单图也同步变小，不会出现“缩窗后图还占满屏”的观感。
  function rowHeightFor(width) {
    if (width <= 0) return TARGET_H;
    return Math.round(Math.max(MIN_H, Math.min(TARGET_H, (width / WIDE_REF) * TARGET_H)));
  }

  // 缩放档位：80% 就是基准行高 ×0.8，图块整体缩小，每行容纳更多张。
  function zoomedHeightFor(width) {
    return Math.max(90, Math.round(rowHeightFor(width) * state.zoom / 100));
  }

  function layout(items, width, targetH) {
    const rows = [];
    let row = [], arSum = 0;
    const maxH = targetH * (1 + TOLERANCE);
    const flush = () => {
      if (!row.length) return;
      let h = (width - GAP * (row.length - 1)) / arSum;
      // 满行也要封顶：超宽图会提前触发换行，使当前行 arSum 偏小、
      // h 被拉到远超缩略图分辨率。封顶后右侧留白，与 Immich 一致。
      const capped = h > maxH;
      if (capped) h = maxH;
      const avail = Math.max(1, width - GAP * (row.length - 1));
      const tiles = row.map((it) => {
        const exact = (it.w / it.h) * h;
        return { it, w: Math.max(1, Math.floor(exact)), exact, h: Math.round(h) };
      });
      // 关键：整数像素必须精确分配完，否则每行四舍五入多出 1~2px，
      // 几万张照片叠起来就会出现横向滚动条。余数按小数部分从大到小补。
      if (!capped) {
        const order = tiles.map((t, i) => ({ i, frac: t.exact - t.w }))
          .sort((a, b) => b.frac - a.frac);
        let remain = avail - tiles.reduce((s, t) => s + t.w, 0);
        for (let k = 0; k < remain && order.length; k++) {
          tiles[order[k % order.length].i].w += 1;
        }
      }
      rows.push(tiles);
      row = []; arSum = 0;
    };
    for (const it of items) {
      const ar = (it.w || 1) / (it.h || 1);
      if (arSum > 0 && arSum + ar > width / targetH + TOLERANCE) flush();
      row.push(it);
      arSum += ar;
    }
    flush();
    return rows;
  }

  // ---------- 虚拟滚动：只绘制视口附近的分组，避免一次性生成 6 万+ DOM ----------
  // 预计算每个分组的行布局与像素高度/累计 y，年份条也用这套坐标，不再读 DOM offsetTop。
  const VIRTUAL_PAD = 1.5;   // 视口上下各多绘制 1.5 屏，滚动时来不及白屏

  function cellH() {
    return state.cap ? CAP_H : 0;
  }

  function buildWall() {
    const width = wallWidth();
    const targetH = zoomedHeightFor(width);
    state.lastWidth = width;
    const ch = cellH();
    const topPad = 10;                    // .stage padding-top
    let y = topPad;
    const groups = state.groups.map((g) => {
      const rows = layout(g.items, width, targetH);
      const rowH = rows.map((r) => r[0].h + ch);
      const h = rowH.reduce((a, b) => a + b, 0) + GAP * (rowH.length - 1) + HEAD_H;
      const out = { label: g.label, rows, rowH, y, h: Math.max(HEAD_H, h), count: g.items.length };
      y += out.h + GROUP_GAP;
      return out;
    });
    state.wall = { groups, totalH: y, width, ch, topPad };
    return groups.length;
  }

  // 只重算每组的高度与累计 y（开关切换时图片随之上移/下移），不重新 layout 行、不重建图块。
  function reflowWallHeights() {
    const w = state.wall;
    if (!w) return;
    const ch = cellH();
    let y = w.topPad;
    for (const g of w.groups) {
      g.rowH = g.rows.map((r) => r[0].h + ch);
      g.h = Math.max(HEAD_H, g.rowH.reduce((a, b) => a + b, 0) + GAP * (g.rowH.length - 1) + HEAD_H);
      g.y = y;
      y += g.h + GROUP_GAP;
    }
    w.totalH = y;
    w.ch = ch;
  }

  // 渲染分组外壳：一个 spacer 容器承载总高度，分组用绝对定位放到预计算 y。
  // 只建外壳（数量约几千），真实图块留给 updateVirtualWall 按视口填充。
  function mountWallShells() {
    const space = document.createElement('div');
    space.className = 'wall-space';
    space.style.height = state.wall.totalH + 'px';
    const frag = document.createDocumentFragment();
    const unit = state.view === 'videos' ? t("items") : t("photos");
    state.wall.groups.forEach((g, gi) => {
      const sec = document.createElement('section');
      sec.className = 'group';
      sec.dataset.day = g.label;
      sec.style.top = g.y + 'px';
      const head = document.createElement('div');
      head.className = 'group-head';
      // 分组全选圆圈：仅管理模式下显示，悬停标题时淡入并让标题右移。
      const box = document.createElement('button');
      box.type = 'button';
      box.className = 'grp-sel';
      box.dataset.gi = gi;
      box.setAttribute('aria-label', t('Select all photos in this group'));
      box.innerHTML = '<svg aria-hidden="true"><use href="#i-check"/></svg>';
      const text = document.createElement('div');
      text.className = 'grp-text';
      const h2 = document.createElement('h2');
      h2.textContent = g.label;
      const count = document.createElement('span');
      count.textContent = g.count + ' ' + unit;
      text.appendChild(h2);
      text.appendChild(count);
      head.appendChild(box);
      head.appendChild(text);
      const rowsEl = document.createElement('div');
      rowsEl.className = 'rows';
      sec.appendChild(head);
      sec.appendChild(rowsEl);
      frag.appendChild(sec);
    });
    // 事件委托：避免为数千个分组全选圆圈逐个绑定监听器
    space.addEventListener('click', (e) => {
      const box = e.target.closest('.grp-sel');
      if (box) { e.stopPropagation(); toggleGroup(Number(box.dataset.gi)); }
    });
    space.appendChild(frag);
    stage.replaceChildren(space);
    state.wall.space = space;
    state.wall.rendered = new Map();   // group index -> true，标记已填充真实图块
  }

  // 开关切换后：把新的组 y/高度同步到已存在的 DOM（spacer 高度 + 可见分组位置）。
  function applyWallHeights() {
    const w = state.wall;
    if (!w || !w.space) return;
    w.space.style.height = w.totalH + 'px';
    const secs = w.space.children;
    for (let i = 0; i < w.groups.length; i++) {
      secs[i].style.top = w.groups[i].y + 'px';
    }
    // 已填充的可见图块：重建其行高（图片上移/下移），这是视口附近少量节点。
    for (const [i, on] of w.rendered) {
      if (!on) continue;
      const g = w.groups[i];
      const rowsEl = secs[i].querySelector('.rows');
      const rowEls = rowsEl.children;
      for (let r = 0; r < g.rows.length && r < rowEls.length; r++) {
        const tiles = rowEls[r].children;
        for (let c = 0; c < tiles.length; c++) {
          tiles[c].style.height = (g.rows[r][c].h + cellH()) + 'px';
        }
      }
    }
  }

  // 按滚动位置填充/回收可见分组的图块。
  function updateVirtualWall() {
    const w = state.wall;
    if (!w || !w.groups.length) return;
    const sy = window.scrollY, vh = window.innerHeight;
    const origin = wallOriginShift();
    const top = sy - VIRTUAL_PAD * vh - origin, bottom = sy + (1 + VIRTUAL_PAD) * vh - origin;
    const rendered = w.rendered;
    const secs = w.space.children;
    for (let i = 0; i < w.groups.length; i++) {
      const g = w.groups[i];
      const visible = (g.y + g.h >= top && g.y <= bottom);
      const isOn = rendered.get(i) === true;
      if (visible && !isOn) {
        const rowsEl = secs[i].querySelector('.rows');
        const frag = document.createDocumentFragment();
        for (const row of g.rows) {
          const rowEl = document.createElement('div');
          rowEl.className = 'row';
          for (const tile of row) rowEl.appendChild(makeTile(tile));
          frag.appendChild(rowEl);
        }
        rowsEl.replaceChildren(frag);
        rendered.set(i, true);
      } else if (!visible && isOn) {
        secs[i].querySelector('.rows').replaceChildren();
        rendered.set(i, false);
      }
    }
  }

  function groupIndexAt(y) {
    const gs = state.wall.groups;
    let lo = 0, hi = gs.length - 1, ans = 0;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (gs[mid].y <= y) { ans = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return ans;
  }

  // 图片下方信息：窄图 2024 iphone canada；宽图 2024.08 iphone canada/ontario/markham。
  // 悬停 title 永远是能拼出的最完整版本，文字被省略时也能看全。
  const capCtx = document.createElement('canvas').getContext('2d');
  function capWidth(text) {
    if (!capCtx) return text.length * 6;
    capCtx.font = '400 11px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
    return capCtx.measureText(text).width;
  }

  function shortDevice(camera, src) {
    const s = ((camera || '') + ' ' + (src || '')).toLowerCase();
    if (/iphone/.test(s)) return 'iphone';
    if (/ipad/.test(s)) return 'ipad';
    if (/huawei|hw-p|\bhw-|\bhw\d/.test(s)) return 'huawei';
    if (/samsung|sm-[\w-]+|s7 edge/.test(s)) return 'samsung';
    if (/nikon/.test(s)) return 'nikon';
    if (/canon/.test(s)) return 'canon';
    if (/sony/.test(s)) return 'sony';
    if (/meitu/.test(s)) return 'meitu';
    if (/apple/.test(s)) return 'apple';
    const first = (camera || '').trim().split(/\s+/)[0];
    return first ? first.toLowerCase() : '';
  }

  function manualCountry(place) {
    const p = (place || '').toLowerCase();
    if (/brunswick|新不伦瑞克|markham|万锦|toronto|多伦多|mississauga|密西沙加|ontario|安大略|canada|加拿大/.test(p)) return 'Canada';
    if (/china|中国|shenzhen|深圳|chengdu|成都|huyanghe|胡杨河/.test(p)) return 'China';
    return '';
  }

  // 短地名：按当前界面语言取「国家/省」两级（如 加拿大/安大略 或 Canada/Ontario）。
  // 照片墙 caption 与灯箱底部行共用，保证两处一致；详情面板仍显示中英双语全名。
  // 字段名来自生成器写好的 geoPlaces（strings.json），不做运行时翻译。
  function placeShort(it) {
    const geo = it.placeGeo || {};
    const zh = window.I18N && I18N.lang === 'zh';
    const country = zh ? geo.country_zh : (geo.country_en || manualCountry(it.place));
    const province = zh ? geo.province_zh : geo.province_en;
    const parts = [country, province].filter(Boolean);
    if (parts.length) return parts.join('/');
    // 没有 geo 数据时退回原始地名（原本就只有中文/原样），不强行翻译。
    return it.place || '';
  }

  // 地区 = 城市（没有城市时退到原始地名），副标题是「省/州 · 国家」；均取当前界面语言的 geo 数据。
  // 用国家码+省+市做 key，避免不同国家的同名城市合并，切换语言时 key 也保持稳定。
  function regionInfo(it) {
    const geo = it.placeGeo || {};
    const zh = window.I18N && I18N.lang === 'zh';
    const city = (zh ? geo.zh : geo.en) || it.place || '';
    const province = (zh ? geo.province_zh : geo.province_en) || '';
    const country = (zh ? geo.country_zh : geo.country_en) || manualCountry(it.place) || '';
    const name = city || t('Unknown region');
    const key = [geo.country || country, province, city].filter(Boolean).join('|') || '__unknown__';
    const sub = [province, country].filter(Boolean).join(zh ? ' · ' : ', ');
    return { key, name, sub };
  }

  function buildRegions() {
    const map = new Map();
    for (const it of state.items) {
      if (isHiddenRel(it.src)) continue;
      const info = regionInfo(it);
      let r = map.get(info.key);
      if (!r) { r = { ...info, count: 0, coverId: null }; map.set(info.key, r); }
      r.count++;
      if (r.coverId == null) r.coverId = it.id;   // items 按时间倒序，封面取最新一张
    }
    state.regions = [...map.values()].sort((a, b) => {
      const ua = a.key === '__unknown__';
      const ub = b.key === '__unknown__';
      if (ua !== ub) return ua ? 1 : -1;   // 未标记地区沉到最后
      return b.count - a.count || a.name.localeCompare(b.name);
    });
  }

  function regionCard(r) {
    return `<button type="button" class="region-card" data-region="${escapeHtml(r.key)}">` +
      `<img class="cover" loading="lazy" src="${thumbURL(r.coverId)}" alt="">` +
      `<span class="cnt">${r.count.toLocaleString()}</span>` +
      `<span class="meta"><span class="nm">${escapeHtml(r.name)}</span>` +
      `<span class="pt"><svg class="pin"><use href="#i-pin"/></svg>${escapeHtml(r.sub)}</span></span></button>`;
  }

  function renderRegionPanel() {
    if (!state.regions) buildRegions();
    $('#regionTotal').textContent = t('{0} regions', state.regions.length.toLocaleString());
    $('#regionGrid').classList.toggle('hidden', !!state.regionFilter);
    $('#regionBack').classList.toggle('hidden', !state.regionFilter);
    $('#regionWallHead').classList.toggle('hidden', !state.regionFilter);
    if (state.regionFilter) {
      const r = state.regions.find((x) => x.key === state.regionFilter);
      $('#regionWallTitle').textContent = r ? r.name : '';
      return;
    }
    $('#regionGrid').innerHTML = state.regions.length
      ? state.regions.map(regionCard).join('')
      : `<div class="region-empty">${t('No regions with photos yet')}</div>`;
  }

  function captionBase(it) {
    if (!it.ts) return { full: '' };
    const d = new Date(it.ts * 1000);
    const year = String(d.getUTCFullYear());
    const month = String(d.getUTCMonth() + 1).padStart(2, '0');
    const device = shortDevice(it.camera, it.src);
    const geo = it.placeGeo || {};
    // 短地名按界面语言取「国家/省」两级；中文界面=加拿大/安大略，英文界面=Canada/Ontario。
    const place = placeShort(it);
    const zh = window.I18N && I18N.lang === 'zh';
    const country = (zh ? (geo.country_zh || '') : (geo.country_en || manualCountry(it.place) || '')).toLowerCase();
    const city = (geo.en || '').toLowerCase();
    const size = fmtSize(it.size);
    const full = [year + '.' + month, device, place, size].filter(Boolean).join(' ');
    return { year, month, device, country, place, city, size, full };
  }

  function syncCapToggle() {
    capToggle.classList.toggle('on', state.cap);
    capToggle.setAttribute('aria-pressed', state.cap ? 'true' : 'false');
  }

  function captionData(it, width) {
    const b = captionBase(it);
    if (!b.full) return { date: '', rest: '', full: '' };
    const ym = b.year + '.' + b.month;
    // 地名统一用按界面语言的两级 place（中文=加拿大/安大略，英文=Canada/Ontario）。
    const candidates = [
      [ym, b.device, b.place, b.size].filter(Boolean).join(' '),
      [ym, b.device, b.country, b.size].filter(Boolean).join(' '),
      [b.year, b.device, b.country, b.size].filter(Boolean).join(' '),
      [b.year, b.country, b.size].filter(Boolean).join(' '),
      [b.year, b.size].filter(Boolean).join(' '),
    ];
    const max = Math.max(48, width - 14);
    const text = candidates.find((s) => capWidth(s) <= max) || candidates[candidates.length - 1];
    const sp = text.indexOf(' ');
    return {
      date: sp > 0 ? text.slice(0, sp) : text,
      rest: sp > 0 ? text.slice(sp + 1) : '',
      full: b.full,
    };
  }

  function makeCaption(it, width) {
    const d = captionData(it, width);
    const cap = document.createElement('div');
    cap.className = 'tile-cap';
    cap.title = d.full;
    const date = document.createElement('span');
    date.className = 'cap-date';
    date.textContent = d.date;
    cap.appendChild(date);
    if (d.rest) {
      const rest = document.createElement('span');
      rest.className = 'cap-rest';
      rest.textContent = d.rest;
      cap.appendChild(rest);
    }
    return cap;
  }

  function makeTile(tile) {
    const cell = document.createElement('div');
    cell.className = 'tile-cell';
    cell.style.width = tile.w + 'px';
    // 高度随开关变化；虚拟绘制下只重建视口附近的图块，代价极小。
    cell.style.height = (tile.h + cellH()) + 'px';

    const el = document.createElement('div');
    el.className = 'tile';
    el.dataset.id = String(tile.it.id);
    if (state.selected.has(tile.it.id)) el.classList.add('selected');
    el.style.width = tile.w + 'px';
    el.style.height = tile.h + 'px';
    if (state.admin) {
      const box = document.createElement('button');
      box.type = 'button';
      box.className = 'sel-box';
      box.setAttribute('aria-label', t('Select photo'));
      box.innerHTML = '<svg aria-hidden="true"><use href="#i-check"/></svg>';   // 对勾始终在，颜色由 CSS 按 悬停/选中 状态切换
      box.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleSelect(tile.it.id, e.shiftKey);
      });
      el.appendChild(box);
    }
    const img = document.createElement('img');
    img.loading = 'lazy';
    img.decoding = 'async';
    img.alt = tile.it.name;
    img.src = thumbURL(tile.it.id);
    img.onload = () => img.classList.add('loaded');
    img.onerror = () => { img.style.background = '#222'; };
    el.appendChild(img);
    if (tile.it.isVideo) {
      const b = document.createElement('div');
      b.className = 'vbadge';
      b.innerHTML = '<span class="ico"><svg aria-hidden="true"><use href="#i-play"/></svg></span>' + fmtDuration(tile.it.duration);
      el.appendChild(b);
    } else if (tile.it.isLive) {
      const b = document.createElement('div');
      b.className = 'livebadge';
      b.innerHTML = '<span class="live-ico"></span>LIVE';
      el.appendChild(b);
    }
    // 管理模式在原相册/原目录里看到隐藏照片时，左上角给一个小锁标，方便区分与取消隐藏。
    if (state.admin && state.view !== 'private' && isPrivateRel(tile.it.src)) {
      const b = document.createElement('div');
      b.className = 'private-badge';
      b.title = t("Private");
      b.innerHTML = '<svg aria-hidden="true"><use href="#i-private"/></svg>';
      el.appendChild(b);
    }
    // 收藏按钮（红心）：悬停显示，已收藏常亮；点击按 rel 写回服务端 favorites.txt。
    // 回收站里的照片已不在索引中，收藏无意义，不显示红心。
    if (state.view !== 'trash') {
      const fav = document.createElement('button');
      fav.type = 'button';
      const favOn = state.favSet.has(tile.it.src);
      fav.className = 'fav-box' + (favOn ? ' on' : '');
      fav.title = favOn ? t("Remove favorite") : t("Favorite");
      fav.innerHTML = '<svg aria-hidden="true"><use href="#i-heart"/></svg>';
      fav.dataset.src = tile.it.src;
      fav.addEventListener('click', (e) => { e.stopPropagation(); toggleTileFav(tile.it.src, fav); });
      el.appendChild(fav);
    }
    // 悬停预览：真视频播原视频；动态图播配套 mp4。已压缩视频直接用，不转码。
    // 同时最多 1 个悬停视频实例；触屏与 prefers-reduced-motion 下不自动播放。
    const motionSrc = tile.it.isVideo ? photoURL(tile.it.id) :
                      (tile.it.isLive ? videoURL(tile.it.liveVideo) : '');
    if (motionSrc && !REDUCED_MOTION.matches && !COARSE_POINTER.matches) {
      let hoverVideo = null;
      let armed = false;
      let armTimer = null;
      el.addEventListener('mouseenter', () => {
        armed = true;
        armTimer = setTimeout(() => {
          if (!armed || hoverVideo || REDUCED_MOTION.matches || COARSE_POINTER.matches) return;
          stopHoverVideo();
          hoverVideo = document.createElement('video');
          hoverVideo.className = 'hover-video';
          hoverVideo.src = motionSrc;
          hoverVideo.muted = true;
          hoverVideo.loop = true;
          hoverVideo.playsInline = true;
          hoverVideo.preload = 'auto';
          hoverVideo.addEventListener('error', () => { if (hoverVideo === activeHoverVideo) stopHoverVideo(); });
          activeHoverVideo = hoverVideo;
          el.insertBefore(hoverVideo, img.nextSibling);
          try { hoverVideo.play().catch(() => {}); } catch (_) {}
        }, 250);
      });
      el.addEventListener('mouseleave', () => {
        armed = false;
        clearTimeout(armTimer);
        if (hoverVideo === activeHoverVideo) stopHoverVideo();
        hoverVideo = null;
      });
    }
    // 点图片始终进预览；只有点圆圈（sel-box 内 stopPropagation）才切换选择
    el.addEventListener('click', () => openLightbox(tile.it.id));
    cell.appendChild(el);
    cell.appendChild(makeCaption(tile.it, tile.w));
    return cell;
  }

  // ---------- 渲染 ----------
  function wallWidth() {
    const cs = getComputedStyle(stage);
    return Math.max(160, stage.clientWidth
      - parseFloat(cs.paddingLeft || 0) - parseFloat(cs.paddingRight || 0));
  }

  function setRailVisible(on) {
    document.body.classList.toggle('rail-on', on);
    $('#yearRail').classList.toggle('hidden', !on);
    if (!on) state.rail = null;
  }

  // ---------- 相册生成工具 ----------
  function fmtSpeed(v) {
    const n = Number(v) || 0;
    return n > 0 ? n.toFixed(1) + " " + t("photos/s") : '—';
  }

  function fmtEta(v) {
    const n = Number(v) || 0;
    if (n <= 0) return '—';
    if (n < 60) return Math.round(n) + " " + t("sec");
    if (n < 3600) return Math.floor(n / 60) + " " + t("min") + " " + Math.round(n % 60) + " " + t("sec");
    return Math.floor(n / 3600) + " " + t("hour") + " " + Math.floor((n % 3600) / 60) + " " + t("min");
  }

  function fmtStamp(sec) {
    const d = new Date(Number(sec) * 1000);
    if (!Number.isFinite(d.getTime())) return '';
    const p = (n) => String(n).padStart(2, '0');
    const date = `${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    const clock = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
    return d.getFullYear() === new Date().getFullYear() ? `${date} ${clock}` : `${d.getFullYear()}-${date} ${clock}`;
  }

  function setImportPoll(ms) {
    if (importTool.timer && importTool.pollMs === ms) return;
    if (importTool.timer) { clearInterval(importTool.timer); importTool.timer = null; }
    importTool.pollMs = ms > 0 ? ms : 0;
    // 只在面板可见、页面前台且确实有任务时轮询；空闲/后台一律不发请求。
    if (ms > 0 && !importPanel.classList.contains('hidden') && !document.hidden) {
      importTool.timer = setInterval(refreshImportStatus, ms);
    }
  }

  function stageIndex(stage) {
    const s = String(stage || '');
    if (classifyTask()) {
      const i = CLASSIFY_STAGES.findIndex((name) => s.includes(name));
      return i;
    }
    if (s.includes('扫描')) return 0;
    if (s.includes('EXIF') || s.includes('解析')) return 1;
    if (s.includes('缩略图')) return 2;
    if (s.includes('索引')) return 3;
    if (s.includes('完成')) return 4;
    return -1;
  }

  function renderSetupNotice() {
    const box = $('#setupNotice');
    const cap = importTool.cap;
    const impBtn = $('#setupImportBtn');
    const cmpBtn = $('#setupCompressBtn');
    let html = '';
    if (cap) {
      if (!cap.enabled) {
        html = t("Server OS is {0}; the Album Generator Tool is available on Windows only.", `<b>${escapeHtml(cap.os)}</b>`);
      } else if (!cap.transcodeEnabled) {
        html = t("Batch Compress & Transcode Tool is unavailable on this server.");
      } else if (cap.adminEnabled && !state.admin) {
        html = t("This page requires the admin password. Click Admin in the top bar to log in before running the import.");
      }
    }
    box.innerHTML = html;
    box.classList.toggle('hidden', !html);
    if (impBtn) impBtn.disabled = !!(cap && !cap.enabled);
    if (cmpBtn) cmpBtn.disabled = !!(cap && !cap.transcodeEnabled);
  }

  function renderImportNotice() {
    const box = $('#impNotice');
    const cap = importTool.cap;
    let html = '';
    if (!cap) {
      box.classList.add('hidden');
      return;
    }
    if (!cap.enabled) {
      html = t("Server OS is {0}; the Album Generator Tool is available on Windows only.", `<b>${escapeHtml(cap.os)}</b>`);
    } else if (!cap.adminEnabled) {
      html = t("First run <code>python initalbum.py</code> in a Windows terminal to configure the album folder and set the admin password.")
           + t("Without a password this page is viewable directly; once set, login is required.");
    } else if (!state.admin) {
      html = t("This page requires the admin password. Click Admin in the top bar to log in before running the import.");
    }
    box.innerHTML = html;
    box.classList.toggle('hidden', !html);
  }

  // ---------- AI 分类运行环境：依赖 / 模型 ----------

  function setRtPoll(ms) {
    if (importTool.rtTimer) { clearInterval(importTool.rtTimer); importTool.rtTimer = null; }
    if (ms > 0 && !importPanel.classList.contains('hidden') && !document.hidden) {
      importTool.rtTimer = setInterval(() => refreshSetupStatus(importTool.rtKind), ms);
    }
  }

  function rtDot(sel, state) {
    const el = $(sel);
    if (!el) return;
    el.classList.remove('ok', 'no', 'busy');
    if (state) el.classList.add(state);
  }

  function renderRuntime() {
    if (!classifyTask()) return;
    const rt = importTool.runtime || {};
    const caps = importTool.cap || {};
    const deps = rt.depsReady ?? caps.depsReady ?? false;
    const model = rt.modelReady ?? caps.modelReady ?? false;
    $('#rtDepsDot').className = 'imp-rt-dot ' + (deps ? 'ok' : 'no');
    $('#rtModelDot').className = 'imp-rt-dot ' + (model ? 'ok' : 'no');
    $('#rtDepsState').textContent = deps ? t("Deps ready") : t("Not installed");
    $('#rtModelState').textContent = model ? t("Deps ready") : t("Not downloaded");
    $('#rtDepsBtn').textContent = deps ? t("Reinstall") : t("Install");
    $('#rtModelBtn').textContent = model ? t("Redownload") : t("Download");
    // 依赖就绪后才允许开始分类
    const startBtn = $('#impStart');
    const busy = !!(importTool.rtKind && importTool.rtStatus?.running);
    startBtn.disabled = busy || !(deps && model);
    if (!deps || !model) {
      startBtn.title = !deps ? t("Install deps first") : t("Download model first");
    } else {
      startBtn.title = '';
    }
  }

  async function refreshRuntime() {
    if (!classifyTask() || state.adminEnabled && !state.admin) return;
    try {
      const r = await fetch('/api/tools/runtime-status', { cache: 'no-store' });
      if (r.status === 401) return;
      const d = await r.json();
      if (!d.ok) return;
      importTool.runtime = d;
      renderRuntime();
    } catch (_) { /* 忽略 */ }
  }

  function renderSetupProgress(kind) {
    const st = importTool.rtStatus || {};
    const box = $('#rtProgress');
    const running = !!st.running;
    box.hidden = !running && st.state === 'idle';
    if (st.state === 'idle') return;
    const what = st.current || st.message || t("Preparing...");
    $('#rtWhat').textContent = what;
    $('#rtSpeed').textContent = st.speed_text || (st.speed ? st.speed + ' B/s' : '—');
    const pct = Math.max(0, Math.min(100, Number(st.percent) || 0));
    $('#rtBar').style.width = pct + '%';
    const fp = Math.max(0, Math.min(100, Number(st.file_percent) || 0));
    $('#rtFilePct').textContent = (st.stage || '') + (st.index ? `  ${st.index}/${st.total || '?'}` : '') + ` · ${fp}%`;
    const elapsed = Number(st.elapsed) || 0;
    $('#rtElapsed').textContent = elapsed + 's';
    $('#rtCancel').disabled = !running;
    // 三态点：运行中的那一项闪蓝
    rtDot('#rtDepsDot', running && kind === 'deps' ? 'busy' : (importTool.runtime?.depsReady ? 'ok' : 'no'));
    rtDot('#rtModelDot', running && kind === 'model' ? 'busy' : (importTool.runtime?.modelReady ? 'ok' : 'no'));
  }

  async function refreshSetupStatus(kind) {
    if (!kind || document.hidden || importPanel.classList.contains('hidden')) return;
    const url = kind === 'deps' ? '/api/tools/deps-status' : '/api/tools/model-status';
    try {
      const r = await fetch(url, { cache: 'no-store' });
      if (r.status === 401) { setRtPoll(0); return; }
      const d = await r.json();
      if (!d.ok) return;
      const prev = importTool.rtStatus?.state;
      importTool.rtStatus = d.status || {};
      importTool.rtEvents = d.events || [];
      importTool.runtime = { depsReady: d.depsReady, modelReady: d.modelReady };
      renderSetupProgress(kind);
      renderRuntime();
      // 结束：停轮询、刷新环境、把安装明细塞进事件面板
      if (prev !== 'done' && prev !== 'error' && prev !== 'cancelled' &&
          ['done', 'error', 'cancelled'].includes(importTool.rtStatus.state)) {
        setRtPoll(0);
        importTool.rtKind = null;
        await refreshRuntime();
        importTool.events = (importTool.rtEvents || []).map((e) => ({
          stage: e.stage || e.event, message: e.message || e.name || '',
        }));
        renderImportEvents();
      }
    } catch (_) { /* 忽略 */ }
  }

  async function startSetup(kind) {
    if (state.adminEnabled && !state.admin) {
      importTool.pending = true; importTool.pendingView = 'import'; showAdminModal(); return;
    }
    const url = kind === 'deps' ? '/api/tools/install-deps-start' : '/api/tools/download-model-start';
    const body = kind === 'deps' ? { indexUrl: $('#rtIndexUrl').value.trim() } : {};
    $('#rtWhat').textContent = t("Starting...");
    $('#rtSpeed').textContent = '—';
    $('#rtBar').style.width = '0%';
    $('#rtProgress').hidden = false;
    try {
      const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin', body: JSON.stringify(body) });
      const d = await r.json();
      if (!d.ok) {
        $('#rtWhat').textContent = d.error || t("Start failed");
        return;
      }
      importTool.rtKind = kind;
      importTool.rtStatus = { state: 'starting', running: true, current: '', percent: 0, stage: t("Start") };
      setRtPoll(700);
      refreshSetupStatus(kind);
    } catch (e) {
      $('#rtWhat').textContent = t("Request failed: ") + e;
    }
  }

  async function stopSetup() {
    try {
      const r = await fetch('/api/tools/setup-cancel', { method: 'POST', credentials: 'same-origin' });
      await r.json();
    } catch (_) { /* 忽略 */ }
  }

  // 任务类型切换：索引 与 AI 分类 共用同一套进度面板，只切换文案与参数。
  // switched=true 表示用户主动换了任务类型，清掉上一次的进度/事件。
  function applyImportTask(switched) {
    const cls = classifyTask();
    $('#impModeLabel').textContent = cls ? t("Classification Mode") : t("Generation Mode");
    const mode = $('#impMode');
    mode.options[0].textContent = cls ? t("Incremental classification (resume, recommended)") : t("Incremental (recommended)");
    mode.options[1].textContent = cls ? t("Full reclassify from scratch") : t("Full Rebuild");
    $('#impStart').textContent = cls ? t("Start Classification") : t("Start Import");
    $('#impWorkersField').style.display = cls ? 'none' : '';
    $('#clsThreadsField').classList.toggle('hidden', !cls);
    if (cls) syncCpuThreads();
    $('#impIndexChecks').style.display = cls ? 'none' : '';
    $('#impClassifyHint').hidden = !cls;
    $('#impDoneLabel').textContent = cls ? t("This Classification") : t("Completed");
    $('#impTotalLabel').textContent = cls ? t("Total Thumbnails") : t("Total Photos");
    $('#impCachedLabel').textContent = cls ? t("Completed List") : t("Cache Reuse");
    $('#impRuntime').hidden = !cls;
    if (switched) {
      // 切换任务时停掉轮询、清掉上一次的显示，避免两套任务的进度/事件混在一起。
      setImportPoll(0);
      importTool.status = null;
      importTool.events = [];
    }
    renderImportStatus();
    refreshImportStatus();
    if (cls) {
      refreshRuntime();
      if (importTool.rtKind) { renderSetupProgress(importTool.rtKind); setRtPoll(700); }
    } else {
      setRtPoll(0);
    }
  }

  function renderImportEvents() {
    const events = importTool.events || [];
    const box = $('#impEvents');
    $('#impCount').textContent = events.length ? t("Last {0} entries", events.length) : '';
    if (!events.length) {
      box.innerHTML = `<div class="imp-empty">${t("Waiting to start...")}</div>`;
      return;
    }
    box.innerHTML = events.slice().reverse().slice(0, 30).map((e) => {
      const status = e.status || '';
      const dot = status === 'done' ? 'done' : status === 'failed' ? 'failed' : '';
      const name = e.file || e.message || '—';
      const label = status === 'done' ? t("Done") : status === 'failed' ? t("Failed")
        : status === 'cached' ? t("Cached") : (e.stage || t("Info"));
      const size = e.size ? fmtSize(e.size) : '';
      return `<div class="imp-event"><i class="dot ${dot}"></i>`
        + `<span class="file" title="${escapeHtml(name)}">${escapeHtml(name)}</span>`
        + `<span class="size">${escapeHtml(label)}</span>`
        + (size ? `<span class="size">${escapeHtml(size)}</span>` : '') + '</div>';
    }).join('');
  }

  function renderImportStatus() {
    const st = importTool.status || {};
    const s = st.state || 'idle';
    const labels = { idle: t("Idle"), starting: t("Starting"), running: t("Processing"),
                     done: t("Completed"), cancelled: t("Stopped"), error: t("Failed") };
    const badge = $('#impBadge');
    badge.textContent = labels[s] || s;
    badge.className = 'imp-badge ' + (s === 'starting' || s === 'running' ? 'running' : s);
    $('#impDone').textContent = (st.done || 0).toLocaleString();
    // 分类任务里「已完成清单」= 本次新增 + 历史复用，反映真实已完成总数。
    $('#impCached').textContent = (classifyTask() && st.doneTotal != null
      ? st.doneTotal : (st.cached || 0)).toLocaleString();
    $('#impFailed').textContent = (st.failed || 0).toLocaleString();
    const total = Number(st.total) || 0;
    // 断点复用同时计入 done 与 cached，直接相加会超过 100%；用服务端给的 progress。
    const progress = st.progress == null
      ? (st.done || 0) + Math.max(0, (st.cached || 0) - (st.reused || 0))
      : Number(st.progress);
    const pct = total ? Math.min(100, Math.max(0, progress) / total * 100) : 0;
    $('#impTotal').textContent = total.toLocaleString();
    $('#impSpeed').textContent = fmtSpeed(st.speed);
    $('#impEta').textContent = fmtEta(st.eta);
    $('#impBar').style.width = pct + '%';
    const stages = classifyTask() ? CLASSIFY_STAGES : IMPORT_STAGES;
    const idx = s === 'done' ? stages.length - 1 : stageIndex(st.stage);
    $('#impStages').innerHTML = stages.map((name, i) =>
      `<span class="${i < idx ? 'done' : i === idx ? 'active' : ''}">${escapeHtml(t(name))}</span>`).join('');
    $('#impStage').textContent = st.stage || t("Idle");
    $('#impElapsed').textContent = fmtDuration(st.elapsed);
    const running = !!st.running;
    const full = $('#impMode').value === 'full';
    // 完整重建默认复用已有缩略图（只重建索引/重解析 EXIF），
    // 「强制刷新缩略图」保持可选；EXIF 在完整重建时总是全量重解析。
    $('#impRegen').disabled = running;
    $('#impExif').disabled = running || full;
    if (full) $('#impExif').checked = true;
    $('#impSource').disabled = running;
    $('#impMode').disabled = running;
    $('#impWorkers').disabled = running;
    $('#clsThreads').disabled = running;
    const cap = importTool.cap;
    let disabled = running || !cap || !cap.enabled || (cap.adminEnabled && !state.admin);
    if (classifyTask()) {
      const rt = importTool.runtime || {};
      const deps = rt.depsReady ?? cap?.depsReady ?? false;
      const model = rt.modelReady ?? cap?.modelReady ?? false;
      const busy = !!(importTool.rtKind && importTool.rtStatus?.running);
      disabled = disabled || busy || !(deps && model);
    }
    $('#impStart').disabled = disabled;
    $('#impStop').disabled = !running;
    if (importTool.albumStale && !running) {
      $('#impActionMsg').textContent = t("Import completed - the album page auto-refreshes when you return");
      $('#impActionMsg').hidden = false;
    }
    if (!importPanel.classList.contains('hidden')) setImportPoll(running ? 800 : 0);
    renderImportEvents();
    renderImportNotice();
  }

  async function refreshImportStatus() {
    if (document.hidden || importPanel.classList.contains('hidden')) return;
    if (state.adminEnabled && !state.admin) return;   // 未登录不发，避免 401 空轮询
    try {
      const cls = classifyTask();
      const r = await fetch(cls ? '/api/tools/classify-status' : '/api/tools/status',
        { cache: 'no-store' });
      if (r.status === 401) { setImportPoll(0); return; }
      const d = await r.json();
      if (!d.ok) { setImportPoll(0); return; }
      const st = d.status || {};
      if (cls) {
        // 和转码一样按目标目录持久化：状态文件一直保留到下一次点击开始分类。
        // 服务重启后内存作业槽为空，用快照 ts（或文件 mtime）判断脚本是否仍在写。
        const now = Date.now() / 1000;
        const fresh = st.ts && (now - Number(st.ts) < 15);
        const scriptActive = (st.state === 'running' || st.state === 'starting') && fresh;
        const stillRunning = !!st.running || scriptActive;
        st.running = stillRunning;
        if (st.started && (stillRunning || isMyClsJob(st))) {
          rememberClsJob(st.started, st.source || importTool.cap?.source || '');
        }
        importTool.status = st;
        importTool.events = d.events || [];
        renderImportStatus();
        setImportPoll(stillRunning ? 800 : 0);
        return;
      }
      const prev = importTool.status?.state;
      const hadWork = (st.done || 0) + (st.cached || 0) > 0;
      // 导入在后台写的是 .cache 索引；服务端每次请求都会读新文件，
      // 但当前页内存里的照片列表还是旧的，返回相册时自动刷新一次。
      if ((prev === 'starting' || prev === 'running')
          && (st.state === 'done' || (st.state === 'cancelled' && hadWork))) {
        importTool.albumStale = true;
      }
      importTool.status = st;
      importTool.events = d.events || [];
      renderImportStatus();
    } catch (_) { /* 工具状态轮询失败不影响相册 */ }
  }

  // 线程数上限取服务端逻辑核心数；默认一半，用户手改过的值不再覆盖。
  function syncCpuThreads() {
    const cores = Math.max(1, Number(importTool.cap?.cpuCores) || navigator.hardwareConcurrency || 4);
    const el = $('#clsThreads');
    el.max = String(cores);
    el.title = t("1 to {0} logical cores - higher is faster but uses more CPU", cores);
    if (!el.dataset.touched) el.value = String(Math.max(1, Math.floor(cores / 2)));
    if (Number(el.value) > cores) el.value = String(cores);
  }

  // 批量压缩/上传的图片并发：上限取服务端逻辑核心数，默认 50%，用户手改过不再覆盖。
  function cmpCores() {
    return Math.max(1, Number(importTool.cap?.cpuCores) || navigator.hardwareConcurrency || 4);
  }
  function cmpDefaultWorkers() {
    return Math.max(1, Math.floor(cmpCores() / 2));
  }
  function syncCmpWorkers() {
    const cores = cmpCores();
    const el = $('#cmpWorkers');
    el.max = String(cores);
    el.title = t("1 to {0} logical cores - higher is faster but uses more CPU", cores);
    if (!el.dataset.touched) el.value = String(Math.max(1, Math.floor(cores / 2)));
    if (Number(el.value) > cores) el.value = String(cores);
  }

  async function loadToolCapabilities() {
    try {
      const r = await fetch('/api/tools/capabilities', { cache: 'no-store' });
      const d = await r.json();
      if (!d.ok) return;
      importTool.cap = d;
      syncCpuThreads();
      syncCmpWorkers();
      transcodeCfg.cap = d;   // 压缩工具共用这份能力信息，避免再猜目录
      // 页面一加载就把服务端配置的相册目录填进输出框，不等用户点进工具页。
      if (!$('#cmpTarget').value.trim()) $('#cmpTarget').value = d.source || '';
      syncTargetHint();
      state.adminEnabled = !!d.adminEnabled;
      state.uploadEnabled = !!d.uploadEnabled;
      const tab = $('#importTab');
      tab.classList.toggle('disabled', !d.enabled);
      tab.title = d.enabled
        ? t("Run gen_album.py locally for incremental import")
        : t("Server is not Windows ({0}); album generator unavailable", d.os);
      if (!$('#impSource').value) $('#impSource').value = d.source || '';
      if (!$('#impWorkers').value) $('#impWorkers').value = d.workers || 8;
      renderImportNotice();
      renderImportStatus();
      renderSetupNotice();
    } catch (_) {
      const tab = $('#importTab');
      tab.classList.add('disabled');
      tab.title = t("Cannot get server capabilities, album generator unavailable");
    }
  }

  // ---------- 网页上传（仅 Windows 服务端 + 管理模式） ----------
  const UPLOAD_STAGES = ['Transcode', 'Thumbnails', 'Generate tags', 'Write index'];
  const UPLOAD_EXT_RE = /\.(jpe?g|jpe|jfif|png|heic|heif|hif|webp|avif|bmp|tiff?|jxl|jp2|j2k|jpx|jpc|jpm|jpt|dng|cr2|cr3|nef|arw|orf|rw2|raf|mp4|mov|m4v|webm|wmv|avi|mkv)$/i;
  const UPLOAD_VIDEO_RE = /\.(mp4|mov|m4v|webm|wmv|avi|mkv)$/i;
  let uploadStarted = 0;
  let uploadReloadedJob = 0;   // 同一个上传任务只触发一次 reloadIndex，防止 load→restoreHud 递归
  // 通用双环进度的运行状态：同一时刻只展示一个任务（上传 / 导入 / 批量压缩），
  // 离开工具页面也继续轮询，页面回前台补一次。
  const hudRuntime = { task: null, started: 0, poll: null, hideTimer: null,
                       reloadJob: 0, model: null, dismissed: false };
  // 备份校验与恢复：面板内进度 + 通用双环 HUD 共用同一份服务端状态
  const bkRuntime = { started: 0, status: null, result: null, busy: false, poll: null };

  function uploadTargetRel() {
    if (state.view === 'albums' && currentAlbum()?.name) {
      return (state.albumRoot || 'albums') + '/' + currentAlbum().name;
    }
    if (state.view === 'dirs' && state.dirPath) return state.dirPath;
    return '';
  }

  function openUploadModal() {
    if (!state.uploadEnabled || !state.admin) return;
    const target = uploadTargetRel();
    $('#uploadTargetHint').textContent = t('Upload to {0}', target || t('album root'));
    $('#uploadModal').classList.remove('hidden');
  }

  // ---------- 通用双环进度（上传 / 相册生成 / 批量压缩共用） ----------
  // 内环 = 按文件进度（30/100 这类 done/total）；
  // 外环 = 当前卡住的单个点（大文件转码百分比 / 导入中某个慢步骤的百分比），没有就不显示。
  function renderTaskHud(m) {
    if (!m) return;
    hudRuntime.model = m;
    const el = $('#taskHud');
    // 用户点 × 关闭后，后台轮询继续更新数据但不强行弹回；右下角小圆环可随时重开。
    el.classList.toggle('hidden', !!hudRuntime.dismissed);
    el.classList.remove('done', 'error');
    el.dataset.task = m.task || '';
    const running = ['starting', 'running', 'uploading'].includes(m.state);
    const isDone = m.state === 'done';
    const isBad = m.state === 'error' || m.state === 'cancelled';
    if (isDone) el.classList.add('done');
    else if (isBad) el.classList.add('error');
    const total = Math.max(0, Number(m.total) || 0);
    const done = Math.max(0, Number(m.done) || 0);
    const numText = total ? `${done.toLocaleString()}/${total.toLocaleString()}`
      : (isDone ? '100%' : (m.pct != null ? Math.round(m.pct) + '%' : '0/0'));
    const arc = $('#taskHudArc');
    const indeterminate = !total && running && m.pct == null;
    arc.classList.toggle('indeterminate', indeterminate);
    const pct = isDone ? 1 : (m.pct != null ? Math.min(1, Math.max(0, Number(m.pct) / 100))
      : (total ? Math.min(1, done / total) : 0));
    arc.setAttribute('stroke-dashoffset', (238.76 * (1 - pct)).toFixed(1));
    const numEl = $('#taskHudNum');
    numEl.textContent = numText;
    numEl.classList.toggle('compact', numText.length > 9);
    $('#taskHudStage').textContent = m.stageText || t('Preparing');

    // 外环（绿色）：有慢点进度才出现；pct=null 表示不确定百分比，旋转提示。
    const slow = running && m.slow && (m.slow.name || m.slow.pct != null) ? m.slow : null;
    $('#taskHudLiveTrack').classList.toggle('hidden', !slow);
    const liveArc = $('#taskHudLiveArc');
    liveArc.classList.toggle('hidden', !slow);
    $('#taskHudLive').classList.toggle('hidden', !slow);
    const spin = $('#taskHudLiveSpin');
    if (spin) spin.classList.add('hidden');
    let slowPct = null;
    if (slow) {
      slowPct = slow.pct == null ? null : Math.min(100, Math.max(0, Number(slow.pct) || 0));
      liveArc.classList.toggle('indeterminate', slowPct == null);
      if (slowPct != null) liveArc.setAttribute('stroke-dashoffset', (279.60 * (1 - slowPct / 100)).toFixed(1));
      // 百分比已知时以「弧长表示进度 + 光点持续旋转」双提示，避免长步骤看起来像卡死。
      if (spin && slowPct != null) spin.classList.remove('hidden');
      $('#taskHudLiveName').textContent = slow.name || '';
      $('#taskHudLivePct').textContent = slowPct == null ? '…' : Math.round(slowPct) + '%';
      $('#taskHudLiveFill').style.width = (slowPct == null ? 35 : slowPct).toFixed(1) + '%';
    }
    // 紧凑胶囊优先显示慢步骤百分比（预处理 / 大文件转码），其次才是速度。
    const pillBits = [m.stepNum || '',
      slowPct != null ? Math.round(slowPct) + '%'
        : (m.speed && !isDone ? fmtSpeed(m.speed) : '')].filter(Boolean);
    $('#taskHudCount').textContent = pillBits.join(' · ') || numText;
    const slowDetail = slow && slow.done != null && slow.total
      ? `${Number(slow.done).toLocaleString()}/${Number(slow.total).toLocaleString()}` : '';
    $('#taskHudSteps').innerHTML =
      `<div class="th-row active"><span class="th-mark">●</span><span>${escapeHtml(t('Current step'))}</span>`
        + `<em>${escapeHtml(m.stageText || t('Preparing'))}</em></div>`
      + `<div class="th-row"><span class="th-mark">○</span><span>${escapeHtml(t('File progress'))}</span>`
        + `<em>${escapeHtml(numText)}</em></div>`
      + (slowDetail
        ? `<div class="th-row"><span class="th-mark">◌</span><span>${escapeHtml(t('Slow step'))}</span>`
          + `<em>${escapeHtml(slowDetail)}</em></div>` : '');
    let foot = '';
    if (isDone) foot = m.message || t('Import completed');
    else if (isBad) foot = m.error || m.message || t('Stopped');
    else foot = [m.message || '', m.speed ? fmtSpeed(m.speed) : '', m.eta ? '~' + fmtEta(m.eta) : '']
      .filter(Boolean).join(' · ');
    $('#taskHudFoot').textContent = foot;
    el.title = [m.stageText || '', numText, foot].filter(Boolean).join(' · ');
    const expanded = !$('#taskHudDetail').classList.contains('hidden');
    $('#taskHudActions').classList.toggle('hidden', !(running && m.stoppable && expanded));

    // 同步右下角「重开入口」的小双环，关闭期间也能一眼看到进度是否还在走
    const chip = $('#taskHudReopen');
    if (chip) {
      chip.classList.toggle('done', isDone);
      chip.classList.toggle('error', isBad);
      const rArc = $('#taskHudReopenArc');
      rArc.classList.toggle('indeterminate', indeterminate);
      rArc.setAttribute('stroke-dashoffset', (100.53 * (1 - (isDone ? 1 : pct))).toFixed(1));
      const rTrack = $('#taskHudReopenLiveTrack');
      const rLive = $('#taskHudReopenLiveArc');
      const rSpin = $('#taskHudReopenSpin');
      rTrack.classList.toggle('hidden', !slow);
      rLive.classList.toggle('hidden', !slow);
      rSpin.classList.toggle('hidden', !(slow && slowPct != null));
      if (slow && slowPct != null) {
        rLive.setAttribute('stroke-dashoffset', (131.95 * (1 - slowPct / 100)).toFixed(1));
      }
      chip.title = [t('Show task progress'), m.stageText || '', numText,
        slowPct != null ? Math.round(slowPct) + '%' : '', foot].filter(Boolean).join(' · ');
    }
  }

  function showTaskHud(m) {
    clearTimeout(hudRuntime.hideTimer);
    renderTaskHud(m);
  }
  function stopHudPoll() {
    if (hudRuntime.poll) { clearInterval(hudRuntime.poll); hudRuntime.poll = null; }
  }

  const IMPORT_PHASE_STEP = { start: 1, scan: 2, preprocess: 3, process: 4, write: 5, done: 5 };
  function importPhaseText(phase, stage, cls) {
    if (cls) {
      const map = { '扫描缩略图': 'Scan thumbnails', '加载模型': 'Load model',
                    '分类中': 'Processing photos', '写入清单': 'Write index', '完成': 'Completed' };
      return t(map[stage] || 'Processing photos');
    }
    const map = { start: 'Preparing', scan: 'Scanning files', preprocess: 'Preprocess',
                  process: 'Processing photos', write: 'Writing index', done: 'Completed' };
    if (phase && map[phase]) return t(map[phase]);
    const s = String(stage || '');
    if (s.includes('扫描')) return t('Scanning files');
    if (s.includes('预处理')) return t('Preprocess');
    if (s.includes('索引')) return t('Writing index');
    return t('Processing photos');
  }
  function slowStepName(name) {
    return t(name === '扫描文件' ? 'Scanning files'
      : name === '预处理' ? 'Preprocess'
      : name === '写入索引' ? 'Writing index'
      : (name || 'Preprocess'));
  }
  function feedImportHud(st, cls) {
    const raw = st.slow;
    const slow = (raw && typeof raw === 'object') ? {
      name: slowStepName(raw.name),
      pct: raw.pct == null ? null : Number(raw.pct),
      done: raw.done, total: raw.total,
    } : null;
    const running = !!st.running || st.state === 'starting' || st.state === 'running';
    const total = Number(st.total) || 0;
    const done = Number(st.done) || 0;
    showTaskHud({
      task: cls ? 'classify' : 'import', state: st.state,
      done: st.state === 'done' ? (total || done) : done, total,
      stageText: importPhaseText(st.phase, st.stage, cls),
      stepNum: cls ? '' : `${IMPORT_PHASE_STEP[st.phase] || 1}/5`,
      slow, speed: st.speed, eta: st.eta, message: st.message || '',
      error: st.state === 'error' ? (st.message || t('Failed')) : '',
      stoppable: running,
    });
  }

  function feedUploadHud(st, uploadingCount = 0, uploadingTotal = 0, extra = {}) {
    const stage = Math.min(4, Math.max(0, Number(st.stage) || 0));
    const total = Math.max(0, Number(st.total) || 0);
    const done = Math.max(0, Number(st.done) || 0);
    const bytesMode = !!extra.bytes && uploadingTotal > 0;
    const transferring = !stage && st.state === 'uploading' && uploadingTotal > 0;
    const cur = st.current || {};
    const liveVideo = stage === 1 && !['done', 'error', 'cancelled'].includes(st.state)
      && cur.pct != null && Number.isFinite(Number(cur.pct));
    const slow = liveVideo ? {
      name: [cur.vno && cur.vtotal ? `#${cur.vno}/${cur.vtotal}` : '', cur.name || ''].filter(Boolean).join(' · '),
      pct: Number(cur.pct),
    } : null;
    let foot = '';
    if (st.state === 'done') {
      const bits = [t('Added {0} photos', st.added || 0)];
      if (st.skipped) bits.push(t('Skipped {0}', st.skipped));
      if (st.failed) bits.push(t('Failed {0}', st.failed));
      foot = bits.join(' · ');
    } else if (st.state === 'error' || st.state === 'cancelled') {
      foot = st.error || t('Upload stopped; temporary files kept for retry');
    } else if (transferring) {
      const bits = [extra.name || '', extra.speed
        ? (extra.speed / 1024 / 1024 >= 1
          ? (extra.speed / 1024 / 1024).toFixed(1) + ' MB/s'
          : Math.round(extra.speed / 1024) + ' KB/s') : ''].filter(Boolean);
      foot = bits.join(' · ') || t('Uploading {0} of {1}', uploadingCount, uploadingTotal);
    } else foot = t('Processing on Windows server');
    const displayDone = (transferring || bytesMode) ? uploadingCount
      : (st.state === 'done' ? (st.added ?? total) : done);
    const displayTotal = (transferring || bytesMode) ? uploadingTotal : total;
    showTaskHud({
      task: 'upload', state: st.state, done: displayDone, total: displayTotal,
      stageText: stage && UPLOAD_STAGES[stage - 1] ? t(UPLOAD_STAGES[stage - 1]) : t('Uploading'),
      stepNum: stage ? `${stage}/4` : '', slow, speed: extra.speed || 0,
      eta: 0, message: foot, error: st.error || '', stoppable: false,
    });
  }

  function feedTranscodeHud(st) {
    const running = !!st.running || st.state === 'starting' || st.state === 'running';
    const cur = st.current || {};
    const slow = running && (cur.pct != null || cur.dur) ? {
      name: cur.name || '', pct: cur.pct == null ? null : Number(cur.pct),
    } : null;
    const phaseText = st.phase === 'image' ? t('Photos')
      : st.phase === 'video' ? t('Videos') : t('Transcode');
    showTaskHud({
      task: 'transcode', state: st.state, done: st.done || 0, total: st.total || 0,
      stageText: phaseText, stepNum: '', slow, speed: st.speed || 0,
      eta: st.eta || 0, message: st.message || '',
      error: st.state === 'error' ? (st.message || t('Failed')) : '',
      stoppable: running,
    });
  }

  function feedBackupHud(st) {
    const running = ['starting', 'running', 'uploading'].includes(st.state);
    const phaseText = st.phase === 'index' ? t('Indexing sources')
      : st.phase === 'manifest' ? t('Reading manifest')
      : st.phase === 'move' ? t('Moving sources')
      : st.phase === 'export' ? t('Exporting backup')
      : t('Verifying');
    // 内环 = 文件进度 done/total，外环 = 当前文件名旋转提示（与上传/压缩共用双环）
    const slow = running ? { name: st.current?.name || '', pct: null } : null;
    showTaskHud({
      task: 'backup', state: st.state, done: st.done || 0, total: st.total || 0,
      pct: st.pct, stageText: phaseText, stepNum: '', slow, speed: 0, eta: 0,
      message: st.message || '', error: st.error || '',
      stoppable: running && !!st.stoppable,
    });
    if (!$('#backupPanel').classList.contains('hidden')) renderBackupStatus(st);
  }

  async function pollTaskHud() {
    if (document.hidden) return;
    const task = hudRuntime.task;
    const url = task === 'upload' ? '/api/admin/upload-status'
      : task === 'transcode' ? '/api/tools/transcode-status'
      : task === 'classify' ? '/api/tools/classify-status'
      : task === 'backup' ? '/api/tools/backup-status'
      : '/api/tools/status';
    try {
      const r = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
      if (r.status === 401) { stopHudPoll(); return; }
      if (!r.ok) return;
      const d = await r.json();
      const st = d.status || {};
      // 新校验刚启动时，状态文件可能仍是上一轮的 100% 终态；只丢弃明显更早的旧任务。
      // 服务端 started 在线程内生成，会略晚于 API 返回的 started，不能按绝对差丢弃。
      if (task === 'backup' && hudRuntime.started
          && (!st.started || Number(st.started) < hudRuntime.started - 2)) {
        if (Date.now() - (hudRuntime.startWait || 0) < 8000) return;
        stopHudPoll(); return;
      }
      const stTerminal = st.state && !['running', 'starting', 'uploading', 'idle'].includes(st.state);
      if (hudRuntime.started && st.started && stTerminal
          && Number(st.started) < hudRuntime.started - 10) {
        // 刚提交任务时状态文件可能仍是上一次的终态：给几秒宽限期等新任务落盘
        if (Date.now() - (hudRuntime.startWait || 0) < 4000) return;
        stopHudPoll(); return;
      }
      if (task === 'upload') feedUploadHud(st);
      else if (task === 'transcode') feedTranscodeHud(st);
      else if (task === 'backup') feedBackupHud(st);
      else feedImportHud(st, task === 'classify');
      const running = !!st.running || (task === 'upload'
        && ['running', 'starting', 'uploading'].includes(st.state));
      // 后台任务刚提交时状态文件可能还是上一轮的 idle/done，必须等 started 对上再判定结束
      const staleStatus = hudRuntime.started && (!st.started
        || (task === 'backup'
          ? Number(st.started) < hudRuntime.started - 10
          : Math.abs(Number(st.started) - hudRuntime.started) > 10));
      if (!running && st.state && !['running', 'starting', 'uploading', 'idle'].includes(st.state)
          && !staleStatus) {
        stopHudPoll();
        try { localStorage.setItem('pa_upload_job', String(st.started || uploadStarted)); } catch (_) {}
        clearTimeout(hudRuntime.hideTimer);
        hudRuntime.hideTimer = setTimeout(() => $('#taskHud').classList.add('hidden'), 6000);
        const started = Number(st.started) || 0;
        if (st.state === 'done' && started && started !== hudRuntime.reloadJob) {
          hudRuntime.reloadJob = started;
          if (task === 'import') importTool.albumStale = true;
          if (task === 'backup') await loadBackupResult();
          else await Promise.all([reloadIndex(), refreshDiskAlbums()]);
        }
      }
    } catch (_) { /* 状态轮询失败不影响相册 */ }
  }

  function startHudPoll(task, started = 0) {
    const sid = Number(started) || 0;
    // 新任务开始才恢复显示；切后台回前台沿用同一个 (task, started)，不覆盖用户的 × 关闭
    if (task !== hudRuntime.task || sid !== hudRuntime.started) {
      hudRuntime.dismissed = false;
      $('#taskHudReopen').classList.add('hidden');
    }
    hudRuntime.task = task;
    hudRuntime.started = sid;
    hudRuntime.startWait = Date.now();
    stopHudPoll();
    if (document.hidden) return;
    hudRuntime.poll = setInterval(pollTaskHud, 700);
    pollTaskHud();
    // 秒级完成的小任务也能尽快拿到终态
    setTimeout(() => { if (hudRuntime.task === task && hudRuntime.started === sid) pollTaskHud(); }, 350);
  }

  async function handleUploadSelection(fileList, folderMode) {
    const files = [...(fileList || [])].filter((f) => UPLOAD_EXT_RE.test(f.name));
    if (!files.length) { toast(t('No supported image or video files')); return; }
    const target = uploadTargetRel();
    const batch = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
    const rows = [];
    for (const f of files) {
      let rel = f.name;
      if (folderMode) {
        const wp = (f.webkitRelativePath || f.name).replace(/\\/g, '/').split('/');
        rel = wp.slice(1).join('/') || f.name;
      }
      rel = rel.replace(/\\/g, '/').replace(/^\/+/, '');
      if (rel && !rel.split('/').some((s) => s === '..' || s === '.')) rows.push({file: f, rel});
    }
    if (!rows.length) return;
    clearTimeout(hudRuntime.hideTimer);
    $('#taskHudDetail').classList.add('hidden');
    const totalBytes = rows.reduce((s, r) => s + (r.file.size || 0), 0);
    let doneBytes = 0;
    let speed = 0;
    let lastBytes = 0;
    let lastT = performance.now();
    const drawTransfer = (loaded, name) => {
      const now = performance.now();
      const dt = Math.max(50, now - lastT);
      const inst = Math.max(0, (doneBytes + loaded - lastBytes) / dt * 1000);
      speed = speed ? speed * 0.7 + inst * 0.3 : inst;
      lastBytes = doneBytes + loaded;
      lastT = now;
      feedUploadHud({stage: 0, state: 'uploading', total: 0, done: 0},
        doneBytes + loaded, totalBytes, {bytes: true, name, speed});
    };
    drawTransfer(0, rows[0].file.name);
    const postOne = (r, onProgress) => new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/admin/upload-file?batch=' + encodeURIComponent(batch)
        + '&rel=' + encodeURIComponent(r.rel), true);
      xhr.withCredentials = true;
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded); };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) { resolve(); return; }
        let msg = '';
        try { msg = JSON.parse(xhr.responseText).error || ''; } catch (_) {}
        reject(new Error(msg || ('HTTP ' + xhr.status)));
      };
      xhr.onerror = () => reject(new Error('Network error'));
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.send(r.file);
    });
    let okCount = 0;
    for (const r of rows) {
      let loaded = 0;
      try {
        await postOne(r, (n) => { loaded = n; drawTransfer(n, r.file.name); });
        okCount++;
      } catch (err) {
        toast(err.message || t('Upload failed; please retry'), 'error');
      }
      doneBytes += r.file.size || 0;
      drawTransfer(0, rows[Math.min(okCount, rows.length - 1)].file.name);
    }
    if (!okCount) {
      feedUploadHud({stage: 0, state: 'error', total: 0, done: 0,
        error: t('Upload failed; please retry')});
      $('#taskHudDetail').classList.add('hidden');
      return;
    }
    try {
      const res = await fetch('/api/admin/upload-start', {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({batch, target,
          workers: Math.max(1, Math.min(cmpCores(),
            Number($('#cmpWorkers')?.value) || cmpDefaultWorkers()))}),
      });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.error || 'start failed');
      uploadStarted = Number(d.started) || 0;
      try { localStorage.setItem('pa_upload_job', String(uploadStarted)); } catch (_) {}
      feedUploadHud({stage: 1, state: 'running', total: d.total || okCount, done: 0});
      startHudPoll('upload', uploadStarted);
    } catch (err) {
      feedUploadHud({stage: 0, state: 'error', total: 0, done: 0, error: err.message});
    }
  }

  // 页面重开时恢复上次任务的回显（导入/分类/压缩/上传通用），绝不因历史 done 再次重载索引。
  async function restoreHud() {
    if (state.adminEnabled && !state.admin) return;
    if (!state.uploadEnabled && !importTool.cap?.enabled) return;
    let job = Number(localStorage.getItem('pa_upload_job') || 0);
    let task = 'upload';
    const clsJob = myLastClsJob(), transJob = myLastJob();
    const now = Date.now() / 1000;
    // 优先认领仍在运行的最近一个任务；否则回显上次结果。
    const tryStatus = async (kind, url) => {
      try {
        const r = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
        if (!r.ok) return null;
        const d = await r.json();
        return (d.status && d.status.started) ? d.status : null;
      } catch (_) { return null; }
    };
    const candidates = [];
    if (importTool.cap?.enabled && !classifyTask()) {
      const st = await tryStatus('import', '/api/tools/status');
      if (st) candidates.push({ task: 'import', st });
    }
    if (clsJob?.started) {
      const st = await tryStatus('classify', '/api/tools/classify-status');
      if (st) candidates.push({ task: 'classify', st });
    }
    if (transJob?.started) {
      const st = await tryStatus('transcode', '/api/tools/transcode-status');
      if (st) candidates.push({ task: 'transcode', st });
    }
    if (job) {
      const st = await tryStatus('upload', '/api/admin/upload-status');
      if (st) candidates.push({ task: 'upload', st });
    }
    const bkSt = await tryStatus('backup', '/api/tools/backup-status');
    if (bkSt) candidates.push({ task: 'backup', st: bkSt });
    const fresh = candidates.filter((c) => c.st.running || ['running', 'starting'].includes(c.st.state));
    if (fresh.length) {
      fresh.sort((a, b) => Number(b.st.started || 0) - Number(a.st.started || 0));
      const pick = fresh[0];
      startHudPoll(pick.task, Number(pick.st.started) || 0);
      return;
    }
    // 没有在跑的任务：只回显本浏览器最近一次的结果，不发常驻轮询。
    const recent = candidates.filter((c) => {
      const s = Number(c.st.started || 0);
      if (!s || now - s > 3600) return false;
      if (c.task === 'classify') return isMyClsJob(c.st);
      if (c.task === 'transcode') return isMyLastJob(c.st);
      return true;
    }).sort((a, b) => Number(b.st.started || 0) - Number(a.st.started || 0));
    if (!recent.length) return;
    const pick = recent[0];
    if (pick.task === 'upload') {
      uploadStarted = job;
      feedUploadHud(pick.st);
    } else if (pick.task === 'import') feedImportHud(pick.st, false);
    else if (pick.task === 'classify') feedImportHud(pick.st, true);
    else if (pick.task === 'backup') feedBackupHud(pick.st);
    else feedTranscodeHud(pick.st);
    hudRuntime.hideTimer = setTimeout(() => $('#taskHud').classList.add('hidden'), 6000);
  }

  function openImport() {
    stage.classList.add('hidden');
    $('#selBar').classList.add('hidden');
    document.body.classList.remove('sel-on');
    $('#zoomTools').classList.add('hidden');
    capTools.classList.add('hidden');
    capToggle.disabled = true;
    importPanel.classList.remove('hidden');
    counter.textContent = t("Album Generator Tool");
    $('#impActionMsg').hidden = true;
    applyImportTask(false);
    renderImportNotice();
  }

  function closeImport() {
    importPanel.classList.add('hidden');
    if (importTool.timer) { clearInterval(importTool.timer); importTool.timer = null; }
    importTool.pollMs = 0;
  }

  // 批量压缩转码工具：服务端本机运行 media_transcode.py，前端只负责参数与进度展示。
  function openCompress() {
    stage.classList.add('hidden');
    $('#selBar').classList.add('hidden');
    document.body.classList.remove('sel-on');
    $('#zoomTools').classList.add('hidden');
    capTools.classList.add('hidden');
    capToggle.disabled = true;
    // 从备份二级面板切到别的工具再回来时，先复位到压缩主面板，避免两个标题叠在一起
    stopBkPoll();
    compressPanel.classList.remove('backup-open');
    $('#backupPanel').classList.add('hidden');
    $('#compressMain').classList.remove('hidden');
    compressPanel.classList.remove('hidden');
    counter.textContent = t("Batch Compress & Transcode Tool");
    // 输出目录默认服务端相册目录；用户手动改过就保留，不每次进入都覆盖。
    const applyAlbumDir = (cap) => {
      if (!cap?.source) return;
      transcodeCfg.cap = cap;
      if (!$('#cmpTarget').value.trim()) $('#cmpTarget').value = cap.source;
    };
    if (transcodeCfg.cap) applyAlbumDir(transcodeCfg.cap);
    else {
      fetch('/api/tools/capabilities', { credentials: 'same-origin' })
        .then(r => r.json()).then(applyAlbumDir).catch(() => {});
    }
    if (!transcodeCfg.ready) loadTranscodeConfig();
    else { applyVideoQuality(); applyEncodingSpeed(); }
    // 每次进入工具页都先清空显示；只有本次会话启动过任务才保留结果。
    if (!transTool.live) resetTransDisplay();
    // 进入页面只拉一次；只有发现任务仍在跑才由它启动轮询。
    refreshTransStatus();
    // 再查一次历史：重开页面时用记住的目标目录认领结果（claim），
    // 否则按当前目标框查；有已完成记录就展示最后一次。
    const last = myLastJob();
    checkTargetHistory(last && last.dst ? last.dst : $('#cmpTarget').value.trim(),
      { claim: !!(last && last.dst) });
  }

  function closeCompress() {
    stopBkPoll();
    compressPanel.classList.remove('backup-open');
    $('#backupPanel').classList.add('hidden');
    $('#compressMain').classList.remove('hidden');
    compressPanel.classList.add('hidden');
    $('#dirModal').classList.add('hidden');
    setTransPoll(0);
  }

  // ---------- 备份校验与恢复（批量压缩工具页内二级面板） ----------
  async function bkApi(path, body) {
    const opt = { credentials: 'same-origin', cache: 'no-store' };
    if (body !== undefined) {
      opt.method = 'POST';
      opt.headers = { 'Content-Type': 'application/json' };
      opt.body = JSON.stringify(body);
    }
    const r = await fetch(path, opt);
    let d = {};
    try { d = await r.json(); } catch (_) {}
    if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`);
    return d;
  }

  function bkSetMsg(text, bad = false) {
    const el = $('#bkMsg');
    el.textContent = text || '';
    el.hidden = !text;
    el.classList.toggle('bk-bad', !!bad);
  }
  function bkExportMsg(text, bad = false) {
    const el = $('#bkExportMsg');
    el.textContent = text || '';
    el.hidden = !text;
    el.classList.toggle('bk-bad', !!bad);
  }
  function bkBadge(text, cls) {
    const el = $('#bkBadge');
    el.textContent = text;
    el.className = 'imp-badge ' + (cls || 'idle');
  }
  function bkStageText(st) {
    if (st.phase === 'index') return t('Indexing sources');
    if (st.phase === 'manifest') return t('Reading manifest');
    if (st.phase === 'move') return t('Moving sources');
    if (st.phase === 'export') return t('Exporting backup');
    if (st.state === 'running' || st.state === 'starting') return t('Verifying');
    if (st.state === 'done') return t('Verification completed');
    return t('Idle');
  }

  function renderBackupStatus(st) {
    st = st || { state: 'idle' };
    // 旧任务终态不能覆盖新一轮校验的进度（服务端线程 started 略晚于 API 返回值，属正常）
    if (bkRuntime.started && Number(st.started)
        && Number(st.started) < bkRuntime.started - 2) return;
    bkRuntime.status = st;
    const running = ['starting', 'running', 'uploading'].includes(st.state);
    const counts = st.counts || {};
    const done = Number(st.done) || 0, total = Number(st.total) || 0;
    $('#bkStage').textContent = bkStageText(st);
    $('#bkDone').textContent = total ? `${done.toLocaleString()} / ${total.toLocaleString()}`
      : (st.state === 'done' ? '100%'
        : (running && st.pct != null ? Math.round(st.pct) + '%' : '0 / 0'));
    $('#bkExact').textContent = (counts.EXACT || 0).toLocaleString();
    $('#bkMatched').textContent = (counts.MATCHED || 0).toLocaleString();
    $('#bkErrStat').textContent = ((counts.MISSING || 0) + (counts.AMBIGUOUS || 0)
      + (counts.CONFLICT || 0) + (counts.INVALID || 0)).toLocaleString();
    const pct = st.state === 'done' ? 100
      : (st.pct != null ? Math.min(100, Math.max(0, Number(st.pct)))
        : (total ? Math.min(100, done / total * 100) : 0));
    $('#bkBar').style.width = pct.toFixed(1) + '%';
    $('#bkDetail').textContent = st.message || (st.state === 'idle' ? t('Waiting for verification...') : '');
    $('#bkCurrent').textContent = st.current?.name || '';
    const t0 = Number(st.started) || 0;
    const t1 = Number(st.finished) || (running ? Date.now() / 1000 : 0);
    const elapsedText = t0 && t1 ? fmtEta(Math.max(0, t1 - t0)) : '';
    $('#bkElapsed').textContent = elapsedText || '—';
    $('#bkScan').disabled = running;
    $('#bkCancel').disabled = !running;
    // 完成徽标附带完成时刻（日期 + 时间），方便判断是否需要再校验一次
    const finishText = fmtStamp(st.finished);
    const badgeText = running ? t('Running')
      : (st.state === 'done' ? (finishText ? `${t('Done')} · ${finishText}` : t('Done'))
        : (st.state === 'error' ? t('Failed') : t('Ready')));
    bkBadge(badgeText,
      running ? 'busy' : (st.state === 'done' ? 'done' : (st.state === 'error' ? 'fail' : 'idle')));
    if (st.error) bkSetMsg(st.error, true);
  }

  function renderBackupRows(res) {
    const moves = res.moves || [], errors = res.errors || [];
    $('#bkMoveCount').textContent = (res.move_total ?? moves.length).toLocaleString();
    $('#bkErrCount').textContent = (res.error_total ?? errors.length).toLocaleString();
    const moveHost = $('#bkMoveRows');
    if (!moves.length) {
      moveHost.innerHTML = `<div class="imp-empty">${escapeHtml(t('No files need moving'))}</div>`;
    } else {
      moveHost.innerHTML = moves.map((m, i) =>
        `<div class="bk-row${m.conflict ? ' err' : ''}">` +
        `<span class="bk-check"><input type="checkbox" class="bk-move-chk" data-i="${i}" ${(m.conflict || m.moved) ? 'disabled' : 'checked'}></span>` +
        `<span title="${escapeHtml(m.source_rel)}">${escapeHtml(m.source_rel)}</span>` +
        `<span title="${escapeHtml(m.target_rel)}">${escapeHtml(m.target_rel)}</span>` +
        `<span title="${escapeHtml(m.basis)}">${m.moved ? `<b class="bk-yes">${escapeHtml(t('Moved'))}</b> · ` : ''}${escapeHtml(m.basis)}</span>` +
        `<span class="${m.target_exists ? 'bk-no' : 'bk-yes'}">${m.target_exists ? t('Yes') : t('No')}</span>` +
        `<span class="${m.conflict ? 'bk-no' : ''}">${m.conflict ? t('Yes') : t('No')}</span>` +
        `</div>`).join('') +
        (res.move_total > moves.length
          ? `<div class="bk-row"><span></span><span class="bk-hint" style="grid-column:2/-1">${escapeHtml(t('Showing first {0} of {1}', moves.length, res.move_total))}</span></div>`
          : '');
    }
    const errHost = $('#bkErrRows');
    if (!errors.length) {
      errHost.innerHTML = `<div class="imp-empty">${escapeHtml(t('No errors'))}</div>`;
    } else {
      errHost.innerHTML = errors.map((e) =>
        `<div class="bk-row err">` +
        `<span title="${escapeHtml(e.album_rel)}">${escapeHtml(e.album_rel)}</span>` +
        `<span class="bk-st">${escapeHtml(e.status)}</span>` +
        `<span title="${escapeHtml(e.detail)}">${escapeHtml(e.detail)}</span>` +
        `</div>`).join('') +
        (res.error_total > errors.length
          ? `<div class="bk-row"><span class="bk-hint" style="grid-column:1/-1">${escapeHtml(t('Showing first {0} of {1}', errors.length, res.error_total))}</span></div>`
          : '');
    }
    updateBkMoveButton();
    $('#bkExport').disabled = !res.stats || !res.stats.album_files;
    const zip = res.backup_zip;
    const dl = $('#bkDownload');
    if (zip) {
      dl.classList.remove('hidden');
      dl.href = '/api/tools/backup-download?name=' + encodeURIComponent(zip);
    } else dl.classList.add('hidden');
  }

  function updateBkMoveButton() {
    const enabled = document.querySelectorAll('.bk-move-chk:not(:disabled)');
    const checked = document.querySelectorAll('.bk-move-chk:not(:disabled):checked').length;
    $('#bkMoveConfirm').disabled = !checked || bkRuntime.busy;
    $('#bkSelectAll').checked = enabled.length > 0 && checked === enabled.length;
  }

  function clearBackupLists(msg) {
    const empty = `<div class="imp-empty">${escapeHtml(msg || t('Waiting for verification...'))}</div>`;
    $('#bkMoveRows').innerHTML = empty;
    $('#bkErrRows').innerHTML = empty;
    $('#bkMoveCount').textContent = '0';
    $('#bkErrCount').textContent = '0';
    $('#bkExact').textContent = '0';
    $('#bkMatched').textContent = '0';
    $('#bkErrStat').textContent = '0';
    $('#bkBar').style.width = '0%';
    $('#bkMoveConfirm').disabled = true;
    $('#bkExport').disabled = true;
    $('#bkDownload').classList.add('hidden');
    $('#bkMoveMsg').textContent = '';
    $('#bkExportMsg').textContent = '';
    bkRuntime.result = null;
  }

  async function loadBackupResult() {
    try {
      const res = await bkApi('/api/tools/backup-result');
      // 新一轮校验已启动：忽略磁盘上上一轮的结果，避免旧列表回灌
      if (bkRuntime.started && Number(res.started) && Number(res.started) < bkRuntime.started - 2) return;
      bkRuntime.result = res;
      renderBackupRows(res);
    } catch (_) { /* 忽略瞬时轮询失败 */ }
  }

  function stopBkPoll() {
    if (bkRuntime.poll) { clearInterval(bkRuntime.poll); bkRuntime.poll = null; }
  }

  // 面板独立轮询：即使右下角 HUD 轮询被中断，面板也一定收敛到服务端终态
  async function pollBackupPanel() {
    if ($('#backupPanel').classList.contains('hidden')) { stopBkPoll(); return; }
    try {
      const d = await bkApi('/api/tools/backup-status');
      const st = d.status || {};
      if (bkRuntime.started && Number(st.started)
          && Number(st.started) < bkRuntime.started - 2) return;
      renderBackupStatus(st);
      const running = ['starting', 'running', 'uploading'].includes(st.state);
      if (!running) {
        stopBkPoll();
        await loadBackupResult();
      }
    } catch (_) { /* 保持轮询，下一次重试 */ }
  }

  function startBkPoll() {
    stopBkPoll();
    pollBackupPanel();
    bkRuntime.poll = setInterval(pollBackupPanel, 700);
  }

  function openBackupPanel() {
    openCompress();
    compressPanel.classList.add('backup-open');
    $('#compressMain').classList.add('hidden');
    $('#backupPanel').classList.remove('hidden');
    counter.textContent = t('Backup Verification & Restore');
    if (!$('#bkAlbum').value.trim()) $('#bkAlbum').value = $('#cmpTarget').value.trim();
    // 始终以服务端最新状态为准，不复用可能过期的内存 running 快照
    (async () => {
      try {
        const d = await bkApi('/api/tools/backup-status');
        const st = d.status || {};
        if (bkRuntime.started && Number(st.started)
            && Number(st.started) < bkRuntime.started - 2) return;
        const running = ['starting', 'running', 'uploading'].includes(st.state);
        if (running) {
          clearBackupLists(t('Verifying'));
          renderBackupStatus(st);
          startBkPoll();
        } else {
          stopBkPoll();
          loadBackupResult();
          renderBackupStatus(st);
        }
      } catch (_) { /* 保留当前显示 */ }
    })();
  }

  function closeBackupPanel() {
    stopBkPoll();
    compressPanel.classList.remove('backup-open');
    $('#backupPanel').classList.add('hidden');
    $('#compressMain').classList.remove('hidden');
    counter.textContent = t('Batch Compress & Transcode Tool');
  }

  async function startBackupScan() {
    const source = $('#bkSource').value.trim();
    if (!source) { bkSetMsg(t('Please select the RAW source folder'), true); return; }
    // 先占住时间戳，防止轮询/重开面板时把磁盘上的上一轮结果重新填回列表
    bkRuntime.started = Date.now() / 1000;
    clearBackupLists(t('Verifying'));
    bkSetMsg('');
    bkExportMsg('');
    $('#bkScan').disabled = true;
    try {
      const d = await bkApi('/api/tools/backup-scan',
        { source, quick: !!$('#bkQuick')?.checked });
      bkRuntime.started = d.started;
      rememberRawSourceUi(d.source || source);
      bkSetMsg(t('Verification started'));
      startHudPoll('backup', d.started);
      renderBackupStatus({ state: 'starting', phase: 'index', done: 0, total: 0, pct: 0,
        started: d.started, message: t('Indexing sources'), stoppable: true });
      startBkPoll();
    } catch (e) {
      bkSetMsg(e.message, true);
      $('#bkScan').disabled = false;
    }
  }

  async function stopBackupScan() {
    try { await bkApi('/api/tools/backup-cancel', {}); }
    catch (e) { bkSetMsg(e.message, true); }
  }

  async function confirmBackupMove() {
    const res = bkRuntime.result;
    if (!res || !res.moves) return;
    const picked = [...document.querySelectorAll('.bk-move-chk:checked')]
      .map((el) => res.moves[Number(el.dataset.i)])
      .filter(Boolean);
    if (!picked.length) return;
    if (picked.some((m) => m.conflict)) {
      bkSetMsg(t('Conflicting paths cannot be moved'), true);
      return;
    }
    // 与删除垃圾桶共用同一套确认弹框
    if (!await askConfirm({
      title: t('Move {0} source files?', picked.length),
      message: t('Selected files will be moved into the RAW source folder. An undo log will be saved in .albumdata.'),
      okText: t('Move files'),
      icon: '#i-folder', danger: true,
    })) return;
    $('#bkMoveMsg').textContent = '';
    bkRuntime.busy = true;
    updateBkMoveButton();
    $('#bkMoveMsg').textContent = t('Checking before move...');
    try {
      const out = await bkApi('/api/tools/backup-move', {
        moves: picked.map((m) => ({ source_rel: m.source_rel, target_rel: m.target_rel })),
      });
      $('#bkMoveMsg').textContent = t('Moved {0} files (undo: {1})', out.moved, out.undo || '-');
      bkSetMsg(t('Moved {0} source files', out.moved));
      await loadBackupResult();
      // 移动完成后直接生成最新 photo_list 与文本备份包
      await exportBackup();
    } catch (e) {
      $('#bkMoveMsg').textContent = '';
      bkSetMsg(e.message, true);
    } finally {
      bkRuntime.busy = false;
      updateBkMoveButton();
    }
  }

  async function exportBackup() {
    bkExportMsg('');
    try {
      const out = await bkApi('/api/tools/backup-export', {});
      bkExportMsg(t('Backup ready: {0}', out.name));
      await loadBackupResult();
    } catch (e) {
      bkExportMsg(e.message, true);
    }
  }

  // 压缩质量参数：名字与默认值全部来自 tools.json（经 /api/tools/transcode-config）。
  const transcodeCfg = { modes: new Map(), speedModes: new Map(), imageTools: new Map(), ready: false, cap: null, detectedEncoder: 'cpu', photoList: null };
  const ENCODER_LABELS = {
    auto: t("Auto Detect"), cpu: 'CPU (libx265)', qsv: 'Intel QSV',
    nvenc: 'NVIDIA NVENC', vcn: 'AMD VCN',
  };
  // 接口不可用时的静态兜底（与 tools.json 的 speed_map 一致），保证演示页也能显示映射。
  const FALLBACK_SPEED_MODES = {
    cpu:   { speedParam: '-preset',  speedDefault: 'medium',  speedMap: { fast: 'fast', normal: 'medium', slow: 'slow' } },
    qsv:   { speedParam: '-preset',  speedDefault: 'slower',  speedMap: { fast: 'fast', normal: 'medium', slow: 'slower' } },
    vcn:   { speedParam: '-quality', speedDefault: 'quality', speedMap: { fast: 'speed', normal: 'balanced', slow: 'quality' } },
    nvenc: { speedParam: '-preset',  speedDefault: 'p4',      speedMap: { fast: 'p2', normal: 'p4', slow: 'p6' } },
  };

  function applyEncodingSpeed() {
    const sel = $('#cmpEncoder'), speedSel = $('#cmpSpeed');
    if (!sel || !speedSel) return;
    let id = sel.value || 'auto';
    if (id === 'auto') id = transcodeCfg.detectedEncoder || 'cpu';
    let spec = transcodeCfg.speedModes.get(id);
    if (!spec) spec = FALLBACK_SPEED_MODES[id] || FALLBACK_SPEED_MODES.cpu;
    const map = spec.speedMap || {};
    // 自动检测统一使用 medium（各编码器 speed_map.normal），手动选择仍显示模板默认值。
    const def = (sel.value === 'auto' && map.normal) ? map.normal : (spec.speedDefault || '');
    const prev = speedSel.value;
    const opts = [['', '默认' + (def ? '(' + def + ')' : '')]];
    for (const k of ['fast', 'normal', 'slow']) {
      if (map[k]) opts.push([k, k + '(' + map[k] + ')']);
    }
    speedSel.innerHTML = opts.map(([v, label]) =>
      `<option value="${v}">${label}</option>`).join('');
    if (opts.some(([v]) => v === prev)) speedSel.value = prev;
  }

  function applyVideoQuality() {
    const sel = $('#cmpEncoder');
    const input = $('#cmpVideoQ');
    const label = $('#cmpVideoQLabel');
    if (!sel || !input || !label) return;
    let id = sel.value || 'auto';
    if (id === 'auto') id = transcodeCfg.detectedEncoder || 'cpu'; // auto 跟随实测最快编码器
    const q = transcodeCfg.modes.get(id);
    const name = q?.name || 'CRF';
    label.textContent = t("Video") + " " + name;
    input.value = q?.default ?? 23;
    // 不同参数的合法区间不同，按配置名给合理边界，不写死在模式选择里。
    if (name === 'CRF' || name === 'QP' || name === 'CQ') {
      input.min = '0'; input.max = '51';
    } else if (name === 'QUALITY') {
      input.min = '1'; input.max = '51';
    } else {
      input.removeAttribute('min'); input.removeAttribute('max');
    }
  }

  // RAW 源目录最初为空；执行过压缩或备份校验后由服务端写入 config.json，
  // 与相册目录一样从 /api/tools/capabilities 下发给压缩页与备份校验页，保持上次使用的目录。
  function applyRawSourceDefault(raw) {
    const val = (raw || '').trim();
    if (!val) return;
    for (const sel of ['#cmpSource', '#bkSource']) {
      const el = $(sel);
      if (el && !el.value.trim()) el.value = val;
    }
  }
  function rememberRawSourceUi(raw) {
    const val = (raw || '').trim();
    if (!val) return;
    const prevRaw = transcodeCfg.cap?.rawSource;
    if (transcodeCfg.cap) transcodeCfg.cap.rawSource = val;
    for (const sel of ['#cmpSource', '#bkSource']) {
      const el = $(sel);
      if (el && (!el.value.trim() || (prevRaw && el.value.trim() === prevRaw))) el.value = val;
    }
  }

  async function loadTranscodeConfig() {
    try {
      const [cfgRes, capRes] = await Promise.all([
        fetch('/api/tools/transcode-config', { credentials: 'same-origin' }),
        fetch('/api/tools/capabilities', { credentials: 'same-origin' }),
      ]);
      const d = await cfgRes.json();
      try { transcodeCfg.cap = await capRes.json(); } catch (_) {}
      transcodeCfg.photoList = d.photoList || null;
      renderPhotoListHint();
      if (transcodeCfg.cap?.source && !$('#cmpTarget').value.trim()) {
        $('#cmpTarget').value = transcodeCfg.cap.source;
      }
      applyRawSourceDefault(transcodeCfg.cap?.rawSource);
      if (!d.ok) return;
      transcodeCfg.modes = new Map((d.videoModes || []).map(m => [m.id, m.quality]));
      transcodeCfg.speedModes = new Map((d.videoModes || []).map(m => [m.id, m]));
      transcodeCfg.imageTools = new Map((d.imageTools || []).map(t => [t.name, t]));
      transcodeCfg.detectedEncoder = d.detectedEncoder || 'cpu';
      transcodeCfg.ready = true;
      const sel = $('#cmpEncoder');
      if (sel && sel.options.length) {
        const det = transcodeCfg.detectedEncoder;
        sel.options[0].textContent = t('Auto Detect') + ' (' + (ENCODER_LABELS[det] || det.toUpperCase()) + ')';
      }
      // 用配置里的模式重建选项（保留自动检测作为第一项）。
      const known = new Set(sel ? Array.from(sel.options).map(o => o.value) : []);
      for (const [id] of transcodeCfg.modes) {
        if (id !== 'auto' && !known.has(id) && sel) {
          const opt = document.createElement('option');
          opt.value = id; opt.textContent = ENCODER_LABELS[id] || id;
          sel.appendChild(opt);
        }
      }
      const toolFields = { avifenc: ['#cmpAvifQLabel', '#cmpAvifQ'], magick: ['#cmpMagickQLabel', '#cmpMagickQ'] };
      for (const [name, [labelSel, inputSel]] of Object.entries(toolFields)) {
        const tool = transcodeCfg.imageTools.get(name);
        if (!tool) continue;
        const label = $(labelSel), input = $(inputSel);
        if (label && tool.quality?.name) label.textContent = name + " " + t("Quality (") + tool.quality.name + ')';
        if (input && tool.quality?.default != null) input.value = tool.quality.default;
      }
      applyVideoQuality();
      applyEncodingSpeed();
    } catch (_) {
      // 接口不可用时保留 HTML 里的静态默认值，并填充映射兜底，不影响演示。
      applyEncodingSpeed();
    }
  }

  // ---- 批量压缩转码：启动 / 轮询 / 渲染 ----
  const transTool = { timer: null, pollMs: 0, status: null, events: [], files: [], notes: [], live: false, seen: false };

  // 记住本浏览器启动过的最后一个任务。任务在服务端独立进程里跑，关页面不会中断；
  // 重开页面时用 started 时间戳认出「自己的上次任务」，把已完成的结果回显出来。
  // 不认陌生任务，避免把别处启动的旧结果当成自己的数据显示。
  const TRANS_JOB_KEY = 'pa_trans_job';
  function rememberTransJob(started, source, dst) {
    try {
      localStorage.setItem(TRANS_JOB_KEY,
        JSON.stringify({ started: Number(started) || 0, source: source || '', dst: dst || '' }));
    } catch (_) { /* 隐私模式下不记忆，不影响运行 */ }
  }
  function myLastJob() {
    try { return JSON.parse(localStorage.getItem(TRANS_JOB_KEY) || 'null'); }
    catch (_) { return null; }
  }
  function isMyLastJob(st) {
    if (!st || !st.started) return false;
    try {
      const j = myLastJob();
      if (!j || !j.started) return false;
      // 服务端落 starting 的时间与脚本快照的 started 相差不到 1 秒，留 10 秒余量。
      return Math.abs(Number(st.started) - Number(j.started)) <= 10;
    } catch (_) { return false; }
  }

  // 按类型聚合文件事件，算出图片/视频各自的真实压缩率（文件事件带 kind/src_bytes/out_bytes）。
  function kindAgg(files, kind) {
    let src = 0, out = 0, n = 0;
    for (const f of (files || [])) {
      if (f.kind !== kind || !f.ok) continue;
      n += 1;
      src += Number(f.src_bytes) || 0;
      out += Number(f.out_bytes) || 0;
    }
    return { n, src, out, ratio: src > 0 ? (1 - out / src) * 100 : 0 };
  }

  function cmpEta(sec) {
    if (!sec || sec <= 0) return t("Near completion");
    sec = Math.round(sec);
    if (sec < 60) return t("{0} sec", sec);
    const m = Math.floor(sec / 60), s = sec % 60;
    return s ? t("{0} min {1} sec", m, s) : t("{0} min", m);
  }

  function setTransPoll(ms) {
    if (transTool.timer) { clearInterval(transTool.timer); transTool.timer = null; }
    transTool.pollMs = ms > 0 ? ms : 0;
    // 空闲、离开面板或页面切后台都不轮询，避免无意义的 401 请求。
    if (ms > 0 && !compressPanel.classList.contains('hidden') && !document.hidden) {
      transTool.timer = setInterval(refreshTransStatus, ms);
    }
  }

  function cmpBadge(state, text) {
    const b = $('#cmpBadge');
    b.className = 'imp-badge ' + (state || 'idle');
    b.textContent = text;
  }

  function renderTransDetail(events, notes) {
    const box = $('#cmpLiveRows');
    const cmdBox = $('#cmpCmdBox'), cmdLog = $('#cmpCmdLog');
    notes = notes || (events || []).filter(e => e.type === 'note').slice(-200);
    if (cmdBox && cmdLog) {
      cmdBox.classList.toggle('hidden', !notes.length);
      cmdLog.textContent = notes.map(e => e.text || '').join('\n');
    }
    if (!events || !events.length) {
      $('#cmpDemoRows').classList.add('hidden');
      $('#cmpRowsCount').textContent = t("Waiting to start");
      box.innerHTML = `<div class="imp-empty">${t("Waiting to start...")}</div>`;
      return;
    }
    $('#cmpDemoRows').classList.add('hidden');
    $('#cmpRowsCount').textContent = t("Last {0} entries - per-file ratio", events.length);
    const rows = events.filter(e => e.type === 'file').slice().reverse();
    box.innerHTML = rows.map(e => {
      const st = e.cancelled ? ['warn', t("Interrupted")] : e.ok ? ['done', t("Done")] : ['fail', t("Failed")];
      const ratio = e.ok && e.src_bytes
        ? `<span class="ratio ${e.ratio >= 70 ? 'good' : e.ratio >= 40 ? 'mid' : 'low'}">${e.ratio.toFixed(1)}%</span>`
        : '<span class="ratio low">—</span>';
      return `<div class="cmp-row"><span class="st ${st[0]}">${st[1]}</span>` +
        `<span class="name" title="${escapeHtml(e.name)}">${escapeHtml(e.name)}</span>` +
        `<span>${t(e.kind === 'image' ? "Image" : "Video")}</span>` +
        `<span>${fmtSize(e.src_bytes) || '—'}</span>` +
        `<span>${e.ok ? fmtSize(e.out_bytes) : '—'}</span>` +
        ratio + `<span>${e.ok ? fmtSize(e.saved) : '—'}</span>` +
        `<span>${escapeHtml(e.tool || '—')}</span>` +
        `<span>${Number(e.elapsed || 0).toFixed(1)}s</span></div>`;
    }).join('');
  }

  function resetTransDisplay() {
    transTool.status = null;
    transTool.events = [];
    transTool.files = [];
    transTool.notes = [];
    cmpBadge('idle', t("Ready"));
    $('#cmpStatDone').textContent = '0';
    $('#cmpStatTotal').textContent = '0';
    $('#cmpStatOk').textContent = '0 / 0';
    $('#cmpStatRatio').textContent = '—';
    $('#cmpStatSrc').textContent = '—';
    $('#cmpStatOut').textContent = '—';
    $('#cmpStatSaved').textContent = '—';
    $('#cmpStatSpeed').textContent = '—';
    $('#cmpStatEta').textContent = '—';
    $('#cmpElapsed').textContent = t("Elapsed 0 sec");
    $('#cmpPhaseImage').className = 'cmp-phase';
    $('#cmpImageState').textContent = t("Waiting");
    $('#cmpImageBar').style.width = '0%';
    $('#cmpImageCount').textContent = t("0 / 0 photos");
    $('#cmpPhaseVideo').className = 'cmp-phase';
    $('#cmpVideoState').textContent = t("Waiting");
    $('#cmpVideoBar').style.width = '0%';
    $('#cmpVideoOverallText').textContent = t("0 / 0 videos - overall progress");
    $('#cmpVideoETA').textContent = '—';
    $('#cmpCurrentBox').classList.add('hidden');
    $('#cmpSumRatio').innerHTML = '0<span>%</span>';
    $('#cmpSumSrc').textContent = '—';
    $('#cmpSumOut').textContent = '—';
    $('#cmpSumOutBar').style.width = '0%';
    if ($('#cmpSumRatioBar')) $('#cmpSumRatioBar').textContent = '0%';
    $('#cmpSumImageText').textContent = t("0 photos - images total");
    $('#cmpSumVideoText').textContent = t("0 videos - videos total");
    $('#cmpSumImageRatio').textContent = '—';
    $('#cmpSumImageRatio').className = '';
    $('#cmpSumVideoRatio').textContent = '—';
    $('#cmpSumVideoRatio').className = '';
    $('#cmpWorkers').disabled = false;
    $('#cmpAvifQ').disabled = false;
    $('#cmpMagickQ').disabled = false;
    $('#cmpShowDetails').disabled = false;
    $('#cmpSkipExisting').disabled = false;
    const cap = transcodeCfg.cap;
    $('#cmpStart').disabled = !!(cap && cap.adminEnabled && !state.admin);
    $('#cmpStop').disabled = true;
    renderTransDetail([], []);
  }

  function renderTransStatus() {
    const s = transTool.status;
    if (!s) return;
    const running = !!s.running;
    // 运行中始终允许点「停止」：页面刷新、重开面板或从历史认领后台任务时，
    // 不能因为初始禁用状态而把用户锁在任务外面（#cmpStop 只在点过停止后才禁用）。
    $('#cmpStop').disabled = !running;
    $('#cmpStart').disabled = running || !!(transcodeCfg.cap && transcodeCfg.cap.adminEnabled && !state.admin);
    const pct = s.total ? Math.min(100, s.done / s.total * 100) : 0;
    $('#cmpStatDone').textContent = s.done || 0;
    $('#cmpStatTotal').textContent = s.total || 0;
    $('#cmpStatOk').textContent = `${s.success || 0} / ${s.failed || 0}`;
    $('#cmpStatRatio').textContent = (s.ratio || 0).toFixed(1) + '%';
    $('#cmpStatSrc').textContent = fmtSize(s.src_bytes) || '—';
    $('#cmpStatOut').textContent = fmtSize(s.out_bytes) || '—';
    $('#cmpStatSaved').textContent = fmtSize(s.saved) || '—';
    $('#cmpStatSpeed').textContent = (s.speed || 0).toFixed(1) + " " + t("files/s");
    $('#cmpStatEta').textContent = running ? cmpEta(s.eta) : '—';
    $('#cmpElapsed').textContent = t("Elapsed {0}", cmpEta(s.elapsed));

    // 阶段 1：图片只有整体进度条
    const ip = s.phase === 'image' && running ? t("In Progress") :
      ((s.images && s.done >= s.images) || ['video', 'done'].includes(s.phase)) ? t("Completed") : t("Waiting");
    $('#cmpPhaseImage').className = 'cmp-phase ' +
      (ip === t("Completed") ? 'done' : ip === t("In Progress") ? 'running' : '');
    $('#cmpImageState').textContent = ip;
    const imageDone = Math.min(s.images || 0, s.done || 0);
    $('#cmpImageBar').style.width = (s.images ? imageDone / s.images * 100 : 0) + '%';
    $('#cmpImageCount').textContent = t("{0} / {1} photos", imageDone, s.images || 0);

    // 阶段 2：视频整体 + 当前视频单独进度
    const vd = Math.max(0, (s.done || 0) - (s.images || 0));
    // 脚本完成时 state=done 但 phase 仍停在 video，完成判定不能只看 phase==='done'。
    const vp = s.phase === 'video' && running ? t("Transcoding") :
      (s.state === 'done' || s.phase === 'done' || (s.videos && vd >= s.videos))
        ? t("Completed") : t("Waiting");
    $('#cmpPhaseVideo').className = 'cmp-phase ' +
      (vp === t("Completed") ? 'done' : vp === t("Transcoding") ? 'running' : '');
    $('#cmpVideoState').textContent = vp;
    $('#cmpVideoBar').style.width = (s.videos ? Math.min(100, vd / s.videos * 100) : 0) + '%';
    $('#cmpVideoOverallText').textContent = t("{0} / {1} videos - overall progress", vd, s.videos || 0);
    $('#cmpVideoETA').textContent = running ? cmpEta(s.eta) : '—';

    const cur = s.current || {};
    if (cur.name && vp === t("Transcoding")) {
      $('#cmpCurrentBox').classList.remove('hidden');
      $('#cmpCurrentName').textContent = cur.name;
      $('#cmpCurrentBar').style.width = (cur.pct == null ? 0 : Math.min(100, cur.pct)) + '%';
      $('#cmpCurrentPct').textContent = cur.pct == null ? '—' : cur.pct.toFixed(1) + '%';
      $('#cmpCurrentDetail').textContent =
        `${fmtClock(cur.cur || 0)} / ${fmtClock(cur.dur)} · ${(cur.speed || 0).toFixed(1)}x`;
    } else {
      $('#cmpCurrentBox').classList.add('hidden');
    }

    // 汇总
    const ratio = (s.ratio || 0).toFixed(1);
    $('#cmpSumRatio').innerHTML = ratio + '<span>%</span>';
    $('#cmpSumSrc').textContent = fmtSize(s.src_bytes) || '—';
    $('#cmpSumOut').textContent = fmtSize(s.out_bytes) || '—';
    $('#cmpSumOutBar').style.width = Math.min(100, Math.max(0, s.ratio || 0)) + '%';
    if ($('#cmpSumRatioBar')) $('#cmpSumRatioBar').textContent = (s.ratio || 0).toFixed(1) + '%';
    const ia = kindAgg(transTool.files, 'image');
    const va = kindAgg(transTool.files, 'video');
    $('#cmpSumImageText').textContent = t("{0} photos - {1} -> {2}", s.images || ia.n || 0, fmtSize(ia.src), fmtSize(ia.out));
    $('#cmpSumVideoText').textContent = t("{0} videos - {1} -> {2}", s.videos || va.n || 0, fmtSize(va.src), fmtSize(va.out));
    const imgR = $('#cmpSumImageRatio'), vidR = $('#cmpSumVideoRatio');
    imgR.textContent = ia.n ? ia.ratio.toFixed(1) + '%' : '—';
    vidR.textContent = va.n ? va.ratio.toFixed(1) + '%' : '—';
    imgR.className = ia.ratio >= 40 ? 'good' : '';
    vidR.className = va.ratio >= 40 ? 'good' : '';
    $('#cmpWorkers').disabled = running;
    $('#cmpAvifQ').disabled = running;
    $('#cmpMagickQ').disabled = running;
    $('#cmpShowDetails').disabled = running;
    $('#cmpSkipExisting').disabled = running;

    if (!running && ['done', 'error', 'cancelled'].includes(s.state)) {
      const label = { done: t("Completed"), error: t("Failed"), cancelled: t("Stopped") }[s.state];
      cmpBadge(s.state === 'error' ? 'fail' : s.state, label);
      $('#cmpStart').disabled = !!(transcodeCfg.cap && transcodeCfg.cap.adminEnabled && !state.admin);
      $('#cmpStop').disabled = true;
    }
    renderTransDetail(transTool.files.length ? transTool.files : transTool.events, transTool.notes);
    void pct;
  }

  async function refreshTransStatus() {
    if (document.hidden || compressPanel.classList.contains('hidden')) return;
    if (state.adminEnabled && !state.admin) return;   // 未登录不发，避免 401 空轮询
    try {
      const r = await fetch('/api/tools/transcode-status', { credentials: 'same-origin', cache: 'no-store' });
      if (r.status === 401) { setTransPoll(0); return; }
      const d = await r.json();
      if (!d.ok) { setTransPoll(0); return; }
      const st = d.status || {};
      const mine = isMyLastJob(st);
      const now = Date.now() / 1000;
      // 服务端进程还在跑就算运行中。服务重启后丢失进程句柄时，用脚本仍在写快照（ts 很近）兜底，
      // 这样「关了页面、甚至服务也重启过」的后台任务仍能被识别为运行中并继续轮询。
      const fresh = st.ts && (now - Number(st.ts) < 15);
      const scriptActive = (st.state === 'running' || st.state === 'starting') && fresh;
      const stillRunning = !!st.running || scriptActive;
      st.running = stillRunning;
      // 显示条件：任务在跑 / 本次页面启动过 / 本浏览器记住的上次任务 / 本次已显示过它的进度。
      // 只隐藏与本浏览器无关、且没在运行的陈旧状态，避免把别人的旧结果显示出来。
      if (!stillRunning && !transTool.live && !mine && !transTool.seen) { setTransPoll(0); return; }
      transTool.seen = true;
      // 看到正在运行的任务就记下来（含本次修复前启动的旧任务），关页面后重开仍认得它。
      if (stillRunning && st.started) rememberTransJob(st.started, st.src || '', st.dst || '');
      transTool.status = st;
      transTool.events = d.events || [];
      transTool.files = d.files || [];
      transTool.notes = d.notes || [];
      renderTransStatus();
      setTransPoll(stillRunning ? 800 : 0);
    } catch (_) { /* 单次失败不停止下一次重试 */ }
  }

  function cmpMsg(text) {
    const m = $('#cmpActionMsg');
    m.textContent = text || '';
    m.hidden = !text;
  }

  function renderPhotoListHint() {
    const el = $('#cmpPhotoListHint');
    if (!el) return;
    const pl = transcodeCfg.photoList;
    el.textContent = pl ? t('Photo list detected: {0} ({1} items) - will compress only the listed files',
      pl.name, (pl.count || 0).toLocaleString())
      + (pl.mapped ? ` · ${t('{0} items use album_rel', (pl.mapped || 0).toLocaleString())}` : '') : '';
    el.hidden = !pl;
  }

  function syncTargetHint(skipHistory) {
    const v = $('#cmpTarget').value.trim();
    $('#cmpTargetHint').textContent = v ? t("Will write to: ") + v : '';
    renderPhotoListHint();
    if (!skipHistory) scheduleTargetHistory(v);
  }

  // ---- 目标目录历史记录：选目录后查该目录最后一次转码结果 ----
  // 记录写在各目标目录自己的 .transcode-history/ 下，每个目录只保留最后一次，
  // 换目录无记录就清空显示；重开页面时用 localStorage 记住的目录认领结果。
  let transHistorySeq = 0;
  let transHistoryTimer = null;
  function scheduleTargetHistory(dir) {
    if (transHistoryTimer) clearTimeout(transHistoryTimer);
    transHistoryTimer = setTimeout(() => checkTargetHistory(dir), 350);
  }
  function checkTargetHistory(dir, opts) {
    const d = (dir || '').trim();
    opts = opts || {};
    if (!d) { if (!opts.claim) resetTransDisplay(); return; }
    // 本会话启动的任务仍在跑时不切换到历史显示；认领(claim)场景允许覆盖。
    if (!opts.claim && transTool.live && transTool.status && transTool.status.running) return;
    if (state.adminEnabled && !state.admin) return;
    const seq = ++transHistorySeq;
    fetch('/api/tools/transcode-history?dir=' + encodeURIComponent(d),
      { credentials: 'same-origin', cache: 'no-store' })
      .then(r => r.status === 401 ? null : r.json())
      .then(data => {
        if (!data || seq !== transHistorySeq) return;
        if (!data.ok || !data.hasRecord) {
          if (!opts.claim) resetTransDisplay();
          return;
        }
        const st = data.status || {};
        st.running = false;
        transTool.status = st;
        transTool.events = data.events || [];
        transTool.files = data.files || [];
        transTool.notes = data.notes || [];
        transTool.seen = true;
        if (!opts.claim) setTransPoll(0);
        renderTransStatus();
        const when = st.finished ? new Date(st.finished * 1000).toLocaleString('zh-CN') : '';
        cmpMsg(t("Shown last transcode result for this folder") + (when ? '（' + when + '）' : ''));
      })
      .catch(() => {});
  }

  async function startTranscode() {
    const cap = transcodeCfg.cap;
    if (cap && cap.adminEnabled && !state.admin) { showAdminModal(); return; }
    const source = $('#cmpSource').value.trim();
    const target = $('#cmpTarget').value.trim();
    if (!source) { cmpMsg(t("Please select the source folder")); return; }
    if (!target) { cmpMsg(t("Please select the output folder (default album folder)")); return; }
    const kind = $('#cmpKind').selectedIndex === 0 ? 'all'
      : $('#cmpKind').selectedIndex === 1 ? 'image' : 'video';
    const encoder = $('#cmpEncoder').value;
    const workers = Math.max(1, Math.min(cmpCores(),
      Number($('#cmpWorkers').value) || cmpDefaultWorkers()));
    const imageQualities = {};
    for (const [name, sel] of [['avifenc', '#cmpAvifQ'], ['magick', '#cmpMagickQ']]) {
      const q = Number($(sel).value);
      if (q >= 1 && q <= 100) imageQualities[name] = q;
    }
    const showDetails = !!$('#cmpShowDetails').checked;
    const skipExisting = !!$('#cmpSkipExisting').checked;
    $('#cmpStart').disabled = true;
    cmpMsg(t("Starting..."));
    try {
      const r = await fetch('/api/tools/transcode-start', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ source, destination: target, kind, encoder, workers,
          imageQualities, showDetails, skipExisting,
          videoQuality: Number($('#cmpVideoQ').value) || null,
          videoSpeed: $('#cmpSpeed')?.value || null }),
      });
      const d = await r.json();
      if (!d.ok) { cmpMsg(d.error || t("Start failed")); $('#cmpStart').disabled = false; return; }
      // 用服务端回传的绝对路径覆盖输入框，让用户明确看到实际产物位置。
      $('#cmpTarget').value = d.dst || target;
      transcodeCfg.photoList = d.photoList || null;
      syncTargetHint(true);
      // 服务端已把本次源目录写入 config.json，同步默认源目录给备份校验页。
      rememberRawSourceUi(d.source || source);
      // 记住本次任务，关页面/重启后重开能认领这个任务的结果。
      rememberTransJob(d.started, source, d.dst || target);
      cmpMsg(t("Started (PID {0}) -> actual output: {1}", d.pid, d.dst || target));
      cmpBadge('running', t("Transcoding"));
      $('#cmpStop').disabled = false;
      transTool.live = true;
      transTool.status = null;
      transTool.events = [];
      transTool.files = [];
      transTool.notes = [];
      $('#cmpDemoRows').classList.add('hidden');
      $('#cmpLiveRows').innerHTML = '';
      if ($('#cmpCmdLog')) $('#cmpCmdLog').textContent = '';
      if ($('#cmpCmdBox')) $('#cmpCmdBox').classList.add('hidden');
      setTransPoll(800);
      refreshTransStatus();
      startHudPoll('transcode', d.started || 0);
    } catch (e) {
      cmpMsg(t("Request failed: ") + e);
      $('#cmpStart').disabled = false;
    }
  }

  async function stopTranscode() {
    $('#cmpStop').disabled = true;
    try {
      const r = await fetch('/api/tools/transcode-cancel', { method: 'POST', credentials: 'same-origin' });
      const d = await r.json();
      if (!d.ok) cmpMsg(d.error || t("Stop failed"));
      else cmpMsg(t("Stop request sent"));
    } catch (e) { cmpMsg(t("Request failed: ") + e); }
    refreshTransStatus();
  }

  // ---- 目录浏览（服务端只列目录，不列文件） ----
  const dirTool = { current: '', picked: '', field: '#cmpSource', token: 0 };

  async function loadDir(path) {
    const list = $('#dirList');
    const msg = $('#dirMsg');
    // 请求序号：连续快速导航时丢弃过期响应，避免旧结果把列表刷回去。
    // 加载期间也不再清空列表——双击必须在同一个 DOM 节点上才触发，重建列表会吃掉第二下点击。
    const token = ++dirTool.token;
    msg.textContent = t("Loading...");
    try {
      const url = '/api/tools/browse' + (path ? '?path=' + encodeURIComponent(path) : '');
      const res = await fetch(url, { credentials: 'same-origin' });
      const obj = await res.json();
      if (token !== dirTool.token) return;  // 过期响应：完全不碰 UI
      msg.textContent = '';
      if (!res.ok || !obj.ok) { msg.textContent = obj.error || t("Read folder failed"); list.innerHTML = ''; list._rows = []; return; }
      dirTool.current = obj.current || '';
      $('#dirPathInput').value = dirTool.current;
      $('#dirCurrent').textContent = t("Current: ") + (dirTool.current || t("(local disk)"));
      const rows = [];
      if (obj.parent) {
        rows.push({ name: t(".. Up"), path: obj.parent, up: true });
      } else if (obj.windows) {
        for (const d of (obj.drives || [])) rows.push({ name: d, path: d, up: false });
      }
      for (const d of (obj.dirs || [])) rows.push({ name: d.name, path: d.path, up: false });
      if (!rows.length) { list.innerHTML = `<div class="dir-empty">${t("No subfolders in this folder")}</div>`; list._rows = []; return; }
      list.innerHTML = rows.map((r, i) =>
        '<div class="dir-item" data-i="' + i + '">' +
        '<svg class="dir-ico"><use href="#i-albums"/></svg>' +
        '<span class="dir-name">' + escapeHtml(r.name) + '</span>' +
        (r.up ? `<span class="dir-up">${t("Up")}</span>` : '') + '</div>').join('');
      list._rows = rows;
    } catch (e) {
      if (token !== dirTool.token) return;
      msg.textContent = t("Request failed: ") + e;
      list.innerHTML = '';
      list._rows = [];
    }
  }

  function openDirModal(field) {
    dirTool.field = field || '#cmpSource';
    $('#dirModal').classList.remove('hidden');
    $('#dirMsg').textContent = '';
    loadDir($(dirTool.field).value.trim() || '');
  }

  function pickDir() {
    const val = $('#dirPathInput').value.trim() || dirTool.current;
    if (!val) { $('#dirMsg').textContent = t("Please enter or select a folder"); return; }
    $(dirTool.field).value = val;
    if (dirTool.field === '#cmpTarget') syncTargetHint();
    $('#dirModal').classList.add('hidden');
  }

  async function startImport() {
    const cap = importTool.cap;
    if (!cap || !cap.enabled) return;
    if (cap.adminEnabled && !state.admin) {
      importTool.pending = true; importTool.pendingView = 'import'; showAdminModal(); return;
    }
    // 目录由服务端配置固定，只读展示；不随请求提交。
    importTool.albumStale = false;
    const mode = $('#impMode').value;
    const cls = classifyTask();
    const workers = Math.max(1, Math.min(16, Number($('#impWorkers').value) || 8));
    const cpuCores = Math.max(1, Number(importTool.cap?.cpuCores) || navigator.hardwareConcurrency || 4);
    const threads = Math.max(1, Math.min(cpuCores,
      Number($('#clsThreads').value) || Math.max(1, Math.floor(cpuCores / 2))));
    $('#impStart').disabled = true;
    $('#impActionMsg').textContent = t("Starting..."); $('#impActionMsg').hidden = false;
    try {
      const url = cls ? '/api/tools/classify-start' : '/api/tools/start';
      const payload = cls
        ? { full: mode === 'full', batchSize: workers, threads }
        : { mode, workers, regenThumbs: $('#impRegen').checked, refreshExif: $('#impExif').checked };
      const r = await fetch(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (!d.ok) $('#impActionMsg').textContent = d.error || t("Start failed");
      else {
        $('#impActionMsg').textContent = t("Started (PID {0})", d.pid);
        if (cls) rememberClsJob(d.started, importTool.cap?.source || $('#impSource').value || '');
        else { try { localStorage.setItem('pa_upload_job', String(d.started || 0)); } catch (_) {} }
        // 启动全局双环进度：离开工具页面也能持续看到导入进度与预处理进度。
        hudRuntime.task = cls ? 'classify' : 'import';
        startHudPoll(hudRuntime.task, d.started || 0);
      }
    } catch (e) {
      $('#impActionMsg').textContent = t("Request failed: ") + e; $('#impActionMsg').hidden = false;
    } finally {
      refreshImportStatus();
    }
  }

  async function stopImport() {
    $('#impStop').disabled = true;
    try {
      const r = await fetch(classifyTask() ? '/api/tools/classify-cancel' : '/api/tools/cancel',
        { method: 'POST', credentials: 'same-origin' });
      const d = await r.json();
      if (!d.ok) $('#impActionMsg').textContent = d.error || t("Stop failed"); $('#impActionMsg').hidden = false;
    } catch (e) {
      $('#impActionMsg').textContent = t("Request failed: ") + e; $('#impActionMsg').hidden = false;
    } finally {
      refreshImportStatus();
    }
  }

  let searchTimer = null;   // 搜索输入防抖句柄；非搜索触发的 render 会取消待执行渲染
  // 缩放与图下信息开关只对照片墙有效；其他视图统一隐藏，避免无效控件常驻
  function setWallTools(on) {
    $('#zoomTools').classList.toggle('hidden', !on);
    capTools.classList.toggle('hidden', !on);
    capTools.classList.toggle('disabled', !on);
    capToggle.disabled = !on;
  }
  function render() {
    if (searchTimer) { clearTimeout(searchTimer); searchTimer = null; }
    syncTopbarHeight();
    setWallTools(false);
    syncSelBar();   // 相册内/退出相册时同步「返回相册」「删除相册」等上下文按钮
    syncViewHash();
    const crumbAlbum = state.view === 'albums' ? currentAlbum() : null;
    document.body.classList.toggle('in-album', !!crumbAlbum);
    $('#albumCrumb').classList.toggle('hidden', !crumbAlbum || !crumbAlbum.name);
    const inMapCell = !!state.mapCellIds;
    $('#mapCellHead').classList.toggle('hidden', !inMapCell);
    if (inMapCell) {
      $('#mapCellTitle').textContent = state.mapCellTitle || t('Map area');
      $('#mapCellCount').textContent = t("{0} photos", filtered().length.toLocaleString());
    }
    // 相册详情页不再重复显示分组标题（相册名 + 数量），数量并入上方固定面包屑
    HEAD_H = crumbAlbum ? 0 : 38;
    if (crumbAlbum) {
      $('#albumCrumbName').textContent = crumbAlbum.name;
      $('#albumCrumbCount').textContent = t("{0} photos", filtered().length.toLocaleString());
    }
    // 首次安装还没有索引时，正文统一显示引导面板；搜索框也先收起。
    setupPanel.classList.add('hidden');
    // 地图浮层是 fixed + z-index:15，离开地图视图（含切到工具）必须先隐藏，
    // 否则它会盖在工具面板上，看起来像工具无响应。
    if (state.view !== 'map') mapWrap.classList.add('hidden');
    if (state.view !== 'tags') {
      $('#tagPanel').classList.add('hidden');
      $('#tagToTop').classList.add('hidden');
    }
    if (state.view !== 'regions') $('#regionPanel').classList.add('hidden');
    if (state.view === 'trash') renderTrashDirs();
    else $('#trashDirPanel').classList.add('hidden');
    if (state.view !== 'dirs') {
      $('#dirPanel').classList.add('hidden');
      $('#dirToTop').classList.add('hidden');
      document.documentElement.classList.remove('dir-flat-on');
    }
    // 工具页只运行任务，不搜照片：隐藏顶栏搜索框。
    const toolView = state.view === 'import' || state.view === 'compress' || state.noIndex || state.view === 'private';
    $('#search').classList.toggle('hidden', toolView);
    document.body.classList.toggle('tool-view', toolView);
    if (state.view !== 'import' && state.view !== 'compress' && importTool.albumStale) {
      importTool.albumStale = false;
      location.reload();   // 重新拉 layout.bin，新导入的照片立即可见
      return;
    }
    if (state.view === 'compress') {
      setRailVisible(false);
      document.body.classList.remove('cap-on');
      closeImport();
      openCompress();
      return;
    }
    closeCompress();
    if (state.view === 'import') {
      setRailVisible(false);
      document.body.classList.remove('cap-on');
      openImport();
      return;
    }
    closeImport();
    // 还没有索引：整页显示首次使用引导（工具侧栏仍可进入）。
    if (state.noIndex) {
      stage.classList.add('hidden');
      mapWrap.classList.add('hidden');
      $('#tagPanel').classList.add('hidden');
      $('#tagToTop').classList.add('hidden');
      $('#dirPanel').classList.add('hidden');
      $('#dirToTop').classList.add('hidden');
      $('#zoomTools').classList.add('hidden');
      capToggle.disabled = true;
      document.body.classList.remove('cap-on');
      setRailVisible(false);
      counter.textContent = t('Setup needed');
      setupPanel.classList.remove('hidden');
      renderSetupNotice();
      return;
    }
    if (state.view === 'map') {
      setRailVisible(false);
      document.body.classList.remove('cap-on');
      $('#zoomTools').classList.add('hidden');
      capToggle.disabled = true;
      renderMap();
      return;
    }
    stage.classList.remove('hidden');
    mapWrap.classList.add('hidden');

    if (state.view === 'tags') {
      $('#tagPanel').classList.remove('hidden');
      const list = filtered();
      $('#tagWallCount').textContent = t("{0} photos", list.length.toLocaleString());
      counter.textContent = state.tagRels
        ? t("{0} photos", list.length.toLocaleString())
        : t("{0} tags", (state.tags?.length || 0).toLocaleString());
      const railOn = !!state.tagRels && list.length > 0;
      if (!list.length) {
        // 未选标签时留白即可，提示已经放在标签栏；选中后为空才单独提示。
        stage.innerHTML = state.tagRels ? `<div class="tag-stage-empty">${t("No photos to show under this tag")}</div>` : '';
        state.current = [];
        state.rail = null;
        setRailVisible(false);
        updateTagToTop();
        return;
      }
      // 先显示年份条，再算墙宽：wallWidth() 读 stage.clientWidth，
      // 晚了会让最右一列被 76px 轨道盖住，必须等窗口 resize 才恢复。
      setRailVisible(railOn);
      document.body.classList.toggle('cap-on', state.cap);
      state.groups = groupItems(list);
      buildWall();
      state.current = [];
      for (const g of state.wall.groups) for (const row of g.rows) for (const tile of row) state.current.push(tile.it.id);
      setWallTools(true);
      mountWallShells();
      updateVirtualWall();
      // 标签墙与主照片墙一样按天分组，用同一条年份拖动条快速跳转。
      if (railOn) buildRail();
      updateTagToTop();
      return;
    }
    if (state.view === 'regions') {
      $('#regionPanel').classList.remove('hidden');
      renderRegionPanel();
      const list = filtered();
      $('#regionWallCount').textContent = t("{0} photos", list.length.toLocaleString());
      counter.textContent = state.regionFilter
        ? t("{0} photos", list.length.toLocaleString())
        : t("{0} regions", state.regions.length.toLocaleString());
      const railOn = list.length > 0;
      if (!list.length) {
        stage.innerHTML = '';
        state.current = [];
        state.rail = null;
        setRailVisible(false);
        return;
      }
      setRailVisible(railOn);
      document.body.classList.toggle('cap-on', state.cap);
      state.groups = groupItems(list);
      buildWall();
      state.current = [];
      for (const g of state.wall.groups) for (const row of g.rows) for (const tile of row) state.current.push(tile.it.id);
      setWallTools(true);
      mountWallShells();
      updateVirtualWall();
      if (railOn) buildRail();
      return;
    }
    $('#tagPanel').classList.add('hidden');
    if (state.view === 'dirs') {
      $('#dirPanel').classList.remove('hidden');
      renderDirPanel();
      const node = dirNode(state.dirPath);
      const list = dirItems();
      counter.textContent = !node ? ''
        : (state.dirPath || list.length ? t("{0} photos", list.length.toLocaleString())
          : t("{0} folders", (node.dirs?.size || 0).toLocaleString()));
      $('#dirWallHead').classList.toggle('hidden', !list.length);
      $('#dirWallTitle').textContent = state.dirPath ? state.dirPath.split('/').pop() : t("Root");
      $('#dirWallCount').textContent = t("{0} photos", list.length.toLocaleString());
      const railOn = list.length > 0;
      if (!list.length) {
        // 只有子目录时留白即可，卡片就是导航；本级没有直属照片不显示空态提示。
        stage.innerHTML = '';
        state.current = [];
        state.rail = null;
        setRailVisible(false);
        updateDirToTop();
        return;
      }
      // 先显示年份条，再算墙宽（wallWidth 读 stage.clientWidth）。
      setRailVisible(railOn);
      document.body.classList.toggle('cap-on', state.cap);
      state.groups = groupItems(list);
      buildWall();
      state.current = [];
      for (const g of state.wall.groups) for (const row of g.rows) for (const tile of row) state.current.push(tile.it.id);
      setWallTools(true);
      mountWallShells();
      updateVirtualWall();
      if (railOn) buildRail();
      updateDirToTop();
      return;
    }
    $('#dirPanel').classList.add('hidden');
    if (state.view === 'albums' && state.albumFilter === 0) {
      setRailVisible(false);
      document.body.classList.remove('cap-on');
      capTools.classList.add('disabled');
      capToggle.disabled = true;
      renderAlbumGrid();
      return;
    }

    const list = filtered();
    counter.textContent = state.view === 'videos'
      ? t("{0} videos", list.length.toLocaleString())
      : t("{0} photos", list.length.toLocaleString());
    state.groups = groupItems(list);
    // 年份条在「时间线 / 收藏 / 视频」墙上出现，相册（封面列表和相册内）都不需要。
    const railOn = (state.view === 'timeline' || state.view === 'favorites' || state.view === 'videos' || state.view === 'private') && list.length > 0;
    if (!list.length) {
      const emptyAlbum = state.view === 'albums' && state.albumFilter < 0
        ? state.albums.find((a) => a.id === state.albumFilter) : null;
      stage.innerHTML = emptyAlbum
        ? `<div class="empty empty-album"><svg><use href="#i-albums"/></svg>` +
          `<h3>${escapeHtml(emptyAlbum.name)}</h3>` +
          `<p>${t("This album is empty. Select photos from other views and move them here.")}</p>` +
          `<button type="button" id="emptyAlbumBack">${t("Back to albums")}</button></div>`
        : state.view === 'private'
          ? `<div class="empty">${t("No private photos")}</div>`
          : state.view === 'videos'
            ? `<div class="empty">${t("No videos")}</div>`
            : `<div class="empty">${t("No matching photos")}</div>`;
      const back = $('#emptyAlbumBack');
      if (back) back.addEventListener('click', () => { state.albumFilter = 0; render(); });
      state.current = [];
      setRailVisible(false);
      document.body.classList.remove('cap-on');
      return;
    }
    // 必须先定 rail-on 再 buildWall()：否则墙宽没扣掉右侧轨道，照片被年份条盖住。
    setRailVisible(railOn);
    document.body.classList.toggle('cap-on', state.cap);
    buildWall();
    // 灯箱导航列表用预计算的完整顺序（与是否绘制无关）
    state.current = [];
    for (const g of state.wall.groups) {
      for (const row of g.rows) for (const tile of row) state.current.push(tile.it.id);
    }
    setWallTools(true);
    mountWallShells();
    updateVirtualWall();
    if (railOn) buildRail();
  }

  // 磁盘上 albums/ 的目录并入相册列表：刚创建的空相册还没进 albums.json，
  // 用负 id 标记（不与真实相册 id 冲突），点进去显示空相册引导。
  function mergeDiskAlbums() {
    if (!state.albums || !state.albums.length) state.albums = [{id: 0, name: '', coverId: 0, count: 0}];
    const disk = new Set(state.diskAlbums || []);
    // 目录被删除/移入回收站后同步从列表移除（含 albums.json 里的正 id 相册），
    // 恢复后再由下面的 extras 以负 id 重新并入，避免出现残留卡片。
    if (disk.size) state.albums = state.albums.filter((a, i) => i === 0 || disk.has(a.name));
    const known = new Set(state.albums.slice(1).map((a) => a.name));
    const extras = [...disk].filter((n) => !known.has(n));
    if (!extras.length) return;
    let nextId = -1;
    const empty = extras.map((name) => ({ id: nextId--, name, coverId: 0, count: 0, empty: true }));
    state.albums = [state.albums[0], ...empty, ...state.albums.slice(1)];
  }

  // 相册数量与封面按当前 src 前缀现场重算：新移入的照片立即计入，
  // 从原相册移走的照片也不会残留旧计数/坏封面（手动封面 cover.json 仍优先）。
  function syncAlbumStats() {
    if (!state.albums?.length || !state.items?.length) return;
    const rootPrefix = (state.albumRoot || 'albums') + '/';
    const byName = new Map();
    for (const it of state.items) {
      if (isHiddenRel(it.src) || !it.src.startsWith(rootPrefix)) continue;
      const name = it.src.slice(rootPrefix.length).split('/')[0];
      if (!byName.has(name)) byName.set(name, []);
      byName.get(name).push(it.id);
    }
    for (const a of state.albums.slice(1)) {
      const ids = byName.get(a.name) || [];
      a.count = ids.length;
      a.coverId = ids[0] || 0;
    }
  }

  // 管理操作改写了 layout.bin / strings.json 后重新加载主索引（保留当前视图与管理态）
  async function reloadIndex() {
    state.dirTree = null; state.diskDirsLoaded = false;
    state.regions = null;
    await load();
  }

  async function refreshDiskAlbums() {
    try {
      const res = await fetch('/api/albums', {cache: 'no-store'});
      if (res.ok) {
        const obj = await res.json();
        state.diskAlbums = obj.albums || [];
        state.moves = obj.moves || {};
        state.albumCreated = obj.created || {};
        state.albumRoot = obj.albumRoot || 'albums';
      }
    } catch (_) {}
    mergeDiskAlbums();
  }

  // 网页新建的相册按创建时间倒序排最前；其余按名称开头的年份倒序，与电视端 /tv/ 一致。
  function cmpAlbumNewest(a, b) {
    const na = a?.name || a || '', nb = b?.name || b || '';
    const created = state.albumCreated || {};
    const ca = Number(created[na] || 0), cb = Number(created[nb] || 0);
    if (ca && cb) return cb - ca || nb.localeCompare(na, 'zh-CN');
    if (ca) return -1;
    if (cb) return 1;
    const ma = String(na).match(/^(19|20)\d{2}/), mb = String(nb).match(/^(19|20)\d{2}/);
    const ya = ma ? Number(ma[0]) : 0, yb = mb ? Number(mb[0]) : 0;
    if (ya && yb) return yb - ya || nb.localeCompare(na, 'zh-CN');
    if (ya) return -1;
    if (yb) return 1;
    return nb.localeCompare(na, 'zh-CN');
  }

  // 相册/文件夹共用的卡片内容：圆角封面 + 右下角半透明黑底数字 + 单行省略标题。
  // 标题是否挂 title 提示由 applyCardTitleTips 在渲染后按实际溢出情况决定。
  // titleHtml 可选，用于目录平铺时把「2009/」与最后一级「iphone」分色渲染。
  function galleryCardBody(coverHtml, count, name, titleHtml) {
    return `<div class="gallery-cover">${coverHtml}` +
      `<span class="cnt-badge">${Number(count || 0).toLocaleString()}</span></div>` +
      `<span class="card-title">${titleHtml || escapeHtml(name)}</span>`;
  }
  // 目录标题：始终显示从相片根目录起的相对路径（如 2009/iphone），不含磁盘绝对路径；最后一级白色加粗。
  function dirTitleHtml(d) {
    const path = d.path || d.name;
    const slash = String(path).lastIndexOf('/');
    if (slash < 0) return `<span class="card-leaf">${escapeHtml(path)}</span>`;
    return `<span class="card-path">${escapeHtml(path.slice(0, slash + 1))}</span>` +
      `<span class="card-leaf">${escapeHtml(path.slice(slash + 1))}</span>`;
  }
  function applyCardTitleTips(host) {
    if (!host) return;
    for (const el of host.querySelectorAll('.card-title')) {
      if (el.scrollWidth > el.clientWidth + 1) el.title = el.textContent;
      else el.removeAttribute('title');
    }
  }

  function renderAlbumGrid() {
    counter.textContent = t("{0} albums", state.albums.length - 1);
    stage.innerHTML = '';
    const grid = document.createElement('div');
    grid.className = 'album-cover';
    if (state.admin) {
      const create = document.createElement('button');
      create.type = 'button';
      create.className = 'album-card album-create-card';
      create.innerHTML =
        `<span class="create-plus"><svg><use href="#i-plus"/></svg></span>` +
        `<span>${t('Create album')}</span>`;
      create.addEventListener('click', openAlbumModal);
      grid.appendChild(create);
    }
    for (const a of state.albums.slice(1).sort(cmpAlbumNewest)) {
      const card = document.createElement('div');
      card.className = 'album-card gallery-card';
      card.setAttribute('role', 'button');
      card.tabIndex = 0;
      card.setAttribute('aria-label', `${a.name}, ${t("{0} photos", a.count)}`);
      const cover = coverURL(a.name, a.coverId);
      const coverHtml = cover
        ? `<img class="cover" loading="lazy" src="${cover}" alt="">`
        : `<div class="cover empty-cover"><svg><use href="#i-image"/></svg><span>${t('Empty album')}</span></div>`;
      card.innerHTML = galleryCardBody(coverHtml, a.count, a.name);
      card.addEventListener('click', () => enterAlbum(a));
      card.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); enterAlbum(a); }
      });
      grid.appendChild(card);
    }
    stage.appendChild(grid);
    applyCardTitleTips(grid);
    state.current = [];
  }

  // ---------- 目录页：按 rel 的目录层级现场建树，子目录卡片 + 末级照片墙 ----------
  // 树从 state.items + 磁盘目录列表现场构建（不跑生成器、不落盘），因此新建的空目录也可见。
  // 节点 count 含所有子目录，coverId 取该目录下第一张有效缩略图，没有直属照片时取第一个子目录的封面。
  function ensureDirNode(root, relPath) {
    let node = root;
    let path = '';
    for (const seg of String(relPath || '').split('/')) {
      if (!seg || seg.startsWith('.')) return null;
      path = path ? path + '/' + seg : seg;
      let child = node.dirs.get(seg);
      if (!child) {
        child = { name: seg, path, dirs: new Map(), items: [], count: 0, coverId: null,
                  created: Number((state.dirCreated || {})[path] || 0) };
        node.dirs.set(seg, child);
      }
      node = child;
    }
    return node;
  }

  let diskDirsInflight = null;
  async function loadDiskDirs() {
    if (diskDirsInflight) return diskDirsInflight;
    diskDirsInflight = (async () => {
      try {
        const r = await fetch('/api/dirs?t=' + Date.now(), { cache: 'no-store' });
        const d = r.ok ? await r.json() : { ok: false };
        state.diskDirs = d.ok ? (d.dirs || []) : [];
        state.dirCreated = d.ok ? (d.created || {}) : {};
      } catch (_) {
        state.diskDirs = [];
        state.dirCreated = {};
      }
      state.dirTree = null; state.diskDirsLoaded = false;
      state.diskDirsLoaded = true;
    })();
    try { return await diskDirsInflight; } finally { diskDirsInflight = null; }
  }

  // 目录卡片按创建时间倒序：新创建的排最前；无时间记录时按照片数、名称兜底。
  function cmpDirNewest(a, b) {
    const ca = Number(a.created || 0), cb = Number(b.created || 0);
    if (ca !== cb) return cb - ca;
    return b.count - a.count || a.name.localeCompare(b.name, 'zh-CN');
  }

  function buildDirTree() {
    const root = { name: '', path: '', dirs: new Map(), items: [], count: 0, coverId: null, created: 0 };
    for (const rel of state.diskDirs || []) {
      if (!isHiddenRel(rel)) ensureDirNode(root, rel);
    }
    for (const it of state.items) {
      if (isHiddenRel(it.src)) continue;
      const parts = it.src.replace(/\\/g, '/').split('/');
      parts.pop(); // 末段是文件名
      let node = root;
      let path = '';
      for (const seg of parts) {
        path = path ? path + '/' + seg : seg;
        let child = node.dirs.get(seg);
        if (!child) {
          child = { name: seg, path, dirs: new Map(), items: [], count: 0, coverId: null,
                    created: Number((state.dirCreated || {})[path] || 0) };
          node.dirs.set(seg, child);
        }
        node = child;
      }
      node.items.push(it);
    }
    // 自底向上汇总数量与封面；子目录按数量降序，封面按树内第一张有效缩略图。
    function finish(n) {
      for (const child of n.dirs.values()) finish(child);
      n.count = n.items.length + [...n.dirs.values()].reduce((s, c) => s + c.count, 0);
      if (!n.coverId) {
        const own = n.items.find((it) => state.strings.thumbs[it.id]);
        if (own) n.coverId = own.id;
        else {
          const kids = [...n.dirs.values()].sort((a, b) => b.count - a.count);
          for (const c of kids) if (c.coverId != null) { n.coverId = c.coverId; break; }
        }
      }
    }
    finish(root);
    return root;
  }

  function dirNode(path) {
    if (!state.dirTree) state.dirTree = buildDirTree();
    if (!path) return state.dirTree;
    let node = state.dirTree;
    for (const seg of path.split('/')) {
      node = node && node.dirs.get(seg);
      if (!node) return null;
    }
    return node;
  }

  // 当前目录的直属照片（子目录用卡片进入，不在这里混进照片墙）。
  function dirItems() {
    const node = dirNode(state.dirPath);
    if (!node) return [];
    let list = node.items.filter((it) => !isHiddenRel(it.src));
    const q = state.query.trim().toLowerCase();
    if (q) {
      list = list.filter((it) =>
        [it.name, it.src, it.searchPlace || it.place, it.camera, it.album].some((s) => s.toLowerCase().includes(q)));
    }
    return list;
  }

  // 平铺：从当前目录递归收集全部子目录，全库 247 个目录一次渲染（封面懒加载）。
  function flatDirs(node, out = []) {
    for (const d of [...node.dirs.values()].sort(cmpDirNewest)) {
      out.push(d);
      flatDirs(d, out);
    }
    return out;
  }

  // 目录卡片：与相册页完全复用同一套轻玻璃卡片（封面 + 右下角数字 + 单行标题）。
  // 无论层级态还是平铺态，标题都显示从相片根目录起的完整相对路径（2009/iphone）。
  function dirCard(d) {
    const coverHtml = d.coverId != null
      ? `<img class="cover" loading="lazy" src="${thumbURL(d.coverId)}" alt="">`
      : `<div class="cover empty-cover"><svg><use href="#i-folder"/></svg>` +
        `<span>${t('Empty folder')}</span></div>`;
    const label = d.path || d.name;
    return `<button type="button" class="dir-card gallery-card" data-path="${escapeHtml(d.path)}" ` +
      `aria-label="${escapeHtml(label)}, ${t("{0} photos", d.count)}">` +
      galleryCardBody(coverHtml, d.count, label, dirTitleHtml(d)) + `</button>`;
  }

  function createDirCard() {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'dir-card album-create-card';
    btn.innerHTML = `<span class="create-plus"><svg><use href="#i-plus"/></svg></span>` +
      `<span>${t('Create folder')}</span>`;
    btn.addEventListener('click', openDirCreateModal);
    return btn;
  }

  function renderDirPanel() {
    if (!state.diskDirsLoaded) {
      loadDiskDirs().then(() => { if (state.view === 'dirs') render(); });
    }
    const node = dirNode(state.dirPath);
    const crumb = $('#dirCrumb');
    const grid = $('#dirGrid');
    const flat = $('#dirFlatGrid');
    if (!node) {
      // 外部删除、旧链接或回收后目录消失时，自动退回上层目录并同步 hash，不卡在错误页
      if (state.dirPath) {
        const parent = state.dirPath.includes('/')
          ? state.dirPath.slice(0, state.dirPath.lastIndexOf('/')) : '';
        state.dirPath = parent;
        state.query = '';
        try {
          history.replaceState(null, '', parent
            ? '#dir=' + encodeURIComponent(parent) : location.pathname + location.search);
        } catch (_) {}
        render();
        return;
      }
      crumb.innerHTML = `<span class="dir-empty">${t("Folder does not exist")}</span>`;
      grid.innerHTML = '';
      flat.innerHTML = '';
      $('#dirTotal').textContent = '';
      return;
    }
    // 面包屑：根目录 / 段 / 段，当前段不可点
    const segs = state.dirPath ? state.dirPath.split('/') : [];
    let html = `<button type="button" class="cb${segs.length ? '' : ' cur'}" data-path="">` +
      `<svg><use href="#i-folder"/></svg>${t("Root")}</button>`;
    let acc = '';
    for (const seg of segs) {
      acc = acc ? acc + '/' + seg : seg;
      const last = acc === state.dirPath;
      html += `<span class="sep">/</span><button type="button" class="cb${last ? ' cur' : ''}" data-path="${escapeHtml(acc)}">${escapeHtml(seg)}</button>`;
    }
    crumb.innerHTML = html;

    const kids = [...node.dirs.values()].sort(cmpDirNewest);
    const all = state.dirFlat ? flatDirs(node) : [];
    const direct = dirItems().length;
    $('#dirTotal').textContent = state.dirFlat
      ? t("{0} subfolders (all expanded) - {1} photos", all.length, node.count.toLocaleString())
      : (kids.length ? t("{0} subfolders - {1} photos", kids.length, node.count.toLocaleString())
                     : t("{0} photos", direct.toLocaleString()));
    const expand = $('#dirExpand');
    expand.textContent = state.dirFlat ? t("Collapse") : t("Flatten");
    expand.title = state.dirFlat ? t("Collapse flatten, browse by folder hierarchy") : t("Flatten all subfolders (with covers)");
    expand.classList.toggle('on', state.dirFlat);
    document.documentElement.classList.toggle('dir-flat-on', state.dirFlat);
    grid.classList.toggle('hidden', state.dirFlat);
    flat.classList.toggle('hidden', !state.dirFlat);
    // 平铺态：所有层级子目录平铺成带封面的卡片；收起态：只看当前层，像文件浏览器逐层进入。
    const list = state.dirFlat ? all : kids;
    const host = state.dirFlat ? flat : grid;
    host.innerHTML = list.length ? list.map(dirCard).join('') : `<div class="dir-empty">${t("No subfolders here")}</div>`;
    if (state.admin) host.prepend(createDirCard());
    applyCardTitleTips(host);
  }

  function openDir(path) {
    const next = path || '';
    if (state.view === 'dirs' && state.dirPath === next) return;
    state.dirPath = next;
    state.query = '';
    $('#search').value = '';
    try {
      history.pushState({teDir: next}, '', next ? '#dir=' + encodeURIComponent(next) : location.pathname + location.search);
    } catch (_) {}
    window.scrollTo(0, 0);
    render();
  }

  // 翻到目录照片墙深处时，悬浮按钮一键回到顶部目录卡片区。
  function updateDirToTop() {
    const btn = $('#dirToTop');
    if (!btn) return;
    const node = state.view === 'dirs' ? dirNode(state.dirPath) : null;
    // 平铺态卡片很多，滚过一点就给「回到顶部」；收起态等目录卡片区滚出视口再给「回到目录」。
    const show = !!node && (state.dirFlat
      ? window.scrollY > 200
      : (node.items.length > 0 && $('#dirPanel').getBoundingClientRect().bottom < 80));
    const label = btn.querySelector('span');
    if (label) label.textContent = state.dirFlat ? t("Back to top") : t("Back to Folders");
    btn.title = state.dirFlat ? t("Back to flattened folders top") : t("Back to folder list");
    btn.classList.toggle('hidden', !show);
  }

  // ---------- 标签页：顶部预设标签 + 下方照片墙 ----------
  async function loadTags() {
    if (state.tagLoaded) return;
    const grid = $('#tagGrid');
    grid.innerHTML = '<div class="tag-empty">' +
      '<span class="tag-empty-ico"><svg><use href="#i-tag"/></svg></span>' +
      `<span class="tag-empty-text">${t("Reading tags...")}</span></div>`;
    try {
      const r = await fetch('/api/tags?t=' + Date.now(), { cache: 'no-store' });
      const d = r.ok ? await r.json() : { ok: false };
      state.tags = d.ok ? (d.tags || []) : [];
      state.tagLoaded = true;
      renderTagCards();
    } catch (_) {
      state.tags = [];
      state.tagLoaded = true;
      renderTagCards();
    }
  }

  function renderTagCards() {
    const grid = $('#tagGrid');
    const total = state.tags.reduce((n, t) => n + (t.count || 0), 0);
    $('#tagTotal').textContent = state.tags.length
      ? t("{0} tags - {1} photos", state.tags.length, total.toLocaleString())
      : '';
    if (!state.tags.length) {
      grid.innerHTML = '<div class="tag-empty">' +
        '<span class="tag-empty-ico"><svg><use href="#i-tag"/></svg></span>' +
        `<span class="tag-empty-text" title="${t("No classification results yet. First select AI Image Classification in the Album Generator Tool and run it, then come back here to see the tag photo wall.")}">` +
        `${t("No classification results yet. First select AI Image Classification in the Album Generator Tool and run it, then come back here to see the tag photo wall.")}</span>` +
        `<button type="button" class="tag-empty-btn" data-tag-action="classify">${t("Run classification ->")}</button></div>`;
      $('#tagWallHead').classList.add('hidden');
      return;
    }
    grid.innerHTML = state.tags.map((tag) => {
      const ico = TAG_ICO[tag.id] || 'i-tag';
      return `<button type="button" class="tag-card${tag.id === state.tagId ? ' active' : ''}" data-tag="${escapeHtml(tag.id)}">` +
        `<span class="ico"><svg><use href="#${ico}"/></svg></span>` +
        `<span class="meta"><span class="nm">${escapeHtml(tag.name)}</span>` +
        `<span class="ct">${t("{0} photos", Number(tag.count).toLocaleString())}</span></span></button>`;
    }).join('');
  }

  // 首次使用引导里的两个按钮：沿用侧栏工具入口的管理密码校验，不绕过登录。
  function goSetupTool(view) {
    const tab = view === 'import' ? $('#importTab') : $('#compressTab');
    if (!tab || tab.classList.contains('disabled')) return;
    if (view === 'import' && (importTool.cap?.adminEnabled || state.adminEnabled) && !state.admin) {
      importTool.pending = true;
      importTool.pendingTask = null;
      importTool.pendingView = 'import';
      showAdminModal();
      return;
    }
    switchView(view);
  }

  // 空态里的「去运行分类」：直达生成工具的 AI 分类模式，沿用原来的管理密码校验。
  function gotoClassify() {
    const tab = $('#importTab');
    if (!tab || tab.classList.contains('disabled')) return;
    if (importTool.cap?.adminEnabled && !state.admin) {
      importTool.pending = true;
      importTool.pendingTask = 'classify';
      importTool.pendingView = 'import';
      showAdminModal();
      return;
    }
    switchView('import');
    $('#impTask').value = 'classify';
    applyImportTask(true);
  }

  // 翻到标签照片墙深处时，标签卡片已经滚出屏幕；这个悬浮按钮一键回到顶部标签区。
  function updateTagToTop() {
    const btn = $('#tagToTop');
    if (!btn) return;
    const show = state.view === 'tags' && !!state.tagRels
      && $('#tagPanel').getBoundingClientRect().bottom < 80;
    btn.classList.toggle('hidden', !show);
  }

  async function selectTag(id) {
    if (state.tagId === id && state.tagRels) return;
    state.tagId = id;
    state.tagRels = null;
    renderTagCards();
    const tagObj = state.tags.find((x) => x.id === id);
    $('#tagWallTitle').textContent = tagObj ? tagObj.name : id;
    $('#tagWallCount').textContent = '';
    $('#tagWallHead').classList.remove('hidden');
    stage.innerHTML = `<div class="empty">${t("Loading this tag's photos...")}</div>`;
    try {
      const r = await fetch('/api/tags/list?id=' + encodeURIComponent(id) + '&t=' + Date.now(), { cache: 'no-store' });
      const d = r.ok ? await r.json() : { ok: false };
      state.tagRels = (d.ok && Array.isArray(d.rels)) ? d.rels : [];
    } catch (_) {
      state.tagRels = [];
    }
    render();
  }

  function tagItems() {
    if (!state.tagRels || !relToId) return [];
    const out = [];
    for (const rel of state.tagRels) {
      // AI 标签清单存的是分类时的历史 rel；沿 moves 链解析多跳移动
      const id = relToId.get(canonicalRel(rel));
      if (id === undefined) continue;
      const it = state.byId.get(id);
      if (it) out.push(it);
    }
    return out;
  }

  // ---------- 照片墙缩放档位（档位来自 config.json 的 wall.zoom_levels） ----------
  function buildZoomBar() {
    const seg = $('#zoomSeg');
    seg.innerHTML = '';
    for (const z of state.ui.zoom_levels) {
      const b = document.createElement('button');
      b.className = 'zoom-btn' + (z === state.zoom ? ' active' : '');
      b.type = 'button';
      b.dataset.zoom = z;
      b.textContent = z + '%';
      b.title = t("Photo wall shown at {0}%", z);
      b.addEventListener('click', () => {
        if (state.zoom === z) return;
        state.zoom = z;
        localStorage.setItem('pa_zoom', String(z));
        seg.querySelectorAll('.zoom-btn').forEach((x) => x.classList.toggle('active', x === b));
        // 重建照片墙会清空 DOM，先记住位置再还原，避免在深处切换档位时跳回顶部。
        const y = window.scrollY;
        render();
        window.scrollTo(0, y);
      });
      seg.appendChild(b);
    }
  }

  // ---------- 右侧年份拖动条（Immich 式 scrubber） ----------
  let railDragging = false, bubbleTimer = null, railTick = 0;

  function dateAt(scrollY) {
    const r = state.rail;
    if (!r || !r.offsets.length) return '';
    let lo = 0, hi = r.offsets.length - 1, ans = 0;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (r.offsets[mid].y <= scrollY) { ans = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return r.offsets[ans].day;
  }

  function buildRail() {
    const rail = $('#yearRail');
    const H = rail.clientHeight;
    const total = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    // 坐标来自预计算布局，不再读 DOM offsetTop（避免 3486 分组的强制回流）。
    // 时间线/收藏按天分组（YYYY-MM-DD），视频墙按月分组（YYYY-MM），两种都要能被拖动条识别。
    const labelRe = state.view === 'videos' ? /^\d{4}-\d{2}$/ : /^\d{4}-\d{2}-\d{2}$/;
    const origin = wallOriginShift();
    const offsets = (state.wall?.groups || [])
      .map((g) => ({ y: Math.max(0, g.y + origin - TOPBAR_H + 10), day: g.label || '' }))
      .filter((o) => labelRe.test(o.day));
    const years = new Map(), months = new Map();
    for (const o of offsets) {
      const y = o.day.slice(0, 4), m = o.day.slice(0, 7);
      if (!years.has(y)) years.set(y, o.y);
      if (!months.has(m)) months.set(m, o.y);
    }
    state.rail = { H, total, offsets, years };
    const toRail = (y) => Math.max(0, Math.min(H, (y / total) * H));
    const dots = $('#yrDots'), labels = $('#yrLabels');
    dots.innerHTML = ''; labels.innerHTML = '';

    let lastDot = -99;
    for (const [, y] of months) {
      const ry = toRail(y);
      if (ry - lastDot < 7) continue;   // 太密就只留稀疏圆点，像 Immich
      lastDot = ry;
      const d = document.createElement('span');
      d.style.top = ry + 'px';
      dots.appendChild(d);
    }
    let lastLabel = -99;
    for (const [yr, y] of years) {
      const ry = Math.max(14, Math.min(H - 14, toRail(y)));
      const b = document.createElement('button');
      b.type = 'button';
      b.dataset.year = yr;
      b.textContent = yr;
      b.style.top = ry + 'px';
      b.addEventListener('pointerdown', (e) => e.stopPropagation());
      b.addEventListener('click', (e) => {
        e.stopPropagation();
        window.scrollTo(0, state.rail.years.get(yr) || 0);
        updateRail();
      });
      if (ry - lastLabel >= 24) { labels.appendChild(b); lastLabel = ry; }
    }
    updateRail();
  }

  function updateRail() {
    const r = state.rail;
    if (!r || $('#yearRail').classList.contains('hidden')) return;
    const p = Math.max(0, Math.min(1, window.scrollY / r.total));
    $('#yrHandle').style.top = (p * r.H) + 'px';
    const yr = dateAt(window.scrollY).slice(0, 4);
    $('#yrLabels').querySelectorAll('button').forEach((b) =>
      b.classList.toggle('active', b.dataset.year === yr));
  }

  function showBubble(clientY) {
    const r = state.rail;
    if (!r) return;
    const py = Math.max(0, Math.min(r.H, clientY - $('#yearRail').getBoundingClientRect().top));
    const day = dateAt((py / r.H) * r.total);
    const b = $('#yrBubble');
    // 日期格式：2003 10（年 + 月，两位）
    b.textContent = day ? `${day.slice(0, 4)} ${day.slice(5, 7)}` : '';
    b.style.top = py + 'px';
    b.classList.remove('hidden');
  }

  function scrubTo(clientY) {
    const r = state.rail;
    if (!r) return;
    const py = Math.max(0, Math.min(r.H, clientY - $('#yearRail').getBoundingClientRect().top));
    window.scrollTo(0, (py / r.H) * r.total);
    updateRail();
    showBubble(clientY);
  }

  function hideBubbleSoon() {
    clearTimeout(bubbleTimer);
    bubbleTimer = setTimeout(() => $('#yrBubble').classList.add('hidden'), 600);
  }

  (function bindRail() {
    const rail = $('#yearRail');
    rail.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      railDragging = true;
      clearTimeout(bubbleTimer);
      try { rail.setPointerCapture(e.pointerId); } catch (_) {}
      scrubTo(e.clientY);
    });
    rail.addEventListener('pointermove', (e) => {
      if (railDragging) scrubTo(e.clientY); else showBubble(e.clientY);
    });
    const end = () => { if (railDragging) { railDragging = false; hideBubbleSoon(); } };
    rail.addEventListener('pointerup', end);
    rail.addEventListener('pointercancel', end);
    window.addEventListener('pointerup', end);
    rail.addEventListener('pointerleave', () => {
      if (!railDragging) $('#yrBubble').classList.add('hidden');
    });
    window.addEventListener('scroll', () => {
      if (railTick) return;
      railTick = requestAnimationFrame(() => {
        railTick = 0;
        if (state.wall && state.wall.groups.length && state.view !== 'map') updateVirtualWall();
        updateRail();
        updateTagToTop();
        updateDirToTop();
      });
    }, { passive: true });
  })();

  // ---------- 地图：MapLibre 离线街道底图 + 照片点位聚合 ----------
  // 底图读本地单文件存档 site/map.pmtiles（Esri 街道图，z1–6），由 pmtiles.js 提供瓦片；
  // 服务端必须支持 HTTP Range。pmtiles.js 缺失时退回 /maps/{z}/{x}/{y}.jpg 目录（兼容旧部署）。
  // 照片用 DOM 圆圈叠加：随机取 1–4 张现成缩略图前端拼成圆形拼贴，右上角挂张数角标；
  // 坐标改用 map.project() 投影——
  // 加拿大高纬度用旧的线性经纬度映射会和底图严重错位，必须走墨卡托投影。
  const MAP_MAX_Z = 6;  // 瓦片下到 z6，地图最大级别统一引用此值（勿散落写死）
  let mapBase = null;   // MapLibre 实例（只创建一次）
  let pmProtocolReady = false;  // pmtiles 协议只注册一次
  let mapCells = [];    // 当前聚合格 [{lat,lon,n,ids,el}]

  function gridSize(z) { return 2 ** (z + 2); } // 聚合格密度，随地图缩放翻倍

  function cellKey(lat, lon, z) {
    const n = gridSize(z);
    const x = Math.floor(((lon + 180) / 360) * n);
    const y = Math.floor(((90 - lat) / 180) * n);
    return `${x},${y}`;
  }

  function mapGridZ() {
    return mapBase ? Math.max(1, Math.min(MAP_MAX_Z, Math.round(mapBase.getZoom()))) : 3;
  }

  function initMapBase() {
    if (mapBase || typeof maplibregl === 'undefined') return;
    const usePmtiles = typeof pmtiles !== 'undefined';
    if (usePmtiles && !pmProtocolReady) {
      maplibregl.addProtocol('pmtiles', new pmtiles.Protocol().tile);
      pmProtocolReady = true;
    }
    mapBase = new maplibregl.Map({
      container: 'mapBase',
      style: {
        version: 8,
        sources: {
          streets: {
            type: 'raster',
            tiles: usePmtiles
              ? ['pmtiles:///map.pmtiles/{z}/{x}/{y}']
              : ['/maps/{z}/{x}/{y}.jpg'],
            tileSize: 256,
            minzoom: 1,
            maxzoom: MAP_MAX_Z,
            attribution: '© Esri'
          }
        },
        layers: [{ id: 'streets', type: 'raster', source: 'streets' }]
      },
      center: [0, 20],      // 默认世界视角（照片分布看全球）
      zoom: 2,
      minZoom: 1,
      maxZoom: MAP_MAX_Z,   // 瓦片只到 z6，放大到此为止，不靠 overzoom
      attributionControl: true,
      dragPan: true,
      dragRotate: false,
      pitchWithRotate: false
    });
    // 点击命中：圆圈是纯视觉层不拦截指针，交回 MapLibre 判断点到哪个格
    // 优先级：右上角数字角标 → 该区域全部照片墙；圆圈内某张拼贴图 → 灯箱打开该张
    mapBase.on('click', (e) => {
      for (let i = mapCells.length - 1; i >= 0; i--) {
        const c = mapCells[i];
        if (c.el.style.display === 'none' || !c.badgeEl) continue;
        const size = parseFloat(c.el.style.width);
        const bw = c.badgeEl.offsetWidth, bh = c.badgeEl.offsetHeight;
        const pad = 2;  // 只覆盖角标本身，避免抢走右上格照片的点击
        const x1 = c.x + size / 2 + 5 - bw - pad, x2 = c.x + size / 2 + 5 + pad;
        const y1 = c.y - size / 2 - 5 - pad, y2 = c.y - size / 2 - 5 + bh + pad;
        if (e.point.x >= x1 && e.point.x <= x2 && e.point.y >= y1 && e.point.y <= y2) {
          enterMapCellWall(c);
          return;
        }
      }
      let best = null, bestD = Infinity;
      for (const c of mapCells) {
        if (c.el.style.display === 'none') continue;
        const d = Math.hypot(e.point.x - c.x, e.point.y - c.y);
        const r = parseFloat(c.el.style.width) / 2 + 4;
        if (d <= r && d < bestD) { best = c; bestD = d; }
      }
      if (best) showCell(best, mosaicHitId(best, e.point));
    });
    // 平移只改位置；缩放跨档才重建聚合格（否则会闪）
    mapBase.on('move', positionCells);
    // 必须包一层：直接把 syncMapZoom 交给 on('zoom') 会把事件对象当 zOverride 传入 → NaN
    mapBase.on('zoom', () => syncMapZoom());
    mapBase.on('resize', positionCells);
  }

  function rebuildCells() {
    const canvas = $('#mapCanvas');
    const z = mapGridZ();
    // 有 GPS 标志但坐标损坏（NaN/越界）的记录必须排除：否则 cellKey 会得到 "NaN,NaN"，
    // positionCells 里 mapBase.project([NaN,NaN]) 抛错会中断整条 move/zoom 渲染链，
    // 表现为地图不刷新、滚轮和拖动失效（加号因先同步了 label 而看似“生效”）。
    const points = state.items.filter((it) => it.hasGps && !isHiddenRel(it.src)
      && Number.isFinite(it.lat) && Number.isFinite(it.lon)
      && it.lat >= -90 && it.lat <= 90 && it.lon >= -180 && it.lon <= 180);
    const cells = new Map();
    for (const it of points) {
      const k = cellKey(it.lat, it.lon, z);
      if (!cells.has(k)) cells.set(k, { lat: 0, lon: 0, n: 0, ids: [] });
      const c = cells.get(k);
      c.lat += it.lat; c.lon += it.lon; c.n++;
      c.ids.push(it.id);
    }
    canvas.innerHTML = '';
    mapCells = [];
    for (const c of cells.values()) {
      c.lat /= c.n; c.lon /= c.n;
      const size = Math.max(30, Math.min(56, 26 + Math.log2(c.n + 1) * 3.6));
      const el = document.createElement('div');
      el.className = 'map-cell';
      el.style.width = size + 'px';
      el.style.height = size + 'px';
      // 随机取 1–4 张现成缩略图在前端拼贴，不新增任何缩略图文件
      const mosaic = mapMosaicHtml(c.ids);
      el.innerHTML = mosaic.html + `<span class="map-cnt">${c.n}</span>`;
      el.title = t("{0} photos - {1}, {2}", c.n, c.lat.toFixed(3), c.lon.toFixed(3));
      canvas.appendChild(el);
      c.el = el;
      c.badgeEl = el.querySelector('.map-cnt');
      c.mosaicIds = mosaic.ids;   // 与 <img> 顺序一一对应，供点图命中具体照片
      mapCells.push(c);
    }
    positionCells();
  }

  // 随机取 1–4 张有现成缩略图的照片；CSS grid 裁成圆形拼贴，零后端改动。
  // 返回 {html, ids}，ids 顺序即拼贴格子顺序，以便点击时精确打开被点的那张。
  function mapMosaicHtml(ids, max = 4) {
    const pool = ids.slice();
    for (let i = pool.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [pool[i], pool[j]] = [pool[j], pool[i]];
    }
    const picked = [];
    for (const id of pool) {
      const u = thumbURL(id);
      if (u) picked.push({ id, u });
      if (picked.length >= max) break;
    }
    if (!picked.length) return { html: '', ids: [] };
    return {
      ids: picked.map((p) => p.id),
      html: `<div class="map-mosaic m${picked.length}">` +
        picked.map((p) => `<img loading="lazy" decoding="async" src="${escapeHtml(p.u)}" alt="">`).join('') +
        `</div>`
    };
  }

  // 按点击落点反推点到拼贴里的哪张（与 .map-mosaic.m1/m2/m3/m4 的 grid 布局一致）
  function mosaicHitId(c, p) {
    const ids = c.mosaicIds || [];
    if (!ids.length) return null;
    const size = parseFloat(c.el.style.width) || 50;
    const u = (p.x - c.x) / size + 0.5;
    const v = (p.y - c.y) / size + 0.5;
    let idx = 0;
    if (ids.length === 2) idx = u >= 0.5 ? 1 : 0;
    else if (ids.length === 3) idx = u < 0.5 ? 0 : (v < 0.5 ? 1 : 2);
    else if (ids.length >= 4) idx = (v < 0.5 ? 0 : 2) + (u < 0.5 ? 0 : 1);
    return ids[idx] || null;
  }

  function positionCells() {
    if (!mapBase) return;
    const W = $('#mapCanvas').clientWidth || window.innerWidth;
    const H = $('#mapCanvas').clientHeight || window.innerHeight;
    for (const c of mapCells) {
      // 兜底：任何非有限坐标都跳过，绝不把 NaN 交给 project（会抛错中断整批定位）
      if (!Number.isFinite(c.lon) || !Number.isFinite(c.lat)) continue;
      const p = mapBase.project([c.lon, c.lat]);
      if (p.x < -100 || p.x > W + 100 || p.y < -100 || p.y > H + 100) {
        c.el.style.display = 'none';
      } else {
        c.el.style.display = '';
        c.el.style.left = p.x + 'px';
        c.el.style.top = p.y + 'px';
        c.x = p.x; c.y = p.y;   // 缓存屏幕坐标，供地图 click 命中圆圈
      }
    }
  }

  function renderMap() {
    $('#zoomTools').classList.add('hidden');
    stage.classList.add('hidden');
    mapWrap.classList.remove('hidden');
    const visible = state.items.filter((it) => !isHiddenRel(it.src)).length;
    counter.textContent = t("{0} photos", visible.toLocaleString());
    initMapBase();
    if (!mapBase) return;
    requestAnimationFrame(() => {
      mapBase.resize();
      state.mapZoom = mapGridZ();
      $('#mapZoomLabel').textContent = 'z' + state.mapZoom;
      rebuildCells();
    });
  }

  function mapCellLabel(c) {
    // 标题取该聚合格里出现最多的地名，退化到中心坐标，让「该区域全部照片」更像地区页
    const names = new Map();
    const unknown = t('Unknown region');
    for (const id of c.ids) {
      const it = state.byId?.get(id);
      if (!it) continue;
      const name = regionInfo(it).name;
      if (name && name !== unknown) names.set(name, (names.get(name) || 0) + 1);
    }
    let label = '', top = 0;
    for (const [name, n] of names) if (n > top) { top = n; label = name; }
    return label || `${c.lat.toFixed(2)}, ${c.lon.toFixed(2)}`;
  }
  // 点圆圈内某张拼贴图 → 灯箱打开该张；state.current 仍是整格 ids，←/→ 可继续翻
  function showCell(c, startId) {
    state.lbFromMap = { ids: c.ids.slice(), label: mapCellLabel(c) };
    state.current = c.ids;
    openLightbox(startId && c.ids.includes(startId) ? startId : c.ids[0]);
  }
  // 点右上角数字角标 → 直接进入该区域全部照片墙（复用现有虚拟照片墙 + 返回地图）
  function enterMapCellWall(c) {
    state.lbFromMap = { ids: c.ids.slice(), label: mapCellLabel(c) };
    openMapCellWall();
  }
  // 从灯箱或数字角标进入「该区域全部照片」：复用现有虚拟照片墙，顶部带返回地图入口。
  function openMapCellWall() {
    const from = state.lbFromMap;
    if (!from) return;
    closeLB();
    state.mapCellIds = new Set(from.ids);
    state.mapCellTitle = from.label;
    state.view = 'timeline';
    setActiveTab('timeline');
    state.query = '';
    $('#search').value = '';
    window.scrollTo(0, 0);
    render();
  }

  // ---------- 灯箱 ----------
  let lbIndex = 0;
  const infoState = { open: false, token: 0, cache: new Map() };
  function currentItem() {
    const id = state.current[lbIndex];
    return state.byId?.get(id) || state.items.find((x) => x.id === id) || null;
  }
  function openLightbox(id) {
    const idx = state.current.indexOf(id);
    lbIndex = idx >= 0 ? idx : 0;
    showCurrent();
    lightbox.classList.remove('hidden');
    document.body.classList.add('lb-open');   // 锁定背景滚动，滚轮不穿透照片墙
  }
  function showCurrent() {
    if (!state.current.length) return;
    const id = state.current[lbIndex];
    const it = currentItem();
    if (!it) return;
    const media = $('#lbMedia');
    resetZoom();   // 换照片/视频时放大状态复位
    media.innerHTML = '';
    const url = photoURL(id);
    $('#lbMotion').classList.add('hidden');
    $('#lbZoom').classList.toggle('hidden', !!it.isVideo);   // 视频有原生控制条，不做放大拖拽
    if (it.isVideo) {
      const v = document.createElement('video');
      v.src = url; v.controls = true; v.autoplay = true;
      media.appendChild(v);
    } else {
      // 先用已缓存缩略图占位，原图加载完成后淡入，避免切图瞬间空白
      const tu = thumbURL(id);
      let ph = null;
      if (tu) {
        ph = document.createElement('div');
        ph.className = 'lb-ph';
        ph.style.backgroundImage = 'url("' + tu.replace(/"/g, '%22') + '")';
        media.appendChild(ph);
      }
      const img = document.createElement('img');
      img.src = url; img.alt = it.name;
      img.addEventListener('load', () => { img.classList.add('loaded'); ph?.remove(); }, { once: true });
      img.addEventListener('error', () => ph?.remove(), { once: true });
      media.appendChild(img);
      if (it.isLive && it.liveVideo) {
        // 动态图：默认静态大图，点按钮切换到动态视频
        const btn = $('#lbMotion');
        btn.classList.remove('hidden');
        btn.onclick = () => {
          if (media.querySelector('video')) return;
          const v = document.createElement('video');
          v.src = videoURL(it.liveVideo);
          v.controls = true; v.autoplay = true; v.loop = true;
          media.innerHTML = '';
          media.appendChild(v);
          resetZoom();
          $('#lbZoom').classList.add('hidden');
        };
      }
    }
    // 左上角只留序号；文件名放到底部信息行下面单独一行（信息面板打开时 meta 隐藏，面板里本来就有文件名）。
    $('#lbTitle').textContent = `${lbIndex + 1} / ${state.current.length}`;
    const mapBtn = $('#lbMapAll');
    mapBtn.classList.toggle('hidden', !state.lbFromMap);
    if (state.lbFromMap) {
      mapBtn.dataset.count = String(state.lbFromMap.ids.length);
      mapBtn.querySelector('span').textContent = t('View all {0} photos in this area', state.lbFromMap.ids.length);
    }
    $('#lbDownload').href = url;
    $('#lbDownload').download = it.name;
    syncLbFav(it.src);
    const parts = [it.day, placeShort(it), it.camera, fmtSize(it.size)].filter(Boolean);
    const meta = $('#lbMeta');
    meta.replaceChildren();
    const metaLine = document.createElement('div');
    metaLine.textContent = parts.join(' · ');
    const metaName = document.createElement('div');
    metaName.className = 'lb-meta-name';
    metaName.textContent = it.name;
    meta.append(metaLine, metaName);
    syncLbTrash();
    if (infoState.open) loadInfo(it);
  }

  // ---------- 灯箱放大镜 ----------
  // 状态：zoom.on 为是否放大；scale 倍率；tx/ty 平移像素；drag 拖动中。
  // 放大 = 图片按 max(宽比, 高比) 撑满可见区（cover），超出部分拖动查看；滚轮在 cover 基础上继续放大。
  const zoomState = { on: false, scale: 1, base: 1, tx: 0, ty: 0, drag: false,
    sx: 0, sy: 0, ox: 0, oy: 0, pointerId: null };
  function zoomTarget() { return $('#lbMedia img') || $('#lbMedia video'); }
  function resetZoom() {
    const z = zoomState;
    z.on = false; z.scale = 1; z.tx = 0; z.ty = 0; z.drag = false;
    $('#lbMedia').classList.remove('zoomed', 'dragging');
    $('#lbZoom').classList.remove('zoomed');
    const el = zoomTarget(); if (el) el.style.transform = '';
    syncZoomLabel();
  }
  function syncZoomLabel() {
    const b = $('#lbZoom');
    const msg = zoomState.on ? 'Restore fit' : 'Zoom to fill';
    b.title = t(msg); b.setAttribute('aria-label', t(msg));
    b.dataset.i18nTitle = msg; b.dataset.i18nAria = msg;
  }
  function clampZoomPan() {
    const z = zoomState, m = $('#lbMedia'), el = zoomTarget();
    if (!el) return;
    const box = m.getBoundingClientRect();
    const nat = el.getBoundingClientRect();
    // 未放大时 nat 就是适配尺寸；用 transform 前的基准尺寸算可拖范围。
    const w = nat.width / (z.on ? z.scale : 1), h = nat.height / (z.on ? z.scale : 1);
    const mx = Math.max(0, (w * z.scale - box.width) / 2) + 24;
    const my = Math.max(0, (h * z.scale - box.height) / 2) + 24;
    z.tx = Math.max(-mx, Math.min(mx, z.tx));
    z.ty = Math.max(-my, Math.min(my, z.ty));
  }
  function applyZoom() {
    const z = zoomState, el = zoomTarget();
    if (!el || !z.on) return;
    clampZoomPan();
    el.style.transform = `translate(${z.tx}px, ${z.ty}px) scale(${z.scale})`;
  }
  function toggleZoom(force) {
    const z = zoomState, el = zoomTarget();
    if (!el) return;
    const want = force === undefined ? !z.on : !!force;
    if (!want) { resetZoom(); return; }
    if (z.on) return;
    const m = $('#lbMedia'), box = m.getBoundingClientRect(), r = el.getBoundingClientRect();
    if (!box.width || !box.height || !r.width || !r.height) return;
    // 放大到填满可见区：取宽高比例的较大者，保证两个方向都盖住。
    z.base = Math.max(box.width / r.width, box.height / r.height);
    z.scale = z.base; z.tx = 0; z.ty = 0; z.on = true;
    m.classList.add('zoomed');
    $('#lbZoom').classList.add('zoomed');
    syncZoomLabel();
    applyZoom();
  }
  function wheelZoom(e) {
    // 滚轮绑定到整个灯箱，不能只绑在图片上：黑边/工具栏/nav 上滚动也要吞掉，
    // 否则会穿透到被遮住的照片墙。信息面板内部需要自身滚动，单独放行。
    if (lightbox.classList.contains('hidden')) return;
    if (e.target.closest && e.target.closest('.info-panel')) return;
    e.preventDefault();
    const z = zoomState;
    if (!z.on) {
      // 未放大时向上滚进入放大，向下滚吞掉即可（不穿透背景）
      if (e.deltaY < 0) toggleZoom(true);
      return;
    }
    const f = e.deltaY < 0 ? 1.12 : 1 / 1.12;
    const next = z.scale * f;
    if (next < z.base) { resetZoom(); return; }   // 缩到最小还原为适应
    z.scale = Math.min(z.base * 6, next);
    applyZoom();
  }
  function startZoomDrag(e) {
    const z = zoomState, m = $('#lbMedia');
    if (!z.on || e.button !== 0) return;
    z.drag = true; z.sx = e.clientX; z.sy = e.clientY; z.ox = z.tx; z.oy = z.ty;
    z.pointerId = e.pointerId;
    m.classList.add('dragging');
    try { m.setPointerCapture(e.pointerId); } catch (_) {}
    e.preventDefault();
  }
  function moveZoomDrag(e) {
    const z = zoomState;
    if (!z.drag) return;
    z.tx = z.ox + (e.clientX - z.sx);
    z.ty = z.oy + (e.clientY - z.sy);
    applyZoom();
  }
  function endZoomDrag() {
    const z = zoomState, m = $('#lbMedia');
    if (!z.drag) return;
    z.drag = false;
    m.classList.remove('dragging');
    if (z.pointerId != null) { try { m.releasePointerCapture(z.pointerId); } catch (_) {} z.pointerId = null; }
  }

  // ---------- 灯箱信息面板 ----------
  function setRow(rowId, primary, secondary) {
    const row = $('#' + rowId);
    if (!row) return;
    const a = String(primary || ''), b = String(secondary || '');
    const p = row.querySelector('.info-primary');
    const s = row.querySelector('.info-secondary');
    if (p) p.textContent = a;
    if (s) s.textContent = b;
    row.classList.toggle('hidden', !a && !b);
  }
  function fmtTaken(value) {
    const m = String(value || '').match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/);
    if (!m) return String(value || '');
    const [, y, mo, d, h, mi, s] = m;
    const dt = new Date(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s));
    const week = [t("Sun"), t("Mon"), t("Tue"), t("Wed"), t("Thu"), t("Fri"), t("Sat")][dt.getDay()];
    return t("{0}-{1}-{2} {3} {4}:{5}:{6}", y, Number(mo), Number(d), week, h, mi, s);
  }
  function coordText(lat, lon) {
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return '';
    const ns = lat >= 0 ? 'N' : 'S';
    const ew = lon >= 0 ? 'E' : 'W';
    return `${Math.abs(lat).toFixed(4)}°${ns} ${Math.abs(lon).toFixed(4)}°${ew}`;
  }
  function renderInfo(info, it) {
    const type = String(info.file_type || (it.name.split('.').pop() || '')).toUpperCase();
    const fileType = type === 'JPG' ? 'JPEG' : type;
    const w = Number(info.width) || it.w || 0;
    const h = Number(info.height) || it.h || 0;
    setRow('infoRowFile',
      [fileType, w && h ? `${w} × ${h}` : '', info.size ? fmtSize(info.size) : ''].filter(Boolean).join(' · '),
      [info.name || it.name, info.path && info.path !== (info.name || it.name) ? info.path : ''].filter(Boolean).join(' · '));

    const taken = info.taken || it.day;
    const timeNote = info.taken_source === 'file_mtime' ? t("File time (original has no capture time)") : t("EXIF capture time");
    setRow('infoRowTime', fmtTaken(taken),
      info.error ? info.error : (`${timeNote}${info.tz ? ' · ' + info.tz : ''}`));

    const camera = info.camera || it.camera || '';
    const expo = [info.iso, info.exposure].filter(Boolean).join(' · ');
    setRow('infoRowCamera', camera, expo);

    const lens = info.lens || info.lens_spec ||
      [info.focal, info.aperture].filter(Boolean).join(' ');
    const lensSub = [info.lens && info.lens_spec ? info.lens_spec : '',
      info.focal35 ? t("Equivalent {0}", info.focal35) : ''].filter(Boolean).join(' · ');
    setRow('infoRowLens', lens, lensSub);

    const lat = Number.isFinite(info.lat) ? info.lat : (it.hasGps ? it.lat : NaN);
    const lon = Number.isFinite(info.lon) ? info.lon : (it.hasGps ? it.lon : NaN);
    const coords = coordText(lat, lon);
    const geo = it.placeGeo || {};
    const names = [];
    for (const n of [geo.zh || it.place, geo.en]) {
      if (n && !names.includes(n)) names.push(n);
    }
    const full = [geo.zh_full, geo.en_full && geo.en_full !== geo.zh_full ? geo.en_full : '']
      .filter(Boolean).join(' / ');
    setRow('infoRowPlace', names.join(' / ') || (coords ? t("Shooting location") : ''),
      [full, coords, info.alt || ''].filter(Boolean).join(' · '));
  }
  // 静态 EXIF 表：生成期在电脑上提取好写进 /data/exif.json，路由器上只需静态文件服务，
  // 不需要 Pillow。首次点 Info 时整表拉一次进内存，之后按 id 直接取，无逐张网络请求。
  let exifPromise = null;
  function loadExifTable() {
    if (state.exif) return Promise.resolve(state.exif);
    if (!exifPromise) {
      exifPromise = fetch(`/data/exif.json?t=${Date.now()}`)
        .then((res) => { if (!res.ok) throw new Error('exif.json HTTP ' + res.status); return res.json(); })
        .then((data) => { state.exif = data.items || []; return state.exif; })
        .catch((e) => { exifPromise = null; throw e; });
    }
    return exifPromise;
  }
  async function loadInfo(it) {
    if (!it) return;
    const token = ++infoState.token;
    $('#infoTitle').textContent = it.name;
    const loading = $('#infoLoading');
    const base = {
      ok: true, name: it.name, path: it.src,
      file_type: (it.name.split('.').pop() || '').toUpperCase(),
      width: it.w, height: it.h, size: it.size, taken: it.day,
      taken_source: it.isVideo ? 'file_mtime' : '',
    };
    renderInfo(base, it);
    if (it.isVideo) { loading.classList.add('hidden'); return; }

    // 优先读静态表；缺表（旧数据未生成 exif.json）时回退到 /api/info，
    // 保证升级前的相册在电脑上仍能显示完整信息。
    try {
      const table = await loadExifTable();
      if (token !== infoState.token) return;
      const detail = table[it.id];
      if (detail) {
        renderInfo({ ...detail, name: detail.name || it.name, path: detail.path || it.src }, it);
        infoState.cache.set(it.id, detail);
      } else {
        // 表存在但这一张没有条目：可能是视频或坏图，保持基础信息即可。
        const cached = infoState.cache.get(it.id);
        if (cached) renderInfo(cached, it);
        else {
          try {
            const res = await fetch(`/api/info?id=${it.id}&ts=${it.ts || 0}`);
            const data = await res.json();
            if (token !== infoState.token) return;
            if (data.ok) { infoState.cache.set(it.id, data); renderInfo(data, it); }
          } catch (_) { /* 兜底失败也不影响照片墙 */ }
        }
      }
    } catch (e) {
      if (token !== infoState.token) return;
      const cached = infoState.cache.get(it.id);
      if (cached) { renderInfo(cached, it); return; }
      try {
        const res = await fetch(`/api/info?id=${it.id}&ts=${it.ts || 0}`);
        const data = await res.json();
        if (token !== infoState.token) return;
        if (data.ok) { infoState.cache.set(it.id, data); renderInfo(data, it); }
        else renderInfo({ error: t("EXIF data not generated - run python gen_album.py --refresh-exif") }, it);
      } catch (_) {
        renderInfo({ error: t("EXIF data not generated - run python gen_album.py --refresh-exif") }, it);
      }
    } finally {
      if (token === infoState.token) loading.classList.add('hidden');
    }
  }
  function setInfoOpen(open) {
    infoState.open = !!open;
    resetZoom();   // 信息面板开合会改变可用区域，放大状态复位
    lightbox.classList.toggle('info-open', infoState.open);
    $('#infoPanel').classList.toggle('hidden', !infoState.open);
    $('#lbInfo').classList.toggle('active', infoState.open);
    $('#lbInfo').setAttribute('aria-expanded', String(infoState.open));
    if (infoState.open) loadInfo(currentItem());
    else infoState.token++;
  }
  // 灯箱垃圾桶：回收站接口需要管理模式；回收站视图里的照片已经在回收站，不再显示删除。
  function syncLbTrash() {
    const it = currentItem();
    const show = state.admin && state.view !== 'trash' && !!it && !isHiddenRel(it.src);
    $('#lbTrash').classList.toggle('hidden', !show);
    syncLbPrivate();
  }
  // 灯箱隐藏按钮：已隐藏时显示「取消隐藏」图标与标题。
  function syncLbPrivate() {
    const it = currentItem();
    const btn = $('#lbPrivate');
    const show = state.admin && state.view !== 'trash' && !!it && !isHiddenRel(it.src);
    const on = show && isPrivateRel(it.src);
    btn.classList.toggle('hidden', !show);
    btn.classList.toggle('on', on);
    btn.querySelector('use').setAttribute('href', on ? '#i-unprivate' : '#i-private');
    btn.title = on ? t("Unhide") : t("Hide");
    btn.setAttribute('aria-label', btn.title);
  }
  async function togglePrivateCurrent() {
    if (!state.admin) return;
    const it = currentItem();
    if (!it || !it.src || isHiddenRel(it.src)) return;
    const add = !isPrivateRel(it.src);
    try {
      const obj = await apiPost('/api/admin/private', {rels: [it.src], add});
      if (!obj.ok) { toast(obj.error || t("Operation failed"), 'error'); return; }
      await loadPrivate();
      state.dirTree = null; state.diskDirsLoaded = false;
      state.regions = null;
      state.tagLoaded = false;
      syncAlbumStats();
      render();
      if (state.view === 'private' && !add) {
        if (!state.current.length) closeLB();
        else { lbIndex = Math.min(lbIndex, state.current.length - 1); showCurrent(); }
      } else {
        syncLbTrash();
      }
      toast(add ? t("Hidden {0} photos", 1) : t("Unhid {0} photos", 1));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }
  async function recycleCurrent() {
    if (!state.admin) return;
    const it = currentItem();
    if (!it || isHiddenRel(it.src)) return;
    if (!await askConfirm({
      title: t("Move this photo to trash?"),
      message: t("Original and thumbnail move together into .albumdata/recyclebin under the album folder; metadata is kept."),
      okText: t("Move to trash"),
    })) return;
    try {
      const obj = await apiPost('/api/admin/recycle', {rels: [it.src], ids: [it.id]});
      if (!obj.ok) { toast(obj.error || t("Operation failed"), 'error'); return; }
      const moved = (obj.moved || []).map((r) => String(r).replace(/\\/g, '/'));
      if (!moved.length) { toast(t("Operation failed"), 'error'); return; }
      const idx = state.current.indexOf(it.id);
      if (idx >= 0) state.current.splice(idx, 1);
      if (!state.current.length) { closeLB(); }
      else { if (lbIndex >= state.current.length) lbIndex = 0; showCurrent(); }
      await reloadIndex();
      toast(t("Moved {0} photos to trash{1}.", moved.length, (obj.missing || []).length ? `, ${obj.missing.length} failed` : ''));
    } catch (e) { toast(t("Request failed: ") + e, 'error'); }
  }
  function closeLB() {
    lightbox.classList.add('hidden');
    state.lbFromMap = null;
    $('#lbMapAll').classList.add('hidden');
    document.body.classList.remove('lb-open');  // 解锁背景滚动
    resetZoom();
    const v = $('#lbMedia video'); if (v) v.pause();
  }
  function navLB(delta) {
    if (!state.current.length) return;
    lbIndex = (lbIndex + delta + state.current.length) % state.current.length;
    showCurrent();
  }
  // 收藏以服务端 .albumdata/favorites.txt 为准；localStorage 只做离线兜底和旧数据迁移。
  async function loadFavorites() {
    let serverRels = null;
    try {
      const r = await fetch('/api/favorites?t=' + Date.now(), { cache: 'no-store' });
      const d = await r.json();
      if (d.ok && Array.isArray(d.rels)) serverRels = d.rels.filter((s) => typeof s === 'string' && s);
    } catch (_) {}
    const migrated = new Set();
    try {
      const local = JSON.parse(localStorage.getItem('pa_fav') || '[]');
      for (const v of local) {
        if (typeof v === 'string' && v) migrated.add(v);
        else { const it = state.byId.get(v); if (it && it.src) migrated.add(it.src); }
      }
    } catch (_) {}
    // 老版本只存了浏览器：首次升级、服务端还没收藏时，把本地这份补写过去。
    if (serverRels && serverRels.length === 0 && migrated.size) {
      for (const rel of migrated) {
        try {
          await fetch('/api/favorites', { method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ rel, add: true }) });
        } catch (_) { /* 离线时保留本地，下次再试 */ }
      }
      serverRels = [...migrated];
    }
    state.favSet = new Set(serverRels || [...migrated]);
    localStorage.setItem('pa_fav', JSON.stringify([...state.favSet]));
  }

  function setServerFav(rel, add) {
    fetch('/api/favorites', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rel, add }) }).catch(() => {});
  }

  // 照片墙上的收藏按钮：按稳定 rel 写回服务端，只更新当前按钮；收藏视图里要重排。
  function toggleTileFav(src, btn) {
    if (!src) return;
    const on = !state.favSet.has(src);
    if (on) state.favSet.add(src); else state.favSet.delete(src);
    localStorage.setItem('pa_fav', JSON.stringify([...state.favSet]));
    setServerFav(src, on);
    btn.classList.toggle('on', on);
    btn.title = on ? t("Remove favorite") : t("Favorite");
    // 收藏夹里列表已定格：取消收藏只熄灭爱心，照片留在当前页，下次进入才移除。
    if (state.view === 'favorites' && state.favSnapshot) return;
    if (state.view === 'favorites') render();
  }

  function toggleFav() {
    if (state.view === 'trash' || !state.current.length) return;
    const it = currentItem();
    if (!it || !it.src) return;
    // 收藏按 rel 存，重建相册后依然指向同一张照片。
    if (state.favSet.has(it.src)) state.favSet.delete(it.src); else state.favSet.add(it.src);
    localStorage.setItem('pa_fav', JSON.stringify([...state.favSet]));
    setServerFav(it.src, state.favSet.has(it.src));
    syncLbFav(it.src);
    syncTileFavButtons(it.src);
  }

  // 灯箱里改收藏时，同步当前墙上对应照片的爱心（收藏夹快照列表不重排）。
  function syncTileFavButtons(src) {
    document.querySelectorAll('.fav-box[data-src]').forEach((btn) => {
      if (btn.dataset.src !== src) return;
      const on = state.favSet.has(src);
      btn.classList.toggle('on', on);
      btn.title = on ? t("Remove favorite") : t("Favorite");
    });
  }

  // 灯箱收藏按钮：同步爱心实心/空心，与照片墙一致；回收站里隐藏。
  function syncLbFav(src) {
    const btn = $('#lbFav');
    const hide = state.view === 'trash';
    const on = !hide && state.favSet.has(src);
    btn.classList.toggle('hidden', hide);
    btn.classList.toggle('on', on);
    btn.title = on ? t("Remove favorite") : t("Favorite");
  }

  // ---------- 明暗主题（dark mode 黑夜模式） ----------
  // 默认黑夜；localStorage 记住选择。head 里的同步脚本先打 class，避免刷新闪白。
  function syncThemeToggle() {
    const dark = !document.documentElement.classList.contains('light');
    const btn = $('#darkToggle');
    btn.classList.toggle('on', dark);
    btn.setAttribute('aria-pressed', dark ? 'true' : 'false');
    btn.querySelector('.pill-ico use').setAttribute('href', dark ? '#i-moon' : '#i-sun');
  }
  $('#darkToggle').addEventListener('click', () => {
    const dark = document.documentElement.classList.toggle('light') === false;
    localStorage.setItem('pa_theme', dark ? 'dark' : 'light');
    syncThemeToggle();
  });
  syncThemeToggle();

  // 相册生成工具事件
  $('#impStart').addEventListener('click', startImport);
  $('#impStop').addEventListener('click', stopImport);
  $('#impMode').addEventListener('change', () => {
    // 切到完整重建时默认不勾选强制刷新缩略图；已有缩略图直接复用，
    // 用户仍可手动勾上强制重画；renderImportStatus 轮询不会覆盖该选择。
    if ($('#impMode').value === 'full') $('#impRegen').checked = false;
    renderImportStatus();
  });
  $('#impTask').addEventListener('change', () => applyImportTask(true));
  $('#clsThreads').addEventListener('input', () => { $('#clsThreads').dataset.touched = '1'; });
  $('#cmpWorkers').addEventListener('input', () => { $('#cmpWorkers').dataset.touched = '1'; });
  $('#rtDepsBtn').addEventListener('click', () => startSetup('deps'));
  $('#rtModelBtn').addEventListener('click', () => startSetup('model'));
  $('#rtCancel').addEventListener('click', stopSetup);

  $('#cmpEncoder').addEventListener('change', () => { applyVideoQuality(); applyEncodingSpeed(); });
  $('#cmpTarget').addEventListener('input', syncTargetHint);
  $('#cmpStart').addEventListener('click', startTranscode);
  $('#cmpStop').addEventListener('click', stopTranscode);
  $('#cmpBackupEntry').addEventListener('click', openBackupPanel);
  $('#bkBack').addEventListener('click', closeBackupPanel);
  $('#bkBrowse').addEventListener('click', () => openDirModal('#bkSource'));
  $('#bkScan').addEventListener('click', startBackupScan);
  $('#bkCancel').addEventListener('click', stopBackupScan);
  $('#bkMoveConfirm').addEventListener('click', confirmBackupMove);
  $('#bkExport').addEventListener('click', exportBackup);
  $('#bkSelectAll').addEventListener('change', (e) => {
    document.querySelectorAll('.bk-move-chk:not(:disabled)').forEach((c) => { c.checked = e.target.checked; });
    updateBkMoveButton();
  });
  $('#bkMoveRows').addEventListener('change', updateBkMoveButton);
  $('#cmpBrowse').addEventListener('click', () => openDirModal('#cmpSource'));
  $('#cmpTargetBrowse').addEventListener('click', () => openDirModal('#cmpTarget'));
  $('#dirCancel').addEventListener('click', () => $('#dirModal').classList.add('hidden'));
  $('#dirPick').addEventListener('click', pickDir);
  $('#dirPathInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); loadDir($('#dirPathInput').value.trim()); }
  });
  $('#dirPathInput').addEventListener('change', () => loadDir($('#dirPathInput').value.trim()));
  $('#dirModal .modal-backdrop').addEventListener('click', () => $('#dirModal').classList.add('hidden'));
  $('#dirList').addEventListener('click', (e) => {
    const item = e.target.closest('.dir-item');
    if (!item) return;
    const row = $('#dirList')._rows?.[Number(item.dataset.i)];
    if (!row) return;
    // 「返回上级」是导航按钮，单击直接上去；普通目录单击只选中，双击才进入。
    if (row.up) { loadDir(row.path); return; }
    $('#dirPathInput').value = row.path;
    dirTool.current = row.path;
  });
  $('#dirList').addEventListener('dblclick', (e) => {
    const item = e.target.closest('.dir-item');
    if (!item) return;
    const row = $('#dirList')._rows?.[Number(item.dataset.i)];
    if (row && !row.up) loadDir(row.path);  // 上级行已由 click 处理，避免重复请求
  });

  // 页面切后台立即停掉工具轮询；回前台只补一次状态，有任务才恢复轮询。
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { setImportPoll(0); setTransPoll(0); return; }
    if (!importPanel.classList.contains('hidden')) refreshImportStatus();
    if (!compressPanel.classList.contains('hidden')) refreshTransStatus();
  });

  // ---------- 事件 ----------
  $('#setupImportBtn').addEventListener('click', () => goSetupTool('import'));
  $('#setupCompressBtn').addEventListener('click', () => goSetupTool('compress'));

  $('#tabs').addEventListener('click', async (e) => {
    const btn = e.target.closest('.tab');
    if (!btn) return;
    if ((btn.dataset.view === 'trash' || btn.dataset.view === 'private') && !state.admin) {
      // 未登录点回收站/隐藏照片：直接弹管理登录，登录后自动进入目标视图。
      importTool.pending = true;
      importTool.pendingTask = null;
      importTool.pendingView = btn.dataset.view;
      showAdminModal();
      return;
    }
    if (btn.classList.contains('disabled')) return;
    if (btn.dataset.view === 'import' && importTool.cap?.adminEnabled && !state.admin) {
      importTool.pending = true;
      importTool.pendingTask = null;
      importTool.pendingView = 'import';
      showAdminModal();
      return;
    }
    document.querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
    btn.classList.add('active');
    const nextView = btn.dataset.view;
    if (nextView === 'favorites') state.favSnapshot = new Set(state.favSet);
    else if (state.view === 'favorites') state.favSnapshot = null;
    if (nextView === 'regions') { state.regionFilter = null; state.regions = null; }
    state.view = nextView;
    state.albumFilter = 0;
    // 每次从侧栏进入目录视图都回到根目录；视图内切换靠面包屑/卡片，不重置。
    if (state.view === 'dirs') { state.dirPath = ''; state.query = ''; $('#search').value = ''; }
    clearSelection();
    // 回收站数据独立加载（按 rel），加载完再渲染照片墙。
    if (state.view === 'trash') {
      stage.innerHTML = `<div class="empty">${t("Loading trash...")}</div>`;
      await loadTrash();
    }
    if (state.view === 'tags') {
      $('#tagWallHead').classList.add('hidden');
      await loadTags();
    }
    render();
  });

  $('#tagGrid').addEventListener('click', (e) => {
    const action = e.target.closest('[data-tag-action]');
    if (action) {
      if (action.dataset.tagAction === 'classify') gotoClassify();
      return;
    }
    const card = e.target.closest('.tag-card');
    if (card) selectTag(card.dataset.tag);
  });
  $('#tagToTop').addEventListener('click', () => window.scrollTo(0, 0));

  $('#regionGrid').addEventListener('click', (e) => {
    const card = e.target.closest('.region-card');
    if (!card) return;
    state.regionFilter = card.dataset.region;
    state.query = '';
    $('#search').value = '';
    window.scrollTo(0, 0);
    render();
  });
  $('#regionBack').addEventListener('click', () => {
    state.regionFilter = null;
    window.scrollTo(0, 0);
    render();
  });

  // 目录页事件：面包屑与卡片都用 data-path 导航；回到目录按钮秒回顶部。
  $('#dirCrumb').addEventListener('click', (e) => {
    const cb = e.target.closest('.cb');
    if (cb) openDir(cb.dataset.path);
  });
  $('#dirGrid').addEventListener('click', (e) => {
    const card = e.target.closest('.dir-card');
    if (card) openDir(card.dataset.path);
  });
  $('#dirFlatGrid').addEventListener('click', (e) => {
    const card = e.target.closest('.dir-card');
    if (card) openDir(card.dataset.path);
  });
  $('#dirExpand').addEventListener('click', () => {
    state.dirFlat = !state.dirFlat;
    renderDirPanel();
  });
  $('#dirToTop').addEventListener('click', () => window.scrollTo(0, 0));

  // 管理模式事件
  $('#adminBtn').addEventListener('click', showAdminModal);
  $('#adminCancel').addEventListener('click', () => $('#adminModal').classList.add('hidden'));
  $('#adminModal .modal-backdrop').addEventListener('click', () => $('#adminModal').classList.add('hidden'));
  $('#adminSubmit').addEventListener('click', doLogin);
  $('#adminPwd').addEventListener('keydown', (e) => { if (e.key === 'Enter') doLogin(); });
  $('#selClear').addEventListener('click', clearSelection);
  $('#selExit').addEventListener('click', doLogout);
  $('#selDownload').addEventListener('click', doDownload);
  $('#selCover').addEventListener('click', doSetCover);
  $('#albumMoreBtn').addEventListener('click', (e) => { e.stopPropagation(); toggleAlbumMore(); });
  $('#uploadBtn').addEventListener('click', () => { closeAlbumMore(); openUploadModal(); });
  $('#uploadCancel').addEventListener('click', () => $('#uploadModal').classList.add('hidden'));
  $('#uploadModal .modal-backdrop').addEventListener('click', () => $('#uploadModal').classList.add('hidden'));
  $('#uploadPickFiles').addEventListener('click', () => { $('#uploadModal').classList.add('hidden'); $('#uploadFiles').click(); });
  $('#uploadPickFolder').addEventListener('click', () => { $('#uploadModal').classList.add('hidden'); $('#uploadFolder').click(); });
  $('#uploadFiles').addEventListener('change', (e) => { handleUploadSelection(e.target.files, false); e.target.value = ''; });
  $('#uploadFolder').addEventListener('change', (e) => { handleUploadSelection(e.target.files, true); e.target.value = ''; });
  $('#taskHudRing').addEventListener('click', () => {
    const det = $('#taskHudDetail');
    det.classList.toggle('hidden');
    $('#taskHud').classList.toggle('expanded', !det.classList.contains('hidden'));
    if (hudRuntime.model) renderTaskHud(hudRuntime.model);
  });
  $('#taskHudClose').addEventListener('click', () => {
    clearTimeout(hudRuntime.hideTimer);
    hudRuntime.dismissed = true;
    $('#taskHud').classList.add('hidden');
    $('#taskHudReopen').classList.remove('hidden');
    if (hudRuntime.model) renderTaskHud(hudRuntime.model);
  });
  $('#taskHudReopen').addEventListener('click', () => {
    hudRuntime.dismissed = false;
    clearTimeout(hudRuntime.hideTimer);
    $('#taskHudReopen').classList.add('hidden');
    if (hudRuntime.model) renderTaskHud(hudRuntime.model);
    else restoreHud();
  });
  $('#taskHudStop').addEventListener('click', () => {
    if (hudRuntime.model?.task === 'transcode') stopTranscode();
    else if (hudRuntime.model?.task === 'backup') stopBackupScan();
    else stopImport();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { stopHudPoll(); return; }
    if (hudRuntime.task) startHudPoll(hudRuntime.task, hudRuntime.started);
  });
  restoreHud();
  $('#albumBackBtn').addEventListener('click', () => { closeAlbumMore(); backToAlbums(); });
  $('#albumSelectAllBtn').addEventListener('click', () => { closeAlbumMore(); selectAllCurrent(); });
  $('#dirSelectAllBtn').addEventListener('click', () => { closeAlbumMore(); selectAllCurrent(); });
  $('#albumCrumbBack').addEventListener('click', backToAlbums);
  $('#delAlbumBtn').addEventListener('click', () => { closeAlbumMore(); doDeleteAlbum(); });
  $('#delDirBtn').addEventListener('click', () => { closeAlbumMore(); doDeleteDir(); });
  $('#emptyTrashBtn').addEventListener('click', () => { closeAlbumMore(); doEmptyTrash(); });
  document.addEventListener('click', (e) => {
    if (!$('#albumMoreWrap').contains(e.target)) closeAlbumMore();
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeAlbumMore(); });
  $('#selAlbum').addEventListener('click', () => {
    const rels = [...state.selected].map((id) => state.byId?.get(id)?.src).filter(Boolean);
    if (rels.length) openAlbumPickModal(rels);
  });
  $('#selPrivate').addEventListener('click', () => doPrivate(true));
  $('#selUnprivate').addEventListener('click', () => doPrivate(false));
  $('#selRecycle').addEventListener('click', doRecycle);
  $('#selRestore').addEventListener('click', doRestore);
  $('#selPurge').addEventListener('click', doPurge);
  $('#search').addEventListener('input', (e) => {
    state.query = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { searchTimer = null; render(); }, 120);
  });
  $('#lbClose').addEventListener('click', closeLB);
  $('#lbMapAll').addEventListener('click', openMapCellWall);
  $('#mapCellBack').addEventListener('click', () => switchView('map'));
  $('.lb-backdrop').addEventListener('click', closeLB);
  $('#lbPrev').addEventListener('click', () => navLB(-1));
  $('#lbNext').addEventListener('click', () => navLB(1));
  $('#lbFav').addEventListener('click', toggleFav);
  $('#lbPrivate').addEventListener('click', togglePrivateCurrent);
  $('#lbTrash').addEventListener('click', recycleCurrent);
  $('#lbZoom').addEventListener('click', () => toggleZoom());
  const lbMedia = $('#lbMedia');
  lbMedia.addEventListener('dblclick', () => toggleZoom());
  // 滚轮绑整个灯箱（含黑边/工具栏），避免穿透到背景照片墙；信息面板内放行自身滚动
  lightbox.addEventListener('wheel', wheelZoom, {passive: false});
  lbMedia.addEventListener('pointerdown', startZoomDrag);
  lbMedia.addEventListener('pointermove', moveZoomDrag);
  lbMedia.addEventListener('pointerup', endZoomDrag);
  lbMedia.addEventListener('pointercancel', endZoomDrag);
  $('#lbInfo').addEventListener('click', () => setInfoOpen(!infoState.open));
  $('#infoBack').addEventListener('click', () => setInfoOpen(false));
  function stepZoom(delta) {
    if (!mapBase) return;
    // 基于 state.mapZoom 步进，不依赖 getZoom() 当帧读数（增量地图缩放读数可能滞后一帧）
    const cur = state.mapZoom || mapGridZ();
    const next = Math.max(1, Math.min(MAP_MAX_Z, cur + delta));
    mapBase.zoomTo(next);   // zoomTo 只改缩放、不动 center；不要带 duration（会触发内部 NaN）
    syncMapZoom(next);      // 即时同步 UI，不等 zoom 事件
  }
  function syncMapZoom(zOverride) {
    if (!mapBase) return;
    const z = zOverride == null ? mapGridZ()
      : Math.max(1, Math.min(MAP_MAX_Z, Math.round(zOverride)));
    $('#mapZoomLabel').textContent = 'z' + z;
    if (z !== state.mapZoom) { state.mapZoom = z; rebuildCells(); }
    else positionCells();
  }
  $('#mapZoomIn').addEventListener('click', () => stepZoom(1));
  $('#mapZoomOut').addEventListener('click', () => stepZoom(-1));
  document.addEventListener('keydown', (e) => {
    if (lightbox.classList.contains('hidden')) {
      // Esc 快速退出当前相册（弹窗/输入框/灯箱打开时不拦截）
      if (e.key === 'Escape' && !['INPUT', 'TEXTAREA'].includes(e.target.tagName)
          && !document.querySelector('.modal:not(.hidden)')
          && $('#albumMoreMenu').classList.contains('hidden')
          && state.view === 'albums' && state.albumFilter) {
        backToAlbums();
      }
      return;
    }
    const typing = ['INPUT', 'TEXTAREA'].includes(e.target.tagName);
    if (e.key === 'Escape') {
      if (infoState.open) setInfoOpen(false); else closeLB();
    } else if (typing) {
      return;
    } else if (e.key === 'ArrowLeft') navLB(-1);
    else if (e.key === 'ArrowRight') navLB(1);
    else if (e.key === 'i' || e.key === 'I') setInfoOpen(!infoState.open);
  });
  // ---------- 统一弹窗键盘与焦点行为 ----------
  // 各弹窗已有自己的遮罩关闭 / askConfirm Promise 收尾，这里通过触发其遮罩点击来关闭，
  // 避免绕过局部 close()；同时补齐 Escape、Tab 焦点陷阱与关闭后焦点还原。
  function activeModal() { return document.querySelector('.modal:not(.hidden)'); }
  function closeActiveModal() {
    const m = activeModal();
    if (!m) return;
    const bd = m.querySelector('.modal-backdrop');
    if (bd) bd.click();
    if (activeModal() === m) m.classList.add('hidden');
  }
  // 遮罩点击兜底：先让各弹窗自己的 close() 收尾（如 askConfirm 的 Promise），仍未关闭则统一隐藏
  document.addEventListener('click', (e) => {
    const bd = e.target.closest('.modal-backdrop');
    if (!bd) return;
    const m = bd.closest('.modal');
    if (m && !m.classList.contains('hidden')) m.classList.add('hidden');
  });
  const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  document.addEventListener('keydown', (e) => {
    const m = activeModal();
    if (!m) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      closeActiveModal();
      return;
    }
    if (e.key !== 'Tab') return;
    const nodes = [...m.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null);
    if (!nodes.length) return;
    const first = nodes[0], last = nodes[nodes.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    else if (!m.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
  });
  let modalReturnFocus = null;
  const modalObserver = new MutationObserver((records) => {
    for (const r of records) {
      const m = r.target;
      const wasOpen = r.oldValue != null && !r.oldValue.split(/\s+/).includes('hidden');
      const isOpen = !m.classList.contains('hidden');
      if (isOpen && !wasOpen && !modalReturnFocus) modalReturnFocus = document.activeElement;
      else if (!isOpen && wasOpen && modalReturnFocus && !activeModal()) {
        const el = modalReturnFocus;
        modalReturnFocus = null;
        if (el && el.isConnected && typeof el.focus === 'function') el.focus();
      }
    }
  });
  document.querySelectorAll('.modal').forEach((m) =>
    modalObserver.observe(m, { attributes: true, attributeFilter: ['class'], attributeOldValue: true }));

  let resizeTimer;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (state.view === 'map') { renderMap(); return; }
      const width = wallWidth();
      // 滚动条出现/消失会触发小幅 resize，低于阈值不重排，避免 6 万张图反复重建。
      if (!state.lastWidth || Math.abs(width - state.lastWidth) > Math.max(6, state.lastWidth * 0.01)) {
        render();
      } else if (state.rail) {
        syncTopbarHeight();
        buildRail();   // 只有窗口高度变化：重算轨道长度与刻度位置
      }
    }, 200);
  });

  // ---------- 工具 ----------
  function fmtSize(b) {
    if (!b) return '';
    const u = ['B', 'KB', 'MB', 'GB'];
    let i = 0, v = b;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return v.toFixed(i ? 1 : 0) + u[i];
  }
  function fmtDuration(sec) {
    if (!sec || sec <= 0) return '';
    sec = Math.round(sec);
    const m = Math.floor(sec / 60), s = sec % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
  }
  function fmtClock(sec) {
    if (sec == null || sec < 0) return '--:--';
    const s = Math.floor(sec);
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
             : `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  }
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  // 等 i18n 字典加载完再渲染动态文案，避免中文模式下首屏闪英文。
  if (window.I18N && I18N.ready) I18N.ready.then(load); else load();
  // 切换语言后重载页面，让虚拟墙、工具面板等所有动态文案都按新语言重绘。
  window.addEventListener('i18n:change', () => location.reload());
})();
