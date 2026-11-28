// ==UserScript==
// @name         超星学习通 自动刷课（本地编排版 / skill 内置）
// @namespace    personal.skill.chaoxing
// @version      1.0.0
// @description  在页面内驱动真实播放器：自动播放、提速、续播、弹题自动作答、文档自动滚动。不伪造心跳，不请求接口。
// @author       personal
// @match        *://*.chaoxing.com/*
// @match        *://*.edu.cn/*
// @run-at       document-start
// @grant        none
// ==/UserScript==

/*
 * 省 token 的关键：所有判断都在页面里做（这个文件），外层 progress.py 只负责
 * "点章节 -> 等 -> 读 window.__CX_STATE__"，不参与任何逐题推理，也不调用模型。
 *
 * 两种用法：
 * 1) 篡改猴/油猴里安装本文件，打开任务点页面后自动生效；
 * 2) progress.py 用 Playwright 的 add_init_script 注入（对所有 iframe 生效），
 *    并可通过 window.__CX_CFG__ / window.__CX_BANK__ 传配置与题库。
 *
 * 设计原则：
 * - 只驱动真实播放器（play / playbackRate / 滚动），进度由页面自己上报；
 * - 不构造、不重放多媒体心跳接口（那属于伪造，且 enc 签名随版本变化）；
 * - 一切失败只记录 note，不抛出、不阻塞页面。
 */
(function () {
  'use strict';
  if (window.__CX_INSTALLED__) return;
  window.__CX_INSTALLED__ = true;

  var CFG = Object.assign({
    rate: 2.0,          // 目标倍速（会被站点允许的上限截断）
    maxRate: 2.0,       // 硬上限
    mute: true,         // 静音播放
    resume: true,       // 被暂停(暂停/切屏/弹题)后自动续播
    quiz: 'first',      // 弹题策略：first(选第一个) | bank(查题库) | longest(最长选项)
    docScroll: true,    // 文档自动滚动
    pollMs: 1500,
    maxQuizPerMinute: 12
  }, window.__CX_CFG__ || {});

  var BANK = window.__CX_BANK__ || {};   // {"归一化题干": "A"}

  function kindOf(href) {
    if (!href) return 'page';
    if (href.indexOf('/ananas/modules/video') >= 0) return 'video';
    if (href.indexOf('/ananas/modules/audio') >= 0) return 'audio';
    if (href.indexOf('/ananas/modules/pdf') >= 0) return 'pdf';
    if (href.indexOf('/ananas/modules/doc') >= 0 || href.indexOf('/ananas/modules/ppt') >= 0) return 'doc';
    return 'page';
  }

  var state = window.__CX_STATE__ = {
    kind: kindOf(location.href),
    url: location.href,
    duration: 0,
    current: 0,
    rate: 0,
    done: false,
    quizSeen: 0,
    quizAnswered: 0,
    note: '',
    updated: Date.now()
  };

  function log() {
    try { console.log.apply(console, ['[CX]'].concat([].slice.call(arguments))); } catch (e) {}
  }

  function norm(text) {
    return (text || '')
      .replace(/[\s\u3000]/g, '')
      .replace(/^[（(][^)）]{1,10}[)）]/, '')
      .replace(/^\d+[.、)．]/, '')
      .replace(/[，。；：？！,.;:?!、"'“”‘’（）()\[\]【】]/g, '')
      .toLowerCase();
  }

  // ---------------------------------------------------------------- 视频/音频
  function driveMedia(el) {
    var v = el || document.querySelector('video');
    if (!v) return false;
    if (CFG.mute && 'muted' in v) v.muted = true;
    var target = Math.min(CFG.rate, CFG.maxRate);
    try {
      if (Math.abs((v.playbackRate || 1) - target) > 0.05) v.playbackRate = target;
    } catch (e) { /* 站点限制倍速时静默 */ }
    if (CFG.resume && v.paused && !v.ended) {
      var p = v.play();
      if (p && p.catch) p.catch(function () { state.note = 'play() 被浏览器拦截，等待用户交互'; });
    }
    var d = isFinite(v.duration) ? v.duration : 0;
    state.duration = Math.round(d);
    state.current = Math.round(v.currentTime || 0);
    state.rate = v.playbackRate || 1;
    state.done = d > 0 && v.currentTime >= d - 1.2;
    state.updated = Date.now();
    return true;
  }

  // ---------------------------------------------------------------- 弹题
  var QUIZ_SELECTORS = [
    '.ans-videoquiz', '.videoquiz', '.ans-videoquiz-box', '#ti', '.TiMu',
    'div.video-question', '.popup-question', '.ans-videoquiz-panel'
  ];

  var quizTicks = 0;

  function handleQuiz() {
    var box = null;
    for (var i = 0; i < QUIZ_SELECTORS.length; i++) {
      var el = document.querySelector(QUIZ_SELECTORS[i]);
      if (el && el.offsetParent !== null) { box = el; break; }
    }
    if (!box) return false;

    var stemEl = box.querySelector('.mark_name, h3, .timu, .question-title, p') || box;
    var stem = norm(stemEl.innerText || '');
    var opts = [].slice.call(box.querySelectorAll('div.answerBg, li[data], li, label'))
      .filter(function (e) {
        var t = (e.innerText || '').trim();
        return e.offsetParent !== null && /^[A-H]/.test(t);
      });

    var answer = BANK[stem] || '';
    var target = null;

    if (opts.length) {
      if (CFG.quiz === 'bank' && answer) {
        var letters = answer.toUpperCase().split('');
        var picked = [];
        opts.forEach(function (e) {
          var letter = ((e.innerText || '').trim().match(/^([A-H])/) || [])[1];
          if (letter && letters.indexOf(letter) >= 0) picked.push(e);
        });
        target = picked[0] || null;
        if (picked.length > 1) picked.slice(1).forEach(function (e) { try { e.click(); } catch (x) {} });
      } else if (CFG.quiz === 'longest') {
        target = opts.reduce(function (a, b) {
          return ((b.innerText || '').length > (a.innerText || '').length) ? b : a;
        }, opts[0]);
      } else {
        target = opts[0];
      }
    }

    if (target) {
      try { target.click(); } catch (e) {}
    }

    // 点"确定/提交"
    var scope = box.parentElement || document;
    var confirm = [].slice.call(scope.querySelectorAll('a, button, div, span'))
      .filter(function (e) {
        var t = (e.innerText || '').trim();
        return /^(确定|确认|提交|好的|继续)$/.test(t) && e.offsetParent !== null;
      })[0];
    if (confirm) { try { confirm.click(); } catch (e) {} }

    state.quizSeen += 1;
    if (target) state.quizAnswered += 1;
    state.note = 'quiz:' + (answer || (target ? 'first' : 'no-option')) + ' ' + stem.slice(0, 40);
    state.updated = Date.now();
    log('quiz handled', state.note);
    return true;
  }

  function quizGuard() {
    var now = Date.now();
    if (now - quizTicks < 60000 / Math.max(1, CFG.maxQuizPerMinute)) return;
    quizTicks = now;
    handleQuiz();
  }

  // ---------------------------------------------------------------- 文档/PPT 滚动
  function driveDoc() {
    if (!CFG.docScroll) return false;
    var best = null;
    var pool = [document.scrollingElement, document.body, document.documentElement]
      .filter(Boolean)
      .concat([].slice.call(document.querySelectorAll(
        '.pdfViewer, #viewer, .slide, .pdf-container, div, section, article')));
    for (var i = 0; i < pool.length; i++) {
      var e = pool[i];
      try {
        if (e.scrollHeight > e.clientHeight + 200 && e.clientHeight > 120) {
          if (!best || e.scrollHeight - e.clientHeight > best.scrollHeight - best.clientHeight) best = e;
        }
      } catch (x) { /* 跨域/已卸载节点 */ }
    }
    if (!best) {
      state.note = 'no-scroll-container';
      state.updated = Date.now();
      return false;
    }
    var step = Math.max(120, Math.round(best.clientHeight * 0.85));
    if (best.scrollTop + best.clientHeight < best.scrollHeight - 8) {
      best.scrollTop = Math.min(best.scrollTop + step, best.scrollHeight);
      // 有些阅读器监听 wheel/scroll 才记进度，补发一次
      try {
        best.dispatchEvent(new Event('scroll', { bubbles: true }));
      } catch (x) {}
    }
    state.current = Math.round(best.scrollTop);
    state.duration = Math.round(best.scrollHeight);
    state.done = best.scrollTop + best.clientHeight >= best.scrollHeight - 12;
    state.updated = Date.now();
    return true;
  }

  // ---------------------------------------------------------------- 主循环
  function tick() {
    // 判定以"元素"为准，URL 只作提示：有些课程用旧播放器 / 换域名，URL 里没有 /ananas/modules/video
    // audio 只认真正的音频任务点（时长 > 60s）；否则是提示音/BGM，不驱动、不上报
    var media = document.querySelector('video');
    if (!media) {
      var a = document.querySelector('audio');
      if (a && isFinite(a.duration) && a.duration > 60) media = a;
    }
    if (media) {
      state.kind = media.tagName.toLowerCase() === 'video' ? 'video' : 'audio';
    } else if (!state.kind || state.kind === 'page') {
      state.kind = kindOf(location.href);
    }
    try {
      if (media) {
        driveMedia();          // media 传入，避免再次选中装饰音
        quizGuard();           // 弹题只在媒体帧处理：绝不在章节测验整页上乱点
      } else if (state.kind === 'pdf' || state.kind === 'doc') {
        driveDoc();
      }
    } catch (e) {
      state.note = 'error:' + (e && e.message ? e.message : 'unknown');
    }
    state.updated = Date.now();
  }

  // 首帧就绪后启动
  function boot() {
    tick();
    setInterval(tick, CFG.pollMs);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && CFG.resume) setTimeout(tick, 800);
    });
    log('installed', state.kind, CFG);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
