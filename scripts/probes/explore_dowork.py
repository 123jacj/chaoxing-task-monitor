"""探测作业作答页（dowork）结构，把题目 DOM / 控件清单落盘，供改版后重定选择器。

用法：
    python probes/explore_dowork.py                    # 自动取第一份未交作业
    python probes/explore_dowork.py --url "<作业URL>"   # 指定作业
    python probes/explore_dowork.py --headed           # 显示浏览器（观察防切屏提示）

产物：
    output/xhr_dowork/dom_<时间>.json   每题的题干/选项/控件统计（与 answer.py 同一套选择器）
    output/xhr_dowork/page_<时间>.html  作答页完整 HTML（供离线比对）
    output/xhr_dowork/summary_<时间>.txt 人类可读摘要

若 JSON 里 questions 为空但 HTML 里明显有题目，说明选择器失效：
改 answer.py 的 JS_NODES / JS_EXTRACT，再重跑本探测确认。
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

# 允许从 scripts/ 目录直接运行
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright  # noqa: E402

from answer import JS_EXTRACT, JS_NODES, JS_PAGE_TEXT  # noqa: E402
from config import BROWSER_CHANNEL, OUTPUT_DIR, STORAGE_STATE  # noqa: E402
from scan import TODO_STATUSES, collect_tasks  # noqa: E402

OUT_DIR = OUTPUT_DIR / "xhr_dowork"

JS_BUTTONS = """(() => Array.from(document.querySelectorAll('a, button'))
  .map(e => ((e.innerText || e.value || '') + '').trim())
  .filter(t => t && t.length <= 12))()"""

JS_QUESTION_HTML = """((i) => {
  const nodes = __NODES__;
  const n = nodes[i];
  return n ? n.outerHTML.slice(0, 2500) : '';
})"""


def pick_url(page) -> str:
    tasks = collect_tasks(page.context)
    todo = [t for t in tasks if t.get("status") in TODO_STATUSES and t.get("url")]
    if not todo:
        return ""
    print(f"[任务] {len(todo)} 份未交，取第一份：{todo[0]['title'][:30]}")
    return todo[0]["url"]


def main() -> int:
    ap = argparse.ArgumentParser(description="探测学习通作答页结构")
    ap.add_argument("--url", help="作业详情 URL")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--index", type=int, default=0, help="只导出第 N 题（1 起）的 HTML")
    args = ap.parse_args()

    if not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}，先运行 login_once.py", file=sys.stderr)
        return 1

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
        page = browser.new_page(viewport={"width": 1400, "height": 950})
        try:
            url = args.url
            if not url:
                url = pick_url(page)
                if not url:
                    print("[结果] 没有未交作业可探测")
                    browser.close()
                    return 0
            print(f"[打开] {url[:110]}")
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            print(f"[落地] {page.url[:110]}")

            questions = page.evaluate(JS_EXTRACT.replace("__NODES__", JS_NODES))
            body = page.evaluate(JS_PAGE_TEXT) or ""
            buttons = page.evaluate(JS_BUTTONS)
            html = page.content()

            (OUT_DIR / f"page_{stamp}.html").write_text(html, encoding="utf-8")
            data = {
                "url": page.url,
                "captured_at": stamp,
                "question_count": len(questions),
                "buttons": sorted(set(buttons)),
                "body_head": body[:1500],
                "questions": questions,
            }
            if args.index > 0:
                sample = page.evaluate(JS_QUESTION_HTML.replace("__NODES__", JS_NODES), [args.index - 1])
                data["sample_html"] = sample

            (OUT_DIR / f"dom_{stamp}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

            lines = [f"URL: {page.url}", f"题目数: {len(questions)}",
                     f"按钮: {', '.join(sorted(set(buttons)))}", ""]
            for q in questions:
                lines.append(f"[{q['index']}] type_hint={q.get('type_hint') or '-'} "
                             f"radios={q['radios']} checks={q['checks']} "
                             f"texts={q['texts']} areas={q['textareas']} editors={q['editors']}")
                lines.append(f"    题干: {q['stem'][:120]}")
                for o in q["options"][:6]:
                    lines.append(f"    {o['letter']} | {o['text'][:80]}")
                lines.append("")
            (OUT_DIR / f"summary_{stamp}.txt").write_text("\n".join(lines), encoding="utf-8")

            print(f"[完成] 题目 {len(questions)} 道 -> {OUT_DIR}")
            if not questions:
                print("[提示] 没抓到题目：可能是已提交态、页面在 iframe 内、或选择器已失效。看 page_*.html")
            browser.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] {exc}", file=sys.stderr)
            browser.close()
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
