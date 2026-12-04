#!/bin/bash
# macOS 双击更新 / 恢复：Finder 里双击本文件即可
cd "$(dirname "$0")"
chmod +x update.sh 2>/dev/null || true
./update.sh "$@"
echo
echo "按回车关闭这个窗口。"
read -r _
