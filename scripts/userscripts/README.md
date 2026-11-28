# 用户脚本（Tampermonkey / Violentmonkey）

## 文件

| 文件 | 作用 |
|------|------|
| `chaoxing-autoplay.user.js` | 学习通自动刷课：驱动真实播放器（自动播放/倍速/续播）、弹题自动作答、文档自动滚动 |

**只有驱动，没有伪造**：不构造多媒体心跳请求（`multimedia/log` 的 `enc` 签名随版本变，重放还容易被判异常）。
进度由页面自己上报，脚本只做"人在电脑前会做的动作"。

## 用法一：装进篡改猴（手动、最省事）

1. 安装 [Tampermonkey](https://www.tampermonkey.net/)（Chrome/Edge 扩展）；
2. 打开扩展面板 → 添加新脚本 → 把本文件内容整段粘贴 → 保存；
3. 打开学习通任务点页面，脚本自动生效（控制台会打印 `[CX] installed video`）；
4. 想改倍速/弹题策略：在脚本开头 `CFG` 里改 `rate` / `quiz`，或在本机用 `--rate` 交给 progress.py 注入。

`@match` 覆盖 `*.chaoxing.com` 与 `*.edu.cn`；脚本会注入到所有 iframe（视频模块 `ananas/modules/video/index.html` 才是真正有 `<video>` 的地方）。

## 用法二：交给 progress.py 注入（自动化、可批量）

```powershell
$py = "C:/Users/ljc/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
cd <项目目录>

& $py progress.py --course "课程名关键词" --dry-run          # 先看章节清单
& $py progress.py --course "课程名关键词" --max-items 3      # 跑前 3 个
& $py progress.py --course "课程名关键词" --minutes 40 --rate 2
```

`progress.py` 用 Playwright 的 `add_init_script` 一次性注入，对所有 frame 生效；
它只做"点章节 → 等 → 读 `window.__CX_STATE__`"，不参与任何题目推理，**不消耗模型 token**。

## 配置项（脚本内 `CFG`，或 progress.py 的 `--rate/--quiz` 覆盖）

| 键 | 默认 | 说明 |
|----|------|------|
| `rate` / `maxRate` | 2.0 | 目标倍速，站点允许上限会截断（有的课限制 1.5） |
| `mute` | true | 静音（无头环境必须，否则自动播放会被拦） |
| `resume` | true | 被暂停/切屏/弹题后自动续播 |
| `quiz` | `first` | 弹题策略：`first` 选第一个 / `longest` 选最长 / `bank` 查题库 |
| `docScroll` | true | 文档任务点自动滚动 |
| `pollMs` | 1500 | 页面内驱动间隔 |

弹题题库格式：`{"归一化题干": "A"}`，由 progress.py 的 `--bank bank.json` 传入；也可在篡改猴里手写进 `window.__CX_BANK__`。

## 页面状态（供外部读取）

每个 frame 都挂 `window.__CX_STATE__`：

```json
{"kind":"video","duration":968,"current":310,"rate":2,"done":false,
 "quizSeen":0,"quizAnswered":0,"note":"","updated":1795845xxx}
```

`progress.py` 遍历所有 frame 读它，媒体帧优先（`video/audio/pdf/doc`），普通页只作兜底。

## 已知限制

- **文档任务点**：`ananas/modules/pdf` 里若用 canvas 渲染且不产生滚动容器，会记 `note=no-scroll-container`；
  已加 body/scrollingElement 兜底，仍失败时以人工点开确认为准。
- **倍速上限**：部分课程前端限制 1.5x 或禁用倍速，脚本静默失败不做绕过。
- **弹题**：`first` 策略只是"先选第一个"保证不中断；要正确率请配 `--quiz bank` + 题库。
- **切屏检测**：无头模式偶发被判定；`--headed` 更稳。
- 平台改版后先跑 `probes/explore_progress.py` 重新摸结构，再更新选择器。
