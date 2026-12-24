"""T23-03：升级前代码备份必须原子落名（``.zip.part`` → ``os.replace``）。

证据来源：``t23_kill_harness.py`` 的 ``backup-kill`` 场景——真实子进程在
``updater._backup_code()`` 压包中途被 ``taskkill /F /T`` 杀掉。旧实现直接写
``data/updates/backups/workbench-<ver>-<stamp>.zip``，于是目录里留下一个截断的
zip：文件名完全符合 ``list_backups()`` 的 ``workbench-*.zip`` 匹配规则，界面会把它
当成「可回滚备份」，而它打不开——升级失败后的回滚这条安全网因此失效。

修复口径：只写到 ``.zip.part``，全部条目写完再原子改名；异常立即清理 .part，
最终文件名永不出现半成品。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from backend.services import updater


def _fake_tree(root: Path) -> None:
    (root / "backend").mkdir(parents=True, exist_ok=True)
    for i in range(6):
        (root / "backend" / f"mod_{i}.py").write_text(f"# module {i}\n" * 20, encoding="utf-8")
    (root / "run.py").write_text("print('boot')\n", encoding="utf-8")
    # 受保护项不应进备份
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "app.db").write_bytes(b"sqlite")


@pytest.fixture()
def backup_env(tmp_path, monkeypatch):
    base = tmp_path / "app"
    _fake_tree(base)
    monkeypatch.setattr(updater, "BASE_DIR", base)
    monkeypatch.setattr(updater, "BACKUP_DIR", tmp_path / "backups")
    return base, tmp_path / "backups"


def test_backup_writes_final_zip_atomically(backup_env):
    """正常路径：最终文件名存在、能打开、没有 .part 残留、受保护项未被打包。"""
    _base, backups = backup_env
    path = updater._backup_code()

    assert path.parent == backups
    assert path.name.startswith("workbench-") and path.name.endswith(".zip")
    assert list(backups.glob("*.part")) == []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert z.testzip() is None
    assert "run.py" in names
    assert "backend/mod_0.py" in names
    assert not any(n.startswith("data/") for n in names)


def test_backup_crash_leaves_no_broken_final_zip(backup_env, monkeypatch):
    """备份中途抛错（等价于被强杀）：不能留下名字像正式备份、内容却打不开的 zip。"""
    _base, backups = backup_env
    real_write = zipfile.ZipFile.write
    calls = {"n": 0}

    def flaky_write(self, filename, arcname=None, *a, **kw):
        calls["n"] += 1
        if calls["n"] >= 3:
            raise RuntimeError("taskkill /F /T 命中备份阶段")
        return real_write(self, filename, arcname, *a, **kw)

    monkeypatch.setattr(zipfile.ZipFile, "write", flaky_write)

    with pytest.raises(RuntimeError):
        updater._backup_code()

    assert list(backups.glob("workbench-*.zip")) == []
    assert list(backups.glob("workbench-*.zip.part")) == []


def test_stale_part_is_cleaned_before_next_backup(backup_env):
    """上一次被杀留下的 .part 会在下一次备份开始时清掉，不会一直堆着。"""
    _base, backups = backup_env
    backups.mkdir(parents=True, exist_ok=True)
    stale = backups / "workbench-0.0.0.1-20200101-000000.zip.part"
    stale.write_bytes(b"truncated")

    path = updater._backup_code()

    assert not stale.exists()
    assert path.is_file()
    assert list(backups.glob("*.part")) == []


def test_list_backups_ignores_part_files(backup_env, monkeypatch):
    """界面列的备份只能来自完整 zip：.part 绝不能出现在候选里。"""
    _base, backups = backup_env
    backups.mkdir(parents=True, exist_ok=True)
    (backups / "workbench-0.21.13.0-20261224-101010.zip.part").write_bytes(b"truncated")
    size = updater.list_backups()
    assert size == []

    updater._backup_code()
    listed = updater.list_backups()
    assert len(listed) == 1
    assert listed[0]["name"].endswith(".zip")
