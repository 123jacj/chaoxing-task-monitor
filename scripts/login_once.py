"""首次手动登录学习通，保存登录态到 state/storage_state.json。

安全设计：
- 不在脚本中保存账号/密码；登录过程在真实浏览器窗口中由用户手动完成（含验证码）。
- 仅持久化 cookies + localStorage（storage_state），不落地任何凭据明文。

用法：
    python login_once.py

运行后会打开 Chromium 窗口，请在窗口中完成登录，然后回到终端按 Enter。
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, LOGIN_URL, STORAGE_STATE


def main() -> int:
    STORAGE_STATE.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel=BROWSER_CHANNEL, headless=False, args=["--start-maximized"]
        )
        context = browser.new_context(no_viewport=True)
        page = context.new_page()

        print("[1/3] 正在打开学习通登录页 ...", flush=True)
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        print("[2/3] 请在弹出的浏览器窗口中完成登录（手机号 + 密码 + 验证码）。", flush=True)
        print("      登录成功后，页面会跳转到学习通首页。", flush=True)

        try:
            input("      登录完成后，回到这里按 Enter 继续 ... ")
        except EOFError:
            # 非交互环境兜底：轮询检测是否离开登录页
            print("      非交互模式：等待最多 180 秒，自动检测登录完成 ...", flush=True)
            for _ in range(90):
                if "passport" not in page.url and "login" not in page.url.lower():
                    break
                page.wait_for_timeout(2000)

        # 验证是否已离开登录页
        current = page.url
        if "passport" in current or "login" in current.lower():
            print(f"[错误] 看起来仍未登录成功，当前地址：{current}", file=sys.stderr)
            browser.close()
            return 1

        # 尽量再访问一次首页，确保拿到完整 cookie
        try:
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 访问首页时出错（不影响已保存的会话）：{exc}", file=sys.stderr)

        state = context.storage_state(path=str(STORAGE_STATE))
        cookies = state.get("cookies", [])
        print(f"[3/3] 登录态已保存：{STORAGE_STATE}", flush=True)
        print(f"      已保存 {len(cookies)} 条 cookie，当前地址：{page.url}", flush=True)
        browser.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
