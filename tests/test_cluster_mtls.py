"""M4：节点独立证书、吊销、密钥轮换与 mTLS 传输约束。"""
from __future__ import annotations

import asyncio
import secrets
import zipfile

import pytest
from cryptography import x509

from backend.config import load_config, save_config
from backend.db import execute, fetch_one
from backend.services import agent_link, agent_tls


def _run(coro):
    return asyncio.run(coro)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_agent_tls_status_api(client, admin_token):
    data = client.get("/api/admin/cluster/security", headers=auth(admin_token)).json()
    assert data["ok"] is True
    assert "enabled" in data and "enforce" in data and "port" in data
    assert "nodes_with_cert" in data and "ca_fingerprint" in data
    assert isinstance(data["server_names"], dict)


def test_mtls_pair_issues_certificate_and_revokes():
    async def flow():
        suffix = secrets.token_hex(4)
        code = agent_link.new_code()["code"]
        data = await agent_link.register(
            {"code": code, "name": f"pytest-mtls-{suffix}",
             "inference": "http://127.0.0.1:11434/v1", "version": "0.19.0.0"},
            client_ip="10.20.30.40", tls=True)
        node_id = data["node_id"]
        assert (await fetch_one("SELECT pair_tls FROM cluster_nodes WHERE id=?", (node_id,)))[
            "pair_tls"] == 1

        await agent_link.approve(node_id)
        got = await agent_link.claim(data["claim"])
        assert got["status"] == "approved" and got["mtls"] is True
        assert got["ca_pem"].startswith("-----BEGIN CERTIFICATE-----")
        assert got["cert_pem"].startswith("-----BEGIN CERTIFICATE-----")
        assert got["key_pem"].startswith("-----BEGIN PRIVATE KEY-----")
        fingerprint = got["cert_fingerprint"]
        assert len(fingerprint) == 64

        cert = x509.load_pem_x509_certificate(got["cert_pem"].encode("ascii"))
        assert str(cert.subject.get_attributes_for_oid(
            x509.oid.NameOID.COMMON_NAME)[0].value).startswith(f"wb-node-{node_id}-")

        row = await fetch_one(
            "SELECT cert_key_sealed,token_sealed,cert_pem FROM cluster_nodes WHERE id=?",
            (node_id,))
        assert row["cert_key_sealed"] == "" and row["token_sealed"] == ""
        assert row["cert_pem"] == got["cert_pem"]

        token = got["token"]
        # 证书绑定后，主端口令牌不可绕过；指纹不对也不行
        with pytest.raises(PermissionError):
            await agent_link.heartbeat(token, {"cpu": 1}, via_mtls=False)
        with pytest.raises(PermissionError):
            await agent_link.heartbeat(token, {"cpu": 1}, cert_fingerprint="0" * 64)
        ok = await agent_link.heartbeat(token, {"cpu": 12}, cert_fingerprint=fingerprint)
        assert ok["ok"] is True

        await agent_tls.revoke_certificate(node_id)
        with pytest.raises(PermissionError):
            await agent_link.heartbeat(token, {"cpu": 12}, cert_fingerprint=fingerprint)
        meta = agent_tls.certificate_meta(
            await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,)))
        assert meta["revoked"] is True

        # 重新签发会生成新指纹，并清掉旧的暂存私钥
        renewed = await agent_tls.issue_certificate(node_id, keep_key=False)
        assert renewed["fingerprint"] != fingerprint
        assert renewed["key_pem"].startswith("-----BEGIN PRIVATE KEY-----")
        meta2 = agent_tls.certificate_meta(
            await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,)))
        assert meta2["revoked"] is False and meta2["fingerprint"] == renewed["fingerprint"]
        await execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,))

    _run(flow())


def test_require_certificate_blocks_token_only_nodes():
    async def flow():
        suffix = secrets.token_hex(4)
        code = agent_link.new_code()["code"]
        data = await agent_link.register(
            {"code": code, "name": f"pytest-token-{suffix}",
             "inference": "http://127.0.0.1:11434/v1", "version": "0.19.0.0"},
            client_ip="10.20.30.41", tls=False)
        await agent_link.approve(data["node_id"])
        got = await agent_link.claim(data["claim"])
        token = got["token"]
        assert "cert_pem" not in got

        cfg = load_config()
        backup = dict(cfg)
        try:
            cfg["agent_tls_enforce"] = True
            save_config(cfg)
            with pytest.raises(PermissionError, match="强制 mTLS"):
                await agent_link.heartbeat(token, {"cpu": 1}, via_mtls=False, enforce=True)
        finally:
            save_config(backup)
            await execute("DELETE FROM cluster_nodes WHERE id=?", (data["node_id"],))

    _run(flow())


def test_certificate_bundle_has_key_ca_and_readme():
    async def flow():
        data = await agent_link.register(
            {"code": agent_link.new_code()["code"], "name": f"pytest-zip-{secrets.token_hex(4)}",
             "inference": "http://127.0.0.1:11434/v1", "version": "0.19.0.0"},
            client_ip="10.20.30.42", tls=True)
        node_id = data["node_id"]
        cert = await agent_tls.issue_certificate(node_id, keep_key=False)
        data = agent_tls.bundle_zip("zip-node", cert, "zh-CN")
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as zf:
            names = set(zf.namelist())
            assert {"ca.pem", "client.pem", "client.key", "README.txt", "node.json"} <= names
            assert "本地 AI 工作台节点证书" in zf.read("README.txt").decode("utf-8")
        await execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,))
        return cert

    cert = _run(flow())
    assert cert["fingerprint"]


def test_proxy_header_requires_process_key():
    assert agent_tls.trusted_transport({})[0] is False
    assert agent_tls.trusted_transport({
        "x-workbench-mtls": "1", "x-workbench-proxy-key": "guess",
    })[0] is False
    ok, fp, node = agent_tls.trusted_transport({
        "x-workbench-mtls": "1", "x-workbench-proxy-key": agent_tls.proxy_key(),
        "x-workbench-agent-fingerprint": "ABC", "x-workbench-agent-node": "7",
    })
    assert ok is True and fp == "ABC" and node == 7
