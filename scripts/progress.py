"""注入式刷课编排器（省 token 版）：逻辑全在 userscripts/chaoxing-autoplay.user.js。

分工：
    userscript（页面内 JS）  ：找 video / 设倍速 / 续播 / 弹题作答 / 文档滚动，并写 window.__CX_STATE__
    progress.py（本文件）    ：打开课程 -> 列章节 -> 逐个点击 -> 等待 -> 读状态 -> 记录。**不参与任何逐题推理**

为什么省 token：每跑一个任务点，Python 只输出 2 行（开始/结束），中间全在浏览器里跑；
不调用模型，不需要把 DOM/题目喂给模型。1 门课 58 个任务点 ≈ 一次运行、几十行日志。

用法：
    python progress.py --course "课程名关键词" --dry-run        # 只列章节清单，不动页面
    python progress.py --course "课程名关键词" --max-items 3    # 跑前 3 个任务点
    python progress.py --course "课程名关键词" --minutes 40 --rate 2
    python progress.py --url "<课程页URL>" --max-items 1 --headed

产物：
    output/progress_report.json     每个任务点的耗时/进度/弹题/结果
    output/shots/progress_<id>.png  结束截图（便于人工确认）

退出码：0 完成；1 无登录态；2 运行错误；3 登录失效；4 全部任务点超时。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import (
    BROWSER_CHANNEL,
    HOME_URL,
    OUTPUT_DIR,
    PROGRESS_STATE,
    STALE_STATE_DAYS,
    STORAGE_STATE,
)
from scan import LoginExpiredError, extract_active_courses, get_course_menu_url

USERSCRIPT = Path(__file__).resolve().parent / "userscripts" / "chaoxing-autoplay.user.js"
REPORT = OUTPUT_DIR / "progress_report.json"
SHOTS = OUTPUT_DIR / "shots"


def load_resume() -> dict:
    if PROGRESS_STATE.exists():
        try:
            return json.loads(PROGRESS_STATE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def save_resume(data: dict) -> None:
    PROGRESS_STATE.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS_STATE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

# 章节树在 iframe（studentcourse）里；条目 div.chapter_item[id^=cur]，id = cur<knowledgeId>
JS_LIST_ITEMS = """() => {
  const pick = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  return Array.from(document.querySelectorAll('div.chapter_item[id^="cur"]')).map((el, i) => {
    const id = el.id.replace(/^cur/, '');
    const text = pick(el);
    const m = text.match(/^(\\d+(?:\\.\\d+)*)\\s*(.*)$/);
    const tail = text.match(/(\\d+)\\s*$/);
    const cls = (el.className || '').toString();
    const html = (el.innerHTML || '').replace(/\\s+/g, ' ');
    return {
      index: i + 1,
      knowledge_id: id,
      text: text.slice(0, 80),
      chapter: m ? m[1] : '',
      name: m ? m[2].replace(/\\s*\\d+\\s*$/, '').slice(0, 60) : text.slice(0, 60),
      points: tail ? Number(tail[1]) : null,
      cls: cls.slice(0, 100),
      finished: /已完成|finished|complete/i.test(cls + html),
      markers: (html.match(/class="[^"]*(?:icon|kuang|point|complete|finish)[^"]*"/gi) || [])
        .slice(0, 4).join(' ')
    };
  });
}"""

JS_STATE = "() => window.__CX_STATE__ || null"
JS_HAS_MEDIA = "() => !!document.querySelector('video, audio')"

# 任务点切换：stu 页顶部的"1课程视频 2章节测验"，onclick=changeDisplayContent(序号,...)
JS_TASK_TABS = """(() => {
  const out = []; const seen = new Set();
  document.querySelectorAll('[onclick*="changeDisplayContent"]').forEach(e => {
    const oc = e.getAttribute('onclick') || '';
    const label = (e.innerText || '').trim().replace(/\\s+/g, ' ');
    if (!label || seen.has(oc)) return;
    seen.add(oc);
    out.push({label: label.slice(0, 24), onclick: oc.slice(0, 90)});
  });
  return out;
})()"""

JS_CLICK_TAB = """((idx) => {
  const uniq = []; const seen = new Set();
  document.querySelectorAll('[onclick*="changeDisplayContent"]').forEach(e => {
    const oc = e.getAttribute('onclick') || '';
    if (!(e.innerText || '').trim() || seen.has(oc)) return;
    seen.add(oc); uniq.push(e);
  });
  const el = uniq[idx];
  if (!el) return {ok: false, total: uniq.length};
  try { el.click(); } catch (e) { return {ok: false, reason: e.message}; }
  return {ok: true, label: (el.innerText || '').trim().slice(0, 24)};
})"""

# 任务点类型：外层 iframe#iframe 指向 cards（视频/文档）还是 work/exam（测验）
JS_TASK_TYPE = """(() => {
  const f = document.querySelector('iframe#iframe') || document.querySelector('iframe[name=iframe]');
  const src = f ? (f.src || '') : '';
  if (/work|exam|dowork/i.test(src)) return {type: 'quiz', src: src.slice(0, 140)};
  if (/knowledge.cards/i.test(src)) return {type: 'cards', src: src.slice(0, 140)};
  return {type: src ? 'other' : 'none', src: src.slice(0, 140)};
})()"""


def read_tabs(page) -> list[dict]:
    try:
        return page.evaluate(JS_TASK_TABS) or []
    except Exception:  # noqa: BLE001
        return []


def click_tab(page, index: int) -> tuple[bool, str]:
    try:
        res = page.evaluate(JS_CLICK_TAB, index)
        return bool(res.get("ok")), str(res.get("label") or res.get("reason") or "")
    except Exception as exc:  # noqa: BLE001
        return False, f"tab-error:{str(exc)[:50]}"


def task_type(page) -> str:
    """任务点类型：先扫所有 frame 的 URL（最可靠），再看外层 iframe#iframe 的 src。"""
    try:
        for fr in page.frames:
            if re.search(r"(doHomeWorkNew|dowork|/exam/|examTest)", fr.url):
                return "quiz"
    except Exception:  # noqa: BLE001
        pass
    try:
        return (page.evaluate(JS_TASK_TYPE) or {}).get("type", "none")
    except Exception:  # noqa: BLE001
        return "none"


def wait_task_type(page, timeout_s: int = 10) -> str:
    """切 tab 后 iframe 可能要几秒才就绪，轮询到能判定为止。"""
    t = task_type(page)
    t0 = time.time()
    while t in ("none", "other") and time.time() - t0 < timeout_s:
        page.wait_for_timeout(1000)
        t = task_type(page)
    return t

# 课程公告/提示弹层会拦截点击（实测：div.maskDiv.coursenoticepop 挡住章节条目）
JS_DISMISS = """(() => {
  let closed = 0;
  // 1) 常见遮罩容器：点关闭按钮 + 强制隐藏（防御式，页面结构经常变）
  ['div.maskDiv.coursenoticepop', '.coursenoticepop', '.maskDiv', '.layui-layer-shade', '.layui-layer',
   '.popup-mask', '.dialog-mask', '.ant-modal-wrap'].forEach(sel => {
    document.querySelectorAll(sel).forEach(box => {
      const btn = box.querySelector('.close, .pop-close, a.close, .icon_close, [class*=close], [class*=Close]');
      if (btn) { try { btn.click(); closed++; } catch (e) {} }
      try { box.style.display = 'none'; closed++; } catch (e) {}
    });
  });
  // 2) 文本型确认按钮
  Array.from(document.querySelectorAll('a, button, div, span')).forEach(e => {
    const t = (e.innerText || '').trim();
    if (t.length <= 8 && /^(我知道了|知道了|确定|关闭|不再提示|我已知晓)$/.test(t) && e.offsetParent !== null) {
      try { e.click(); closed++; } catch (x) {}
    }
  });
  return closed;
})()"""


def dismiss_popups(page) -> int:
    """关掉课程公告/遮罩弹层，返回处理次数。"""
    total = 0
    for fr in page.frames:
        try:
            total += int(fr.evaluate(JS_DISMISS) or 0)
        except Exception:  # noqa: BLE001
            continue
    if total:
        page.wait_for_timeout(600)
    return total

# 有些课程进的是"任务点列表"页，需要点"视频"标签才开始播放
JS_OPEN_VIDEO_TAB = """(() => {
  const words = ['视频', '视频任务点', '查看视频', '视频学习', '开始学习', '继续学习', '播放', '继续学习任务点'];
  const el = Array.from(document.querySelectorAll('a, li, div, span'))
    .filter(e => {
      const t = (e.innerText || '').trim();
      return t.length <= 10 && words.indexOf(t) >= 0 && e.offsetParent !== null;
    })[0];
  if (!el) return false;
  try { el.click(); return true; } catch (e) { return false; }
})()"""


def try_open_media_tab(page) -> bool:
    """在任意 frame 里点一次"视频/播放"入口；成功返回 True。"""
    for fr in page.frames:
        try:
            if fr.evaluate(JS_OPEN_VIDEO_TAB):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def debug_frames(page) -> None:
    """打印一次 frame 概览（--debug 用），定位"没有 video"的原因。"""
    for i, fr in enumerate(page.frames):
        try:
            has = fr.evaluate(JS_HAS_MEDIA)
        except Exception:  # noqa: BLE001
            has = None
        print(f"      [frame {i}] media={str(has):<5} {fr.url[:96]}", flush=True)


def load_driver(rate: float, quiz: str, bank: dict | None) -> str:
    """把用户脚本 + 配置/题库拼成一段 init script（对所有 iframe 生效）。"""
    src = USERSCRIPT.read_text(encoding="utf-8")
    head = (
        "window.__CX_CFG__ = " + json.dumps({"rate": rate, "maxRate": rate, "quiz": quiz},
                                            ensure_ascii=False) + ";\n"
        "window.__CX_BANK__ = " + json.dumps(bank or {}, ensure_ascii=False) + ";\n"
    )
    return head + src


def find_chapter_frame(page, timeout_s: int = 12):
    """章节 iframe：URL 含 studentcourse。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        for fr in page.frames:
            if "studentcourse" in fr.url:
                return fr
        page.wait_for_timeout(1200)
    return None


def open_chapters(page, course_url: str):
    page.goto(course_url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    dismiss_popups(page)          # 课程公告弹层会挡住"章节"标签与条目点击
    for sel in ["span.nav_content:has-text('章节')", "text=章节", "li:has-text('章节')"]:
        try:
            loc = page.locator(sel).first
            if loc.count():
                loc.click(timeout=4000, force=True)
                break
        except Exception:  # noqa: BLE001
            continue
    frame = find_chapter_frame(page)
    if frame:
        frame.wait_for_timeout(1500)
        dismiss_popups(page)
    return frame


KIND_RANK = {"video": 4, "pdf": 3, "doc": 3, "audio": 2, "page": 1}


def read_state(page) -> dict | None:
    """在所有 frame 里读 __CX_STATE__：video > 文档 > audio > 普通页。

    同一知识点里常同时存在 video 与装饰性 audio（提示音），audio 的 note 会覆盖视频进度，
    所以按类型打分取最优，同分再比 updated。
    """
    best = None
    best_key = (-1, -1)
    for fr in page.frames:
        try:
            st = fr.evaluate(JS_STATE)
        except Exception:  # noqa: BLE001
            continue
        if not st:
            continue
        rank = KIND_RANK.get(st.get("kind"), 0)
        key = (rank, st.get("updated", 0))
        if key > best_key:
            best, best_key = st, key
    return best


def fmt_clock(seconds: float) -> str:
    seconds = int(seconds or 0)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def wait_item(page, budget_s: int, item_label: str, debug: bool = False,
              max_budget: int = 2700) -> tuple[dict | None, str]:
    """等一个任务点完成。

    预算按视频时长动态延长：进度条上限 = duration*1.15 + 150 秒（不超过 max_budget）。
    固定预算会砍掉长视频（实测 21:41 的视频在 900s 处被截断）。
    """
    t0 = time.time()
    deadline = t0 + budget_s
    last_log = 0.0
    st = None
    probed_tab = False
    debugged = False
    while time.time() < deadline:
        st = read_state(page)
        now = time.time()
        if st and st.get("done"):
            return st, "done"
        # 空转保护：90 秒内既没有媒体也没有文档状态 -> 这个任务点不是视频/文档（多半是测验或未知页）
        if now - t0 > 90 and not (st and (st.get("duration") or st.get("kind") in ("pdf", "doc"))):
            return st, "no-progress"
        if st and st.get("duration"):
            need = (st["duration"] - (st.get("current") or 0)) * 1.15 + 150
            deadline = min(max(deadline, t0 + need), t0 + max_budget)
        # 前 20 秒内没看到媒体元素：试着点"视频/播放"入口（列表页型知识点）
        if not probed_tab and now - t0 > 8 and (not st or st.get("kind") == "page"):
            probed_tab = True
            if try_open_media_tab(page):
                print("      [提示] 已点击\"视频/播放\"入口", flush=True)
        if debug and not debugged and now - t0 > 6:
            debugged = True
            debug_frames(page)
        if now - last_log >= 20:
            last_log = now
            if st and st.get("duration"):
                pct = min(100, round(100 * (st.get("current") or 0) / st["duration"]))
                remain = max(0, round((deadline - now) / 60, 1))
                print(f"      ... {item_label} {st['kind']} "
                      f"{fmt_clock(st.get('current'))}/{fmt_clock(st['duration'])} ({pct}%) "
                      f"x{st.get('rate')} quiz={st.get('quizAnswered', 0)} 剩余预算{remain}min", flush=True)
            elif st:
                print(f"      ... {item_label} {st.get('kind')} {st.get('note', '')[:40]}", flush=True)
            else:
                print(f"      ... {item_label} 等待播放器就绪", flush=True)
        time.sleep(4)
    return st, "timeout"


JS_CLICK_ITEM = """((idx) => {
  const els = Array.from(document.querySelectorAll('div.chapter_item[id^="cur"]'));
  const el = els[idx];
  if (!el) return {ok: false, reason: 'not-found', total: els.length};
  try { el.scrollIntoView({block: 'center'}); } catch (e) {}
  try { el.click(); } catch (e) { return {ok: false, reason: 'click-error:' + e.message}; }
  return {ok: true, reason: '', onclick: (el.getAttribute('onclick') || '').slice(0, 60)};
})"""

# 用 knowledgeId 定位（点击会重建章节 iframe，index 会漂移，id 稳定）
JS_CLICK_KID = """((kid) => {
  const el = document.querySelector('div.chapter_item[id="cur' + kid + '"]');
  if (!el) return {ok: false, reason: 'not-found'};
  try { el.scrollIntoView({block: 'center'}); } catch (e) {}
  try { el.click(); } catch (e) { return {ok: false, reason: 'click-error:' + e.message}; }
  return {ok: true, reason: '', onclick: (el.getAttribute('onclick') || '').slice(0, 60)};
})"""


def ensure_chapter_frame(page, course_url: str):
    """拿可用的章节 iframe。点击知识点后整页会导航，旧 Frame 引用会 detached，必须重新取。"""
    fr = find_chapter_frame(page, timeout_s=6)
    if fr is not None:
        try:
            if fr.evaluate("() => document.querySelectorAll('div.chapter_item[id^=cur]').length"):
                return fr
        except Exception:  # noqa: BLE001
            pass
    return open_chapters(page, course_url)


def click_item(frame, index: int, knowledge_id: str = "") -> tuple[bool, str]:
    """点击知识点：优先按 knowledgeId 定位，失败退回 index；都失败时关弹层重试。"""
    page = frame.page
    sel = f'div.chapter_item[id="cur{knowledge_id}"]' if knowledge_id else 'div.chapter_item[id^="cur"]'
    nth = 0 if knowledge_id else index - 1
    reason = ""
    try:
        item = frame.locator(sel).nth(nth)
        if item.count():
            item.scroll_into_view_if_needed(timeout=4000)
            item.click(timeout=6000, force=True)
            return True, "playwright"
    except Exception as exc:  # noqa: BLE001
        reason = f"playwright:{str(exc)[:40]}"
        # 公告弹层遮挡 -> 关掉再试
        if dismiss_popups(page):
            try:
                frame.locator(sel).nth(nth).click(timeout=6000, force=True)
                return True, "playwright(after-dismiss)"
            except Exception:  # noqa: BLE001
                pass
    else:
        reason = "playwright:no-element"
    try:
        if knowledge_id:
            res = frame.evaluate(JS_CLICK_KID, knowledge_id)
        else:
            res = frame.evaluate(JS_CLICK_ITEM, index - 1)
        if res.get("ok"):
            return True, f"js:{res.get('onclick', '')[:30]}"
        return False, f"js:{res.get('reason')}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{reason} | js:{str(exc)[:50]}"


def run_tasks(page, label: str, args, budget_end: float) -> tuple[list[dict], bool]:
    """遍历当前知识点的所有任务点（视频 / 文档 / 章节测验）。

    任务点 tab 在 stu 页（主文档），onclick=changeDisplayContent(序号,...)，序号从 1 起。
    第 1 个任务点在进入时已默认打开，无需点击。
    """
    page.wait_for_timeout(2500)
    tabs = read_tabs(page)
    if not tabs:
        tabs = [{"label": "默认任务点", "onclick": ""}]
    results: list[dict] = []
    any_done = False
    for i, tab in enumerate(tabs):
        tlabel = (tab.get("label") or f"任务点{i + 1}").strip()
        if i > 0:
            ok, info = click_tab(page, i)
            if not ok:
                print(f"    [任务点] {tlabel} -> tab 切换失败 {info}")
                results.append({"task": tlabel, "result": "tab-click-failed", "note": info})
                continue
            page.wait_for_timeout(3500)
        ttype = wait_task_type(page)
        if ttype == "quiz":
            if args.auto_submit:
                ok, info = handle_quiz(page, args, tlabel)
                print(f"    [任务点] {tlabel} -> quiz 自动提交：{info}")
                results.append({"task": tlabel, "result": "quiz-submitted" if ok else "quiz-skipped",
                                "note": info})
                if ok:
                    any_done = True
            else:
                note = "章节测验需作答；未开 --auto-submit，保持不提交"
                print(f"    [任务点] {tlabel} -> quiz（跳过）")
                results.append({"task": tlabel, "result": "skipped-quiz", "note": note})
            continue
        budget = int(max(120, min(args.item_timeout, max(120, budget_end - time.time()))))
        st, res = wait_item(page, budget, f"{label}/{tlabel}", debug=args.debug,
                            max_budget=max(args.item_timeout, 2700))
        print(f"    [任务点] {tlabel} -> {res} kind={(st or {}).get('kind')} "
              f"{(st or {}).get('note', '')[:30]}")
        results.append({"task": tlabel, "result": res, "state": st})
        if res == "done":
            any_done = True
    return results, any_done


# ---------------------------------------------------------------- 测验自动提交
JS_QUIZ_PROGRESS = """(() => {
  const answered = document.querySelectorAll(
    'input[type=radio]:checked, input[type=checkbox]:checked, .check_answer, .answerBg[aria-checked=true]').length;
  const questions = document.querySelectorAll('div.questionLi, div.singleQuesId, div.TiMu').length;
  const body = (document.body.innerText || '');
  const submitted = /已提交|提交成功|待批阅|得分[:：]|本次成绩/.test(body);
  return {answered: answered, questions: questions, submitted: submitted};
})()"""

JS_CLICK_SUBMIT = """(() => {
  const el = Array.from(document.querySelectorAll('a, button, div, span'))
    .filter(e => /^(提交|交卷|提交测验|提交作业)$/.test(((e.innerText || '') + '').trim())
                 && e.offsetParent !== null)[0];
  if (!el) return false;
  try { el.scrollIntoView({block: 'center'}); } catch (e) {}
  el.click();
  return true;
})()"""


def find_quiz_frame(page):
    import re as _re
    for fr in page.frames:
        if _re.search(r"(work|exam)/(doHomeWorkNew|dowork|exam|preview)", fr.url):
            return fr
    return None


def handle_quiz(page, args, tlabel: str) -> tuple[bool, str]:
    """等插件把题答完 -> 校验答题比例 -> 点提交 -> 确认 -> 核验结果。"""
    fr = find_quiz_frame(page)
    if fr is None:
        return False, "未找到测验 frame"
    deadline = time.time() + args.quiz_wait
    prog = None
    last_print = 0.0
    while time.time() < deadline:
        try:
            prog = fr.evaluate(JS_QUIZ_PROGRESS)
        except Exception:  # noqa: BLE001
            prog = None
        if prog:
            if prog.get("submitted"):
                return True, "已是提交态"
            if prog["questions"] and prog["answered"] >= max(1, int(prog["questions"] * args.quiz_min_ratio)):
                break
        if time.time() - last_print > 15:
            last_print = time.time()
            if prog:
                print(f"      ... 等待答题 {prog['answered']}/{prog['questions']}", flush=True)
        time.sleep(3)

    if not prog:
        return False, "读取测验状态失败"
    ratio = (prog["answered"] / prog["questions"]) if prog["questions"] else 0
    if ratio < args.quiz_min_ratio:
        return False, f"答题不足 {prog['answered']}/{prog['questions']}（{ratio:.0%}），未提交"

    if not fr.evaluate(JS_CLICK_SUBMIT):
        return False, "没找到提交按钮"
    page.wait_for_timeout(2500)
    # 确认弹窗
    for _ in range(2):
        for cand in ("确定", "确认", "提交", "是"):
            try:
                if fr.evaluate("""((t) => {
                  const el = Array.from(document.querySelectorAll('a, button, div, span'))
                    .filter(e => ((e.innerText||'').trim() === t) && e.offsetParent !== null)[0];
                  if (!el) return false;
                  el.click(); return true;
                })""", cand):
                    break
            except Exception:  # noqa: BLE001
                continue
        page.wait_for_timeout(2000)
    page.wait_for_timeout(2500)
    try:
        after = fr.evaluate(JS_QUIZ_PROGRESS)
    except Exception:  # noqa: BLE001
        after = {}
    if after.get("submitted"):
        return True, f"已提交（答 {prog['answered']}/{prog['questions']}）"
    # 提交后页面可能整页刷新/跳回 stu，frame 会 detached：退到整页文本判断
    try:
        fr2 = find_quiz_frame(page) or fr
        after2 = fr2.evaluate(JS_QUIZ_PROGRESS)
        if after2.get("submitted"):
            return True, f"已提交（刷新后确认，答 {prog['answered']}/{prog['questions']}）"
    except Exception:  # noqa: BLE001
        pass
    try:
        body = page.evaluate("() => (document.body ? document.body.innerText : '')")
        if re.search(r"已提交|待批阅|提交成功|本次成绩|得分[:：]", body or ""):
            return True, f"已提交（页面提示确认，答 {prog['answered']}/{prog['questions']}）"
    except Exception:  # noqa: BLE001
        pass
    return False, f"提交后未检测到已交状态（答 {prog['answered']}/{prog['questions']}）"


TM_ID = "iikmkjmpaadaobahmlepeloendndfphd"


def _find_tampermonkey() -> Path | None:
    """在 Edge/Chrome 的默认扩展目录里找 Tampermonkey（跨平台）。"""
    local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    bases = [
        Path(local) / "Microsoft/Edge/User Data/Default/Extensions" / TM_ID,
        Path(local) / "Google/Chrome/User Data/Default/Extensions" / TM_ID,
        Path.home() / "Library/Application Support/Google/Chrome/Default/Extensions" / TM_ID,
        Path.home() / ".config/google-chrome/Default/Extensions" / TM_ID,
    ]
    for base in bases:
        if base.exists():
            vers = sorted([p for p in base.iterdir() if p.is_dir()])
            if vers:
                return vers[-1]
    return None


def resolve_extensions(args) -> list[str]:
    """要加载的扩展路径：--load-extension 指定 + --load-tampermonkey 自动探测。"""
    exts = []
    for e in (args.load_extension or []):
        p = Path(e)
        if p.exists():
            exts.append(str(p))
        else:
            print(f"[警告] 扩展目录不存在：{e}")
    if args.load_tampermonkey:
        tm = _find_tampermonkey()
        if tm:
            exts.append(str(tm))
            print(f"[扩展] Tampermonkey {tm.parent.name}")
        else:
            print("[警告] 没找到已安装的 Tampermonkey（Edge/Chrome 扩展目录）")
    return exts


def wait_manual_login(page, timeout_s: int = 300) -> bool:
    """用 --profile --login 首次登录：轮询到不再停在 passport 页为止（需 --headed）。"""
    t0 = time.time()
    last = 0.0
    while time.time() - t0 < timeout_s:
        try:
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception:  # noqa: BLE001
            pass
        url = (page.url or "").lower()
        if "passport" not in url and "login" not in url:
            print("[登录] 已登录，继续", flush=True)
            return True
        if time.time() - last > 20:
            last = time.time()
            print("      ... 请在浏览器窗口里完成登录（含验证码）", flush=True)
        page.wait_for_timeout(3000)
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="注入式刷课（userscript 驱动，省 token）")
    ap.add_argument("--course", default="", help="课程名关键词")
    ap.add_argument("--url", default="", help="课程页 URL（跳过课程列表）")
    ap.add_argument("--max-items", type=int, default=3, help="最多跑几个任务点（默认 3）")
    ap.add_argument("--skip", type=int, default=0, help="跳过前 N 个条目")
    ap.add_argument("--minutes", type=int, default=30, help="总时间预算（分钟）")
    ap.add_argument("--item-timeout", type=int, default=1800, help="单个任务点基础超时（秒，长视频会按时长自动延长到 2700）")
    ap.add_argument("--rate", type=float, default=2.0, help="目标倍速（站点会截断）")
    ap.add_argument("--quiz", default="first", choices=["first", "bank", "longest"], help="弹题策略")
    ap.add_argument("--bank", default="", help="题库 JSON（{题干:答案}），配合 --quiz bank")
    ap.add_argument("--dry-run", action="store_true", help="只列章节与任务点，不动页面")
    ap.add_argument("--force", action="store_true", help="重跑 state/progress.json 里已完成的点")
    ap.add_argument("--debug", action="store_true", help="打印 frame/媒体元素诊断（定位没视频的原因）")
    ap.add_argument("--profile", default="", help="浏览器用户目录（持久化，可复用已登录态与扩展）")
    ap.add_argument("--load-extension", action="append", metavar="DIR", help="加载扩展目录（可多次）")
    ap.add_argument("--load-tampermonkey", action="store_true", help="自动加载 Edge 里的 Tampermonkey")
    ap.add_argument("--auto-submit", action="store_true",
                    help="章节测验：等答题（插件/题库）达到比例后自动提交")
    ap.add_argument("--quiz-wait", type=int, default=90, help="等待答题的秒数（默认 90）")
    ap.add_argument("--quiz-min-ratio", type=float, default=0.8,
                    help="答题比例达到多少才提交（默认 0.8，避免交空卷）")
    ap.add_argument("--login", action="store_true",
                    help="用 --profile 时先打开登录页等人工登录（首次用新 profile）")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    args = ap.parse_args()

    if not args.profile and not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}（或改用 --profile 复用浏览器登录态）", file=sys.stderr)
        return 1
    if not USERSCRIPT.exists():
        print(f"[错误] 缺少用户脚本：{USERSCRIPT}", file=sys.stderr)
        return 1
    age = (datetime.now() - datetime.fromtimestamp(STORAGE_STATE.stat().st_mtime)).days \
        if STORAGE_STATE.exists() else 999
    if not args.profile and age > STALE_STATE_DAYS:
        print(f"[警告] 登录态已 {age} 天，可能过期", file=sys.stderr)

    bank = {}
    if args.bank:
        p = Path(args.bank)
        if p.exists():
            bank = json.loads(p.read_text(encoding="utf-8"))
        else:
            print(f"[警告] 题库文件不存在：{p}")

    driver = load_driver(args.rate, args.quiz, bank)
    started = datetime.now()
    report = {"started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
              "course": args.course or args.url, "rate": args.rate, "quiz": args.quiz,
              "dry_run": args.dry_run, "items": [], "totals": {}}

    with sync_playwright() as p:
        ext_paths = resolve_extensions(args) if args.profile else []
        if args.profile:
            pwargs = ["--start-minimized", "--window-position=-32000,-32000"]
            if ext_paths:
                joined = ",".join(ext_paths)
                pwargs += [f"--disable-extensions-except={joined}", f"--load-extension={joined}"]
            Path(args.profile).mkdir(parents=True, exist_ok=True)
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=args.profile, channel=BROWSER_CHANNEL,
                headless=not args.headed, viewport={"width": 1400, "height": 950}, args=pwargs)
            browser = ctx.browser
            ctx.add_init_script(driver)
            page = ctx.new_page()
            print(f"[profile] {args.profile}；扩展 {len(ext_paths)} 个；"
                  f"headless={not args.headed}")
        else:
            browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed)
            ctx = browser.new_context(storage_state=str(STORAGE_STATE),
                                      viewport={"width": 1400, "height": 950})
            ctx.add_init_script(driver)   # 关键：对所有新 frame 生效，无需逐帧注入
            page = ctx.new_page()
        try:
            course_url = args.url
            if args.profile and args.login:
                if not wait_manual_login(page):
                    print("[失败] 300 秒内未完成登录（headless 下无法登录，请加 --headed）")
                    browser.close()
                    return 3
            if not course_url:
                page.goto(HOME_URL, wait_until="domcontentloaded", timeout=40000)
                page.wait_for_timeout(1500)
                menu = get_course_menu_url(page)
                if not menu:
                    raise LoginExpiredError("未拿到课程菜单，登录态可能失效")
                page.goto(menu, wait_until="domcontentloaded", timeout=40000)
                page.wait_for_timeout(3000)
                courses = extract_active_courses(page)
                hit = [c for c in courses if args.course in c["name"]] if args.course else courses
                if not hit:
                    print(f"[失败] 没匹配到课程：{args.course}")
                    browser.close()
                    return 2
                course_url = hit[0]["url"]
                report["course"] = hit[0]["name"]
                print(f"[课程] {hit[0]['name']}")

            frame = open_chapters(page, course_url)
            if frame is None:
                print("[失败] 没进入章节 iframe（studentcourse）")
                browser.close()
                return 2
            items = frame.evaluate(JS_LIST_ITEMS)
            print(f"[章节] 发现 {len(items)} 个知识点条目")
            report["items_total"] = len(items)

            selected = items[args.skip: args.skip + args.max_items]

            # 断点续跑：上次已完成的知识点直接跳过（--force 可重跑）
            resume = load_resume()
            if not args.force:
                already = [it for it in selected if it["knowledge_id"] in resume]
                if already:
                    print(f"[续跑] 跳过 {len(already)} 个已完成知识点（--force 重跑）")
                    selected = [it for it in selected if it["knowledge_id"] not in resume]

            for it in selected:
                print(f"  - [{it['index']}] {it['chapter']} {it['name']} "
                      f"({it['points'] if it['points'] is not None else '?'} 任务点)")

            if args.dry_run:
                report["items"] = selected
                browser.close()
                REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"[dry-run] 清单已写入 {REPORT}")
                return 0

            budget_end = time.time() + args.minutes * 60
            for it in selected:
                if time.time() > budget_end:
                    print("[预算] 时间预算用尽，提前结束")
                    break
                label = f"{it['chapter']} {it['name'][:18]}"
                print(f"\n[开始] [{it['index']}] {label}", flush=True)
                t0 = time.time()
                # 每次重新取章节 iframe：点击知识点会让整页导航，旧 Frame 会 detached
                frame = ensure_chapter_frame(page, course_url)
                ok, how = click_item(frame, it["index"], it["knowledge_id"])
                if not ok:
                    print(f"  [重试] {how} -> 重新加载章节页", flush=True)
                    frame = open_chapters(page, course_url)
                    ok, how = click_item(frame, it["index"], it["knowledge_id"])
                if not ok:
                    print(f"  [失败] 点击知识点失败：{how}")
                    report["items"].append({**it, "result": "click-failed", "seconds": 0, "note": how})
                    continue
                print(f"  [点击] {how}")
                t0 = time.time()
                task_results, any_done = run_tasks(page, label, args, budget_end)
                elapsed = round(time.time() - t0, 1)
                done_tasks = [t["task"] for t in task_results if t["result"] == "done"]
                skipped = [t["task"] for t in task_results if str(t["result"]).startswith("skipped")]
                print(f"[结束] {label} -> 完成任务点 {done_tasks or '无'} "
                      f"{'；跳过 ' + str(skipped) if skipped else ''} 用时 {elapsed}s")
                SHOTS.mkdir(parents=True, exist_ok=True)
                shot = SHOTS / f"progress_{it['index']}_{datetime.now():%H%M%S}.png"
                try:
                    page.screenshot(path=str(shot))
                except Exception:  # noqa: BLE001
                    shot = None
                first_state = next((t.get("state") for t in task_results if t.get("state")), None)
                report["items"].append({**it, "result": "done" if any_done else "timeout",
                                        "seconds": elapsed, "tasks": task_results,
                                        "state": first_state,
                                        "shot": str(shot) if shot else ""})
                if any_done:
                    resume[it["knowledge_id"]] = {
                        "done_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "name": it.get("name", ""),
                        "tasks": done_tasks,
                        "skipped": skipped,
                        "seconds": elapsed,
                    }
                    save_resume(resume)
        except LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            print("NEED_RELOGIN", file=sys.stderr)
            browser.close()
            return 3
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] {exc}", file=sys.stderr)
            browser.close()
            return 2
        browser.close()

    done = sum(1 for x in report["items"] if x.get("result") == "done")
    report["totals"] = {"ran": len(report["items"]), "done": done,
                        "timeout": sum(1 for x in report["items"] if x.get("result") == "timeout"),
                        "seconds": round((datetime.now() - started).total_seconds(), 1)}
    report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[完成] {report['totals']['ran']} 个任务点，完成 {done}，"
          f"超时 {report['totals']['timeout']}，用时 {report['totals']['seconds']}s -> {REPORT}")
    return 0 if done or not report["items"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
