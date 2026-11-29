## 最快用法（优先推荐，先看这个）

用户说"想自动做作业"时，**先给油猴方案**，不要一上来铺 Python：

1. 装篡改猴 → 新建脚本 → 粘贴 `userscripts/chaoxing-all-in-one.user.js` → Ctrl+S
2. 打开学习通页面，面板 `˅` 里填 AI Key（智谱 glm-4-flash 免费）
3. 打开课程作业列表页 → 点「▶ 开始做作业」→ 自动排队做完并提交

只有需要「刷课 / 章节测验 / 定时无人值守」时才上 Python 版。
---
name: chaoxing-task-monitor
description: 学习通（超星）作业扫描 + 自动刷课 + 作业作答 + 每日调度的通用工具箱。装载后引导用户完成一次性配置（登录、时间窗、AI Key、提交策略），之后每日按用户设定的时间自动扫描、先做作业再刷课、把结果汇总提醒。用于"每天自动看作业/刷课/做作业"、部署迁移、页面改版修复等场景。当用户提到学习通、超星、chaoxing、扫作业、刷课、自动做作业、每日自动化时使用。
description_zh: "学习通作业扫描 + 自动刷课 + 作业作答 + 每日调度（通用、可开源、带配置向导）"
agent_created: true
---

# 学习通 作业/刷课 自动化（通用版）

面向"装好就能用"的通用工具：**一次性配置 → 每天定时自动跑 → 结果汇报**。

三条能力线，共用一份登录态与一套浏览器通道：

1. **扫描**：当前学期全部课程的作业，识别新增 / 转入未交 / 临期 / 逾期（只关注 `focus_from` 之后的）
2. **作业**：题库命中直接填（0 成本）→ 未命中走 AI（可选）→ 填充率 ≥ `submit_min_fill` 才提交
3. **刷课**：视频/音频/文档自动完成，断点续跑，自动切章；章节测验需插件，未装则跳过不乱交

## 装到别的 agent / 别的机器

**一行安装（推荐，交给用户执行）**

```powershell
# Windows
irm https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.ps1 | iex
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.sh | bash
```

脚本会：克隆到 skills 目录（自动探测 `~/.workbuddy/skills`、`~/.dsh/skills`、`~/.claude/skills`）
→ 装 playwright 依赖 → 建运行实例 `~/chaoxing-auto` → 打印下一步。
可用 `CX_SKILLS_DIR` / `CX_PROJECT` / `CX_PYTHON` / `CX_NO_DEPS=1` 覆盖。

**手动方式**

| 方式 | 做法 |
|------|------|
| 复制目录 | 把整个目录放进目标 agent 的 skills 目录（`SKILL.md` 的 frontmatter 已就绪，agent 会自动识别） |
| 建立运行实例 | `python <技能目录>/scripts/init_project.py <项目目录>`，之后所有命令都在**项目目录**里执行 |

**注意**：本目录是"技能源码"，不要在这里跑运行期命令（`login_once.py`/`scan.py` 会生成 `state/`、`output/`）。

运行实例首次使用仍然是：`setup.py --guide` → `setup.py` → `login_once.py` → `scan.py` → `daily.py --dry-run`。

## 首次装载：三道引导（必须按序）

**第一步先给用户看清单**（不要直接抛问题）：

```
<python> setup.py --guide
```

它会把"需要准备什么"讲清楚：① 学习通账号（不存密码）② Edge 浏览器 ③ Python+playwright
④（可选）AI Key ⑤（可选）QQ 邮箱授权码 —— 并说明"不填 ④⑤ 也能用，只是只答题库题/不发邮件"。

然后：

```
1) <python> setup.py            # 14 个问题，每项都打印「作用/示例/当前值/留空的后果」
2) <python> login_once.py       # 弹真实浏览器窗口手动登录（含验证码；脚本不碰密码）
3) <python> scan.py             # 建基线；之后才有"新增"语义
4) <python> daily.py --auto-plan --dry-run   # 验证计划
```

配置全部落在 `config.user.json`（已 gitignore）。**代码里不含任何人的个人信息**，
优先级：环境变量 > `config.user.json` > `config.py` 默认值。

用户问"怎么改设置"时，回答这三种方式，并让他用 `planner.py` 验证：

| 方式 | 命令 |
|------|------|
| 重新问答（回车保留原值） | `python setup.py` |
| 看当前配置（Key 脱敏） | `python setup.py --show` |
| 命令行直接改单项 | `python setup.py --non-interactive --set schedule_windows="22:30-01:00"` |
| 手改文件 | 编辑 `config.user.json` |
| 改完验证 | `python planner.py`（看 7 条决策依据，时间窗不符会显示 out-of-window） |

常见诉求映射：只在晚上跑 → `schedule_windows`；只刷某门课 → `courses`；
先不乱交作业 → `answer_submit: false`；更保险 → `speed_limit: 1` + `daily_cap_minutes: 120` + `humanize_delay: [1,3]`。

## 每日闭环（唯一入口）

```
<python> daily.py --auto-plan --dry-run     # 先看计划（不执行）
<python> daily.py --notify --auto-plan      # 正式跑：策略→扫描→作业→刷课→通知
```

`planner.py` 产出本轮策略，7 条规则全部打印理由：

| 规则 | 判断 | 动作 |
|------|------|------|
| R0 时间窗 | 是否在 `schedule_windows` 内 | 不在 → 本轮不执行（退出码 0） |
| R1 作业优先 | 有"未交且未过截止"的作业 | 先做作业（默认 ≤3 份） |
| R2 时长预算 | `daily_cap_minutes` − 今日已用 | 决定本轮分钟；剩 ≤5 分钟只提醒 |
| R3 驱动选择 | 上轮插件托管是否成功 | 成功→`attach`，失败→`progress` |
| R4 断点定位 | `state/progress.json` 已完成数 | 队列跳过已完成，不重播 |
| R5 失败退避 | 上轮刷课报错 | 预算降到 60 分钟小步验证 |
| R6 阈值自适应 | 上轮题库命中率 | <50% → 提交阈值 +5% |

挂定时任务：prompt 里只写"运行 `daily.py --notify --auto-plan` 并读 `output/daily_report.json` 汇报"，
**不要让模型逐题参与**（题目一律交给题库/插件/AI 链，agent 只做汇总）。

## 脚本分工

```
setup.py       首次配置向导（交互 / --show / --non-interactive --set k=v）
planner.py     策略规划（可单独跑，输出计划与理由）
daily.py       每日闭环入口（唯一需要定时的脚本）
scan.py        扫描作业 + 关注范围过滤 + 截止时间
focus.py       关注时间下限（历史旧账归档）
progress.py    内置刷课驱动（Playwright 直接驱动 video/文档，断点续跑）
attach.py      插件托管（整份注入第三方油猴脚本，它答题我推进队列）
homework.py    作业专用（题库优先 + 插件兜底 + 填充率闸门 + 提交）
answer.py      只作答不刷课（抓题→求解→填答→自检→暂存/提交）
qbank.py       题库引擎（归一化/匹配/LLM 三道保险/导入去重/自测）
bank_build.py  从已批阅页抓官方答案入库 + 错题反查 + 去重
notify.py      邮件提醒（--self-test 只测连接）
probes/        页面结构探测（改版后先跑它）
userscripts/   可选单文件油猴脚本（22KB，整包能力）+ 第三方脚本托管用 GM shim
```

## 退出码（所有脚本通用）

| 码 | 含义 | 处理 |
|----|------|------|
| 0 | 成功 | 读 output 报告 |
| 1 | 缺登录态/配置 | 跑 `login_once.py` 或 `setup.py` |
| 2 | 抓取/运行错误 | 看 stderr；必要时跑 probes |
| 3 | 登录失效（含 NEED_RELOGIN） | 重跑 `login_once.py`；**不要发空报告、不要重试** |
| 4 | 有作业未交成/需复核 | 读报告列标题，让用户决定 |
| 5 | 插件面板未出现 | 自动降级到 `progress.py`（daily 已内置该逻辑） |

## 页面事实（改版时对照 `references/`）

- 课程页 → 章节 iframe（`studentcourse`）→ 条目 `div.chapter_item[id^="cur"]`
- 学习页：`mycourse/studentstudy?chapterId=` → `knowledge/cards` → `ananas/modules/{video,pdf}/index.html`
- 作业页：`work/dowork`（**题面明文**，可 AI 答）
- 章节测验：`mooc-ans/work/doHomeWorkNew`（**题面 font-cxsecret 混淆**，需插件解密）
- 提交按钮：`#submitWork,#submitTest,#submit`；答题自检：隐藏 `answer<qid>` / `aria-checked` / 输入值

## 安全与边界

- 账号密码永不落盘；`state/`、`output/`、`config.user.json`、`auth_code.txt` 均 gitignore
- AI Key 只从 `config.user.json` 或环境变量读
- 默认原速（`speed_limit: 1`）、每日 ≤240 分钟、提交默认关闭（`answer_submit: false`）
- 章节测验/人脸/扫码不绕过，需要人工
- 只驱动真实页面，不伪造接口与心跳
