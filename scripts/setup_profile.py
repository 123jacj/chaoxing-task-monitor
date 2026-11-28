"""一次性准备：独立 profile + 登录 + 程序化安装油猴脚本。

流程（只跑一次）：
    1) 用 state/edge-profile 起一个可见浏览器，加载 Tampermonkey 扩展
    2) 打开学习通登录页，等你在窗口里登录（扫码/密码）
    3) 登录成功后，自动打开脚本 URL，处理油猴安装页
    4) 校验：脚本是否出现在 Tampermonkey 里、页面是否已登录
    5) 关闭浏览器（profile 已保存，之后 daily.py --profile 直接复用）

用法：
    python setup_profile.py                 # 窗口可见，等你登录
    python setup_profile.py --timeout 600   # 等 10 分钟
    python setup_profile.py --script xuexitong-autostudy   # 换装另一个脚本

注意：脚本 URL 安装依赖 Tampermonkey 的 .user.js 拦截；若它没自动弹安装页，
会退化为"打开安装页并打印提示"，你手动点一下「安装」即可。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, LOGIN_URL, STORAGE_STATE

HERE = Path(__file__).resolve().parent
STATE_DIR = STORAGE_STATE.parent
PROFILE = STATE_DIR / "edge-profile"

TM_ID = "iikmkjmpaadaobahmlepeloendndfphd"


def find_tampermonkey() -> Path | None:
    """在各平台默认位置找已安装的 Tampermonkey 扩展（找不到就返回 None）。"""
    local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    cands = [
        Path(local) / "Microsoft/Edge/User Data/Default/Extensions" / TM_ID,
        Path(local) / "Google/Chrome/User Data/Default/Extensions" / TM_ID,
        Path.home() / "Library/Application Support/Google/Chrome/Default/Extensions" / TM_ID,
        Path.home() / ".config/google-chrome/Default/Extensions" / TM_ID,
    ]
    for base in cands:
        if base.exists():
            vers = sorted([p for p in base.iterdir() if p.is_dir()])
            if vers:
                return vers[-1]
    return None

SCRIPTS = {
    "ai-assistant": ("chaoxing-ai-assistant.user.js",
                     "https://raw.githubusercontent.com/zhu-hailin/chaoxing-ai-assistant"
                     "/main/%E5%AD%A6%E4%B9%A0%E9%80%9AAI%E5%8A%A9%E6%89%8B.user.js"),
    "xuexitong-autostudy": ("xuexitong-autostudy.user.js",
                            "https://cdn.jsdelivr.net/gh/DaRin1403/xuexitong-autostudy@main"
                            "/%E5%AD%A6%E4%B9%A0%E9%80%9A%E5%88%B7%E8%AF%BE%E5%8A%A9%E6%89%8B.user.js"),
}


def tm_ext_path() -> Path | None:
    return find_tampermonkey()


def wait_login(page, timeout_s: int) -> bool:
    """等你登录：轮询 URL 不再停在 passport 即算成功。"""
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
    t0 = time.time()
    last = 0.0
    while time.time() - t0 < timeout_s:
        url = (page.url or "").lower()
        if "passport" not in url and "login" not in url and "chaoxing" in url:
            page.wait_for_timeout(1500)
            try:
                page.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(2500)
                if "passport" not in (page.url or "").lower():
                    return True
            except Exception:  # noqa: BLE001
                pass
        if time.time() - last > 20:
            last = time.time()
            print("      … 请在浏览器窗口里完成登录（扫码或手机号+密码）", flush=True)
        page.wait_for_timeout(3000)
    return False


def install_script(ctx, page, url: str, name: str) -> str:
    """打开 .user.js，让 Tampermonkey 弹安装页并点安装。"""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
    except Exception as exc:  # noqa: BLE001
        return f"打开脚本失败：{str(exc)[:60]}"
    page.wait_for_timeout(4000)
    print(f"[安装] 当前页面：{page.url[:110]}", flush=True)

    # Tampermonkey 安装页特征：URL 含 chrome-extension:// 或页面有「安装」按钮
    clicked = False
    for _ in range(10):
        for fr in [page.main_frame] + list(page.frames):
            try:
                got = fr.evaluate("""(() => {
                  const btn = Array.from(document.querySelectorAll('button, input[type=button], a'))
                    .filter(e => /^(安装|Install|确认安装|重新安装)$/.test(((e.innerText || e.value || '') + '').trim())
                                 && e.offsetParent !== null)[0];
                  if (!btn) return '';
                  btn.click();
                  return (btn.innerText || btn.value || '').trim();
                })""")
            except Exception:  # noqa: BLE001
                got = ""
            if got:
                clicked = True
                print(f"[安装] 已点击「{got}」", flush=True)
                break
        if clicked:
            break
        page.wait_for_timeout(1500)

    page.wait_for_timeout(3000)
    # 关掉可能出现的确认页/新标签
    for p in ctx.pages:
        if p is not page and "chrome-extension://" in p.url:
            try:
                p.close()
            except Exception:  # noqa: BLE001
                pass
    if not clicked:
        return f"未自动点到安装按钮（请手动在该页点「安装」；脚本 {name} 已放入 userscripts/）"
    return "已点击安装"


def tm_script_count(ctx) -> int:
    """打开 Tampermonkey 管理页，数已安装脚本数量（做个粗校验）。"""
    tm = tm_ext_path()
    if not tm:
        return -1
    ext_id = "iikmkjmpaadaobahmlepeloendndfphd"
    p = ctx.new_page()
    try:
        p.goto(f"chrome-extension://{ext_id}/options.html", wait_until="domcontentloaded", timeout=20000)
        p.wait_for_timeout(3000)
        n = p.evaluate("""() => {
          const rows = document.querySelectorAll('#script_list tr, .script_list tr, #installed_scripts tr, tr[id^="tr_"]');
          return rows.length;
        }""")
        return int(n or 0)
    except Exception:  # noqa: BLE001
        return -1
    finally:
        try:
            p.close()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    ap = argparse.ArgumentParser(description="一次性准备独立 profile：登录 + 装油猴脚本")
    ap.add_argument("--timeout", type=int, default=600, help="等待登录的秒数")
    ap.add_argument("--script", default="ai-assistant", choices=sorted(SCRIPTS.keys()),
                    help="要安装的脚本")
    ap.add_argument("--profile", default=str(PROFILE), help="profile 目录")
    args = ap.parse_args()

    ext = tm_ext_path()
    if ext is None:
        print("[错误] 没找到 Edge 里的 Tampermonkey，请先在 Edge 装扩展", file=sys.stderr)
        return 1
    print(f"[扩展] Tampermonkey {ext.parent.name}" if hasattr(ext, "parent") else f"[扩展] {ext}")
    print(f"[profile] {args.profile}")

    PROFILE_DIR = Path(args.profile)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    joined = str(ext)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            channel=BROWSER_CHANNEL,
            headless=False,                       # 必须可见，你要在里面登录
            viewport={"width": 1280, "height": 860},
            args=[f"--disable-extensions-except={joined}", f"--load-extension={joined}"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        print("[登录] 已打开登录页，请完成登录…", flush=True)
        if not wait_login(page, args.timeout):
            print("[超时] 未检测到登录成功，窗口保持打开；可重跑本脚本", file=sys.stderr)
            ctx.close()
            return 3
        print("[登录] 成功", flush=True)

        name, url = SCRIPTS[args.script]
        result = install_script(ctx, page, url, name)
        print(f"[安装] {result}", flush=True)

        count = tm_script_count(ctx)
        print(f"[校验] Tampermonkey 已装脚本行数：{count if count >= 0 else '无法读取'}", flush=True)
        print(f"[完成] profile 已保存：{PROFILE_DIR}", flush=True)
        print(f"        之后用：python daily.py --notify --profile \"{PROFILE_DIR}\" --no-inject",
              flush=True)
        ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
