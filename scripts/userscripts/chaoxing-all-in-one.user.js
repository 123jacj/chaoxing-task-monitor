// ==UserScript==
// @name         学习通 全自动助手（单脚本版）
// @namespace    local.cx.auto
// @version      1.0.0
// @description  视频/文档自动播放、弹题自动作答、章节测验与作业 AI 答题、达标自动提交、自动切章。一个脚本全包。
// @author       personal
// @match        *://*.chaoxing.com/*
// @match        *://*.xuexitong.com/*
// @match        *://*.edu.cn/*
// @run-at       document-idle
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @connect      api.deepseek.com
// @connect      api.openai.com
// @connect      dashscope.aliyuncs.com
// @connect      api.moonshot.cn
// @connect      open.bigmodel.cn
// @connect      *
// ==/UserScript==

/*
 * 设计原则
 *  1) 只驱动真实播放器与真实控件，不伪造任何接口/心跳；
 *  2) 答案来源优先级：本地题库 → AI（OpenAI 兼容，需在面板填 Key）→ 放弃（不瞎填）；
 *  3) 提交是最后一步且只做一次：答题率 < minRate 不交，交过的不再交；
 *  4) 所有状态都写在右下角面板上，出问题看一眼就知道。
 */
(function () {
  'use strict';
  if (window.__CX_ALL_IN_ONE__) return;
  window.__CX_ALL_IN_ONE__ = true;

  // ---------------------------------------------------------------- 配置
  const DEF = {
    speed: 1,                 // 视频倍速（1 = 原速）
    mute: true,
    autoSubmit: true,         // 答够就提交
    minRate: 0.8,             // 提交所需答题率
    autoNext: true,           // 本章完成后自动下一节
    useAI: true,
    aiKey: '',
    aiUrl: 'https://api.deepseek.com/v1/chat/completions',
    aiModel: 'deepseek-chat',
    decodeFont: true,
    docScroll: true,
    interval: 1200             // 轮询间隔
  };
  const g = (k, d) => { try { const v = GM_getValue('cx_' + k); return v === undefined ? d : v; } catch (e) { return d; } };
  const s = (k, v) => { try { GM_setValue('cx_' + k, v); } catch (e) {} };
  const CFG = Object.assign({}, DEF, g('cfg', {}));
  const BANK = g('bank', {});              // {归一化题干: "A" | "AB" | "对" | "答案1|||答案2"}
  const SUBMITTED = new Set(g('submitted', []) || []);

  const now = () => Date.now();
  const norm = (t) => (t || '').replace(/[\s\u3000]/g, '')
    .replace(/^[（(][^)）]{1,10}[)）]/, '').replace(/^\d+[.、)．]/, '')
    .replace(/[，。；：？！,.;:?!、"'“”‘’（）()\[\]【】]/g, '').toLowerCase();

  // ---------------------------------------------------------------- 面板
  let panel, statusEl, logEl, logs = [];
  function log(msg) {
    const line = `[${new Date().toLocaleTimeString('zh-CN')}] ${msg}`;
    logs.push(line);
    if (logs.length > 60) logs.shift();
    if (logEl) logEl.textContent = logs.slice(-6).join('\n');
    try { console.log('[CX]', msg); } catch (e) {}
  }
  function setStatus(t) { if (statusEl) statusEl.textContent = t; }

  function buildPanel() {
    if (panel || window.top !== window) return;
    panel = document.createElement('div');
    panel.id = 'cx-all-panel';
    panel.innerHTML = `
      <div id="cx-h" style="display:flex;align-items:center;gap:8px;cursor:move">
        <b>📚 学习通助手</b><span id="cx-s" style="color:#0a7">启动中</span>
        <span id="cx-t" style="margin-left:auto;cursor:pointer">˅</span>
        <span id="cx-cfg" style="cursor:pointer">⚙</span>
      </div>
      <pre id="cx-l" style="margin:6px 0 0;max-height:120px;overflow:auto;white-space:pre-wrap"></pre>
      <div id="cx-c" style="display:none;margin-top:8px;font-size:12px;line-height:1.9">
        <label>倍速 <input id="cx-speed" type="number" step="0.5" min="1" max="2" style="width:52px"></label>
        <label style="margin-left:8px">提交阈值 <input id="cx-rate" type="number" step="0.05" min="0.3" max="1" style="width:56px"></label><br>
        <label><input id="cx-submit" type="checkbox"> 达标自动提交</label>
        <label style="margin-left:8px"><input id="cx-next" type="checkbox"> 自动下一节</label><br>
        <label><input id="cx-ai" type="checkbox"> 用 AI 答题</label><br>
        <input id="cx-key" type="password" placeholder="AI Key（sk-...）" style="width:96%"><br>
        <input id="cx-url" placeholder="接口地址" style="width:96%"><br>
        <input id="cx-model" placeholder="模型名" style="width:96%"><br>
        <button id="cx-save" style="margin-top:6px">保存</button>
        <span id="cx-info" style="color:#666"></span>
      </div>`;
    (document.body || document.documentElement).appendChild(panel);
    const css = document.createElement('style');
    css.textContent = `#cx-all-panel{position:fixed;right:14px;bottom:14px;width:330px;z-index:2147483647;
      background:#fffdf7;border:1px solid #e6d9b8;border-radius:10px;padding:8px 10px;
      font:12px/1.6 "Microsoft YaHei",sans-serif;color:#333;box-shadow:0 6px 22px rgba(0,0,0,.18)}`;
    document.head.appendChild(css);

    statusEl = panel.querySelector('#cx-s');
    logEl = panel.querySelector('#cx-l');
    const q = (id) => panel.querySelector(id);
    q('#cx-speed').value = CFG.speed;
    q('#cx-rate').value = CFG.minRate;
    q('#cx-submit').checked = !!CFG.autoSubmit;
    q('#cx-next').checked = !!CFG.autoNext;
    q('#cx-ai').checked = !!CFG.useAI;
    q('#cx-key').value = CFG.aiKey;
    q('#cx-url').value = CFG.aiUrl;
    q('#cx-model').value = CFG.aiModel;
    q('#cx-info').textContent = `题库 ${Object.keys(BANK).length} 条 · 已交 ${SUBMITTED.size}`;
    q('#cx-t').onclick = () => {
      const c = q('#cx-c');
      c.style.display = c.style.display === 'none' ? 'block' : 'none';
    };
    q('#cx-save').onclick = () => {
      CFG.speed = Math.max(1, Math.min(2, Number(q('#cx-speed').value) || 1));
      CFG.minRate = Math.max(0.3, Math.min(1, Number(q('#cx-rate').value) || 0.8));
      CFG.autoSubmit = q('#cx-submit').checked;
      CFG.autoNext = q('#cx-next').checked;
      CFG.useAI = q('#cx-ai').checked;
      CFG.aiKey = q('#cx-key').value.trim();
      CFG.aiUrl = q('#cx-url').value.trim() || DEF.aiUrl;
      CFG.aiModel = q('#cx-model').value.trim() || DEF.aiModel;
      s('cfg', CFG);
      log('配置已保存');
    };
    // 拖动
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

  // ---------------------------------------------------------------- 字体解密（Canvas 指纹）
  const CAND = '的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水化高自二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社义事平形相全表间样与关各重新线内数正心反你明看原又么利比或但质气第向道命此变条只没结解问意建月公无系军很情者最立代想已通并提直题党程展五果料象员革位入常文总次品式活设及管特件长求老头基资边流路级少图山统接知较将组见计别她手角期根论运农指几九区强放决西被干做必战先回则任取据处处理世技格习治督';
  const fpCache = new Map();
  let canvas, cctx;
  function fontFingerprint(ch, font) {
    const key = font + '|' + ch;
    if (fpCache.has(key)) return fpCache.get(key);
    if (!canvas) {
      canvas = document.createElement('canvas');
      canvas.width = canvas.height = 32;
      cctx = canvas.getContext('2d', { willReadFrequently: true });
    }
    cctx.clearRect(0, 0, 32, 32);
    cctx.font = '26px ' + font;
    cctx.textBaseline = 'top';
    cctx.fillStyle = '#000';
    cctx.fillText(ch, 2, 2);
    const d = cctx.getImageData(0, 0, 32, 32).data;
    const bits = new Uint8Array(1024);
    for (let i = 0, j = 0; i < d.length; i += 4, j++) bits[j] = d[i + 3] > 120 ? 1 : 0;
    fpCache.set(key, bits);
    return bits;
  }
  function dist(a, b) { let n = 0; for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) n++; return n; }

  function buildFontMap(text) {
    const map = {};
    if (!CFG.decodeFont || !text) return map;
    const chars = Array.from(new Set(text.split('').filter((c) => c.trim())));
    const cands = Array.from(new Set(CAND.split('')));
    const fonts = ['"SimSun"', '"Microsoft YaHei"', '"SimHei"'];
    let hit = 0;
    for (const ch of chars) {
      const t = fontFingerprint(ch, 'font-cxsecret');
      let ink = 0;
      for (let i = 0; i < t.length; i++) ink += t[i];
      if (ink < 8) continue;                 // 标点/空格，跳过
      let best = '', bd = 1e9;
      for (const f of fonts) {
        for (const c of cands) {
          const d = dist(t, fontFingerprint(c, f));
          if (d < bd) { bd = d; best = c; }
        }
      }
      if (best && bd < 420) { map[ch] = best; hit++; }   // 距离过大视为不可信，保留原字
    }
    if (hit) log(`字体解密 ${hit}/${chars.length}`);
    return map;
  }
  function decode(text) {
    if (!CFG.decodeFont || !text) return text;
    if (!text.includes('font-cxsecret')) return text;
    const map = buildFontMap(text.replace(/<[^>]+>/g, ''));
    let out = '';
    for (const ch of text) out += (map[ch] || ch);
    return out;
  }

  // ---------------------------------------------------------------- 题库 / AI 作答
  function askAI(prompt) {
    return new Promise((resolve) => {
      if (!CFG.useAI || !CFG.aiKey) return resolve('');
      const body = JSON.stringify({
        model: CFG.aiModel, temperature: 0,
        messages: [
          { role: 'system', content: '只输出最终答案。单选输出一个字母；多选输出连续字母；判断输出 对 或 错；填空多空用 ||| 分隔；简答不超过 80 字。' },
          { role: 'user', content: prompt }
        ]
      });
      try {
        GM_xmlhttpRequest({
          method: 'POST', url: CFG.aiUrl, data: body, timeout: 45000,
          headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + CFG.aiKey },
          onload: (r) => {
            try {
              const j = JSON.parse(r.responseText);
              const c = ((j.choices || [])[0] || {}).message || {};
              const txt = (c.content || c.reasoning_content || '').trim();
              resolve(txt.replace(/^```[a-z]*|```$/g, '').replace(/^(答案[:：]?)/, '').trim());
            } catch (e) { resolve(''); }
          },
          onerror: () => resolve(''),
          ontimeout: () => resolve('')
        });
      } catch (e) { resolve(''); }
    });
  }

  async function answerOf(stem, type, options) {
    const key = norm(stem);
    if (BANK[key]) return { ans: BANK[key], from: '题库' };
    let ans = await askAI(
      `题型：${type}\n题干：${stem}\n` +
      (options.length ? '选项：\n' + options.map((o) => `${o.letter}. ${o.text}`).join('\n') : '')
    );
    if (!ans) return { ans: '', from: '无' };
    BANK[key] = ans;
    s('bank', BANK);
    return { ans, from: 'AI' };
  }

  // ---------------------------------------------------------------- 题目提取（作业/测验通用）
  function collectQuestions() {
    const nodes = Array.from(document.querySelectorAll(
      'div.questionLi, div.singleQuesId, div.TiMu, .question-item[data-question-id]'));
    return nodes.map((n, i) => {
      const head = n.querySelector('.mark_name, .Zy_TItle, h3, .timu') || n;
      let stem = (head.innerText || '').replace(/\s+/g, ' ').trim()
        .replace(/^\s*(\d+\s*[.、)．])\s*/, '');
      const typeM = stem.match(/^[（(]\s*([^)）]{1,8})\s*[)）]/);
      if (typeM) stem = stem.slice(typeM[0].length).trim();
      const opts = [];
      n.querySelectorAll('div.answerBg, ul.Zy_ulTop > li, ul.mark_letter > li, li[role=option]').forEach((li, k) => {
        const span = li.querySelector('span[data]');
        const inp = li.querySelector('input[type=radio], input[type=checkbox]');
        const txt = (li.querySelector('.answer_p') || li).innerText.replace(/\s+/g, ' ').trim();
        if (!txt && !span) return;
        const letter = ((span && span.getAttribute('data')) || (txt.match(/^([A-Za-z])[、.．:：]/) || [])[1]
          || (inp && inp.value) || String.fromCharCode(65 + k)).toUpperCase();
        opts.push({ letter, text: txt });
      });
      const radios = n.querySelectorAll('input[type=radio]').length;
      const checks = n.querySelectorAll('input[type=checkbox]').length;
      const texts = n.querySelectorAll('input[type=text]:not([readonly]), textarea').length;
      let type = '简答';
      if (checks > 0) type = '多选';
      else if (radios > 0) {
        const j = opts.map((o) => o.text).join('');
        type = (opts.length <= 2 && /正确|错误|对|错/.test(j)) || /判断/.test(stem) ? '判断' : '单选';
      } else if (texts > 0) type = typeM && /填空/.test(typeM[1]) ? '填空' : '填空';
      if (typeM) {
        const t = typeM[1];
        if (/多选|多项/.test(t)) type = '多选';
        else if (/单选|单项/.test(t)) type = '单选';
        else if (/判断|正误/.test(t)) type = '判断';
        else if (/填空/.test(t)) type = '填空';
        else if (/简答|论述|问答/.test(t)) type = '简答';
      }
      return { idx: i + 1, node: n, stem, type, options: opts };
    });
  }

  function fillAnswer(q, ans) {
    const A = (ans || '').toUpperCase().replace(/[^A-Z对错是否]/g, '');
    if (q.type === '单选' || q.type === '多选' || q.type === '判断') {
      let letters = [];
      if (q.type === '判断') {
        const want = /对|正确|是|T|√/.test(ans) ? '对' : /错|错误|否|F|×/.test(ans) ? '错' : '';
        const pick = q.options.find((o) => (want === '对' ? /正确|对|是/ : /错误|错|否/).test(o.text));
        if (pick) letters = [pick.letter];
        else letters = want === '对' ? ['A'] : ['B'];
      } else {
        letters = (A.match(/[A-Z]/g) || []);
      }
      let ok = 0;
      q.node.querySelectorAll('div.answerBg, ul.Zy_ulTop > li, ul.mark_letter > li, li[role=option]').forEach((li) => {
        const span = li.querySelector('span[data]');
        const inp = li.querySelector('input[type=radio], input[type=checkbox]');
        const letter = ((span && span.getAttribute('data')) || (inp && inp.value) || '').toUpperCase();
        const hit = letters.indexOf(letter) >= 0;
        if (!hit) return;
        li.click();
        if (inp) { inp.checked = true; inp.dispatchEvent(new Event('change', { bubbles: true })); }
        ok++;
      });
      return ok > 0;
    }
    const boxes = Array.from(q.node.querySelectorAll('input[type=text]:not([readonly]), textarea'));
    const parts = String(ans).split(/\|\|\||；|;/).map((x) => x.trim()).filter(Boolean);
    if (!boxes.length) return false;
    boxes.forEach((el, i) => {
      el.focus();
      el.value = parts[i] !== undefined ? parts[i] : (parts[parts.length - 1] || ans);
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      el.blur();
    });
    return true;
  }

  function answeredRate() {
    const qs = collectQuestions();
    if (!qs.length) return { total: 0, filled: 0, rate: 0 };
    let filled = 0;
    qs.forEach((q) => {
      const checked = q.node.querySelectorAll(
        'input[type=radio]:checked, input[type=checkbox]:checked, .answerBg[aria-checked=true], .check_answer').length;
      const blanks = Array.from(q.node.querySelectorAll('input[type=text], textarea'))
        .filter((t) => (t.value || '').trim()).length;
      if (checked || blanks) filled++;
    });
    return { total: qs.length, filled, rate: filled / qs.length };
  }

  function pageId() {
    const m = location.href.match(/workId=(\d+)/) || location.href.match(/workid=(\d+)/)
      || location.href.match(/chapterId=(\d+)/);
    return m ? m[1] : location.pathname;
  }

  function clickSubmit() {
    const btn = Array.from(document.querySelectorAll('a, button, div, span'))
      .filter((e) => e.offsetParent !== null)
      .find((e) => /^(提交|提交作业|交卷|提交测验)$/.test((e.innerText || '').trim()));
    if (!btn) return false;
    try { btn.scrollIntoView({ block: 'center' }); btn.click(); } catch (e) { return false; }
    setTimeout(() => {
      Array.from(document.querySelectorAll('a, button, div, span'))
        .filter((e) => e.offsetParent !== null && /^(确定|确认)$/.test((e.innerText || '').trim()))
        .forEach((e) => { try { e.click(); } catch (x) {} });
    }, 1500);
    return true;
  }

  // ---------------------------------------------------------------- 作业/测验流程
  let busy = false;
  async function runQuizPage() {
    if (busy) return;
    const pid = pageId();
    if (SUBMITTED.has(pid)) { setStatus('已提交'); return; }
    const qs = collectQuestions();
    if (!qs.length) return;
    busy = true;
    try {
      setStatus(`答题 ${qs.length} 道`);
      let i = 0;
      for (const q of qs) {
        i++;
        const cur = answeredRate();
        if (cur.rate >= 0.98) break;
        const textDecoded = decode(q.stem);
        const { ans, from } = await answerOf(textDecoded, q.type, q.options.map((o) => ({ ...o, text: decode(o.text) })));
        if (ans) {
          const ok = fillAnswer(q, ans);
          log(`[${i}/${qs.length}] ${q.type} ${from} ${ans.slice(0, 12)} ${ok ? '' : '填失败'}`);
        } else {
          log(`[${i}/${qs.length}] ${q.type} 无答案，跳过`);
        }
        await new Promise((r) => setTimeout(r, 250));
      }
      const st = answeredRate();
      setStatus(`已答 ${st.filled}/${st.total}（${Math.round(st.rate * 100)}%）`);
      for (const k of Object.keys(BANK)) if (BANK[k]) s('bank', BANK);
      if (CFG.autoSubmit && st.rate >= CFG.minRate) {
        if (clickSubmit()) {
          SUBMITTED.add(pid);
          s('submitted', Array.from(SUBMITTED));
          log(`提交（${Math.round(st.rate * 100)}%）`);
          setStatus('已提交');
        }
      } else if (st.rate < CFG.minRate) {
        log(`答题率 ${Math.round(st.rate * 100)}% < ${Math.round(CFG.minRate * 100)}%，不提交`);
      }
    } finally {
      busy = false;
    }
  }

  // ---------------------------------------------------------------- 媒体 / 文档
  let lastVideo = null;
  function driveMedia() {
    const v = document.querySelector('video') || document.querySelector('audio');
    if (!v) return false;
    lastVideo = v;
    if (CFG.mute) v.muted = true;
    const target = Math.min(CFG.speed, 2);
    try { if (Math.abs((v.playbackRate || 1) - target) > 0.05) v.playbackRate = target; } catch (e) {}
    if (v.paused && !v.ended) { const p = v.play(); if (p && p.catch) p.catch(() => {}); }
    const dur = isFinite(v.duration) ? v.duration : 0;
    if (dur > 0) {
      setStatus(`播放 ${Math.floor(v.currentTime)}/${Math.floor(dur)}s x${v.playbackRate}`
        + (v.currentTime >= dur - 1.5 ? ' ✅完成' : ''));
    }
    return true;
  }

  function driveDoc() {
    if (!CFG.docScroll) return;
    let best = null;
    [document.scrollingElement, document.body].filter(Boolean)
      .concat(Array.from(document.querySelectorAll('div, section, article')))
      .forEach((e) => {
        try {
          if (e.scrollHeight > e.clientHeight + 200 && e.clientHeight > 120) {
            if (!best || e.scrollHeight - e.clientHeight > best.scrollHeight - best.clientHeight) best = e;
          }
        } catch (x) {}
      });
    if (!best) return;
    best.scrollTop = Math.min(best.scrollTop + Math.round(best.clientHeight * 0.85), best.scrollHeight);
    best.dispatchEvent(new Event('scroll', { bubbles: true }));
    const pct = best.scrollHeight
      ? Math.round(100 * (best.scrollTop + best.clientHeight) / best.scrollHeight) : 0;
    setStatus(`文档滚动 ${pct}%`);
  }

  function clickNext() {
    if (!CFG.autoNext) return false;
    const btn = Array.from(document.querySelectorAll('a, button, div, span'))
      .filter((e) => e.offsetParent !== null && e.innerText && e.innerText.trim().length <= 6)
      .find((e) => /^(下一节|下一章|下一课|下一个)$/.test(e.innerText.trim()));
    if (!btn) return false;
    try { btn.click(); log('进入下一节'); return true; } catch (e) { return false; }
  }

  // ---------------------------------------------------------------- 主循环
  let tickCount = 0;
  function tick() {
    tickCount++;
    try {
      if (window.top !== window) {           // 子 frame（播放器）只做媒体驱动
        if (driveMedia()) return;
        driveDoc();
        return;
      }
      // 顶层：判断页面类型
      if (/doHomeWorkNew|dowork|exam/i.test(location.href)
          || document.querySelector('div.questionLi, div.singleQuesId')) {
        runQuizPage();
      } else if (document.querySelector('iframe#iframe')) {
        setStatus('学习页（播放/文档在子框架里）');
      } else if (tickCount % 15 === 0) {
        const btn = document.querySelector('a, button, span');
        if (btn) setStatus('就绪');
      }
      if (tickCount % 20 === 0 && CFG.autoNext) {
        const p = document.querySelector('.ans-job-icon.ans-job-finished');
        if (p) clickNext();
      }
    } catch (e) {
      log('异常：' + (e && e.message));
    }
  }

  function boot() {
    buildPanel();
    log('单脚本版已加载 v1.0.0');
    setStatus('运行中');
    setInterval(tick, CFG.interval);
    setTimeout(tick, 800);
    if (typeof GM_registerMenuCommand === 'function') {
      GM_registerMenuCommand('清空本地题库', () => { Object.keys(BANK).forEach((k) => delete BANK[k]); s('bank', {}); log('题库已清空'); });
      GM_registerMenuCommand('重置提交记录', () => { SUBMITTED.clear(); s('submitted', []); log('提交记录已重置'); });
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
