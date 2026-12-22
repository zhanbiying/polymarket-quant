#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -e .env ]; then
    (umask 077; printf 'QUANT_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)" > .env)
fi
docker compose up -d --wait db
PASSWORD=$(sed -n 's/^QUANT_DB_PASSWORD=//p' .env)
export DATABASE_URL="postgresql://quant:$PASSWORD@127.0.0.1:55439/quant"
exec .venv/bin/python -m uvicorn quant.main:app --host 127.0.0.1 --port 8765 --workers 1
