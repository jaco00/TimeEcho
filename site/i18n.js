/* TimeEcho i18n：精简 gettext。
 * 源码里的界面文案是英文（msgid）；中文由 i18n/zh.json 提供（msgstr）。
 * 语言判定：用户手动选择(localStorage pa_lang) > 浏览器/OS(navigator.language) > 英文默认。
 * 缺翻译时 t() 直接返回英文原文 —— 回退英文。
 * 地名（GPS zh/en）与目录名等数据不经过本模块，不受语言切换影响。
 */
(() => {
  'use strict';
  const KEY = 'pa_lang';
  const ZH_URL = 'i18n/zh.json?v=20261223e';
  let lang = 'en';
  let dict = Object.create(null);   // en msgid -> zh msgstr
  let rev = Object.create(null);    // zh msgstr -> en msgid（兼容尚未改完的中文源串）
  let readyResolve;
  const ready = new Promise((res) => { readyResolve = res; });

  function detect() {
    try {
      const s = localStorage.getItem(KEY);
      if (s === 'en' || s === 'zh') return s;
    } catch (_) {}
    try {
      const n = (navigator.language || navigator.userLanguage || '').toLowerCase();
      if (n.indexOf('zh') === 0) return 'zh';
    } catch (_) {}
    return 'en';
  }

  // t(msgid, ...args)：默认英文。args 依次替换 {0} {1} …。
  // 中文模式：英文 msgid 走 dict；若传入的是中文源串（过渡期遗留），原样返回。
  // 英文模式：英文 msgid 原样返回；若传入中文源串，用 rev 反查英文（未收录则原样）。
  // 因此「没有翻译时自动回退英文」——英文源串本就是默认展示。
  function t(msgid, ...args) {
    let s;
    if (lang === 'zh') {
      s = dict[msgid] || msgid;
    } else {
      s = rev[msgid] || msgid;
    }
    if (args.length) {
      s = s.replace(/\{(\d+)\}/g, (m, i) => (args[Number(i)] == null ? m : String(args[Number(i)])));
    }
    return s;
  }

  // 把静态 DOM 里标记了 data-i18n / data-i18n-title / data-i18n-ph 的节点翻成当前语言。
  // 注意：title/aria/alt/placeholder 是「附加属性」，要和可见文本一起翻，不能用 else-if 互斥——
  // 很多按钮同时带 data-i18n 和 data-i18n-title，互斥会导致可见文字永远是中文。
  const HAN = /[\u4e00-\u9fff]/;
  function setText(el, s) {
    const cur = el.textContent || '';
    if (el.dataset.i18nPrefix === undefined) {
      const m = cur.match(/^\s*([^\u4e00-\u9fffA-Za-z0-9]+)\s*/);
      el.dataset.i18nPrefix = (HAN.test(cur) && m) ? m[1].trim() + ' ' : '';
    }
    // 只对「原本带中文」或「已被本模块接管」的节点写 textContent，
    // 避免把纯图标按钮（✕ ‹ ›）的文字替换成文案。
    if (HAN.test(cur) || el.dataset.i18nManaged === '1') {
      el.dataset.i18nManaged = '1';
      el.textContent = el.dataset.i18nPrefix + s;
    }
  }
  function apply(root) {
    const scope = root || document;
    scope.querySelectorAll('[data-i18n]').forEach((el) => {
      const k = el.getAttribute('data-i18n');
      const s = t(k);
      let isAttrOnly = false;
      if (el.hasAttribute('data-i18n-title')) {
        el.title = t(el.getAttribute('data-i18n-title') || k);
      }
      if (el.hasAttribute('data-i18n-ph')) {
        el.placeholder = t(el.getAttribute('data-i18n-ph') || k);
        isAttrOnly = true;
      }
      if (el.hasAttribute('data-i18n-aria')) {
        el.setAttribute('aria-label', t(el.getAttribute('data-i18n-aria') || k));
        isAttrOnly = true;
      }
      if (el.hasAttribute('data-i18n-alt')) {
        el.alt = t(el.getAttribute('data-i18n-alt') || k);
        isAttrOnly = true;
      }
      // 只翻「叶子文本节点」：容器元素（#darkToggle/#storage/tagToTop 等）的可见文字在
      // 内部的 <span data-i18n> 上，外层 data-i18n 只用于 title。
      // 若对容器写 textContent 会清空它的 svg/span 子节点，导致 app.js 取不到 .pill-ico use 等而抛错卡死。
      if (!isAttrOnly && el.children.length === 0) setText(el, s);
    });
  }

  function updateButton() {
    const b = document.getElementById('langBtn');
    if (!b) return;
    // 按钮显示「可以切换到的目标语言」：英文界面显示 CN，中文界面显示 EN。
    b.textContent = lang === 'en' ? 'CN' : 'EN';
    b.title = lang === 'en' ? t('Switch to Chinese') : t('Switch to English');
    b.setAttribute('aria-label', b.title);
  }

  function setLang(next) {
    lang = (next === 'zh') ? 'zh' : 'en';
    try { localStorage.setItem(KEY, lang); } catch (_) {}
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
    apply();
    updateButton();
    window.dispatchEvent(new CustomEvent('i18n:change', { detail: { lang } }));
  }

  function toggle() { setLang(lang === 'en' ? 'zh' : 'en'); }

  // 语言按钮：DOM 就绪后绑定（脚本在 body 末尾，通常已就绪）。
  function bindButton() {
    const b = document.getElementById('langBtn');
    if (!b || b._i18nBound) return;
    b._i18nBound = true;
    b.addEventListener('click', toggle);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindButton);
  else bindButton();

  lang = detect();
  document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
  // 英文是 msgid 本身，无需字典即可还原静态文案，同步执行避免首屏闪中文。
  // 中文模式下 HTML 本来就是中文，等字典加载后再 apply，不会闪。
  if (lang === 'en') { apply(); updateButton(); }

  fetch(ZH_URL + '?t=' + Date.now(), { cache: 'no-store' })
    .then((r) => (r.ok ? r.json() : {}))
    .then((d) => {
      dict = d || {};
      rev = Object.create(null);
      for (const k of Object.keys(dict)) rev[dict[k]] = k;
    })
    .catch(() => { dict = {}; rev = {}; })
    .finally(() => {
      apply();          // 静态文案：中文模式下把英文原文换成中文
      updateButton();
      window.dispatchEvent(new CustomEvent('i18n:ready', { detail: { lang } }));
      readyResolve();
    });

  window.I18N = {
    t, apply, setLang, toggle, ready,
    get lang() { return lang; },
  };
  // app.js 里的界面文案用裸 t(...) 调用，必须暴露为全局函数。
  // 不这样做会 ReferenceError: t is not defined，导致 load() 抛错、页面卡在 loading。
  window.t = t;
})();
