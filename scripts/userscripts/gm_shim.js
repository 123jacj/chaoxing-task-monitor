// GM_* shim：让 userscript 在没有 Tampermonkey 的 Playwright 环境里照原样运行
// 只实现该脚本用到的 4 个接口：GM_getValue / GM_setValue / GM_info / GM_xmlhttpRequest
(function () {
  if (window.__GM_SHIM__) return;
  window.__GM_SHIM__ = true;

  var store = window.localStorage;

  window.GM_getValue = function (key, def) {
    try {
      var raw = store.getItem('GM_' + key);
      return raw === null ? def : JSON.parse(raw);
    } catch (e) {
      return def;
    }
  };

  window.GM_setValue = function (key, val) {
    try {
      store.setItem('GM_' + key, JSON.stringify(val));
    } catch (e) { /* 配额满等情况忽略 */ }
  };

  window.GM_info = {
    script: { name: '学习通刷课助手', version: '1.0.10', namespace: 'cx-auto-study' },
    // 伪造"由真实 Tampermonkey 托管"的身份：不少脚本会据此决定是否初始化 UI
    scriptHandler: 'Tampermonkey',
    version: '5.5.1',
    scriptMetaStr: ''
  };

  // 部分脚本用 chrome.runtime.id 判断"我是不是扩展环境"
  try {
    window.chrome = window.chrome || {};
    if (!window.chrome.runtime) {
      window.chrome.runtime = {
        id: 'iikmkjmpaadaobahmlepeloendndfphd',
        getManifest: function () { return { version: '5.5.1', name: 'Tampermonkey' }; },
        sendMessage: function () {},
        connect: function () { return { postMessage: function () {}, onMessage: { addListener: function () {} }, disconnect: function () {} }; },
        onMessage: { addListener: function () {}, removeListener: function () {} }
      };
    }
  } catch (e) {}

  window.GM_xmlhttpRequest = function (opts) {
    var o = opts || {};
    var ctrl = new AbortController();
    var timer = setTimeout(function () {
      try { ctrl.abort(); } catch (e) {}
      if (o.ontimeout) o.ontimeout({ status: 0, responseText: '' });
    }, o.timeout || 30000);

    fetch(o.url, {
      method: o.method || 'GET',
      headers: o.headers || {},
      body: o.data,
      signal: ctrl.signal,
      credentials: 'omit',
      redirect: 'follow'
    }).then(function (r) {
      return r.text().then(function (txt) {
        clearTimeout(timer);
        if (o.onload) o.onload({ status: r.status, responseText: txt, responseHeaders: '' });
      });
    }).catch(function (err) {
      clearTimeout(timer);
      if (o.onerror) o.onerror({ status: 0, error: String(err) });
    });

    return { abort: function () { try { ctrl.abort(); } catch (e) {} } };
  };

  window.unsafeWindow = window;

  // ---- 以下为 chaoxing-ai-assistant 等脚本需要的扩展接口（最小可用实现）----
  var listeners = {};

  window.GM_deleteValue = function (key) {
    try { store.removeItem('GM_' + key); } catch (e) {}
  };

  window.GM_getTab = function (cb) {
    var tab = {};
    try { tab = JSON.parse(store.getItem('GM__tab') || '{}'); } catch (e) {}
    if (typeof cb === 'function') cb(tab);
    return tab;
  };

  window.GM_saveTab = function (tab) {
    try { store.setItem('GM__tab', JSON.stringify(tab || {})); } catch (e) {}
  };

  window.GM_addValueChangeListener = function (key, cb) {
    (listeners[key] = listeners[key] || []).push(cb);
    return listeners[key].length - 1;
  };

  window.GM_removeValueChangeListener = function (key, id) {
    if (listeners[key]) listeners[key][id] = null;
  };

  window.GM_registerMenuCommand = function (name, fn) {
    // Playwright 无菜单：挂到 window 上便于外部触发
    window.__GM_MENU__ = window.__GM_MENU__ || {};
    window.__GM_MENU__[name] = fn;
    return name;
  };

  window.GM_notification = function (opts) {
    var text = (opts && (opts.text || opts.title)) || '';
    if (text) console.log('[GM_notification]', text);
  };
})();
