// ==UserScript==
// @name         学习通 作业全自动（作业优先·一个脚本）
// @namespace    local.cx.auto
// @version      2.0.0
// @description  打开课程作业列表即自动排队：逐份进入未交作业 -> AI 答题 -> 自检 -> 达标自动提交 -> 返回列表继续下一份。作业页题面是明文，准确率最高。
// @author       personal
// @match        *://*.chaoxing.com/*
// @match        *://*.xuexitong.com/*
// @match        *://*.edu.cn/*
// @run-at       document-idle
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @connect      open.bigmodel.cn
// @connect      api.deepseek.com
// @connect      api.siliconflow.cn
// @connect      api.openai.com
// @connect      dashscope.aliyuncs.com
// @connect      *
// @noframes
// ==/UserScript==

/*
 * 设计原则（都是踩过的坑）
 *  1) 选项身份只认 span[data] 或 input.value —— 页面文本自带显示编号且顺序会被打乱，
 *     按文本匹配会点到相邻项（曾导致整题空着提交）。
 *  2) 提交前逐题自检：单选/多选/判断必须有 UI 选中态（aria-checked / checked / cur class），
 *     隐藏字段 input#answer<qid> 只是草稿，不能当"已答"。
 *  3) 未达标（填充率 < minFill）一律不提交，只标记待复核。
 *  4) 作业页（work/dowork）题面是明文；章节测验题面是混淆字体，本脚本默认跳过，不乱答。
 */
(function () {
  'use strict';
  if (window.top !== window) return;
  if (window.__CX_AUTO2__) return;
  window.__CX_AUTO2__ = true;

  // ---------------------------------------------------------------- 配置
  const DEF = {
    base: 'https://open.bigmodel.cn/api/paas/v4',
    model: 'glm-4-flash',
    key: '',
    minFill: 0.8,        // 提交所需填充率
    autoSubmit: true,
    limitPerRun: 3,      // 每轮最多做几份
    gap: 1500,           // 每题间隔（毫秒）
    skipQuiz: true       // 跳过章节测验（混淆字体）
  };
  const g = (k, d) => { try { const v = GM_getValue('cx_' + k); return v === undefined ? d : v; } catch (e) { return d; } };
  const s = (k, v) => { try { GM_setValue('cx_' + k, v); } catch (e) {} };
  const CFG = Object.assign({}, DEF, g('cfg', {}));
  const QUEUE_KEY = 'cx_queue';
  const DONE_KEY = 'cx_done';

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const txt = (el) => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();

  // ---------------------------------------------------------------- 面板
  let panel, statusEl, logEl;
  const logs = [];
  function log(m) {
    const line = new Date().toLocaleTimeString('zh-CN') + '  ' + m;
    logs.push(line);
    if (logs.length > 80) logs.shift();
    if (logEl) logEl.textContent = logs.slice(-7).join('\n');
    try { console.log('[CX]', m); } catch (e) {}
  }
  function status(t) { if (statusEl) statusEl.textContent = t; }

  function buildPanel() {
    if (panel) return;
    panel = document.createElement('div');
    panel.id = 'cx-auto-panel';
    panel.innerHTML = `
      <div id="cx-h" style="display:flex;gap:8px;align-items:center;cursor:move">
        <b>📚 作业全自动</b><span id="cx-s" style="color:#0a7">就绪</span>
        <span id="cx-t" style="margin-left:auto;cursor:pointer">˅</span>
      </div>
      <pre id="cx-l" style="margin:6px 0 0;max-height:120px;overflow:auto;white-space:pre-wrap"></pre>
      <div id="cx-c" style="display:none;margin-top:8px;font-size:12px;line-height:1.9">
        <input id="cx-key" type="password" placeholder="AI Key（智谱/DeepSeek）" style="width:97%">
        <input id="cx-base" placeholder="接口地址" style="width:97%">
        <input id="cx-model" placeholder="模型名" style="width:97%">
        <label>提交阈值 <input id="cx-min" type="number" step="0.05" min="0.3" max="1" style="width:58px"></label>
        <label style="margin-left:8px">每轮份数 <input id="cx-lim" type="number" min="1" max="20" style="width:48px"></label>
        <label style="margin-left:8px"><input id="cx-sub" type="checkbox"> 自动提交</label><br>
        <button id="cx-save">保存</button>
        <button id="cx-start" style="margin-left:6px">▶ 开始做作业</button>
        <button id="cx-reset" style="margin-left:6px">清空记录</button>
      </div>`;
    (document.body || document.documentElement).appendChild(panel);
    const css = document.createElement('style');
    css.textContent = '#cx-auto-panel{position:fixed;right:14px;bottom:14px;width:340px;z-index:2147483647;'
      + 'background:#fffdf7;border:1px solid #e6d9b8;border-radius:10px;padding:8px 10px;'
      + 'font:12px/1.6 "Microsoft YaHei",sans-serif;color:#333;box-shadow:0 6px 22px rgba(0,0,0,.18)}';
    document.head.appendChild(css);

    statusEl = panel.querySelector('#cx-s');
    logEl = panel.querySelector('#cx-l');
    const q = (x) => panel.querySelector(x);
    q('#cx-key').value = CFG.key;
    q('#cx-base').value = CFG.base;
    q('#cx-model').value = CFG.model;
    q('#cx-min').value = CFG.minFill;
    q('#cx-lim').value = CFG.limitPerRun;
    q('#cx-sub').checked = !!CFG.autoSubmit;
    q('#cx-t').onclick = () => {
      const c = q('#cx-c');
      c.style.display = c.style.display === 'none' ? 'block' : 'none';
    };
    q('#cx-save').onclick = () => {
      CFG.key = q('#cx-key').value.trim();
      CFG.base = q('#cx-base').value.trim() || DEF.base;
      CFG.model = q('#cx-model').value.trim() || DEF.model;
      CFG.minFill = Math.max(0.3, Math.min(1, Number(q('#cx-min').value) || 0.8));
      CFG.limitPerRun = Math.max(1, Number(q('#cx-lim').value) || 3);
      CFG.autoSubmit = q('#cx-sub').checked;
      s('cfg', CFG);
      log('配置已保存');
    };
    q('#cx-start').onclick = () => startRun();
    q('#cx-reset').onclick = () => { s(QUEUE_KEY, []); s(DONE_KEY, []); log('已清空队列与提交记录'); };
    let drag = null;
    panel.querySelector('#cx-h').onmousedown = (e) => {
      drag = { x: e.clientX, y: e.clientY, l: panel.offsetLeft, t: panel.offsetTop };
    };
    document.addEventListener('mousemove', (e) => {
      if (!drag) return;
      panel.style.left = drag.l + e.clientX - drag.x + 'px';
      panel.style.top = drag.t + e.clientY - drag.y + 'px';
      panel.style.right = 'auto';
      panel.style.bottom = 'auto';
    });
    document.addEventListener('mouseup', () => { drag = null; });
  }

  // ---------------------------------------------------------------- AI
  function askAI(prompt) {
    return new Promise((resolve) => {
      if (!CFG.key) return resolve('');
      const body = JSON.stringify({
        model: CFG.model, temperature: 0,
        messages: [
          { role: 'system', content: '你是答题助手，只输出最终答案：单选一个字母；多选连续字母按升序；判断输出 对 或 错；填空多空用 ||| 分隔；简答80字内。不要解释。题干可能有形近错字，按语义作答。' },
          { role: 'user', content: prompt }
        ]
      });
      try {
        GM_xmlhttpRequest({
          method: 'POST', url: CFG.base.replace(/\/$/, '') + '/chat/completions',
          data: body, timeout: 45000,
          headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + CFG.key },
          onload: (r) => {
            try {
              const j = JSON.parse(r.responseText);
              const msg = ((j.choices || [])[0] || {}).message || {};
              let c = (msg.content || msg.reasoning_content || '').trim();
              c = c.replace(/```[a-z]*/gi, '').replace(/^答案[:：]?/, '').trim();
              resolve(c);
            } catch (e) { resolve(''); }
          },
          onerror: () => resolve(''),
          ontimeout: () => resolve('')
        });
      } catch (e) { resolve(''); }
    });
  }

  // ---------------------------------------------------------------- 题目提取（作业页）
  const Q_SEL = 'div.questionLi, div.singleQuesId, div.TiMu, div.question-item[data-question-id]';

  function extractQuestions() {
    const nodes = Array.from(document.querySelectorAll(Q_SEL));
    return nodes.map((n, i) => {
      const head = n.querySelector('.mark_name, .Zy_TItle, .timu, h3, .stem, .question-title') || n;
      let stem = txt(head).replace(/^\s*(第\s*\d+\s*题|\d+\s*[.、)．])\s*/, '');
      let typeHint = '';
      const tm = stem.match(/^[（(]\s*([^)）]{1,10}?)\s*[)）]/);
      if (tm) { typeHint = tm[1]; stem = stem.slice(tm[0].length).trim(); }

      const opts = [];
      const seen = new Set();
      n.querySelectorAll('div.answerBg, ul.mark_letter > li, ul.Zy_ulTop > li, li[role=option], '
        + '.optionList li, .answerList li, li.option, .stem_answer li').forEach((li) => {
        const inp = li.querySelector('input[type=radio], input[type=checkbox]');
        const span = li.querySelector('span[data]');
        const raw = txt(li.querySelector('.answer_p') || li);
        // 去掉文本里的显示编号，避免与 span[data] 混淆（但不用于定位，只用于给 AI 看）
        const clean = raw.replace(/^[A-Za-z][、.．:：\s]+/, '').trim();
        if (!clean && !span) return;
        const letter = ((span && span.getAttribute('data')) || (inp && inp.value) || '').toUpperCase();
        const k = letter + '|' + clean;
        if (seen.has(k)) return;
        seen.add(k);
        opts.push({ letter, text: clean, el: li, input: inp });
      });

      const radios = n.querySelectorAll('input[type=radio]').length;
      const checks = n.querySelectorAll('input[type=checkbox]').length;
      const texts = n.querySelectorAll('input[type=text]:not([readonly]), textarea, [contenteditable=true]').length;
      let type = '简答';
      if (checks > 0) type = '多选';
      else if (radios > 0) {
        const j = opts.map(o => o.text).join('');
        type = (opts.length <= 2 && /正确|错误|对|错/.test(j)) || /判断/.test(stem) ? '判断' : '单选';
      } else if (texts > 0) type = '填空';
      if (typeHint) {
        if (/多选|多项/.test(typeHint)) type = '多选';
        else if (/单选|单项/.test(typeHint)) type = '单选';
        else if (/判断|正误/.test(typeHint)) type = '判断';
        else if (/填空/.test(typeHint)) type = '填空';
        else if (/简答|论述|问答/.test(typeHint)) type = '简答';
      }
      return { index: i + 1, node: n, stem, type, options: opts };
    });
  }

  // ---------------------------------------------------------------- 填答（只认 span[data] / input.value）
  function fillOne(q, answer) {
    const A = String(answer || '').toUpperCase();
    if (q.type === '单选' || q.type === '多选' || q.type === '判断') {
      let letters = [];
      if (q.type === '判断') {
        const want = /对|正确|是|TRUE|T|√/.test(answer) ? '对' : (/错|错误|FALSE|F|×/.test(answer) ? '错' : '');
        if (!want) return false;
        const pick = q.options.find(o => (want === '对' ? /正确|^对$|是/ : /错误|^错$|否/).test(o.text));
        if (pick) letters = [pick.letter];
      } else {
        letters = (A.match(/[A-Z]/g) || []);
      }
      if (!letters.length) return false;
      let ok = 0;
      letters.forEach((L) => {
        const U = String(L).toUpperCase();
        const o = q.options.find(x => x.letter === U);   // 精确匹配，绝不用文本
        if (!o) return;
        try { o.el.click(); } catch (e) {}
        if (o.input) {
          o.input.checked = true;
          o.input.dispatchEvent(new Event('change', { bubbles: true }));
        }
        ok++;
      });
      return ok > 0;
    }
    // 填空/简答
    const boxes = Array.from(q.node.querySelectorAll(
      'input[type=text]:not([readonly]), input:not([type]):not([readonly]), textarea, [contenteditable=true]'));
    if (!boxes.length) return false;
    const parts = String(answer || '').split(/\|\|\||[；;]/).map(x => x.trim()).filter(Boolean);
    boxes.forEach((el, i) => {
      const v = parts[i] !== undefined ? parts[i] : (parts[parts.length - 1] || answer);
      if (!v) return;
      if (el.getAttribute('contenteditable') === 'true') {
        el.focus();
        el.innerText = v;
        el.dispatchEvent(new Event('input', { bubbles: true }));
      } else {
        el.focus();
        el.value = v;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.blur();
      }
    });
    return true;
  }

  // ---------------------------------------------------------------- 自检（只认 UI 选中态）
  function verifyOne(q) {
    if (q.type === '单选' || q.type === '多选' || q.type === '判断') {
      const ui = q.node.querySelectorAll(
        'div.answerBg[aria-checked=true], .answerBg.cur, .answerBg.check_answer, '
        + 'li[role=option][aria-selected=true], li[aria-checked=true], .mark_letter .cur').length;
      const inp = Array.from(q.node.querySelectorAll('input[type=radio], input[type=checkbox]'))
        .filter(x => x.checked).length;
      return ui + inp > 0;
    }
    const val = Array.from(q.node.querySelectorAll(
      'input[type=text], textarea, [contenteditable=true]'))
      .filter(t => (t.value || t.innerText || '').trim()).length;
    return val > 0;
  }

  // ---------------------------------------------------------------- 提交
  function findSubmit() {
    const words = ['提交作业', '提交', '交卷', '提交测验'];
    let hit = null;
    document.querySelectorAll('a, button, div, span').forEach((e) => {
      if (hit) return;
      const t = (e.innerText || '').trim();
      if (!words.includes(t)) return;
      if (e.offsetParent === null) return;
      if (e.querySelector('a, button')) return;
      hit = e;
    });
    return hit;
  }

  async function submitWork() {
    window.scrollTo(0, document.body.scrollHeight);
    await sleep(700);
    const btn = findSubmit();
    if (!btn) return { ok: false, why: '未找到提交按钮' };
    try { btn.click(); } catch (e) { return { ok: false, why: '点击失败' }; }
    await sleep(1800);
    for (let i = 0; i < 4; i++) {
      const conf = Array.from(document.querySelectorAll('a, button, span, div'))
        .find(e => e.offsetParent !== null
          && /^(确定|确认|确认提交|是|继续提交)$/.test((e.innerText || '').trim()));
      if (conf) { try { conf.click(); } catch (e) {} }
      await sleep(1200);
    }
    for (let i = 0; i < 8; i++) {
      await sleep(1000);
      const body = document.body.innerText || '';
      if (/提交成功|已提交|已完成|待批阅|已批阅/.test(body)) return { ok: true, why: '已提交' };
    }
    return { ok: false, why: '提交后未见成功标志' };
  }

  // ---------------------------------------------------------------- 作业列表页：排队
  function collectWorks() {
    const out = [];
    const seen = new Set();
    document.querySelectorAll('a[href]').forEach((a) => {
      const h = a.getAttribute('href') || '';
      if (!/dowork|doHomeWorkNew/.test(h)) return;
      const t = (a.innerText || '').replace(/\s+/g, ' ').trim();
      if (!t) return;
      const full = a.href || h;
      if (seen.has(full)) return;
      seen.add(full);
      // 已交的标题通常带"已完成/已提交"；没有链接的作业不会出现在这里
      out.push({ title: t.slice(0, 40), url: full });
    });
    return out;
  }

  function isListPage() {
    return /\/work\/?($|\?)|workList|listWork|myWork/i.test(location.href)
      || document.querySelectorAll('a[href*="dowork"], a[href*="doHomeWorkNew"]').length >= 2;
  }

  function isWorkPage() {
    return /dowork|doHomeWorkNew/i.test(location.href)
      || document.querySelectorAll(Q_SEL).length > 0;
  }

  // ---------------------------------------------------------------- 单份作业流程
  async function doCurrentWork() {
    const qs = extractQuestions();
    if (!qs.length) return { state: 'no-question' };
    log(`共 ${qs.length} 题，开始作答`);
    let filled = 0;
    const pending = [];
    for (const q of qs) {
      status(`答题 ${q.index}/${qs.length}`);
      const prompt = `题型：${q.type}\n题干：${q.stem}\n`
        + (q.options.length ? '选项：\n' + q.options.map(o => `${o.letter}. ${o.text}`).join('\n') : '');
      const ans = await askAI(prompt);
      if (!ans) { pending.push(q.index); log(`[${q.index}] ${q.type} 无答案`); continue; }
      const ok = fillOne(q, ans);
      await sleep(CFG.gap);
      if (ok && verifyOne(q)) { filled++; log(`[${q.index}] ${q.type} ${ans.slice(0, 14)}`); }
      else { pending.push(q.index); log(`[${q.index}] ${q.type} 填写未生效`); }
    }
    const rate = filled / qs.length;
    status(`已答 ${filled}/${qs.length}（${Math.round(rate * 100)}%）`);
    if (pending.length || rate < CFG.minFill) {
      log(`未达标（${Math.round(rate * 100)}% < ${Math.round(CFG.minFill * 100)}%），不提交`);
      return { state: 'low-fill', filled, total: qs.length, pending };
    }
    if (!CFG.autoSubmit) { log('已填完，按设置为不自动提交'); return { state: 'filled', filled, total: qs.length }; }
    const r = await submitWork();
    log(r.ok ? `提交成功（${Math.round(rate * 100)}%）` : `提交失败：${r.why}`);
    return { state: r.ok ? 'submitted' : 'submit-failed', filled, total: qs.length };
  }

  async function runOnWorkPage() {
    if (CFG.skipQuiz && /doHomeWorkNew/i.test(location.href)) {
      log('章节测验（题面混淆）默认跳过');
      return;
    }
    const done = g(DONE_KEY, []);
    const key = location.pathname + location.search;
    if (done.some(d => d.url === key)) { log('本份已处理过，跳过'); return; }
    const r = await doCurrentWork();
    if (r.state === 'submitted' || r.state === 'filled') {
      done.push({ url: key, at: Date.now(), state: r.state });
      s(DONE_KEY, done.slice(-200));
    }
    if (r.state === 'submitted') {
      const queue = g(QUEUE_KEY, []);
      const next = queue.shift();
      s(QUEUE_KEY, queue);
      if (next) { log(`下一份：${next.title}`); await sleep(1200); location.href = next.url; }
      else log('队列已跑完');
    }
  }

  async function startRun() {
    if (!CFG.key) { log('⚠ 先在设置里填 AI Key'); return; }
    if (isWorkPage() && !isListPage()) { await runOnWorkPage(); return; }
    let works = collectWorks();
    const done = g(DONE_KEY, []);
    works = works.filter(w => !done.some(d => d.url.endsWith(w.url.split('?')[0].slice(-40))));
    if (!works.length) { log('当前页没有找到未交作业链接（可在作业列表页或课程页点开始）'); return; }
    works = works.slice(0, CFG.limitPerRun);
    log(`发现 ${works.length} 份，开始第 1 份：${works[0].title}`);
    const queue = works.slice(1);
    s(QUEUE_KEY, queue);
    await sleep(1000);
    location.href = works[0].url;
  }

  // ---------------------------------------------------------------- 启动
  function boot() {
    buildPanel();
    log('就绪 v2.0.0');
    if (isWorkPage() && !isListPage()) {
      const queue = g(QUEUE_KEY, []);
      log(queue.length ? `继续队列（剩 ${queue.length} 份）` : '检测到作业页');
      setTimeout(() => { if (CFG.key) runOnWorkPage(); else status('待填 Key'); }, 1500);
    } else if (isListPage()) {
      status('作业列表页，可点开始');
    }
    if (typeof GM_registerMenuCommand === 'function') {
      GM_registerMenuCommand('开始做作业', startRun);
      GM_registerMenuCommand('清空记录', () => { s(QUEUE_KEY, []); s(DONE_KEY, []); log('已清空'); });
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
