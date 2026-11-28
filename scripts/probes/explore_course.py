"""进入当前学期的具体课程，抓取作业/任务/活动相关的 XHR 接口。"""

import json
import sys

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STORAGE_STATE

XHR_DIR = OUTPUT_DIR / "xhr_course"
XHR_DIR.mkdir(parents=True, exist_ok=True)
captured = []


def make_on_response(tag):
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
        fname = f"{tag}_{idx:03d}.json"
        (XHR_DIR / fname).write_text(
            json.dumps({"url": url, "status": response.status, "body": body},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        captured.append((tag, url, response.status, fname, len(s)))
    return on_response


def get_course_links(page):
    return page.evaluate(
        """() => {
          const out=[];
          document.querySelectorAll('a[href]').forEach(e=>{
            const t=(e.innerText||'').trim();
            const h=e.href;
            if(h.includes('stucoursemiddle') || h.includes('/visit/course')){
              out.push({t:t, h:h.replace(/&amp;/g,'&')});
            }
          });
          return out;
        }"""
    )


def main() -> int:
    if not STORAGE_STATE.exists():
        print("[错误] 未找到登录态", file=sys.stderr)
        return 1

    lines = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
        ctx = browser.new_context(storage_state=str(STORAGE_STATE))

        # 先拿课程页
        cp = ctx.new_page()
        cp.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)
        cp.wait_for_timeout(2000)
        course_menu = cp.evaluate(
            """() => {
              const els=document.querySelectorAll('div[role=menuitem]');
              for(const e of els){
                if(e.getAttribute('name')==='课程'){
                  const m=(e.getAttribute('onclick')||'').match(/setUrl\\([^,]+,\\s*'([^']+)'/);
                  if(m) return m[1].replace(/&amp;/g,'&');
                }
              }
              return null;
            }"""
        )
        cp.goto(course_menu, wait_until="domcontentloaded", timeout=40000)
        cp.wait_for_timeout(3000)
        links = get_course_links(cp)
        cp.close()

        # 过滤掉"课程已结束"，取当前学期课程（前几个）
        active = [l for l in links if l["t"] and "已结束" not in l["t"] and "已删除" not in l["t"]]
        print(f"[课程] 共 {len(links)} 门，当前有效 {len(active)} 门", flush=True)
        for l in active[:6]:
            print(f"  {l['t'][:30]} -> {l['h'][:70]}", flush=True)

        # 进入前 3 门当前课程，抓接口
        for i, l in enumerate(active[:3]):
            tag = f"c{i}"
            pg = ctx.new_page()
            pg.on("response", make_on_response(tag))
            print(f"[进入 {tag}] {l['t'][:30]}", flush=True)
            try:
                pg.goto(l["h"], wait_until="domcontentloaded", timeout=40000)
                pg.wait_for_timeout(4000)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"!! {tag} 失败: {exc}")
                pg.close()
                continue
            lines.append(f"\n{'='*70}\nTAG: {tag}\n课程: {l['t']}\nURL: {pg.url}\n{'-'*70}")
            try:
                lines.append(pg.locator("body").inner_text(timeout=5000)[:4000])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"(body失败: {exc})")
            pg.close()

        browser.close()

    (OUTPUT_DIR / "explore_course_report.txt").write_text("\n".join(lines), encoding="utf-8")
    (XHR_DIR / "_index.txt").write_text(
        "\n".join(f"{t}\t{u}\t{s}\t{f}\t{ln}" for t, u, s, f, ln in captured), encoding="utf-8")
    print(f"\n[完成] 抓到 {len(captured)} 个接口", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
