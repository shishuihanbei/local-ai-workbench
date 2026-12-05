"""控制台英文覆盖率闸门。

控制台的文案绝大部分直接写在 HTML / JS 里，英文靠 `backend/console/i18n/en.json`
按「中文原文 → 译文」整页替换。这个脚本负责算覆盖率，作为放出 `en` 的前置条件：

    python scripts/console_i18n_coverage.py            # 看报告
    python scripts/console_i18n_coverage.py --strict   # 有缺译就退出码 1（CI / 发版前跑）
    python scripts/console_i18n_coverage.py --list 40  # 顺带列出前 40 条缺译
    python scripts/console_i18n_coverage.py --write-missing tmp/missing.json  # 导出待翻清单

统计口径与前端替换口径一致：HTML 文本节点、HTML 属性值、JS 字符串字面量，
按 strip + 合并空白 + 数字归一（`3` 与 `12` 视为同一条）去重。
带 `${}` 的模板串算「动态文案」，单独计数：它们运行时才拼出来，词表匹配不到，
要翻只能改代码，不计入闸门分子分母。
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "backend" / "console"
DICT = CONSOLE / "i18n" / "en.json"
CJK = re.compile(r"[\u4e00-\u9fa5]")
STR_LIT = re.compile(r"""(['"`])((?:\\.|(?!\1).){0,400}?)\1""", re.S)
TEXT_NODE = re.compile(r">([^<>{}]{2,200})<")
ATTR = re.compile(r'(?:title|placeholder|aria-label|alt)="([^"]*[\u4e00-\u9fa5][^"]*)"')

# JS 里属于「模板拼接 / 代码片段」的痕迹：这些串运行时才拼进 DOM，整段作为
# 词表 key 永远匹配不到纯文本节点，和含 ${} 的动态模板同类，不计入静态分母。
_JS_CODE = re.compile(
    r"function |const |return |\$\(|`|\.join\(|\.map\(|\.filter\(|\.find\("
    r"|\.some\(|\.forEach\(|=>|innerHTML|textContent|await api|// |el\.hidden"
    r"|\.push\(|render|\.splice|\.addEvent|document\.|sel\.|box\.|cards =|ledger"
    r"|hw\.|\.items|\.textContent|^\s*['\"]?\]?,?\s*\[|^\s*: |\}: "
)
_JS_TAG = re.compile(r"<[a-zA-Z/!]")


def normalize(text: str) -> str:
    text = re.sub(r"\d+(\.\d+)?", "#", text)
    return re.sub(r"\s+", " ", text).strip()


def collect() -> tuple[dict[str, set[str]], set[str]]:
    """返回 (归一化文案 → 出现文件集合, 动态文案集合)。"""
    found: dict[str, set[str]] = {}
    dynamic: set[str] = set()
    files = [p for p in CONSOLE.rglob("*")
             if p.is_file() and p.suffix in (".html", ".js") and p.parent.name != "i18n"]
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(ROOT).as_posix()
        candidates: list[str] = []
        if path.suffix == ".html":
            body = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", text)
            candidates += [" ".join(m.group(1).split()) for m in TEXT_NODE.finditer(body)]
            candidates += [m.group(1) for m in ATTR.finditer(body)]
        for m in STR_LIT.finditer(text):
            candidates.append(m.group(2).strip())
        for raw in candidates:
            raw = html.unescape(raw)  # 属性里的 &#10; 在浏览器里就是换行，词表按真实文本写
            if not raw or not CJK.search(raw):
                continue
            if "${" in raw:
                dynamic.add(raw)
                continue
            is_js = path.suffix == ".js"
            if is_js and ("\n" in raw or _JS_CODE.search(raw) or _JS_TAG.search(raw)):
                # JS 模板片段 / 代码残留：靠渲染代码或模板层处理，不计静态分母
                dynamic.add(raw)
                continue
            found.setdefault(normalize(raw), set()).add(rel)
    return found, dynamic


def load_dict() -> dict[str, str]:
    try:
        data = json.loads(DICT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {normalize(str(k)): str(v) for k, v in data.items() if str(k).strip()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="控制台英文覆盖率")
    ap.add_argument("--strict", action="store_true", help="有缺译返回退出码 1")
    ap.add_argument("--list", type=int, default=0, metavar="N", help="列出前 N 条缺译")
    ap.add_argument("--write-missing", metavar="PATH", help="把缺译清单写成 JSON")
    args = ap.parse_args(argv)

    strings, dynamic = collect()
    table = load_dict()
    missing = sorted(k for k in strings if k not in table)
    total = len(strings)
    covered = total - len(missing)
    pct = (covered / total * 100) if total else 100.0

    # 前端会把「已选 3 个」这类变数字的文案按归一化键兜底匹配；数字变体各自有精确词条时
    # （最近 7 / 14 / 30 天）互不干扰，只有缺精确词条时才走兜底并沿用同一份译文。
    by_norm: dict[str, set[str]] = {}
    for key, value in table.items():
        by_norm.setdefault(normalize(key), set()).add(value)
    shared = {k: v for k, v in by_norm.items() if len(v) > 1}

    print(f"词表: {DICT.relative_to(ROOT)}（{len(table)} 条）")
    print(f"静态文案: {total} 条，已翻译 {covered} 条，覆盖率 {pct:.1f}%")
    print(f"动态模板（含 ${{}}，不计入覆盖率）: {len(dynamic)} 条")
    if shared:
        print(f"数字变体分组（各走精确匹配，仅缺精确词条时才用兜底）: {len(shared)} 组")

    by_file: dict[str, int] = {}
    for key in missing:
        for rel in strings[key]:
            by_file[rel] = by_file.get(rel, 0) + 1
    if by_file:
        print("\n缺译最多的文件:")
        for rel, count in sorted(by_file.items(), key=lambda kv: -kv[1])[:12]:
            print(f"  {count:5d}  {rel}")

    if args.list:
        print(f"\n缺译前 {args.list} 条:")
        for key in missing[: args.list]:
            print("  - " + key[:80])

    if args.write_missing:
        out = Path(args.write_missing)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(missing, ensure_ascii=False, indent=0), encoding="utf-8")
        print(f"\n缺译清单已写入 {out}")

    if args.strict and missing:
        print("\n英文词表还没翻完，不要把 en 加进 READY_LOCALES。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
