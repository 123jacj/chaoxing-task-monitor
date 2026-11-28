"""点击课程内"作业"菜单，抓作业列表接口（含 iframe）。"""

import json
import os
import sys

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, OUTPUT_DIR, STORAGE_STATE

# 课程页 URL：用环境变量传入（形如
# https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=..&clazzid=..&cpi=..）
COURSE_URL = os.environ.get("CX_COURSE_URL", "").strip()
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
    fname = f"hw2_{idx:03d}.json"
    (XHR_DIR / fname).write_text(
        json.dumps({"url": url, "status": response.status, "body": body},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    captured.append((url, response.status, fname, len(s)))


def main() -> int:
    if not COURSE_URL:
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

        pg.goto(COURSE_URL, wait_until="domcontentloaded", timeout=40000)
        pg.wait_for_timeout(3500)

        # 主框架点击"作业"菜单（nav_content span 或 li）
        clicked = False
        for sel in ["span.nav_content:has-text('作业')", "li:has-text('作业') >> text=作业",
                    "text=作业"]:
            try:
                loc = pg.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=4000)
                    clicked = True
                    print(f"[点击] 用选择器 {sel}", flush=True)
                    break
            except Exception as exc:  # noqa: BLE001
                print(f"[点击失败] {sel}: {str(exc)[:80]}", flush=True)
        pg.wait_for_timeout(3500)

        # 打印所有 frame 的 URL 和文本前 400 字
        for i, f in enumerate(pg.frames):
            try:
                txt = f.locator("body").inner_text(timeout=3000)
                print(f"\n[FRAME {i}] {f.url[:100]}", flush=True)
                print(txt[:500], flush=True)
                (OUTPUT_DIR / f"frame_{i}.txt").write_text(txt, encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                print(f"[FRAME {i}] 读取失败: {str(exc)[:60]}", flush=True)

        b.close()

    (XHR_DIR / "_index2.txt").write_text(
        "\n".join(f"{u}\t{s}\t{f}\t{ln}" for u, s, f, ln in captured), encoding="utf-8")
    print(f"\n[完成] {len(captured)} 个接口", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
