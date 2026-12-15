"""UI-04-06 移动端与语音联合验收的 pytest 装配。

和 tests/test_e2e_smoke.py 一样：默认跳过，`WORKBENCH_E2E=1` 才真起浏览器。
区别是这里额外要求浏览器带假音频设备（Chromium 的 virtual audio capture），
并且所有结果都要落成分类明确的结构化证据。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_mobile_voice._support import (  # noqa: E402
    Evidence, SIM_MIC_LIMITS, artifacts_dir, close_context, ensure_probe_wav,
    launch_browser, start_app_server, stop_app_server, wav_facts,
)

E2E_ON = os.getenv("WORKBENCH_E2E") == "1"
HERE = Path(__file__).resolve().parent


def pytest_collection_modifyitems(config, items):
    if E2E_ON:
        return
    skip = pytest.mark.skip(reason="移动端与语音验收默认跳过；设 WORKBENCH_E2E=1 才跑")
    for item in items:
        if str(item.fspath).startswith(str(HERE)):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def mv_evidence() -> Evidence:
    return Evidence()


@pytest.fixture(scope="session")
def mv_server():
    server = start_app_server()
    try:
        yield server
    finally:
        stop_app_server(server)


@pytest.fixture(scope="session")
def mv_pw():
    """整个会话只开一个 sync_playwright 句柄。

    每个浏览器 fixture 各自 `with sync_playwright()` 会撞在一起
    （sync API 不允许在同一线程里并存两个实例），所以句柄提到这里共用。
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


def _launch(mv_pw, *, fake_audio: bool = False, deny_prompt: bool = False):
    handle = launch_browser(mv_pw, fake_audio=fake_audio, deny_prompt=deny_prompt)
    try:
        yield handle
    finally:
        handle.close()


@pytest.fixture(scope="session")
def mv_browser(mv_pw):
    """不带音频参数的干净 Chromium：只用于布局/Composer 这类纯前端验收。"""
    yield from _launch(mv_pw)


@pytest.fixture(scope="session")
def mv_audio_browser(mv_pw):
    """带假音频设备（--use-fake-device-for-media-stream + 自备 WAV）的 Chromium。

    这不是真实麦克风：权限是 `--use-fake-ui-for-media-stream` 自动放的，
    不能当作「用户手动授权」的证据。
    """
    yield from _launch(mv_pw, fake_audio=True)


@pytest.fixture(scope="session")
def mv_audio_denied_browser(mv_pw):
    """同样的假音频设备，但用 `--deny-permission-prompts` 让浏览器真实拒绝授权。"""
    yield from _launch(mv_pw, fake_audio=True, deny_prompt=True)


@pytest.fixture(scope="session")
def mv_audio_facts() -> dict:
    return wav_facts(ensure_probe_wav())


@pytest.fixture(scope="session")
def mv_artifacts() -> Path:
    return artifacts_dir()


@pytest.fixture(scope="session", autouse=True)
def mv_environment_notes(mv_evidence: Evidence, mv_audio_facts):
    """把环境层面的事实先记一笔：哪些是真机/真麦，哪些根本没有。"""
    mv_evidence.add(
        test_id="env-real-device-000",
        device_mode="REAL_DEVICE",
        microphone_mode="NOT_TESTED",
        scenario="real_device_matrix",
        status="NOT_RUN",
        transcription_mode="NOT_TESTED",
        evidence=["运行说明：本机与 CI 均无 iOS/Android 真实设备接入"],
        limitations=["NOT_RUN_NO_REAL_DEVICE：没有 iOS Safari / Android Chrome 真机",
                     "Chromium 模拟结果不得替代真机结论"],
    )
    mv_evidence.add(
        test_id="env-real-mic-000",
        device_mode="NOT_TESTED",
        microphone_mode="REAL_MICROPHONE",
        scenario="real_microphone_matrix",
        status="NOT_RUN",
        transcription_mode="NOT_TESTED",
        evidence=["运行说明：执行机上没有物理麦克风采集设备"],
        limitations=["NOT_RUN_NO_REAL_MICROPHONE：没有物理麦克风，也没有真实语音转写服务",
                     "虚拟音频（SIMULATED_MICROPHONE）不得计为真麦结果"],
    )
    mv_evidence.add(
        test_id="env-audio-fixture-000",
        device_mode="NOT_TESTED",
        microphone_mode="SIMULATED_MICROPHONE",
        scenario="audio_fixture_provenance",
        status="PASS",
        transcription_mode="NOT_TESTED",
        evidence=[mv_audio_facts],
        limitations=SIM_MIC_LIMITS,
    )
    yield


def pytest_runtest_makereport(item, call):  # noqa: ARG001
    """用例失败时，如果它自己没留截图，这里补一张。"""
    if call.when != "call" or call.excinfo is None:
        return
    page = item.funcargs.get("page")
    if page is None:
        return
    try:
        from e2e_mobile_voice._support import screenshots_dir
        page.screenshot(path=str(screenshots_dir() / f"FAIL-{item.name}.png"), full_page=True)
    except Exception:
        pass