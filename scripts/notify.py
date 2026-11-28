"""提醒发送模块：通过 QQ邮箱 SMTP 直连发送，不依赖任何平台开通状态。

授权码来源（优先级从高到低）：
1. 环境变量 QQ_MAIL_AUTH_CODE
2. 项目根目录下的 auth_code.txt（一行纯文本，已加入 .gitignore，不会提交）

QQ邮箱授权码获取：QQ邮箱网页版 → 设置 → 账户 → 开启 IMAP/SMTP 服务 → 生成授权码。
注意：授权码不是 QQ 登录密码。

用法：
    python notify.py                # 用最新报告发一封测试邮件
    python notify.py --self-test    # 仅测试 SMTP 连接与登录，不真正发送
"""

import argparse
import os
import smtplib
import sys
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate

from config import (
    LATEST_MARKDOWN,
    LATEST_REPORT,
    NOTIFY_EMAIL,
    ROOT,
    SMTP_AUTH_ENV,
    SMTP_HOST,
    SMTP_PORT,
    SMTP_USER,
)

AUTH_FILE = ROOT / "auth_code.txt"


def load_auth_code() -> str | None:
    code = os.environ.get(SMTP_AUTH_ENV, "").strip()
    if code:
        return code
    if AUTH_FILE.exists():
        code = AUTH_FILE.read_text(encoding="utf-8").strip()
        if code:
            return code
    return None


def build_message(subject: str, body_md: str) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr(("学习通扫描助手", SMTP_USER))
    msg["To"] = NOTIFY_EMAIL
    msg["Subject"] = Header(subject, "utf-8")
    msg["Date"] = formatdate(localtime=True)

    # 纯文本兜底：把 markdown 标记简单去掉
    import re
    plain = re.sub(r"[#*\->]", "", body_md)
    msg.attach(MIMEText(plain, "plain", "utf-8"))
    msg.attach(MIMEText(body_md, "html", "utf-8"))  # markdown 当 html 近似展示
    return msg


def send(subject: str, body_md: str) -> bool:
    if not NOTIFY_EMAIL:
        print("[错误] 未配置提醒邮箱。请填写项目根目录 notify_email.txt，"
              "或设置环境变量 CHAOXING_NOTIFY_EMAIL。", file=sys.stderr)
        return False
    code = load_auth_code()
    if not code:
        print("[错误] 未找到 QQ邮箱授权码。请设置环境变量 QQ_MAIL_AUTH_CODE，"
              "或在项目根目录创建 auth_code.txt（一行授权码）。", file=sys.stderr)
        return False

    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20) as server:
            server.login(SMTP_USER, code)
            msg = build_message(subject, body_md)
            server.sendmail(SMTP_USER, [NOTIFY_EMAIL], msg.as_string())
        return True
    except smtplib.SMTPAuthenticationError:
        print("[错误] SMTP 认证失败：授权码不正确，或 QQ邮箱未开启 IMAP/SMTP 服务。", file=sys.stderr)
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 发送失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return False


def self_test() -> bool:
    code = load_auth_code()
    if not code:
        print("[错误] 未找到授权码，无法自测。", file=sys.stderr)
        return False
    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20) as server:
            server.login(SMTP_USER, code)
        print("[自测] SMTP 连接与登录成功，可以发送。")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[自测失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true", help="仅测试连接，不发送")
    ap.add_argument("--subject", default="", help="邮件主题（默认根据最新报告自动生成）")
    args = ap.parse_args()

    if args.self_test:
        return 0 if self_test() else 1

    if not LATEST_MARKDOWN.exists():
        print(f"[错误] 未找到报告：{LATEST_MARKDOWN}，请先运行 scan.py", file=sys.stderr)
        return 1

    body = LATEST_MARKDOWN.read_text(encoding="utf-8")

    # 默认主题：优先读 JSON 报告里的新增待办数，读不到则退化为普通扫描通知
    import json
    import datetime
    subject = args.subject
    if not subject:
        n_new = ""
        try:
            data = json.loads(LATEST_REPORT.read_text(encoding="utf-8"))
            n = data.get("new_todo_count") or 0
            c = data.get("status_change_count") or 0
            u = data.get("urgent_count") or 0
            o = data.get("overdue_count") or 0
            if n:
                n_new = f"新增 {n} 项未交作业"
            elif c:
                n_new = f"{c} 项作业转入未交"
            elif u or o:
                n_new = f"⚠️ 临期 {u} 项 / 逾期 {o} 项"
            else:
                n_new = "无新增未交作业"
        except Exception:  # noqa: BLE001
            pass
        subject = f"【学习通提醒】{n_new or '扫描报告'}（{datetime.datetime.now():%Y-%m-%d}）"

    ok = send(subject, body)
    if ok:
        print(f"[完成] 邮件已发送到 {NOTIFY_EMAIL}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
