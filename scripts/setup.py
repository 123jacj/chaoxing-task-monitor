"""首次安装向导：告诉你要准备什么、每项什么意思、留空会怎样，然后写 config.user.json。

用法：
    python setup.py              # 交互配置（回车 = 保留当前值/默认值）
    python setup.py --guide      # 只打印安装指引（不写配置）
    python setup.py --show       # 看当前配置（AI Key 脱敏）
    python setup.py --reset      # 清空重来
    python setup.py --non-interactive --set speed_limit=1 --set schedule_windows="22:30-01:00"
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG_FILE = ROOT / "config.user.json"

# key, 标题, 说明, 示例, 默认值, 留空/默认的后果
QUESTIONS = [
    ("notify_email", "① 提醒邮箱",
     "有新作业 / 临期 / 逾期时发到这里（QQ 邮箱即可）",
     "you@example.com", "",
     "不发邮件，只在终端打印报告"),
    ("ai_base", "② AI 接口地址",
     "OpenAI 兼容接口；用 DeepSeek 就保持默认",
     "https://api.deepseek.com/v1", "https://api.deepseek.com/v1",
     "不用 AI 答题"),
    ("ai_key", "③ AI Key（推荐填）",
     "作业页题面是明文，填了 Key 就能让 AI 答「题库里没有的题」；只存在本机 config.user.json",
     "sk-xxxxxxxxxxxxxxxx", "",
     "只靠本地题库，题库没有的题留空不提交"),
    ("ai_model", "④ AI 模型名",
     "deepseek-chat 便宜快；deepseek-reasoner 更准但更慢更贵",
     "deepseek-chat", "deepseek-chat",
     "用默认 deepseek-chat"),
    ("focus_from", "⑤ 只看这个日期之后的作业",
     "避免历史旧账天天提醒你；写今天即可",
     "2026-11-28", datetime.now().strftime("%Y-%m-%d"),
     "空 = 不过滤，所有历史作业都算"),
    ("schedule_windows", "⑥ 允许刷课的时间窗（重要）",
     "只在指定时段自动跑；多个用逗号分隔，跨夜写成 22:30-01:00",
     "22:30-01:00,12:00-13:30", "",
     "不限时段（任何时间都可能开跑）"),
    ("daily_cap_minutes", "⑦ 每日刷课上限（分钟）",
     "到量自动停，防止被判异常；建议 ≤240",
     "240", "240",
     "默认 240 分钟"),
    ("max_items_per_run", "⑧ 单轮最多推进几节",
     "一节 = 一个知识点；30 足够覆盖一门课",
     "30", "30",
     "默认 30 节"),
    ("speed_limit", "⑨ 视频倍速上限",
     "1 = 原速（最安全）；平台一般最多 2",
     "1", "1",
     "默认原速 1x"),
    ("courses", "⑩ 只刷这些课程（可空）",
     "填课程名关键词，逗号分隔；空 = 当前学期全部课程",
     "课程A,课程B", "",
     "所有当前学期课程都刷"),
    ("submit_min_fill", "⑪ 作业提交所需填充率",
     "答到多少比例才允许提交；0.8 = 80%",
     "0.8", "0.8",
     "默认 80%"),
    ("answer_submit", "⑫ 填够就自动提交作业？(y/n)",
     "n = 只填不交，你自己核对后点提交（推荐先这样）",
     "n", "n",
     "只填不交"),
    ("humanize_delay", "⑬ 答题/提交前随机延迟（秒）",
     "写成 0-3 表示每题随机等 0~3 秒，更像人工",
     "0-3", "0-0",
     "不延迟，最快"),
    ("deliberate_error_rate", "⑭ 故意答错率 0~0.2",
     "0 = 不故意错；0.05 = 5% 的题故意留空（拟人化）",
     "0", "0",
     "不故意错"),
]

GUIDE = """
══════════════════════════════════════════════════════════════════
 学习通自动化 · 首次安装指引
══════════════════════════════════════════════════════════════════

【你需要准备的（按重要性排序）】

  1. 一个学习通账号       —— 只要能在浏览器登录即可，本工具不保存密码
  2. Microsoft Edge 浏览器 —— 本工具复用系统 Edge（免下载 chromium）
  3. Python + playwright   —— 已装则跳过：
                              pip install playwright
                              playwright install msedge
  4. （可选）AI Key        —— 想在「题库没有的题」上也自动作答才需要
                              推荐 DeepSeek（便宜）：platform.deepseek.com → 创建 API Key
  5. （可选）QQ 邮箱授权码 —— 想收邮件提醒才需要
                              QQ 邮箱 → 设置 → 账户 → 开启 IMAP/SMTP → 生成 16 位授权码
                              （是"授权码"，不是 QQ 密码）

【安装四步】

  第 1 步  配置       python setup.py          ← 回答 14 个问题（回车用默认）
  第 2 步  登录       python login_once.py     ← 弹出真实浏览器窗口，你手动登录一次
  第 3 步  建基线     python scan.py           ← 首次扫描，之后才有"新增作业"的概念
  第 4 步  验证计划   python daily.py --auto-plan --dry-run
          正式运行   python daily.py --notify --auto-plan

【配置会写到哪里】

  scripts/config.user.json      ← 所有个人设置都在这里（已 gitignore，不会被提交）
  想改任何一项：
    · 重跑 python setup.py（回车保留原值）
    · 或直接编辑这个 JSON 文件
  改完怎么验证：
    python setup.py --show     看配置（Key 会脱敏）
    python planner.py          看本轮计划与 7 条决策依据

【最常见的三个设置】

  · 只想晚上跑 → schedule_windows 填 "22:30-01:00"
  · 只想刷某一门 → courses 填 "课程名关键词"
  · 先不乱交作业 → answer_submit 填 n，跑完看 output/homework_report.json 自己核对

【不想用 AI / 不想发邮件也能用】

  不填 ai_key：作业只答题库里有的题，其余留空、不提交
  不填 notify_email：结果只在终端与 output/*.json 里，不打扰你

══════════════════════════════════════════════════════════════════
"""


def parse_windows(text: str) -> list[dict]:
    out = []
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if "-" not in part:
            continue
        a, b = [x.strip() for x in part.split("-", 1)]
        if len(a) == 5 and len(b) == 5:
            out.append({"start": a, "end": b})
    return out


def parse_range(text: str) -> list:
    text = (text or "").replace("~", "-").strip()
    if "-" not in text:
        v = float(text or 0)
        return [v, v]
    a, b = text.split("-", 1)
    return [float(a or 0), float(b or 0)]


def coerce(key: str, raw: str):
    raw = (raw or "").strip()
    if key in ("daily_cap_minutes", "max_items_per_run"):
        return int(float(raw or 0))
    if key in ("speed_limit", "submit_min_fill", "deliberate_error_rate"):
        return float(raw or 0)
    if key == "answer_submit":
        return raw.lower() in ("y", "yes", "1", "true", "是")
    if key == "schedule_windows":
        return parse_windows(raw)
    if key == "humanize_delay":
        return parse_range(raw)
    if key == "courses":
        return [c.strip() for c in raw.replace("，", ",").split(",") if c.strip()]
    return raw


def as_text(key: str, val) -> str:
    if isinstance(val, list):
        if val and isinstance(val[0], dict):
            return ",".join(f"{w['start']}-{w['end']}" for w in val)
        return "-".join(str(x) for x in val) if val else ""
    return "" if val is None else str(val)


def show() -> int:
    if not CFG_FILE.exists():
        print(f"[未配置] {CFG_FILE} 不存在\n先跑：python setup.py        （看指引：python setup.py --guide）")
        return 0
    data = json.loads(CFG_FILE.read_text(encoding="utf-8"))
    safe = dict(data)
    if safe.get("ai_key"):
        k = str(safe["ai_key"])
        safe["ai_key"] = (k[:6] + "…" + k[-4:]) if len(k) > 12 else "***"
    print(json.dumps(safe, ensure_ascii=False, indent=2))
    print(f"\n文件位置：{CFG_FILE}")
    print("修改方式：重跑 python setup.py，或直接编辑上面这个 JSON")
    return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="首次安装向导")
    ap.add_argument("--guide", action="store_true", help="只打印安装指引")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--non-interactive", action="store_true")
    ap.add_argument("--set", action="append", default=[], metavar="k=v")
    args = ap.parse_args()

    if args.guide:
        print(GUIDE)
        return 0
    if args.show:
        return show()
    if args.reset and CFG_FILE.exists():
        CFG_FILE.unlink()
        print("[已清空] 重新配置中…\n")

    existing = {}
    if CFG_FILE.exists():
        try:
            existing = json.loads(CFG_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            existing = {}

    data = dict(existing)
    if args.non_interactive:
        for item in args.set:
            if "=" not in item:
                continue
            k, v = item.split("=", 1)
            data[k.strip()] = coerce(k.strip(), v)
    else:
        print(GUIDE.split("【安装四步】")[0])   # 先给"要准备什么"
        print("开始配置（每一行都会说明作用；直接回车 = 用 [] 里的当前值）\n")
        for key, title, hint, example, default, blank in QUESTIONS:
            cur = existing.get(key, default)
            cur_txt = as_text(key, cur)
            print(f"{title}")
            print(f"   作用：{hint}")
            print(f"   示例：{example}")
            print(f"   当前：[{cur_txt}]" if cur_txt else "   当前：[空]")
            try:
                ans = input("   > ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[中断] 已保存到当前位置")
                break
            data[key] = coerce(key, ans if ans else cur_txt)
            if not ans:
                print(f"   （保留当前值；此项为空的后果：{blank}）")
            print()

    CFG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print("─" * 66)
    print(f"[已保存] {CFG_FILE}")
    wins = data.get("schedule_windows") or []
    print(f"  刷课时间窗：{', '.join(w['start'] + '-' + w['end'] for w in wins) if wins else '不限'}")
    print(f"  AI 答题    ：{'已配置' if data.get('ai_key') else '未配置（只靠题库）'}")
    print(f"  自动提交   ：{'是' if data.get('answer_submit') else '否（只填不交）'}")
    print(f"  每日上限   ：{data.get('daily_cap_minutes')} 分钟 / 倍速 {data.get('speed_limit')}x")
    print("""
接下来（按顺序）：
  1) python login_once.py                     登录一次（浏览器窗口手动登录）
  2) python scan.py                           首次扫描建基线
  3) python daily.py --auto-plan --dry-run    看今天会做什么（不执行）
  4) python daily.py --notify --auto-plan     正式跑

以后想改配置：
  · python setup.py            重新回答（回车保留原值）
  · python setup.py --show     看当前配置（AI Key 脱敏）
  · 或直接编辑上面的 config.user.json
  · 改完用 python planner.py 验证策略是否符合预期
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
