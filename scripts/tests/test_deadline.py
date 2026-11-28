"""parse_deadline 单元测试：真实页面出现过的 6 种格式。

用法（在 scripts/ 目录下）：python tests/test_deadline.py
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scan import parse_deadline  # noqa: E402

now = datetime(2026, 11, 28, 13, 50)
EMPTY = "(空)"
cases = [
    ("作答时间:05-18 12:01至05-25 12:01", "2026-05-25T12:01:00"),
    ("作答时间:10-21 12:17至10-27 22:00", "2026-10-27T22:00:00"),
    ("作答时间:12-20 09:00至12-28 12:59", "2026-12-28T12:59:00"),
    ("作答时间:12-28 09:00至01-05 12:59", "2027-01-05T12:59:00"),
    ("作答时间:2024-12-26 11:59至2024-12-28 12:59", "2024-12-28T12:59:00"),
    ("作答开始时间:09-23 09:44 无截止", ""),
]

ok = 0
for text, want in cases:
    got = parse_deadline(text, now)
    good = got == want
    ok += good
    print(f"{'OK  ' if good else 'FAIL'} {text[:42]:<44} -> {got or EMPTY}  (期望 {want or EMPTY})")
print(f"通过 {ok}/{len(cases)}")
raise SystemExit(0 if ok == len(cases) else 1)
