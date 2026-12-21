# T11：只作用于本仓库的 Python 进程清理脚本。
#
# 默认只列清单（不杀）；要真杀必须同时给 -Kill 和显式 -Pid 列表，
# 且每个 PID 仍然要通过命令行 / 可执行文件路径校验。
#
#   pwsh -File scripts/t11_process_guard.ps1                     # 只列
#   pwsh -File scripts/t11_process_guard.ps1 -Kill -Pid 123,456  # 逐个校验后杀
param(
    [switch]$Kill,
    [Alias('Pid')]
    [int[]]$Pids = @(),
    [string]$RepoRoot = "D:\nasbsdp\t2-full-danger-impl",
    [string]$LogDir = "D:/nasbsdp/ui03/t11-evidence",
    [string[]]$TrustedRoots = @("D:\nasbsdp\.venvs")
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path -LiteralPath $RepoRoot).Path
$roots = @($repo) + @($TrustedRoots | Where-Object { $_ })
$logFile = Join-Path $LogDir ("process-cleanup-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Record([string]$text) {
    $line = "[" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + "] " + $text
    $line | Tee-Object -FilePath $logFile -Append
}

function Test-InRepo([string]$cmd, [string]$exe) {
    foreach ($root in $roots) {
        if ($cmd -like "*$root*") { return $true }
        if ($exe -like "*$root*") { return $true }
    }
    return $false
}

$own = @()
Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" | ForEach-Object {
    $cmd = [string]$_.CommandLine
    $exe = [string]$_.ExecutablePath
    $own += [pscustomobject]@{
        Pid     = $_.ProcessId
        Parent  = $_.ParentProcessId
        Command = $cmd
        Exe     = $exe
        InRepo  = (Test-InRepo $cmd $exe)
    }
}

if ($own.Count -eq 0) { Write-Record "没有发现 python 进程"; exit 0 }

Write-Record ("检查 " + $own.Count + " 个 python 进程；本仓库：" + $repo)
foreach ($p in $own) {
    $verdict = if ($p.InRepo) { "CANDIDATE" } else { "SKIP" }
    Write-Record ("PID=" + $p.Pid + " PARENT=" + $p.Parent + " DECISION=" + $verdict + " CMD=" + $p.Command)
}

if (-not $Kill) {
    Write-Record "只列清单，未执行任何终止（加 -Kill -Pid ... 才会动手）"
    exit 0
}

if ($Pids.Count -eq 0) {
    throw "-Kill 必须配合显式 -Pid 列表；本脚本不允许按时间/名称批量终止"
}

foreach ($id in $Pids) {
    $target = $own | Where-Object { $_.Pid -eq $id }
    if (-not $target) { Write-Record ("PID=" + $id + " DECISION=SKIP REASON=不是 python 进程或已退出"); continue }
    if (-not $target.InRepo) {
        Write-Record ("PID=" + $id + " DECISION=SKIP REASON=命令行/可执行路径不属于本仓库，可能是其他项目")
        continue
    }
    try {
        Stop-Process -Id $id -Force -ErrorAction Stop
        Write-Record ("PID=" + $id + " DECISION=KILL RESULT=ok CMD=" + $target.Command)
    } catch {
        Write-Record ("PID=" + $id + " DECISION=KILL RESULT=failed ERROR=" + $_.Exception.Message)
    }
}

Write-Record ("记录文件：" + $logFile)
