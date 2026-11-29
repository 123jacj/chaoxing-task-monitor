"""把学习通作业监控 + 自主作答部署到目标项目目录（可重复运行，已存在文件不覆盖）。

用法：
    python init_project.py <目标目录>

部署内容：
- 复制 config.py / login_once.py / scan.py / notify.py / qbank.py / answer.py 到目标目录
- 复制 tests/dowork_fixture.html（answer.py --self-test 用）
- 创建 state/ output/ 目录
- 写 .gitignore（state/、auth_code.txt、output/）
- 写 notify_email.txt 模板（若不存在，提醒用户填邮箱）
- 写空的 state/question_bank.json（若不存在）

完成后按 SKILL.md 引导用户运行 login_once.py 手动登录。
"""

import json
import shutil
import sys
from pathlib import Path

SKILL_SCRIPTS = Path(__file__).resolve().parent
COPY_FILES = ["config.py", "focus.py", "login_once.py", "scan.py", "notify.py",
              "qbank.py", "answer.py", "bank_build.py", "progress.py", "attach.py", "homework.py", "daily.py", "planner.py", "setup.py", "font_decode.py", "quiz_run.py"]
COPY_FIXTURES = ["tests/dowork_fixture.html", "tests/graded_fixture.html",
                 "tests/test_deadline.py", "probes/explore_dowork.py",
                 "probes/explore_progress.py",
                 "userscripts/chaoxing-autoplay.user.js", "userscripts/gm_shim.js", "userscripts/xuexitong-autostudy.user.js", "userscripts/README.md"]

GITIGNORE = """# 登录态与凭据，绝不提交
state/
auth_code.txt
notify_email.txt

# 扫描输出
output/
__pycache__/
"""

EMAIL_TEMPLATE = "# 在下一行填入接收提醒的邮箱（例如 you@example.com），然后删除本行注释\n"


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python init_project.py <目标目录>", file=sys.stderr)
        return 1
    target = Path(sys.argv[1]).resolve()
    target.mkdir(parents=True, exist_ok=True)
    (target / "state").mkdir(exist_ok=True)
    (target / "output").mkdir(exist_ok=True)

    for name in COPY_FILES:
        src = SKILL_SCRIPTS / name
        dst = target / name
        if dst.exists():
            print(f"[跳过] {dst.name} 已存在")
        else:
            shutil.copy2(src, dst)
            print(f"[复制] {name}")

    for rel in COPY_FIXTURES:
        src = SKILL_SCRIPTS / rel
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            print(f"[跳过] {rel} 已存在")
        elif src.exists():
            shutil.copy2(src, dst)
            print(f"[复制] {rel}")

    bank = target / "state" / "question_bank.json"
    if not bank.exists():
        bank.write_text(json.dumps({"version": 1, "items": {}}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        print("[写入] state/question_bank.json（空题库）")

    gitignore = target / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(GITIGNORE, encoding="utf-8")
        print("[写入] .gitignore")

    email_file = target / "notify_email.txt"
    if not email_file.exists():
        email_file.write_text(EMAIL_TEMPLATE, encoding="utf-8")
        print("[写入] notify_email.txt（模板，需手动填入邮箱）")

    print(f"""
[完成] 项目已就绪：{target}
下一步：
  1. 编辑 {target / 'notify_email.txt'}，填入提醒邮箱
  2. 运行  python login_once.py  在浏览器窗口中手动登录学习通
  3. 运行  python scan.py  执行首次全量扫描（建立基线）
  4. 运行  python answer.py --self-test  验证作答链路（离线，不需要登录）
  5. 运行  python bank_build.py --limit 10  抓已批阅作业的标准答案建题库
  6. 运行  python answer.py --learn  提取题目并查看求解结果（不改动页面）
  7. 运行  python answer.py --limit 1 [--submit]  真正填答（默认只暂存）""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
