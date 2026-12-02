"""示例插件：证明钩子真的接进了对话主链路。

只做一件事：在调用模型前，往提示词末尾追加一句固定要求。
关掉全局开关或单独停用本插件后，这里注册的钩子会从 pipeline 里摘掉，
提示词恢复原样。
"""

RULE = "\n\n【示例插件】回答的最后用一句话总结要点。"


def register(api):
    async def add_rule(ctx):
        ctx["prompt"] = str(ctx.get("prompt") or "") + RULE

    api.on("before_call", add_rule)
    api.log("示例插件已加载")
