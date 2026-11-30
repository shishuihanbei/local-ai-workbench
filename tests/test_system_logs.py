from backend.routers import system


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_logs_support_ollama_and_plain_text(client, admin_token):
    log = system.LOG_DIR / "ollama.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("first line\nsecond line\n", encoding="utf-8")

    r = client.get("/api/system/logs?file=ollama&tail=10&plain=1", headers=_auth(admin_token))
    assert r.status_code == 200
    assert r.text == "first line\nsecond line"
    assert r.headers["content-type"].startswith("text/plain")

    j = client.get("/api/system/logs?file=ollama&tail=10", headers=_auth(admin_token))
    assert j.status_code == 200
    assert j.json()["lines"] == ["first line", "second line"]
