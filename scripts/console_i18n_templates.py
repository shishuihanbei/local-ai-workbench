"""控制台英文 · 动态文案体检（模板扫描 + 运行时模拟）。

背景
----
控制台文案直接写在 HTML / JS 里，英文靠两层替换：
  1. `console/i18n/en.json`   —— 中文原文 → 译文（整页词表，覆盖静态文案）；
  2. `console/i18n/en.tpl.json` —— 中文模式（`{}` 占位）→ 译文（模板词表，覆盖拼接文案）。

静态文案由 `console_i18n_coverage.py` 算覆盖率；本脚本管第二层：
从源码里扫出所有「运行时才拼出来」的文案，代入样例值，按前端同一套顺序
（精确词表 → 数字归一 → 模板模式）试翻一遍，统计还有多少条会露中文。

    python scripts/console_i18n_templates.py scan          # 打印待翻模板清单
    python scripts/console_i18n_templates.py scan --write p.json
    python scripts/console_i18n_templates.py check          # 运行时体检（有漏翻退出码 1）
    python scripts/console_i18n_templates.py check --list 30
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "backend" / "console"
I18N = CONSOLE / "i18n"
CJK = re.compile(r"[\u4e00-\u9fa5]")
PH = "\x00"
NUM = re.compile(r"\d+(?:\.\d+)?")
# JS 语法残留：字面量段里出现这些说明抓到的不是纯文案
CODEY = re.compile(r"=>|function |\bconst \b|\blet \b|\breturn \b|\)\.join|;\s*$|\(\)|\bawait \b")
# 代码样例行（curl / SDK 示例）：界面里在 <pre>/<code> 中，前端替换会跳过，不计入分母
CODISH = re.compile(r"""["'\\;=]|://|client\.|-H |\bprint\(|\bmodel\b.*\bmessages\b|\{.*:.*\}""")
TAG_OR_ATTR = re.compile(r"""<[^<>]*>""")


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", NUM.sub("#", text)).strip()


# ---------------------------------------------------------------- 扫描
def split_template(body: str) -> list[str]:
    """按 ${...} 切开模板字面量正文，返回字面量段（插值段丢弃）。"""
    segs, buf, i, depth = [], [], 0, 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            buf.append(body[i:i + 2])
            i += 2
            continue
        if depth == 0 and body.startswith("${", i):
            segs.append("".join(buf))
            buf = []
            i += 2
            depth = 1
            continue
        if depth:
            depth += 1 if ch == "{" else (-1 if ch == "}" else 0)
            i += 1
            continue
        buf.append(ch)
        i += 1
    segs.append("".join(buf))
    return segs


def source_files() -> list[Path]:
    return [p for p in CONSOLE.rglob("*")
            if p.is_file() and p.suffix in (".html", ".js") and p.parent.name != "i18n"]


def scan() -> list[str]:
    """扫出所有动态文案模式（`{}` 占位），已去重、去代码残留。"""
    pats: dict[str, int] = {}

    def add(segments: list[str]) -> None:
        if len(segments) < 2 or not any(CJK.search(s) for s in segments):
            return
        if any(CODEY.search(s) for s in segments):
            return
        pat = PH.join(s.replace("\\n", "\n") for s in segments)
        pat = re.sub(r"[ \t]*\n[ \t]*", " ", pat).strip()
        # 拼接链可能带出 ${...} 的残缺花括号，清掉再当文案
        if not os.environ.get("CONSOLE_I18N_KEEP_BRACES"):
            pat = pat.replace("{", "").replace("}", "").strip()
        if CJK.search(pat):
            pats[pat] = pats.get(pat, 0) + 1

    for path in source_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"`((?:[^`\\]|\\.)*)`", text, re.S):
            body = m.group(1)
            if "${" in body:
                add(split_template(body))
        for m in re.finditer(
            r"""(['"])((?:\\.|(?!\1).)*?)\1(?:\s*\+\s*[A-Za-z_$][\w$.\[\]]*\s*\+\s*(['"])(?:\\.|(?!\3).)*?\3)+""",
            text, re.S):
            segs = [html.unescape(s[1]) for s in re.findall(r"""(['"])((?:\\.|(?!\1).)*?)\1""", m.group(0))]
            if len(segs) >= 2:
                add(segs)
    return [p.replace(PH, "{}") for p in sorted(pats, key=lambda k: (-pats[k], k))]


def fragments(pattern: str) -> list[str]:
    """把 HTML 片段型模板拆成浏览器真正会看到的文本段与属性值。"""
    out = []
    for piece in TAG_OR_ATTR.split(pattern):
        piece = piece.strip()
        if piece and CJK.search(piece):
            out.append(piece)
    for m in re.finditer(r'(?:title|placeholder|aria-label|alt|value)\s*=\s*"([^"]*)"', pattern):
        val = m.group(1)
        if CJK.search(val):
            out.append(val)
    return out


# ---------------------------------------------------------------- 运行时模拟
SAMPLES = ["3", "qwen3-8b", "48", "/opt/models", "1.9 GB"]


def load_dict(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items() if str(k).strip() and str(v).strip()}


def load_tpl(path: Path) -> list[tuple[re.Pattern[str], str, int]]:
    """模板词表按「字面量长度」降序编译，长锚点优先命中。"""
    table = load_dict(path)
    items: list[tuple[re.Pattern[str], str, int]] = []
    for key, value in table.items():
        parts = key.split("{}")
        rx = "^" + "(.+?)".join(re.escape(p) for p in parts) + "$"
        try:
            items.append((re.compile(rx, re.S), value, sum(len(p) for p in parts)))
        except re.error:
            continue
    items.sort(key=lambda x: -x[2])
    return items


def resolve(text: str, table: dict[str, str], index: dict[str, str],
            tpl: list[tuple[re.Pattern[str], str, int]]) -> str | None:
    """按前端顺序试翻：精确 → 数字归一（搬数字）→ 模板模式。"""
    key = text.strip()
    if not key:
        return text
    hit = table.get(key)
    if hit is None:
        hit = index.get(normalize(key))
        if hit is not None:
            src, dst = NUM.findall(key), NUM.findall(hit)
            if src and len(src) == len(dst):
                it = iter(src)
                hit = NUM.sub(lambda _m: next(it), hit)
    if hit is None:
        for rx, value, _w in tpl:
            m = rx.match(key)
            if not m:
                continue
            hit = value
            for i, grp in enumerate(m.groups(), start=1):
                hit = hit.replace("{}", grp, 1)
            break
    return hit


def looks_code(piece: str) -> bool:
    """样例代码块 / 解析残片：前端会跳过或不该翻译，不计入分母。"""
    rest = piece.replace("{}", "")
    return bool(CODISH.search(rest))


def check(listing: int = 0, dump: str = "") -> int:
    pattern_file = I18N / "en.tpl.json"
    table = load_dict(I18N / "en.json")
    tpl_table = load_dict(pattern_file)
    index: dict[str, str] = {}
    for k, v in table.items():
        index.setdefault(normalize(k), v)
    tpl = load_tpl(pattern_file)

    all_pats = scan()
    leaks: list[str] = []
    pieces: dict[str, int] = {}
    covered = 0
    for pat in all_pats:
        for piece in (fragments(pat) if ("<" in pat or '="' in pat) else [pat]):
            if CJK.search(piece) and not looks_code(piece):
                pieces[piece] = pieces.get(piece, 0) + 1
    for piece, _n in pieces.items():
        rendered = piece
        for _ in piece.split("{}")[:-1]:
            rendered = rendered.replace("{}", SAMPLES[0], 1)
        if not CJK.search(rendered):
            continue
        out = resolve(rendered, table, index, tpl)
        if out is not None and not CJK.search(out):
            covered += 1
        else:
            leaks.append(piece)

    total = covered + len(leaks)
    pct = (covered / total * 100) if total else 100.0
    print(f"模板词表: {pattern_file.relative_to(ROOT)}（{len(tpl_table)} 条）")
    print(f"动态文案片段: {total} 条，运行时能翻 {covered} 条，覆盖率 {pct:.1f}%")
    if listing:
        print(f"\n漏翻前 {listing} 条:")
        for t in leaks[:listing]:
            print("  - " + t.replace("\n", " ")[:90])
    if dump:
        tpl_side = sorted(p for p in leaks if "{}" in p)
        static_side = sorted(p for p in leaks if "{}" not in p)
        Path(dump).write_text(json.dumps({"tpl": tpl_side, "static": static_side},
                                         ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n待处理: 模板型 {len(tpl_side)} 条 / 静态型 {len(static_side)} 条 -> {dump}")
    if leaks:
        print(f"\n还有 {len(leaks)} 条运行时文案会露中文，不要放出 en。", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="控制台英文动态文案体检")
    ap.add_argument("action", choices=["scan", "check"])
    ap.add_argument("--write", metavar="PATH", help="scan 结果写到文件")
    ap.add_argument("--list", type=int, default=0, metavar="N")
    ap.add_argument("--dump", metavar="PATH", help="check 结果按模板型/静态型分桶写出")
    args = ap.parse_args(argv)
    if args.action == "scan":
        pats = scan()
        print(f"动态模板 {len(pats)} 条")
        if args.write:
            Path(args.write).write_text(json.dumps(pats, ensure_ascii=False, indent=0), encoding="utf-8")
            print(f"已写入 {args.write}")
        else:
            for p in pats[: args.list or 40]:
                print("  " + p[:100])
        return 0
    return check(args.list, args.dump)


if __name__ == "__main__":
    raise SystemExit(main())
