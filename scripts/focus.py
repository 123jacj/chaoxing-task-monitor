"""关注时间下限（Focus）：只处理"从现在开始"的作业，历史旧账自动归档、不再打扰。

规则（两道闸）：

1. **有截止时间的作业**：`deadline < FOCUS_FROM` → 归档。
2. **无截止时间的作业**：`first_seen < FOCUS_FROM`（历史扫描就见过）→ 归档；
   全新出现（first_seen >= FOCUS_FROM）→ 保留。教师常不给 deadline，只能靠"首次见到"判断新旧。

基线来源优先级：环境变量 `CHAOXING_FOCUS_FROM` > config.FOCUS_FROM > state/focus_from.json（首次运行自动写入当前时间）。

用法：
    from focus import since, is_archived
    focus = since()                      # None 表示不过滤
    archived = is_archived(task, seen, focus)
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from config import FOCUS_FROM, FOCUS_STATE


def parse_datetime(text: str) -> datetime | None:
    """支持 YYYY-MM-DD / YYYY-MM-DD HH:MM[:SS] / ISO8601。"""
    text = (text or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def since(create: bool = True) -> datetime | None:
    """返回关注时间下限；config 与 state 都为空时，按 create 决定是否写基线。"""
    env = os.environ.get("CHAOXING_FOCUS_FROM", "").strip()
    if env:
        return parse_datetime(env)

    if FOCUS_FROM:
        return parse_datetime(FOCUS_FROM)

    if FOCUS_STATE.exists():
        try:
            data = json.loads(FOCUS_STATE.read_text(encoding="utf-8"))
            return parse_datetime(data.get("focus_from", ""))
        except Exception:  # noqa: BLE001
            pass

    if not create:
        return None
    now = datetime.now().replace(second=0, microsecond=0)
    FOCUS_STATE.parent.mkdir(parents=True, exist_ok=True)
    FOCUS_STATE.write_text(json.dumps(
        {"focus_from": now.isoformat(timespec="seconds"), "created_at": now.isoformat(timespec="seconds")},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return now


def baseline_text() -> str:
    focus = since(create=False)
    return focus.strftime("%Y-%m-%d %H:%M") if focus else "未设置"


def is_archived(task: dict, seen: dict | None = None, focus: datetime | None = None) -> bool:
    """判断一条作业是否属于"历史旧账"（应归档）。"""
    focus = focus if focus is not None else since()
    if focus is None:
        return False

    deadline = (task.get("deadline") or "").strip()
    if deadline:
        dt = parse_datetime(deadline)
        if dt is not None:
            return dt < focus

    rec = (seen or {}).get(task.get("id") or "")
    first = rec.get("first_seen") if isinstance(rec, dict) else rec
    if first:
        dt = parse_datetime(str(first))
        if dt is not None:
            return dt < focus
    return False
