@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Local AI Workbench - Update / Restore
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

set "PYEXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

"%PYEXE%" -m backend.services.update_cli %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" echo See messages above. Log: data\updates\apply.log
rem Keep the window open only for double-click runs (no arguments).
if "%~1"=="" pause
exit /b %CODE%
