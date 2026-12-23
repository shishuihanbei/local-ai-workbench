#!/usr/bin/env bash
# T11：Linux 宿主机（真实 systemd）部署验证脚本 —— 需在现场物理机/云主机上以 root 执行。
#
# 本脚本覆盖容器里无法验证的四项：
#   1. systemd 服务管理（start/stop/restart/status）
#   2. 开机自启动（enable + 重启后自动拉起）
#   3. ProtectSystem=full 等沙箱参数真实生效
#   4. 服务异常退出（kill -9）后由 systemd 自动拉起
#
# 用法：
#   sudo bash scripts/t11_linux_host_validate.sh /opt/local-ai-workbench 9100
#
# 产物：每个步骤打印 PASS/FAIL，并把关键命令输出写到 $OUT 目录，便于回传归档。
set -u

ROOT="${1:-/opt/local-ai-workbench}"
PORT="${2:-9100}"
UNIT="local-ai-workbench"
OUT="${OUT:-/tmp/t11-linux-host-$(date +%Y%m%d-%H%M%S)}"
mkdir -p "$OUT"
RESULT="$OUT/summary.txt"
: > "$RESULT"

pass() { echo "PASS  $1" | tee -a "$RESULT"; }
fail() { echo "FAIL  $1" | tee -a "$RESULT"; }
skip() { echo "SKIP  $1" | tee -a "$RESULT"; }

if [[ "$(id -u)" -ne 0 ]]; then
  echo "需要 root（或 sudo）执行" >&2
  exit 2
fi
if [[ "$(ps -p 1 -o comm=)" != "systemd" ]]; then
  fail "PID1 不是 systemd（当前：$(ps -p 1 -o comm=)），本机不能做生产级自启验证"
  exit 3
fi

echo "== 0. 环境 ==" | tee -a "$RESULT"
uname -a >> "$OUT/uname.txt" 2>&1
systemctl --version | head -1 >> "$OUT/uname.txt" 2>&1
cat /etc/os-release >> "$OUT/uname.txt" 2>&1

echo "== 1. 服务定义 ==" | tee -a "$RESULT"
systemctl cat "$UNIT" > "$OUT/unit.txt" 2>&1
if systemctl cat "$UNIT" > /dev/null 2>&1; then
  pass "unit 已安装：$UNIT"
else
  fail "unit 不存在：$UNIT（先执行 scripts/install-systemd.sh）"
  exit 3
fi

grep -E '^(ExecStart|User|ProtectSystem|ProtectHome|PrivateTmp|NoNewPrivileges|ReadWritePaths)' "$OUT/unit.txt" >> "$RESULT"

echo "== 2. ProtectSystem=full 生效 ==" | tee -a "$RESULT"
PID="$(systemctl show -p MainPID --value "$UNIT")"
if [[ -z "$PID" || "$PID" == "0" ]]; then
  systemctl start "$UNIT"
  sleep 3
  PID="$(systemctl show -p MainPID --value "$UNIT")"
fi
if [[ -n "$PID" && "$PID" != "0" ]]; then
  grep -E 'ProtectSystem|ProtectHome|NoNewPrivileges|PrivateTmp' "/proc/$PID/status" > "$OUT/proc-status.txt" 2>&1 || true
  if grep -q '^ProtectSystem:\s*full' "/proc/$PID/status"; then
    pass "ProtectSystem=full 已在进程挂载命名空间中生效"
  else
    fail "ProtectSystem=full 未生效（见 $OUT/proc-status.txt）"
  fi
else
  fail "服务没有起来，MainPID 为空"
fi

echo "== 3. 健康检查与业务可用 ==" | tee -a "$RESULT"
if curl -fsS "http://127.0.0.1:$PORT/api/health" -o "$OUT/health.json"; then
  pass "健康检查可访问：$(cat "$OUT/health.json")"
else
  fail "健康检查失败（端口 $PORT）"
fi

echo "== 4. systemctl restart / stop / start ==" | tee -a "$RESULT"
for action in restart stop start; do
  if systemctl "$action" "$UNIT" >> "$OUT/systemctl.log" 2>&1; then
    sleep 2
    if [[ "$action" == "stop" ]]; then
      systemctl is-active --quiet "$UNIT" && fail "stop 后仍在运行" || pass "stop 生效"
    else
      systemctl is-active --quiet "$UNIT" && pass "$action 生效" || fail "$action 后未运行"
    fi
  else
    fail "systemctl $action 失败"
  fi
done

echo "== 5. 异常退出自动拉起 ==" | tee -a "$RESULT"
PID="$(systemctl show -p MainPID --value "$UNIT")"
if [[ -n "$PID" && "$PID" != "0" ]]; then
  kill -9 "$PID"
  sleep 8
  NEW="$(systemctl show -p MainPID --value "$UNIT")"
  if [[ -n "$NEW" && "$NEW" != "0" && "$NEW" != "$PID" ]]; then
    pass "kill -9 后 systemd 重新拉起（旧 PID $PID → 新 PID $NEW）"
  else
    fail "kill -9 后没有自动拉起（PID $PID → '$NEW'）"
  fi
fi

echo "== 6. 开机自启 ==" | tee -a "$RESULT"
if systemctl is-enabled --quiet "$UNIT"; then
  pass "已 enable（重启后自动启动）"
  echo "注意：需要现场执行一次 reboot，重启后运行："
  echo "  systemctl is-active $UNIT && curl -fsS http://127.0.0.1:$PORT/api/health"
  echo "把结果补记到本目录 reboot-after.txt，才算验证完成"
else
  fail "未 enable，重启后不会自启"
fi

echo
echo "结果汇总：$RESULT"
echo "证据目录：$OUT"
grep -c '^PASS' "$RESULT" | xargs -I{} echo "PASS 数量：{}"
grep -c '^FAIL' "$RESULT" | xargs -I{} echo "FAIL 数量：{}"
