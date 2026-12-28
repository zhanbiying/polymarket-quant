#!/bin/bash
# Initial deployment only. Do not overwrite a remote database, even after a failed attempt.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [[ -z ${PM_TARGET:-} && -f data/deploy-target ]]; then
    PM_TARGET=$(cat data/deploy-target)
fi
: "${PM_TARGET:?Set PM_TARGET to the verified SSH user@host}"
PORT="${PM_PORT:-22}"
if [[ ! "$PM_TARGET" =~ ^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+$ || ! "$PORT" =~ ^[0-9]+$ ]]; then exit 2; fi
test -s data/server_known_hosts || { echo "需要预先核对目标主机并将公钥保存到 data/server_known_hosts"; exit 1; }
commit=$(git rev-parse HEAD)
test "$commit" = "$(git rev-parse origin/main)"
git diff --quiet HEAD --
docker compose ps --status running --services | grep -qx db
docker compose ps --status running --services | grep -qx web
socket=$(mktemp -d /tmp/pqdeploy.XXXXXXXX)
ssh_opts=(-p "$PORT" -S "$socket/ssh" -o ConnectTimeout=16 -o StrictHostKeyChecking=yes
          -o UserKnownHostsFile="$PWD/data/server_known_hosts" -o ServerAliveInterval=15)
remote() { ssh "${ssh_opts[@]}" -o BatchMode=yes "$PM_TARGET" "$@"; }
services=(web)
if docker compose ps --status running --services | grep -qx rapid; then services+=(rapid); fi
resume=0
on_exit() {
    if [[ $resume = 1 ]]; then
        echo "尚未启动远程进程，恢复本机模拟。"
        docker compose start "${services[@]}" || echo "请检查本机 Web 服务。"
    fi
    ssh "${ssh_opts[@]}" -O exit "$PM_TARGET" >/dev/null 2>&1 || true
    rmdir "$socket" 2>/dev/null || true
}
trap on_exit EXIT
ssh "${ssh_opts[@]}" -o NumberOfPasswordPrompts=1 -fNM "$PM_TARGET"
remote 'set -e
command -v openssl >/dev/null
docker compose version
docker info >/dev/null
if command -v ss >/dev/null && ss -lnt | grep -Eq ":(8765|55439)[[:space:]]"; then
    echo "目标端口已使用，停止首次部署。"
    exit 1
fi
test ! -e /opt/polymarket-quant || { echo "服务器目录已经存在，停止首次部署。"; exit 1; }
test -z "$(docker volume ls -q --filter name=polymarket-quant_quant-db)"
test -z "$(docker ps -aq --filter label=com.docker.compose.project=polymarket-quant)"
mkdir -m 700 /opt/polymarket-quant'
git archive --format=tar.gz "$commit" | remote 'cd /opt/polymarket-quant && tar -xzf -'
remote "cd /opt/polymarket-quant && echo $commit > REVISION"
remote 'set -eu
cd /opt/polymarket-quant
umask 077
secret=$(openssl rand -hex 24)
printf "QUANT_DB_PASSWORD=%s\n" "$secret" > .env
docker compose build web rapid
docker compose up -d --wait db
docker compose run --no-deps --rm -T web python -c "from quant import feed; m=feed.page(limit=4)[0]; assert m and feed.books(m); print(\"Verified market feed\")"
tables=$(docker compose exec -T db psql -U quant -d quant -Atc "select count(*) from pg_tables where schemaname=current_schema()")
test "$tables" = 0'
mkdir -p data/backups
file="data/backups/cutover-$(date +%Y%m%d-%H%M%S).dump"
resume=1
docker compose stop -t 40 "${services[@]}"
docker compose exec -T db pg_dump -U quant -d quant --no-owner --no-privileges -Fc > "$file"
test -s "$file"
sql="select count(*),md5(string_agg(name||':'||payload,',' order by name collate \"C\")) from snapshots;"
before=$(echo "$sql" | docker compose exec -T db psql -v ON_ERROR_STOP=1 -U quant -d quant -At)
remote 'cd /opt/polymarket-quant && docker compose exec -T db pg_restore --no-owner --no-privileges --single-transaction -U quant -d quant' < "$file"
after=$(echo "$sql" | remote 'cd /opt/polymarket-quant && docker compose exec -T db psql -v ON_ERROR_STOP=1 -U quant -d quant -At')
test -n "$before" && test "$before" = "$after" || { echo "数据不一致，终止切换。"; exit 1; }
echo "数据库记录数和校验值一致 $after"
# The server may start even if SSH disconnects. Avoid automatic double processing.
resume=0
remote 'cd /opt/polymarket-quant && docker compose up -d --no-build --wait web rapid && docker compose ps'
remote 'cd /opt/polymarket-quant && docker compose exec -T web python -' <<'PY'
import time, http.client, json
first=time.time()
for attempt in range(36):
    try:
        con = http.client.HTTPConnection("127.0.0.1", 8765, timeout=5)
        con.request("GET","/api/state")
        d=json.load(con.getresponse())
        latest=d.get("latest") or {}
        if (d["mode"] == "paper" and latest.get("at", 0) > first
                and not d["health"]["全市场"]["error"]):
            print("服务器采集中", d["stats"], d["account"]["strategies"])
            break
    except (OSError,ValueError,http.client.HTTPException):
        pass
    time.sleep(5)
else:
    raise SystemExit("未验证到新扫描。请核对远程容器，避免同时运行两份模拟。")
PY
echo "远程模拟服务已启动。请使用单独的 SSH 隧道访问面板。"
