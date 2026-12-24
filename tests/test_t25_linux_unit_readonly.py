"""T25 Linux 部署回归：程序目录只读 + 可写目录收敛。

T25-04 要求「程序目录只读、数据/日志/缓存/模型目录可写」，但
`ProtectSystem=full` 只把 `/usr` `/boot` `/etc` 挂成只读，`/opt/local-ai-workbench`
本身仍可写：运行期进程能改写自己的代码与 venv。这里锁住三点：

1. 包内单元模板与 `autostart._linux_unit()` 生成器都必须显式 `ReadOnlyPaths`；
2. 所有 `ReadWritePaths` 都必须落在只读根之内（或就是独立的数据目录），
   不允许出现 `/`、`/*` 这类全局可写例外；
3. 模板里的占位符必须被安装脚本全部替换，否则装出来的单元会带着
   `__APP_DIR__` 字面量启动失败。

说明：本文件只做离线一致性校验，不证明真实主机上的 systemd 沙箱行为；
实机 EROFS 验证在 T25 里因缺少真实主机仍是 BLOCKED。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = "deploy/local-ai-workbench.service"


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _rw_paths(unit: str) -> list[str]:
    line = [ln for ln in unit.splitlines() if ln.startswith("ReadWritePaths=")]
    assert len(line) == 1, "ReadWritePaths 必须只有一行"
    return [p.replace("\\", "/") for p in line[0].split("=", 1)[1].split()]


def _ro_paths(unit: str) -> list[str]:
    line = [ln for ln in unit.splitlines() if ln.startswith("ReadOnlyPaths=")]
    assert len(line) == 1, "ReadOnlyPaths 必须只有一行"
    return [p.replace("\\", "/") for p in line[0].split("=", 1)[1].split()]


def test_template_makes_program_dir_read_only():
    unit = _text(TEMPLATE)
    assert "ProtectSystem=full" in unit
    assert _ro_paths(unit) == ["__APP_DIR__"]


def test_template_writable_paths_are_inside_read_only_root():
    unit = _text(TEMPLATE)
    root = "__APP_DIR__"
    rw = _rw_paths(unit)
    assert len(rw) == 4
    assert rw[0] == "-__APP_DIR__/data"
    for entry in rw:
        path = entry[1:] if entry.startswith("-") else entry
        assert path not in ("/", "/*", root), f"不允许把只读根本身或全盘设为可写：{entry}"
        assert path.startswith(root + "/"), f"{entry} 不在只读根之内"


def test_template_covers_every_runtime_writable_dir():
    """data/models/llama/platforms 是运行期唯一需要写的四类目录。"""
    rw = [e.lstrip("-") for e in _rw_paths(_text(TEMPLATE))]
    for suffix in ("data", "models", "llama", "platforms"):
        assert f"__APP_DIR__/{suffix}" in rw, suffix


def test_autostart_generator_agrees_with_template():
    from backend.services import autostart

    unit = autostart._linux_unit(Path("/opt/wb"), 9100, True)
    assert "ProtectSystem=full" in unit
    assert _ro_paths(unit) == ["/opt/wb"]
    rw = _rw_paths(unit)
    assert len(rw) == 4
    for entry in rw:
        path = entry[1:] if entry.startswith("-") else entry
        assert path not in ("/", "/*", "/opt/wb"), entry
        assert path.startswith("/opt/wb/") or path == str(autostart.DATA_DIR).replace("\\", "/"), entry


def test_unit_carries_no_secrets_and_uses_dedicated_user():
    unit = _text(TEMPLATE)
    lowered = unit.lower()
    for bad in ("password=", "token=", "secret=", "apikey=", "api_key="):
        assert bad not in lowered, bad
    assert "User=__APP_USER__" in unit and "Group=__APP_USER__" in unit
    assert "WantedBy=multi-user.target" in unit


def test_every_template_placeholder_is_substituted_by_installer():
    unit = _text(TEMPLATE)
    installer = _text("scripts/install-systemd.sh")
    placeholders = set(re.findall(r"__[A-Z_]+__", unit))
    assert placeholders, "模板里应至少有一个占位符"
    for name in placeholders:
        assert f"s|{name}|" in installer, f"安装脚本没有替换占位符 {name}"
    # 安装脚本必须真的把模板写进 /etc/systemd/system 并启用
    assert "/etc/systemd/system/local-ai-workbench.service" in installer
    assert "systemctl enable --now local-ai-workbench" in installer
