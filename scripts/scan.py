"""正式扫描：复用登录态抓取学习通"我学的课"中各课程的作业，做增量与待办识别。

用法：
    python scan.py
输出：
    output/latest_report.json   结构化结果
    output/latest_report.md     人类可读报告（同时作为邮件正文）

抓取路径（实测 2026-11-19）：
    首页 -> 左菜单"课程"(interaction) -> 提取当前学期课程的 stucoursemiddle 链接
    -> 进入课程页 -> 点"作业"菜单 -> 读 work/list iframe -> 解析 div.bottomList li
"""

import json
import re
import sys
from datetime import datetime
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

from config import (
    BROWSER_CHANNEL,
    FETCH_DEADLINE,
    HOME_URL,
    LATEST_MARKDOWN,
    LATEST_REPORT,
    SEEN_TASKS,
    STALE_STATE_DAYS,
    STORAGE_STATE,
    URGENT_HOURS,
)
from focus import is_archived, since as focus_since

# 待办状态：这些状态的作业需要用户关注（必须自己动手）
TODO_STATUSES = {"未交"}
# 已提交/进行中状态：不需要用户立即动手
DONE_STATUSES = {"待批阅", "已完成", "待互评", "已互评"}


class LoginExpiredError(RuntimeError):
    """登录态失效或被重定向到登录页。"""


def load_seen() -> dict:
    if SEEN_TASKS.exists():
        try:
            return json.loads(SEEN_TASKS.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def save_seen(seen: dict) -> None:
    SEEN_TASKS.parent.mkdir(parents=True, exist_ok=True)
    SEEN_TASKS.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")


def get_course_menu_url(page) -> str | None:
    return page.evaluate(
        """() => {
          const els = document.querySelectorAll('div[role=menuitem]');
          for (const e of els) {
            if (e.getAttribute('name') === '课程') {
              const m = (e.getAttribute('onclick') || '').match(/setUrl\\([^,]+,\\s*'([^']+)'/);
              if (m) return m[1].replace(/&amp;/g, '&');
              const du = e.getAttribute('dataurl');
              if (du) return du.replace(/&amp;/g, '&');
            }
          }
          return null;
        }"""
    )


def extract_active_courses(page) -> list:
    """从课程页提取当前学期（未结束）课程的 courseId/clazzId。

    课程卡片按 DOM 顺序排列：当前学期在前，遇到第一个 a.not-open-tip
    （"课程已结束"标记）即停止，只保留其之前的课程。
    """
    cards = page.evaluate(
        """() => {
          const out = [];
          document.querySelectorAll('div.course.clearfix').forEach(c => {
            const a = c.querySelector('a[href*=stucoursemiddle]');
            if (!a) return;
            // 课程名：跳过"任务点进度"行、纯百分比行和空行，取第一个有效行
            const lines = (c.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
            let name = '';
            for (const ln of lines) {
              if (/^任务点进度/.test(ln)) continue;
              if (/^\\d+%$/.test(ln)) continue;
              name = ln.slice(0, 60);
              break;
            }
            out.push({name: name, href: a.href.replace(/&amp;/g, '&'), ended: !!c.querySelector('a.not-open-tip')});
          });
          return out;
        }"""
    )
    # 按 DOM 顺序，第一个 ended 之前的就是当前学期
    courses = []
    seen_ids = set()
    for c in cards:
        if c["ended"]:
            break
        qs = parse_qs(urlparse(c["href"]).query)
        cid = qs.get("courseid", [None])[0]
        clazz = qs.get("clazzid", [None])[0]
        if not cid or not clazz:
            continue
        key = f"{cid}_{clazz}"
        if key in seen_ids:
            continue
        seen_ids.add(key)
        courses.append({"course_id": cid, "clazz_id": clazz,
                        "name": c["name"] or f"课程{cid}", "url": c["href"]})
    return courses


def parse_homework_iframe(frame, course: dict) -> list:
    """解析作业列表 iframe 中的作业条目。"""
    items = frame.evaluate(
        """() => {
          const out = [];
          document.querySelectorAll('div.bottomList ul li').forEach(li => {
            const titleEl = li.querySelector('p.overHidden2');
            const statusEl = li.querySelector('p.status');
            if (!titleEl) return;
            const label = li.getAttribute('aria-label') || '';
            out.push({
              title: (titleEl.innerText || '').trim(),
              status: statusEl ? (statusEl.innerText || '').trim() : '',
              label: label.trim(),
              detail_url: li.getAttribute('data') || '',
            });
          });
          return out;
        }"""
    )
    tasks = []
    for it in items:
        status = it["status"] or it["label"].split(";")[-1].strip()
        tid = ""
        m = re.search(r"workId=(\d+)", it["detail_url"])
        if m:
            tid = f"{course['course_id']}_hw_{m.group(1)}"
        else:
            tid = f"{course['course_id']}_hw_{it['title']}"
        tasks.append({
            "id": tid,
            "title": it["title"],
            "course": course["name"],
            "status": status,
            "deadline": "",  # 列表页不展示截止时间，避免逐条点开触发详情页
            "url": it["detail_url"],
        })
    return tasks


def collect_tasks(context) -> list:
    """抓取所有当前学期课程的作业。"""
    all_tasks = []

    # 1) 打开课程页（先校验登录态，避免失效时静默生成空报告）
    page = context.new_page()
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(1500)
    final_url = page.url
    if "passport" in final_url or "login" in final_url.lower():
        page.close()
        raise LoginExpiredError(
            f"登录态已失效，被重定向到登录页：{final_url}。请重新运行 login_once.py"
        )
    menu = get_course_menu_url(page)
    if not menu:
        page.close()
        raise LoginExpiredError("未能定位课程菜单入口，可能登录态已失效。请重新运行 login_once.py")
    page.goto(menu, wait_until="domcontentloaded", timeout=40000)
    page.wait_for_timeout(3000)
    courses = extract_active_courses(page)
    if not courses:
        page.close()
        raise LoginExpiredError(
            "提取到 0 门课程，可能登录态已失效或页面结构变化。请重新运行 login_once.py；"
            "若重登后仍为 0，用 explore*.py 重新摸页面结构"
        )
    print(f"[课程] 当前学期有效课程 {len(courses)} 门", flush=True)
    page.close()

    # 2) 逐课进入课程页 -> 点作业 -> 读 iframe
    for idx, course in enumerate(courses, 1):
        cp = context.new_page()
        got = False
        try:
            cp.goto(course["url"], wait_until="domcontentloaded", timeout=40000)
            cp.wait_for_timeout(1500)
            # 点击"作业"菜单
            try:
                cp.locator("span.nav_content:has-text('作业')").first.click(timeout=5000)
                cp.wait_for_timeout(1800)
            except Exception:  # noqa: BLE001
                pass
            # 找作业 iframe
            for frame in cp.frames:
                if "work/list" in frame.url:
                    tasks = parse_homework_iframe(frame, course)
                    all_tasks.extend(tasks)
                    got = True
                    print(f"  [{idx}/{len(courses)}] {course['name'][:20]} -> {len(tasks)} 项作业", flush=True)
                    break
            if not got:
                print(f"  [{idx}/{len(courses)}] {course['name'][:20]} -> 无作业入口", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  [{idx}/{len(courses)}] {course['name'][:20]} -> 失败: {str(exc)[:60]}", flush=True)
        finally:
            cp.close()

    return all_tasks


def parse_deadline(text: str, now: datetime) -> str:
    """从详情页文本提取作答截止时间，返回 ISO 格式字符串，失败返回空串。

    兼容两种格式：
    - 短格式：作答时间:11-20 18:00至11-26 18:00（不含年份）
    - 长格式：作答时间:2024-12-26 11:59至2024-12-28 12:59（含年份）
    短格式年份推断（v1.3.1 修正）：用"作答开始时间"定位年份——
    开始时间必然已过去，取"<= now 的最近一年"作为开始年；截止月日 >= 开始月日 → 同年，否则次年（跨年作业）。
    不用"取离现在最近"的规则：11 月看 `05-18 至 05-25`，明年只差 178 天、今年差 187 天，
    会被误判成明年，把已截止作业算成未来（实测踩过）。
    仅有"作答开始时间"而无"作答时间…至…"的作业视为无截止时间，返回空串。
    """
    m = re.search(
        r"作答时间[:：]\s*(?:(\d{4})-)?(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})"
        r"\s*至\s*(?:(\d{4})-)?(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})",
        text,
    )
    if not m:
        return ""
    g = m.groups()
    s_year = int(g[0]) if g[0] else None
    s_mon, s_day, s_hh, s_mm = int(g[1]), int(g[2]), int(g[3]), int(g[4])
    e_year = int(g[5]) if g[5] else None
    mon, day, hh, mm = int(g[6]), int(g[7]), int(g[8]), int(g[9])

    if e_year:
        try:
            return datetime(e_year, mon, day, hh, mm).isoformat(timespec="seconds")
        except ValueError:
            return ""

    def _build(year: int, mo: int, d: int, h: int, mi: int):
        try:
            return datetime(year, mo, d, h, mi)
        except ValueError:
            return None

    # 1) 开始时间自带年份：截止同年或次年
    if s_year:
        base = _build(s_year, s_mon, s_day, s_hh, s_mm)
        if base is not None:
            same_year = (mon, day) >= (s_mon, s_day)
            end = _build(s_year if same_year else s_year + 1, mon, day, hh, mm)
            if end is not None:
                return end.isoformat(timespec="seconds")

    # 2) 开始时间无年份：以"今年"为基准年；截止月日早于开始月日视为跨年（次年）
    same_year = (mon, day) >= (s_mon, s_day)
    end = _build(now.year if same_year else now.year + 1, mon, day, hh, mm)
    if end is not None:
        # 距今超过约 320 天：更可能是"去年的同一日期"（例：1 月看到 12-20 截止），回退一年
        if (end - now).days > 320:
            fallback = _build(now.year - 1 if same_year else now.year, mon, day, hh, mm)
            if fallback is not None:
                return fallback.isoformat(timespec="seconds")
        return end.isoformat(timespec="seconds")

    # 3) 兜底：取离现在最近的候选
    cands = [c for c in (_build(y, mon, day, hh, mm) for y in (now.year - 1, now.year, now.year + 1))
             if c is not None]
    if not cands:
        return ""
    best = min(cands, key=lambda d: abs((d - now).total_seconds()))
    return best.isoformat(timespec="seconds")


def fetch_deadlines(context, tasks: list) -> None:
    """逐个打开未交作业详情页，抓取作答截止时间（仅待办条目，避免请求量过大）。"""
    todo = [t for t in tasks if t["status"] in TODO_STATUSES and t.get("url")]
    if not todo:
        return
    page = context.new_page()
    ok = 0
    for idx, t in enumerate(todo, 1):
        try:
            page.goto(t["url"], wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(2000)
            body = page.inner_text("body")
            t["deadline"] = parse_deadline(body, datetime.now())
            if t["deadline"]:
                ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  [截止时间] {t['title'][:20]} 抓取失败: {str(exc)[:60]}", flush=True)
        print(f"  [截止时间 {idx}/{len(todo)}] {t['title'][:24]} -> {t['deadline'] or '未取得'}", flush=True)
    page.close()
    print(f"[截止时间] 成功抓取 {ok}/{len(todo)} 项", flush=True)


def build_report(tasks: list, seen: dict) -> dict:
    now = datetime.now()
    new_todo, new_submitted, status_changes, seen_updates = [], [], [], {}
    focus = focus_since()

    # 1) 先对全量作业更新 seen（归档任务也要记录，否则下次又会被当成"新增"）
    for t in tasks:
        tid = t["id"]
        rec = seen.get(tid)
        seen_updates[tid] = {
            "first_seen": (rec["first_seen"] if isinstance(rec, dict) else rec)
            if rec is not None else now.strftime("%Y-%m-%d %H:%M:%S"),
            "last_status": t["status"],
        }

    # 2) 归档过滤：截止时间早于关注下限 / 无截止但历史就存在的作业 -> 不进报告
    archived, active = [], []
    for t in tasks:
        if focus is not None and is_archived(t, seen, focus):
            archived.append(t)
        else:
            active.append(t)

    # 3) 新增 / 状态变化 / 待办，仅统计"关注范围内"的作业
    for t in active:
        rec = seen.get(t["id"])
        if rec is None:
            if t["status"] in DONE_STATUSES:
                new_submitted.append(t)
            else:
                # 待办与未知状态都算新增待办，保守提醒
                new_todo.append(t)
        else:
            last_status = rec["last_status"] if isinstance(rec, dict) else None
            if (t["status"] in TODO_STATUSES
                    and last_status is not None
                    and last_status not in TODO_STATUSES):
                status_changes.append({**t, "prev_status": last_status})

    pending = [t for t in active if t["status"] in TODO_STATUSES]

    # 临期 / 逾期分类（仅对拿到截止时间的条目）
    urgent, overdue = [], []
    for t in pending:
        dl = t.get("deadline")
        if not dl:
            continue
        try:
            ddl = datetime.fromisoformat(dl)
        except ValueError:
            continue
        hours_left = (ddl - now).total_seconds() / 3600
        t["hours_left"] = round(hours_left, 1)
        if hours_left < 0:
            overdue.append(t)
        elif hours_left <= URGENT_HOURS:
            urgent.append(t)
    urgent.sort(key=lambda x: x.get("hours_left", 1e9))
    overdue.sort(key=lambda x: x.get("hours_left", 1e9))

    return {
        "scanned_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "focus_from": focus.strftime("%Y-%m-%d %H:%M") if focus else "",
        "archived_count": len(archived),
        "total": len(active),
        "total_all": len(tasks),
        "pending_count": len(pending),
        "new_todo_count": len(new_todo),
        "new_submitted_count": len(new_submitted),
        "status_change_count": len(status_changes),
        "urgent_count": len(urgent),
        "overdue_count": len(overdue),
        "pending": pending,
        "new_todo": new_todo,
        "new_submitted": new_submitted,
        "status_changes": status_changes,
        "urgent": urgent,
        "overdue": overdue,
        "tasks": active,
        "archived_tasks": [{k: t.get(k) for k in ("title", "course", "status", "deadline")}
                           for t in archived],
        "_seen_updates": seen_updates,
    }


def render_markdown(report: dict) -> str:
    lines = [
        "# 学习通作业扫描报告",
        "",
        f"- 扫描时间：{report['scanned_at']}",
        f"- 作业总数：**{report['total']}** ｜ 未交：**{report['pending_count']}** ｜ 本次新增待办：**{report['new_todo_count']}** ｜ 转入未交：**{report.get('status_change_count', 0)}** ｜ 新提交：**{report['new_submitted_count']}**",
    ]
    if report.get("focus_from"):
        lines.append(f"- 关注范围：**{report['focus_from']} 之后**（更早的 {report.get('archived_count', 0)} 项历史作业已归档，不再提醒）")
    lines.append("")
    if report["new_todo"]:
        lines += ["## 🆕 本次新增的未交作业", ""]
        for t in report["new_todo"]:
            lines.append(f"- **{t['title']}** — {t['course']} ｜ 状态：{t['status']}")
        lines.append("")
    if report.get("status_changes"):
        lines += ["## 🔄 转入未交（状态变化）", ""]
        for t in report["status_changes"]:
            lines.append(f"- **{t['title']}** — {t['course']} ｜ {t['prev_status']} → {t['status']}")
        lines.append("")
    if report["pending"]:
        lines += ["## ⏰ 临期与逾期", ""]
        for t in report["overdue"]:
            lines.append(f"- ⚠️ **{t['title']}** — {t['course']} ｜ 已逾期（截止 {t['deadline']})")
        for t in report["urgent"]:
            lines.append(f"- 🔥 **{t['title']}** — {t['course']} ｜ 剩余 {t['hours_left']} 小时（截止 {t['deadline']}）")
        if not report["urgent"] and not report["overdue"]:
            lines.append("- 48小时内无截止作业。")
        lines.append("")
        lines += ["## 📌 当前所有未交作业", ""]
        for t in report["pending"]:
            dl = f" ｜ 截止 {t['deadline']}" if t.get("deadline") else ""
            lines.append(f"- {t['title']} — {t['course']}{dl}")
        lines.append("")
    if not report["new_todo"] and not report.get("status_changes") and not report["new_submitted"]:
        lines += ["本次扫描无新增作业。", ""]
    if report.get("archived_count"):
        lines += [f"> 已归档历史作业 {report['archived_count']} 项（截止或首次见到早于 {report['focus_from']}），"
                  "按规则不再列入统计与提醒；如需查看全部，设置 CHAOXING_FOCUS_FROM 为空后重扫。", ""]
    return "\n".join(lines)


def main() -> int:
    if not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}，请先运行 login_once.py", file=sys.stderr)
        return 1

    age_days = (datetime.now() - datetime.fromtimestamp(STORAGE_STATE.stat().st_mtime)).days
    if age_days > STALE_STATE_DAYS:
        print(f"[警告] 登录态已有 {age_days} 天，可能已过期，建议重新运行 login_once.py", file=sys.stderr)

    seen = load_seen()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=True)
        context = browser.new_context(storage_state=str(STORAGE_STATE))
        try:
            tasks = collect_tasks(context)
            if FETCH_DEADLINE:
                fetch_deadlines(context, tasks)
        except LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            print("NEED_RELOGIN", file=sys.stderr)  # 供自动化识别
            browser.close()
            return 3
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] 抓取失败：{exc}", file=sys.stderr)
            browser.close()
            return 2
        browser.close()

    report = build_report(tasks, seen)
    seen.update(report.pop("_seen_updates"))
    save_seen(seen)

    LATEST_REPORT.parent.mkdir(parents=True, exist_ok=True)
    LATEST_REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    LATEST_MARKDOWN.write_text(render_markdown(report), encoding="utf-8")

    print(f"[完成] 共 {report['total']} 项作业（归档历史 {report.get('archived_count', 0)} 项；"
          f"关注自 {report.get('focus_from') or '不过滤'}），未交 {report['pending_count']}，"
          f"新增待办 {report['new_todo_count']}，转入未交 {report['status_change_count']}，"
          f"临期 {report['urgent_count']}，逾期 {report['overdue_count']}")
    print(f"[输出] {LATEST_MARKDOWN}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
