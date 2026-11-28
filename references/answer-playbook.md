# 作业自主作答：结构、题型、题库与排障

实测基线：2026-11-28。`answer.py` 的选择器与题型映射都写死在这份文档对应的代码里；
页面改版导致抓空时，**先跑 `probes/explore_dowork.py` 落盘真实 DOM，再对照本文改代码**。

## 一、作答页抓取路径（answer.py）

实测 2026-11-28 有三种落地页，必须先判态再动作（`open_work_page` 返回状态）：

| 落地页 | 判据 | 能否作答 | answer.py 行为 |
|--------|------|----------|----------------|
| `work/dowork` | 有题 + 有"提交/保存"按钮 | ✅ | `ready`，正常填答 |
| `work/preview` | 有题 + 无提交按钮 / URL 含 preview | ❌ 已截止或已提交 | `preview`，只提取不改动 |
| 章节任务点不足 | 正文含"章节任务点未达标" | ❌ | `locked`，跳过 |

```
未交作业 li[data] 里的详情 URL（work/task?...&workId=...&enc=...）
  -> 跳转后可能是 dowork（可作答）或 preview（只读），以 page.url 为准
  -> 闸门页（"开始作答/继续作答"）由 JS_CLICK_TEXT 逐文本点过（最多 3 轮）
  -> 题目容器（JS_NODES，按优先级）：
       div.questionLi > div.TiMu > div.questionItem > div.mark_item
       > div.singleQuesId > div.quesDetail > h3.mark_name 的最近 div 祖先
  -> 主文档没有题目时遍历 page.frames 找子框架（_detect_frame）
  -> 逐题导出（JS_EXTRACT）：stem / type_hint / options[{letter,text,value,kind}]
       + 控件计数 radios / checks / texts / textareas / editors
```

**新版作答页结构**（2026-11 实测，`typename` 属性 + `div.answerBg` 选项）：

```html
<div class="padBom50 questionLi fontLabel singleQuesId" id="question215108328"
     typename="多选题" data="215108328">
  <h3 class="mark_name colorDeep">1.<span class="colorShallow">(多选题)</span>题干…</h3>
  <input type="hidden" id="answer215108328" value="AD">   <!-- 上次草稿，不是标准答案！ -->
  <div class="stem_answer qtDetail">
    <div class="answerBg" role="checkbox" aria-checked="true" onclick="addMultipleChoice(this)">
      <span data="A" class="num_option_dx">A</span>
      <div class="answer_p">选项文本</div>
    </div>
  </div>
</div>
```

- 题型优先读 `typename` 属性，比文字推断准。
- 选项是 `div.answerBg` + `span[data=字母]` + `.answer_p` 文本，**没有 input**，必须点 `div.answerBg` 才记答案。
- `input#answer<qid>` 是上次草稿，**绝不能当标准答案**（踩过）。
- 提交表单是 `form#submitForm` POST `/mooc-ans/work/addStudentWorkNewWeb?...`，字段 `answer<qid>`。
- 旧版仍用 `ul.Zy_ulTop li > input[type=radio|checkbox]`，两套并存。

## 二、题型映射（qbank.classify 判定 → answer.apply_decisions 落值）

| 题型 | 判定线索 | 落值方式 | 答案规范形式 |
|------|----------|----------|--------------|
| 单选题 | `radios>0`、选项非对错两态 | `JS_CHECK`：按选项 value/文本匹配字母，先点 `li` 再置 `checked=true` + 派发 change/click | `A` |
| 多选题 | `checks>=radios>0`，或 `typename`/声明含"多选" | **先清空草稿选中**，再逐个点选 | `ABD`（升序） |
| 判断题 | 2 个选项且含 正确/错误/对/错；或 `typename=判断题` | 答案 `对/错` 按关键词反查选项字母 | `对` / `错` |
| 填空题 | `texts>0` 且无 area/editor | `JS_FILL`：按空位顺序写值，超出则复用最后一个；派发 input/change/blur | `甲\|\|\|乙` |
| 简答题 | `textareas>0` 或 `editors>0` | `JS_ESSAY`：textarea.value / contenteditable.innerText + input 事件 | 自由文本 |
| 未知 | 以上都判不出 | 不填，标 `needs_review` | — |

关键点：

- 超星把 `input` 隐藏、靠 `li`/`div.answerBg` 的点击切换样式，所以**点击元素 + 强制 `checked` 两步都做**。
- **多选题必须先清空页面已有选中**：页面常带上次草稿（`aria-checked=true` / `checked`），直接点目标会变成 toggle，答案被污染。实测一次 26 题作业因此交成 5 题错（82.9 分）；修复后 `tests/dowork_fixture.html` 第 2 题预选 B 作为回归用例。
- 填空/简答写完必须派发 `input` + `change` + `blur`，否则前端校验认为是未作答。
- 判断题选项 value 常见 `A/B`、`true/false`、`对/错`；`JUDGE_KEYS` + `_to_letters` 三层匹配兜住。
- 填完必须自检（`JS_VERIFY`）：每题的隐藏 `answer<qid>`、`aria-checked` 数、输入值，任一通道有内容才算落值；未落值标 `needs_review` 并阻止提交。

## 三、答案来源优先级（qbank.solve）

```
题型未知            -> 空答案 + needs_review
题库命中            -> source=manual/import/llm/rule（命中记录里的原始来源）
  ① 精确键 key_of()  = sha1(归一化题干 + 排序后的选项文本)
  ② 归一化题干完全相等
  ③ SequenceMatcher 相似度 >= ANSWER_MATCH_THRESHOLD（默认 0.86，长度差 >35% 直接跳过比较）
LLM 兜底            -> source=llm（需 ANSWER_LLM_BASE + ANSWER_LLM_KEY）
规则兜底            -> source=rule（判断题取"对"、单选仅一个选项）
都失败              -> 空答案 + needs_review
```

`needs_review = 置信度 < ANSWER_MIN_CONFIDENCE(0.6) 或 未作答`。
**有 needs_review 时默认拒绝提交**，`--force` 才强制。这是"自主作答"可用的前提：不会静默交半份卷子。

`--policy` 语义（别混）：
| 值 | 题库 | LLM | 规则猜测 | 适用 |
|----|------|-----|----------|------|
| `skip`（默认） | ✅ | ✅（配了就用） | ✗ 不猜 | 只想拿到有把握的答案 |
| `rule` | ✅ | ✅ | ✅ | 兜底交个"不太空"的作业，但要接受判断题猜"对" |
| `llm` | ✗ | ✅ | ✗ | 校验题库质量 / 批量补库 |

## 四、题库（state/question_bank.json）
```json
{
  "version": 1,
  "items": {
    "<sha1>": {
      "stem": "归一化题干", "raw": "原始题干", "type": "单选题",
      "options": ["A、TCP", "B、UDP"],
      "answer": "A", "source": "manual", "confidence": 0.95,
      "hits": 3, "updated_at": "2026-11-28 13:00:00"
    }
  }
}
```

- 归一化规则（`qbank.normalize_stem`）：全角转半角 → 去题号前缀（`1.`/`第3题`）→ 去题型标签（`（单选题）`）→ NFKC → 去全部标点空白 → 小写。因此"1、什么是TCP？"和"什么是tcp"指纹一致。
- 回写时机：`answer.py` 每次真正落到页面的答案都写回，来源与置信度原样记录；`source=manual/import` 或更高置信度会覆盖旧答案，其余只累加 `hits`。
- 导入：`<python> qbank.py --import 文件`
  - JSON：`{"题干": "答案"}` 或完整 `{"items": {...}}`
  - TSV/CSV：`题干<TAB>答案[<TAB>题型]`，`#` 开头为注释
- 统计：`<python> qbank.py --stats`
- 自测：`<python> qbank.py --self-test`（归一化/题型/题库/规则 20 项，不联网）
- 来源优先级（`qbank.HIGH_PRIORITY`）：`manual` / `import` / `graded`（官方批阅答案）可覆盖任意旧答案，`agent` / `llm` / `rule` 只在置信度更高时覆盖。

## 四·补、题库构建/破解（bank_build.py）

题库自增长有三条腿，可叠加：

```
<python> bank_build.py                    # 抓最多 10 份"已完成/已互评"作业的官方标准答案
<python> bank_build.py --limit 40         # 抓更多历史作业，覆盖越大命中率越高
<python> bank_build.py --url "<view URL>" # 定向抓单份（含自己刚交的、已批阅的）
<python> bank_build.py --llm-fill         # 抓不到的题交给 LLM 生成（source=llm，0.75）
<python> bank_build.py --self-test        # 离线夹具自测（不被"我的答案"带偏）
```

**已批阅/已提交查看页（`work/view`）的结构**：

```html
<div class="questionLi" typename="多选题">
  <div class="stuAnswerContent">AC</div>        <!-- 我的答案 -->
  <div class="rightAnswerContent">CD</div>      <!-- 正确答案（权威，source=graded 0.99） -->
  <div class="mark_score">0分</div>             <!-- 得分，可用于错题反查 -->
  <div class="element-invisible-hidden colorGreen">:未来责任; 共同责任;</div>
</div>
```

- 解析顺序：`.rightAnswerContent` → 文本里的"正确答案/参考答案" → 冒号式"答案："（自动跳过含"我的答案"的块）。
- 选择题答案若给的是选项原文（如 `Virtualization`），按选项文本反查字母；**解析不出选项就丢弃**（宁缺勿脏）。
- 多空填空的 `①/(1)` 编号会转成 `|||` 分隔。
- 实测：12 份已完成作业 → 81 条权威条目；单份 26 题已批阅作业 → 26/26 全量入库；非法答案 0 条。
- **错题反查**：先 `bank_build --url <view URL>` 覆盖成官方答案，再 `qbank.py --stats` 看规模；配合 `_score`（把 `.stuAnswerContent` 与 `.rightAnswerContent` 对比）可定位哪几题答错。

## 五、LLM 兜底配置

OpenAI 兼容接口，全部走环境变量（不写进任何文件）：

```powershell
$env:ANSWER_LLM_BASE  = "https://api.deepseek.com/v1"   # 或任意兼容网关
$env:ANSWER_LLM_KEY   = "sk-..."
$env:ANSWER_LLM_MODEL = "deepseek-chat"
```

- 请求：`POST {BASE}/chat/completions`，`temperature=0.1`，要求严格 JSON `{"answer","confidence"}`。
- 解析：剥 ``` 围栏 + 正则取首个 JSON 对象；答案再走 `normalize_answer` 规范到该题型形式。
- 失败（网络/额度/格式）**不抛异常**，最多重试 2 次后降级到规则兜底，报告里 `source` 会体现。
- 用量控制：`--policy skip` 也可用 LLM（题库未命中才调）；`--no-llm` 完全关闭；`ANSWER_MAX_WORKS` 限制每次刷的作业数。

## 六、产物与观测

| 文件 | 内容 |
|------|------|
| `output/answer_report.json` | 逐作业：status/questions/filled/skipped/failed/needs_review/shot + 逐题决策（stem/type/answer/source/confidence/reason） |
| `output/answer_log.jsonl` | 每次运行追加一行汇总，便于长期观察命中率 |
| `output/shots/<workId>_<时间>.png` | 填答后的页面截图，人工复核依据 |
| `output/xhr_dowork/dom_*.json` | `explore_dowork.py` 落盘的题目结构与控件计数 |

## 七、故障速查

| 现象 | 原因 | 处理 |
|------|------|------|
| 退出码 5，`题目结构未识别` | 选择器失效 / 题目在 iframe / 已提交态 | 跑 `explore_dowork.py`，看 `page_*.html`；已提交态会自动跳过（status=已提交(跳过)） |
| 抓到题目但 `filled=0` | 题型判定为未知，或选项 value 不是字母 | 看 report 里 `type`/`reason`；必要时 `explore_dowork.py --index N` 导出该题 HTML |
| 单选点不动 | 只点了 `li` 没置 `checked`，或 `li.click()` 被拦截 | `JS_CHECK` 已两步都做；仍失败则在 `li` 上补 `dispatchEvent('click')` |
| 填空写不进去 | 用了只读输入框或被前端还原 | 确认 `input:not([readonly])`；富文本改用 `JS_ESSAY` 的 editor 分支 |
| 提交后状态没变 | 按钮文本不匹配 / 确认弹窗未点 | `finish()` 的候选文本按页面实际调整；`explore_dowork.py` 会导出按钮清单 |
| 有题始终答不出 | 题库无此题且未配 LLM | 配 LLM，或 `qbank.py --import` 补题库，或 `--policy rule` 只求兜底 |
| `--submit` 被拦 | `needs_review > 0` | 复核 `answer_report.json`，确认后 `--force` |
| 频繁弹"检测到切屏/异常" | 无头浏览器 + 快速切页 | 用 `--headed`，调大 `time.sleep`，单次 `--limit 1` |

## 八、改版后的重定流程

1. `python probes/explore_dowork.py --url "<作业URL>" --index 1`
2. 对照 `output/xhr_dowork/dom_*.json` 的 `question_count` 与 `page_*.html`
3. 改 `answer.py` 的 `JS_NODES` / `JS_EXTRACT` / `JS_CHECK` / `JS_FILL` / `JS_ESSAY`
4. `python answer.py --self-test`：夹具必须仍然全绿（防止改选择器改坏基础链路）
5. `python answer.py --learn --limit 1`：真实页面只读验证，确认题型与答案合理后再 `--submit`
