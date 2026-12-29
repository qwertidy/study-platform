#!/bin/bash
# Starts every part of the all-in-one image. Everything that must survive is kept in /data.
set -eu
DB=/data/postgres
mkdir -p /data/private /data/media
chmod 700 /data/private

if [ ! -s "$DB/PG_VERSION" ]; then
  echo "第一次啟動：建立資料庫"
  rm -rf "$DB"  # left over from a first start that was interrupted
  python -c "import secrets; print(secrets.token_hex(24))" > /data/private/db_password
  initdb -D "$DB.new" -U study --pwfile=/data/private/db_password -A scram-sha-256 -E UTF8 --locale=C.UTF-8 > /dev/null
  mv "$DB.new" "$DB"
fi
PGPASSWORD=$(cat /data/private/db_password)
export PGPASSWORD DATABASE_URL="postgresql://study:$PGPASSWORD@127.0.0.1:5432/study"

# The image on GitHub holds the language model in parts. Join them once for each new container.
for parts in /model-parts/*/; do
  [ -d "$parts" ] || continue
  model=/models/blobs/$(basename "$parts")
  [ -f "$model" ] && continue
  echo "第一次啟動：準備語言模型"
  cat "$parts"* > "$model.tmp"
  mv "$model.tmp" "$model"
done

stopping=
keep() {  # start again when it ends, so that one part cannot stop the website
  while true; do "$@" || true; echo "重新啟動：$1"; sleep 3; done
}
stop() {
  [ -n "$stopping" ] && return
  stopping=1
  kill $(jobs -p) 2> /dev/null || true
  pg_ctl -D "$DB" -m fast -w stop > /dev/null || true
}
trap 'stop; exit 0' TERM INT

rm -f "$DB/postmaster.pid"  # the computer was switched off while running; no other process can use this folder
pg_ctl -D "$DB" -w -o "-c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp" -l /data/private/postgres.log start > /dev/null
psql -h 127.0.0.1 -U study -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='study'" | grep -q 1 || createdb -h 127.0.0.1 -U study study
python manage.py migrate -v 0

OLLAMA_DEBUG=0 keep ollama serve > /tmp/ollama.log 2>&1 &
keep uvicorn ai_service.main:app --host 127.0.0.1 --port 8002 --log-level warning > /tmp/ocr.log 2>&1 &
# Load the language model now, so that the first student does not wait for it.
python - <<'PY' &
import json, os, time, urllib.request as u
for _ in range(60):
    try:
        u.urlopen(u.Request("http://127.0.0.1:11434/api/generate", json.dumps({"model": os.environ["OLLAMA_MODEL"], "stream": False}).encode()), timeout=300).close()
        print("本地 AI 已就緒", flush=True)
        break
    except OSError:
        time.sleep(2)
PY
# Open the website when pictures can be read too. After a minute it opens anyway: notices can be typed in.
echo "正在準備圖片辨識"
for _ in $(seq 60); do
  python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8002/health', timeout=2)" 2> /dev/null && break
  sleep 1
done
echo "網站已啟動：http://127.0.0.1:8001/"
python manage.py runserver 0.0.0.0:8001 --noreload --insecure &
wait $! || true
stop
exit 1
