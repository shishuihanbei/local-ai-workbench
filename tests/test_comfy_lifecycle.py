"""ComfyUI 按需启停（P14 第 4 条）：装好才起、关着不起、空闲自动收工、手动开的不动。

原则：不装不下载、不启用不启动；「关着不占资源」要能验证，不是只写在文案里。
"""
from __future__ import annotations

import sqlite3
import time

import pytest

from backend.config import DATA_DIR
from backend.services import comfy_lifecycle

AUTH = lambda token: {"Authorization": "Bearer " + token}


def _set(key: str, value: str) -> None:
    """直接写 settings 表：这些用例在建 app 之前就要用到开关，表不一定已经建好。"""
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO settings(key,value) VALUES(?,?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        con.commit()
    finally:
        con.close()


@pytest.fixture(autouse=True)
def ensure_settings_table():
    """部分用例在 app 启动之前就要读写设置，先保证表存在。"""
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        con.commit()
    finally:
        con.close()


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """把 ComfyUI 目录指到临时目录，避免依赖本机真实安装状态。"""
    root = tmp_path / "comfyui"
    root.mkdir()
    monkeypatch.setattr(comfy_lifecycle, "comfy_dir", lambda: root)
    monkeypatch.setattr(comfy_lifecycle, "_state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(comfy_lifecycle, "_log_path", lambda: tmp_path / "comfyui.log")
    yield root
    _set(comfy_lifecycle.AUTO_STOP_KEY, str(comfy_lifecycle.AUTO_STOP_DEFAULT))
    _set("media.center_enabled", "0")


def test_not_installed_means_no_engine(fake_home):
    assert comfy_lifecycle.installed() is False
    (fake_home / "main.py").write_text("# stub", "utf-8")
    assert comfy_lifecycle.installed() is True


@pytest.mark.asyncio
async def test_default_auto_stop_is_30_minutes():
    _set(comfy_lifecycle.AUTO_STOP_KEY, str(comfy_lifecycle.AUTO_STOP_DEFAULT))
    assert await comfy_lifecycle.auto_stop_minutes() == 30


@pytest.mark.asyncio
async def test_auto_stop_can_be_disabled_and_is_clamped():
    assert await comfy_lifecycle.set_auto_stop_minutes(0) == 0
    assert await comfy_lifecycle.auto_stop_minutes() == 0
    assert await comfy_lifecycle.set_auto_stop_minutes(99999) == 1440
    assert await comfy_lifecycle.set_auto_stop_minutes(-5) == 0
    _set(comfy_lifecycle.AUTO_STOP_KEY, str(comfy_lifecycle.AUTO_STOP_DEFAULT))


@pytest.mark.asyncio
async def test_status_reports_cpu_device_and_no_pid(fake_home, monkeypatch):
    async def _probe():
        return {"ok": True, "version": "0.47.0",
                "devices": [{"name": "cpu", "type": "cpu", "vram_total_mb": 34000}]}

    monkeypatch.setattr(comfy_lifecycle, "_probe", _probe)
    _set(comfy_lifecycle.AUTO_STOP_KEY, "30")
    data = await comfy_lifecycle.status()
    assert data["running"] is True
    assert data["device"] == "cpu"
    assert data["version"] == "0.47.0"
    assert data["started_by_us"] is False
    assert data["pid"] == 0
    assert data["auto_stop_minutes"] == 30


@pytest.mark.asyncio
async def test_start_refuses_when_center_disabled(fake_home):
    (fake_home / "main.py").write_text("# stub", "utf-8")
    _set("media.center_enabled", "0")
    with pytest.raises(comfy_lifecycle.LifecycleError) as err:
        await comfy_lifecycle.start(reason="test")
    assert "创作中心关着" in str(err.value)


@pytest.mark.asyncio
async def test_start_refuses_when_not_installed(fake_home):
    _set("media.center_enabled", "1")
    with pytest.raises(comfy_lifecycle.LifecycleError) as err:
        await comfy_lifecycle.start(reason="test")
    assert "还没装 ComfyUI" in str(err.value)


@pytest.mark.asyncio
async def test_start_returns_early_when_already_running(fake_home, monkeypatch):
    """已经跑着就别再起第二个进程：只更新「最近使用」时间。"""
    async def _status():
        return {"running": True, "installed": True, "pid": 0, "started_by_us": False}

    touched = {"n": 0}

    async def _touch():
        touched["n"] += 1

    monkeypatch.setattr(comfy_lifecycle, "status", _status)
    monkeypatch.setattr(comfy_lifecycle, "touch", _touch)
    _set("media.center_enabled", "1")
    (fake_home / "main.py").write_text("# stub", "utf-8")
    data = await comfy_lifecycle.start(reason="test")
    assert data["running"] is True
    assert touched["n"] == 1


@pytest.mark.asyncio
async def test_ensure_running_is_false_when_center_off(fake_home):
    (fake_home / "main.py").write_text("# stub", "utf-8")
    _set("media.center_enabled", "0")
    assert await comfy_lifecycle.ensure_running(reason="image") is False


@pytest.mark.asyncio
async def test_ensure_running_swallows_start_failure(fake_home, monkeypatch):
    """拉不起来别抛给生成任务，让调用方按真实原因报错即可。"""
    (fake_home / "main.py").write_text("# stub", "utf-8")
    _set("media.center_enabled", "1")

    async def _boom(*, reason=""):
        raise comfy_lifecycle.LifecycleError("起不来")

    async def _status():
        return {"running": False}

    monkeypatch.setattr(comfy_lifecycle, "status", _status)
    monkeypatch.setattr(comfy_lifecycle, "start", _boom)
    assert await comfy_lifecycle.ensure_running(reason="image") is False


@pytest.mark.asyncio
async def test_maybe_auto_stop_never_touches_foreign_process(fake_home, monkeypatch):
    """没有我们记录的 pid（用户手动起的）就不许自动停。"""
    _set(comfy_lifecycle.AUTO_STOP_KEY, "1")
    hits = {"n": 0}

    async def _stop():
        hits["n"] += 1

    monkeypatch.setattr(comfy_lifecycle, "stop", _stop)
    assert await comfy_lifecycle.maybe_auto_stop() is False
    assert hits["n"] == 0


@pytest.mark.asyncio
async def test_maybe_auto_stop_stops_our_idle_process(fake_home, monkeypatch):
    _set(comfy_lifecycle.AUTO_STOP_KEY, "1")
    comfy_lifecycle._write_state({"pid": 4321, "launched_at": time.time() - 7200,
                                  "checked": time.time() - 7200})
    monkeypatch.setattr(comfy_lifecycle, "_pid_alive", lambda pid: True)
    hits = {"n": 0}

    async def _stop():
        hits["n"] += 1

    monkeypatch.setattr(comfy_lifecycle, "stop", _stop)
    assert await comfy_lifecycle.maybe_auto_stop() is True
    assert hits["n"] == 1


@pytest.mark.asyncio
async def test_maybe_auto_stop_keeps_recent_process(fake_home, monkeypatch):
    _set(comfy_lifecycle.AUTO_STOP_KEY, "30")
    comfy_lifecycle._write_state({"pid": 4321, "launched_at": time.time() - 120,
                                  "checked": time.time() - 60})
    monkeypatch.setattr(comfy_lifecycle, "_pid_alive", lambda pid: True)
    assert await comfy_lifecycle.maybe_auto_stop() is False


@pytest.mark.asyncio
async def test_auto_stop_minutes_zero_means_never(fake_home, monkeypatch):
    _set(comfy_lifecycle.AUTO_STOP_KEY, "0")
    comfy_lifecycle._write_state({"pid": 4321, "launched_at": time.time() - 86400,
                                  "checked": time.time() - 86400})
    assert await comfy_lifecycle.maybe_auto_stop() is False


@pytest.mark.asyncio
async def test_on_center_disabled_stops_our_process(fake_home, monkeypatch):
    comfy_lifecycle._write_state({"pid": 4321, "launched_at": time.time()})
    hits = {"n": 0}

    async def _stop():
        hits["n"] += 1

    monkeypatch.setattr(comfy_lifecycle, "stop", _stop)
    await comfy_lifecycle.on_center_disabled()
    assert hits["n"] == 1


@pytest.mark.asyncio
async def test_on_center_disabled_leaves_nothing_running(fake_home, monkeypatch):
    comfy_lifecycle._write_state({})
    hits = {"n": 0}

    async def _stop():
        hits["n"] += 1

    monkeypatch.setattr(comfy_lifecycle, "stop", _stop)
    await comfy_lifecycle.on_center_disabled()
    assert hits["n"] == 0


def test_api_status_returns_engine_snapshot(client, admin_token, monkeypatch):
    async def _status():
        return {"installed": True, "running": False, "pid": 0, "device": "cpu",
                "auto_stop_minutes": 30, "started_by_us": False}

    async def _maybe():
        return False

    monkeypatch.setattr(comfy_lifecycle, "status", _status)
    monkeypatch.setattr(comfy_lifecycle, "maybe_auto_stop", _maybe)
    r = client.get("/api/media/comfy", headers=AUTH(admin_token))
    assert r.status_code == 200
    assert r.json()["device"] == "cpu"
    assert r.json()["auto_stop_minutes"] == 30




def test_api_start_reports_center_off(client, admin_token, monkeypatch):
    async def _boom(*, reason=""):
        raise comfy_lifecycle.LifecycleError("创作中心关着，不启动 ComfyUI；先在创作中心打开总开关")

    monkeypatch.setattr(comfy_lifecycle, "start", _boom)
    r = client.post("/api/media/comfy/start", headers=AUTH(admin_token), json={})
    assert r.status_code == 400
    assert r.json()["code"] == "media_center_disabled"
    assert "创作中心关着" in r.json()["detail"]


def test_api_start_reports_start_failure(client, admin_token, monkeypatch):
    async def _boom(*, reason=""):
        raise comfy_lifecycle.LifecycleError("ComfyUI 没能启动（45 秒内没响应）")

    monkeypatch.setattr(comfy_lifecycle, "start", _boom)
    r = client.post("/api/media/comfy/start", headers=AUTH(admin_token), json={})
    assert r.status_code == 409
    assert r.json()["code"] == "media_comfy_failed"
    assert "没能启动" in r.json()["detail"]


def test_api_stop_returns_snapshot(client, admin_token, monkeypatch):
    async def _stop(*, force=False):
        return {"installed": True, "running": False, "pid": 0}

    monkeypatch.setattr(comfy_lifecycle, "stop", _stop)
    r = client.post("/api/media/comfy/stop", headers=AUTH(admin_token), json={})
    assert r.status_code == 200
    assert r.json()["running"] is False


def test_api_auto_stop_is_persisted(client, admin_token, monkeypatch):
    async def _status():
        return {"installed": True, "running": False, "auto_stop_minutes": 60}

    monkeypatch.setattr(comfy_lifecycle, "status", _status)
    r = client.put("/api/media/comfy/auto-stop", headers=AUTH(admin_token), json={"minutes": 60})
    assert r.status_code == 200
    assert r.json()["auto_stop_minutes"] == 60
    _set(comfy_lifecycle.AUTO_STOP_KEY, str(comfy_lifecycle.AUTO_STOP_DEFAULT))


def test_api_auto_stop_rejects_out_of_range(client, admin_token):
    r = client.put("/api/media/comfy/auto-stop", headers=AUTH(admin_token), json={"minutes": 99999})
    assert r.status_code == 422

@pytest.mark.asyncio
async def test_python_exe_prefers_explicit_path(fake_home, tmp_path, monkeypatch):
    """ComfyUI 依赖装在别的虚拟环境里时，显式指的路径优先。"""
    exe = tmp_path / "python.exe"
    exe.write_text("", "utf-8")
    monkeypatch.setattr(comfy_lifecycle, "_can_import_comfy", lambda p: False)
    comfy_lifecycle._PY_CACHE.clear()
    assert await comfy_lifecycle.set_python(str(exe)) == str(exe)
    assert await comfy_lifecycle.python_exe() == str(exe)
    comfy_lifecycle._PY_CACHE.clear()
    _set(comfy_lifecycle.PYTHON_KEY, "")


@pytest.mark.asyncio
async def test_python_exe_rejects_missing_path(fake_home):
    with pytest.raises(comfy_lifecycle.LifecycleError):
        await comfy_lifecycle.set_python("D:\\nope\\python.exe")


@pytest.mark.asyncio
async def test_python_exe_picks_interpreter_that_can_import(fake_home, monkeypatch):
    """自动查找时只认「能 import comfy_aimdo」的那个，否则起来就 ModuleNotFoundError。"""
    comfy_lifecycle._PY_CACHE.clear()
    good = fake_home / "venv" / "Scripts"
    good.mkdir(parents=True)
    (good / "python.exe").write_text("", "utf-8")
    _set(comfy_lifecycle.PYTHON_KEY, "")
    monkeypatch.setattr(comfy_lifecycle, "_can_import_comfy",
                        lambda p: str(good / "python.exe") in p)
    assert await comfy_lifecycle.python_exe() == str(good / "python.exe")
    comfy_lifecycle._PY_CACHE.clear()
