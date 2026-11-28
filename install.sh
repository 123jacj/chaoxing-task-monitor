#!/usr/bin/env bash
# chaoxing-task-monitor — 一行安装（macOS / Linux）
#
#   curl -fsSL https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.sh | bash
#   # 或走 jsDelivr（国内更快）：
#   curl -fsSL https://cdn.jsdelivr.net/gh/123jacj/chaoxing-task-monitor@main/install.sh | bash
#
# 做的事：
#   1) 把 skill 克隆/更新到 agent 的 skills 目录（默认 ~/.workbuddy/skills）
#   2) 安装 Python 依赖（playwright + chromium）
#   3) 建一个可运行的实例目录（默认 ~/chaoxing-auto）
#   4) 打印下一步（setup.py --guide）
#
# 可选环境变量：
#   CX_SKILLS_DIR=...  覆盖 skills 目录
#   CX_PROJECT=...     覆盖实例目录
#   CX_NO_DEPS=1       跳过依赖安装
#   CX_PYTHON=...      指定 python 解释器

set -euo pipefail

REPO="${CX_REPO:-https://github.com/123jacj/chaoxing-task-monitor.git}"
NAME="chaoxing-task-monitor"

say()  { printf '\033[36m[cx] %s\033[0m\n' "$1"; }
warn() { printf '\033[33m[cx] %s\033[0m\n' "$1"; }
fail() { printf '\033[31m[cx] %s\033[0m\n' "$1" >&2; exit 1; }

# ---------- skills 目录 ----------
SKILLS_DIR="${CX_SKILLS_DIR:-}"
if [ -z "$SKILLS_DIR" ]; then
  for c in "$HOME/.workbuddy/skills" "$HOME/.dsh/skills" "$HOME/.claude/skills"; do
    if [ -d "$c" ]; then SKILLS_DIR="$c"; break; fi
  done
  [ -z "$SKILLS_DIR" ] && SKILLS_DIR="$HOME/.workbuddy/skills"
fi
mkdir -p "$SKILLS_DIR"
say "skills dir : $SKILLS_DIR"

# ---------- 克隆或更新 ----------
TARGET="$SKILLS_DIR/$NAME"
if [ -d "$TARGET/.git" ]; then
  say "更新已有 skill ..."
  git -C "$TARGET" pull --ff-only >/dev/null 2>&1 || warn "git pull 失败，保留当前版本"
else
  command -v git >/dev/null 2>&1 || fail "未找到 git，请先安装 Git"
  say "克隆到 $TARGET ..."
  git clone --depth 1 "$REPO" "$TARGET" >/dev/null 2>&1 || fail "克隆失败"
fi
[ -f "$TARGET/scripts/init_project.py" ] || fail "克隆不完整：缺少 scripts/init_project.py"
say "skill 就绪：$TARGET"

# ---------- python ----------
PY="${CX_PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then PY=python3
  elif command -v python >/dev/null 2>&1; then PY=python
  else fail "未找到 python，请先安装 Python 3.10+"; fi
fi
say "python     : $PY"

# ---------- 依赖 ----------
if [ "${CX_NO_DEPS:-0}" != "1" ]; then
  if ! "$PY" -c 'import playwright' >/dev/null 2>&1; then
    say "安装 playwright ..."
    "$PY" -m pip install --quiet --disable-pip-version-check playwright || warn "pip 安装失败，稍后手动执行"
  else
    say "playwright 已安装"
  fi
  say "确保 chromium 就绪 ..."
  "$PY" -m playwright install chromium >/dev/null 2>&1 || warn "playwright install 失败，稍后手动执行"
else
  warn "跳过依赖安装（CX_NO_DEPS=1）"
fi

# ---------- 运行实例 ----------
PROJ="${CX_PROJECT:-$HOME/chaoxing-auto}"
mkdir -p "$PROJ"
say "project dir: $PROJ"
( cd "$TARGET/scripts" && "$PY" init_project.py "$PROJ" >/dev/null 2>&1 ) || warn "init_project 失败"
say "实例已创建"

cat <<EOF

  ✅ 安装完成。接下来：

    cd "$PROJ"
    $PY setup.py --guide      # 先看需要准备什么
    $PY setup.py              # 14 项配置（时间窗 / 倍速 / AI Key …）
    $PY login_once.py         # 在弹出的窗口里登录一次
    $PY scan.py               # 首次扫描建基线
    $PY daily.py --auto-plan --dry-run

  skill 已注册：$TARGET（agent 会读取其中的 SKILL.md）

EOF
