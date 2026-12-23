# T16-05 T13 遗留项 F-04、F-06～F-09 复核与处理

原始定义取自 `D:\nasbsdp\ui03\t13-findings-register.md`（F-04 第 74-86 行、F-06 108-115、F-07 118-127、F-08 130-137、F-09 140-147），不按编号猜测。

## 汇总

| 编号 | 等级（T13） | 本轮状态 | 是否阻断 PR #24 | 是否阻断迁移包发布 |
| --- | --- | --- | --- | --- |
| F-04 | Medium | **STILL_OPEN** | 否（有条件） | 否 |
| F-06 | Low | **STILL_OPEN** | 否 | 否 |
| F-07 | Low | **STILL_OPEN** | 否 | 否 |
| F-08 | Low | **CLOSED** | — | — |
| F-09 | Low | **CLOSED** | — | — |

---

## F-04 强杀后遗留 `llama-server` 子进程（Medium）

- 原始问题：`Popen(..., creationflags=CREATE_NO_WINDOW)`，无 Job Object / 进程组；父进程被强杀后模型进程继续占显存与端口，重启后判为 `external`（`pid=None`），“停止模型”按钮无效，再次加载会在备用端口起第二份权重。
- 当前代码状态（复核行号）：`backend/services/llama.py:245`（一次性探测 `subprocess.run(..., creationflags=CREATE_NO_WINDOW)`）、`:408-411`（`subprocess.Popen(..., stdin=DEVNULL, creationflags=CREATE_NO_WINDOW)`）；全文件 grep `JobObject|CREATE_NEW_PROCESS_GROUP|start_new_session` **无命中**；`stop()`（`:231`）仍只在持有 `self.proc` 时有效；`:196-216` 仍把“健康但非自己启动”判为 `external`。
- 是否仍可复现：**代码路径未变，静态可确认**；但“强杀后残留、显存占用、端口回落起第二实例”需要真实 llama.cpp + GGUF 权重才能实测，本机无该环境（T8 的 8B 证据不适用于本版）。
- 影响：服务被强杀（升级被 kill、系统 OOM 杀进程）后可能留下孤儿模型进程；属运维可 `taskkill` 的降级，不是安全失陷，也不是数据破坏。
- 本轮不修的原因：修复需要引入 Windows Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）或 POSIX 进程组，并必须用真实 GGUF 运行时验证“不再残留 + 正常停止不受影响”；在无真实推理环境下改这段代码无法给出可信回归证据，且会触碰模型生命周期的核心路径。
- 建议后续：列入下一个“真实本地模型验收”阶段，与 T8 真实 GGUF 环境一起做，验收标准 = 强杀父进程后 30 秒内子进程消失、显存释放、`stop()` 可直接结束 external 实例。
- 裁决：**STILL_OPEN**（代码未变、静态仍成立、运行未验证）。不阻断 PR #24（不是安全或数据完整性问题），不阻断迁移包发布。

---

## F-06 `/api/system/info` 向任意登录用户返回设置面板同源配置（Low）

- 原始问题：`info()` 用 `current_user`，返回 `_settings_payload(cfg)`，非管理员可读到 `upstream_base`、`tunnel_provider/tunnel_domain`、`org_*`、`watermark_text` 等；`upstream_key`/`tunnel_token` 已脱敏为 `****` 并带 `_set`。
- 当前代码状态：`backend/routers/system.py:226`（`async def info(user: dict = Depends(current_user))`）、`:258`（`"config": _settings_payload(cfg)`）；对照 `:294`（`/settings` 需 `admin_user`）。**未改**。
- 复现：普通用户 session `GET /api/system/info` → `config` 含上述字段，密钥为 `****`。
- 影响：信息暴露面（接入地址、组织配置），无密钥明文、非越权写入。
- 本轮不修的原因：修复必然改变 `/api/system/info` 对普通用户的响应结构（裁剪 `config`）。这是对外 API 契约变更，需要产品决策（前端当前未使用该字段，但第三方/脚本可能用）。按 T16 规则，改变既有 API 契约不在本轮授权范围。
- 建议后续：`/info` 对非管理员返回裁剪后的 `config`（仅 `frontend_url`、`org_name` 等展示字段），保留管理员全量；同步前端与文档，作为一次显式契约变更发布。
- 裁决：**STILL_OPEN**。不阻断 PR #24。

---

## F-07 422 校验错误回显客户端原始输入（Low）

- 原始问题：`backend/main.py:421-426` 把 `jsonable_encoder(exc.errors())` 原样放进响应，`input` 字段会回显提交内容；若异常字段是口令/`api_key`/带凭据 URL，会被回显并可能进入前端错误上报、诊断包、截图。
- 当前代码状态：`backend/main.py:422-424`（`{"detail": jsonable_encoder(exc.errors()), "code": "validation_error"}`）。**未改**。
- 复现（T13 已留证 `t13-evidence/probe-validation-echo.txt`）：`POST /api/auth/login` 提交 `{"username": {...}, "password": "..."}` → 响应 `detail[0].input` 为提交的对象。
- 影响：响应只回到请求者本人，非越权；风险在日志/截图/工单二次传播。
- 本轮不修的原因：剥离 `input` 会改变所有 422 响应体结构（`detail[]` 每项字段变化），属对外错误契约变更，需要与前端错误处理、SDK、诊断包一并评估。
- 建议后续：统一剥离 `input`（或只保留 `type/loc/msg`），口令字段永不回显；作为一次显式契约变更发布并补前端兼容。
- 裁决：**STILL_OPEN**。不阻断 PR #24。

---

## F-08 文件下载未复用统一路径守卫（Low）→ CLOSED

- 原始问题：`backend/routers/files.py:107-115`（`UPLOAD_DIR / str(row["stored_name"])` 直接拼），与 `attachments.upload_file_path` 的“裸文件名 / 非 symlink / 父目录一致”校验不一致。
- 本轮修改：`backend/routers/files.py:107-118`

```python
row = await attachments.get(user["id"], file_id)
if not row:
    raise error(404, "文件不存在", FILE_NOT_FOUND)
# T16 F08：与预览/删除/导出共用同一路径守卫，不再自己拼附件目录
path = attachments.upload_file_path(row)
if path is None:
    raise error(403, "文件存储路径不合法", FILE_INVALID)
if not path.exists():
    raise error(404, "文件已清理", FILE_CLEANED)
```

  同时移除因此失效的 `UPLOAD_DIR` 导入（`files.py:15` → `from ..config import EXPORT_DIR, TOOL_IMAGE_DIR`）。

- 修复前失败证据（语义）：旧实现对 `stored_name="../x.txt"` 会解析到上传目录之外并直接 `FileResponse`；`upload_file_path` 对这种名字返回 `None`。
- 修复后通过证据：`tests/test_t16_legacy_fixes.py`
  - `test_download_rejects_traversal_stored_name`：把 `uploads.stored_name` 改成 `../outside-*.txt` → `GET /api/chat/files/{id}` 返回 **403 `file_invalid`**，且响应体不含外部文件内容；同用例验证正常附件仍 200 且字节一致。
  - `test_upload_file_path_rejects_illegal_names`：`../x.txt`、`sub/x.txt`、`..`、空串一律 `None`；`1-ok.txt` 返回上传目录内路径。
- 契约影响：仅“非法存储名”由“可能读到目录外文件”变为 403；合法附件下载行为不变（同一用例覆盖）。
- 裁决：**CLOSED**。

---

## F-09 上传落盘无 fsync（Low）→ CLOSED

- 原始问题：`attachments._atomic_write` 写 `.part` 后直接 `os.replace`，断电后可能“库里有记录、正式文件 0 字节”。
- 本轮修改：`backend/services/attachments.py:_atomic_write`

```python
with open(part, "wb") as f:
    f.write(raw)
    f.flush()
    os.fsync(f.fileno())
os.replace(part, path)
if os.name != "nt":
    # 目录项也要落盘，否则 rename 本身可能丢失（Windows 无此语义）
    ...os.fsync(dir_fd)...
```

异常分支：清理 `.part`；若正式文件已存在但大小与写入长度不符，删除它，避免“正式文件名 + 半截内容”。

- 修复后通过证据：`tests/test_t16_legacy_fixes.py`
  - `test_atomic_write_fsyncs_before_rename`：spy `os.fsync`，断言改名之前确实调用；落盘内容一致；无 `.part` 残留。
  - `test_atomic_write_failure_leaves_no_half_file`：`os.fsync` 抛 `OSError(28)` → 抛出异常、目标文件不存在、无 `.part` 残留（不会留下“正式文件名 + 半截内容”）。
  - `test_upload_endpoint_writes_exact_bytes`：真实上传接口写入的字节与提交完全一致。
  - 既有 `tests/test_t11_upload_integrity.py`（强杀残留、原子改名）全部仍通过。
- 遗留说明：F-09 的核心风险是“掉电”，本机无法真实断电注入；本轮证据是“fsync 调用点 + 失败路径清理 + 写入字节一致”，属**机制级验证**，不等同于真实断电验收。此边界在报告中保留。
- 契约影响：无（接口、文件位置、命名不变）。
- 裁决：**CLOSED**（机制已落实并有测试；真实断电未测，仅记为验证边界）。

---

## 对 PR #24 的影响

- F-08、F-09 已在本分支修复并有测试，**降低**了合并风险。
- F-04、F-06、F-07 仍开放，但均为 Medium/Low、非安全失陷、非数据破坏，且其中 F-06/F-07 的修复本身需要契约变更决策。它们作为已知限制记录，不构成合并阻断，但必须在发布说明中保留。
