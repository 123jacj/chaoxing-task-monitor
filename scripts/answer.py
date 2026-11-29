"""自主作答：抓取未交作业的题目 -> 求解（题库/LLM/规则）-> 按题型自动填答 -> 暂存或提交。

流程（对应 SKILL.md「自主作答」章节）：
    1. 复用 scan.collect_tasks 拿到当前学期未交作业；或 --url 直接指定一份
    2. 打开作答页，等题目 DOM 出现（div.questionLi / div.TiMu）
    3. 逐题提取题干/选项/控件信息，判定题型
    4. qbank.solve 出答案（题库精确/相似 -> LLM -> 规则）
    5. 按题型填答：单选 radio、多选 checkbox、判断对错、填空依次填、简答写文本
    6. 填完截图 + 写日志 + 回写题库；--submit 才真正提交，否则尝试"暂时保存"

用法：
    python answer.py --learn                  # 只提取题目并求解，不填不提交
    python answer.py --limit 1                # 作答 1 份，填完暂存
    python answer.py --limit 1 --submit       # 填完并提交
    python answer.py --url "<作业详情URL>" --submit
    python answer.py --course 网络 --policy llm --submit

退出码：0 全部处理完成；1 无登录态；2 抓取错误；3 登录失效；
        4 存在未解答/需复核题目（未提交）；5 题目结构未识别。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

import qbank
from config import (
    ANSWER_ALLOW_SUBJECTIVE,
    ANSWER_ENABLED,
    ANSWER_FALLBACK_POLICY,
    ANSWER_LOG,
    ANSWER_MATCH_THRESHOLD,
    ANSWER_MAX_QUESTIONS,
    ANSWER_MAX_WORKS,
    ANSWER_MIN_CONFIDENCE,
    ANSWER_REPORT,
    ANSWER_SHOTS,
    ANSWER_SUBMIT,
    BROWSER_CHANNEL,
    STALE_STATE_DAYS,
    STORAGE_STATE,
)
from focus import is_archived, since as focus_since
from scan import TODO_STATUSES, LoginExpiredError, collect_tasks, load_seen

# ---------------------------------------------------------------- 页面 JS

# 题目容器：按优先级尝试多套选择器（学习通改版频繁，逐版兼容）
JS_NODES = """(() => {
  const sels = ['div.questionLi', 'div.TiMu', 'div.questionItem', 'div.mark_item',
                'div.singleQuesId', 'div.quesDetail'];
  for (const s of sels) {
    const n = document.querySelectorAll(s);
    if (n.length >= 1) return Array.from(n);
  }
  return Array.from(document.querySelectorAll('h3.mark_name'))
    .map(h => h.closest('div')).filter(Boolean);
})()"""

JS_EXTRACT = """(() => {
  const nodes = __NODES__;
  const FM = window.__CX_FONT_MAP__ || {};
  // 题面若被 font-cxsecret 混淆，用 font_decode.py 注入的映射表还原
  const dec = s => (s ? Array.from(s).map(c => FM[c] || c).join('') : s);
  const pick = el => dec((el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim());
  const out = [];
  nodes.forEach((n, i) => {
    const head = n.querySelector('.mark_name, .Zy_TItle, .timu, h3, .stem, .question-title') || n;
    let stem = pick(head);
    stem = stem.replace(/^\\s*(第\\s*\\d+\\s*题|\\d+\\s*[.、)．])\\s*/, '');
    let typeHint = '';
    const tm = stem.match(/^[（(]\\s*([^)）]{1,10}?)\\s*[)）]/);
    if (tm) { typeHint = tm[1]; stem = stem.slice(tm[0].length).trim(); }
    const typename = n.getAttribute('typename') || '';
    const opts = []; const seen = new Set();
    n.querySelectorAll('div.answerBg, ul.mark_letter > li, ul.Zy_ulTop > li, li[role=option], '
      + '.Zy_ulTop li, .optionList li, .answerList li, li.option, label.option, .option-item, .stem_answer li')
      .forEach(li => {
        const inp = li.querySelector('input[type=radio], input[type=checkbox]');
        const span = li.querySelector('span[data]');
        const txtEl = li.querySelector('.answer_p') || li;
        const txt = pick(txtEl);
        if (!txt && !span) return;
        const letter = ((span && span.getAttribute('data')) || (txt.match(/^([A-Za-z])[、.．:：]\\s*/) || [])[1]
          || (inp && inp.value) || '').toUpperCase();
        const k = letter + '|' + txt;
        if (seen.has(k)) return;
        seen.add(k);
        opts.push({letter: letter, text: txt || (span ? span.textContent : ''),
                   value: inp ? inp.value : '', kind: inp ? inp.type : (li.getAttribute('role') || '')});
      });
    out.push({
      index: i + 1, stem: stem, type_hint: typeHint || typename, options: opts,
      radios: n.querySelectorAll('input[type=radio]').length,
      checks: n.querySelectorAll('input[type=checkbox]').length,
      texts: n.querySelectorAll('input[type=text], input:not([type])').length,
      textareas: n.querySelectorAll('textarea').length,
      editors: n.querySelectorAll('[contenteditable=true]').length
    });
  });
  return out;
})()"""

JS_CHECK = """(([idx, letters]) => {
  const nodes = __NODES__;
  const n = nodes[idx - 1];
  if (!n) return {ok: 0, miss: ['no-node']};
  const inputs = Array.from(n.querySelectorAll('input[type=radio], input[type=checkbox]'));
  const textOf = el => ((el.closest('li') || el.parentElement || el).innerText || '')
    .replace(/\\s+/g, '').toUpperCase();
  let ok = 0; const miss = [];
  const pickable = Array.from(n.querySelectorAll(
    'div.answerBg, ul.mark_letter > li, li[role=option], .Zy_ulTop > li'));
  // 多选：先清空页面已有选中（上次草稿残留会把答案污染成 toggle 结果）
  const isMulti = ((n.getAttribute('typename') || '').indexOf('多选') >= 0)
    || inputs.some(x => x.type === 'checkbox');
  if (isMulti) {
    pickable.forEach(d => {
      if ((d.getAttribute('aria-checked') || '') === 'true') { try { d.click(); } catch (e) {} }
    });
    inputs.forEach(x => { if (x.type === 'checkbox' && x.checked) { try { x.click(); } catch (e) {} } });
  }
  letters.forEach(L => {
    const U = String(L).toUpperCase();
    // 1) 有 input 的题型：直接按 value / 文本定位
    let t = inputs.find(x => (x.value || '').toUpperCase() === U);
      // 其次用 span[data]（超星新版真实提交值）；绝不按文本匹配 ——
      // 文本自带的显示编号顺序会被打乱（data=A 的选项文本可能以 "B" 开头）
      if (!t) {
        const el0 = pickable.find(x => {
          const span = x.querySelector('span[data]');
          return !!span && (span.getAttribute('data') || '').toUpperCase() === U;
        });
        if (el0) {
          try { el0.click(); } catch (e) {}
          const inp1 = el0.querySelector('input[type=radio], input[type=checkbox]');
          if (inp1) {
            inp1.checked = true;
            inp1.dispatchEvent(new Event('change', {bubbles: true}));
          }
          ok++;
          return;
        }
      }
    if (t) {
      const li = t.closest('li') || t.parentElement;
      if (li) { try { li.click(); } catch (e) {} }
      t.checked = true;
      t.dispatchEvent(new Event('change', {bubbles: true}));
      t.dispatchEvent(new Event('click', {bubbles: true}));
      ok++;
      return;
    }
    // 2) 无 input 的 li[role=option] / div.answerBg 型（超星新版作答页）：点元素即选中
    const el = pickable.find(x => {
      const span = x.querySelector('span[data]');
      if (span && (span.getAttribute('data') || '').toUpperCase() === U) return true;
      const s = ((x.innerText || '') + '').replace(/\\s+/g, '').toUpperCase();
      return s.indexOf(U + '.') === 0 || s.indexOf(U + '、') === 0 || s.indexOf(U) === 0;
    });
    if (el) {
      try { el.click(); } catch (e) {}
      ok++;
      return;
    }
    miss.push(U);
  });
  return {ok: ok, miss: miss};
})"""

# 填答后自检：每题是否已在页面上留下答案（隐藏字段 / aria-checked / 输入值）
JS_VERIFY = """(() => {
  const nodes = Array.from(document.querySelectorAll('div.questionLi'));
  return nodes.map((n, i) => {
    const qid = (n.id || '').replace('question', '') || n.getAttribute('data') || '';
    const hidden = n.querySelector('input[type=hidden][name^=answer]:not([name^=answertype])');
    // 只认 UI 真实选中态：hidden 字段是草稿，写了也不代表页面上选过
    const uiChecked = n.querySelectorAll(
      'div.answerBg[aria-checked=true], .answerBg.cur, .answerBg.check_answer, '
      + 'li[role=option][aria-selected=true], li[aria-checked=true], .mark_letter .cur').length;
    const inputChecked = Array.from(n.querySelectorAll('input[type=radio], input[type=checkbox]'))
      .filter(x => x.checked).length;
    const blanks = Array.from(n.querySelectorAll('input[type=text], textarea'))
      .filter(t => (t.value || '').trim()).length;
    return {index: i + 1, qid: qid, hidden: hidden ? (hidden.value || '') : '',
            checked: uiChecked + inputChecked, blanks: blanks};
  });
})()"""

JS_FILL = """(([idx, values]) => {
  const nodes = __NODES__;
  const n = nodes[idx - 1];
  if (!n) return {ok: 0};
  const boxes = Array.from(n.querySelectorAll(
    'input[type=text]:not([readonly]), input:not([type]):not([readonly]), textarea'));
  let ok = 0;
  boxes.forEach((el, i) => {
    const v = (values[i] !== undefined && values[i] !== '')
      ? values[i] : (values[values.length - 1] || '');
    if (!v) return;
    el.focus();
    el.value = v;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    el.dispatchEvent(new Event('blur', {bubbles: true}));
    ok++;
  });
  return {ok: ok};
})"""

JS_ESSAY = """(([idx, text]) => {
  const nodes = __NODES__;
  const n = nodes[idx - 1];
  if (!n) return {ok: 0, how: 'no-node'};
  const ta = n.querySelector('textarea');
  if (ta) {
    ta.focus(); ta.value = text;
    ta.dispatchEvent(new Event('input', {bubbles: true}));
    ta.dispatchEvent(new Event('change', {bubbles: true}));
    return {ok: 1, how: 'textarea'};
  }
  const ed = n.querySelector('[contenteditable=true]');
  if (ed) {
    ed.focus(); ed.innerText = text;
    ed.dispatchEvent(new Event('input', {bubbles: true}));
    ed.dispatchEvent(new Event('blur', {bubbles: true}));
    return {ok: 1, how: 'editor'};
  }
  const inp = n.querySelector('input[type=text]');
  if (inp) {
    inp.value = text;
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    return {ok: 1, how: 'input'};
  }
  return {ok: 0, how: 'none'};
})"""

JS_CLICK_TEXT = """((payload) => {
  const texts = Array.isArray(payload) ? payload : (payload.texts || []);
  const strict = !Array.isArray(payload) && !!payload.strict;
  const els = Array.from(document.querySelectorAll(
    'a, button, input[type=button], input[type=submit], span, div'));
  let best = null, bestScore = 1e9, bestText = '';
  els.forEach(e => {
    const s = ((e.innerText || e.value || '') + '').replace(/\\s+/g, '').trim();
    if (!s || s.length > 16) return;
    for (let i = 0; i < texts.length; i++) {
      const t = texts[i];
      const exact = s === t;
      if (!exact && (strict || s.indexOf(t) < 0)) continue;
      let score = (exact ? 0 : 20) + i * 2 + s.length;
      const tag = e.tagName.toLowerCase();
      if (tag === 'a' || tag === 'button' || tag === 'input') score -= 6;
      if (e.offsetParent === null) score += 4;
      if (score < bestScore) { bestScore = score; best = e; bestText = s; }
    }
  });
  if (best) {
    try { best.scrollIntoView({block: 'center'}); } catch (e) {}
    best.click();
    return bestText;
  }
  return null;
})"""

JS_HAS_SUBMIT = """(() => {
  const words = ['提交', '提交作业', '暂时保存', '保存'];
  return Array.from(document.querySelectorAll('a, button, div, span')).some(e => {
    const t = ((e.innerText || e.value || '') + '').trim();
    return words.indexOf(t) >= 0 && e.offsetParent !== null;
  });
})()"""

JS_PAGE_TEXT = "() => (document.body ? document.body.innerText : '')"

# 判断题答案 -> 选项文本关键词
JUDGE_KEYS = {
    "对": ("正确", "对", "是", "true", "√", "T"),
    "错": ("错误", "错", "否", "false", "×", "F"),
}


# ---------------------------------------------------------------- 工具

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str) -> None:
    print(msg, flush=True)


def _to_letters(question: dict, answer: str) -> list[str]:
    """把答案还原成选项字母列表：支持字母、判断对错、选项原文。"""
    qtype = question.get("type") or ""
    opts = question.get("options") or []
    ans = str(answer or "").strip()
    if not ans:
        return []

    if qtype == qbank.T_JUDGE:
        keys = JUDGE_KEYS.get(ans, ())
        for o in opts:
            text = (o.get("text") or "").upper()
            if any(k.upper() in text for k in keys):
                return [o.get("letter") or ""]
        # 退化：判断题按 A/B 兜底
        return ["A"] if ans == "对" else ["B"]
    letters = [c.upper() for c in re.findall(r"[A-Za-z]", ans)]
    known = {str(o.get("letter") or "").upper() for o in opts if o.get("letter")}
    if letters and (not known or set(letters) <= known):
        return letters

    # 答案给的是选项原文：按包含关系反查
    norm = qbank.normalize_stem(ans)
    for o in opts:
        text = qbank.normalize_stem(o.get("text") or "")
        if text and (norm in text or text in norm):
            return [o.get("letter") or ""]
    return letters


def _work_id(task: dict) -> str:
    m = re.search(r"workId=(\d+)", task.get("url") or "", re.I)
    if m:
        return m.group(1)
    raw = task.get("id") or task.get("title") or "work"
    return re.sub(r"[^\w\-]+", "_", raw)[:60]


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 页面操作

def _ensure_font_map(page) -> None:
    """测验页题面被 font-cxsecret 混淆时解密一次，注入 window.__CX_FONT_MAP__ 供抓题使用。"""
    try:
        n = page.evaluate("() => document.querySelectorAll('.font-cxsecret').length")
    except Exception:  # noqa: BLE001
        return
    if not n:
        return
    try:
        import font_decode
        mapping, info = font_decode.decode_from_page(page)
        if mapping:
            _log(f"    [解密] 题面混淆 {n} 处 -> 还原 {len(mapping)} 字"
                 f"（基准 {info.get('base')}，置信 {info.get('mean_score')}）")
        else:
            _log(f"    [解密] 未取到映射：{info.get('error') or info.get('note')}")
    except Exception as exc:  # noqa: BLE001
        _log(f"    [解密] 失败，按原文继续：{str(exc)[:70]}")


def _extract(page) -> list[dict]:
    _ensure_font_map(page)
    return page.evaluate(JS_EXTRACT.replace("__NODES__", JS_NODES))


def open_work_page(page, task: dict) -> str:
    """打开作业页。返回
    ready（可作答）/ preview（只读预览，已截止或已提交）/ locked（章节任务点未达标）
    / submitted（已提交态）/ unknown（结构未识别）。"""
    page.goto(task["url"], wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2200)

    body = page.evaluate(JS_PAGE_TEXT) or ""
    if re.search(r"(已提交|已完成|待批阅|已批阅)", body) and not re.search(r"(开始作答|继续作答|作答中)", body):
        _log(f"    [跳过] 该作业状态已是提交态：{re.search(r'(已提交|已完成|待批阅|已批阅)', body).group(1)}")
        return "submitted"

    for _ in range(3):
        if _extract(page):
            if _page_answerable(page):
                return "ready"
            if "/work/preview" in page.url or "预览" in body:
                _log("    [只读] 落在预览页（已截止或已提交），不能填答")
                return "preview"
            return "preview"
        clicked = page.evaluate(JS_CLICK_TEXT, ["开始作答", "继续作答", "开始答题", "继续答题", "开始", "作答"])
        page.wait_for_timeout(2500)
        if _extract(page):
            return "ready" if _page_answerable(page) else "preview"
        if not clicked:
            break
    if "章节任务点未达标" in body or "任务点未达标" in body:
        _log("    [受限] 章节任务点未达标，平台禁止作答")
        return "locked"
    return "unknown"


def _page_answerable(page) -> bool:
    """可作答判定：有提交/保存按钮即视为可填写作答页。"""
    try:
        return bool(page.evaluate(JS_HAS_SUBMIT))
    except Exception:  # noqa: BLE001
        return False


def _detect_frame(page):
    """题目可能在 iframe 内：返回能提取到题目的执行上下文。"""
    if _extract(page):
        return page
    for frame in page.frames:
        try:
            _ensure_font_map(frame)
            got = frame.evaluate(JS_EXTRACT.replace("__NODES__", JS_NODES))
            if got:
                _log(f"    [frame] 题目位于子框架 {frame.url[:70]}")
                return frame
        except Exception:  # noqa: BLE001
            continue
    return None


def plan_answers(questions: list[dict], args, bank: dict) -> list[dict]:
    """为每道题生成作答决策。"""
    decisions = []
    for q in questions:
        qtype = qbank.classify(q.get("stem", ""), q.get("options"), q)
        question = {"stem": q.get("stem", ""), "type": qtype,
                    "options": q.get("options") or []}
        if args.types and qtype not in args.types:
            decisions.append({**question, "index": q["index"], "answer": "",
                              "source": "skipped", "confidence": 0.0,
                              "reason": f"题型过滤（{qtype}）", "needs_review": False,
                              "action": "skip"})
            continue

        dec = qbank.solve(question, bank=bank, policy=args.policy,
                          min_confidence=ANSWER_MIN_CONFIDENCE,
                          allow_llm=not args.no_llm,
                          threshold=ANSWER_MATCH_THRESHOLD)
        action = "fill" if dec["answer"] else "skip"
        if qtype == qbank.T_ESSAY and not ANSWER_ALLOW_SUBJECTIVE:
            action, dec["reason"] = "skip", "主观题自动作答已关闭（ANSWER_ALLOW_SUBJECTIVE）"
        decisions.append({**question, "index": q["index"], **dec,
                          "needs_review": bool(dec.get("needs_review")) or action == "skip",
                          "action": action})
    return decisions


def apply_decisions(page, questions: list[dict], decisions: list[dict]) -> dict:
    """按题型把决策写进页面控件。"""
    stats = {"filled": 0, "skipped": 0, "failed": 0}
    for q, dec in zip(questions, decisions):
        if dec["action"] != "fill":
            stats["skipped"] += 1
            continue
        idx, qtype, answer = q["index"], dec["type"], dec["answer"]
        try:
            if qtype in (qbank.T_SINGLE, qbank.T_MULTI, qbank.T_JUDGE):
                letters = [L for L in _to_letters(dec, answer) if L]
                if not letters:
                    stats["failed"] += 1
                    dec.update(action="skip", reason="答案无法映射到选项")
                    continue
                res = page.evaluate(JS_CHECK.replace("__NODES__", JS_NODES), [idx, letters])
                if res.get("ok"):
                    stats["filled"] += 1
                    dec["applied"] = ",".join(letters)
                else:
                    stats["failed"] += 1
                    dec.update(action="skip", reason=f"选项未命中 {res.get('miss')}")
            elif qtype == qbank.T_FILL:
                values = qbank.split_fill(answer)
                res = page.evaluate(JS_FILL.replace("__NODES__", JS_NODES), [idx, values])
                if res.get("ok"):
                    stats["filled"] += 1
                    dec["applied"] = values
                else:
                    stats["failed"] += 1
                    dec.update(action="skip", reason="未找到填空输入框")
            else:  # 简答
                res = page.evaluate(JS_ESSAY.replace("__NODES__", JS_NODES), [idx, answer])
                if res.get("ok"):
                    stats["filled"] += 1
                    dec["applied"] = res.get("how")
                else:
                    stats["failed"] += 1
                    dec.update(action="skip", reason="未找到简答输入区")
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            dec.update(action="skip", reason=f"填答异常 {str(exc)[:60]}")
        page.wait_for_timeout(120)
    return stats


def finish(ctx, page, submit: bool) -> dict:
    """提交或暂存；ctx 是题目所在上下文（可能是 iframe），page 用于接原生弹窗。"""
    dialogs: list[str] = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))

    texts = ["提交作业", "提交", "确认提交"] if submit else ["暂时保存", "保存", "暂存"]
    clicked = ctx.evaluate(JS_CLICK_TEXT, texts)
    page.wait_for_timeout(2500)
    if not clicked:
        return {"action": "submit" if submit else "save", "ok": False,
                "detail": "未找到按钮"}
    # 提交确认弹窗（自定义 DOM 弹窗，非原生 dialog）：只点文字完全匹配的按钮
    ctx.evaluate(JS_CLICK_TEXT, {"texts": ["确定", "确认", "确认提交", "是"], "strict": True})
    page.wait_for_timeout(2500)
    body = page.evaluate(JS_PAGE_TEXT) or ""
    ok = bool(re.search(r"(提交成功|保存成功|已提交|已完成|待批阅)", body))
    return {"action": "submit" if submit else "save", "ok": ok,
            "detail": f"按钮={clicked}；对话框={dialogs}"}


def process_work(context, task: dict, args, bank: dict, stats: dict) -> dict:
    """处理单份作业：提取 -> 求解 -> 填答 -> 暂存/提交。"""
    wid = _work_id(task)
    result = {"work_id": wid, "title": task.get("title", ""), "course": task.get("course", ""),
              "status": "", "questions": 0, "filled": 0, "skipped": 0, "failed": 0,
              "needs_review": 0, "unverified": [], "shot": "", "decisions": []}
    page = context.new_page()
    try:
        _log(f"  [打开] {task.get('title', '')[:30]} ({wid})")
        state = open_work_page(page, task)
        if state == "submitted":
            result["status"] = "已提交(跳过)"
            return result
        if state == "preview":
            result["status"] = "只读预览(不可作答)"
            result["questions"] = len(_extract(page))
            return result
        if state == "locked":
            result["status"] = "章节任务点未达标"
            return result
        if state == "unknown":
            result["status"] = "题目结构未识别"
            _log("    [结构] 未识别到题目（用 scripts/probes/explore_dowork.py 重新摸 DOM）")
            return result

        target = _detect_frame(page) or page
        questions = _extract(target)
        result["questions"] = len(questions)
        _log(f"    [题目] 共 {len(questions)} 道")
        if not questions:
            result["status"] = "题目解析为空"
            return result

        if ANSWER_MAX_QUESTIONS:
            questions = questions[:ANSWER_MAX_QUESTIONS]

        decisions = plan_answers(questions, args, bank)
        result["needs_review"] = sum(1 for d in decisions if d.get("needs_review") and d["action"] == "fill")

        if args.learn or args.dry_run:
            result["status"] = "仅提取（未改动页面）"
            result["needs_review"] = sum(1 for d in decisions if d.get("needs_review"))
            result["decisions"] = decisions
            return result

        counts = apply_decisions(target, questions, decisions)
        result.update({"filled": counts["filled"], "skipped": counts["skipped"],
                       "failed": counts["failed"]})
        result["needs_review"] = sum(1 for d in decisions if d.get("needs_review"))

        # 页面侧自检：答案是否真的落到页面上（隐藏字段 / 选中态 / 输入值）
        try:
            verify = target.evaluate(JS_VERIFY)
        except Exception:  # noqa: BLE001
            verify = []
        unverified = []
        for v, dec in zip(verify, decisions):
            dec["page_state"] = v
            answered = (v.get("checked", 0) > 0) if (dec.get("type") in ("单选题", "多选题", "判断题")) \
                else (v.get("blanks", 0) > 0 or bool((v.get("hidden") or "").strip()))  # 选择题只认 UI 选中
            if dec["action"] == "fill" and not answered:
                unverified.append(v.get("index"))
                dec["action"] = "skip"
                dec["reason"] = (dec.get("reason") or "") + "；页面未记录该答案"
                dec["needs_review"] = True
        result["unverified"] = unverified
        if unverified:
            result["needs_review"] = len(unverified) + sum(
                1 for d in decisions if d.get("needs_review") and d["action"] == "fill")
            _log(f"    [自检] {len(unverified)} 题答案未落到页面：{unverified[:8]}")

        ANSWER_SHOTS.mkdir(parents=True, exist_ok=True)
        shot = ANSWER_SHOTS / f"{wid}_{datetime.now():%Y%m%d_%H%M%S}.png"
        try:
            page.screenshot(path=str(shot), full_page=False)
            result["shot"] = str(shot)
        except Exception:  # noqa: BLE001
            pass

        # 回写题库：只有真正落到页面的答案才入库，来源与置信度原样记录
        for dec in decisions:
            if dec["action"] == "fill" and dec.get("answer"):
                qbank.record({"stem": dec["stem"], "type": dec["type"],
                              "options": dec.get("options") or []},
                             dec["answer"], source=dec.get("source") or "manual",
                             confidence=float(dec.get("confidence") or 0), bank=bank,
                             path=Path(str(qbank.QUESTION_BANK)))

        if args.submit and result["needs_review"] and not args.force:
            result["status"] = f"有 {result['needs_review']} 题需复核，未提交（--force 可强制）"
            _log("    [提交] 跳过：" + result["status"])
        else:
            fin = finish(target, page, submit=bool(args.submit))
            result["status"] = ("已提交" if args.submit else "已暂存") if fin["ok"] else f"未完成：{fin['detail']}"
            result["finish"] = fin
            _log(f"    [{'提交' if args.submit else '暂存'}] {result['status']}")

        result["decisions"] = decisions
        stats["filled"] += result["filled"]
        return result
    finally:
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 任务选择

def select_tasks(context, args) -> list[dict]:
    if args.url:
        m = re.search(r"workId=(\d+)", args.url, re.I)
        return [{"id": f"url_{m.group(1) if m else 'manual'}", "title": args.url[-40:],
                 "course": "指定 URL", "status": "未交", "deadline": "", "url": args.url}]

    tasks = collect_tasks(context)
    todo = [t for t in tasks if t.get("status") in TODO_STATUSES and t.get("url")]

    # 只关注"从现在开始"的作业：历史旧账默认跳过（--include-archived 可放开）
    focus = focus_since()
    if focus and not args.include_archived:
        seen = load_seen()
        keep, dropped = [], 0
        for t in todo:
            if is_archived(t, seen, focus):
                dropped += 1
            else:
                keep.append(t)
        if dropped:
            _log(f"[关注] 跳过 {dropped} 份历史作业（早于 {focus:%Y-%m-%d %H:%M}，--include-archived 可放开）")
        todo = keep

    if args.course:
        todo = [t for t in todo if args.course in (t.get("course") or "")]
    limit = args.limit or ANSWER_MAX_WORKS
    todo = todo[:limit]
    _log(f"[任务] 未交作业 {len(todo)} 份待处理（过滤后）")
    return todo


# ---------------------------------------------------------------- 自测

FIXTURE = Path(__file__).resolve().parent / "tests" / "dowork_fixture.html"

JS_FIXTURE_STATE = """(() => {
  const q = i => document.querySelectorAll('div.questionLi')[i - 1];
  return {
    q1: (q(1).querySelector('input:checked') || {}).value || '',
    q2: Array.from(q(2).querySelectorAll('input:checked')).map(x => x.value).sort().join(''),
    q3: (q(3).querySelector('input:checked') || {}).value || '',
    q4: Array.from(q(4).querySelectorAll('input[type=text]')).map(x => x.value),
    q5: (q(5).querySelector('textarea') || {}).value || '',
    tip: (document.getElementById('tip') || {}).innerText || ''
  };
})()"""


def self_test() -> int:
    """离线全链路自测：夹具 HTML -> 提取 -> 题型 -> 题库求解 -> 填答 -> 提交。"""
    import tempfile

    if not FIXTURE.exists():
        print(f"[自测] 缺少夹具：{FIXTURE}", file=sys.stderr)
        return 1

    fails: list[str] = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got={got!r} want={want!r}")

    args = build_parser(["--no-llm", "--policy", "skip"])
    seed = [
        ("TCP 三次握手中，服务器回应的第二个报文是？", qbank.T_SINGLE, "B"),
        ("下列属于传输层协议的有？", qbank.T_MULTI, "AC"),
        ("UDP 是面向连接的可靠传输协议。", qbank.T_JUDGE, "错"),
        ("OSI 参考模型共分为 ___ 层，TCP/IP 模型分为 ___ 层。", qbank.T_FILL, "7|||4"),
        ("简述 TCP 与 UDP 的主要区别。", qbank.T_ESSAY,
         "TCP 面向连接、可靠、有序，开销大；UDP 无连接、不可靠、开销小，适合实时业务。"),
    ]

    with tempfile.TemporaryDirectory() as tmp:
        bank_path = Path(tmp) / "bank.json"
        bank = {"version": 1, "items": {}}
        for stem, qtype, ans in seed:
            qbank.record({"stem": stem, "type": qtype, "options": []}, ans,
                         source="manual", confidence=1.0, bank=bank, path=bank_path)

        channel = BROWSER_CHANNEL
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel=channel, headless=True)
                page = browser.new_page()
                page.goto(FIXTURE.as_uri(), wait_until="domcontentloaded")
                questions = _extract(page)
                check("题目数量", len(questions), 5)

                types = [qbank.classify(q["stem"], q["options"], q) for (_, expect, _), q in zip(seed, questions)]
                check("题型判定", types, [qbank.T_SINGLE, qbank.T_MULTI, qbank.T_JUDGE,
                                          qbank.T_FILL, qbank.T_ESSAY])

                decisions = plan_answers(questions, args, bank)
                check("作答计划-全部可答", sum(1 for d in decisions if d["action"] == "fill"), 5)
                check("作答计划-来源", [d["source"] for d in decisions], ["manual"] * 5)

                counts = apply_decisions(page, questions, decisions)
                check("填答计数", counts["filled"], 5)

                dom = page.evaluate(JS_FIXTURE_STATE)
                check("单选落值", dom["q1"], "B")
                check("多选落值", dom["q2"], "AC")
                check("判断落值", dom["q3"], "B")
                check("填空落值", dom["q4"], ["7", "4"])
                check("简答非空", bool(dom["q5"].strip()), True)

                fin = finish(page, page, submit=True)
                check("提交动作", fin["ok"], True)
                check("提交回显", page.evaluate(JS_FIXTURE_STATE)["tip"], "提交成功")
                browser.close()
        except Exception as exc:  # noqa: BLE001
            fails.append(f"运行异常（浏览器通道 {channel}）：{type(exc).__name__}: {str(exc)[:160]}")

    if fails:
        print("[自测] 失败项：")
        for f in fails:
            print("  -", f)
        return 1
    print("[自测] 全链路通过：5 题提取/题型/题库/填答/提交 均符合预期")
    return 0


# ---------------------------------------------------------------- CLI

def build_parser(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description="学习通作业自主作答（题库/LLM/规则）")
    ap.add_argument("--url", help="直接指定作业详情 URL（跳过扫描）")
    ap.add_argument("--course", help="课程名关键词过滤")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几份作业（默认取 config.ANSWER_MAX_WORKS）")
    ap.add_argument("--max-questions", type=int, default=0, help="每份作业最多答几题（0=不限）")
    ap.add_argument("--submit", action="store_true", default=ANSWER_SUBMIT, help="填完并提交（默认只暂存）")
    ap.add_argument("--force", action="store_true", help="存在需复核题目时也提交")
    ap.add_argument("--learn", action="store_true", help="只提取题目与求解，不改动页面（可安全批量跑）")
    ap.add_argument("--dry-run", action="store_true", help="同 --learn")
    ap.add_argument("--policy", default=ANSWER_FALLBACK_POLICY, choices=["skip", "rule", "llm"],
                    help="题库未命中时的兜底策略")
    ap.add_argument("--no-llm", action="store_true", help="禁用 LLM 兜底")
    ap.add_argument("--types", default="", help="只作答这些题型，逗号分隔（如 单选题,判断题）")
    ap.add_argument("--include-archived", action="store_true",
                    help="处理早于关注下限（config.FOCUS_FROM）的历史作业")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口（反自动化检测更友好）")
    ap.add_argument("--self-test", action="store_true", help="离线夹具自测：提取/题型/填答/提交全链路")
    args = ap.parse_args(argv)
    args.dry_run = args.dry_run or args.learn
    args.types = {t.strip() for t in args.types.split(",") if t.strip()}
    args.max_questions = args.max_questions or ANSWER_MAX_QUESTIONS
    return args


def main() -> int:
    args = build_parser()
    if args.self_test:
        return self_test()
    if not ANSWER_ENABLED:
        print("[关闭] config.ANSWER_ENABLED=False", file=sys.stderr)
        return 0
    if not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}，请先运行 login_once.py", file=sys.stderr)
        return 1

    age = (datetime.now() - datetime.fromtimestamp(STORAGE_STATE.stat().st_mtime)).days
    if age > STALE_STATE_DAYS:
        print(f"[警告] 登录态已 {age} 天，可能过期", file=sys.stderr)

    bank = qbank.load_bank()
    _log(f"[题库] {len(bank.get('items') or {})} 条；LLM {'可用' if qbank.llm_available() else '未配置'}；策略 {args.policy}")

    started = _now()
    stats = {"filled": 0, "works": 0, "submitted": 0}
    report = {"started_at": started, "finished_at": "", "works": [], "totals": {},
              "options": {"mode": "learn" if args.dry_run else ("submit" if args.submit else "save"),
                          "policy": args.policy,
                          "llm": qbank.llm_available() and not args.no_llm}}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
        try:
            context = browser.new_context(storage_state=str(STORAGE_STATE),
                                          viewport={"width": 1400, "height": 950})
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] 登录态文件无法读取（{STORAGE_STATE}）：{str(exc)[:160]}\n"
                  "        请重新运行 login_once.py 生成合法的 storage_state.json（不要用记事本改写该文件）",
                  file=sys.stderr)
            browser.close()
            return 1
        try:
            tasks = select_tasks(context, args)
            if not tasks:
                _log("[完成] 没有需要处理的未交作业")
                browser.close()
                return 0
            for task in tasks:
                res = process_work(context, task, args, bank, stats)
                report["works"].append(res)
                stats["works"] += 1
                if res.get("status") == "已提交":
                    stats["submitted"] += 1
                time.sleep(1.5)
        except LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            print("NEED_RELOGIN", file=sys.stderr)
            browser.close()
            return 3
        except Exception as exc:  # noqa: BLE001
            import traceback
            print(f"[错误] {exc}", file=sys.stderr)
            print(traceback.format_exc()[-1200:], file=sys.stderr)
            browser.close()
            return 2
        browser.close()

    answered = sum(w["filled"] for w in report["works"])
    pending = sum(w.get("needs_review", 0) for w in report["works"])
    unknown = sum(1 for w in report["works"] if w.get("status") == "题目结构未识别")
    report["totals"] = {"works": stats["works"], "filled": answered,
                        "needs_review": pending, "submitted": stats["submitted"],
                        "unparsed": unknown}
    report["finished_at"] = _now()
    _write_json(ANSWER_REPORT, report)

    ANSWER_LOG.parent.mkdir(parents=True, exist_ok=True)
    with ANSWER_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": report["finished_at"], "totals": report["totals"],
                             "works": [{k: w[k] for k in ("work_id", "title", "course",
                                                          "status", "questions", "filled",
                                                          "skipped", "failed")}
                                       for w in report["works"]]},
                            ensure_ascii=False) + "\n")

    _log(f"[完成] {stats['works']} 份作业，填答 {answered} 题，需复核 {pending}，"
         f"提交 {stats['submitted']}；报告 {ANSWER_REPORT}")
    if not answered and not args.dry_run:
        _log("[提示] 一题都没填上：题库为空且未配置 LLM。可 qbank.py --import 补题库、"
             "配 ANSWER_LLM_* 启用模型，或 --policy rule 用规则兜底")
    if unknown:
        _log(f"[注意] {unknown} 份作业未解析到题目，跑 scripts/probes/explore_dowork.py 摸结构")
        return 5
    if pending and not args.dry_run:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
