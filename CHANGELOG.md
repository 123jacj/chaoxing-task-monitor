## v1.9 — 2026-11-29：章节测验字体解密打通（font_decode.py）

- **根因实测**：测验题面被 @font-face font-cxsecret 逐字替换（内联 base64 TTF，仅 54 个 glyph，
  cmap 落在 U+55DC 段生僻字），页面内嵌脚本里**没有明文题目**，必须解密。
- **试错记录**（同一道题、同一份字体）：
  | 方案 | 结果 |
  |------|------|
  | Canvas 24px 二值 + 300 字候选 + 宽阈值 | "命中 100%" 但全是错字（时→对、新→起） |
  | 加自比较 + ratio test | 只会解 27%（195 字里 53 个） |
  | 全字表 20902 + 24px | 形近字崩溃（中→十、党→茕） |
  | 字体轮廓逐点比对（fontTools） | 0% 命中：混淆字体 unitsPerEm=1000，与宋体非同一字形 |
  | **Pillow 64px 灰度 + 归一化向量 + 余弦 + ratio（黑体基准）** | **top1 均值 0.855，还原率 ~95%** |
- **落地**：新增 scripts/font_decode.py（Pillow+numpy+fontTools，字库限定 GB2312 简体，缓存 npz）；
  nswer.py 新增 _ensure_font_map()，抓题前自动解密并注入 window.__CX_FONT_MAP__，
  JS_EXTRACT 抓题时按映射还原 -> 题库/LLM/提交链路天然复用。
- **端到端实测**：1.1 章节测验 5 题全部还原为明文（题干 + 选项 + 题型），
  「人民监督政府」「党的自我革命」「群众路线」100% 正确，仅剩个别形近字（厨/历、乩/战）。
- 依赖新增：pip install fonttools pillow numpy；缺失时测验自动跳过，其余功能不受影响。
# 变更日志（chaoxing-task-monitor）

版本按"能力可用"划分：每个版本都附带离线自测，未通过自测不发布。

## v1.7 — 2026-11-28：每日闭环入口 daily.py

- 新增 `scripts/daily.py`：`scan.py → homework.py（有可交作业时）→ attach.py/progress.py 刷课 → notify.py`
  一条命令跑完，产物 `output/daily_report.json`；`--dry-run` 先看计划。
- "可交作业"过滤：未交 且 未过截止（无截止时间的照做），已截止的不再空跑。
- 退出码：0 顺利 / 3 需重新登录 / 4 有作业未交成或需复核 / 2 某步失败。
- `init_project.py` 部署清单补齐 attach/homework/daily 与 gm_shim、第三方脚本。
- 全自动边界（写进 SKILL.md）：除"登录态过期 / 人脸扫码 / 首次装插件与登录"外，其余全部无人值守。

## v1.6 — 2026-11-28：作业托管（题库优先 + 插件兜底 + 自动提交）

- 新增 `scripts/homework.py`：作业专用托管器，按"能交给插件就交给插件，agent 只做判断"分工：
  1. 打开作业 → 题库（qbank）命中就直接填（**0 token**，不惊动插件）；
  2. 未命中的题 → 点插件面板的「一键生成答案 / 生成答案 / AI 分析」，等它原生预填；
  3. 校验填充率（默认 ≥80% 才继续）→ 点提交 → 确认 → 截图 → 报告。
- 最小 token 设计：每份作业只输出 3~4 行（题目数/题库命中/插件填充率/提交结果），
  题干与选项**不进模型上下文**；agent 只在"是否提交"这一处介入。
- `--bank-only`（完全不叫插件）/ `--min-fill`（提交闸门）/ `--submit`（默认只填不交）/
  `--profile`（复用已装插件的浏览器 profile）。
- 插件能力评估（对 chaoxing-ai-assistant v1.34.3 源码核实）：
  支持作业页（`@match .../work/doHomeWorkNew*`，`chaoxing-homework` / `chaoxing-mooc2-work` adapter，
  单选/多选/判断/填空/简答、图文题、原生预填），提交按钮选择器含 `#submitWork,#submitTest,#submit`；
  但它**不自动提交作业**（文档明确"核对结果后保存或提交"）→ 提交这段正由 `homework.py` 补上。
- 前置条件：插件必须跑在**真实 Tampermonkey** 里。实测 shim 注入时 `loaded=true` 但面板不创建
  （脚本检测宿主环境），DaRin 脚本则只适配旧版 `studentstudy` 页。

## v1.5 — 2026-11-28：整份托管第三方刷课脚本（attach.py）

- 新增 `scripts/attach.py`：**整份注入**第三方油猴脚本，本项目只补"自动化完成"——
  章节队列推进、断点续跑（`state/attach_resume.json`）、90 秒无进展跳过、状态/截图/报告。
  支持 `--profile`（复用真实浏览器 profile）+ `--no-inject`（已在篡改猴里装好脚本时用）。
- 新增 `scripts/userscripts/gm_shim.js`：用 localStorage/fetch 实现 11 个 GM_* 接口，
  让油猴脚本能在 Playwright 里跑（无需安装 Tampermonkey）。
- 内置两份第三方脚本（原样，未裁剪，均为 MIT）：
  `xuexitong-autostudy.user.js`（DaRin1403，84 KB）、`chaoxing-ai-assistant.user.js`（zhu-hailin，1.68 MB）。
- **实测结论（重要）**：
  - DaRin 脚本在旧版 `mooc1/.../mycourse/studentstudy` 页**能**初始化面板（待机→工作中，日志"挂机引擎已启动"），
    但本账号课程走新版 `mooc2-ans/mycourse/stu`，该页脚本不初始化；且直接 goto studentstudy 时任务点 iframe 不加载 → 扫不到任务点。
  - chaoxing-ai-assistant 注入后 `loaded=true`、注入了样式，但面板 `#cx-ai-study-root` 未创建——
    它依赖真实篡改猴环境（README 明确要求开启「允许用户脚本」）。
  - 结论：这两个脚本的正确宿主是**真实 Tampermonkey**，shim 只能跑通部分逻辑。
    托管层已就绪，装好脚本后用 `--profile <Edge User Data> --no-inject` 即可无人值守。
- 已回收的状态上报通道：`http://127.0.0.1:8790/report`（需 `Access-Control-Allow-Private-Network`，
  否则 Chrome 的 Private Network Access 会拦掉 https→127.0.0.1 的 POST）。

## v1.4.2 — 2026-11-28：一个知识点内多任务点遍历 + 测验隔离

- 新增多任务点：进入知识点后按 `#1课程视频 / #2章节测验`（`onclick=changeDisplayContent(n,...)`）逐个切换，
  每个任务点独立等待完成，日志带任务点标签（`4.1/1课程视频 video 08:38/09:31`）。
- **危险修复**：userscript 原先把"章节测验整页"当成视频弹题，自动点选项（可能误提交）。
  现在 `quizGuard()` 只在媒体帧内执行；实测 1.1 章节测验仍为 **"待完成"**，无污染。
- 任务点类型判定（`iframe#iframe` 的 src）：`cards` → 视频/文档，`work|exam|dowork` → 测验（跳过，不自动交）。
- **新发现的硬限制**：章节测验题面使用自定义字体混淆，`innerText` 拿到的是乱码
  （如"新时代党中央嗞造性嗟出战滃思想"）。要自动作答必须先做字体 cmap 反混淆，否则题库/LLM 都读不懂题。
- 实测进度：1.1~3.6 共 14 节视频全部 `done`，任务点数 2 → 1；4.1 起续播。

## v1.4.1 — 2026-11-28：1 倍速真跑通过（示例课程 第 1 讲）+ 三个真实修复

- **实测**：《示例课程》1.1 视频 06:41，**1 倍速**跑完 → `done`，164.8s；平台侧任务点 **2 → 1**（视频已计入完成）。
- 修复 1：**课程公告弹层**（`div.maskDiv.coursenoticepop`）拦截章节条目点击 → 新增 `dismiss_popups()`，
  进入课程页/章节页/点击失败时都先关弹层（点关闭按钮 + 强制 `display:none` + 文本型"我知道了/确定"）。
- 修复 2：**装饰性 `<audio>`（提示音）抢状态**，把视频进度覆盖成 `audio / play() 被拦截` →
  userscript 只认 `duration > 60s` 的 audio；`read_state` 改成按类型打分 `video > pdf/doc > audio > page`。
- 修复 3：**判定以元素为准**，不再只看 URL（`ananas/modules/video` 之外的播放器也能驱动）。
- 新增：`state/progress.json` 断点续跑（`knowledgeId → 完成时间`，`--force` 重跑）；
  `--debug` 打印每个 frame 的 media 检测；`click_item` 失败时自动关弹层重试。
- 实测链路：`studentstudy?chapterId=` → `knowledge/cards?` → `ananas/modules/video/index.html`（真正有 `<video>` 的帧）。

## v1.4 — 2026-11-28：自动刷课（注入式 userscript，省 token）

- 新增 `userscripts/chaoxing-autoplay.user.js`：页面内驱动真实播放器——自动播放、倍速（默认 2.0）、
  被暂停/切屏/弹题后自动续播、弹题自动作答（`first`/`longest`/`bank` 三种策略）、文档自动滚动。
  只驱动不伪造：不构造
  `multimedia/log` 心跳，进度由页面自己上报。
- 新增 `progress.py`：Playwright `add_init_script` 一次注入（对所有 iframe 生效），只做
  "列章节 → 逐个点击 → 等待 → 读 `window.__CX_STATE__`"，每任务点仅两行日志，不调用模型。
- 新增 `probes/explore_progress.py`：摸清 `studentstudy → knowledge/cards → ananas/modules/video|pdf`
  链路与 `div.chapter_item[id^=cur]` 章节树。
- **实测**：示例课程 第 1 讲，视频 16:08，2 倍速下 181 秒推进到 32%
  （`video 05:10/16:08 (32%) x2`），章节清单 49 条带任务点数；dry-run 与实跑均正常。
- 已知限制：pdf module 若 canvas 渲染无滚动容器会记 `no-scroll-container`（已加 body 兜底）；
  部分课程限制倍速（脚本静默接受）；无头模式偶发切屏判定（`--headed` 更稳）。

## v1.3.1 — 2026-11-28：截止时间年份推断再修（用开始时间定位学年）

- 问题：v1.3 的"取离现在最近"规则在跨半年时会误判。`05-18 至 05-25` 在 11 月看，
  明年只差 178 天、今年差 187 天 → 被判成 2027，把已截止作业算成"未来作业"（关注范围多出 1 项）。
- 修法：以"今年"为基准年，截止月日早于开始月日视为跨年；若结果距今超过约 320 天，
  回退一年（覆盖"1 月看到 12-20 截止"的场景）。
- 新增 `tests/test_deadline.py`：6 个真实格式用例，`python tests/test_deadline.py` 全绿。

## v1.3 — 2026-11-28：只关注"从现在开始"的作业

- 新增 `focus.py`：关注时间下限（`config.FOCUS_FROM`，默认当天 0 点；环境变量 `CHAOXING_FOCUS_FROM` 可临时覆盖）。
  - 有截止时间：`deadline < focus` → 归档。
  - 无截止时间：`first_seen < focus` → 归档（教师常不给截止，只能靠首次见到判断）。
- `scan.py`：报告只统计关注范围内的作业，新增 `focus_from` / `archived_count` / `total_all` 字段；`seen_tasks.json` 仍对全量作业更新，归档任务不会在下次被误判成"新增"。
- `answer.py`：新增 `--include-archived`，默认跳过历史旧账，避免对着已截止作业空跑。
- 验证：真实账号 117 项作业 → 关注范围内作业显著收敛，历史 16 项逾期作业归档且不再出现在提醒里。

## v1.2 — 2026-11-28：题库构建（破解）与权威化

- 新增 `bank_build.py`：从"已完成/已互评"作业页抓官方标准答案入库（`source=graded`，0.99），抓不到可 `--llm-fill` 交给模型。
  - 已批阅页结构：`.rightAnswerContent`（正确答案）/`.stuAnswerContent`（我的答案）/`.mark_score`（得分）。
  - 选择题解析不出选项就丢弃；多空填空 `①/(1)` 转 `|||`。
  - 实测：12 份历史作业 → 81 条；单份 26 题作业 → 26/26。
- `qbank.py`：新增 `HIGH_PRIORITY`（manual/import/graded 可覆盖任意旧答案）与 `--dedupe`（同题多键去重，133 → 107 条）。
- `bank_build.py --self-test` + `tests/graded_fixture.html`：验证不会被"我的答案"带偏。

## v1.1 — 2026-11-28：自主作答可用

- 新增 `answer.py`（抓题 → 求解 → 填答 → 自检 → 暂存/提交）与 `qbank.py`（归一化/匹配/规则/LLM）。
- 适配新版作答页：`typename` 定题型、`div.answerBg > span[data]` 定选项、`work/preview` 与"章节任务点未达标"判态。
- 多选题**先清空草稿选中再点选**（实测踩坑：草稿 AD + 点 C,D → 交成 AC，26 题丢 4 题）；新增填答后自检（隐藏 `answer<qid>`/`aria-checked`/输入值三通道）。
- 真实提交 1 份 26 题作业：填答 26/26、提交成功、系统判 82.9 分（21 题全对，4 题因上述 bug、1 题判断失误）。
- `scan.py parse_deadline` 修复年份推断：改为"去年/今年/明年取最近"，解决刚过期作业被算成明年（11 月看 10-27 → 2027）的问题。

## v1.0 — 2026-11-19：扫描与提醒

- `scan.py` 抓"我学的课"当前学期全部作业，增量识别新增/转入未交，逐条抓截止时间分出临期/逾期。
- `notify.py` QQ 邮箱 SMTP 提醒；`login_once.py` 手动登录保存登录态；`init_project.py` 一键部署。
- `references/troubleshooting.md` 记录页面结构、状态语义、退出码。

## 未发布 / 规划中

- 自动刷课（章节任务点、视频进度、文档阅读）：见 `references/course-progress-plan.md`。
- 作业提交后的自动复核（读回批结果、错题反查、题库自愈）：已有手工路径，待脚本化。
