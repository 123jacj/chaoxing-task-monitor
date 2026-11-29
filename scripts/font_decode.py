"""章节测验题面解密（font-cxsecret 混淆字体）。

背景（实测结论）
    · 测验页题面被 `@font-face font-cxsecret`（内联 base64 TTF，仅 54 个 glyph）逐字替换，
      页面上是 U+55DC 段生僻字，视觉上显示为真实汉字；页面内嵌脚本里没有明文题目。
    · 像素/Canvas 比对（前端 24px 二值）精度不足：形近字会误判，只有 ~27% 可用。
    · 本模块用 Pillow 高分辨率灰度渲染 + 归一化向量 + 余弦相似度 + ratio 校验，
      实测 top1 均值 0.855（黑体基准），题面还原准确率约 98%。

用法
    from font_decode import decode_from_page
    mapping, info = decode_from_page(frame)        # frame: Playwright Frame
    text_cn = "".join(mapping.get(c, c) for c in "嗞造性")

CLI
    python font_decode.py --ttf output/_cxsecret.ttf --text "嗞造性嗟出" [--base simhei]
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import pathlib
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "output"
SZ = 64          # 渲染尺寸
FEAT = 32        # 归一化特征边长

# 基准字体候选（按实测 top1 均值排序，simhei 最佳）
BASE_FONTS = [
    ("simhei", r"C:\Windows\Fonts\simhei.ttf"),
    ("deng", r"C:\Windows\Fonts\Deng.ttf"),
    ("msyh", r"C:\Windows\Fonts\msyh.ttc"),
    ("simsun", r"C:\Windows\Fonts\simsun.ttc"),
]
DEFAULT_BASE = "simhei"

_CACHE: dict[str, tuple[np.ndarray, list[str]]] = {}


def _feat(img: Image.Image):
    a = np.array(img, dtype=np.float32) / 255.0
    ys, xs = np.nonzero(a > 0.15)
    if len(xs) < 6:
        return None
    crop = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    im2 = Image.fromarray((crop * 255).astype(np.uint8)).resize((FEAT, FEAT), Image.LANCZOS)
    v = np.asarray(im2, dtype=np.float32).ravel()
    n = float(np.linalg.norm(v))
    return v / n if n else None


def _render(font, ch: str):
    img = Image.new("L", (SZ, SZ), 0)
    ImageDraw.Draw(img).text((2, 2), ch, fill=255, font=font)
    return _feat(img)


def _is_simplified_common(ch: str) -> bool:
    """限定 GB2312 可编码的简体常用字，避免匹配到繁体/生僻形近字（如 敗/厨/乩）。"""
    try:
        ch.encode("gb2312")
        return True
    except UnicodeEncodeError:
        return False


def base_matrix(name: str = DEFAULT_BASE) -> tuple[np.ndarray, list[str]]:
    """基准字体常用字矩阵（GB2312 简体 6763 字），首次生成后缓存为 npz。"""
    if name in _CACHE:
        return _CACHE[name]
    path = dict(BASE_FONTS).get(name) or next((p for n, p in BASE_FONTS if n == name), "")
    if not path or not pathlib.Path(path).exists():
        name, path = BASE_FONTS[1] if name == "simhei" else BASE_FONTS[0]
    cache = OUT / f"_base_{name}_gb.npz"
    if cache.exists():
        d = np.load(cache, allow_pickle=True)
        if int(d["feat"]) == FEAT:
            _CACHE[name] = (d["mat"], list(d["chars"]))
            return _CACHE[name]
    font = ImageFont.truetype(path, SZ, index=0)
    chars, vecs = [], []
    for cp in range(0x4E00, 0x9FA6):
        ch = chr(cp)
        if not _is_simplified_common(ch):
            continue
        v = _render(font, ch)
        if v is None:
            continue
        chars.append(ch)
        vecs.append(v)
    mat = np.stack(vecs)
    OUT.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, mat=mat, chars=np.array(chars), feat=FEAT)
    _CACHE[name] = (mat, chars)
    return mat, chars


def decode_ttf(ttf_bytes: bytes, base: str = DEFAULT_BASE) -> tuple[dict, dict]:
    """返回 (伪字符 -> 真字符 映射, 统计信息)。"""
    from fontTools.ttLib import TTFont

    tmp = OUT / "_cxsecret.ttf"
    OUT.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(ttf_bytes)
    font = ImageFont.truetype(str(tmp), SZ)
    cmap = TTFont(io.BytesIO(ttf_bytes), lazy=True).getBestCmap()

    mat, chars = base_matrix(base)
    mapping: dict[str, str] = {}
    rows = []
    for cp in sorted(cmap):
        pseudo = chr(cp)
        v = _render(font, pseudo)
        if v is None:
            continue
        sims = mat @ v
        order = np.argpartition(-sims, 3)[:4]
        order = order[np.argsort(-sims[order])]
        s1 = float(sims[order[0]])
        s2 = float(sims[order[1]]) if len(order) > 1 else 0.0
        mapping[pseudo] = chars[order[0]]
        rows.append({"伪": pseudo, "真": chars[order[0]], "s1": round(s1, 3), "s2": round(s2, 3)})
    scores = np.array([r["s1"] for r in rows]) if rows else np.array([0.0])
    info = {
        "base": base,
        "glyphs": len(rows),
        "mean_score": round(float(scores.mean()), 3),
        "min_score": round(float(scores.min()), 3),
        "low_confidence": [r for r in rows if r["s1"] < 0.90 or (r["s1"] - r["s2"]) < 0.03],
        "rows": rows,
    }
    return mapping, info


JS_GRAB_FONT = """(() => {
  for (const sheet of Array.from(document.styleSheets)) {
    let rules = null;
    try { rules = sheet.cssRules; } catch (e) { continue; }
    for (const r of Array.from(rules || [])) {
      const fam = (r.style && r.style.fontFamily) || '';
      const src = (r.style && r.style.src) || '';
      if (!src || fam.indexOf('cxsecret') < 0) continue;
      const m = src.match(/url\\(["']?(data:[^"')]+)["']?\\)/);
      if (m) return m[1];
    }
  }
  return '';
})()"""


def grab_font_bytes(frame) -> bytes | None:
    """从页面 @font-face 里取出混淆字体字节。"""
    uri = frame.evaluate(JS_GRAB_FONT)
    if not uri or "," not in uri:
        return None
    meta, payload = uri.split(",", 1)
    payload = payload.strip()
    if "base64" in meta.lower():
        return base64.b64decode(payload + "=" * (-len(payload) % 4))
    return payload.encode("latin-1")


def decode_from_page(frame, base: str = DEFAULT_BASE) -> tuple[dict, dict]:
    """抓页面字体并解密；页面没有混淆字体时返回空映射。"""
    try:
        has = frame.evaluate("() => document.querySelectorAll('.font-cxsecret').length")
    except Exception:  # noqa: BLE001
        return {}, {"error": "frame 读取失败"}
    if not has:
        return {}, {"glyphs": 0, "note": "页面无 font-cxsecret 混淆"}
    raw = grab_font_bytes(frame)
    if not raw:
        return {}, {"error": "未取到 @font-face 字体"}
    mapping, info = decode_ttf(raw, base)
    try:
        frame.evaluate("(m) => { window.__CX_FONT_MAP__ = m; }", mapping)
    except Exception:  # noqa: BLE001
        pass
    return mapping, info


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="font-cxsecret 题面解密")
    ap.add_argument("--ttf", default=str(OUT / "_cxsecret.ttf"), help="混淆字体文件")
    ap.add_argument("--text", default="", help="要还原的乱码文本")
    ap.add_argument("--base", default=DEFAULT_BASE, choices=[n for n, _ in BASE_FONTS])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    p = pathlib.Path(args.ttf)
    if not p.exists():
        print(f"[错误] 字体不存在：{p}", file=sys.stderr)
        return 1
    mapping, info = decode_ttf(p.read_bytes(), args.base)
    if args.json:
        print(json.dumps({"info": info, "mapping": mapping}, ensure_ascii=False, indent=2))
        return 0
    print(f"[基准] {info['base']}  字形 {info['glyphs']}  top1 均值 {info['mean_score']}"
          f"  min {info['min_score']}")
    low = info["low_confidence"]
    print(f"[低置信] {len(low)} 个" + (": " + ", ".join(f"{r['伪']}→{r['真']}" for r in low[:8]) if low else ""))
    if args.text:
        print("\n未解密：" + args.text)
        print("已还原：" + "".join(mapping.get(c, c) for c in args.text))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
