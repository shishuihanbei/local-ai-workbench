#!/usr/bin/env sh
# 本机管理员密码重置（Linux / macOS）
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python reset-password.py "$@"
fi
exec python3 reset-password.py "$@"
