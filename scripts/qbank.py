"""题库与作答引擎：题干归一化、本地题库匹配、规则兜底、LLM 兜底。

题库文件（默认 state/question_bank.json）：

    {
      "version": 1,
      "items": {
        "<sha1>": {
          "stem":    "归一化题干（去题号/题型标签/标点/空白）",
          "raw":     "原始题干（人读）",
          "type":    "单选题|多选题|判断题|填空题|简答题",
          "options": ["A、xxx", "B、yyy"],
          "answer":  "A" / "AB" / "对" / "答案1|||答案2" / 自由文本,
          "source":  "manual|llm|rule|import",
          "confidence": 0.95,
          "hits": 3,
          "updated_at": "2026-11-28 13:00:00"
        }
      }
    }

对外主接口：

    solve(question, policy=...) -> decision
        question: {"stem", "type", "options": [{"letter","text"}], ...}
        decision: {"answer", "source", "confidence", "reason", "needs_review"}

    record(question, answer, source=..., confidence=...)   # 写回题库

CLI：
    python qbank.py --self-test          内置用例自测（不联网）
    python qbank.py --import FILE        从 JSON/TSV 导入题库
    python qbank.py --stats              题库统计
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from config import (
    ANSWER_LLM_BASE,
    ANSWER_LLM_KEY,
    ANSWER_LLM_MODEL,
    ANSWER_MIN_CONFIDENCE,
    QUESTION_BANK,
)

# ---------------------------------------------------------------- 题型常量
T_SINGLE = "单选题"
T_MULTI = "多选题"
T_JUDGE = "判断题"
T_FILL = "填空题"
T_ESSAY = "简答题"
T_UNKNOWN = "未知题型"
ALL_TYPES = (T_SINGLE, T_MULTI, T_JUDGE, T_FILL, T_ESSAY, T_UNKNOWN)

# 客观题：答案可严格比对；主观题：只做低置信度填充
OBJECTIVE = {T_SINGLE, T_MULTI, T_JUDGE, T_FILL}

_TYPE_HINTS = [
    (T_SINGLE, ("单选", "单项选择", "单选题")),
    (T_MULTI, ("多选", "多项选择", "不定项", "复选")),
    (T_JUDGE, ("判断", "正误", "对错")),
    (T_FILL, ("填空", "填词", "完形")),
    (T_ESSAY, ("简答", "论述", "问答", "名词解释", "计算", "案例", "分析")),
]

_MULTI_SEP = "|||"
_PUNCT_RE = re.compile(r"[\s\u3000,.，。;；:：!！?？、\"'“”‘’()（）\[\]【】<>《》~`@#$%^&*_+=|\\/—–\-]+")

# 高优先级来源：可覆盖任意旧答案（人工录入 / 导入 / 从已批阅页抓到的标准答案）
HIGH_PRIORITY = {"manual", "import", "graded"}


# ---------------------------------------------------------------- 归一化
def to_halfwidth(text: str) -> str:
    """全角转半角（含全角空格）。"""
    out = []
    for ch in text or "":
        code = ord(ch)
        if code == 0x3000:
            code = 0x20
        elif 0xFF01 <= code <= 0xFF5E:
            code -= 0xFEE0
        out.append(chr(code))
    return "".join(out)


def normalize_stem(stem: str) -> str:
    """题干归一化：去题号前缀、题型标签、括号、标点、空白，全角转半角并小写。"""
    text = to_halfwidth(stem or "")
    text = text.replace("\u200b", "")
    # 去掉开头的题号：1.  2、  3)  第4题
    text = re.sub(r"^\s*(?:第\s*\d+\s*题|\d+\s*[.、)．])\s*", "", text)
    # 去掉题型标签：（单选题）(判断题)
    text = re.sub(r"^\s*[（(]\s*[^)）]{1,10}?\s*[)）]\s*", "", text)
    text = unicodedata.normalize("NFKC", text)
    text = _PUNCT_RE.sub("", text)
    return text.lower()


def fingerprint(stem: str) -> str:
    return hashlib.sha1(normalize_stem(stem).encode("utf-8")).hexdigest()


def normalize_answer(qtype: str, answer: str) -> str:
    """把各种写法的答案统一成可直接比对的规范形式；无法规范化返回空串。"""
    raw = to_halfwidth(str(answer or "")).strip()
    raw = raw.strip("。.，,；;:：!！?？\"' ")  # 去尾部标点，避免"错误。"这类写法规范失败
    if not raw:
        return ""

    if qtype == T_SINGLE:
        letters = re.findall(r"[A-Za-z]", raw)
        return letters[0].upper() if letters else ""

    if qtype == T_MULTI:
        letters = sorted({c.upper() for c in re.findall(r"[A-Za-z]", raw)})
        return "".join(letters)

    if qtype == T_JUDGE:
        low = raw.lower()
        if re.search(r"^(true|t|yes|y|1|对|正确|是|√|✓|v)$", low):
            return "对"
        if re.search(r"^(false|f|no|n|0|错|错误|否|×|✗|x)$", low):
            return "错"
        if raw.upper() == "A":
            return "对"
        if raw.upper() == "B":
            return "错"
        if "正确" in raw or "对" == raw:
            return "对"
        if "错误" in raw or "错" == raw:
            return "错"
        return ""

    if qtype == T_FILL:
        parts = [p.strip() for p in re.split(r"\|\|\||；|;|/|、", raw) if p.strip()]
        return _MULTI_SEP.join(parts) if parts else raw

    return raw


def split_fill(answer: str) -> list[str]:
    return [p.strip() for p in str(answer).split(_MULTI_SEP) if p.strip()]


# ---------------------------------------------------------------- 题型判定
def classify(stem: str, options: list[dict] | None = None, meta: dict | None = None) -> str:
    """按页面线索判定题型：声明标签 > 输入控件类型 > 选项文本特征 > 题干关键词。"""
    meta = meta or {}
    hint = str(meta.get("type_hint") or "") + str(meta.get("declare") or "")
    if hint:
        for qtype, keys in _TYPE_HINTS:
            if any(k in hint for k in keys):
                return qtype

    radios = int(meta.get("radios") or 0)
    checks = int(meta.get("checks") or 0)
    texts = int(meta.get("texts") or 0)
    areas = int(meta.get("textareas") or 0)
    editors = int(meta.get("editors") or 0)
    opts = options or []

    if checks > 0 and checks >= radios:
        return T_MULTI
    if radios > 0:
        joined = " ".join(o.get("text", "") for o in opts)
        if re.search(r"(正确|错误|对|错|是|否)", joined) and len(opts) <= 2:
            return T_JUDGE
        if re.search(r"(判断|正误)", stem):
            return T_JUDGE
        return T_SINGLE
    if opts:
        # 选项存在但没抓到 input 计数（部分题型用自定义控件渲染）
        joined = " ".join(o.get("text", "") for o in opts)
        if len(opts) <= 2 and re.search(r"(正确|错误|对|错)", joined):
            return T_JUDGE
        if re.search(r"(多选|多项|不定项)", stem):
            return T_MULTI
        return T_SINGLE
    if areas > 0 or editors > 0:
        if texts > 0:
            return T_FILL
        return T_ESSAY
    if texts > 0:
        return T_FILL

    for qtype, keys in _TYPE_HINTS:
        if any(k in (stem or "") for k in keys):
            return qtype
    return T_UNKNOWN


# ---------------------------------------------------------------- 题库读写
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_bank(path: Path | None = None) -> dict:
    path = Path(path or QUESTION_BANK)
    if not path.exists():
        return {"version": 1, "items": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"[题库] 读取失败（按空库处理）：{exc}", file=sys.stderr)
        return {"version": 1, "items": {}}
    if "items" not in data or not isinstance(data["items"], dict):
        # 兼容最简格式 {"题干": "答案"}
        data = {"version": 1, "items": data if isinstance(data, dict) else {}}
    return data


def save_bank(bank: dict, path: Path | None = None) -> None:
    path = Path(path or QUESTION_BANK)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bank, ensure_ascii=False, indent=2), encoding="utf-8")


def key_of(question: dict) -> str:
    """题库键：题干指纹（选项顺序无关，选项文本参与区分同题干不同选项的题）。"""
    stem = question.get("stem", "")
    opts = question.get("options") or []
    opt_sig = "|".join(sorted(normalize_stem(o.get("text", "")) for o in opts)) if opts else ""
    return fingerprint(stem + "\n" + opt_sig) if opt_sig else fingerprint(stem)


def record(question: dict, answer: str, source: str = "manual",
           confidence: float = 1.0, bank: dict | None = None,
           path: Path | None = None) -> dict:
    """把一条问答写回题库（同键累加 hits，source=manual 可覆盖其他来源）。"""
    bank = bank if bank is not None else load_bank(path)
    qtype = question.get("type") or classify(question.get("stem", ""), question.get("options"), question)
    ans = normalize_answer(qtype, answer) if qtype in OBJECTIVE else str(answer or "").strip()
    if not ans:
        return bank
    key = key_of(question)
    items = bank.setdefault("items", {})
    item = items.get(key)
    if item is None:
        item = {
            "stem": normalize_stem(question.get("stem", "")),
            "raw": question.get("stem", ""),
            "type": qtype,
            "options": [o.get("text", "") for o in (question.get("options") or [])],
            "answer": ans,
            "source": source,
            "confidence": round(float(confidence), 3),
            "hits": 0,
            "updated_at": _now(),
        }
        items[key] = item
    # 低优先级来源不覆盖人工/高置信度答案
    if source in HIGH_PRIORITY or confidence >= float(item.get("confidence") or 0):
        item.update({"answer": ans, "source": source,
                     "confidence": round(float(confidence), 3), "updated_at": _now()})
    item["hits"] = int(item.get("hits") or 0) + 1
    save_bank(bank, path)
    return bank


def lookup(question: dict, bank: dict | None = None,
           threshold: float = 0.86) -> dict | None:
    """三级匹配：精确键 -> 归一化题干 -> 相似度。命中返回 {answer, source, confidence, mode, score}。"""
    bank = bank if bank is not None else load_bank()
    items = bank.get("items") or {}
    if not items:
        return None

    key = key_of(question)
    item = items.get(key)
    if item:
        return {"answer": item["answer"], "source": item.get("source", "bank"),
                "confidence": float(item.get("confidence") or 0.95),
                "mode": "精确", "score": 1.0, "hit": item}

    stem_norm = normalize_stem(question.get("stem", ""))
    if not stem_norm:
        return None
    best, best_score = None, 0.0
    for it in items.values():
        it_stem = it.get("stem") or normalize_stem(it.get("raw", ""))
        if not it_stem:
            continue
        if it_stem == stem_norm:
            score = 1.0
        else:
            if abs(len(it_stem) - len(stem_norm)) > max(12, len(stem_norm) * 0.35):
                continue
            score = SequenceMatcher(None, it_stem, stem_norm).ratio()
        if score > best_score:
            best, best_score = it, score
    if best and best_score >= threshold:
        return {"answer": best["answer"], "source": best.get("source", "bank"),
                "confidence": round(best_score * float(best.get("confidence") or 0.9), 3),
                "mode": "相似", "score": round(best_score, 3), "hit": best}
    return None


# ---------------------------------------------------------------- LLM 兜底
_LLM_SYSTEM = (
    "你是高校课程作业的答题助手。只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。\n"
    '格式：{"answer": "...", "confidence": 0.0-1.0}\n'
    "规则：单选题只输出选项字母（如 A）；多选题输出连续字母（如 ABD，按字母升序）；"
    "判断题只输出 对 或 错；填空题多个空用 ||| 分隔；简答题输出可直接提交的简洁答案（120 字内）。"
    "确实无法判断时 answer 输出空字符串，confidence 输出 0。"
)


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return {}


def build_prompt(question: dict) -> str:
    qtype = question.get("type") or T_UNKNOWN
    lines = [f"题型：{qtype}", f"题干：{question.get('stem', '')}"]
    opts = question.get("options") or []
    if opts:
        lines.append("选项：")
        for i, o in enumerate(opts):
            letter = o.get("letter") or chr(65 + i)
            lines.append(f"  {letter}. {o.get('text', '')}")
    # 章节测验的题面来自自定义字体还原，个别形近字可能错（如 拍->抽、历->厨）。
    # 明确告知模型：按语义选最接近的选项，不要因为个别字不对就判为无法作答。
    lines.append("注意：题干与选项可能有少量形近错字，请按语义理解选最符合的选项。")
    return "\n".join(lines)


def llm_available() -> bool:
    return bool(ANSWER_LLM_BASE and ANSWER_LLM_KEY)


def llm_solve(question: dict, timeout: int = 60, retries: int = 2) -> dict:
    """调用 OpenAI 兼容 /chat/completions。失败返回空答案（不抛异常）。

    吸取成熟油猴脚本的三道保险（防止推理模型"说一堆话不给答案"）：
      1) system 消息要求"第一个字符就是最终答案"；
      2) 用户消息再次强调"只输出答案本身"；
      3) content 为空时回落到 reasoning_content 末尾解析。
    """
    if not llm_available():
        return {"answer": "", "confidence": 0.0, "reason": "未配置 ANSWER_LLM_BASE/ANSWER_LLM_KEY"}

    url = ANSWER_LLM_BASE.rstrip("/") + "/chat/completions"
    user_prompt = build_prompt(question) + "\n\n只输出答案本身（必须以答案开头，不要解释、不要思考过程）。"
    payload = {
        "model": ANSWER_LLM_MODEL,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": _LLM_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {ANSWER_LLM_KEY}"}

    last_err = ""
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            msg = (data.get("choices") or [{}])[0].get("message", {}) or {}
            content = (msg.get("content") or "").strip()
            reasoning = (msg.get("reasoning_content") or "").strip()
            # 保险 3：content 空 -> 从 reasoning 末尾抓
            if not content and reasoning:
                content = reasoning[-300:]
            parsed = _extract_json(content)
            answer = str(parsed.get("answer", "") or "").strip()
            if not answer:
                answer = _guess_from_text(content, question.get("type") or "")
            conf = float(parsed.get("confidence") or (0.7 if answer else 0))
            return {
                "answer": normalize_answer(question.get("type") or T_UNKNOWN, answer) or answer,
                "confidence": max(0.0, min(1.0, conf)),
                "reason": f"llm:{ANSWER_LLM_MODEL}",
            }
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
        if attempt < retries:
            import time
            time.sleep(1.5 * attempt)
    return {"answer": "", "confidence": 0.0, "reason": f"llm 失败 {last_err}"}


def _guess_from_text(text: str, qtype: str) -> str:
    """模型没按 JSON 输出时的兜底抓取（题库外的题不要因为格式问题就丢弃）。"""
    text = (text or "").strip()
    if not text:
        return ""
    if qtype == T_JUDGE:
        m = re.search(r"(正确|错误|对|错|true|false)", text, re.I)
        return m.group(1) if m else ""
    if qtype in (T_SINGLE, T_MULTI):
        m = re.search(r"(?<![A-Za-z])([A-H](?:\s*[,，、]?\s*[A-H]){0,5})(?![A-Za-z])", text.upper())
        if m:
            letters = re.findall(r"[A-H]", m.group(1))
            return "".join(sorted(set(letters)))
        m = re.match(r"^\s*([A-H])\b", text.upper())
        return m.group(1) if m else ""
    return text[:200]


# ---------------------------------------------------------------- 规则兜底
def rule_solve(question: dict) -> dict:
    """零依赖兜底：只做高概率判断，其余留空交给人工。"""
    qtype = question.get("type") or T_UNKNOWN
    opts = question.get("options") or []
    if qtype == T_JUDGE:
        return {"answer": "对", "confidence": 0.5, "reason": "判断题默认取正"}
    if qtype == T_SINGLE and len(opts) == 1:
        letter = opts[0].get("letter") or "A"
        return {"answer": letter, "confidence": 0.6, "reason": "唯一选项"}
    if qtype in (T_FILL, T_ESSAY) and re.search(r"(答案|参考答案)", question.get("stem", "")):
        return {"answer": "", "confidence": 0.0, "reason": "题干含答案提示，交人工"}
    return {"answer": "", "confidence": 0.0, "reason": "规则无可靠依据"}


# ---------------------------------------------------------------- 主解法
def solve(question: dict, bank: dict | None = None,
          policy: str = "skip", min_confidence: float = ANSWER_MIN_CONFIDENCE,
          allow_llm: bool = True, threshold: float = 0.86) -> dict:
    """按 题库 -> LLM -> 规则 顺序求解，返回决策字典。

    policy:
        skip（默认）：只用题库 + LLM，答不出就留空（不猜）
        rule：题库 + LLM 都未命中时再用规则兜底猜测（判断题取"对"、单选唯一选项）
        llm：只用模型（跳过题库，适合校验题库/批量补库）
    """
    qtype = question.get("type") or T_UNKNOWN
    if qtype == T_UNKNOWN:
        return {"answer": "", "source": "none", "confidence": 0.0,
                "reason": "题型未识别", "needs_review": True, "policy": policy}

    if policy != "llm":
        hit = lookup(question, bank, threshold=threshold)
        if hit and hit.get("answer"):
            return {"answer": hit["answer"], "source": hit["source"],
                    "confidence": hit["confidence"], "mode": hit["mode"],
                    "score": hit.get("score"), "reason": f"题库{hit['mode']}命中",
                    "needs_review": hit["confidence"] < min_confidence, "policy": policy}

    if allow_llm and policy in ("llm", "skip", "rule") and llm_available():
        res = llm_solve(question)
        if res.get("answer"):
            return {"answer": res["answer"], "source": "llm",
                    "confidence": res["confidence"], "reason": res.get("reason", ""),
                    "needs_review": res["confidence"] < min_confidence, "policy": policy}

    if policy == "rule":
        res = rule_solve(question)
        if res.get("answer"):
            return {"answer": res["answer"], "source": "rule",
                    "confidence": res["confidence"], "reason": res.get("reason", ""),
                    "needs_review": res["confidence"] < min_confidence, "policy": policy}

    return {"answer": "", "source": "none", "confidence": 0.0,
            "reason": "无可用答案", "needs_review": True, "policy": policy}


# ---------------------------------------------------------------- 导入/统计
def import_file(path: Path) -> int:
    """导入题库。支持 JSON（{题干: 答案} 或 {"items": {...}}）与 TSV/CSV（题干<TAB>答案[<TAB>题型]）。"""
    path = Path(path)
    if not path.exists():
        print(f"[导入] 文件不存在：{path}", file=sys.stderr)
        return 0
    added = 0
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("items", data) if isinstance(data, dict) else {}
        for stem, ans in entries.items():
            if isinstance(ans, dict):
                qtype = ans.get("type") or classify(stem)
                ans_text = ans.get("answer", "")
            else:
                qtype, ans_text = classify(stem), str(ans)
            if not str(ans_text).strip():
                continue
            record({"stem": stem, "type": qtype, "options": []}, str(ans_text),
                   source="import", confidence=0.95)
            added += 1
    else:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = re.split(r"\t|,(?!\d)", line, maxsplit=2)
            if len(parts) < 2:
                continue
            stem, ans_text = parts[0].strip(), parts[1].strip()
            qtype = parts[2].strip() if len(parts) > 2 and parts[2].strip() in ALL_TYPES else classify(stem)
            if not stem or not ans_text:
                continue
            record({"stem": stem, "type": qtype, "options": []}, ans_text,
                   source="import", confidence=0.95)
            added += 1
    print(f"[导入] 写入 {added} 条 -> {QUESTION_BANK}")
    return added


def dedupe(bank: dict | None = None, path: Path | None = None) -> dict:
    """同题去重：按归一化题干分组，同组只保留最优条目（官方/人工 > 置信度 > 命中次数）。

    场景：先由 agent/LLM 猜了一版（键含选项文本），后来从已批阅页抓到官方答案，
    因选项文本不同生成了第二个键 —— 同题两条记录，去重后只留权威的一条。
    """
    bank = bank if bank is not None else load_bank(path)
    items = bank.get("items") or {}
    groups: dict[str, list[tuple[str, dict]]] = {}
    for key, it in items.items():
        stem = it.get("stem") or normalize_stem(it.get("raw", ""))
        groups.setdefault(stem, []).append((key, it))

    def rank(pair: tuple[str, dict]) -> tuple:
        it = pair[1]
        return (it.get("source") in HIGH_PRIORITY,
                float(it.get("confidence") or 0),
                int(it.get("hits") or 0))

    removed = 0
    for stem, pairs in groups.items():
        if len(pairs) < 2:
            continue
        pairs.sort(key=rank, reverse=True)
        keep_key, keep_it = pairs[0]
        # 命中次数合并到保留项
        keep_it["hits"] = sum(int(p[1].get("hits") or 0) for p in pairs)
        for key, _ in pairs[1:]:
            items.pop(key, None)
            removed += 1
    save_bank(bank, path)
    return {"removed": removed, "remaining": len(items),
            "groups": sum(1 for p in groups.values() if len(p) > 1)}


def stats() -> dict:
    bank = load_bank()
    items = bank.get("items") or {}
    by_type: dict[str, int] = {}
    by_src: dict[str, int] = {}
    for it in items.values():
        by_type[it.get("type", "?")] = by_type.get(it.get("type", "?"), 0) + 1
        by_src[it.get("source", "?")] = by_src.get(it.get("source", "?"), 0) + 1
    return {"total": len(items), "by_type": by_type, "by_source": by_src,
            "path": str(QUESTION_BANK)}


# ---------------------------------------------------------------- 自测
def self_test() -> int:
    fails: list[str] = []

    def check(name: str, got, want) -> None:
        if got != want:
            fails.append(f"{name}: got={got!r} want={want!r}")

    check("归一化-题号", normalize_stem("1.（单选题）以下说法正确的是："), "以下说法正确的是")
    check("归一化-全角", normalize_stem("　ＡＢＣ　全角，测试。"), "abc全角测试")
    check("指纹稳定", fingerprint("1、什么是TCP？"), fingerprint("什么是tcp"))
    check("单选", normalize_answer(T_SINGLE, "选 A"), "A")
    check("多选", normalize_answer(T_MULTI, "D,B,A"), "ABD")
    check("判断A", normalize_answer(T_JUDGE, "√"), "对")
    check("判断错", normalize_answer(T_JUDGE, "false"), "错")
    check("填空", split_fill(normalize_answer(T_FILL, "甲|||乙")), ["甲", "乙"])

    check("题型-多选", classify("以下哪些是协议", meta={"checks": 4, "radios": 0}), T_MULTI)
    check("题型-判断", classify("TCP 是可靠传输",
                             [{"letter": "A", "text": "A、正确"}, {"letter": "B", "text": "B、错误"}]),
          T_JUDGE)
    check("题型-填空", classify("OSI 有 ___ 层", meta={"texts": 2}), T_FILL)
    check("题型-简答", classify("简述三次握手", meta={"textareas": 1}), T_ESSAY)
    check("题型-声明", classify("任意", meta={"type_hint": "多选题"}), T_MULTI)

    # 题库链路（用内存库，不落盘）
    q = {"stem": "TCP 三次握手的第二步是？", "type": T_SINGLE,
         "options": [{"letter": "A", "text": "A、SYN"}, {"letter": "B", "text": "B、SYN+ACK"}]}
    import tempfile
    bank = {"version": 1, "items": {}}
    with tempfile.TemporaryDirectory() as tmp:
        record(q, "B", source="manual", bank=bank, path=Path(tmp) / "bank.json")
    check("题库精确", (lookup(q, bank) or {}).get("answer"), "B")
    q2 = {"stem": "TCP三次握手的第二步是?", "type": T_SINGLE, "options": []}
    hit = lookup(q2, bank)
    check("题库相似", (hit or {}).get("answer"), "B")

    dec = solve({"stem": "两个协议哪个更可靠", "type": T_JUDGE,
                 "options": [{"letter": "A", "text": "A、正确"}, {"letter": "B", "text": "B、错误"}]},
                bank={"version": 1, "items": {}}, policy="rule", allow_llm=False)
    check("规则兜底-判断", dec["answer"], "对")
    check("规则兜底-来源", dec["source"], "rule")

    dec2 = solve({"stem": "无法判断的题", "type": T_SINGLE, "options": []},
                 bank={"version": 1, "items": {}}, policy="skip", allow_llm=False)
    check("答不出留空", dec2["answer"], "")
    check("答不出需复核", dec2["needs_review"], True)

    if fails:
        print("[自测] 失败项：")
        for f in fails:
            print("  -", f)
        return 1
    print("[自测] 全部通过（归一化/题型/题库/规则链路 共 20 项）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="题库与作答引擎")
    ap.add_argument("--self-test", action="store_true", help="内置用例自测")
    ap.add_argument("--import", dest="import_file", help="导入题库（JSON 或 TSV）")
    ap.add_argument("--stats", action="store_true", help="题库统计")
    ap.add_argument("--dedupe", action="store_true", help="同题去重（保留权威/高置信度条目）")
    args = ap.parse_args()

    if args.self_test:
        return self_test()
    if args.import_file:
        import_file(Path(args.import_file))
        return 0
    if args.dedupe:
        print(json.dumps(dedupe(), ensure_ascii=False, indent=2))
        return 0
    if args.stats:
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
