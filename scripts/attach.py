"""托管第三方油猴脚本（整份注入，不裁剪）：本项目只补"自动化完成"这一层。

分工（这是本文件存在的全部理由）：
    第三方脚本（userscripts/xuexitong-autostudy.user.js，整份原样）
        - 视频/音频原速连播、自动切章
        - 字体加密解密（Canvas 字形对比）
        - 章节测验 AI 作答 + 正确率达标自动提交
        - 视频弹题自动作答
    attach.py（本文件）
        - 无人值守：Playwright 起浏览器、注入 GM shim、把脚本原样跑起来
        - 配置下发：预置 cxConfig（原速 1x、上报地址、可选 AI Key）
        - 状态回收：起本地 /report 服务，接收脚本快照，打印进度、写报告
        - 断点与收尾：记录完成情况、截图、超时退出

用法：
    python attach.py --course "课程名关键词" --minutes 120
    python attach.py --course "课程名关键词" --ai-key sk-xxx --ai-model deepseek-chat --minutes 180
    python attach.py --url "<课程页URL>" --headed --speed 1

产物：output/attach_report.json、output/attach_reports.jsonl、output/shots/attach_*.png
退出码：0 正常收尾；1 缺登录态/脚本；2 运行错误；3 登录失效
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

from config import BROWSER_CHANNEL, HOME_URL, OUTPUT_DIR, STATE_DIR, STORAGE_STATE
from scan import LoginExpiredError, extract_active_courses, get_course_menu_url

HERE = Path(__file__).resolve().parent
USERSCRIPT = HERE / "userscripts" / "xuexitong-autostudy.user.js"
GM_SHIM = HERE / "userscripts" / "gm_shim.js"
REPORT_JSONL = OUTPUT_DIR / "attach_reports.jsonl"
REPORT_JSON = OUTPUT_DIR / "attach_report.json"
SHOTS = OUTPUT_DIR / "shots"
RESUME = STATE_DIR / "attach_resume.json"

SNAPSHOTS: list[dict] = []
SNAPSHOT_LOCK = threading.Lock()


class ReportHandler(BaseHTTPRequestHandler):
    """接收脚本 pushReport() 发来的状态快照。

    页面在 *.chaoxing.com，上报到 127.0.0.1 属跨域 POST（application/json 会触发预检），
    所以必须实现 OPTIONS 并回 CORS 头，否则浏览器直接拦掉、只留下一条 Established 连接。
    """

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # 公网页面(https://*.chaoxing.com)访问 127.0.0.1 属 Private Network Access，
        # 预检必须显式放行，否则浏览器报 "blocked by CORS policy: Permission was denied"
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):  # noqa: N802
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8", "replace") or "{}")
            with SNAPSHOT_LOCK:
                SNAPSHOTS.append(data)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self._cors()
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except Exception:  # noqa: BLE001
            self.send_response(500)
            self._cors()
            self.end_headers()

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self._cors()
        self.end_headers()
        with SNAPSHOT_LOCK:
            last = SNAPSHOTS[-1] if SNAPSHOTS else None
            self.wfile.write(json.dumps({"snapshots": len(SNAPSHOTS), "last": last},
                                        ensure_ascii=False).encode())

    def log_message(self, *args):  # 静默
        return


CHROME_ARGS = [
    # 允许 https 页面访问 127.0.0.1（脚本状态上报走本地回环）
    "--disable-features=PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests",
    "--unsafely-treat-insecure-origin-as-secure=http://127.0.0.1:8790,http://127.0.0.1:8791",
]


def start_report_server(port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), ReportHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def build_init_script(speed: float, port: int, ai_key: str, ai_model: str,
                      min_accuracy: float) -> str:
    """GM shim + 预置 cxConfig + 延迟到 DOMContentLoaded 再原样执行 userscript。"""
    shim = GM_SHIM.read_text(encoding="utf-8")
    body = USERSCRIPT.read_text(encoding="utf-8")
    cfg = {
        "speed": speed,               # 1 = 原速
        "autoVideo": True, "autoAudio": True,
        "autoWork": True, "autoSubmit": True,
        # 关掉脚本自带的切章：跨章节推进由 attach.py 的队列负责，避免两边同时跳导致重复/跳节
        "autoJump": False,
        "minAccuracy": min_accuracy,
        "aiEnabled": bool(ai_key),
        "aiKey": ai_key,
        "aiModel": ai_model or "deepseek-chat",
        "aiUrl": "https://api.deepseek.com/v1/chat/completions",
        "useTiku": False,
        "reportUrl": f"http://127.0.0.1:{port}/report",
        "dailyLimitMinutes": 0,
        "deliberateErrorRate": 0,
        "answerIntervalMin": 0, "answerIntervalMax": 0,
        "submitDelayMin": 0, "submitDelayMax": 0,
        "quizDelayMin": 0, "quizDelayMax": 0,
    }
    launcher = """
(function () {
  try {
    localStorage.setItem('GM_cxConfig', %s);
    localStorage.setItem('GM_cxMigV105', 'true');
  } catch (e) {}
  if (window.top !== window) return;            // 对应 @noframes
  if (window.__CX_US_LOADED__) return;
  window.__CX_US_LOADED__ = true;
  var src = %s;
  function boot() {
    try { (0, eval)(src); }
    catch (e) { console.error('[attach] userscript 执行失败', e && e.message); }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else { boot(); }
})();
""" % (json.dumps(json.dumps(cfg, ensure_ascii=False), ensure_ascii=False), json.dumps(body))
    return shim + "\n" + launcher


def latest_snapshot() -> dict | None:
    with SNAPSHOT_LOCK:
        return SNAPSHOTS[-1] if SNAPSHOTS else None


JS_PANEL = """() => {
  const p = document.getElementById('cx-panel');
  const st = document.getElementById('cxStatus');
  const logs = document.getElementById('cxLogs');
  const v = document.querySelector('video');
  return {
    panel: !!p,
    status: st ? (st.textContent || '').trim() : '',
    logs: logs ? (logs.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean).slice(-6) : [],
    video: v ? {
      cur: Math.round(v.currentTime || 0),
      dur: Math.round(v.duration || 0),
      paused: !!v.paused, rate: v.playbackRate, muted: v.muted
    } : null
  };
}"""

JS_FORCE_START = """(() => {
  const btn = document.getElementById('cxRunBtn');
  if (!btn) return 'no-btn';
  ['mousedown', 'mouseup', 'click'].forEach(type => {
    btn.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window }));
  });
  return 'clicked';
})()"""


def read_panel(page) -> dict:
    try:
        return page.evaluate(JS_PANEL) or {}
    except Exception:  # noqa: BLE001
        return {}


def click_start(page) -> str:
    """点脚本面板的 ▶ 启动挂机，并确认状态真的从"待机"变了。"""
    for _ in range(24):
        info = read_panel(page)
        if info.get("panel"):
            status = info.get("status") or ""
            if any(k in status for k in ("待机", "已暂停", "已停止")):
                try:
                    page.evaluate(JS_FORCE_START)
                except Exception:  # noqa: BLE001
                    pass
                page.wait_for_timeout(2500)
                info = read_panel(page)
                status = info.get("status") or status
            return status.strip() or "已启动"
        page.wait_for_timeout(1500)
    return ""


def goto_course(page, args) -> str | None:
    if args.url:
        return args.url
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=40000)
    page.wait_for_timeout(1500)
    menu = get_course_menu_url(page)
    if not menu:
        raise LoginExpiredError("未拿到课程菜单入口")
    page.goto(menu, wait_until="domcontentloaded", timeout=40000)
    page.wait_for_timeout(3000)
    courses = extract_active_courses(page)
    hit = [c for c in courses if args.course in c["name"]] if args.course else courses
    if not hit:
        print(f"[失败] 没匹配到课程：{args.course}")
        return None
    print(f"[课程] {hit[0]['name']}")
    return hit[0]["url"]


def summarize(snap: dict) -> str:
    v = snap.get("video") or {}
    quiz = snap.get("quiz") or {}
    parts = [
        f"status={snap.get('status') or '-'}",
    ]
    if v:
        cur, dur = v.get("cur"), v.get("dur")
        pct = f"{round(100 * cur / dur)}%" if cur and dur else "-"
        parts.append(f"video={cur}/{dur}({pct}) x{v.get('rate')} paused={v.get('paused')}")
    if quiz:
        keys = [k for k in ("TiMu", "questionLi", "iframe") if quiz.get(k)]
        if keys:
            parts.append("quiz:" + ",".join(f"{k}={quiz[k]}" for k in keys))
    js = snap.get("jobsOld") or {}
    if js:
        parts.append(f"jobs={js.get('finished')}/{js.get('total')}")
    logs = snap.get("logs") or snap.get("recentLogs") or []
    if logs:
        parts.append("last=" + str(logs[-1])[:60])
    return " | ".join(parts)


JS_JOBS = """() => {
  const js = Array.from(document.querySelectorAll('.ans-job-icon'));
  const v = document.querySelector('video');
  return {
    total: js.length,
    finished: js.filter(e => e.classList.contains('ans-job-finished')).length,
    video: v ? {cur: Math.round(v.currentTime || 0), dur: Math.round(v.duration || 0),
                paused: !!v.paused, rate: v.playbackRate} : null
  };
}"""


def jobs_state(page) -> dict:
    """任务点在 knowledge/cards 这个子 frame 里，必须跨 frame 汇总。"""
    best = {"total": 0, "finished": 0, "video": None}
    for fr in page.frames:
        try:
            st = fr.evaluate(JS_JOBS) or {}
        except Exception:  # noqa: BLE001
            continue
        if st.get("total", 0) > best.get("total", 0):
            best["total"] = st["total"]
            best["finished"] = st.get("finished", 0)
        if st.get("video") and not best.get("video"):
            best["video"] = st["video"]
    return best


def lesson_finished(page) -> bool:
    """该节完成判定：有任务点时全绿；纯视频时视频播到末尾。"""
    st = jobs_state(page)
    if st.get("total"):
        return st["finished"] >= st["total"]
    v = st.get("video") or {}
    if v.get("dur"):
        return v["cur"] >= v["dur"] - 3
    return False


JS_ENTER_STUDY = """(() => {
  const words = ['继续学习', '开始学习', '课程视频', '学习内容', '继续上次学习'];
  const el = Array.from(document.querySelectorAll('a, button, div, span'))
    .filter(e => {
      const t = (e.innerText || '').trim();
      return t.length <= 8 && words.indexOf(t) >= 0 && e.offsetParent !== null;
    })[0];
  if (!el) return '';
  try { el.click(); return (el.innerText || '').trim(); } catch (e) { return ''; }
})()"""


def open_lesson(page, course_url: str, it: dict):
    """进入某一节：回课程页 -> 章节 iframe -> 点该知识点条目 ->（若落到 stu 外壳）再点进学习页。

    不能直接 goto studentstudy：那样任务点 iframe 不会加载，脚本会"扫描不到任务点"直接暂停。
    点击可能在新标签打开，返回实际应操作的 page。
    """
    import progress as prog_mod
    page.goto(course_url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    frame = prog_mod.ensure_chapter_frame(page, course_url)
    if frame is None:
        return "no-chapter-frame", page
    before = len(page.context.pages)
    ok, how = prog_mod.click_item(frame, it["index"], it["knowledge_id"])
    page.wait_for_timeout(6000)
    pages = page.context.pages
    if len(pages) > before:
        page = pages[-1]
        page.wait_for_timeout(3500)

    # 落到 mooc2-ans/mycourse/stu 外壳时，再点一次"继续学习/课程视频"进 studentstudy
    for _ in range(3):
        if "/mycourse/stu" not in page.url:
            break
        entered = ""
        try:
            entered = page.evaluate(JS_ENTER_STUDY) or ""
        except Exception:  # noqa: BLE001
            entered = ""
        page.wait_for_timeout(4000)
        if entered:
            print(f"      [进入学习页] 点击「{entered}」-> {page.url[:80]}", flush=True)
    return (how if ok else f"click-failed:{how}"), page


def run_lesson(page, course_url: str, it: dict, budget_s: int, label: str, log_every: int,
               stagnant_limit: int = 90):
    """进入单节 -> 启动脚本挂机 -> 等该节任务点跑完（跨章节推进由本函数负责）。"""
    how, page = open_lesson(page, course_url, it)
    print(f"  [进入] {how} -> {page.url[:80]}", flush=True)
    status = click_start(page)
    print(f"  [启动] 面板={status or '未出现'}", flush=True)
    if not status:
        return "no-panel", {}, page
    t0 = time.time()
    last_log = 0.0
    last = {}
    best_progress = -1
    stagnant_since = time.time()
    while time.time() - t0 < budget_s:
        last = jobs_state(page)
        info = read_panel(page)
        v = last.get("video") or info.get("video") or {}
        # 进度指纹：任务点完成数 + 视频当前秒数，长时间不变视为本节无法推进（测验/无 AI Key 等）
        sig = (last.get("finished", 0), v.get("cur") if v.get("dur") else 0)
        if sig[0] > best_progress or (sig[1] or 0) > (best_progress if best_progress > 0 else 0):
            best_progress = max(sig[0], sig[1] or 0)
            stagnant_since = time.time()
        if time.time() - last_log >= log_every:
            last_log = time.time()
            line = f"  [进度] {label[:18]}"
            if last.get("total"):
                line += f" 任务点={last.get('finished')}/{last.get('total')}"
            if v.get("dur"):
                pct = round(100 * v["cur"] / v["dur"])
                line += f" video={v['cur']}/{v['dur']}({pct}%) x{v.get('rate')}"
            if not last.get("total") and not v.get("dur"):
                line += " (本节没有可播放的媒体/任务点标记)"
            print(line, flush=True)
            for lg in (info.get("logs") or [])[-2:]:
                print(f"      · {lg[:100]}", flush=True)
            if any(k in (info.get("status") or "") for k in ("待机", "已停止", "已暂停")):
                print(f"      [重启] {click_start(page)}", flush=True)
        if last.get("total") and last["finished"] >= last["total"]:
            return "done", last, page
        if v.get("dur") and v["cur"] >= v["dur"] - 3:
            return "done", last, page
        # 90 秒毫无进展 -> 本节做不下去了（测验缺 AI Key / 纯阅读 / 已完成），直接跳过
        if time.time() - stagnant_since > stagnant_limit:
            return "no-progress", last, page
        page.wait_for_timeout(5000)
    return "timeout", last, page


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)   # 管道下也能实时看到日志
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="托管第三方学习通脚本（整份注入，只补自动化完成）")
    ap.add_argument("--course", default="", help="课程名关键词")
    ap.add_argument("--url", default="", help="课程页 URL（跳过课程列表）")
    ap.add_argument("--minutes", type=int, default=60, help="托管时长上限（分钟）")
    ap.add_argument("--speed", type=float, default=1.0, help="视频倍速（默认 1 = 原速）")
    ap.add_argument("--ai-key", default="", help="AI Key（不填则测验只解密不答题）")
    ap.add_argument("--ai-model", default="deepseek-chat", help="AI 模型名")
    ap.add_argument("--min-accuracy", type=float, default=0.6, help="测验提交所需正确率")
    ap.add_argument("--report-port", type=int, default=8790, help="本地状态回收端口")
    ap.add_argument("--item-timeout", type=int, default=1800, help="单节超时（秒）")
    ap.add_argument("--skip", type=int, default=0, help="跳过前 N 节")
    ap.add_argument("--stagnant", type=int, default=90, help="单节无进展多少秒就跳过（默认 90）")
    ap.add_argument("--force", action="store_true", help="重跑 state/attach_resume.json 里已完成的节")
    ap.add_argument("--profile", default="", help="浏览器用户目录（复用登录态/扩展）")
    ap.add_argument("--no-inject", action="store_true",
                    help="不注入自带脚本：用于 --profile 里已装真实 Tampermonkey 脚本的场景")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--log-every", type=int, default=20, help="状态打印间隔（秒）")
    args = ap.parse_args()

    if not USERSCRIPT.exists():
        print(f"[错误] 缺少用户脚本：{USERSCRIPT}", file=sys.stderr)
        return 1
    if not GM_SHIM.exists():
        print(f"[错误] 缺少 GM shim：{GM_SHIM}", file=sys.stderr)
        return 1
    if not args.profile and not STORAGE_STATE.exists():
        print(f"[错误] 未找到登录态：{STORAGE_STATE}（或改用 --profile）", file=sys.stderr)
        return 1

    srv = start_report_server(args.report_port)
    print(f"[上报] http://127.0.0.1:{args.report_port}/report（接收脚本状态）")
    init_script = build_init_script(args.speed, args.report_port, args.ai_key,
                                    args.ai_model, args.min_accuracy)
    started = datetime.now()
    report = {"started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
              "course": args.course or args.url, "speed": args.speed,
              "ai_enabled": bool(args.ai_key), "frames": [], "snapshots": 0, "status": ""}

    with sync_playwright() as p:
        if args.profile:
            Path(args.profile).mkdir(parents=True, exist_ok=True)
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=args.profile, channel=BROWSER_CHANNEL,
                headless=not args.headed, viewport={"width": 1400, "height": 950},
                args=CHROME_ARGS + ["--start-minimized", "--window-position=-32000,-32000"])
        else:
            browser = p.chromium.launch(channel=BROWSER_CHANNEL, headless=not args.headed,
                                        args=CHROME_ARGS)
            ctx = browser.new_context(storage_state=str(STORAGE_STATE),
                                      viewport={"width": 1400, "height": 950})
        if not args.no_inject:
            ctx.add_init_script(init_script)
        page = ctx.new_page()
        try:
            course_url = goto_course(page, args)
            if not course_url:
                ctx.close()
                return 2

            # ---------- 1) 取章节队列（跨章节推进由本脚本负责，脚本只做单节内的事）----------
            items, lesson_urls, host, cid, clazz, cpi = [], {}, "", "", "", ""
            try:
                import progress as prog_mod
                page.goto(course_url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(3000)
                frame = prog_mod.ensure_chapter_frame(page, course_url)
                items = frame.evaluate(prog_mod.JS_LIST_ITEMS) if frame else []
                qs = parse_qs(urlparse(course_url).query)
                cid = (qs.get("courseid") or qs.get("courseId") or [""])[0]
                clazz = (qs.get("clazzid") or qs.get("classId") or [""])[0]
                cpi = (qs.get("cpi") or [""])[0]
                host = urlparse(course_url).netloc
            except Exception as exc:  # noqa: BLE001
                print(f"[警告] 取章节列表失败：{str(exc)[:60]}")

            if not items or not cid:
                print("[失败] 没拿到章节列表，无法排队")
                ctx.close()
                return 2

            print(f"[章节] 共 {len(items)} 个知识点，按队列逐个推进")
            for it in items:
                it["lesson_url"] = (f"https://{host}/mycourse/studentstudy"
                                    f"?chapterId={it['knowledge_id']}&courseId={cid}"
                                    f"&clazzid={clazz}&cpi={cpi}")

            queue = items[args.skip:]
            resume = {}
            if args.force is False:
                try:
                    resume = json.loads(RESUME.read_text(encoding="utf-8")) if RESUME.exists() else {}
                except Exception:  # noqa: BLE001
                    resume = {}
                skipped = [x for x in queue if x["knowledge_id"] in resume]
                if skipped:
                    print(f"[续跑] 跳过 {len(skipped)} 个已完成知识点（--force 重跑）")
                    queue = [x for x in queue if x["knowledge_id"] not in resume]

            # ---------- 2) 逐节：进页 -> 启动脚本 -> 等本节任务点跑完 ----------
            deadline = time.time() + args.minutes * 60
            for it in queue:
                if time.time() > deadline:
                    print("[预算] 时间预算用尽，收尾")
                    break
                label = f"{it['chapter']} {it['name']}"
                print(f"\n[章节] [{it['index']}] {label[:34]} "
                      f"(剩余任务点 {it.get('points') if it.get('points') is not None else '?'})")
                remaining = max(60, int(deadline - time.time()))
                t0 = time.time()
                result, st, page = run_lesson(page, course_url, it,
                                              min(args.item_timeout, remaining), label,
                                              args.log_every, args.stagnant)
                elapsed = round(time.time() - t0, 1)
                print(f"[章节] {label[:24]} -> {result} {elapsed}s", flush=True)
                if result == "no-panel":
                    print("[退出] 插件面板始终没出现：profile 里可能没装油猴脚本。"
                          "本次直接退出（码 5），调用方会退回 progress.py", flush=True)
                    report["frames"].append({**it, "result": result, "seconds": elapsed})
                    ctx.close()
                    return 5
                report["frames"].append({**it, "result": result, "seconds": elapsed,
                                         "jobs": st})
                if result == "done":
                    resume[it["knowledge_id"]] = {
                        "done_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "name": it.get("name", ""), "seconds": elapsed,
                    }
                    RESUME.parent.mkdir(parents=True, exist_ok=True)
                    RESUME.write_text(json.dumps(resume, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
                page.wait_for_timeout(5000)
        except LoginExpiredError as exc:
            print(f"[登录失效] {exc}", file=sys.stderr)
            print("NEED_RELOGIN", file=sys.stderr)
            ctx.close()
            return 3
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] {exc}", file=sys.stderr)
            ctx.close()
            return 2
        finally:
            SHOTS.mkdir(parents=True, exist_ok=True)
            shot = SHOTS / f"attach_{datetime.now():%H%M%S}.png"
            try:
                page.screenshot(path=str(shot))
                report["shot"] = str(shot)
            except Exception:  # noqa: BLE001
                pass
            ctx.close()
    srv.shutdown()

    with SNAPSHOT_LOCK:
        report["snapshots"] = len(SNAPSHOTS)
    report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report["seconds"] = round((datetime.now() - started).total_seconds(), 1)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with REPORT_JSONL.open("a", encoding="utf-8") as fh:
        with SNAPSHOT_LOCK:
            for s in SNAPSHOTS[-200:]:
                fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    print(f"[完成] 托管 {report['seconds']}s，收到 {report['snapshots']} 份状态 -> {REPORT_JSON}")
    if report["snapshots"] == 0:
        print("[提示] 没收到任何状态：确认脚本已注入（--headed 观察面板）、reportUrl 端口未被占用")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
