#!/bin/sh
# Restore one backup into the running Compose stack (spec 020, FR-OPS-08). REPLACES the app's
# database, stored documents, search index and graph. Usage: scripts/restore.sh STAMP
set -eu
cd "$(dirname "$0")/.."
stamp=${1:-}
# Resolved by Compose, so the values of .env apply here too.
setting() { docker compose config --format json | python3 -c "import json, sys; c = json.load(sys.stdin); print($1)"; }
dir=$(setting 'next(v["source"] for v in c["services"]["backup"]["volumes"] if v["target"] == "/backups")')
volume=$(setting 'c["volumes"]["minio-data"]["name"]')
prefix=$(setting 'c["x-app-env"]["QDRANT_COLLECTION"]')
if [ -z "$stamp" ] || [ ! -f "$dir/$stamp/SHA256SUMS" ]; then
  echo "usage: make restore STAMP=<name>; backups in $dir:" >&2
  ls "$dir" >&2 || true
  exit 2
fi
echo "This replaces the database, documents, search index and graph with the backup $stamp."
echo "Everything added since then is lost. Stop the API and the worker first."
printf 'Type the backup name to go on: '
read -r typed
[ "$typed" = "$stamp" ] || { echo "Nothing was changed."; exit 1; }

code=0
curl -s -m 3 -o /dev/null "http://127.0.0.1:${API_PORT:-8000}/health" || code=$?
if [ "$code" != 7 ]; then # 7: connection refused, so nothing listens there
  echo "The API is running. Stop it first." >&2
  exit 1
fi
if [ "$(docker compose exec -T redis redis-cli EXISTS arq:queue:health-check | tr -d '\r')" != 0 ]; then
  echo "The worker is running. Stop it first. If it was killed, its mark stays for up to an hour;" >&2
  echo "make sure that no worker runs, then remove the mark:" >&2
  echo "  docker compose exec redis redis-cli DEL arq:queue:health-check" >&2
  exit 1
fi
graph() {
  docker compose exec -T neo4j sh -c \
    'cypher-shell -u "${NEO4J_AUTH%%/*}" -p "${NEO4J_AUTH#*/}" "$1"' sh "$1"
}
qdrant="http://$(docker compose port qdrant 6333)"
# Both are emptied at the end, so they must answer before anything is replaced.
graph 'RETURN 1' >/dev/null
curl -sf -m 5 -o /dev/null "$qdrant/collections"

docker compose stop minio backup # no backup of a half restored state
# Both services come back even when the restore fails.
finish() {
  code=$?
  docker compose up -d --wait minio
  docker compose up -d backup
  [ "$code" = 0 ] || echo "The restore did NOT finish. Run it again before you start the API." >&2
}
trap finish EXIT
docker compose run --rm --no-deps -v "$volume:/restore" -e RESTORE_OBJECTS_DIR=/restore \
  backup restore "$stamp"

# Left-over vectors and graph nodes would point at documents that no longer exist.
graph 'MATCH (n) CALL { WITH n DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS'
QDRANT="$qdrant" PREFIX="$prefix" python3 - <<'PY'
import json, os, urllib.request
base = os.environ["QDRANT"]
prefix = os.environ["PREFIX"]
with urllib.request.urlopen(f"{base}/collections") as r:
    names = [c["name"] for c in json.load(r)["result"]["collections"]]
for name in names:
    if name == prefix or name.startswith(f"{prefix}_"):
        urllib.request.urlopen(urllib.request.Request(f"{base}/collections/{name}", method="DELETE"))
PY
echo "Restored. Start the API and the worker; the worker rebuilds the search index and the graph."
