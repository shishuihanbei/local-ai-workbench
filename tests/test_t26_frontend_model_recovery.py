"""T26（R6）：模型清单状态机的前端单元测试入口。

真正的断言在 `tests/js/t26_model_recovery.test.mjs`：用 node:vm 载入**原样的**
`frontend/models.js`，只替换 DOM / fetch / 定时器，所以覆盖的是浏览器里跑的那份逻辑，
不是另写一份等价实现。

这里做两件事：
1. 把 node 套件接进 pytest（本地没装 node 就 skip；CI 的 frontend job 一定有 node）；
2. 一组静态契约断言，防止有人把“失败就清空清单”“无上限重试”这类旧行为改回来。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODELS_JS = ROOT / "frontend" / "models.js"
GENERATION_JS = ROOT / "frontend" / "generation.js"
NODE_SUITE = ROOT / "tests" / "js" / "t26_model_recovery.test.mjs"


def test_t26_model_recovery_unit_suite():
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node：前端状态机单测在 CI 的 frontend job 里执行")
    assert NODE_SUITE.is_file(), f"缺少前端单测文件：{NODE_SUITE}"
    proc = subprocess.run([node, str(NODE_SUITE)], capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"node 套件失败：\n{proc.stdout}\n{proc.stderr}"


def test_models_js_does_not_clear_catalog_on_failure():
    src = MODELS_JS.read_text("utf-8")
    # 旧版本 catch 里直接 S.models = []，正是“一次抖动就锁死发送”的根源
    assert "S.models = [];" not in src, "失败时不能再把已知可用清单清空"
    assert "S.modelsUnavailable = [];" not in src
    assert "S.models = (payload.items || [])" in src


def test_models_js_retry_is_bounded_and_jittered():
    src = MODELS_JS.read_text("utf-8")
    assert "const MODEL_RETRY_DELAYS = [600, 1200, 2400, 4800, 9600];" in src
    assert "Math.random()" in src, "重试必须带抖动，避免多客户端同时回来"
    assert "function scheduleModelRetry()" in src
    assert "function cancelModelRetry()" in src
    assert "function retryModels()" in src
    assert "function ensureModelsFresh(" in src
    assert 'btn.dataset.act = "retry-models";' in src


def test_models_js_discards_stale_responses():
    src = MODELS_JS.read_text("utf-8")
    assert "if (seq !== st.seq) return" in src, "旧响应必须按序号丢弃"


def test_send_path_rechecks_catalog_before_rejecting():
    src = GENERATION_JS.read_text("utf-8")
    assert "ensureModelsFresh" in src
    assert "当前账号没有可用模型，请联系管理员分配" in src, "最终拒绝文案必须保留"
