from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_password_reset_script_is_offline_and_revokes_sessions():
    text = (ROOT / "reset-password.py").read_text(encoding="utf-8")
    assert "hash_password" in text
    assert "UPDATE users SET password_hash" in text
    assert "UPDATE sessions SET revoked=1" in text
    assert "backup_db" in text
    assert "--list" in text
    # 脚本是本地离线入口，不调用网页 auth 接口
    assert "/api/auth" not in text


def test_password_reset_wrappers_exist():
    bat = (ROOT / "reset-password.bat").read_text(encoding="utf-8")
    sh = (ROOT / "reset-password.sh").read_text(encoding="utf-8")
    assert "reset-password.py" in bat
    assert ".venv\\Scripts\\python.exe" in bat
    assert "reset-password.py" in sh
    assert ".venv/bin/python" in sh
    assert "reset-password.bat" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "reset-password.bat" in (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

