"""题库构建（破解）：从已批阅作业抓标准答案，或用 LLM 生成，批量灌进 state/question_bank.json。

三条来源，可叠加：

1. `--graded`（默认）：遍历"已完成/已互评"作业的查看页，抓「正确答案 / 参考答案 / 标准答案」
   区块入库（source=graded, confidence=0.99，可覆盖旧的低置信度答案）。
2. `--llm-fill`：抓不到标准答案的题目交给 LLM 生成（source=llm, confidence=0.75），
   用于批量补库；没配 ANSWER_LLM_* 时自动跳过。
3. `--url`：单份作业定向抓取，跳过扫描与清单。

用法：
    python bank_build.py                       # 抓最多 10 份已批阅作业的标准答案
    python bank_build.py --limit 30 --course "课程名关键词"
    python bank_build.py --url "<已完成作业查看页URL>" --llm-fill
    python bank_build.py --include-pending      # 连"待批阅"也抓（只有我的答案，一般别开）

产物：
    output/bank_build.json        逐题结果（题干/类型/标准答案/来源/是否入库）
    state/question_bank.json      累加写入
    output/xhr_bankbuild/page_*.html  抓不到答案的页面 HTML（供改版适配）

退出码：0 完成；1 无登录态；2 抓取错误；3 登录失效；5 全部页面都解析不出题目。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

import qbank
from answer import JS_CLICK_TEXT, JS_NODES, _extract, _log, _work_id
from config import (
    BROWSER_CHANNEL,
    LATEST_REPORT,
    OUTPUT_DIR,
    STALE_STATE_DAYS,
    STORAGE_STATE,
)
from scan import DONE_STATUSES, LoginExpiredError, collect_tasks

# 已完成且能看到标准答案的状态
GRADED_STATUSES = {"已完成", "已互评", "已批阅"}
# 尚未批阅：只有"我的答案"，默认不抓
PENDING_STATUSES = DONE_STATUSES - GRADED_STATUSES

OUT_DIR = OUTPUT_DIR / "xhr_bankbuild"
BUILD_REPORT = OUTPUT_DIR / "bank_build.json"

# 逐题导出：题干/选项 + 所有可能承载答案的文本块 + 整题文本
JS_GRADED = """(() => {
  const nodes = __NODES__;
  const pick = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  return nodes.map((n, i) => {
    const head = n.querySelector('.mark_name, .Zy_TItle, .timu, h3, .stem, .question-title') || n;
    let stem = pick(head).replace(/^\\s*(第\\s*\\d+\\s*题|\\d+\\s*[.、)．])\\s*/, '');
    let typeHint = '';
    const tm = stem.match(/^[（(]\\s*([^)）]{1,10}?)\\s*[)）]/);
    if (tm) { typeHint = tm[1]; stem = stem.slice(tm[0].length).trim(); }
    const opts = []; const seen = new Set();
    n.querySelectorAll('ul.Zy_ulTop > li, .Zy_ulTop li, .optionList li, li.option, .option-item, '
      + '.stem_answer .fl, .stem_answer li, .answerList li, .Py_ulTop li, .Zy_ulTop .fl')
      .forEach(li => {
        const t = pick(li);
        if (!t) return;
        const letter = ((t.match(/^([A-Za-z])[、.．:：]\\s*/) || [])[1] || '').toUpperCase();
        const k = letter + '|' + t;
        if (seen.has(k)) return;
        seen.add(k);
        opts.push({letter: letter, text: t});
      });
    const blocks = [];
    n.querySelectorAll('.mark_answer, .mark_answerStu, .answerStu, .rightAnswer, .myAnswer, '
      + '.answerCon, .colorGreen, .colorDeep, .answer_p, .Py_answer, .Py_answerCon, .stuAnswer, '
      + '.TiMu_answer, .analysis, .answerDetail, .rightAnswerContent, .stuAnswerContent').forEach(e => {
      const t = pick(e);
      if (t && t.length < 400) blocks.push(t);
    });
    // 已批阅页的结构化答案（最干净：纯字母）
    const rightEl = n.querySelector('.rightAnswerContent');
    const mineEl = n.querySelector('.stuAnswerContent');
    const scoreEl = n.querySelector('.mark_score, .totalScore');
    return {
      index: i + 1, stem: stem, type_hint: typeHint, options: opts,
      right: rightEl ? pick(rightEl) : '',
      mine: mineEl ? pick(mineEl) : '',
      score: scoreEl ? pick(scoreEl) : '',
      text: pick(n).slice(0, 2400), blocks: blocks,
      radios: n.querySelectorAll('input[type=radio]').length,
      checks: n.querySelectorAll('input[type=checkbox]').length,
      texts: n.querySelectorAll('input[type=text], input:not([type])').length,
      textareas: n.querySelectorAll('textarea').length,
      editors: n.querySelectorAll('[contenteditable=true]').length
    };
  });
})()"""

# 答案区块线索：先找"正确答案/参考答案/标准答案"，再退到裸"答案"（排除"我的答案"）
ANS_STRONG = [
    re.compile(r"(?:正确答案|参考答案|标准答案)\s*[:：]?\s*([^\n]{1,120})"),
    re.compile(r"【\s*(?:正确答案|参考答案|标准答案)\s*】\s*([^\n]{1,120})"),
]
ANS_WEAK = [
    re.compile(r"(?<!我的)(?<!学生)(?<!本次)答案\s*[:：]\s*([^\n]{1,120})"),
]
# 需要截断的尾部噪声
TAIL_RE = re.compile(r"(我的答案|答案解析|解析|得分|本题得分|批阅|教师评语|查看解析).*$")


def clean_answer(raw: str) -> str:
    text = TAIL_RE.sub("", (raw or "").strip())
    text = text.strip(" ：:;；,，")
    text = re.sub(r"^[A-Za-z]\s*[、.．:：]\s*", "", text)  # 去掉 "A、" 前缀但保留字母本身
    return text.strip()


def find_answer(q: dict) -> str:
    """从文本块里抽标准答案：结构化字段 > 强线索（正确答案/参考答案）> 弱线索（答案：）。"""
    # 0) 已批阅页的结构化答案字段（rightAnswerContent），最干净
    right = (q.get("right") or "").strip()
    if right:
        cleaned = clean_answer(re.sub(r"^[^:：]{0,8}[:：]", "", right))
        if cleaned:
            return cleaned

    blocks = [b for b in (q.get("blocks") or []) if b]
    for patterns in (ANS_STRONG, ANS_WEAK):
        for src in blocks + [q.get("text") or ""]:
            # 弱线索下跳过"我的答案"块，避免把学生答案当标准答案
            if patterns is ANS_WEAK and "我的答案" in src:
                continue
            for pat in patterns:
                m = pat.search(src)
                if not m:
                    continue
                ans = clean_answer(m.group(1))
                if ans:
                    return ans
    return ""


# 选项文本线索：已批阅页常把选项压成一段 "A. 甲 B. 乙 C. 丙"
OPT_MARK_RE = re.compile(r"(?<![A-Za-z0-9])([A-H])\s*[.、．:：]\s*")


def parse_options_text(text: str) -> list[dict]:
    """从一段合并文本里切出选项（至少 2 个才算成功）。"""
    if not text:
        return []
    marks = list(OPT_MARK_RE.finditer(text))
    if len(marks) < 2:
        return []
    opts = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        content = text[m.end():end].strip(" 　;；,，")
        if not content or len(content) > 120:
            continue
        letter = m.group(1).upper()
        opts.append({"letter": letter, "text": f"{letter}. {content}"})
    return opts if len(opts) >= 2 else []


def question_options(q: dict) -> list[dict]:
    """选项来源：DOM 抽取优先，为空时从答案/题干文本里切。"""
    opts = [o for o in (q.get("options") or []) if o.get("letter")]
    if len(opts) >= 2:
        return opts
    for src in (q.get("blocks") or []) + [q.get("text") or ""]:
        parsed = parse_options_text(src)
        if parsed:
            return parsed
    return opts


def clean_fill(raw: str) -> str:
    """填空：①/② 或 (1)/(2) 编号改成 ||| 分隔，丢空段。"""
    text = re.sub(r"[①②③④⑤⑥⑦⑧⑨⑩]", _SEP, raw)
    text = re.sub(r"\(\s*\d+\s*\)|（\s*\d+\s*）", _SEP, text)
    parts = [p.strip(" 　") for p in re.split(r"\|\|\||[；;]", text)]
    parts = [p for p in parts if p and p not in ("未填", "空白", "略")]
    return _SEP.join(parts)


_SEP = "|||"


def resolve_choice(q: dict, raw: str, qtype: str, opts: list[dict]) -> str:
    """选择题：把标准答案还原成选项字母。纯字母直接用，文本型答案按选项反查，反查失败返回空。"""
    known = {str(o.get("letter") or "").upper() for o in opts if o.get("letter")}
    raw_clean = qbank.to_halfwidth(raw).strip()

    # 选项都解析不出来 -> 无法校验答案，直接丢弃（宁缺勿脏）
    if len(known) < 2:
        return ""

    # 1) 纯字母（A / ABD / A,C）
    letters = qbank.normalize_answer(qtype, raw_clean)
    if letters and set(letters) <= known:
        return letters

    # 2) 文本型：拿答案文本去反查选项文本
    ans_norm = qbank.normalize_stem(raw_clean)
    if not ans_norm:
        return ""
    scored = []
    for o in opts:
        letter = str(o.get("letter") or "").upper()
        text_norm = qbank.normalize_stem(o.get("text") or "")
        if not text_norm:
            continue
        if text_norm == ans_norm or ans_norm in text_norm or text_norm in ans_norm:
            scored.append((len(text_norm), letter))
    if not scored:
        return ""
    if qtype == qbank.T_SINGLE:
        return sorted(scored)[0][1]
    return "".join(sorted({letter for _, letter in scored}))


def graded_answer(q: dict) -> str:
    """把抽到的原始答案按题型规范成可入库形式。"""
    opts = question_options(q)
    qtype = qbank.classify(q.get("stem", ""), opts, q)
    raw = find_answer(q)
    if not raw:
        return ""
    if qtype in (qbank.T_SINGLE, qbank.T_MULTI):
        return resolve_choice(q, raw, qtype, opts)
    if qtype == qbank.T_JUDGE:
        return qbank.normalize_answer(qtype, raw)  # 判断题只认 对/错，其他写法丢弃
    if qtype == qbank.T_ESSAY:
        return raw if len(raw) <= 400 else raw[:400]
    return clean_fill(raw)


def resolve_answer(q: dict, use_llm: bool) -> tuple[str, str, float]:
    """返回 (answer, source, confidence)。抓不到标准答案时按需走 LLM。"""
    ans = graded_answer(q)
    if ans:
        return ans, "graded", 0.99
    if use_llm and qbank.llm_available():
        qtype = qbank.classify(q.get("stem", ""), question_options(q), q)
        res = qbank.llm_solve({"stem": q.get("stem", ""), "type": qtype,
                               "options": question_options(q)})
        if res.get("answer"):
            return res["answer"], "llm", min(0.75, float(res.get("confidence") or 0.7))
    return "", "none", 0.0


def load_done_tasks(include_pending: bool) -> list[dict]:
    statuses = set(GRADED_STATUSES) | (PENDING_STATUSES if include_pending else set())
    if LATEST_REPORT.exists():
        try:
            report = json.loads(LATEST_REPORT.read_text(encoding="utf-8"))
            tasks = [t for t in report.get("tasks", []) if t.get("status") in statuses and t.get("url")]
            if tasks:
                return tasks
        except Exception as exc:  # noqa: BLE001
            _log(f"[清单] 读 latest_report.json 失败：{str(exc)[:80]}")
    return []


def open_graded_page(page, task: dict) -> list[dict]:
    page.goto(task["url"], wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2200)
    if _extract(page):
        return page.evaluate(JS_GRADED.replace("__NODES__", JS_NODES))
    for _ in range(3):
        clicked = page.evaluate(JS_CLICK_TEXT, ["查看作答", "查看详情", "查看", "已完成", "查看作业", "继续"])
        page.wait_for_timeout(2200)
        if _extract(page):
            return page.evaluate(JS_GRADED.replace("__NODES__", JS_NODES))
        if not clicked:
            break
    for frame in page.frames:
        try:
            got = frame.evaluate(JS_GRADED.replace("__NODES__", JS_NODES))
            if got:
                return got
        except Exception:  # noqa: BLE001
            continue
    return []


def process_task(context, task: dict, args, bank: dict, out: list[dict]) -> dict:
    wid = _work_id(task)
    stat = {"work_id": wid, "title": task.get("title", ""), "status": task.get("status", ""),
            "course": task.get("course", ""), "questions": 0, "with_answer": 0, "saved": 0,
            "llm": 0, "no_answer": 0, "unparsed": False}
    page = context.new_page()
    try:
        _log(f"  [查看] {task.get('title', '')[:28]} ({wid}) 状态={task.get('status')}")
        questions = open_graded_page(page, task)
        if not questions:
            stat["unparsed"] = True
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            (OUT_DIR / f"page_{wid}_{datetime.now():%H%M%S}.html").write_text(
                page.content(), encoding="utf-8")
            _log("    [结构] 未解析到题目，HTML 已落盘 output/xhr_bankbuild/")
            return stat
        stat["questions"] = len(questions)
        for q in questions:
            answer, source, conf = resolve_answer(q, args.llm_fill)
            opts = question_options(q)
            qtype = qbank.classify(q.get("stem", ""), opts, q)
            rec = {"index": q["index"], "stem": q["stem"][:200], "type": qtype,
                   "answer": answer, "source": source, "confidence": conf,
                   "options": [o.get("text", "")[:60] for o in opts][:6],
                   "blocks": q.get("blocks", [])[:3]}
            if answer:
                stat["with_answer"] += 1
                if source == "llm":
                    stat["llm"] += 1
                qbank.record({"stem": q["stem"], "type": qtype, "options": opts},
                             answer, source=source, confidence=conf, bank=bank,
                             path=Path(str(qbank.QUESTION_BANK)))
                stat["saved"] += 1
                rec["saved"] = True
            else:
                stat["no_answer"] += 1
                rec["saved"] = False
            out.append(rec)
        _log(f"    题目 {stat['questions']}，入库 {stat['saved']}（LLM {stat['llm']}），"
             f"无答案 {stat['no_answer']}")
        return stat
    finally:
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass


GRADED_FIXTURE = Path(__file__).resolve().parent / "tests" / "graded_fixture.html"


def self_test() -> int:
    """离线自测：已批阅页夹具 -> 抽标准答案 -> 规范化 -> 入库 -> 能被 qbank 查回。"""
    import tempfile

    if not GRADED_FIXTURE.exists():
        print(f"[自测] 缺少夹具：{GRADED_FIXTURE}", file=sys.stderr)
        return 1

    fails: list[str] = []

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: got={got!r} want={want!r}")

    with tempfile.TemporaryDirectory() as tmp:
        bank_path = Path(tmp) / "bank.json"
        bank = {"version": 1, "items": {}}
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
            page = browser.new_page()
            page.goto(GRADED_FIXTURE.as_uri(), wait_until="domcontentloaded")
            questions = page.evaluate(JS_GRADED.replace("__NODES__", JS_NODES))
            browser.close()

        check("题目数量", len(questions), 5)
        if len(questions) == 5:
            answers = [graded_answer(q) for q in questions]
            check("答案抽取", answers,
                  ["B", "AC", "错", "7|||4",
                   "TCP 面向连接、可靠、有序，开销大；UDP 无连接、不可靠、开销小，适合实时业务。"])
            for q, ans in zip(questions, answers):
                qtype = qbank.classify(q["stem"], q["options"], q)
                qbank.record({"stem": q["stem"], "type": qtype, "options": q["options"]},
                             ans, source="graded", confidence=0.99,
                             bank=bank, path=bank_path)
            check("入库条数", len(bank["items"]), 5)
            hit = qbank.lookup({"stem": "TCP 三次握手中，服务器回应的第二个报文是？",
                                "type": qbank.T_SINGLE, "options": questions[0]["options"]}, bank)
            check("回查命中", (hit or {}).get("answer"), "B")
            check("来源标记", (hit or {}).get("source"), "graded")

    if fails:
        print("[自测] 失败项：")
        for f in fails:
            print("  -", f)
        return 1
    print("[自测] 通过：5 题标准答案抽取/规范化/入库/回查 均符合预期（不被“我的答案”带偏）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="题库构建：抓已批阅标准答案 + LLM 补库")
    ap.add_argument("--url", help="直接指定作业查看页 URL")
    ap.add_argument("--limit", type=int, default=10, help="最多处理几份作业（默认 10）")
    ap.add_argument("--course", help="课程名关键词过滤")
    ap.add_argument("--include-pending", action="store_true", help="连未批阅的也抓（只有我的答案，慎用）")
    ap.add_argument("--llm-fill", action="store_true", help="抓不到标准答案时用 LLM 生成")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--self-test", action="store_true", help="离线夹具自测")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    if not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}", file=sys.stderr)
        return 1
    age = (datetime.now() - datetime.fromtimestamp(STORAGE_STATE.stat().st_mtime)).days
    if age > STALE_STATE_DAYS:
        print(f"[警告] 登录态已 {age} 天，可能过期", file=sys.stderr)

    if args.url:
        tasks = [{"id": "url", "title": args.url[-40:], "course": "指定 URL",
                  "status": "已完成", "url": args.url}]
    else:
        tasks = load_done_tasks(args.include_pending)
        if not tasks:
            _log("[清单] latest_report.json 里没有已完成作业，改为实时扫描…")
    if args.course and args.url is None:
        tasks = [t for t in tasks if args.course in (t.get("course") or "")]
    tasks = tasks[: args.limit]
    _log(f"[清单] 待抓取 {len(tasks)} 份；LLM {'可用' if qbank.llm_available() else '未配置'}")

    bank = qbank.load_bank()
    before = len(bank.get("items") or {})
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    works: list[dict] = []
    details: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
        try:
            context = browser.new_context(storage_state=str(STORAGE_STATE),
                                          viewport={"width": 1400, "height": 950})
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] 登录态无法读取：{str(exc)[:120]}；请重跑 login_once.py", file=sys.stderr)
            browser.close()
            return 1
        try:
            if not tasks:
                tasks = [t for t in collect_tasks(context)
                         if t.get("status") in (set(GRADED_STATUSES) | (PENDING_STATUSES if args.include_pending else set()))
                         and t.get("url")][: args.limit]
            for task in tasks:
                works.append(process_task(context, task, args, bank, details))
        except LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            print("NEED_RELOGIN", file=sys.stderr)
            browser.close()
            return 3
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] {exc}", file=sys.stderr)
            browser.close()
            return 2
        browser.close()

    after = len(qbank.load_bank().get("items") or {})
    summary = {
        "started_at": started,
        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "works": works,
        "bank_before": before,
        "bank_after": after,
        "new_items": max(0, after - before),
        "graded_total": sum(w["saved"] for w in works),
        "unparsed": sum(1 for w in works if w.get("unparsed")),
        "details": details,
    }
    BUILD_REPORT.parent.mkdir(parents=True, exist_ok=True)
    BUILD_REPORT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    _log(f"[完成] 处理 {len(works)} 份，入库 {summary['graded_total']} 题，"
         f"题库 {before} -> {after} 条；明细 {BUILD_REPORT}")
    if works and all(w.get("unparsed") for w in works):
        _log("[注意] 全部页面都解析不出题目：先跑 probes/explore_dowork.py 对照结构")
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
