"""准入控制单测：全局并发信号量 + 单账号每分钟限流。"""
from __future__ import annotations

import asyncio

from backend.services import admission


def test_admission_rpm_blocks_repeated_sender():
    adm = admission.ChatAdmission(max_active=4, rpm=2, queue_timeout=5)

    async def main():
        t1 = await adm.enter("user-a")
        t2 = await adm.enter("user-a")
        try:
            await adm.enter("user-a")  # 同一账号第 3 条，限流窗口内
            assert False, "应当触发每分钟限流"
        except admission.AdmissionRejected as e:
            assert e.status == 429
            assert "频繁" in e.message
        await t1.release()
        await t2.release()

    asyncio.run(main())


def test_admission_queue_times_out_when_full():
    adm = admission.ChatAdmission(max_active=1, rpm=20, queue_timeout=0.3)

    async def main():
        t1 = await adm.enter("user-a")
        try:
            # 只剩 1 个名额且被占用，排队 0.3 秒后拒绝
            await adm.enter("user-b")
            assert False, "应当排队超时被拒绝"
        except admission.AdmissionRejected as e:
            assert e.status == 429
        finally:
            await t1.release()
        snap = adm.snapshot()
        assert snap["active"] == 0 and snap["waiting"] == 0

    asyncio.run(main())


def test_admission_release_frees_slot():
    adm = admission.ChatAdmission(max_active=1, rpm=20, queue_timeout=5)

    async def main():
        t1 = await adm.enter("user-a")
        await t1.release()
        t2 = await adm.enter("user-b")
        await t2.release()
        assert adm.snapshot()["active"] == 0

    asyncio.run(main())


def test_admission_release_is_idempotent_and_does_not_over_free():
    """取消/异常路径可能重复调用 release；不能因此多放一个名额。"""
    adm = admission.ChatAdmission(max_active=1, rpm=20, queue_timeout=0.2)

    async def main():
        t1 = await adm.enter("user-a")
        await t1.release()
        await t1.release()
        t2 = await adm.enter("user-b")
        try:
            await adm.enter("user-c")  # 仍应排队超时，而不是因为重复释放直接进入
            assert False, "重复 release 多放了一个名额"
        except admission.AdmissionRejected:
            pass
        finally:
            await t2.release()
        assert adm.snapshot()["active"] == 0 and adm.snapshot()["waiting"] == 0

    asyncio.run(main())


def test_admission_concurrent_release_only_frees_once():
    """两个收尾任务同时 release 同一个 token 也只能归还一个名额。"""
    adm = admission.ChatAdmission(max_active=1, rpm=20, queue_timeout=0.2)

    async def main():
        token = await adm.enter("user-a")
        await asyncio.gather(token.release(), token.release())
        second = await adm.enter("user-b")
        assert second is not None
        await second.release()
        assert adm.snapshot()["active"] == 0

    asyncio.run(main())


def test_admission_concurrent_contenders_do_not_oversubscribe():
    """名额被占时多个并发进入都只能排队超时；释放后恰好放行一个。"""
    adm = admission.ChatAdmission(max_active=1, rpm=20, queue_timeout=0.25)

    async def main():
        holder = await adm.enter("owner")

        async def contend(who: str) -> str:
            try:
                token = await adm.enter(who)
            except admission.AdmissionRejected:
                return "rejected"
            await token.release()
            return "accepted"

        outcomes = await asyncio.gather(*(contend(f"u{i}") for i in range(4)))
        assert outcomes == ["rejected"] * 4
        assert adm.snapshot()["active"] == 1
        await holder.release()
        next_token = await adm.enter("after-release")
        assert next_token is not None
        await next_token.release()
        assert adm.snapshot()["active"] == 0 and adm.snapshot()["waiting"] == 0

    asyncio.run(main())