"""章节测验专用入口：定位测验页 -> 解密题面 -> 题库/LLM 作答 -> 打印每题结果（可选提交）。

answer.py 的 select_tasks 只从"未交作业"里选，章节测验不在其中，所以单独给一个入口。

用法：
    python quiz_run.py                         # 最近一门课的第一节测验，只填不交
    python quiz_run.py --course 形势与政策      # 指定课程
    python quiz_run.py --chapter 2             # 第 2 节
    python quiz_run.py --submit                # 填够就提交
    python quiz_run.py --url "https://.../doHomeWorkNew?..."   # 直接指定测验页
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import answer as A
import qbank
from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STORAGE_STATE
from scan import extract_active_courses, get_course_menu_url

JS_FIND_QUIZ = """(() => {
  // 章节测验 tab：changeDisplayContent 的第 2 个（视频/文档/测验…）
  const uniq = []; const seen = new Set();
  document.querySelectorAll('[onclick*="changeDisplayContent"]').forEach(e => {
    const oc = e.getAttribute('onclick') || '';
    if (!(e.innerText || '').trim() || seen.has(oc)) return;
    seen.add(oc); uniq.push(e);
  });
  return uniq.map(e => (e.innerText || '').trim());
})()"""


def find_quiz_url(pg, course_key: str, chapter_index: int) -> str:
    pg.goto(HOME_URL, wait_until="domcontentloaded", timeout=40000)
    pg.wait_for_timeout(1000)
    pg.goto(get_course_menu_url(pg), wait_until="domcontentloaded", timeout=40000)
    pg.wait_for_timeout(2500)
    courses = extract_active_courses(pg)
    if not courses:
        raise SystemExit("[失败] 没有读取到课程列表")
    course = next((c for c in courses if course_key and course_key in c["name"]), courses[0])
    print(f"[课程] {course['name']}")
    pg.goto(course["url"], wait_until="domcontentloaded", timeout=45000)
    pg.wait_for_timeout(2000)
    pg.evaluate("""() => {
      document.querySelectorAll('.maskDiv,.coursenoticepop,.AlertCon02').forEach(e => e.style.display='none');
      const s = Array.from(document.querySelectorAll('span.nav_content')).find(x => (x.innerText||'').trim()==='章节');
      if (s) s.click();
    }""")
    fr = None
    for _ in range(10):
        fr = next((f for f in pg.frames if "studentcourse" in f.url), None)
        if fr:
            break
        pg.wait_for_timeout(1000)
    if fr is None:
        raise SystemExit("[失败] 没找到章节树 iframe")
    fr.wait_for_timeout(800)
    items = fr.locator('div.chapter_item[id^="cur"]')
    n = items.count()
    idx = min(max(0, chapter_index - 1), max(0, n - 1))
    print(f"[章节] 共 {n} 节，选取第 {idx + 1} 节")
    items.nth(idx).click(timeout=8000, force=True)
    pg.wait_for_timeout(5000)

    tabs = pg.evaluate(JS_FIND_QUIZ)
    print(f"[标签] {tabs}")
    # 点"测验"标签
    pg.evaluate("""(() => {
      const uniq = []; const seen = new Set();
      document.querySelectorAll('[onclick*="changeDisplayContent"]').forEach(e => {
        const oc = e.getAttribute('onclick') || '';
        if (!(e.innerText || '').trim() || seen.has(oc)) return;
        seen.add(oc); uniq.push(e);
      });
      const t = uniq.find(e => /测|作业/.test((e.innerText || '')));
      if (t) t.click();
    })()""")
    pg.wait_for_timeout(6000)

    # 找带测验内容的 frame，取其 URL
    for f in pg.frames:
        try:
            n2 = f.evaluate("() => document.querySelectorAll('.font-cxsecret, div.TiMu, div.questionLi').length")
        except Exception:  # noqa: BLE001
            continue
        if n2 and "work" in (f.url or ""):
            return f.url
    # 退一步：从 frame 文本里找出 doHomeWork 链接
    for f in pg.frames:
        try:
            href = f.evaluate("""(() => {
              const a = Array.from(document.querySelectorAll('a[href*=doHomeWork], a[href*="work/"]'))
                .find(x => /测/.test(x.innerText || ''));
              return a ? (a.href || a.getAttribute('href')) : '';
            })()""")
        except Exception:  # noqa: BLE001
            continue
        if href:
            return href if href.startswith("http") else "https://mooc1.chaoxing.com" + href
    raise SystemExit("[失败] 没定位到测验页（可能该节没有测验，或章节任务点未达标）")


def main() -> int:
    ap = argparse.ArgumentParser(description="章节测验：解密 + 作答（可提交）")
    ap.add_argument("--course", default="", help="课程名关键词（空=第一门）")
    ap.add_argument("--chapter", type=int, default=1, help="第几节（从 1 开始）")
    ap.add_argument("--url", default="", help="直接指定测验页 URL")
    ap.add_argument("--submit", action="store_true", help="填够就提交（默认只填不交）")
    ap.add_argument("--policy", default="llm", choices=["skip", "rule", "llm"])
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--max-questions", type=int, default=0)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    if not STORAGE_STATE.exists():
        print(f"[错误] 缺登录态：{STORAGE_STATE}（先跑 login_once.py）", file=sys.stderr)
        return 1
    if not qbank.llm_available() and not args.no_llm:
        print("[提示] 未配置 LLM，只能靠题库；若无命中会留空不提交", flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
        context = browser.new_context(storage_state=str(STORAGE_STATE),
                                      viewport={"width": 1400, "height": 950})
        pg = context.new_page()
        if args.url:
            url = args.url
        else:
            url = find_quiz_url(pg, args.course, args.chapter)
        print(f"[测验页] {url[:130]}")

        # 复用 answer.py 的作答流程
        a_args = A.build_parser(["--policy", args.policy]
                                + (["--submit"] if args.submit else [])
                                + (["--no-llm"] if args.no_llm else [])
                                + (["--headed"] if args.headed else [])
                                + (["--max-questions", str(args.max_questions)] if args.max_questions else []))
        args.learn = False
        args.dry_run = False
        task = {"title": f"{args.course or '课程'} 第{args.chapter}节测验", "url": url,
                "course": args.course, "deadline": ""}
        bank = qbank.load_bank()
        stats = {"filled": 0, "works": 0, "submitted": 0}
        try:
            res = A.process_work(context, task, a_args, bank, stats)
        except A.LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            browser.close()
            return 3

        print("\n=== 结果 ===")
        print(f"状态：{res.get('status')}  填充：{res.get('filled')}/{res.get('total')}  "
              f"需复核：{res.get('needs_review')}")
        for it in (res.get("items") or [])[:20]:
            print(f"  Q{it.get('index')} [{it.get('type')}] {it.get('answer') or '(空)'}"
                  f"  来源={it.get('source')}  置信={it.get('confidence')}")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUTPUT_DIR / "quiz_report.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[报告] {OUTPUT_DIR / 'quiz_report.json'}")
        if not args.submit:
            print("[提示] 本次只填不交；确认答案无误后加 --submit 再跑一次")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
