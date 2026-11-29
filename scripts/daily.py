"""每日闭环：扫描 -> 有作业就先做作业 -> 再做课程任务 -> 汇总/通知。

这是"每天自动跑一遍"的唯一入口。它本身不做任何页面操作，只按顺序调用现成脚本：
    1) scan.py        扫描作业（含关注范围过滤、截止时间、状态变化）
    2) homework.py    有"还能交"的作业时：题库优先 + 插件兜底 + 自动提交
    3) attach.py / progress.py   刷课（插件在就跑 attach，否则跑 progress）
    4) notify.py      有新作业/临期/逾期时发邮件（可选）

全自动的前提（只需一次性准备好）：
    - 登录态 state/storage_state.json 有效（或 --profile 指向已登录的 profile）
    - 插件已装进那个 profile（装一次，之后每次由 attach.py 程序化点击它的按钮，不需要人）

唯一必需人工介入的情况：登录失效（脚本会打印 NEED_RELOGIN 并以退出码 3 结束）。

用法：
    python daily.py                                  # 全自动：扫描→作业→刷课→通知
    python daily.py --profile "<Edge User Data>" --no-inject
    python daily.py --dry-run                        # 只扫描并打印计划，不执行
    python daily.py --homework-limit 3 --course-minutes 90 --ip-only

产物：output/daily_report.json + 各脚本自己的报告
退出码：0 全部顺利；3 需要重新登录；4 有作业没交成/需复核；2 某一步失败
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE
PY = sys.executable

sys.path.insert(0, str(HERE))

from config import LATEST_REPORT, OUTPUT_DIR  # noqa: E402  (路径来自 config)

DAILY_REPORT = OUTPUT_DIR / "daily_report.json"


def run(cmd: list[str], label: str, timeout: int) -> tuple[int, str]:
    print(f"\n── {label} ──", flush=True)
    print("   $ " + " ".join(str(c) for c in cmd[1:]), flush=True)
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"   [超时] {label} 超过 {timeout}s", flush=True)
        return 124, "timeout"
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-6:]
    for ln in tail:
        print("   " + ln[:150], flush=True)
    return proc.returncode, out


def load_report() -> dict:
    if LATEST_REPORT.exists():
        try:
            return json.loads(LATEST_REPORT.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def actionable_homework(report: dict) -> list[dict]:
    """还能交的作业：未交 + 未截止（或没有截止时间）。已截止的不再尝试。"""
    now = datetime.now()
    out = []
    for t in report.get("pending") or []:
        dl = (t.get("deadline") or "").strip()
        if dl:
            try:
                if datetime.fromisoformat(dl) < now:
                    continue      # 已截止
            except ValueError:
                pass
        out.append(t)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="每日闭环：扫描→作业→刷课→汇总")
    ap.add_argument("--profile", default="", help="浏览器用户目录（含登录态/插件）")
    ap.add_argument("--no-inject", action="store_true", help="用已装插件时不注入自带脚本")
    ap.add_argument("--homework-limit", type=int, default=3, help="最多做几份作业")
    ap.add_argument("--course-minutes", type=int, default=90, help="刷课时长上限（分钟）")
    ap.add_argument("--course", default="", help="只刷某门课（关键词）")
    ap.add_argument("--skip-homework", action="store_true")
    ap.add_argument("--skip-course", action="store_true")
    ap.add_argument("--submit", action="store_true", default=True,
                    help="作业填够就提交（默认开；--no-submit 关闭）")
    ap.add_argument("--no-submit", dest="submit", action="store_false")
    ap.add_argument("--notify", action="store_true", help="过程中有新作业/临期就发邮件")
    ap.add_argument("--dry-run", action="store_true", help="只扫描+打印计划")
    ap.add_argument("--auto-plan", action="store_true",
                    help="由 planner.py 决定本轮参数（作业份数/刷课时长/驱动/提交阈值）")
    ap.add_argument("--driver", default="", choices=["", "attach", "progress"],
                    help="刷课驱动：attach=插件托管，progress=内置驱动")
    ap.add_argument("--min-fill", type=float, default=0.8, help="作业提交所需填充率")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    started = datetime.now()
    report = {"started_at": started.strftime("%Y-%m-%d %H:%M:%S"), "steps": []}

    # ---- 0) 自动调优：由 planner 决定本轮策略（dry-run 也要看真实计划）----
    if args.auto_plan:
        try:
            import planner
            plan = planner.build_plan(started)
            print(f"\n── 策略规划 ── 模式={plan['mode']}", flush=True)
            for r in plan["rules"]:
                print("   · " + r, flush=True)
            report["plan"] = plan
            if plan["mode"] == "out-of-window":
                print("[跳过] 不在允许的刷课时间窗内，本轮不执行", flush=True)
                report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                DAILY_REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
                return 0
            if plan["mode"] == "notify-only":
                args.skip_homework = True
                args.skip_course = True
                args.notify = True
            else:
                if plan["homework"]["limit"]:
                    args.homework_limit = plan["homework"]["limit"]
                    args.min_fill = plan["homework"]["min_fill"]
                    if plan["homework"]["submit"]:
                        args.submit = True
                args.course_minutes = plan["course"]["minutes"]
                args.driver = plan["course"]["driver"]
                if plan["course"].get("max_items"):
                    args.max_items = plan["course"]["max_items"]
        except Exception as exc:  # noqa: BLE001
            print(f"[规划] 失败，用默认参数：{str(exc)[:80]}", flush=True)

    # ---- 1) 扫描 ----
    rc, _ = run([PY, "scan.py"], "扫描作业", timeout=1200)
    report["steps"].append({"step": "scan", "rc": rc})
    if rc == 3:
        print("\n[需要登录] 请先运行 login_once.py，或给 --profile 指定已登录的浏览器目录", flush=True)
        return 3
    scan_data = load_report()
    todo = actionable_homework(scan_data)
    counts = {k: scan_data.get(k) for k in
              ("total", "pending_count", "new_todo_count", "urgent_count",
               "overdue_count", "archived_count", "focus_from")}
    print(f"\n[扫描结果] {counts}", flush=True)
    print(f"[可交作业] {len(todo)} 份：" +
          ("; ".join(t["title"][:18] for t in todo[:5]) if todo else "无"), flush=True)
    report["scan"] = counts
    report["actionable_homework"] = [
        {"title": t.get("title"), "course": t.get("course"), "deadline": t.get("deadline")}
        for t in todo]

    if args.dry_run:
        plan = []
        if todo and not args.skip_homework:
            plan.append(f"作业 {min(len(todo), args.homework_limit)} 份（先做作业）")
        if not args.skip_course:
            plan.append(f"刷课（{args.course_minutes} 分钟内，{args.course or '全部课程'}）")
        print("[dry-run] 计划：" + (" → ".join(plan) if plan else "无需动作"), flush=True)
        report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        DAILY_REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    # ---- 2) 先做作业（有可交的才做）----
    hw_rc = 0
    if todo and not args.skip_homework:
        cmd = [PY, "homework.py", "--limit", str(min(len(todo), args.homework_limit)),
               "--min-fill", str(args.min_fill)]
        if args.profile:
            cmd += ["--profile", args.profile]
        if args.no_inject:
            cmd += ["--no-inject"]
        if args.submit:
            cmd += ["--submit"]
        if args.headed:
            cmd += ["--headed"]
        hw_rc, _ = run(cmd, f"作业作答（{min(len(todo), args.homework_limit)} 份，题库优先+插件兜底）",
                       timeout=3600)
        report["steps"].append({"step": "homework", "rc": hw_rc})
    elif todo:
        print("[跳过] --skip-homework", flush=True)

    # ---- 3) 刷课 ----
    course_rc = 0
    if not args.skip_course:
        use_attach = (args.driver == "attach") if args.driver else bool(args.no_inject or args.profile)
        if use_attach:
            cmd = [PY, "attach.py", "--minutes", str(args.course_minutes), "--speed", "1"]
            if args.course:
                cmd += ["--course", args.course]
            if args.profile:
                cmd += ["--profile", args.profile]
            if args.no_inject:
                cmd += ["--no-inject"]
            label = "刷课（插件托管）"
        else:
            cmd = [PY, "progress.py", "--minutes", str(args.course_minutes), "--rate", "1",
                   "--max-items", "40"]
            if args.course:
                cmd += ["--course", args.course]
            label = "刷课（内置驱动）"
        if args.headed:
            cmd += ["--headed"]
        course_rc, _ = run(cmd, label, timeout=max(600, args.course_minutes * 60 + 300))
        # 插件托管失败（面板没出现/脚本没装）→ 自动退回内置驱动，不让整条闭环停摆
        if use_attach and course_rc == 5:
            print("[降级] 插件不可用，改用内置驱动 progress.py", flush=True)
            fb = [PY, "progress.py", "--minutes", str(args.course_minutes), "--rate", "1",
                  "--max-items", "40"]
            if args.course:
                fb += ["--course", args.course]
            if args.headed:
                fb += ["--headed"]
            course_rc, _ = run(fb, "刷课（内置驱动·降级）",
                               timeout=max(600, args.course_minutes * 60 + 300))
        report["steps"].append({"step": "course", "rc": course_rc})
    else:
        print("[跳过] --skip-course", flush=True)

    # ---- 4) 通知 ----
    if args.notify:
        n_rc, _ = run([PY, "notify.py"], "邮件通知", timeout=120)
        report["steps"].append({"step": "notify", "rc": n_rc})

    report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report["seconds"] = round((datetime.now() - started).total_seconds(), 1)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    DAILY_REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n[闭环完成] 作业 rc={hw_rc} 刷课 rc={course_rc} 用时 {report['seconds']}s", flush=True)
    print(f"[报告] {DAILY_REPORT}", flush=True)
    if hw_rc == 3 or course_rc == 3:
        return 3
    if hw_rc in (2, 4) or course_rc == 2:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
