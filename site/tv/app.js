/* TimeEcho TV — 只读电视前端：复用服务端 layout.bin / strings.json / albums.json / 收藏夹 */
(() => {
  'use strict';

  const REC = 40;
  const FLAG = { VIDEO: 1, GPS: 2, FAV: 4, PAIRED: 8, LIVE: 16 };
  const SLIDE_MS = 6000;

  // 三种部署的数据前缀，启动时按顺序探测第一个可用的：
  // 1) serve.py（/data /thumb /photos）  2) 路由器单目录（.cache 在 web root）
  // 3) 页面位于 /site/tv/ 或 /tv/，向上两级回退到 web root
  const SOURCES = [
    { name: 'serve', data: '/data/', thumb: '/thumb/', photo: '/photos/', favApi: '/api/favorites', albumsApi: '/api/albums' },
    { name: 'static-root', data: '/.cache/', thumb: '/.cache/thumbnail/', photo: '/', favFile: '/.albumdata/favorites.txt' },
    { name: 'static-up', data: '../../.cache/', thumb: '../../.cache/thumbnail/', photo: '../../', favFile: '../../.albumdata/favorites.txt' },
  ];

  const $ = (s) => document.querySelector(s);
  const loading = $('#loading'), loadingBar = $('#loadingBar'), loadingText = $('#loadingText');
  const home = $('#home'), slideshow = $('#slideshow');

  let src = null;
  let items = [], byId = new Map(), relToId = new Map();
  let strings = { paths: [], names: [], thumbs: [], places: [], cameras: [], geoPlaces: [], liveVideos: [], durations: [], thumb_version: '' };
  let deleted = new Set(), covers = {}, moves = {};
  let focusables = [], focusIdx = 0, activeRow = 'favRow';

  function progress(pct, msg) {
    loadingBar.style.width = pct + '%';
    if (msg) loadingText.textContent = msg;
  }
  function thumbURL(item) {
    const t = item && item.thumb;
    if (!t) return '';
    const v = strings.thumb_version ? '?v=' + strings.thumb_version : '';
    return src.thumb + encodeURI(t) + v;
  }
  function photoURL(item) {
    const p = item && item.src;
    if (!p) return '';
    return src.photo + p.split('/').map(encodeURIComponent).join('/');
  }
  function isHidden(rel) {
    return deleted.has(rel.replace(/\\/g, '/'));
  }
  async function getJSON(url) {
    const r = await fetch(url, { cache: 'no-store' });
    return r.ok ? await r.json() : null;
  }

  async function detectSource() {
    for (const s of SOURCES) {
      try {
        const r = await fetch(s.data + 'albums.json', { cache: 'no-store' });
        if (r.ok) return s;
      } catch (_) {}
    }
    return SOURCES[0];
  }

  async function load() {
    progress(8, '正在连接相册数据…');
    src = await detectSource();

    progress(20, '正在加载索引…');
    const [str, bin, albs, del, cov, albApi] = await Promise.all([
      getJSON(src.data + 'strings.json?t=' + Date.now()),
      fetch(src.data + 'layout.bin?t=' + Date.now(), { cache: 'no-store' }).then(r => r.ok ? r.arrayBuffer() : new ArrayBuffer(0)),
      getJSON(src.data + 'albums.json?t=' + Date.now()),
      getJSON(src.data + 'delete.json?t=' + Date.now()),
      getJSON(src.data + 'cover.json?t=' + Date.now()),
      src.albumsApi ? getJSON(src.albumsApi) : Promise.resolve(null),
    ]);
    progress(55, '正在解析照片…');

    if (!str || !bin.byteLength) {
      loadingText.textContent = '未找到相册数据（layout.bin / strings.json）';
      return;
    }
    strings = str;
    deleted = new Set([...(del?.items || []), ...(del?.purged || [])]
      .map(x => typeof x === 'string' ? x.replace(/\\/g, '/') : (x?.rel || '').replace(/\\/g, '/'))
      .filter(Boolean));
    covers = (cov?.albums && typeof cov.albums === 'object') ? cov.albums : {};
    moves = albApi?.moves || {};

    const dv = new DataView(bin);
    const count = Math.floor(bin.byteLength / REC);
    items = [];
    for (let k = 0; k < count; k++) {
      const o = k * REC;
      const id = dv.getUint32(o, true);
      const ts = dv.getUint32(o + 4, true);
      const w = dv.getUint16(o + 8, true);
      const h = dv.getUint16(o + 10, true);
      const placeId = dv.getUint16(o + 14, true);
      const camId = dv.getUint16(o + 16, true);
      const thumbId = dv.getUint32(o + 18, true);
      const flags = dv.getUint8(o + 34);
      const date = ts ? new Date(ts * 1000) : null;
      const geo = strings.geoPlaces?.[placeId];
      const it = {
        k, id, ts, w, h, flags,
        day: date ? date.toISOString().slice(0, 10) : '',
        dateText: date ? `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}` : '',
        name: strings.names?.[id] || '',
        src: strings.paths?.[id] || '',
        thumb: strings.thumbs?.[thumbId] || strings.thumbs?.[id] || '',
        place: (geo && (geo.zh || geo.en)) || strings.places?.[placeId] || '',
        camera: strings.cameras?.[camId] || '',
        isVideo: !!(flags & FLAG.VIDEO),
      };
      items.push(it);
      if (it.src) relToId.set(it.src, it.id);
    }
    byId = new Map(items.map(it => [it.id, it]));
    progress(75, '正在读取收藏夹…');

    // 收藏：服务端 favorites.txt 为准，按 rel 映射回索引，按时间倒序
    let favRels = [];
    if (src.favApi) {
      const d = await getJSON(src.favApi + '?t=' + Date.now());
      favRels = d?.rels || [];
    } else if (src.favFile) {
      try {
        const r = await fetch(src.favFile + '?t=' + Date.now(), { cache: 'no-store' });
        if (r.ok) favRels = (await r.text()).split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      } catch (_) {}
    }
    const favIds = new Set(favRels.map(rel => relToId.get(rel.replace(/\\/g, '/'))).filter(Boolean));
    const favItems = items.filter(it => favIds.has(it.id) && !isHidden(it.src));

    // 相册：按当前 rel（应用 moves.json）归入 albums/<name>/，统计数量与最新封面
    const rootPrefix = (albApi?.albumRoot || 'albums') + '/';
    const albumMap = new Map();
    for (const it of items) {
      const rel = moves[it.src] || it.src;
      if (isHidden(rel) || !rel.startsWith(rootPrefix)) continue;
      const name = rel.slice(rootPrefix.length).split('/')[0];
      if (!albumMap.has(name)) albumMap.set(name, []);
      albumMap.get(name).push(it);
    }
    const named = (albs?.albums || []).filter(a => a.name && a.id > 0).map(a => a.name);
    const diskNames = (albApi?.albums || []).filter(Boolean);
    const albumNames = Array.from(new Set([...named, ...diskNames, ...albumMap.keys()])).sort((a, b) => a.localeCompare(b, 'zh-CN'));

    // 手动封面 rel → 缩略图 id
    const pathToId = new Map();
    for (const it of items) if (it.src) pathToId.set(it.src.replace(/\.[^.]+$/, ''), it.id);
    function coverOf(name, list) {
      const manual = covers[name];
      if (manual) {
        const id = pathToId.get(manual.replace(/\\/g, '/').replace(/\.[^.]+$/, ''));
        if (id && byId.has(id)) return byId.get(id);
      }
      return list[0] || null;
    }

    const albumCollections = albumNames.map(name => {
      const list = albumMap.get(name) || [];
      const cover = coverOf(name, list);
      return { title: name, sub: `${list.length} 张`, cover, items: list };
    }).filter(a => a.items.length > 0);

    progress(95, '正在布置首页…');
    render(favItems, albumCollections, items.length);
    home.classList.remove('hidden');
    progress(100, '就绪');
    setTimeout(() => loading.classList.add('hidden'), 220);
  }

  function makeCard(title, sub, coverItem, collection, hero, badge) {
    const el = document.createElement('div');
    el.className = 'card' + (hero ? ' hero' : '');
    if (coverItem) {
      if (hero && collection.extraCovers?.length) {
        const box = document.createElement('div');
        box.className = 'collage';
        [coverItem, ...collection.extraCovers].slice(0, 3).forEach(it => {
          const im = document.createElement('img');
          im.src = thumbURL(it); im.alt = ''; im.loading = 'lazy';
          box.appendChild(im);
        });
        el.appendChild(box);
      } else {
        const im = document.createElement('img');
        im.src = thumbURL(coverItem); im.alt = ''; im.loading = 'lazy';
        el.appendChild(im);
      }
    } else {
      el.classList.add('empty');
    }
    if (badge) {
      const b = document.createElement('div'); b.className = 'badge'; b.textContent = badge; el.appendChild(b);
    }
    const cap = document.createElement('div'); cap.className = 'caption';
    const t = document.createElement('div'); t.className = 'title'; t.textContent = title;
    const s = document.createElement('div'); s.className = 'sub'; s.textContent = sub;
    cap.append(t, s); el.appendChild(cap);
    el.addEventListener('click', () => { setFocus(focusables.findIndex(f => f.el === el)); openSlideshow(collection); });
    return el;
  }

  function render(favItems, albumCollections, total) {
    const favBox = $('#favCards'), albBox = $('#albumCards');
    favBox.innerHTML = ''; albBox.innerHTML = '';
    focusables = [];

    $('#stats').textContent = `${total.toLocaleString()} 张照片 · ${albumCollections.length} 个相册`;
    $('#favSub').textContent = favItems.length ? `${favItems.length} 张精选 · 自动播放` : '尚未收藏照片';
    $('#albumSub').textContent = `${albumCollections.length} 个相册 · 选择后进入幻灯片`;

    const favCollection = {
      title: '收藏夹', items: favItems,
      extraCovers: favItems.slice(1, 3),
    };
    const favCard = makeCard('收藏夹', favItems.length ? `${favItems.length} 张精选` : '暂无内容',
      favItems[0] || null, favCollection, true, '★ 收藏');
    favBox.appendChild(favCard);
    focusables.push({ el: favCard, collection: favCollection, row: 'favRow' });

    for (const a of albumCollections) {
      const el = makeCard(prettyName(a.title), a.sub, a.cover, a, false);
      albBox.appendChild(el);
      focusables.push({ el, collection: a, row: 'albumRow' });
    }

    setFocus(0);
  }

  const GEO = {
    cn: '中国', hk: '中国香港', ca: '加拿大', us: '美国',
    shenzhen: '深圳', guangdong: '广东', guangxi: '广西', yunnan: '云南',
    sichuan: '四川', zhejiang: '浙江', shanghai: '上海', xian: '西安',
    xichong: '西涌', yangmeikeng: '杨梅坑', yangshuo: '阳朔', 'hong kong': '中国香港',
    ontario: '安大略', quebec: '魁北克', markham: '万锦',
    tencent: '腾讯', 'happy valley': '欢乐谷', people: '人物', oldphoto: '老照片',
  };
  function prettyName(name) {
    return name.split(/[._]+/).filter(Boolean)
      .map(p => GEO[p.toLowerCase()] || p)
      .join(' · ');
  }

  function setFocus(i) {
    if (!focusables.length) return;
    focusIdx = Math.max(0, Math.min(focusables.length - 1, i));
    focusables.forEach((f, idx) => f.el.classList.toggle('focus', idx === focusIdx));
    const f = focusables[focusIdx];
    activeRow = f.row;
    f.el.scrollIntoView({ inline: 'center', block: 'nearest', behavior: 'smooth' });
  }

  function moveRow(dir) {
    const next = dir < 0 ? 'favRow' : 'albumRow';
    const idx = focusables.findIndex(f => f.row === next);
    if (idx >= 0) setFocus(idx);
  }

  // ---------- 幻灯片 ----------
  let slideItems = [], slideIdx = 0, slideTitle = '';
  let playing = false, paused = false, slideStart = 0, slideElapsed = 0, slideTimer = null;

  const slideImg = $('#slideImg'), slideVideo = $('#slideVideo');
  const slideProgress = $('#slideProgress'), slideInfo = $('#slideInfo');

  function openSlideshow(collection, start = 0) {
    if (!collection || !collection.items.length) return;
    slideItems = collection.items;
    slideTitle = collection.title;
    slideIdx = Math.max(0, Math.min(slideItems.length - 1, start));
    home.classList.add('hidden');
    slideshow.classList.remove('hidden');
    playing = true;
    renderSlide();
  }
  function closeSlideshow() {
    playing = false; paused = false;
    clearTimeout(slideTimer);
    slideVideo.pause(); slideVideo.removeAttribute('src'); slideVideo.load();
    slideshow.classList.add('hidden');
    home.classList.remove('hidden');
  }
  function scheduleNext(ms) {
    clearTimeout(slideTimer);
    slideTimer = setTimeout(() => nextSlide(), Math.max(200, ms));
  }
  function tick() {
    if (!playing || paused) return;
    const p = Math.min(1, (performance.now() - slideStart) / SLIDE_MS);
    slideProgress.style.width = (p * 100) + '%';
    if (p < 1) requestAnimationFrame(tick);
  }
  function resetTimer() {
    slideElapsed = 0; paused = false;
    slideStart = performance.now();
    slideProgress.style.transition = 'none';
    slideProgress.style.width = '0%';
    scheduleNext(SLIDE_MS);
    tick();
  }
  function renderSlide() {
    const it = slideItems[slideIdx];
    if (!it) return closeSlideshow();
    const thumb = thumbURL(it), full = photoURL(it);

    $('#slideTitle').textContent = prettyName(slideTitle);
    $('#slideMeta').textContent = [
      `${slideIdx + 1} / ${slideItems.length}`,
      it.dateText,
      it.name || it.place || it.camera,
    ].filter(Boolean).join('   ·   ');

    if (it.isVideo) {
      slideshow.classList.add('is-video');
      slideImg.removeAttribute('src');
      slideVideo.src = full;
      slideVideo.play().catch(() => {});
    } else {
      slideshow.classList.remove('is-video');
      slideVideo.pause(); slideVideo.removeAttribute('src');
      slideImg.src = thumb || full;
      // 先出缩略图保证不黑屏，原图解码后无缝替换
      if (thumb && full && thumb !== full) {
        const hi = new Image();
        hi.onload = () => { if (playing && slideItems[slideIdx] === it) slideImg.src = full; };
        hi.src = full;
      }
    }
    const next = slideItems[(slideIdx + 1) % slideItems.length];
    if (next) { const pre = new Image(); pre.src = thumbURL(next); }
    resetTimer();
  }
  function nextSlide() {
    slideIdx = (slideIdx + 1) % slideItems.length;
    renderSlide();
  }
  function prevSlide() {
    slideIdx = (slideIdx - 1 + slideItems.length) % slideItems.length;
    renderSlide();
  }
  function togglePause() {
    if (!playing) return;
    if (paused) {
      paused = false;
      slideStart = performance.now();
      scheduleNext(SLIDE_MS - slideElapsed);
      tick();
    } else {
      slideElapsed += performance.now() - slideStart;
      paused = true;
      clearTimeout(slideTimer);
      slideProgress.style.width = (Math.min(1, slideElapsed / SLIDE_MS) * 100) + '%';
    }
  }

  window.addEventListener('keydown', (e) => {
    const k = e.key;
    if (playing) {
      if (k === 'ArrowRight' || k === 'MediaTrackNext') { e.preventDefault(); nextSlide(); }
      else if (k === 'ArrowLeft' || k === 'MediaTrackPrevious') { e.preventDefault(); prevSlide(); }
      else if (k === 'Enter' || k === ' ' || k === 'MediaPlayPause') { e.preventDefault(); togglePause(); }
      else if (k === 'Escape' || k === 'Backspace' || e.keyCode === 461 || k === 'GoBack') { e.preventDefault(); closeSlideshow(); }
      return;
    }
    if (k === 'ArrowRight') { e.preventDefault(); setFocus(focusIdx + 1); }
    else if (k === 'ArrowLeft') { e.preventDefault(); setFocus(focusIdx - 1); }
    else if (k === 'ArrowDown') { e.preventDefault(); moveRow(1); }
    else if (k === 'ArrowUp') { e.preventDefault(); moveRow(-1); }
    else if (k === 'Enter' || k === ' ') {
      e.preventDefault();
      if (focusables[focusIdx]) openSlideshow(focusables[focusIdx].collection);
    }
  });

  function updateClock() {
    const d = new Date();
    $('#clock').textContent = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  }
  updateClock();
  setInterval(updateClock, 30000);
  load();
})();
