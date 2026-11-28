"""探索模式：复用已保存的登录态，访问学习通各任务页，记录 XHR 接口和 DOM。

目的：摸清"作业/任务列表"的真实数据来源，为正式扫描脚本提供依据。

用法：
    python explore.py
输出：
    output/explore_report.txt      页面文本快照
    output/xhr/*.json              抓到的 JSON 响应
    output/xhr/_index.txt          接口清单
"""

import json
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STORAGE_STATE

XHR_DIR = OUTPUT_DIR / "xhr"
XHR_DIR.mkdir(parents=True, exist_ok=True)

# 学习通常用于任务/作业/待办的相关地址（探索候选）
CANDIDATE_PATHS = [
    "/base?ws=1",
    "/base",
    "/",
]

# 页面上可能出现的"任务/作业"入口文案，用于自动发现链接
KEYWORDS = ["作业", "任务", "待办", "测验", "考试", "topic", "homework", "task"]

# 记录所有 JSON 响应
captured = []


def on_response(response):
    url = response.url
    ctype = response.headers.get("content-type", "")
    if "json" not in ctype.lower():
        return
    # 过滤静态资源
    if any(ext in url for ext in [".js", ".css", ".png", ".jpg"]):
        return
    try:
        body = response.json()
    except Exception:  # noqa: BLE001
        return
    idx = len(captured)
    fname = f"{idx:03d}.json"
    path = XHR_DIR / fname
    with path.open("w", encoding="utf-8") as f:
        json.dump({"url": url, "status": response.status, "body": body}, f, ensure_ascii=False, indent=2)
    captured.append((url, response.status, fname))


def main() -> int:
    if not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}，请先运行 login_once.py", file=sys.stderr)
        return 1

    lines = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
        context = browser.new_context(storage_state=str(STORAGE_STATE))
        page = context.new_page()
        page.on("response", on_response)

        for path in CANDIDATE_PATHS:
            url = "https://i.chaoxing.com" + path
            print(f"[访问] {url}", flush=True)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(2500)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"!! 访问失败 {url}: {exc}")
                continue

            title = page.title()
            lines.append(f"\n{'='*70}\nURL: {url}\nTITLE: {title}\nFINAL: {page.url}\n{'-'*70}")
            try:
                text = page.locator("body").inner_text(timeout=5000)
                lines.append(text[:6000])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"(无法读取 body: {exc})")

            # 自动发现有关键词的链接
            try:
                hrefs = page.eval_on_selector_all(
                    "a[href]",
                    "els => els.map(e => ({text:(e.innerText||'').trim(), href:e.href}))",
                )
                hits = [
                    h for h in hrefs
                    if h["text"] and any(k in h["text"] for k in KEYWORDS)
                ]
                if hits:
                    lines.append("\n[关键词链接]")
                    for h in hits[:40]:
                        lines.append(f"  {h['text'][:30]} -> {h['href']}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"(链接发现失败: {exc})")

        browser.close()

    report = OUTPUT_DIR / "explore_report.txt"
    report.write_text("\n".join(lines), encoding="utf-8")

    index = XHR_DIR / "_index.txt"
    index.write_text(
        "\n".join(f"{u}\t{s}\t{f}" for u, s, f in captured),
        encoding="utf-8",
    )

    print(f"\n[完成] 页面快照：{report}", flush=True)
    print(f"[完成] XHR 接口 {len(captured)} 个，索引：{index}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
