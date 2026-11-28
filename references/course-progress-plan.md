# 下阶段方案：自动刷课（章节任务点 / 视频 / 文档）评估

评估日期：2026-11-28。当前版本 v1.3.1 只覆盖"作业"，本文评估把能力扩到"课程任务点"的可行性、路线与验收。
结论先说：**可行，且不需要伪造心跳请求**——最稳的路线是驱动真实播放器 + 自动过弹题，把"人点播放、人答题"变成"脚本点播放、脚本答题"。

> **v1.4 已落地（2026-11-28）**：路线 A 已经实现并实测通过。
> - 结构：`mycourse/studentstudy?chapterId=` → `mooc-ans/knowledge/cards?` → `ananas/modules/video|pdf|audio/index.html`（真正的 `<video>` 在 video module 这个 iframe 里）
> - 章节树：`iframe#frame_content-zj → studentcourse`，条目是 `div.chapter_item[id^="cur"]`，`id=cur<knowledgeId>`，文本尾部数字 = 任务点数
> - 实现：`scripts/userscripts/chaoxing-autoplay.user.js`（页面内驱动）+ `scripts/progress.py`（只做点击/等待/读状态）
> - 实测：示例课程 第 1 讲，16:08 的视频在 2 倍速下 181 秒推进到 32%（`video 05:10/16:08 (32%) x2`），注入对所有 iframe 生效，无弹题时 quiz=0
> - 省 token 设计：所有判断在 JS 里，Python 每任务点只输出 2 行日志，不调用模型
> - 待办：文档（pdf module）滚动容器兜底、弹题题库接入实测、P3 断点续跑

## 一、目标与非目标

| 目标 | 非目标 |
|------|--------|
| 章节任务点（视频/音频/文档）进度按平台规则真实增长 | 伪造学习时长、篡改服务端进度 |
| 视频内弹出的题目自动作答（复用 v1.1 的题库） | 绕过平台对"异常学习行为"的判定 |
| 单门课批量跑、断点续跑、进度看板 | 多账号/代刷/售卖 |

## 二、页面与接口（待探测确认）

1. **课程页 → 章节**
   `https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=&clazzid=&cpi=` → 顶部"章节"`nav_content` →
   左栏章节树（`div.chapter_item` / `ul.chapter`），每项带 `chapterId`、`knowledgeId`。
2. **任务点列表**
   课程页点"任务点"/"统计"看得到每章完成度；进度数据来自
   `GET /mooc-ans/mycourse/studentcourse?courseId=&clazzid=` 之类接口（需抓包确认）。
3. **任务点播放页**
   `GET /mooc-ans/knowledge/cards?clazzid=&courseid=&knowledgeid=&num=&isPhone=0&v=...`
   返回 HTML，内部按 `objectid` 挂任务点：
   - 视频：`<video id="video">` 或 `div#video` + `ckplayer`/`ansvideo` 封装
   - 音频：`audio`
   - 文档：`iframe#panView`（PDF/PPT 阅读器）
   - 测验：内嵌 `work`/`exam` 页面（可直接喂给 answer.py）
4. **进度心跳（关键）**
   `POST/GET https://mooc1.chaoxing.com/multimedia/log/a/{cpi}/{objectid}?`
   `clazzId=&courseId=&playingTime=&duration=&clipTime=&objectId=&otherInfo=&enc=...`
   - `enc` 由页面 JS 生成（依赖 `objectid`、`clazzId`、`playingTime` 等），**必须在页面上下文里取**。
   - 视频播完 `playingTime >= duration` 才判定任务点完成；中途退出按已播放时长计。
5. **弹题**
   播放中弹出选择题（`div#ti` / `popup-question`），答错或超时会暂停计进度。答题逻辑可复用 `qbank.solve` + `answer.JS_CHECK`。

## 三、两条技术路线

| 路线 | 做法 | 优点 | 风险 |
|------|------|------|------|
| **A. 驱动真实播放器（推荐）** | Playwright 打开播放页 → `video.muted=true`、`playbackRate=允许上限`、`video.play()`；用 `timeupdate` 监听等待进度；弹题自动作答；全程复用页面自己的心跳 | 心跳/签名天然正确；进度必然记录；改版只影响选择器 | 慢（受倍速上限约束）；需处理切屏检测与弹题 |
| B. 直接重放心跳 | 解析 `enc` 生成逻辑，按固定间隔 POST | 快 | `enc` 会随版本变化；服务端有行为校验；异常易被标记 |

**决定：先做 A，B 仅在 A 被证明不可行时评估**。B 不做"跳过时长"的事——那属于伪造，与平台风控正面冲突。

## 四、里程碑与工时估算

| 阶段 | 内容 | 产出 | 估时 |
|------|------|------|------|
| P0 探针 | `probes/explore_progress.py`：落盘章节树、任务点清单、播放页 DOM、心跳请求样本 | `output/xhr_progress/*` | 0.5 天 |
| P1 视频单点 | `progress.py --url <播放页>`：驱动播放 + 监听完成 + 弹题作答 | 单任务点从 0 → 100% | 1 天 |
| P2 文档/音频 | 文档滚动到底 + 停留满足阈值；音频同视频 | 两种任务点跑通 | 0.5 天 |
| P3 批处理 | `progress.py --course <关键词> --limit N`：章节队列、断点续跑（`state/progress.json`）、失败重试、进度看板 | 单门课一键跑完 | 1 天 |
| P4 测验复用 | 章节内测验直接调 `answer.py`（同一套判态/填答/自检） | 测验也自动化 | 0.5 天 |

合计约 3.5 天（不含改版适配）。P0 必须先做：现在的选择器都是按作业页推断的，刷课页面结构完全没验证过。

## 五、验收标准

1. 平台侧"任务点进度"真实增长（课程统计页/学习通 App 同步可见），不是本地自说自话。
2. 单门课跑完后无"学习行为异常"提示，账号无异常。
3. 中途断线可续跑（`state/progress.json` 记录已完成的 `objectid`）。
4. 日志可回溯：每个任务点的开始/结束时间、耗时、弹题作答记录、失败原因。
5. 与 v1.3 的关注规则一致：只处理当前学期、关注下限之后的课程任务。

## 六、风险与约束

- **时长校验**：平台按 `playingTime` 累计，脚本只能"真实播完"，不能加速超限；倍速上限由课程设置决定（常见 1.0/1.5/2.0）。
- **切屏检测**：部分课程监听 `visibilitychange`，无头浏览器可能触发；需 `--headed` 或保持页面可见。
- **弹题**：答错会中断进度，题库覆盖率决定稳定性 —— 这也是 v1.2 `bank_build.py` 的价值。
- **账号安全**：单账号、单浏览器、单会话；不要并发开多个播放页。
- **课程任务点前置**：作业页会校验"章节任务点未达标"（实测已遇到），刷课完成后作业才能作答 —— 两条能力是互补的，不是替代。

## 七、与现有代码的衔接

```
config.py      新增 PROGRESS_*（倍速上限、单任务点超时、弹题重试次数、是否 headed）
focus.py       复用：只处理当前学期 + 关注下限之后的课程
answer.py      复用判态（dowork/preview/locked）与填答 JS，测验直接复用
qbank.py       复用弹题求解
progress.py    新增：章节队列 + 播放驱动 + 断点续跑 + 看板
probes/explore_progress.py  新增：结构探测，改版先跑它
```

## 八、开发进度

- [x] v1.0 作业扫描与提醒（2026-11-19）
- [x] v1.1 自主作答（2026-11-28，真实提交 26 题/82.9 分）
- [x] v1.2 题库构建与权威化（2026-11-28，107 条官方答案，命中 26/26）
- [x] v1.3 只关注从现在开始的作业（2026-11-28）
- [x] P0 刷课结构探针（`probes/explore_progress.py`，2026-11-28）
- [x] P1 视频任务点跑通（`userscripts/chaoxing-autoplay.user.js` + `progress.py`，实测 2 倍速推进）
- [ ] P2 文档/音频任务点（pdf 滚动容器兜底已有，待真实文档课验证）
- [ ] P3 批处理与断点续跑（`state/progress.json`）
- [ ] P4 章节测验复用 answer.py
