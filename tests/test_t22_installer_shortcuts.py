"""T22-01：安装器创建的快捷方式必须在卸载时被清理（回归护栏）。

背景：T21 卸载后桌面残留 `本地 AI 工作台.lnk`，指向已删的 start.bat。
T22 实测确认成因是「安装器的 [Icons] 条目只靠卸载记录回收」：覆盖安装留下旧卸载
记录时，这批图标不在新卸载器的清单里，卸载后就变成失效快捷方式。

本用例不跑 Inno（CI 上没有 ISCC），只做静态一致性校验：
1. [Icons] 里每条落在桌面/开始菜单的快捷方式，都要在 [UninstallDelete] 里有同名显式声明；
2. [UninstallDelete] 不得用 `*.lnk` 之类通配符（避免误删用户自己的快捷方式）；
3. 首次启动写入的自定义入口（.wbapp/.url）与「只建一次」标记仍要被清理。
真实安装/卸载行为由 t22-evidence 的真实安装包验收覆盖。
"""
from __future__ import annotations

import re
from pathlib import Path

ISS = Path(__file__).resolve().parents[1] / "deploy" / "windows" / "local-ai-workbench.iss"


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].lower()
            sections.setdefault(current, [])
            continue
        if current:
            sections[current].append(line)
    return sections


def _entries(lines: list[str]) -> list[str]:
    """把跨行的 Inno 条目（行尾 \\ 续行）拼成单条。"""
    out: list[str] = []
    buf = ""
    for line in lines:
        if line.endswith("\\"):
            buf += line[:-1].strip() + " "
            continue
        out.append((buf + line).strip())
        buf = ""
    if buf:
        out.append(buf.strip())
    return out


def _field(entry: str, key: str) -> str:
    m = re.search(rf'(?:^|;\s*){key}:\s*("(?:[^"]*)"|[^;]+)', entry, re.IGNORECASE)
    if not m:
        return ""
    return m.group(1).strip().strip('"')


def _iss() -> tuple[dict[str, list[str]], str]:
    text = ISS.read_text(encoding="utf-8")
    return _sections(text), text


def test_icon_entries_are_declared_for_uninstall() -> None:
    sections, _ = _iss()
    icons = _entries(sections.get("icons", []))
    assert icons, "[Icons] 段为空，说明 .iss 结构变了"

    uninstall = [e.lower() for e in _entries(sections.get("uninstalldelete", []))]
    missing: list[str] = []
    for entry in icons:
        name = _field(entry, "Name")
        if not name.startswith("{"):
            continue
        target = name
        if "{" not in name.split("}")[-1] or not name.lower().endswith((".lnk", ".url", ".wbapp")):
            target = name + ".lnk"  # 快捷方式条目省略扩展名时 Inno 落成 .lnk
        if not any(f'name: "{target.lower()}"' in u for u in uninstall):
            missing.append(target)
    assert not missing, f"这些 [Icons] 条目卸载时不会被清理：{missing}"


def test_uninstall_delete_does_not_use_wildcards() -> None:
    sections, _ = _iss()
    for entry in _entries(sections.get("uninstalldelete", [])):
        name = _field(entry, "Name")
        assert "*" not in name and "?" not in name, f"卸载清理不能带通配符：{entry}"


def test_runtime_desktop_entry_and_marker_are_cleaned() -> None:
    sections, _ = _iss()
    uninstall = " ".join(_entries(sections.get("uninstalldelete", []))).lower()
    assert "{userdesktop}\\ai 工作台.wbapp" in uninstall
    assert "{userdesktop}\\ai 工作台.url" in uninstall
    assert "{app}\\data\\.desktop_shortcuts" in uninstall


def test_runtime_shortcut_legacy_names_cover_lnk() -> None:
    """运行时「删除图标」也要能顺手清掉历史 .lnk，避免和安装器图标混在一起。"""
    src = (ISS.parent.parent.parent / "backend" / "services" / "shortcuts.py").read_text(encoding="utf-8")
    assert '".lnk"' in src or "'.lnk'" in src
    assert "def _legacy_names" in src


def test_payload_dir_is_overridable_and_defaults_to_repo_dist() -> None:
    """T22-04：payload 目录必须可覆盖，默认仍指向仓库 dist\\payload。

    背景：`[Files] Source` 原先硬编码 `..\\..\\dist\\payload\\*`。用
    `build_release.ps1 -OutDir <别处>` 建 payload 再 ISCC，编译出的 setup.exe 会
    静默打包 dist 里的旧内容，与同一轮产出的绿色 zip 不一致（T22 实测踩到）。
    """
    text = ISS.read_text(encoding="utf-8")
    assert "#ifndef PayloadDir" in text and '#define PayloadDir "..\\..\\dist\\payload"' in text, \
        "PayloadDir 默认值必须仍是仓库 dist\\payload"
    section = _sections(text).get("files", [])
    assert section, "[Files] 段为空"
    sources = [_field(e, "Source") for e in _entries(section)]
    assert "{#PayloadDir}\\*" in sources, f"[Files] Source 必须引用 {{#PayloadDir}}：{sources}"
    assert not any(s.lower().startswith("..\\..\\dist\\payload") for s in sources), \
        "[Files] 里不能再出现硬编码的 dist\\payload 路径"
