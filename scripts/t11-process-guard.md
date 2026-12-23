# T11：本项目专用进程清理（防止误杀其他项目）

T10 阶段出过一次事故：为了清掉 pytest 残留进程，按“最近 25 分钟启动的 python 进程”批量
`Stop-Process`，误杀同一台机器上 `E:\微信公众号文章抓取` 项目正在跑的 pytest。为避免重演，
T11 固化为下面的规范，并提供只作用于本仓库的清理脚本。

## 铁律

1. **禁止**只按进程名 + 启动时间批量终止 Python 进程。
2. 终止前必须联合核对：命令行、工作目录、仓库路径、父子进程关系，四项至少三项一致。
3. 只优先停止本任务自己启动的进程（知道 PID 的直接用 PID）。
4. 无法确认归属的进程一律不杀，写进报告交给人工处理。
5. 每次清理都要留记录：PID、命令行、工作目录、判定依据、动作、结果。

## 正确做法

```powershell
# 1) 先只看不杀（默认行为）
pwsh -File scripts/t11_process_guard.ps1

# 2) 确认列表里的进程确实属于 D:\nasbsdp 这个仓库后，再逐个按 PID 结束
pwsh -File scripts/t11_process_guard.ps1 -Kill -Pid 12345,23456
```

脚本的判定逻辑：
- 读取每个 python 进程的 `CommandLine`，必须包含仓库路径或 `pytest` 且 `ExecutablePath` 在本仓库虚拟环境内；
- 读取 `Win32_Process` 的父进程，必要时排除 IDE / 语言服务器（`pyright`、`jedi`、`pylance`）；
- 不满足条件的进程只打印 `SKIP`，`-Kill` 也不会动它们；
- `-Kill` 只接受显式 `-Pid` 列表，不接受“按时间批量”。

## 记录

清理记录写在 `D:/nasbsdp/ui03/t11-evidence/process-cleanup-*.log`，格式：

```
[时间] PID=12345 DECISION=KILL REASON=cmdline 含 D:\nasbsdp\t2-full-danger-impl 且父进程为 pwsh 启动的 pytest
[时间] PID=23456 DECISION=SKIP REASON=cmdline 指向 E:\微信公众号文章抓取，属于其他项目
```
