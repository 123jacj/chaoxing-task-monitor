"""进入具体课程，定位并点击"作业"入口，抓作业列表接口。"""

import json
import os
import sys

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STORAGE_STATE

XHR_DIR = OUTPUT_DIR / "xhr_homework"
XHR_DIR.mkdir(parents=True, exist_ok=True)
captured = []


def on_response(response):
    url = response.url
    ctype = response.headers.get("content-type", "")
    if "json" not in ctype.lower():
        return
    if any(ext in url for ext in [".js", ".css", ".png", ".jpg", ".svg"]):
        return
    try:
        body = response.json()
    except Exception:  # noqa: BLE001
        return
    s = json.dumps(body, ensure_ascii=False)
    if len(s) < 20:
        return
    idx = len(captured)
    fname = f"hw_{idx:03d}.json"
    (XHR_DIR / fname).write_text(
        json.dumps({"url": url, "status": response.status, "body": body},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    captured.append((url, response.status, fname, len(s)))


def main() -> int:
    # 课程页 URL：用环境变量传入（形如
    # https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=..&clazzid=..&cpi=..）
    course_url = os.environ.get("CX_COURSE_URL", "").strip()
    if not course_url:
        print("[错误] 请先设置环境变量 CX_COURSE_URL 为课程页 URL", file=sys.stderr)
        return 1
    if not STORAGE_STATE.exists():
        print("[错误] 未找到登录态", file=sys.stderr)
        return 1

    with sync_playwright() as p:
        b = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
        ctx = b.new_context(storage_state=str(STORAGE_STATE))
        pg = ctx.new_page()
        pg.on("response", on_response)

        pg.goto(course_url, wait_until="domcontentloaded", timeout=40000)
        pg.wait_for_timeout(4000)
        print("[页面]", pg.title(), pg.url, flush=True)
        body_text = pg.locator("body").inner_text(timeout=5000)
        (OUTPUT_DIR / "course_page.txt").write_text(body_text, encoding="utf-8")

        # 找含"作业"的元素
        hw_elems = pg.evaluate(
            """() => {
              const out=[];
              document.querySelectorAll('*').forEach(e=>{
                const t=(e.innerText||'').trim();
                if(t==='作业'||t==='作业任务'||t.includes('作业')){
                  if(e.children.length===0 || e.tagName==='A' || e.tagName==='LI'){
                    out.push({tag:e.tagName,t:t.slice(0,20),
                      onclick:(e.getAttribute('onclick')||'').slice(0,150),
                      href:e.getAttribute('href')||'',
                      cls:e.className&&e.className.toString().slice(0,60)});
                  }
                }
              });
              return out.slice(0,20);
            }"""
        )
        print("[作业元素]", json.dumps(hw_elems, ensure_ascii=False, indent=2), flush=True)

        # iframe 列表
        print("[FRAMES]", [f.url[:80] for f in pg.frames], flush=True)
        b.close()

    (XHR_DIR / "_index.txt").write_text(
        "\n".join(f"{u}\t{s}\t{f}\t{ln}" for u, s, f, ln in captured), encoding="utf-8")
    print(f"[完成] {len(captured)} 个接口", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
