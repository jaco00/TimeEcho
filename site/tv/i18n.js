/* TimeEcho TV i18n：极简 gettext，只跟随浏览器/系统语言，无手动切换入口。
 * 英文是默认/源语言（msgid），中文由 ./i18n/zh.json 提供；
 * 语言判定仅用 navigator.language（不读 localStorage，遥控器无需设置语言）。
 * 缺翻译自动回退英文。地名与目录名等数据不经过本模块。
 */
(() => {
  'use strict';
  const ZH_URL = './i18n/zh.json?v=20261229a';
  let lang = 'en';
  let dict = Object.create(null);
  let readyResolve;
  const ready = new Promise((res) => { readyResolve = res; });

  function detect() {
    try {
      const n = (navigator.language || navigator.userLanguage || '').toLowerCase();
      if (n.indexOf('zh') === 0) return 'zh';
    } catch (_) {}
    return 'en';
  }

  function t(msgid, ...args) {
    let s = (lang === 'zh' && dict[msgid]) ? dict[msgid] : msgid;
    if (args.length) {
      s = s.replace(/\{(\d+)\}/g, (m, i) => (args[Number(i)] == null ? m : String(args[Number(i)])));
    }
    return s;
  }

  function apply(root) {
    const scope = root || document;
    scope.querySelectorAll('[data-i18n]').forEach((el) => {
      const k = el.getAttribute('data-i18n');
      if (el.hasAttribute('data-i18n-title')) el.title = t(el.getAttribute('data-i18n-title') || k);
      if (el.children.length === 0) el.textContent = t(k);
    });
  }

  lang = detect();
  document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
  // 英文无需字典，同步替换静态文案；中文 HTML 本来就是中文，等字典到达后再 apply。
  if (lang === 'en') apply();

  fetch(ZH_URL + '?t=' + Date.now(), { cache: 'no-store' })
    .then((r) => (r.ok ? r.json() : {}))
    .then((d) => { dict = d || {}; })
    .catch(() => { dict = {}; })
    .finally(() => {
      apply();
      window.dispatchEvent(new CustomEvent('i18n:ready', { detail: { lang } }));
      readyResolve();
    });

  window.I18N = { t, apply, ready, get lang() { return lang; } };
  window.t = t;
})();
