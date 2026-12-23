"""T6 正式交付回归：安装包内容、安装器卸载清理、卸载数据保护与运维文档一致性。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_build_release_ships_docs_and_ops_scripts():
    ps = _text("scripts/build_release.ps1")
    # 普通部署人员拿到包后，README 链接的 docs/ 与 Linux/macOS 自启脚本必须存在
    assert '"docs"' in ps
    assert '"restart.sh"' in ps
    assert '"recover-admin-role.py"' in ps
    assert 'install-systemd.sh' in ps and 'install-launchd.sh' in ps
    # 测试依赖清单不随正式包发布
    assert '"requirements-dev.txt"' not in ps


def test_release_ships_update_journal_for_transactional_upgrade():
    """T12：升级事务日志模块必须随包发布。

    更新执行器（data/updates/apply_update.py）会在运行时 import 程序根目录的
    update_journal；少了它就会静默退回非事务替换，被强杀后留下新旧混合目录。
    """
    ps = _text("scripts/build_release.ps1")
    assert '"update_journal.py"' in ps, "build_release.ps1 必须把 update_journal.py 打进包里"
    dockerfile = _text("Dockerfile")
    assert "COPY update_journal.py" in dockerfile, "容器里也要有，否则 run.py 启动恢复直接 skip"


def test_build_release_accepts_absolute_outdir():
    """T20：-OutDir 传绝对路径时不能拼成 <root>\\D:\\... 而直接崩。

    发布/验收时把包产物直接写进证据目录是常规用法，脚本必须用 IsPathRooted
    分支把绝对路径标准化，而不是无脑 Join-Path（否则 New-Item 报
    "The given path's format is not supported"，包根本生不出来）。
    """
    ps = _text("scripts/build_release.ps1")
    assert "IsPathRooted" in ps, "build_release.ps1 必须识别绝对 -OutDir"
    assert "[System.IO.Path]::GetFullPath($OutDir)" in ps
    assert "Join-Path $root $OutDir" not in ps.replace(
        "$outPath = Join-Path $root $OutDir", ""), "绝对路径分支之外才能 Join-Path"


def test_build_release_absolute_outdir_produces_package():
    """在 Windows 上真跑一次：绝对 -OutDir 必须产出含 update_journal.py 的 zip。"""
    import shutil
    import subprocess
    import sys
    import tempfile
    import zipfile

    if sys.platform != "win32":
        import pytest

        pytest.skip("build_release.ps1 只在 Windows 上执行")
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        import pytest

        pytest.skip("没有 PowerShell，跳过打包实跑")
    out = Path(tempfile.mkdtemp(prefix="t20-outdir-"))
    try:
        proc = subprocess.run(
            [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(ROOT / "scripts" / "build_release.ps1"), "-OutDir", str(out)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=600)
        assert proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")
        zips = list(out.glob("*.zip"))
        assert zips, "绝对 -OutDir 下没有产出 zip"
        with zipfile.ZipFile(zips[0]) as zf:
            names = zf.namelist()
        assert any(n.endswith("update_journal.py") for n in names)
        assert any(n.endswith("backend/services/update_runner.py") for n in names)
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_installer_uninstall_cleans_shell_entry_but_keeps_user_data():
    iss = _text("deploy/windows/local-ai-workbench.iss")
    assert '{userdesktop}\\AI 工作台.wbapp' in iss
    assert '{app}\\data\\.desktop_shortcuts' in iss
    assert "Software\\Classes\\AIWorkbench.App" in iss
    assert 'Name: "{app}\\data\\workbench.db"' not in iss
    assert 'Name: "{app}\\models"' not in iss
    assert 'Name: "{app}\\downloads"' not in iss


def test_uninstall_bat_never_deletes_kept_data_or_self_on_cancel_or_dryrun():
    bat = _text("uninstall.bat")
    # 旧缺陷：DryRun/取消也无条件删 uninstall.ps1；KeepData 时 rmdir 整目录连 data 一起删
    assert 'if exist "%~dp0backend" goto end' in bat
    assert 'if exist "%~dp0data" goto end' in bat
    assert 'if exist "%~dp0models" goto end' in bat
    # 删除脚本和 rmdir 必须位于所有保留项检查之后
    first_guard = bat.index('if exist "%~dp0data" goto end')
    assert bat.index('del /f /q "%~dp0uninstall.ps1"') > first_guard
    assert bat.index('rmdir /s /q "%~dp0"') > first_guard
    assert bat.index('del "%~f0"') > bat.index('if exist "%~dp0downloads" goto exit')


def test_uninstall_scripts_clear_only_runtime_desktop_marker():
    ps = _text("uninstall.ps1")
    sh = _text("uninstall.sh")
    assert '.desktop_shortcuts' in ps and 'Remove-Item -LiteralPath $marker' in ps
    assert 'data/.desktop_shortcuts' in sh


def test_deployment_runbook_covers_required_operations_and_matches_real_cli():
    doc = _text("docs/deployment-runbook.md")
    for heading in [
        "## 1. 安装指南", "## 2. 首次启动指南", "## 3. 管理员初始化指南", "## 4. 日常启动、停止与重启",
        "## 5. 配置修改指南", "## 6. Provider 配置指南", "## 7. 数据备份指南", "## 8. 数据恢复指南",
        "## 9. 升级指南", "## 10. 回滚指南", "## 11. 故障排查指南", "## 12. 日志定位指南",
        "## 13. 卸载指南", "## 14. 数据迁移注意事项", "## 15. 安全配置与生产部署注意事项",
    ]:
        assert heading in doc
    # 与实际脚本一致：PORT 环境变量启动、-Port 启动、ConfirmDanger 恢复、安装器保留数据
    assert "PORT=9210 ./start.sh" in doc
    assert "./start.sh --port" not in doc
    assert "恢复数据" in doc
    assert "/api/system/restore/stage" in doc
    assert "workbench.db" in doc and "secret.key" in doc and "models" in doc
    assert "0.0.0.0" in doc and "-HostAddr 127.0.0.1" in doc


def test_readme_and_install_docs_no_longer_advertise_removed_restore_or_old_schema():
    readme = _text("README.md")
    assert "当前最新是 43" not in readme
    assert "当前最新是 47" in readme
    assert "docs/deployment-runbook.md" in readme
    assert "旧的 `POST /api/system/restore` 直传已关闭" in readme or "旧直传恢复已关闭" in readme
    win = _text("docs/install-windows.md")
    assert "恢复数据" in win
    assert "unins000.exe" in win
    assert "deployment-runbook.md" in win
    assert "AI 工作台.url" not in win