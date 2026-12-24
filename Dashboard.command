#!/bin/bash
# A local-only SSH forward. Keep the terminal open while using the dashboard.
set -eu
cd "$(dirname "$0")"
if [[ -z ${PM_TARGET:-} && -f data/deploy-target ]]; then
    PM_TARGET=$(cat data/deploy-target)
fi
: "${PM_TARGET:?Set PM_TARGET to the verified SSH user@host}"
PORT="${PM_PORT:-22}"
if [[ ! "$PM_TARGET" =~ ^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+$ || ! "$PORT" =~ ^[0-9]+$ ]]; then exit 2; fi
test -s data/server_known_hosts || { echo "请先核对 SSH 主机公钥。"; exit 1; }
echo "连接后在浏览器打开 http://127.0.0.1:8766/ ，关闭此窗口会断开面板连接。"
exec ssh -NT -p "$PORT" -o ConnectTimeout=16 -o ServerAliveInterval=20 -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$PWD/data/server_known_hosts" -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:8766:127.0.0.1:8765 "$PM_TARGET"
