# T16-09 Git 与 PR 状态（含推送路径说明）

## 1. 开工基线（本轮开始时实测，与任务书预期一致，无偏差）

| 项 | 实测值 |
| --- | --- |
| 仓库 | `D:\nasbsdp\t2-full-danger-impl`（worktree；`.git` 为文件 → `D:/nasbsdp/local-ai-workbench/.git/worktrees/t2-full-danger-impl`） |
| 分支 | `feat/t2-full-danger-20261217` |
| HEAD | `6ffbb1827394f47ba6ecf9cc80c55bd4cbe70c55` |
| 父提交 | `3918e979fda59b70684156f50635ce65d8436d1c` |
| tree | `dc07bfccadad5e516b4d321d3b2ff7fe74aba610` |
| 工作区 | clean |
| `origin/main` | `55c115c99d3f88c575c08468b3e6a0e8cfb6c5be` |
| PR #24 | `state=open`、`merged=false`、head=`6ffbb18`、base=`feat/confirm-danger-complete-20261217`、commits=38、changed_files=171 |
| CI（T14 提交） | run `50959517778`，5/5 success |

## 2. 本轮提交

```
HEAD      32fd8bac02d57c09ba144df82ad186d8bbaf4a03
tree      03900d93a490c1bf49eee55228477e31bef8749a
parent    6ffbb1827394f47ba6ecf9cc80c55bd4cbe70c55
author    shishuihanbei <255824885+shishuihanbei@users.noreply.github.com> 1797950700 +0000
committer 同 author
subject   fix(update): 迁移包补 update_journal.py 并加固日志故障下的回滚（T16 F01/F02/F03）
```

`git diff --stat 6ffbb18 HEAD`：

```
 CHANGELOG.md                               |  18 ++
 backend/routers/files.py                   |   7 +-
 backend/services/attachments.py            |  27 ++-
 backend/services/backup.py                 |   5 +-
 backend/services/update_runner.py          | 162 ++++++++++++----
 docs/release-notes-t14.md                  |   4 +-
 docs/release-notes-t16.md                  |  60 ++++++
 tests/t16_upgrade_child.py                 | 160 ++++++++++++++++
 tests/test_t14_upgrade_completion.py       |  14 +-
 tests/test_t16_journal_failure_rollback.py | 178 ++++++++++++++++++
 tests/test_t16_legacy_fixes.py             | 114 ++++++++++++++++
 tests/test_t16_packaging.py                | 287 +++++++++++++++++++++++++++++
 tests/test_update.py                       |  21 ++-
 update_journal.py                          |  32 +++-
 14 files changed, 1038 insertions(+), 51 deletions(-)
```

新增提交是正常新提交（`--no-ff` 意义上的普通提交），**没有** amend 到历史提交、**没有** rebase、**没有**改 main、**没有**删除任何提交或分支。工作区在提交后保持 clean。

## 3. 推送路径（git 协议被阻断，改走 GitHub REST API）

现象：`github.com` 的 git over HTTPS 在当前链路上被 TLS 阻断（`git push`/`git fetch` 不可用），`api.github.com` 正常。

实际采用：`D:\nasbsdp\ui03\t16-audit\push_via_api.py`

1. 凭据仅用 `git credential fill`（protocol=https, host=github.com）在进程内读取，**未打印、未落盘**；
2. 用 `git cat-file blob HEAD:<path>` 取每个文件的原始字节（避免 CRLF 归一化导致 blob 不一致），逐个 `POST /git/blobs`，回读 SHA 与本地 `git hash-object` 比对；
3. `POST /git/trees` 组装树，回读 tree SHA 与本地 `git rev-parse` 一致；
4. `POST /git/commits`；最后 `PATCH /git/refs/heads/feat/t2-full-danger-20261217`（`force=false`，纯快进）。

过程中的真实挫折与处理（如实记录，不掩饰）：

| 现象 | 定位 | 处理 |
| --- | --- | --- |
| 首次 `POST /git/commits` 返回 422，提示 message 不合法 | 提交信息末尾缺少换行 | 脚本改为原样携带 `%B` 输出（含尾换行） |
| 多次 `RemoteDisconnected` | 代理出口抖动（WARP） | 脚本加 4 次退避重试；重试前先确认 ref 未被改动 |
| API 生成的 commit SHA 与本地不一致 | GitHub 创建 commit 时会**裁掉** message 末尾换行，且时间戳被归一化为 UTC（`+0000`） | 本地把 author/committer 时间统一为 `2026-12-22T14:45:00Z`；再用 `hash-object -w -t commit` 写入与 API 完全相同的字节流，使本地 SHA 与 API SHA 一致 |
| 期间 API 侧产生过未被引用的 commit 对象 | 失败/半成功尝试 | 已确认 `fb781df…`、`ef65b1b…` 均**不在任何分支上**，属不可达对象，不影响仓库状态；最终被引用的只有 `32fd8ba` |

最终本地与远端同一 SHA，后续 `git` 侧不需要或不需担心历史分叉。

## 4. 推送后回读（GitHub 侧，非本地声明）

```
GET /git/ref/heads/feat/t2-full-danger-20261217  -> 32fd8bac02d57c09ba144df82ad186d8bbaf4a03
GET /commits/32fd8ba…  -> tree=03900d93a490c1bf49eee55228477e31bef8749a
                          parents=6ffbb1827394f47ba6ecf9cc80c55bd4cbe70c55
                          files=14
GET /pulls/24          -> state=open  merged=false
                          head=32fd8bac02d57c09ba144df82ad186d8bbaf4a03
                          base=feat/confirm-danger-complete-20261217
                          commits=39  changed_files=176
```

说明：PR 的 `changed_files` 从 171 变 176，是相对 base 分支累计的差异（含本轮 14 个文件与既有文件重叠/新增），不是本轮单独改动数量；本轮自身改动为 14 个文件。

## 5. 纪律核对

| 约束 | 状态 |
| --- | --- |
| 未修改 `main` | ✅ `origin/main` 仍为 `55c115c` |
| 未合并 PR #24 | ✅ `merged=false`、`state=open` |
| 未强推 | ✅ ref 更新为快进（旧值 `6ffbb18` 是新提交的父） |
| 未改写/删除提交 | ✅ 仅新增一个提交 |
| 未改 PR 描述 | ✅ 本轮未授权，未改动 |
| 未删除分支 | ✅ |
| 未改依赖/测试要求 | ✅ 依赖文件零改动（`requirements*.txt` 不在 diff 中） |

## 6. CI（新 head 上实际触发并回读）

```
GET /actions/runs?head_sha=32fd8ba…  -> 51083278466  event=pull_request
GET /actions/runs/51083278466        -> status=completed  conclusion=success
GET /actions/runs/51083278466/jobs   -> e2e success
                                        test (3.10) success
                                        test (3.12) success
                                        frontend success
                                        mobile-voice success
                                        5/5 success
```

测试 job 的实测汇总行（日志已落盘 `ci-test310.log` / `ci-test312.log`）：

| job | 汇总 |
| --- | --- |
| test (3.12) | `1685 passed, 81 skipped, 1 warning in 195.39s` |
| test (3.10) | `1685 passed, 81 skipped, 1 warning in 204.78s` |

与 T14 CI 基线（`50959517778`：1669 passed / 81 skipped）对比：**+16 passed、skip 不变（81）**，与本地新增 16 条测试一致。Linux 侧 skip 比 Windows 本地多 1 条，是既有的平台差异（POSIX/Windows 权限位相关），非本轮引入。

## 7. 遗留的 Git 侧事项（如实记录）

- 推送过程中 API 侧留下 2 个**不可达** commit 对象（`fb781df…`、`ef65b1b…`），不在任何 ref 上，不影响分支、PR、CI；无法通过公开 API 删除，属正常运行噪声。
- 本轮把 author/committer 时间统一为 UTC（`2026-12-22T14:45:00Z`）以便与 GitHub 生成的对象字节一致；这是同一个时间点的等价表示，不影响提交语义。
- PR 描述本轮未授权修改，未改动；PR 仍为 `open`、未合并。
