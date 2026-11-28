"""策略规划器：读上一轮结果 + 历史进度，算出本轮该做什么、用什么参数，并写清理由。

这是"自动调优"的核心——不是玄学，是 6 条可解释规则：

    R1 作业优先：有"还能交"的作业就先做作业，交完才刷课
    R2 时间预算：每日总时长上限 - 今日已用 = 本轮可用分钟
    R3 驱动选择：插件托管有成功记录 -> attach；否则 -> progress（内置驱动）
    R4 起点定位：已完成的知识点数 -> 从下一个开始（断点续跑）
    R5 失败退避：上轮连续 timeout 的课程 -> 本轮跳过
    R6 提交阈值：题库命中率高 -> 0.80；主要靠 AI -> 0.85（更保守）

用法：
    python planner.py                 # 只打印计划（不执行）
    python planner.py --json          # 输出 JSON 供 daily.py 消费
    python daily.py --auto-plan       # 由 planner 决定参数并执行
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from config import (  # noqa: E402
    ANSWER_MATCH_THRESHOLD, DAILY_CAP_MINUTES, LATEST_REPORT, MAX_ITEMS_PER_RUN,
    OUTPUT_DIR, SCHEDULE_WINDOWS, SPEED_LIMIT, STATE_DIR, SUBMIT_MIN_FILL,
)

DAILY_REPORT = OUTPUT_DIR / "daily_report.json"
PROGRESS_STATE = STATE_DIR / "progress.json"
ATTACH_RESUME = STATE_DIR / "attach_resume.json"

DAILY_MINUTES_CAP = DAILY_CAP_MINUTES          # 可被 config.user.json 覆盖
HOMEWORK_LIMIT = 3                             # 单轮最多做几份作业
MAX_ITEMS = MAX_ITEMS_PER_RUN                  # 单轮最多推进几节


def in_window(now: datetime) -> tuple[bool, str]:
    """用户设定的刷课时间窗（跨夜自动识别）。空列表 = 不限。"""
    if not SCHEDULE_WINDOWS:
        return True, "未设时间窗（随时可跑）"
    hhmm = now.strftime("%H:%M")
    for w in SCHEDULE_WINDOWS:
        s, e = str(w.get("start", "")), str(w.get("end", ""))
        if not s or not e:
            continue
        if s <= e:
            if s <= hhmm <= e:
                return True, f"在窗口 {s}-{e}"
        else:
            if hhmm >= s or hhmm <= e:
                return True, f"在窗口 {s}-{e}（跨夜）"
    desc = ", ".join(f"{w.get('start')}-{w.get('end')}" for w in SCHEDULE_WINDOWS)
    return False, f"不在允许窗口（{desc}）"


def _load(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return default


def actionable(report: dict, now: datetime) -> list[dict]:
    """还能交的作业：未交 + 未过截止（无截止的照做）。"""
    out = []
    for t in report.get("pending") or []:
        dl = (t.get("deadline") or "").strip()
        if dl:
            try:
                if datetime.fromisoformat(dl) < now:
                    continue
            except ValueError:
                pass
        out.append(t)
    return out


def today_minutes_used(prev: dict, now: datetime) -> int:
    """今天已经刷了多少分钟（从上轮报告的耗时推算）。"""
    if not prev:
        return 0
    fin = prev.get("finished_at") or ""
    try:
        if datetime.fromisoformat(fin).date() != now.date():
            return 0
    except ValueError:
        return 0
    secs = 0
    for step in prev.get("steps") or []:
        if step.get("step") == "course":
            secs += int(step.get("seconds") or 0)
    if not secs:
        secs = int(prev.get("seconds") or 0)
    return round(secs / 60)


def build_plan(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    report = _load(LATEST_REPORT, {})
    prev = _load(DAILY_REPORT, {})
    video_done = _load(PROGRESS_STATE, {})
    attach_done = _load(ATTACH_RESUME, {})

    todo = actionable(report, now)
    used = today_minutes_used(prev, now)
    budget = max(0, DAILY_MINUTES_CAP - used)

    plan = {
        "at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "scan": {k: report.get(k) for k in
                 ("total", "pending_count", "new_todo_count", "urgent_count",
                  "overdue_count", "focus_from")},
        "homework": {"count": len(todo), "titles": [t.get("title") for t in todo[:5]]},
        "budget": {"daily_cap": DAILY_MINUTES_CAP, "used_today": used, "left": budget},
        "rules": [],
    }

    # R0 时间窗：不在用户允许的时段就什么都不做
    ok_window, why = in_window(now)
    if not ok_window:
        plan["mode"] = "out-of-window"
        plan["rules"].append("R0 " + why + " → 本轮不执行")
        plan["homework"].update({"limit": 0, "submit": False, "min_fill": SUBMIT_MIN_FILL})
        plan["course"] = {"driver": "progress", "minutes": 0, "rate": SPEED_LIMIT,
                          "max_items": 0, "skip": 0, "done_known": 0}
        return plan
    plan["rules"].append("R0 " + why)

    # R1 作业优先
    if todo:
        plan["mode"] = "homework-first"
        plan["rules"].append(f"R1 有 {len(todo)} 份可交作业 → 先做作业再刷课")
        plan["homework"].update({
            "limit": min(len(todo), HOMEWORK_LIMIT),
            "submit": True,
            "min_fill": SUBMIT_MIN_FILL,
        })
    else:
        plan["mode"] = "course-only"
        plan["rules"].append("R1 没有可交作业 → 只刷课")
        plan["homework"].update({"limit": 0, "submit": False, "min_fill": 0.80})

    # R2 时间预算
    if budget <= 5:
        plan["mode"] = "notify-only"
        plan["rules"].append(f"R2 今日已用 {used} 分钟，达到上限 {DAILY_MINUTES_CAP} → 只提醒")
    else:
        plan["rules"].append(f"R2 今日已用 {used} 分钟，本轮可用 {budget} 分钟")

    # R3 驱动选择
    driver = "attach" if attach_done else "progress"
    if not attach_done and prev:
        last_course = next((s for s in (prev.get("steps") or []) if s.get("step") == "course"), {})
        if last_course.get("rc") == 5:
            driver = "progress"
            plan["rules"].append("R3 上轮插件托管返回 5（面板未出现）→ 继续用内置驱动")
    plan["rules"].append(f"R3 驱动 = {driver}"
                         + ("（插件有成功记录）" if driver == "attach" else "（内置驱动）"))

    # R4 起点定位（已完成多少个知识点）
    done_n = len(video_done) + len(attach_done)
    plan["course"] = {
        "driver": driver,
        "minutes": min(budget, 120),
        "rate": SPEED_LIMIT,
        "max_items": MAX_ITEMS,
        "skip": 0 if not (video_done or attach_done) else 0,
        "done_known": done_n,
    }
    plan["rules"].append(f"R4 已完成知识点 {done_n} 个（progress {len(video_done)} + attach {len(attach_done)}），"
                         "队列会按断点自动跳过")

    # R5 失败退避：上轮 course rc==2 且耗时很短 -> 少跑一点，避免空转
    last_course = next((s for s in (prev.get("steps") or []) if s.get("step") == "course"), {})
    if last_course.get("rc") == 2:
        plan["course"]["minutes"] = min(plan["course"]["minutes"], 60)
        plan["rules"].append("R5 上轮刷课报错（rc=2）→ 本轮预算降到 60 分钟，先小步验证")

    # R6 提交阈值：题库命中率决定保守程度
    bank_hits = (prev.get("homework_stat") or {}).get("bank_hit_rate")
    if isinstance(bank_hits, (int, float)) and bank_hits < 0.5:
        plan["homework"]["min_fill"] = min(0.95, SUBMIT_MIN_FILL + 0.05)
        plan["rules"].append(
            f"R6 题库命中率 {bank_hits:.0%} < 50% → 提交阈值提到 "
            f"{plan['homework']['min_fill']:.0%}（更保守）")
    else:
        plan["rules"].append(f"R6 提交阈值 {plan['homework']['min_fill']:.0%}")

    return plan


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="本轮策略规划")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args()

    plan = build_plan()
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    print("=== 本轮计划 ===")
    print(f"模式：{plan['mode']}")
    print(f"扫描：{plan['scan']}")
    print(f"作业：{plan['homework']['count']} 份可交"
          + (f" —— {', '.join(t[:16] for t in plan['homework']['titles'])}" if plan['homework']['titles'] else ""))
    print(f"预算：今日上限 {plan['budget']['daily_cap']} 分钟，已用 {plan['budget']['used_today']}，"
          f"本轮 {plan['budget']['left']}")
    c = plan["course"]
    print(f"刷课：驱动={c['driver']} 时长={c['minutes']}min 倍速={c['rate']} 上限={c['max_items']} 节")
    print("\n--- 决策依据 ---")
    for r in plan["rules"]:
        print("  ·", r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
