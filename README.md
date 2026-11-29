# chaoxing-task-monitor

学习通（超星）**作业自动作答**工具。装一个油猴脚本，打开作业列表点一下，它就自己一份份做完并提交。

> ⚠️ 使用前请读文末「风险与边界」。工具只驱动真实页面，不伪造接口与心跳，但自动化行为本身可能与平台规则冲突，后果由使用者承担。

---

## 最快用法（推荐，3 步 5 分钟）

**第 1 步**：浏览器装 [篡改猴 / Tampermonkey](https://www.tampermonkey.net/)

**第 2 步**：篡改猴「管理面板」→ 左上角「**+**」新建脚本 → 清空 → 粘贴
[`userscripts/chaoxing-all-in-one.user.js`](userscripts/chaoxing-all-in-one.user.js) 全文 → `Ctrl+S`

**第 3 步**：打开任意学习通页面，右下角出现「📚 作业全自动」面板：
- 点 `˅` 展开 → 填 **AI Key**（免费方案见下）→ 保存
- 打开**课程作业列表页** → 点「**▶ 开始做作业**」

之后它会：
```
找到所有未交作业 → 进入第 1 份 → AI 逐题作答 → 逐题自检是否真的选中
   → 填充率 ≥ 80% 才提交 → 自动跳到下一份 → 循环到队列跑完
```

面板会逐题打日志（`[1] 单选题 B` 这样的），随时能看它答了什么。

## 免费 AI（够用，不用花钱）

| 服务 | 接口地址 | 模型 | 价格 |
|---|---|---|---|
| **智谱 GLM-4-Flash** ⭐ | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-flash` | **免费** |
| SiliconFlow | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` | 免费额度 |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` | ¥1/百万 tokens |

一次作业（20 题）约 4000 tokens，免费的 GLM-4-Flash 够跑几百次。
拿 Key：智谱 → `bigmodel.cn` → 控制台 → API Keys → 复制完整 Key（形如 `xxxx.yyyy`，**两段都要**）。

## 内置的安全阀（都是踩过的坑）

| 坑 | 处理 |
|----|------|
| 选项字母与页面文本错位（曾导致整题空着提交） | 选项身份**只认 `span[data]` / `input.value`**，绝不用文本匹配 |
| 隐藏字段 `input#answer<qid>` 只是草稿 | 自检只认 **UI 真实选中态**（`aria-checked` / `checked` / `cur`） |
| 提交按钮在页面底部 | 先滚到底 → 多层弹窗确认 → 轮询 8 秒成功标志 |
| 解密错字影响判断 | prompt 明确「题干可能有形近错字，按语义作答」 |
| 章节测验题面是混淆字体 | **默认跳过，不乱答**（`skipQuiz: true`） |
| 重复提交 | 记录已处理 URL，同一份不重复做 |

## 能力边界

| 场景 | 支持 | 说明 |
|------|------|------|
| 作业页（`work/dowork`） | ✅ | 题面明文，AI 答题准确率高，**这是主力场景** |
| 章节测验（`work/doHomeWorkNew`） | ⚠️ 默认跳过 | 题面被 `font-cxsecret` 混淆字体替换；需要字体解密（见下方 Python 版） |
| 视频/文档刷课 | ❌ | 本脚本不做，见下方 Python 版 |
| 人脸识别 / 扫码验证 | ❌ | 不绕过，需人工 |

---

## 可选：Python 版（能力更全，但要装环境）

如果上面的脚本不够用（需要刷课、需要做章节测验、需要定时无人值守），再上这套。

### 一行安装

```powershell
# Windows
irm https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.ps1 | iex
```

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.sh | bash
```

它会：克隆 skill 到 skills 目录 → 装依赖 → 建运行实例 `~/chaoxing-auto` → 打印下一步。

### Python 版独有的能力

| 能力 | 脚本 | 说明 |
|------|------|------|
| **章节测验字体解密** | `font_decode.py` | Pillow 高分辨率灰度 + 黑体基准 + 余弦相似度，题面还原率 ~95% |
| 视频/文档刷课 | `progress.py` / `attach.py` | 内置驱动或托管油猴脚本，断点续跑、自动切章 |
| 每日定时闭环 | `daily.py --auto-plan` | 七条规则自动决策（时间窗/作业优先/时长预算/失败退避/阈值自适应…） |
| 题库沉淀 | `bank_build.py` / `qbank.py` | 从已批阅页抓官方答案入库，同题下次必对 |
| 作业扫描提醒 | `scan.py` / `notify.py` | 新增/临期/逾期，可发邮件 |

### 使用

```powershell
cd ~/chaoxing-auto
python setup.py --guide      # 先看需要准备什么
python setup.py              # 14 项配置（时间窗/倍速/上限/AI Key/提交策略…）
python login_once.py         # 在弹出的窗口里登录一次
python scan.py               # 建基线
python daily.py --auto-plan --dry-run
```

---

## 目录

```
userscripts/chaoxing-all-in-one.user.js   ⭐ 主力：作业全自动油猴脚本（约 19 KB）
scripts/                                    Python 版（可选，能力更全）
  font_decode.py                            章节测验题面解密
  quiz_run.py                               章节测验专用入口
  homework.py / answer.py / qbank.py        作业作答与题库
  progress.py / attach.py                   刷课（内置驱动 / 托管脚本）
  daily.py / planner.py / setup.py           每日闭环、策略规划、配置向导
references/                                 排障与页面结构笔记
tests/                                      离线夹具与自测
```

全部脚本支持离线自测（`--self-test`），CI 会在 Python 3.11/3.12 上跑四套自测。

## 风险与边界

- 本项目按「本地学习辅助工具」设计，**不保证**符合你所在学校/平台的具体规定；
- 自动提交默认开启（脚本面板可关），提交后不可修改 —— 首次使用建议先看它答一轮再决定；
- 章节测验、人脸识别、扫码验证等场景不绕过，需人工处理；
- AI 生成的答案不保证正确，重要的作业请复核；
- 作者不对使用后果负责，请自行评估。

## 许可证

MIT。见 [LICENSE](LICENSE)。
