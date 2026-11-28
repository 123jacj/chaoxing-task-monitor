"""作业托管：题库能答的自己答（0 token），答不了的交给页面里的插件 AI，最后自己提交。

分工（与用户约定的原则一致）：
    题库（qbank）        命中就直接填 —— 0 token、最快，且不惊动插件
    插件（Tampermonkey）  未命中时点插件的「一键生成答案 / 生成答案 / AI 分析」，等它原生预填
    本文件               打开作业 → 决定谁来答 → 校验预填率 → 点提交 → 确认 → 报告
                         agent 不参与任何逐题推理，只在"提交决策"这一处做判断

为什么这样最省 token：
    一次运行每个作业只输出 2~3 行（判定/预填率/提交结果），题目本身不进模型上下文。

用法：
    python homework.py --limit 2                      # 题库优先，未命中让插件答
    python homework.py --limit 2 --bank-only          # 只用题库，不叫插件
    python homework.py --limit 2 --plugin-text "一键生成答案" --min-fill 0.8 --submit
    python homework.py --limit 2 --profile "<Edge User Data>" --no-inject   # 用真实篡改猴

产物：output/homework_report.json、output/shots/hw_*.png
退出码：0 完成；1 缺登录态；2 运行错误；3 登录失效；4 有作业未提交（需复核）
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
from answer import JS_CHECK, JS_ESSAY, JS_FILL, JS_NODES, JS_PAGE_TEXT, JS_VERIFY, _to_letters
from config import ANSWER_MATCH_THRESHOLD, BROWSER_CHANNEL, OUTPUT_DIR, STORAGE_STATE
from scan import TODO_STATUSES, LoginExpiredError, collect_tasks

REPORT = OUTPUT_DIR / "homework_report.json"
SHOTS = OUTPUT_DIR / "shots"

PLUGIN_BUTTON_WORDS = ["一键生成答案", "生成答案", "AI 分析", "AI分析", "一键作答", "智能分析"]
SUBMIT_WORDS = ["提交作业", "提交", "交卷"]

# 作业页题目容器（旧版 .questionLi / 新版 .singleQuesId，与 answer.py 对齐）
JS_QUESTIONS = """(() => {
  const pick = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  const nodes = Array.from(document.querySelectorAll('div.questionLi, div.singleQuesId'));
  return nodes.map((n, i) => {
    const head = n.querySelector('.mark_name, .Zy_TItle, h3, .timu') || n;
    let stem = pick(head).replace(/^\\s*(第\\s*\\d+\\s*题|\\d+\\s*[.、)．])\\s*/, '');
    let typeHint = '';
    const tm = stem.match(/^[（(]\\s*([^)）]{1,10}?)\\s*[)）]/);
    if (tm) { typeHint = tm[1]; stem = stem.slice(tm[0].length).trim(); }
    const opts = [];
    n.querySelectorAll('div.answerBg, ul.Zy_ulTop > li, ul.mark_letter > li, li[role=option]').forEach(li => {
      const span = li.querySelector('span[data]');
      const inp = li.querySelector('input[type=radio], input[type=checkbox]');
      const txt = pick(li.querySelector('.answer_p') || li);
      if (!txt && !span) return;
      const letter = ((span && span.getAttribute('data')) || (txt.match(/^([A-Za-z])[、.．:：]\\s*/) || [])[1]
        || (inp && inp.value) || '').toUpperCase();
      opts.push({letter: letter, text: txt, value: inp ? inp.value : ''});
    });
    return {
      index: i + 1, stem, type_hint: typeHint, options: opts,
      radios: n.querySelectorAll('input[type=radio]').length,
      checks: n.querySelectorAll('input[type=checkbox]').length,
      texts: n.querySelectorAll('input[type=text], input:not([type])').length,
      textareas: n.querySelectorAll('textarea').length,
      editors: n.querySelectorAll('[contenteditable=true]').length
    };
  });
})()"""

# 页面上的已作答情况（插件预填后用它算填充率）
JS_FILL_RATE = """(() => {
  const qs = Array.from(document.querySelectorAll('div.questionLi, div.singleQuesId'));
  let filled = 0;
  qs.forEach(n => {
    const checked = n.querySelectorAll(
      'input[type=radio]:checked, input[type=checkbox]:checked, .answerBg[aria-checked=true], .check_answer').length;
    const blanks = Array.from(n.querySelectorAll('input[type=text], textarea'))
      .filter(t => (t.value || '').trim()).length;
    if (checked || blanks) filled++;
  });
  return {questions: qs.length, filled: filled,
          rate: qs.length ? filled / qs.length : 0};
})()"""


def open_work(page, url: str) -> str:
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    body = page.evaluate(JS_PAGE_TEXT) or ""
    if re.search(r"(已提交|已完成|待批阅)", body) and not re.search(r"(开始作答|继续作答)", body):
        return "submitted"
    for _ in range(2):
        if page.evaluate(JS_QUESTIONS):
            return "ready"
        clicked = page.evaluate("""() => {
          const w = ['开始作答', '继续作答', '开始答题'];
          const el = Array.from(document.querySelectorAll('a, button, div, span'))
            .filter(e => w.indexOf((e.innerText || '').trim()) >= 0 && e.offsetParent !== null)[0];
          if (!el) return false;
          el.click(); return true;
        }""")
        page.wait_for_timeout(2500)
        if page.evaluate(JS_QUESTIONS):
            return "ready"
        if not clicked:
            break
    return "unknown"


def bank_plan(questions: list[dict], bank: dict, threshold: float) -> tuple[list[dict], int]:
    """题库求解：返回 (命中决策, 未命中题数)。"""
    hits, miss = [], 0
    for q in questions:
        qtype = qbank.classify(q["stem"], q["options"], q)
        dec = qbank.solve({"stem": q["stem"], "type": qtype, "options": q["options"]},
                          bank=bank, policy="skip", allow_llm=False, threshold=threshold)
        if dec.get("answer"):
            hits.append({**q, "type": qtype, **dec, "source": dec.get("source", "bank")})
        else:
            miss += 1
    return hits, miss


def fill_by_bank(page, decisions: list[dict]) -> int:
    filled = 0
    for d in decisions:
        idx, qtype, answer = d["index"], d["type"], d["answer"]
        try:
            if qtype in (qbank.T_SINGLE, qbank.T_MULTI, qbank.T_JUDGE):
                letters = [L for L in _to_letters(d, answer) if L]
                if not letters:
                    continue
                res = page.evaluate(JS_CHECK.replace("__NODES__", JS_NODES), [idx, letters])
                filled += 1 if res.get("ok") else 0
            elif qtype == qbank.T_FILL:
                res = page.evaluate(JS_FILL.replace("__NODES__", JS_NODES),
                                    [idx, qbank.split_fill(answer)])
                filled += 1 if res.get("ok") else 0
            else:
                res = page.evaluate(JS_ESSAY.replace("__NODES__", JS_NODES), [idx, answer])
                filled += 1 if res.get("ok") else 0
        except Exception:  # noqa: BLE001
            continue
        page.wait_for_timeout(120)
    return filled


def click_plugin(page, extra_words: list[str]) -> str:
    """点插件面板里的"生成答案"按钮（面板在页面里，跨 frame 找）。"""
    words = PLUGIN_BUTTON_WORDS + list(extra_words or [])
    js = """((words) => {
      const el = Array.from(document.querySelectorAll('button, a, div, span'))
        .filter(e => e.offsetParent !== null
          && words.some(w => ((e.innerText || '').trim().indexOf(w) >= 0)))[0];
      if (!el) return '';
      try { el.click(); return (el.innerText || '').trim().slice(0, 20); } catch (e) { return ''; }
    })"""
    for fr in page.frames:
        try:
            got = fr.evaluate(js, words)
        except Exception:  # noqa: BLE001
            continue
        if got:
            return got
    return ""


def fill_rate(page) -> dict:
    for fr in page.frames:
        try:
            got = fr.evaluate(JS_FILL_RATE)
        except Exception:  # noqa: BLE001
            continue
        if got and got.get("questions"):
            return got
    return {}


def wait_plugin_fill(page, timeout_s: int, min_rate: float) -> tuple[float, str]:
    """等插件把题填完；返回 (填充率, 备注)。"""
    t0 = time.time()
    last = 0.0
    rate = 0.0
    while time.time() - t0 < timeout_s:
        info = fill_rate(page)
        rate = float(info.get("rate") or 0)
        if rate >= min_rate:
            return rate, "已达标"
        if time.time() - last >= 20:
            last = time.time()
            print(f"      ... 等待插件作答 {info.get('filled', 0)}/{info.get('questions', 0)}"
                  f"（{rate:.0%}）", flush=True)
        page.wait_for_timeout(4000)
    return rate, f"超时（{rate:.0%}）"


def submit(page) -> tuple[bool, str]:
    clicked = page.evaluate("""((words) => {
      const el = Array.from(document.querySelectorAll('a, button, div, span'))
        .filter(e => e.offsetParent !== null
          && words.indexOf(((e.innerText || '') + '').trim()) >= 0)[0];
      if (!el) return '';
      try { el.scrollIntoView({block: 'center'}); el.click(); return (el.innerText || '').trim(); }
      catch (e) { return ''; }
    })""", SUBMIT_WORDS)
    if not clicked:
        return False, "没找到提交按钮"
    page.wait_for_timeout(2500)
    for _ in range(2):
        page.evaluate("""(() => {
          const el = Array.from(document.querySelectorAll('a, button, div, span'))
            .filter(e => ['确定', '确认'].indexOf(((e.innerText || '') + '').trim()) >= 0
                         && e.offsetParent !== null)[0];
          if (el) { try { el.click(); } catch (e) {} }
        })()""")
        page.wait_for_timeout(2000)
    body = page.evaluate(JS_PAGE_TEXT) or ""
    ok = bool(re.search(r"(提交成功|已提交|待批阅|已完成)", body))
    return ok, f"按钮={clicked}"


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="作业托管：题库优先 + 插件兜底 + 自动提交")
    ap.add_argument("--limit", type=int, default=2, help="最多处理几份作业")
    ap.add_argument("--course", default="", help="课程名关键词")
    ap.add_argument("--url", default="", help="直接指定作业 URL")
    ap.add_argument("--bank-only", action="store_true", help="只用题库，不调用插件")
    ap.add_argument("--plugin-text", default="", help="插件按钮文本（额外关键词，逗号分隔）")
    ap.add_argument("--plugin-wait", type=int, default=180, help="等插件作答的秒数")
    ap.add_argument("--min-fill", type=float, default=0.8, help="填充率达到多少才提交")
    ap.add_argument("--submit", action="store_true", help="真正提交（默认只填不交）")
    ap.add_argument("--profile", default="", help="浏览器用户目录（含已装插件）")
    ap.add_argument("--no-inject", action="store_true", help="不注入自带脚本（用真实篡改猴时）")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    args = ap.parse_args()

    if not args.profile and not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}", file=sys.stderr)
        return 1
    bank = qbank.load_bank()
    print(f"[题库] {len(bank.get('items') or {})} 条；插件兜底={'关' if args.bank_only else '开'}")

    started = datetime.now()
    report = {"started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
              "bank_only": args.bank_only, "submit_enabled": args.submit, "works": []}

    with sync_playwright() as p:
        if args.profile:
            Path(args.profile).mkdir(parents=True, exist_ok=True)
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=args.profile, channel=BROWSER_CHANNEL,
                headless=not args.headed, viewport={"width": 1400, "height": 950})
        else:
            browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
            ctx = browser.new_context(storage_state=str(STORAGE_STATE),
                                      viewport={"width": 1400, "height": 950})
        page = ctx.new_page()
        try:
            if args.url:
                tasks = [{"id": "url", "title": args.url[-40:], "course": "指定 URL",
                          "status": "未交", "deadline": "", "url": args.url}]
            else:
                tasks = [t for t in collect_tasks(ctx)
                         if t.get("status") in TODO_STATUSES and t.get("url")]
                if args.course:
                    tasks = [t for t in tasks if args.course in (t.get("course") or "")]
            tasks = tasks[: args.limit]
            print(f"[任务] 待处理 {len(tasks)} 份")

            need_review = 0
            for t in tasks:
                print(f"\n[作业] {t.get('title', '')[:30]}")
                state = open_work(page, t["url"])
                if state == "submitted":
                    print("  [跳过] 已是提交态")
                    continue
                if state != "ready":
                    print("  [跳过] 未识别到题目（可能已截止/需任务点）")
                    report["works"].append({"title": t.get("title"), "result": "no-questions"})
                    continue

                questions = page.evaluate(JS_QUESTIONS)
                print(f"  [题目] {len(questions)} 道")

                hits, miss = bank_plan(questions, bank, ANSWER_MATCH_THRESHOLD)
                filled = fill_by_bank(page, hits) if hits else 0
                print(f"  [题库] 命中 {len(hits)}，已填 {filled}；未命中 {miss}")

                plugin_note = ""
                if miss and not args.bank_only:
                    extra = [w.strip() for w in (args.plugin_text or "").split(",") if w.strip()]
                    btn = click_plugin(page, extra)
                    if btn:
                        print(f"  [插件] 点击「{btn}」")
                        rate, plugin_note = wait_plugin_fill(page, args.plugin_wait, args.min_fill)
                        print(f"  [插件] 填充率 {rate:.0%}（{plugin_note}）")
                    else:
                        plugin_note = "未找到插件按钮（插件未装/面板未出现）"
                        print(f"  [插件] {plugin_note}")

                info = fill_rate(page)
                rate = float(info.get("rate") or 0)
                print(f"  [校验] 已答 {info.get('filled', 0)}/{info.get('questions', 0)}"
                      f"（{rate:.0%}）")

                shot = None
                try:
                    SHOTS.mkdir(parents=True, exist_ok=True)
                    shot = SHOTS / f"hw_{datetime.now():%H%M%S}.png"
                    page.screenshot(path=str(shot))
                except Exception:  # noqa: BLE001
                    shot = None

                result = "filled"
                if rate < args.min_fill:
                    need_review += 1
                    result = "incomplete"
                    print(f"  [不提交] 填充率不足 {args.min_fill:.0%}")
                elif not args.submit:
                    print("  [已完成] 未开 --submit，只填不交")
                else:
                    ok, note = submit(page)
                    print(f"  [提交] {'成功' if ok else '失败'}（{note}）")
                    result = "submitted" if ok else "submit-failed"
                    if not ok:
                        need_review += 1

                report["works"].append({"title": t.get("title"), "course": t.get("course"),
                                        "questions": len(questions), "bank_hits": len(hits),
                                        "filled_by_bank": filled, "missing": miss,
                                        "plugin": plugin_note, "fill_rate": round(rate, 3),
                                        "result": result,
                                        "shot": str(shot) if shot else ""})
        except LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            print("NEED_RELOGIN", file=sys.stderr)
            ctx.close()
            return 3
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] {exc}", file=sys.stderr)
            ctx.close()
            return 2
        ctx.close()

    report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[完成] {len(report['works'])} 份作业；需复核 {need_review} -> {REPORT}")
    return 4 if need_review else 0


if __name__ == "__main__":
    raise SystemExit(main())
