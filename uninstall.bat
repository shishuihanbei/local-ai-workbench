@echo off
setlocal
cd /d "%~dp0"
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS%" set "PS=pwsh"
"%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" %*
set "RC=%ERRORLEVEL%"
rem 只有全删模式（程序、数据、模型、下载都清空）才清理脚本和目录。
rem -DryRun、取消确认、-KeepData / -KeepModels 时必须保留卸载脚本和用户数据，不能 rmdir 整个目录。
if exist "%~dp0backend" goto end
if exist "%~dp0platforms" goto end
if exist "%~dp0.venv" goto end
if exist "%~dp0data" goto end
if exist "%~dp0models" goto end
if exist "%~dp0downloads" goto end
if exist "%~dp0uninstall.ps1" del /f /q "%~dp0uninstall.ps1" >nul 2>nul
if exist "%~dp0uninstall.sh" del /f /q "%~dp0uninstall.sh" >nul 2>nul
(goto) 2>nul & rmdir /s /q "%~dp0"
:end
if not "%RC%"=="0" (
  echo.
  echo Uninstall failed. See messages above.
  pause
)
rem 仍然有保留内容时，连 uninstall.bat 自身也保留，方便稍后查看或重新执行
if exist "%~dp0backend" goto exit
if exist "%~dp0platforms" goto exit
if exist "%~dp0.venv" goto exit
if exist "%~dp0data" goto exit
if exist "%~dp0models" goto exit
if exist "%~dp0downloads" goto exit
(goto) 2>nul & del "%~f0"
:exit
exit /b %RC%