#!/usr/bin/env bash
# Linux / macOS 一键更新 / 恢复：./update.sh 打开菜单，
# ./update.sh --auto 直接更新，./update.sh --restore 回滚到上一版。
set -e
cd "$(dirname "$0")"

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  echo "没有找到 python3，请先用 start.sh 完成安装。"
  exit 1
fi

PYTHONIOENCODING=utf-8 exec "$PY" -m backend.services.update_cli "$@"
