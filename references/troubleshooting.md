# 学习通页面结构与排障参考

实测日期：2026-11-19。学习通前端结构可能随版本更新变化，页面抓不到数据时先重跑探测脚本，再对照本文更新选择器。

## 抓取路径（scan.py 的 collect_tasks）

```
首页 i.chaoxing.com/base?ws=1
  -> 左侧菜单 div[role=menuitem][name='课程'] 的 onclick/dataurl 中取课程页 URL
  -> 课程列表页 div.course.clearfix 卡片（a[href*=stucoursemiddle]）
     卡片内出现第一个 a.not-open-tip（"课程已结束"）即停止：之前的是当前学期课程
  -> 进入课程页 -> 点击 span.nav_content:has-text('作业')
  -> 找 URL 含 work/list 的 iframe
  -> 在 iframe 内解析 div.bottomList ul li
     - 标题：p.overHidden2
     - 状态：p.status（fallback：li[aria-label] 按 ; 分割取最后一段）
     - 详情链接：li[data]
```

## 状态语义（scan.py TODO/DONE 常量）

- 待办：`未交`
- 已完成类：`待批阅`、`已完成`、`待互评`、`已互评`
- 未知状态按待办保守处理（宁多提醒，勿漏）
- 作业列表页不展示截止时间；如需 deadline，需逐条进详情页，注意请求量

## 增量识别（seen_tasks.json）

- 记录格式：`{任务id: {first_seen, last_status}}`（兼容旧版纯时间戳字符串，读取时自动迁移）。
- 两类提醒触发：任务首次出现且为待办（new_todo）；已见任务状态从非待办转为待办（status_changes，如"进行中"→"未交"）。
- 邮件主题（notify.py 默认）优先级：新增未交 > 转入未交 > 无新增。

## 作业列表页不展示截止时间（scan.py 的 fetch_deadlines）

- 未交作业逐条打开 `li[data]` 详情页（`mooc2/work/task?...`，会重定向到 `dowork` 页面），
  在 `body` 文本中用正则提取，兼容两种格式：
  - 短格式（不含年份）：`作答时间:11-20 18:00至11-26 18:00`
  - 长格式（含年份）：`作答时间:2024-12-26 11:59至2024-12-28 12:59`
- 只有 `作答开始时间:...` 而无"作答时间…至…"的作业（教师未设截止）视为无截止时间，正常返回空串，不是 bug。
- 短格式不含年份，推断规则（v1.3.1）：以"今年"为基准年，截止月日早于开始月日视为跨年；结果距今超约 320 天则回退一年。
  早期两版都踩过坑：①"截止月份 < 当前月份 → 明年"把刚过期作业算成明年；②"取离现在最近的年份"会把
  `05-18 至 05-25`（11 月看）算成明年。用例见 `tests/test_deadline.py`（6 个真实格式）。
- 仅对未交条目抓取（约 2 秒/项），已交/进行中的不抓，避免请求量过大。
- 由 config.py `FETCH_DEADLINE` 开关控制；页面改版时先跑 probes 确认详情页文本结构。

## 探测脚本（scripts/probes/）

页面结构变化、扫描抓空时，按顺序运行（均在项目目录内）：

1. `explore.py` — 首页 + 菜单结构，XHR 落盘到 output/xhr/
2. `explore_course.py` — 课程列表页结构，落盘 output/xhr_course/
3. `explore_deep.py` — 任务广场/课程页深度探索，落盘 output/xhr_deep/
4. `explore_homework.py` / `explore_homework2.py` — 作业 iframe 结构，落盘 output/xhr_homework/
5. `explore_dowork.py` — 作答页（dowork）题目 DOM，落盘 output/xhr_dowork/（作答侧专用，见 `answer-playbook.md`）

对比新旧落盘 JSON / DOM 文本，定位变化的选择器后更新 `scan.py` 中对应函数
（`get_course_menu_url` / `extract_active_courses` / `parse_homework_iframe`），并同步更新本文。

## scan.py 退出码

| 码 | 含义 | 处理 |
|----|------|------|
| 0 | 成功 | 读取 output/latest_report.{json,md} |
| 1 | 无登录态文件 | 运行 login_once.py |
| 2 | 抓取错误 | 看 stderr；必要时跑 probes 重新摸结构 |
| 3 | 登录失效（stderr 含 NEED_RELOGIN） | 重新运行 login_once.py；不要生成空报告、不要发邮件 |

## 关注范围（focus.py，v1.3）

- 规则：只关注"从现在开始"的作业。`deadline < FOCUS_FROM` 或（无 deadline 时）`first_seen < FOCUS_FROM` → 归档。
- 基线来源：`CHAOXING_FOCUS_FROM` 环境变量 > `config.FOCUS_FROM`（默认当天日期）> `state/focus_from.json`（首次运行写入当前时间）。
- 报告字段：`focus_from`、`archived_count`、`total_all`（全量）/`total`（关注范围内）。
- `seen_tasks.json` 仍对全量作业更新，归档任务下次不会被误判成"新增"。
- 想看全部历史：把 `FOCUS_FROM` 设为空字符串，并删除 `state/focus_from.json`（或设 `$env:CHAOXING_FOCUS_FROM=""` 不够，因为空值会被跳过——直接改 config）。
- 作答侧对应开关：`answer.py --include-archived`。

## answer.py 退出码（作答侧）

| 码 | 含义 | 处理 |
|----|------|------|
| 0 | 完成（无待复核项） | 读 output/answer_report.json |
| 1 | 无登录态文件 | 运行 login_once.py |
| 2 | 抓取/运行错误 | 看 stderr；必要时跑 explore_dowork.py |
| 3 | 登录失效（stderr 含 NEED_RELOGIN） | 重新运行 login_once.py |
| 4 | 存在需复核/未作答题目（未提交） | 看 report 里 needs_review，补题库或配 LLM 后重跑；确认后 `--force` |
| 5 | 题目结构未识别 | 跑 `probes/explore_dowork.py`，按 `answer-playbook.md` 更新选择器 |

作答侧的结构、题型映射、题库格式、LLM 配置、故障表全在 `answer-playbook.md`；本文只管扫描侧。

## 登录态维护

- state/storage_state.json 由 login_once.py 生成（真实浏览器窗口手动登录，含验证码；脚本不碰账号密码）。
- 文件 mtime 超过 STALE_STATE_DAYS（默认 10 天）视为可疑，登录失效时重新跑一次即可，无需任何密码。
- 浏览器通道：config.py `BROWSER_CHANNEL = "msedge"` 复用系统 Edge，避免下载 playwright 自带 chromium；无 Edge 时改为 `None`。

## 邮件通道（notify.py）

- 授权码：环境变量 `QQ_MAIL_AUTH_CODE` > 项目根 auth_code.txt（已 gitignore）。QQ 邮箱网页版 → 设置 → 账户 → 开启 IMAP/SMTP → 生成 16 位授权码（不是 QQ 密码）。
- `python notify.py --self-test` 只验证连接不发信，用于排查授权码问题。
- SMTP 认证失败一般是授权码错误或未开 IMAP/SMTP 服务，不要反复重试。
