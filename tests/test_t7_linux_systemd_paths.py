"""T7 Linux 部署回归：systemd 单元必须可写 platforms（llama.cpp / 下载缓存）。

真实缺陷（T7-B 发现）：单元只给了 data/models/llama 的写权限，而
backend/config.py 的 platforms_dir 默认在程序根目录 platforms、llama_dir 在其下
llama.cpp；配合 ProtectSystem=full 时，部署 llama.cpp 或写 platforms/.downloads
会直接 EROFS 失败。这里锁住三处来源（包内单元模板、自启生成器、安装脚本）。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_packaged_unit_allows_writing_platforms():
    unit = _text("deploy/local-ai-workbench.service")
    assert "ProtectSystem=full" in unit
    rw = [ln for ln in unit.splitlines() if ln.startswith("ReadWritePaths=")]
    assert len(rw) == 1
    paths = [p.replace("\\", "/") for p in rw[0].split("=", 1)[1].split()]
    for required in ("data", "models", "llama", "platforms"):
        assert f"-__APP_DIR__/{required}" in paths, required
    assert "data" in paths[0]


def _rw_paths(unit: str) -> list[str]:
    """取 ReadWritePaths 列表；Windows 上构造时路径分隔符会变成反斜杠，统一成正斜杠再比较。"""
    line = next(ln for ln in unit.splitlines() if ln.startswith("ReadWritePaths="))
    return [p.replace("\\", "/") for p in line.split("=", 1)[1].split()]


def test_autostart_unit_allows_writing_platforms():
    from backend.services import autostart

    unit = autostart._linux_unit(Path("/opt/wb"), 9100, True)
    assert "-/opt/wb/platforms" in _rw_paths(unit)


def test_install_script_creates_platforms_dir():
    sh = _text("scripts/install-systemd.sh")
    assert '"$APP_DIR/platforms/llama.cpp"' in sh
    # 目录创建必须发生在 chown -R 之前，否则运行用户拿不到写权限
    assert sh.index('"$APP_DIR/platforms/llama.cpp"') < sh.index('chown -R "$APP_USER:$APP_USER" "$APP_DIR"')

    # macOS 安装脚本同样要在首次安装时就建好 platforms/llama.cpp
    mac = _text("scripts/install-launchd.sh")
    assert '"$APP_DIR/platforms/llama.cpp"' in mac


def test_unit_and_autostart_agree_on_writable_roots():
    from backend.services import autostart

    tpl_paths = _rw_paths(_text("deploy/local-ai-workbench.service"))
    auto_paths = _rw_paths(autostart._linux_unit(Path("/opt/wb"), 9100, True))
    # 第一个是数据目录（模板用占位符、生成器用实际 DATA_DIR），后面三个必须一致
    assert len(tpl_paths) == len(auto_paths) == 4
    assert tpl_paths[0].startswith("-__APP_DIR__/data")
    assert auto_paths[0].startswith("-")
    tpl_roots = [p.rsplit("/", 1)[-1] for p in tpl_paths[1:]]
    auto_roots = [p.rsplit("/", 1)[-1] for p in auto_paths[1:]]
    assert tpl_roots == auto_roots == ["models", "llama", "platforms"]
