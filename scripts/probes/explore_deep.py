"""深度探索：进入任务广场和课程页，抓取作业/任务相关的 XHR 接口。"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STORAGE_STATE

XHR_DIR = OUTPUT_DIR / "xhr_deep"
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
        idx = len(captured)
        fname = f"{tag}_{idx:03d}.json"
        (XHR_DIR / fname).write_text(
            json.dumps({"url": url, "status": response.status, "body": body},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        captured.append((tag, url, response.status, fname))
    return on_response


def get_menu_url(page, name):
    """从左侧菜单 onclick 里提取某入口的 URL。"""
    return page.evaluate(
        """(name) => {
          const els = document.querySelectorAll('div[role=menuitem]');
          for (const e of els) {
            if ((e.innerText||'').trim() === name || e.getAttribute('name') === name) {
              const oc = e.getAttribute('onclick') || '';
              const m = oc.match(/setUrl\\([^,]+,\\s*'([^']+)'/);
              if (m) return m[1].replace(/&amp;/g,'&');
              const du = e.getAttribute('dataurl');
              if (du) return du.replace(/&amp;/g,'&');
            }
          }
          return null;
        }""",
        name,
    )


def main() -> int:
    if not STORAGE_STATE.exists():
        print("[错误] 未找到登录态，请先运行 login_once.py", file=sys.stderr)
        return 1

    lines = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
        ctx = browser.new_context(storage_state=str(STORAGE_STATE))
        page = ctx.new_page()

        page.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2500)

        square_url = get_menu_url(page, "任务广场")
        course_url = get_menu_url(page, "课程")
        print("[菜单] 任务广场:", square_url, flush=True)
        print("[菜单] 课程:", course_url, flush=True)

        targets = []
        if square_url:
            targets.append(("square", square_url))
        if course_url:
            targets.append(("course", course_url))

        for tag, url in targets:
            pg = ctx.new_page()
            pg.on("response", make_on_response(tag))
            print(f"[访问 {tag}] {url[:90]}", flush=True)
            try:
                pg.goto(url, wait_until="domcontentloaded", timeout=40000)
                pg.wait_for_timeout(3500)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"!! {tag} 访问失败: {exc}")
                pg.close()
                continue

            lines.append(f"\n{'='*70}\nTAG: {tag}\nURL: {pg.url}\nTITLE: {pg.title()}\n{'-'*70}")
            try:
                lines.append(pg.locator("body").inner_text(timeout=5000)[:6000])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"(body 读取失败: {exc})")

            # 课程页里的子课程链接
            try:
                subs = pg.eval_on_selector_all(
                    "a[href]", "els=>els.map(e=>({t:(e.innerText||'').trim(),h:e.href}))"
                )
                hits = [s for s in subs if s["t"] and any(
                    k in s["t"] for k in ["作业", "任务", "测验", "章节", "课程"]
                )]
                if hits:
                    lines.append("\n[子链接]")
                    for s in hits[:30]:
                        lines.append(f"  {s['t'][:25]} -> {s['h'][:110]}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"(子链接失败: {exc})")
            pg.close()

        browser.close()

    (OUTPUT_DIR / "explore_deep_report.txt").write_text("\n".join(lines), encoding="utf-8")
    (XHR_DIR / "_index.txt").write_text(
        "\n".join(f"{t}\t{u}\t{s}\t{f}" for t, u, s, f in captured), encoding="utf-8"
    )
    print(f"\n[完成] 抓到 {len(captured)} 个接口", flush=True)
    print(f"[报告] {OUTPUT_DIR / 'explore_deep_report.txt'}", flush=True)
    print(f"[接口] {XHR_DIR / '_index.txt'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
