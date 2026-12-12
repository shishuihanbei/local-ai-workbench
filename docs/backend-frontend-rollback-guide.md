# 后台与用户前端整合回滚方案

- 适用分支：`feat/backend-frontend-integration-20261212`
- 基线 main：`e86b8257bd36e45b26378a4afc0962f4aee6ca82`
- 回滚目标：恢复到整合前控制台 6 分组、用户前端原模式切换与管理员入口缺失状态，或按提交逐项回退。
- 前提：本轮没有数据库迁移、没有生产部署、没有依赖变更。因此回滚不需要恢复生产数据库，也不需要卸载依赖。

## 1. 回滚分级

### 1.1 仅撤 UI 变更

适用：导航或前端显示异常，但后端接口正常。

```powershell
git -C D:\nasbsdp\local-ai-workbench checkout main -- `
  backend/console/nav-map.js `
  backend/console/core.js `
  backend/console/tabs.js `
  backend/console/console-ui.css `
  backend/console/index.html `
  frontend/index.html `
  frontend/models.js `
  frontend/app.ui.css
```

如果已提交，使用对应 commit 的父提交恢复上述文件，不要直接改写远程历史。

### 1.2 撤权限分组变更

适用：角色授权页分组显示异常。

```powershell
git -C D:\nasbsdp\local-ai-workbench checkout main -- backend/security.py
```

服务端 `ADMIN_PATH_PERMISSIONS` 未改；回退 `PERMISSION_GROUPS` 只影响授权页展示分组，不影响已保存角色权限值。

### 1.3 撤测试与文档

```powershell
git -C D:\nasbsdp\local-ai-workbench checkout main -- `
  tests/test_console_nav.py `
  tests/test_plugin_governance.py `
  README.md `
  docs/architecture-handbook.md
```

新增的调查和交付文档可保留，不影响运行；如需清理，只删除本轮新增文件，不删除既有日志、备份或用户文件。

### 1.4 整分支回退

如果分支已提交但未合并：

```powershell
git -C D:\nasbsdp\local-ai-workbench switch main
git -C D:\nasbsdp\local-ai-workbench branch -D feat/backend-frontend-integration-20261212
```

如果已创建 PR 但未合并，先关闭 PR，再删除远端分支；不要强推 main。

## 2. 数据库

- 本轮未执行迁移。
- 生产库 SHA256 保持 `7B25C034CE6DF8F60392A1A30F89EE73321CD96B6701FE12D88F056733235649`。
- 如果后续版本引入了迁移，回滚前必须先备份 `data\workbench.db`，并按迁移版本逐级降级；本轮不需要。
- 不要用旧数据库覆盖生产库来“回滚 UI”。

## 3. 配置与依赖

- 未修改 Provider、生产配置、requirements、constraints 或索引。
- 未安装、卸载或升级依赖。
- 未安装 OpenCode、Node/Bun；未启动 Docker。
- 不需要回滚 pip 或 npm 包。

## 4. 临时验证环境

- 临时实例 `http://127.0.0.1:9125/` 使用 `D:\nasbsdp\.tmp-ui-20261212b`。
- 临时管理员仅存在于临时数据库。
- 停止实例不会影响生产数据。
- 临时目录和日志按证据保留，不主动删除；如需清理，需用户明确同意。

## 5. 回滚验收

1. 控制台恢复原 6 分组，39 个页签仍可打开。
2. 用户前端恢复原模式切换，管理员入口状态与回滚前一致。
3. `/api/admin/overview`、`/api/users` 等接口仍按原权限返回。
4. 生产库大小和 SHA256 不变。
5. `node --check` 与 Python AST 语法检查通过。
6. 记录回滚时间、执行人、涉及文件和最终 commit。

## 6. 风险提示

- 不要只回退前端而保留后端权限分组改动，否则授权页会显示旧分组但后端仍按新分组。
- 不要删除 `docs/backend-frontend-integration-spec.md` 作为“回滚”，它是审计证据。
- 如果 PR 已合并，使用 `git revert` 生成反向提交，不要改写 main 历史。
