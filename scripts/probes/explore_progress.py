"""探测"课程章节 / 任务点"结构，为注入式刷课脚本（userscript）取真实选择器。

用法：
    python probes/explore_progress.py --course "课程名关键词"
    python probes/explore_progress.py --course 数据库 --open 1     # 打开第 1 个任务点看播放页
    python probes/explore_progress.py --url "<课程页URL>" --headed

产物（output/xhr_progress/）：
    chapters_<时间>.json     章节树结构（class/data 属性、每章任务点数）
    player_<时间>.json       任务点播放页结构（video/iframe/任务点类型）
    net_<时间>.txt           抓到的接口清单（multimedia/log、knowledge/cards 等）
    page_<时间>.html         播放页 HTML

为什么要它：油猴脚本里的选择器必须对着真实 DOM 写，猜 class 必错。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright  # noqa: E402

from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STORAGE_STATE  # noqa: E402
from scan import extract_active_courses, get_course_menu_url  # noqa: E402

OUT_DIR = OUTPUT_DIR / "xhr_progress"

# 章节树在 iframe#frame_content-zj（studentcourse）内：把条目、点击入口、任务点标记都导出来
JS_FRAME_CHAPTERS = """() => {
  const pick = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  const sig = el => ({
    tag: el.tagName.toLowerCase(),
    cls: (el.className || '').toString().slice(0, 70),
    id: (el.id || '').slice(0, 40),
    onclick: (el.getAttribute('onclick') || '').slice(0, 90),
    attrs: ['chapterid','knowledgeid','objectid','courseid','clazzid','data']
      .map(a => el.getAttribute(a) ? a + '=' + String(el.getAttribute(a)).slice(0, 20) : '')
      .filter(Boolean).join(' '),
    text: pick(el).slice(0, 50)
  });
  const sels = {
    chapter_item: 'div.chapter_item',
    li: 'li',
    section: 'div.section',
    ajax: '[onclick*="getTeacherAjax"]',
    job: '[onclick*="job"]',
    knowledge: '[onclick*="knowledge"]',
    points: 'div.catalog_points, .icon_kuang, .orange, .task-point'
  };
  const counts = {};
  for (const [k, s] of Object.entries(sels)) counts[k] = document.querySelectorAll(s).length;
  const samples = Array.from(document.querySelectorAll(
    'div.chapter_item, li, div.section, [onclick*="getTeacherAjax"]')).slice(0, 14).map(sig);
  return {url: location.href, counts: counts, samples: samples,
          body: pick(document.body).slice(0, 800)};
}"""

# 播放页：视频/文档/测验任务点特征
JS_PLAYER = """() => {
  const pick = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  const v = document.querySelector('video');
  return {
    url: location.href,
    hasVideo: !!v,
    video: v ? {
      duration: v.duration, currentTime: v.currentTime, paused: v.paused,
      playbackRate: v.playbackRate, src: (v.currentSrc || v.src || '').slice(0, 140),
      classes: (v.className || '').toString().slice(0, 80)
    } : null,
    counts: {
      video: document.querySelectorAll('video').length,
      iframe: document.querySelectorAll('iframe').length,
      audio: document.querySelectorAll('audio').length,
      ti: document.querySelectorAll('#ti, .TiMu, .popup-question, .ans-videoquiz, .videoquiz').length
    },
    iframes: Array.from(document.querySelectorAll('iframe')).map(f => ({
      id: f.id || '', cls: (f.className || '').toString().slice(0, 60), src: (f.src || '').slice(0, 160)
    })).slice(0, 8),
    text: pick(document.body).slice(0, 500)
  };
}"""


def capture_net(response, sink: list) -> None:
    url = response.url
    if not re.search(r"multimedia/log|knowledge/cards|studentcourse|work/list|insertlog|playTime|progress", url, re.I):
        return
    entry = {"url": url[:300], "status": response.status, "method": response.request.method}
    try:
        body = response.text()
        entry["body_head"] = body[:300]
    except Exception:  # noqa: BLE001
        pass
    sink.append(entry)


def goto_course(pg, keyword: str, url: str | None) -> str | None:
    if url:
        return url
    pg.goto(HOME_URL, wait_until="domcontentloaded", timeout=40000)
    pg.wait_for_timeout(1500)
    menu = get_course_menu_url(pg)
    if not menu:
        print("[失败] 没拿到课程菜单入口，登录态可能失效")
        return None
    pg.goto(menu, wait_until="domcontentloaded", timeout=40000)
    pg.wait_for_timeout(3000)
    courses = extract_active_courses(pg)
    hit = [c for c in courses if keyword in c["name"]] if keyword else courses
    if not hit:
        print(f"[失败] 没匹配到课程：{keyword}；现有：{[c['name'][:12] for c in courses]}")
        return None
    print(f"[课程] {hit[0]['name']}")
    return hit[0]["url"]


def main() -> int:
    ap = argparse.ArgumentParser(description="探测课程章节与任务点结构")
    ap.add_argument("--course", default="", help="课程名关键词")
    ap.add_argument("--url", default="", help="直接给课程页 URL")
    ap.add_argument("--open", type=int, default=0, help="打开第 N 个任务点看播放页（1 起）")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    if not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}", file=sys.stderr)
        return 1
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    net: list = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
        ctx = browser.new_context(storage_state=str(STORAGE_STATE),
                                  viewport={"width": 1400, "height": 950})
        pg = ctx.new_page()
        pg.on("response", lambda r: capture_net(r, net))

        course_url = goto_course(pg, args.course, args.url or None)
        if not course_url:
            browser.close()
            return 2
        pg.goto(course_url, wait_until="domcontentloaded", timeout=45000)
        pg.wait_for_timeout(2500)

        # 点"章节"
        for sel in ["span.nav_content:has-text('章节')", "text=章节", "li:has-text('章节')"]:
            try:
                loc = pg.locator(sel).first
                if loc.count():
                    loc.click(timeout=4000)
                    print(f"[点击] {sel}")
                    break
            except Exception:  # noqa: BLE001
                continue
        pg.wait_for_timeout(4000)

        # 章节内容在 iframe 里（实测 #frame_content-zj -> studentcourse）
        target = None
        for _ in range(6):
            for fr in pg.frames:
                if "studentcourse" in fr.url or "chapter" in fr.url:
                    target = fr
                    break
            if target:
                break
            pg.wait_for_timeout(1500)
        if target is None:
            target = pg.main_frame
        print(f"[frame] {target.url[:110]}")

        ch = target.evaluate(JS_FRAME_CHAPTERS)
        (OUT_DIR / f"chapters_{stamp}.json").write_text(
            json.dumps(ch, ensure_ascii=False, indent=2), encoding="utf-8")
        print("[章节] 计数:", json.dumps(ch["counts"], ensure_ascii=False))
        for s in ch["samples"][:10]:
            print(f"  - {s['tag']}.{s['cls']} id={s['id']} {s['attrs']} onclick={s['onclick'][:50]} :: {s['text'][:34]}")

        if args.open:
            # 知识点条目：div.chapter_item[id^=cur]，id 形如 cur<knowledgeId>
            opened = False
            for sel in ['div.chapter_item[id^="cur"]', 'div.chapter_item', "li"]:
                try:
                    item = target.locator(sel).nth(args.open - 1)
                    if item.count():
                        item.click(timeout=6000)
                        opened = True
                        print(f"[打开] 条目 {args.open} via {sel}")
                        break
                except Exception:  # noqa: BLE001
                    continue
            # 播放页可能多层 iframe，逐层等 + 递归找 video
            video_info = None
            for round_idx in range(8):
                pg.wait_for_timeout(2500)
                for fr in pg.frames:
                    try:
                        got = fr.evaluate(JS_PLAYER)
                    except Exception:  # noqa: BLE001
                        continue
                    if got.get("hasVideo"):
                        video_info = {"frame": fr.url[:150], **got}
                        break
                    if got["counts"]["iframe"] and round_idx < 6:
                        # 尝试点进"视频/文档"标签
                        try:
                            fr.locator("text=视频").first.click(timeout=1500)
                        except Exception:  # noqa: BLE001
                            pass
                if video_info:
                    break
            print(f"[frames] {len(pg.frames)} 个")
            for i, fr in enumerate(pg.frames):
                print(f"  [{i}] {fr.url[:120]}")
            if video_info:
                v = video_info["video"]
                print(f"[video] frame={video_info['frame'][:90]}")
                print(f"        duration={v['duration']} paused={v['paused']} rate={v['playbackRate']} src={v['src'][:80]}")
                (OUT_DIR / f"player_{stamp}.json").write_text(
                    json.dumps(video_info, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                print("[video] 暂未发现 video 元素（可能是文档/测验任务点，或需要点播放才加载）")
            (OUT_DIR / f"page_{stamp}.html").write_text(pg.content(), encoding="utf-8")
            print(f"[落盘] page_{stamp}.html" if opened else "[注意] 没点到任务点")

        (OUT_DIR / f"net_{stamp}.txt").write_text(
            "\n".join(f'{e["method"]} {e["status"]} {e["url"]}\n    {e.get("body_head","")[:150]}' for e in net),
            encoding="utf-8")
        print(f"[接口] 抓到 {len(net)} 条 -> net_{stamp}.txt")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
