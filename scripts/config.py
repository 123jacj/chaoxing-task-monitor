"""学习通作业监控 - 全局配置（通用版）

个人配置不写死在代码里，按优先级读取：
- 提醒邮箱：环境变量 CHAOXING_NOTIFY_EMAIL > 项目根 notify_email.txt > 默认值
- 邮件授权码：环境变量 QQ_MAIL_AUTH_CODE > 项目根 auth_code.txt（不落地明文）
- 登录态：state/storage_state.json（首次手动登录后生成，加入 .gitignore）
"""

import os
from pathlib import Path

# 项目根目录
ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "state"
OUTPUT_DIR = ROOT / "output"

# 登录态（首次手动登录后生成）
STORAGE_STATE = STATE_DIR / "storage_state.json"

# 已见任务记录，用于增量识别（任务唯一标识 -> 首次见到时间）
SEEN_TASKS = STATE_DIR / "seen_tasks.json"

# 扫描结果输出
LATEST_REPORT = OUTPUT_DIR / "latest_report.json"
LATEST_MARKDOWN = OUTPUT_DIR / "latest_report.md"

# 登录页 / 目标入口
LOGIN_URL = (
    "https://passport2.chaoxing.com/login"
    "?fid=12&refer=http%3A%2F%2Fi.chaoxing.com%2Fbase%3Fws%3D1&space=2"
)
HOME_URL = "https://i.chaoxing.com/base?ws=1"

# 提醒邮箱：环境变量 > notify_email.txt（项目根，一行纯文本） > 默认值
_NOTIFY_EMAIL_FILE = ROOT / "notify_email.txt"
NOTIFY_EMAIL = os.environ.get("CHAOXING_NOTIFY_EMAIL", "").strip()
if not NOTIFY_EMAIL and _NOTIFY_EMAIL_FILE.exists():
    NOTIFY_EMAIL = _NOTIFY_EMAIL_FILE.read_text(encoding="utf-8").strip()
if not NOTIFY_EMAIL:
    NOTIFY_EMAIL = ""  # 部署后必须配置，notify.py 会显式报错

# ---- 邮件发送（QQ邮箱 SMTP）----
# 授权码只从环境变量读，不落地明文。QQ邮箱开启 IMAP/SMTP 后会生成 16 位授权码。
# 设置方式（PowerShell）：
#   $env:QQ_MAIL_AUTH_CODE="你的16位授权码"
# 或写一个不会被提交的 .env 文件（见 send.py 的 load_auth_code）。
SMTP_HOST = "smtp.qq.com"
SMTP_PORT = 465  # SSL
SMTP_USER = NOTIFY_EMAIL
SMTP_AUTH_ENV = "QQ_MAIL_AUTH_CODE"

# 临期阈值（小时）：截止时间在该时间内视为临期
URGENT_HOURS = 48

# ---- 自主作答（answer.py + qbank.py）----
# 总开关：False 时 answer.py 直接退出，只保留扫描/提醒能力
ANSWER_ENABLED = True
# 是否真正提交。默认 False：只填答并尝试"暂时保存"，人工复核后再点提交
ANSWER_SUBMIT = False
# 简答题/论述题是否自动写入文本（主观题建议人工复核）
ANSWER_ALLOW_SUBJECTIVE = True
# 低于该置信度的作答标记 needs_review；有 needs_review 时默认不提交
ANSWER_MIN_CONFIDENCE = 0.6
# 题库未命中时的兜底策略：skip（留空）/ rule（规则猜）/ llm（只信模型）
ANSWER_FALLBACK_POLICY = "skip"
# 题库相似度阈值（0-1）
ANSWER_MATCH_THRESHOLD = 0.86
# 单次运行最多处理几份作业（防止一次性刷完）
ANSWER_MAX_WORKS = 3
# 每份作业最多作答几题，0 表示不限
ANSWER_MAX_QUESTIONS = 0

# LLM 兜底（OpenAI 兼容接口，全部走环境变量，不落地明文）
#   $env:ANSWER_LLM_BASE="https://api.deepseek.com/v1"
#   $env:ANSWER_LLM_KEY="sk-..."
#   $env:ANSWER_LLM_MODEL="deepseek-chat"
ANSWER_LLM_BASE = os.environ.get("ANSWER_LLM_BASE", "").strip()
ANSWER_LLM_KEY = os.environ.get("ANSWER_LLM_KEY", "").strip()
ANSWER_LLM_MODEL = os.environ.get("ANSWER_LLM_MODEL", "deepseek-chat").strip()

# 题库与作答产物
QUESTION_BANK = STATE_DIR / "question_bank.json"
ANSWER_LOG = OUTPUT_DIR / "answer_log.jsonl"
ANSWER_REPORT = OUTPUT_DIR / "answer_report.json"
ANSWER_SHOTS = OUTPUT_DIR / "shots"

# ---- 刷课（progress.py）----
# 断点续跑记录：{knowledgeId: {done_at, kind, seconds}}，批量时已完成的直接跳过
PROGRESS_STATE = STATE_DIR / "progress.json"
PROGRESS_REPORT = OUTPUT_DIR / "progress_report.json"

# 是否逐条打开未交作业详情页抓取截止时间（True 会额外增加约 2 秒/项的扫描时长）
FETCH_DEADLINE = True

# 登录态最大 age（天），超过则提醒重新登录
STALE_STATE_DAYS = 10

# ---- 关注时间下限：只关注"从现在开始"的作业 ----
# 空字符串 = 不过滤（看全部历史旧账）。格式支持 2026-11-28 / 2026-11-28 13:40 / ISO8601。
# 优先级：环境变量 CHAOXING_FOCUS_FROM > config.user.json 的 focus_from > 本项 > state/focus_from.json
# 规则见 focus.py：有截止时间的按 deadline 判，无截止时间的按"首次见到时间"判。
FOCUS_FROM = ""
FOCUS_STATE = STATE_DIR / "focus_from.json"

# 浏览器启动配置：优先用系统 Edge，避免依赖 playwright 自带 chromium 下载
# 若系统无 Edge，可改为 None 使用 playwright 缓存的 chromium
BROWSER_CHANNEL = "msedge"

# ============================================================ 用户配置层（通用版）
# 所有个人化设置写进 config.user.json（已被 .gitignore 排除），代码不写死任何人的信息。
# 优先级：环境变量 > config.user.json > 本文件默认值
# 首次使用跑 `python setup.py` 生成。
import json as _json  # noqa: E402

USER_CONFIG_FILE = ROOT / "config.user.json"


def _load_user_config() -> dict:
    try:
        if USER_CONFIG_FILE.exists():
            return _json.loads(USER_CONFIG_FILE.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        pass
    return {}


UC = _load_user_config()


def ucfg(key: str, default=None):
    """读用户配置项（环境变量同名大写优先）。"""
    env = os.environ.get("CHAOXING_" + key.upper(), "")
    if env != "":
        return env
    return UC.get(key, default)


# ---- 刷课调度：允许运行的时间窗（24 小时制，跨夜用 end < start 表示）----
# 例：[{"start": "22:30", "end": "01:00"}, {"start": "12:00", "end": "13:30"}]
SCHEDULE_WINDOWS = ucfg("schedule_windows", []) or []
# 每日刷课总时长上限（分钟），防被判异常；0 = 不限
DAILY_CAP_MINUTES = int(ucfg("daily_cap_minutes", 240) or 240)
# 视频倍速上限（1 = 原速最稳；平台一般最多 2）
SPEED_LIMIT = float(ucfg("speed_limit", 1.0) or 1.0)
# 作业提交所需填充率
SUBMIT_MIN_FILL = float(ucfg("submit_min_fill", 0.8) or 0.8)
# 只刷这些课程（空 = 全部当前学期课程）
COURSE_WHITELIST = ucfg("courses", []) or []
# 拟人化：答题/提交前的随机延迟秒数区间 [min, max]
HUMANIZE_DELAY = ucfg("humanize_delay", [0, 0]) or [0, 0]
# 故意答错率（0 = 不故意错；>0 时按比例随机不填某题）
DELIBERATE_ERROR_RATE = float(ucfg("deliberate_error_rate", 0) or 0)
# 单轮最多推进几节
MAX_ITEMS_PER_RUN = int(ucfg("max_items_per_run", 30) or 30)

# 以上用户配置反向覆盖下面的行为开关
ANSWER_SUBMIT = bool(ucfg("answer_submit", False))
ANSWER_LLM_BASE = os.environ.get("ANSWER_LLM_BASE", "").strip() or str(ucfg("ai_base", "") or "")
ANSWER_LLM_KEY = os.environ.get("ANSWER_LLM_KEY", "").strip() or str(ucfg("ai_key", "") or "")
ANSWER_LLM_MODEL = (os.environ.get("ANSWER_LLM_MODEL", "").strip()
                    or str(ucfg("ai_model", "") or "deepseek-chat"))
FOCUS_FROM = os.environ.get("CHAOXING_FOCUS_FROM", "").strip() or str(ucfg("focus_from", FOCUS_FROM) or "")
NOTIFY_EMAIL = os.environ.get("CHAOXING_NOTIFY_EMAIL", "").strip() or str(ucfg("notify_email", "") or NOTIFY_EMAIL)
SMTP_USER = NOTIFY_EMAIL
