# Temporary: an upgrade, the tenant commands, the quota, retention and a rollback, as in docs/OPERATIONS.md.
set -uo pipefail
say() { echo; echo "=================== $*"; }
U=http://127.0.0.1:8642
api() { local k=$1; shift; curl -sS -H "Authorization: Bearer $k" -H 'Content-Type: application/json' "$@"; }
st() { docker compose exec -T singletree singletree "$@"; }
id_of() { python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'; }
sql() { docker compose exec -T postgres psql -U singletree -c "$1"; }
session() { api "$1" -X POST $U/v1/sessions -d "{\"title\":\"$2\"}" | id_of; }
write() { api "$1" -X POST "$U/v1/sessions/$2/messages" -d '{"text":"!tool write_file {\"path\": \"hello.txt\", \"content\": \"hello\"}"}'; echo; }
W=/var/lib/singletree/data/workspaces

cp deploy/.env.example deploy/.env
gid=$(getent group docker | cut -d: -f3)
sed -i "s/^DOCKER_GID=.*/DOCKER_GID=$gid/; s/^#IMAGE_TAG=.*/IMAGE_TAG=old/" deploy/.env
sudo install -d -o 10001 -g 10001 $W
sudo install -d -o 10001 -g 10001 -m 700 /srv/backups
export COMPOSE_FILE=deploy/docker-compose.yml:deploy/docker-compose.scripted.yml

say "the version before: main at 006c83f"
git worktree add -q /tmp/old 006c83f
docker build -q -t singletree:old -f /tmp/old/deploy/Dockerfile /tmp/old
docker build -q -t singletree-sandbox:old -f deploy/sandbox.Dockerfile deploy
docker compose up -d --no-build --wait 2>&1 | tail -1
ANN=$(st tenants create ann); A=$(st keys create --tenant "$ANN" --label "Ann, laptop" 2>/dev/null)
BOB=$(st tenants create bob); B=$(st keys create --tenant "$BOB" --label bob 2>/dev/null)
S=$(session "$A" "from the old version"); write "$A" "$S"; sleep 4
docker compose run --rm --no-deps -v /srv/backups:/backups singletree backup /backups/before; echo "exit $?"

say "upgrade"
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=new/" deploy/.env
docker build -q -t singletree-sandbox:new -f deploy/sandbox.Dockerfile deploy
docker compose build -q singletree
docker compose stop -t 60 singletree 2>&1 | tail -1
docker compose up -d --no-build --wait 2>&1 | tail -1
SMOKE_KEY=$B uv run singletree smoke --url $U; echo "exit $?"

say "tenants, keys, usage"
st tenants list
st keys list --tenant "$ANN"
api "$A" -o /dev/null -w "%{http_code}\n" $U/v1/sessions
st keys list --tenant "$ANN"
T=$(session "$A" "from the new version"); write "$A" "$T"; sleep 4
st usage
st usage --tenant "$ANN" --since "$(date -u +%F)" --until "$(date -u +%F)"
st usage --since yesterday; echo "exit $?"

say "rotate"
ID=$(st keys list --tenant "$ANN" | cut -f1)
A2=$(st keys rotate "$ID")
api "$A" -o /dev/null -w "%{http_code} the old key\n" $U/v1/sessions
api "$A2" -o /dev/null -w "%{http_code} the new key\n" $U/v1/sessions
st keys list --tenant "$ANN"

say "backup with the new version"
docker compose run --rm --no-deps -v /srv/backups:/backups singletree backup /backups/after; echo "exit $?"

say "delete a tenant, with a run going on"
X=$(session "$B" "bob's"); write "$B" "$X"
api "$A2" -X POST "$U/v1/sessions/$T/messages" -d '{"text":"!tool run {\"command\": \"sleep 40\"}"}'; echo; sleep 3
sudo ls $W $W/.snapshots; docker ps -a --format '{{.Names}} {{.Status}}' | grep ^st-
echo n | st tenants delete "$ANN"; echo "exit $?"
time st tenants delete "$ANN" --yes; echo "exit $?"
sudo ls $W $W/.snapshots; docker ps -a --format '{{.Names}} {{.Status}}' | grep ^st-
st tenants list; st usage
api "$A2" -o /dev/null -w "%{http_code} ann\n" $U/v1/sessions
api "$B" -o /dev/null -w "%{http_code} bob's file\n" "$U/v1/sessions/$X/files/content?path=hello.txt"
sql "SELECT (SELECT count(*) FROM sessions WHERE tenant_id = '$ANN') AS sessions, (SELECT count(*) FROM events WHERE session_id IN ('$S', '$T')) AS events, (SELECT count(*) FROM tenant_usage WHERE tenant_id = '$ANN') AS usage"
st tenants delete "$ANN" --yes; echo "exit $?"
docker compose logs singletree | grep -v singletree.access | tail -5 | cut -c1-300

say "quota"
cat > deploy/local.yml <<'YML'
services:
  singletree:
    environment:
      SINGLETREE_LIMITS__MAX_DAILY_RUNS_PER_TENANT: 3
YML
export COMPOSE_FILE=$COMPOSE_FILE:deploy/local.yml
docker compose up -d --no-build --wait 2>&1 | tail -1
st usage
for n in 1 2 3; do api "$B" -i -X POST "$U/v1/sessions/$X/messages" -d '{"text":"!say hi"}' | grep -iE '^HTTP|^retry-after|^\{'; echo; sleep 3; done
curl -sS $U/metrics | grep quota_refusals_total

say "retention"
sed -i "s/SINGLETREE_LIMITS__MAX_DAILY_RUNS_PER_TENANT: 3/SINGLETREE_RETENTION_DAYS: 90/" deploy/local.yml
Y=$(session "$B" "forgotten")
sql "UPDATE sessions SET updated_at = now() - interval '91 days' WHERE id = '$X'"
docker compose up -d --no-build --wait 2>&1 | tail -1; sleep 3
docker compose logs singletree | grep idle
api "$B" $U/v1/sessions | python3 -c 'import json,sys; print([s["title"] for s in json.load(sys.stdin)["sessions"]])'
sudo ls $W; st usage
export COMPOSE_FILE=deploy/docker-compose.yml:deploy/docker-compose.scripted.yml

say "a restore brings the deleted tenant back"
docker compose stop -t 60 singletree 2>&1 | tail -1
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/after --replace; echo "exit $?"
docker compose up -d --no-build --wait 2>&1 | tail -1
st tenants list
api "$A" -o /dev/null -w "%{http_code} the key from before the rotation\n" $U/v1/sessions
api "$A2" -o /dev/null -w "%{http_code} the key after it\n" $U/v1/sessions

say "rollback to the version before"
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=old/" deploy/.env
docker compose stop -t 60 singletree 2>&1 | tail -1
docker compose up -d --no-build 2>&1 | tail -1; sleep 8
docker compose logs --no-log-prefix --tail 1 singletree
docker compose stop singletree 2>&1 | tail -1
docker compose exec -T postgres psql -U singletree -d postgres -c 'ALTER DATABASE singletree RENAME TO singletree_newer' -c 'CREATE DATABASE singletree'
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/before --replace; echo "exit $?"
docker compose up -d --no-build --wait 2>&1 | tail -1
SMOKE_KEY=$A uv run singletree smoke --url $U; echo "exit $?"
api "$A" "$U/v1/sessions/$S/files/content?path=hello.txt"; echo

say "VACUUM on a SQLite file with deleted text"
cat > /tmp/vacuum.py <<'PY'
import sqlite3
from pathlib import Path
file = Path("/tmp/v.db")
db = sqlite3.connect(file, isolation_level=None)
db.execute("PRAGMA journal_mode = WAL"); db.execute("PRAGMA secure_delete = OFF")
db.execute("CREATE TABLE t (x TEXT)")
db.executemany("INSERT INTO t VALUES (?)", [("deleted-text " * 50,)] * 2000)
db.execute("DELETE FROM t"); db.close()
print("before VACUUM:", b"deleted-text" in file.read_bytes())
PY
python3 /tmp/vacuum.py
python3 -c "import sqlite3; sqlite3.connect('/tmp/v.db').execute('VACUUM')"
python3 -c "from pathlib import Path; print('after VACUUM:', b'deleted-text' in Path('/tmp/v.db').read_bytes(), [f.name for f in Path('/tmp').glob('v.db*')])"
