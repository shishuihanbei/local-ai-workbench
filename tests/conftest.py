"""pytest 公共夹具：测试使用独立临时数据目录，不碰线上 workbench.db。"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile

import pytest

_TEST_DATA = os.environ.get("WORKBENCH_TEST_ROOT") or tempfile.mkdtemp(prefix="workbench-pytest-")
os.environ["WORKBENCH_TEST_ROOT"] = _TEST_DATA
os.environ["WORKBENCH_DATA"] = _TEST_DATA
os.environ["WORKBENCH_SECRET"] = "pytest-secret-key-do-not-use-in-production"
# 平台安装目录与模型目录也必须是临时目录，否则「卸载」类用例会删到真实安装
os.environ["WORKBENCH_PLATFORMS"] = os.path.join(_TEST_DATA, "platforms")
os.environ["WORKBENCH_MODELS"] = os.path.join(_TEST_DATA, "models")


@pytest.fixture(autouse=True, scope="session")
def _isolated_environment():
    """整轮测试共用一个临时目录；开始前确认没指向真实数据，结束后统一回收。"""
    from backend.config import DATA_DIR

    expected = os.environ.get("WORKBENCH_DATA", "")
    if not expected or not str(DATA_DIR).startswith(expected):
        raise RuntimeError(f"测试数据目录没有隔离：{DATA_DIR}")
    yield
    from backend.services.executor import shutdown

    shutdown()
    try:
        from backend.db import close_shared

        asyncio.run(close_shared())
    except Exception:
        pass
    shutil.rmtree(expected, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_real_data_dir():
    """每个用例开始前再确认一次，避免用例中途改配置改成真实目录。"""
    from backend.config import DATA_DIR

    expected = os.environ.get("WORKBENCH_DATA", "")
    assert expected and str(DATA_DIR).startswith(expected), f"用例把数据目录改到了 {DATA_DIR}"
    yield


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from backend.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def admin_token(client):
    r = client.post("/api/auth/setup", json={
        "username": "admin",
        "password": "Pytest-pass-2026",
    })
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}
