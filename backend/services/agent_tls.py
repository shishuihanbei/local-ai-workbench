"""节点 mTLS：本地 CA、每节点客户端证书、吊销与独立入口。

控制台主端口继续服务浏览器；节点代理走单独的 TLS 端口（默认 9101）。这个端口只
转发 `/api/cluster/agent/*`，并且在握手后核对客户端证书指纹是否属于某个节点、是否
已被吊销。主端口不信任 `X-Workbench-*` 头，除非请求带着进程内随机代理密钥。

证书私钥只在两个时刻离开控制台：节点批准后的 claim 响应，或管理员点「下载证书」
拿到的 zip。数据库只存证书 PEM 和加密后的私钥暂存，不存明文私钥。
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import os
import secrets
import socket
import ssl
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from ..config import DATA_DIR, load_config, runtime_port
from ..db import execute, fetch_one
from . import secrets_store

TLS_DIR = DATA_DIR / "agent_tls"
CA_KEY = TLS_DIR / "ca.key"
CA_CERT = TLS_DIR / "ca.pem"
SERVER_KEY = TLS_DIR / "server.key"
SERVER_CERT = TLS_DIR / "server.pem"

CLIENT_DAYS = 365
SERVER_DAYS = 825
CA_DAYS = 3650
_PROXY_KEY = secrets.token_hex(24)
_server: asyncio.AbstractServer | None = None
_state: dict[str, Any] = {"port": 0, "enforce": False}
_lock = asyncio.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def _fingerprint(cert: x509.Certificate) -> str:
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _local_names() -> tuple[set[str], set[str]]:
    dns = {"localhost", socket.gethostname().lower()}
    ips = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addr = str(info[4][0]).split("%")[0]
            try:
                ipaddress.ip_address(addr)
            except ValueError:
                continue
            ips.add(addr)
    except Exception:
        pass
    try:
        host = str(load_config().get("host") or "")
        ipaddress.ip_address(host)
        if host not in ("0.0.0.0", "::"):
            ips.add(host)
    except Exception:
        pass
    return dns, ips


def _sans(dns: set[str], ips: set[str]) -> x509.SubjectAlternativeName:
    return x509.SubjectAlternativeName(
        [x509.DNSName(n) for n in sorted(dns)] + [x509.IPAddress(ipaddress.ip_address(i)) for i in sorted(ips)]
    )


def _ensure_ca() -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    if CA_KEY.exists() and CA_CERT.exists():
        key = serialization.load_pem_private_key(CA_KEY.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate(CA_CERT.read_bytes())
        return cert, key  # type: ignore[return-value]
    TLS_DIR.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("Local AI Workbench Agent CA"))
        .issuer_name(_name("Local AI Workbench Agent CA"))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    _write_private(CA_KEY, _pem_key(key))
    CA_CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert, key


def _server_cert_needs_renew() -> bool:
    if not (SERVER_KEY.exists() and SERVER_CERT.exists()):
        return True
    try:
        cert = x509.load_pem_x509_certificate(SERVER_CERT.read_bytes())
        if cert.not_valid_after_utc <= _now() + timedelta(days=30):
            return True
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        have_dns = {str(n).lower() for n in san.get_values_for_type(x509.DNSName)}
        have_ips = {str(i) for i in san.get_values_for_type(x509.IPAddress)}
        dns, ips = _local_names()
        return not dns.issubset(have_dns) or not ips.issubset(have_ips)
    except Exception:
        return True


def _ensure_server_cert() -> None:
    ca_cert, ca_key = _ensure_ca()
    if not _server_cert_needs_renew():
        return
    key = ec.generate_private_key(ec.SECP256R1())
    dns, ips = _local_names()
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("workbench-agent-gateway"))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=SERVER_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_sans(dns, ips), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=True,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    _write_private(SERVER_KEY, _pem_key(key))
    SERVER_CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def certificate_meta(row: dict[str, Any]) -> dict[str, Any]:
    fp = str(row.get("cert_fingerprint") or "")
    revoked = float(row.get("cert_revoked_at") or 0)
    expires = float(row.get("cert_expires_at") or 0)
    return {
        "has_cert": bool(fp),
        "cn": row.get("cert_cn") or "",
        "serial": row.get("cert_serial") or "",
        "fingerprint": fp,
        "fingerprint_short": fp[:12].upper() if fp else "",
        "issued_at": float(row.get("cert_issued_at") or 0) or None,
        "expires_at": expires or None,
        "revoked_at": revoked or None,
        "revoked": bool(revoked),
        "expired": bool(expires and expires < time.time()),
    }


async def issue_certificate(node_id: int, *, keep_key: bool = False) -> dict[str, Any]:
    """给节点签一张新的客户端证书；旧证书立即失效。"""
    row = await fetch_one("SELECT id,name FROM cluster_nodes WHERE id=?", (node_id,))
    if not row:
        raise ValueError("节点不存在")
    ca_cert, ca_key = _ensure_ca()
    key = ec.generate_private_key(ec.SECP256R1())
    cn = f"wb-node-{node_id}-{secrets.token_hex(4)}"
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=CLIENT_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = _pem_key(key).decode("ascii")
    fp = _fingerprint(cert)
    sealed = secrets_store.encrypt(key_pem) if keep_key else ""
    await execute(
        "UPDATE cluster_nodes SET cert_cn=?,cert_serial=?,cert_fingerprint=?,"
        "cert_issued_at=?,cert_expires_at=?,cert_revoked_at=0,cert_pem=?,cert_key_sealed=? "
        "WHERE id=?",
        (cn, format(cert.serial_number, "x"), fp, time.time(),
         cert.not_valid_after_utc.timestamp(), cert_pem, sealed, node_id),
    )
    return {
        "cn": cn, "serial": format(cert.serial_number, "x"), "fingerprint": fp,
        "key_pem": key_pem, "cert_pem": cert_pem,
        "ca_pem": CA_CERT.read_text("ascii"),
        "issued_at": time.time(), "expires_at": cert.not_valid_after_utc.timestamp(),
    }


async def revoke_certificate(node_id: int) -> None:
    await execute(
        "UPDATE cluster_nodes SET cert_revoked_at=?,cert_key_sealed='' WHERE id=? AND cert_fingerprint<>''",
        (time.time(), node_id),
    )


async def reveal_claimed_key(node_id: int) -> str:
    row = await fetch_one("SELECT cert_key_sealed FROM cluster_nodes WHERE id=?", (node_id,))
    sealed = str((row or {}).get("cert_key_sealed") or "")
    if not sealed:
        return ""
    key = secrets_store.decrypt(sealed)
    await execute("UPDATE cluster_nodes SET cert_key_sealed='' WHERE id=?", (node_id,))
    return key


def bundle_zip(node_name: str, cert: dict[str, Any], locale: str = "zh-CN") -> bytes:
    """下载包：CA + 客户端证书 + 私钥 + 一页操作说明。"""
    en = str(locale).lower().startswith("en")
    readme = (
        "Local AI Workbench node certificate\n"
        "==================================\n\n"
        "1. Put ca.pem, client.pem and client.key in the agent's tls folder.\n"
        "2. Start the agent with:\n"
        "   python workbench_agent.py --controller https://<controller-ip>:9101 "
        "--tls-dir <tls-folder>\n"
        "3. The old certificate (if any) is revoked immediately after this download.\n"
        "4. Keep client.key private; anyone with it can impersonate this node.\n"
        if en else
        "本地 AI 工作台节点证书\n"
        "======================\n\n"
        "1. 把 ca.pem、client.pem、client.key 放进代理的 tls 目录。\n"
        "2. 用下面的方式启动代理：\n"
        "   python workbench_agent.py --controller https://<控制台IP>:9101 "
        "--tls-dir <tls目录>\n"
        "3. 如果有旧证书，这次下载后旧证书立即失效。\n"
        "4. client.key 是私钥，不要外传；拿到它就能冒充这台节点。\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ca.pem", cert["ca_pem"])
        zf.writestr("client.pem", cert["cert_pem"])
        zf.writestr("client.key", cert["key_pem"])
        zf.writestr("README.txt", readme)
        zf.writestr("node.json", json.dumps({
            "node": node_name, "cn": cert["cn"], "fingerprint": cert["fingerprint"],
            "expires_at": cert["expires_at"],
        }, ensure_ascii=False, indent=2))
    return buf.getvalue()


def _server_context() -> ssl.SSLContext:
    _ensure_server_cert()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(SERVER_CERT), str(SERVER_KEY))
    ctx.load_verify_locations(cafile=str(CA_CERT))
    ctx.verify_mode = ssl.CERT_OPTIONAL
    return ctx


async def _deny(writer: asyncio.StreamWriter, code: int, message: str) -> None:
    body = json.dumps({"detail": message}, ensure_ascii=False).encode("utf-8")
    head = (
        f"HTTP/1.1 {code} {'Forbidden' if code == 403 else 'Bad Request'}\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(head + body)
    try:
        await writer.drain()
    except Exception:
        pass


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        ssl_obj = writer.get_extra_info("ssl_object")
        fp = ""
        if ssl_obj is not None:
            der = ssl_obj.getpeercert(binary_form=True)
            if der:
                fp = hashlib.sha256(der).hexdigest()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
        lines = head.decode("iso-8859-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            await _deny(writer, 400, "请求格式不对")
            return
        path = target.split("?", 1)[0]
        headers: list[tuple[str, str]] = []
        length = 0
        for line in lines[1:]:
            if not line or ":" not in line:
                continue
            k, v = line.split(":", 1)
            if k.strip().lower() == "content-length":
                try:
                    length = int(v.strip())
                except ValueError:
                    length = 0
            headers.append((k.strip(), v.strip()))
        if length > 1_048_576:
            await _deny(writer, 400, "请求体太大")
            return
        body = await reader.readexactly(length) if length else b""

        heartbeat = path == "/api/cluster/agent/heartbeat"
        bootstrap = path == "/api/cluster/agent/register" or path.startswith("/api/cluster/agent/claim/")
        if not (heartbeat or bootstrap):
            await _deny(writer, 403, "mTLS 入口只接受节点代理接口")
            return
        node_id = 0
        if heartbeat:
            if not fp:
                await _deny(writer, 403, "这个入口要求客户端证书，请重新配对或下载证书")
                return
            row = await fetch_one(
                "SELECT id,cert_revoked_at FROM cluster_nodes WHERE cert_fingerprint=? LIMIT 1",
                (fp,))
            if not row:
                await _deny(writer, 403, "证书不属于任何节点")
                return
            if float(row.get("cert_revoked_at") or 0):
                await _deny(writer, 403, "证书已吊销")
                return
            node_id = int(row["id"])

        upstream_port = runtime_port()
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", upstream_port)
        try:
            out = [f"{method} {target} HTTP/1.1", f"Host: 127.0.0.1:{upstream_port}"]
            for k, v in headers:
                if k.lower() in ("host", "connection", "content-length", "x-workbench-mtls",
                                 "x-workbench-agent-fingerprint", "x-workbench-agent-node",
                                 "x-workbench-proxy-key"):
                    continue
                out.append(f"{k}: {v}")
            out += [
                "X-Workbench-MTLS: 1",
                f"X-Workbench-Agent-Fingerprint: {fp}",
                f"X-Workbench-Agent-Node: {node_id}",
                f"X-Workbench-Proxy-Key: {_PROXY_KEY}",
                f"Content-Length: {len(body)}",
                "Connection: close",
            ]
            up_writer.write(("\r\n".join(out) + "\r\n\r\n").encode("iso-8859-1") + body)
            await up_writer.drain()
            while True:
                chunk = await asyncio.wait_for(up_reader.read(65536), timeout=30)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        finally:
            up_writer.close()
            try:
                await up_writer.wait_closed()
            except Exception:
                pass
    except asyncio.TimeoutError:
        try:
            await _deny(writer, 400, "请求超时")
        except Exception:
            pass
    except Exception:
        try:
            await _deny(writer, 400, "mTLS 转发失败")
        except Exception:
            pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def start_proxy(port: int | None = None, enforce: bool | None = None) -> dict[str, Any]:
    global _server
    cfg = load_config()
    port = int(port or cfg.get("agent_tls_port") or 9101)
    enforce = bool(cfg.get("agent_tls_enforce")) if enforce is None else bool(enforce)
    async with _lock:
        if _server is not None:
            if _state.get("port") == port and _state.get("enforce") == enforce:
                return status()
            await _stop_locked()
        ctx = _server_context()
        try:
            _server = await asyncio.start_server(
                _handle, host="0.0.0.0", port=port, ssl=ctx, limit=1_048_576)
        except OSError as exc:
            raise ValueError(f"mTLS 端口 {port} 启动失败：{exc}") from exc
        _state.update({"port": port, "enforce": enforce})
        return status()


async def _stop_locked() -> None:
    global _server
    if _server is not None:
        _server.close()
        try:
            await _server.wait_closed()
        except Exception:
            pass
        _server = None
    _state.update({"port": 0, "enforce": False})


async def stop_proxy() -> None:
    async with _lock:
        await _stop_locked()


async def start_from_config() -> None:
    cfg = load_config()
    if not cfg.get("agent_tls_enabled"):
        return
    try:
        await start_proxy(int(cfg.get("agent_tls_port") or 9101), bool(cfg.get("agent_tls_enforce")))
    except Exception:
        pass


def status() -> dict[str, Any]:
    cert_names: dict[str, list[str]] = {"dns": [], "ips": []}
    ca_fp = ""
    try:
        if CA_CERT.exists():
            ca = x509.load_pem_x509_certificate(CA_CERT.read_bytes())
            ca_fp = _fingerprint(ca)
        if SERVER_CERT.exists():
            cert = x509.load_pem_x509_certificate(SERVER_CERT.read_bytes())
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            cert_names = {
                "dns": [str(n) for n in san.get_values_for_type(x509.DNSName)],
                "ips": [str(i) for i in san.get_values_for_type(x509.IPAddress)],
            }
    except Exception:
        pass
    return {
        "enabled": _server is not None,
        "port": int(_state.get("port") or 0),
        "enforce": bool(_state.get("enforce")),
        "ca_ready": CA_CERT.exists(),
        "ca_fingerprint": ca_fp,
        "ca_fingerprint_short": ca_fp[:12].upper() if ca_fp else "",
        "server_names": cert_names,
        "tls_dir": str(TLS_DIR),
    }


def proxy_key() -> str:
    return _PROXY_KEY


def trusted_transport(headers: dict[str, str] | Any) -> tuple[bool, str, int]:
    """主进程内校验请求确实来自 mTLS 网关，而不是公网伪造头。"""
    def get(name: str) -> str:
        try:
            return str(headers.get(name) or "")
        except Exception:
            return ""
    ok = get("x-workbench-proxy-key") == _PROXY_KEY and get("x-workbench-mtls") == "1"
    return ok, get("x-workbench-agent-fingerprint"), int(get("x-workbench-agent-node") or 0)


def agent_requires_cert(row: dict[str, Any]) -> bool:
    """节点一旦拿到证书，就只能走证书入口，不能在主端口用令牌绕过。"""
    return bool(str(row.get("cert_fingerprint") or "").strip())


def ensure_ca_files() -> None:
    """管理员第一次下载 CA 时也把 CA 与入口证书准备好。"""
    _ensure_ca()
    _ensure_server_cert()
