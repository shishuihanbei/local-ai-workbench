"""部署页只描述本机实际装了的引擎：本地部署状态列出各已装引擎，不再以 llama.cpp 为默认前提。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_local_status_panel_lists_all_installed_engines():
    html = _read("backend/console/index.html")
    assert 'id="installPanel"' in html
    assert "<h2>本地部署状态</h2>" in html
    assert "llama.cpp 状态" not in html
    assert 'id="localStatusRows"' in html
    js = _read("backend/console/models.js")
    assert "function renderLocalStatus(platforms)" in js
    assert "已装未跑" in js
    assert "未安装：" in js


def test_llama_detail_block_only_when_llama_present():
    js = _read("backend/console/models.js")
    assert 'const panel = $("installPanel");' in js
    assert "panel.hidden = false" in js
    assert "const showLlama = !!llama.installed || !!st.install.running" in js
    assert '$("installRow").hidden = !showLlama' in js
    assert '$("depsRow").hidden = !showLlama' in js


def test_switch_and_service_talk_about_real_engines():
    js = _read("backend/console/models.js")
    assert "function engineLines(platforms, onlyRunning)" in js
    # 开关状态机里不该再出现“缺少 llama.cpp”这种把 llama.cpp 当默认前提的文案
    assert "缺少 llama.cpp" not in js
    assert "本机还没有部署任何本地引擎" in js
    assert "renderService(hw, models, (deploy || {}).platforms)" in js
    assert "本机还没有部署任何本地引擎</p>" in js


def test_default_ollama_is_reflected_in_deploy_page():
    html = _read("backend/console/index.html")
    js = _read("backend/console/models.js")
    tabs = _read("backend/console/tabs.js")
    observe = _read("backend/console/panels/observe.js")
    # 硬件卡展示默认引擎 Ollama，不再把 llama.cpp 当成本机唯一/默认引擎
    assert "function renderHardware(hw, platforms)" in js
    assert '"Ollama（默认）"' in js
    assert "renderHardware(hw, (deploy || {}).platforms || [])" in js
    assert '["llama.cpp", hw.llama.installed' not in js
    assert "function cleanVersion(v)" in js
    assert "cleanVersion(ollama.version)" in js
    # 初始勾选、路由页文案、存储位置都按默认 Ollama 表述
    assert 'S.platformSelected = ["ollama"]' in tabs
    assert "本地部署（Ollama / llama.cpp）" in html
    assert "本地部署（Ollama / llama.cpp）" in observe
    assert "平台安装位置" in js and "llama.cpp 安装位置" not in js
    assert "D:\\AI\\models" not in tabs
    assert "默认模型目录是程序目录下的 <code>models</code>" in tabs
    # 模型页状态优先显示 Ollama 运行中
    assert js.index("ollama.running") < js.index("llama.cpp${srv.model")


def test_incompatible_engine_is_not_described_as_auto_started():
    js = _read("backend/console/models.js")
    assert "blockedIdle" in js
    assert "本机不兼容" in js and "不会自动启动" in js
    assert "（开关会自动拉起）" not in js


def test_empty_model_state_points_admin_to_deploy_action():
    js = _read("frontend/models.js")
    assert 'href="/console#deploy"' in js
    assert "打开部署页" in js and "拉取一个模型" in js
    assert "请联系管理员在控制台「用户」页分配" not in js


def test_deploy_page_shows_one_storage_root():
    html = _read("backend/console/index.html")
    assert 'id="engineHomePanel"' in html
    assert "下载与安装目录" in html
    assert "不写系统目录" in html
    js = _read("backend/console/models.js")
    assert "function renderEngineHome(" in js
    assert "/api/system/engine-home" in js
    assert 'id="engineHomeRows"' in html


def test_deploy_page_has_whole_machine_uninstall_panel():
    html = _read("backend/console/index.html")
    assert 'id="uninstallPanel"' in html
    assert "uninstall.bat" in html
    assert "-KeepModels" in html and "-KeepData" in html and "-DryRun" in html
    js = _read("backend/console/session.js")
    assert "copyUninstallBtn" in js


def test_platform_card_explains_how_to_use_after_deploy():
    js = _read("backend/console/models.js")
    assert "platform-usage" in js
    assert "接入与使用" in js
    assert "p.usage" in js and "u.curl" in js and "u.api_base" in js
    assert "已接入用户端" in js
    css = _read("backend/console/console.css")
    assert ".platform-usage" in css and ".usage-code" in css


def test_not_installed_platform_does_not_say_port_closed():
    """没装过的平台不该显示“端口未开放（进程已经退出）”，那是装过没启动的语义。"""
    js = _read("backend/console/models.js")
    assert 'const detailText = (!p.installed && !p.healthy && p.installable)' in js
    assert "点下方“一键部署”安装并启动" in js
    assert '<div class="platform-detail">${esc(detailText)}' in js


def test_deploying_card_offers_cancel():
    js = _read("backend/console/models.js")
    assert 'data-pcancel=' in js
    assert "取消部署" in js
    assert "cancelled" in js
    sess = _read("backend/console/session.js")
    assert "/cancel" in sess
    assert "取消中…" in sess
