# chaoxing-task-monitor

学习通（超星）**作业扫描 + 自动刷课 + 作业作答 + 每日调度**的本地自动化工具箱。

一套 Python 脚本 + 一个可选油猴脚本，全部在本机运行，登录态、题库、AI Key 都不出本地。
面向"我只想每天它自己把该做的做完，然后告诉我结果"的场景。

> ⚠️ 使用前请阅读文末「风险与边界」。本工具只驱动真实页面（不伪造接口、不重放心跳），
> 但自动化行为本身可能与平台规则冲突，后果由使用者承担。

---

## 能力

| 能力 | 说明 | 是否需要插件 |
|------|------|--------------|
| 作业扫描 | 当前学期全部课程，识别新增 / 转入未交 / 临期 / 逾期 | 否 |
| 关注范围 | 只关注指定日期之后的作业，历史旧账自动归档不再打扰 | 否 |
| 视频/音频刷课 | 自动播放、按上限倍速、静音、被暂停续播、自动切章、断点续跑 | 否 |
| 文档任务 | 自动滚动到底 | 否 |
| 作业作答 | 题库命中直接填（0 成本）→ 未命中走 AI（可关）→ 填充率达标才提交 | 否（AI 需 Key） |
| 章节测验 | 题面被自定义字体混淆；用 `font_decode.py` 做**字体轮廓级反查**还原后自动作答（实测还原率 ~95%） | 否（需 `fonttools pillow numpy`） |
| 每日调度 | 到点自动跑；时间窗、每日时长上限、失败退避、提交阈值自适应 | 否 |
| 提醒 | 有新作业 / 临期 / 逾期时发邮件 | 否 |

---

## 一行安装

```powershell
# Windows（PowerShell）
irm https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.ps1 | iex
# 国内可用 jsDelivr：
irm https://cdn.jsdelivr.net/gh/123jacj/chaoxing-task-monitor@main/install.ps1 | iex
```

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.sh | bash
```

它会做四件事：**克隆 skill 到 skills 目录 → 装 Python 依赖 → 建运行实例 `~/chaoxing-auto` → 打印下一步**。
装完 skill 就被目标 agent 识别（读 `SKILL.md`），运行实例里直接配置即可。

可选环境变量（按需覆盖）：

| 变量 | 作用 | 默认 |
|------|------|------|
| `CX_SKILLS_DIR` | skills 目录 | 自动探测 `~/.workbuddy/skills`、`~/.dsh/skills`、`~/.claude/skills` |
| `CX_PROJECT` | 运行实例目录 | `~/chaoxing-auto` |
| `CX_PYTHON` | 指定 Python 解释器 | `python` / `python3` |
| `CX_NO_DEPS=1` | 跳过依赖安装 | 不跳过 |

装完后在实例目录里跑：

```powershell
cd ~/chaoxing-auto
python setup.py --guide      # 先看要准备什么
python setup.py              # 14 项配置
python login_once.py         # 登录一次
python scan.py               # 建基线
python daily.py --auto-plan --dry-run
```

> 不用一行安装也行：`git clone` 到 skills 目录后手动 `python scripts/init_project.py <目录>`，效果相同。

## 首次安装：你需要准备什么

| 需要 | 必须吗 | 说明 |
|------|--------|------|
| 学习通账号 | ✅ | 只要能在浏览器登录；本工具**不保存密码**，登录靠你手动一次 |
| Microsoft Edge | ✅ | 复用系统 Edge，免下载 chromium |
| Python + playwright | ✅ | `pip install playwright` 然后 `playwright install msedge` |
| AI Key | ⭕ 可选 | 只有想在"题库没有的题"上自动作答才需要。推荐 DeepSeek：`platform.deepseek.com` → 创建 API Key |
| QQ 邮箱授权码 | ⭕ 可选 | 只有想收邮件提醒才需要。QQ 邮箱 → 设置 → 账户 → 开启 IMAP/SMTP → 生成 16 位**授权码**（不是 QQ 密码） |

> 不填 AI Key 也能用：作业只答题库里有的题，其余留空且**不提交**。
> 不填邮箱也能用：结果只在终端和 `output/*.json` 里。

## 安装四步

```powershell
# 第 0 步：依赖
pip install playwright && playwright install msedge
# 章节测验题面解密（要做测验才需要）
pip install fonttools pillow numpy

# 第 1 步：配置（回答 14 个问题，每项都会说明作用；回车用默认值）
python setup.py            # 只看指引不看问题：python setup.py --guide

# 第 2 步：登录一次（弹真实浏览器窗口，含验证码；脚本不碰账号密码）
python login_once.py

# 第 3 步：建基线（首次扫描，之后才有"新增作业"的概念）
python scan.py

# 第 4 步：先看计划，再正式跑
python daily.py --auto-plan --dry-run
python daily.py --notify --auto-plan
```

## 配置项：含义 / 默认 / 留空会怎样 / 怎么改

| 配置项 | 含义 | 默认 | 留空或默认的后果 |
|--------|------|------|------------------|
| `notify_email` | 提醒邮箱 | 空 | 不发邮件，只在终端输出 |
| `ai_base` | OpenAI 兼容接口 | `https://api.deepseek.com/v1` | 不用 AI |
| `ai_key` | AI Key | 空 | 只靠本地题库 |
| `ai_model` | 模型名 | `deepseek-chat` | — |
| `focus_from` | 只看此日期之后的作业 | 今天 | 不过滤，历史旧账也算 |
| `schedule_windows` | 允许刷课的时间窗（支持跨夜） | 空 | **不限时段** |
| `daily_cap_minutes` | 每日刷课上限（分钟） | 240 | 240 分钟 |
| `max_items_per_run` | 单轮最多推进几节 | 30 | 30 节 |
| `speed_limit` | 视频倍速上限 | 1 | 原速 1x（最安全） |
| `courses` | 只刷这些课程 | 空 | 全部当前学期课程 |
| `submit_min_fill` | 提交所需填充率 | 0.8 | 80% |
| `answer_submit` | 是否自动提交作业 | false | 只填不交 |
| `humanize_delay` | 答题/提交随机延迟（秒） | 0-0 | 不延迟 |
| `deliberate_error_rate` | 故意答错率 | 0 | 不故意错 |

**配置写在哪**：`scripts/config.user.json`（已 `.gitignore`）。

**怎么改**（三种都可以）：

```powershell
python setup.py                       # 重新回答，回车保留原值
python setup.py --show                # 看当前配置（AI Key 脱敏显示）
python setup.py --non-interactive --set schedule_windows="22:30-01:00" --set courses="课程名关键词"
# 或者直接用编辑器改 scripts/config.user.json
```

**改完怎么验证**：

```powershell
python planner.py        # 打印本轮计划 + 7 条决策依据（时间窗不匹配会显示 out-of-window）
python daily.py --auto-plan --dry-run
```

## 三个最常见的设置

| 我想… | 改哪项 |
|-------|--------|
| 只在晚上 22:30 之后跑 | `schedule_windows: [{"start":"22:30","end":"01:00"}]` |
| 只刷《示例课程》 | `courses: ["课程名关键词"]` |
| 先不乱交作业，我自己核对 | `answer_submit: false`，跑完看 `output/homework_report.json` |
| 想更保险（慢一点、别太快） | `speed_limit: 1`、`daily_cap_minutes: 120`、`humanize_delay: [1,3]` |
| 想快点刷完 | `speed_limit: 2`、`daily_cap_minutes: 240`、`humanize_delay: [0,0]` |


---

## 每天自动跑

`daily.py` 是唯一入口，顺序固定：

```
planner（读上轮结果算策略）→ scan（扫描）→ homework（有可交作业先做）→ progress/attach（刷课）→ notify
```

### 策略规则（`planner.py`，可解释、可改）

| 规则 | 判断 | 动作 |
|------|------|------|
| R0 时间窗 | 当前时间是否在 `schedule_windows` 内（支持跨夜） | 不在 → 本轮不执行 |
| R1 作业优先 | 有"未交且未过截止"的作业 | 先做作业（默认最多 3 份） |
| R2 时长预算 | 每日上限 − 今日已用 | 决定本轮分钟数；剩 ≤5 分钟只提醒 |
| R3 驱动选择 | 上轮插件托管是否成功 | 成功→`attach`，失败→`progress` |
| R4 断点定位 | `state/progress.json` 已完成数 | 队列自动跳过，不重播 |
| R5 失败退避 | 上轮刷课报错 | 预算降到 60 分钟，小步验证 |
| R6 阈值自适应 | 上轮题库命中率 | <50% → 提交阈值 +5%（更保守） |

### 挂到定时任务

```powershell
# WorkBuddy / DSH 的定时任务里，prompt 只写：
#   在 <项目目录> 运行 python daily.py --notify --auto-plan，读 output/daily_report.json 汇报
# 时间设成你希望的时间；时间窗由 config.user.json 的 schedule_windows 兜底
```

Windows 计划任务也行：`schtasks /create /tn "cx-daily" /tr "python daily.py --notify --auto-plan" /sc daily /st 08:00`

---

## 两条刷课驱动

| 驱动 | 做法 | 适合 |
|------|------|------|
| `progress.py`（默认） | Playwright 直接驱动 `video`/文档，自己管章节队列 | 无需插件，视频任务全覆盖 |
| `attach.py` | 注入/托管第三方油猴脚本，它答题我推进队列 | 需要章节测验自动作答时 |

`attach.py` 支持两种模式：`--no-inject`（配合已装 Tampermonkey 脚本）与默认（自注入 + GM shim）。

---

## 可选：一个脚本搞定页面内的事

`userscripts/chaoxing-all-in-one.user.js`（约 22 KB）是可独立安装的单文件脚本：
刷课 + 弹题 + 测验/作业 AI 答题 + 达标自动提交 + 自动切章 + 面板设置。

安装：Tampermonkey → 新建脚本 → 粘贴 → `Ctrl+S`。适合"不想跑 Python，只想开浏览器就自动"的场景。

---

## 其他工具

| 脚本 | 用途 |
|------|------|
| `bank_build.py` | 从"已完成/已批阅"作业页抓官方标准答案入库（`--url` 定向、`--llm-fill` 补库） |
| `qbank.py` | 题库：归一化匹配、导入导出、`--dedupe` 去重、`--self-test` |
| `answer.py` | 只作答不刷课：抓题→题库/LLM/规则→填答→自检→暂存/提交 |
| `homework.py` | 作业专用：题库优先 + 插件兜底 + 填充率闸门 + 提交 |
| `notify.py` | QQ 邮箱 SMTP 提醒（`--self-test` 只测连接） |
| `probes/` | 页面结构探测，改版后先用它摸 DOM |

所有脚本都支持 `--self-test`（离线、不联网、不需要账号）。

---

## 常见问题

**Q：会不会被封号 / 被判异常？**
保持 `speed_limit: 1`（原速）、`daily_cap_minutes` 不超过 240、在 `schedule_windows` 里设成你真实会学习的时间段。
本工具不伪造接口与心跳，但平台仍可能通过行为特征判定自动化。

**Q：AI 答题准吗？**
作业页（`work/dowork`）是明文，题库 + LLM 效果不错；章节测验题面是自定义字体混淆，
未装解密插件时本工具**直接跳过不答**，不会瞎填。

**Q：登录多久失效？**
通常 7~10 天。脚本会以退出码 3 明确提示，重跑 `login_once.py` 即可，不保存任何密码。

**Q：换电脑 / 多人使用？**
`config.user.json`、`state/`、`output/` 都被 `.gitignore` 排除，克隆下来跑 `setup.py` + `login_once.py` 即可。

---

## 风险与边界

- 本项目按"本地学习辅助工具"设计，**不保证**符合你所在学校/平台的具体规定；
- 会自动提交作业的功能默认关闭（`answer_submit: false`），开启前请确认可以承担后果；
- 章节测验、人脸识别、扫码验证等场景本工具不绕过，需人工处理；
- 作者不对使用后果负责，请自行评估。

## 许可证

MIT。见 [LICENSE](LICENSE)。
