# 打包 Windows 发行包：把"能直接跑起来"的一套文件装进 dist，供安装器或绿色版使用。
#
#   powershell -File scripts\build_release.ps1                 # 打当前版本
#   powershell -File scripts\build_release.ps1 -Version 0.20.7.0
#   powershell -File scripts\build_release.ps1 -NoZip          # 只准备 payload，留给 Inno Setup 编译
#
# 产物
#   dist\payload\                                    安装器/绿色版的文件树
#   dist\LocalAIWorkbench-<版本>-win-x64.zip         解压即用的绿色版
#   dist\LocalAIWorkbench-<版本>-win-x64.zip.sha256  校验值
param(
    [string]$Version = "",
    [string]$OutDir = "dist",
    [switch]$NoZip
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location -LiteralPath $root

if (-not $Version) {
    $line = Select-String -Path "backend\version.py" -Pattern '^VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
    if (-not $line) { throw "读不到 backend\version.py 里的 VERSION" }
    $Version = $line.Matches[0].Groups[1].Value
}
Write-Host "==> 版本 $Version" -ForegroundColor Cyan

# T20：-OutDir 传绝对路径时 Join-Path 会拼出 "D:\repo\D:\evidence" 这种非法路径，
# New-Item 直接报 "The given path's format is not supported"。绝对路径原样使用。
if ([System.IO.Path]::IsPathRooted($OutDir)) {
    $outPath = [System.IO.Path]::GetFullPath($OutDir)
} else {
    $outPath = Join-Path $root $OutDir
}
$payload = Join-Path $outPath "payload"
if (Test-Path $payload) { Remove-Item -LiteralPath $payload -Recurse -Force }
New-Item -ItemType Directory -Path $payload -Force | Out-Null

# 运行工作台需要的东西；data/models/platforms 是运行时产物，不打包
$dirs = @("agent", "backend", "frontend", "deploy", "plugins", "docs")
$files = @(
    "run.py", "update_journal.py",
    "requirements.txt", "requirements-ocr.txt",
    "start.ps1", "start.bat", "stop.ps1", "stop.bat", "restart.ps1", "restart.bat",
    "update.bat", "update.sh", "update.command",
    "uninstall.ps1", "uninstall.bat", "uninstall.sh",
    "open.ps1", "open.sh", "start.sh", "start-macos.command", "stop.sh", "restart.sh",
    "reset-password.py", "reset-password.bat", "reset-password.sh",
    "recover-admin-role.py",
    "README.md", "CHANGELOG.md", "LICENSE", "SECURITY.md",
    "docker-compose.yml", "Dockerfile", ".dockerignore"
)
# 仅随包发布文档里引用的运维脚本；评测/性能等开发脚本不入包
$opsScripts = @("install-systemd.sh", "install-launchd.sh")

$xd = @("__pycache__", ".pytest_cache", "node_modules", "data", "tests")
$xf = @("*.pyc", "*.pyo", "*.log", "*.bak", "*.pid", "*.port", "*.tmp", "config.json", "secret.key")

foreach ($d in $dirs) {
    if (-not (Test-Path $d)) { continue }
    $rc = robocopy $d (Join-Path $payload $d) /E /XD @xd /XF @xf /NFL /NDL /NJH /NJS /NP
    if ($LASTEXITCODE -ge 8) { throw "复制 $d 失败（robocopy $LASTEXITCODE）" }
}
foreach ($f in $files) {
    if (Test-Path $f) { Copy-Item -LiteralPath $f -Destination $payload -Force }
}
foreach ($f in $opsScripts) {
    $src = Join-Path "scripts" $f
    if (Test-Path $src) {
        New-Item -ItemType Directory -Path (Join-Path $payload "scripts") -Force | Out-Null
        Copy-Item -LiteralPath $src -Destination (Join-Path $payload "scripts") -Force
    }
}

# 运行时目录先占位，start.ps1 会往里写
foreach ($d in @("data", "data\logs", "models", "platforms")) {
    New-Item -ItemType Directory -Path (Join-Path $payload $d) -Force | Out-Null
}
Set-Content -LiteralPath (Join-Path $payload "VERSION.txt") -Value $Version -Encoding ascii

# 绿色版双击入口：装完就能用，和仓库里的 start.bat 共用同一套逻辑
$installBat = @"
@echo off
chcp 65001 >nul
title 本地 AI 工作台 · 首次安装
echo.
echo   第一次运行会创建虚拟环境并安装依赖，需要几分钟，之后启动就很快。
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
pause
"@
Set-Content -LiteralPath (Join-Path $payload "首次安装并启动.bat") -Value $installBat -Encoding utf8

$sizeMb = [math]::Round(((Get-ChildItem $payload -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
$count = (Get-ChildItem $payload -Recurse -File).Count
Write-Host "==> payload 就绪：$count 个文件，$sizeMb MB" -ForegroundColor Green

if ($NoZip) { Write-Host "==> 已跳过 zip（-NoZip）"; return }

$zip = Join-Path $outPath ("LocalAIWorkbench-{0}-win-x64.zip" -f $Version)
if (Test-Path $zip) { Remove-Item -LiteralPath $zip -Force }
Compress-Archive -Path (Join-Path $payload "*") -DestinationPath $zip -CompressionLevel Optimal
$hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
Set-Content -LiteralPath ($zip + ".sha256") -Value ("{0}  {1}" -f $hash, (Split-Path $zip -Leaf)) -Encoding ascii
$zipMb = [math]::Round(((Get-Item $zip).Length / 1MB), 1)
Write-Host "==> $zip（$zipMb MB）" -ForegroundColor Green
Write-Host "    SHA256 $hash"
