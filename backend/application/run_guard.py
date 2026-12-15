"""进程内运行单飞：同一用户同一会话/同一客户端请求只能有一个生成任务。

前端禁用按钮只能挡住 UI 层重复点击；刷新、双标签页、脚本重放都可能绕开。
这里在创建会话、删除旧回答、插入 running 占位行之前占租约，重复请求直接
409。租约按轮次幂等释放，正常完成、错误、取消和异常路径都走同一处清理。
多进程/多实例部署不在本次范围；服务重启后租约随进程消失。
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass, field

import anyio


@dataclass
class RunLease:
    registry: "RunRegistry"
    keys: tuple[str, ...]
    expires_at: float
    released: bool = field(default=False)

    def touch(self) -> None:
        """活跃生成有持续输出时续期，避免长回答被 TTL 误判成僵尸租约。"""
        if not self.released:
            self.expires_at = time.monotonic() + self.registry.ttl_seconds

    async def release(self) -> None:
        with anyio.CancelScope(shield=True):
            if self.released:
                return
            await self.registry._release(self)
            # 只有真正从注册表移除后才算释放；移除异常时保留可重试状态。
            self.released = True


class RunRegistry:
    def __init__(self, ttl_seconds: float = 1800.0):
        self.ttl_seconds = max(30.0, float(ttl_seconds))
        self._lock = asyncio.Lock()
        self._leases: dict[str, RunLease] = {}

    @staticmethod
    def _client_key(user_id: int, client_request_id: str) -> str:
        raw = str(client_request_id or "").strip()
        # 不把任意客户端字符串直接当字典键；截断后 hash，避免超长输入。
        digest = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:24]
        return f"run:client:{int(user_id)}:{digest}"

    @staticmethod
    def _conversation_key(user_id: int, conversation_id: int | None) -> str:
        return f"run:conv:{int(user_id)}:{int(conversation_id)}"

    async def acquire(self, *, user_id: int, conversation_id: int | None,
                      client_request_id: str = "") -> RunLease | None:
        now = time.monotonic()
        keys: list[str] = []
        if conversation_id:
            keys.append(self._conversation_key(user_id, conversation_id))
        if client_request_id:
            keys.append(self._client_key(user_id, client_request_id))
        if not keys:
            keys.append(self._client_key(user_id, f"anonymous-{time.time_ns()}"))
        async with self._lock:
            for key in list(self._leases):
                if self._leases[key].expires_at <= now:
                    self._leases.pop(key, None)
            if any(key in self._leases for key in keys):
                return None
            lease = RunLease(self, tuple(keys), now + self.ttl_seconds)
            for key in keys:
                self._leases[key] = lease
            return lease

    async def _release(self, lease: RunLease) -> None:
        async with self._lock:
            for key in lease.keys:
                if self._leases.get(key) is lease:
                    self._leases.pop(key, None)

    def snapshot(self) -> dict[str, int]:
        return {"active": len({id(v) for v in self._leases.values()})}


_registry: RunRegistry | None = None


def get_run_registry() -> RunRegistry:
    global _registry
    if _registry is None:
        _registry = RunRegistry()
    return _registry


def reset_for_tests() -> None:
    global _registry
    _registry = None
