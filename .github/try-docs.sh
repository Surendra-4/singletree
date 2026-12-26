# Temporary: the commands of docs/OPERATIONS.md, run once on a runner.
set -uo pipefail
say() { echo; echo "=================== $*"; }
api() { curl -sS -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' "$@"; }

say "first start"
cp deploy/.env.example deploy/.env
gid=$(getent group docker | cut -d: -f3)
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=firstpassword/; s/^DOCKER_GID=.*/DOCKER_GID=$gid/; s/^#IMAGE_TAG=.*/IMAGE_TAG=v1/" deploy/.env
sudo install -d -o 10001 -g 10001 /var/lib/singletree/data/workspaces
docker build -q -t singletree-sandbox:v1 -f deploy/sandbox.Dockerfile deploy
export COMPOSE_FILE=deploy/docker-compose.yml:deploy/docker-compose.scripted.yml
docker compose up -d --build --wait 2>&1 | tail -15
docker compose ps
docker image ls | grep singletree
docker compose exec singletree singletree tenants create acme < /dev/null | cat -A || true
TENANT=$(docker compose exec -T singletree singletree tenants create me)
echo "tenant: $TENANT"
KEY=$(docker compose exec -T singletree singletree keys create --tenant "$TENANT" --label laptop)
docker compose exec -T singletree singletree keys create --tenant "$TENANT" --label "second one" 2>&1 | sed 's/st_.*/st_REDACTED/'
docker compose exec -T singletree singletree keys list --tenant "$TENANT"

say "health"
for p in healthz readyz; do curl -sS -i "http://127.0.0.1:8642/$p"; echo; curl -sS -I "http://127.0.0.1:8642/$p" | head -3; done
SMOKE_KEY=$KEY uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $?"
SMOKE_KEY=$KEY docker compose exec -T -e SMOKE_KEY singletree singletree smoke --url http://127.0.0.1:8642; echo "exit $? (smoke from inside the container)"
uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $? (no key)"

say "a session with a file"
S=$(api -X POST http://127.0.0.1:8642/v1/sessions -d '{"title":"kept"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
api -X POST "http://127.0.0.1:8642/v1/sessions/$S/messages" -d '{"text":"!tool write_file {\"path\": \"hello.txt\", \"content\": \"hello\"}"}'; echo
sleep 8
api "http://127.0.0.1:8642/v1/sessions/$S/files/content?path=hello.txt"; echo
docker ps --format '{{.Names}} {{.Status}}'

say "logs"
docker compose logs singletree | tail -12

say "a file of one's own with more options"
cat > deploy/local.yml <<'YML'
services:
  singletree:
    environment:
      SINGLETREE_LOG_FORMAT: json
YML
export COMPOSE_FILE=$COMPOSE_FILE:deploy/local.yml
docker compose up -d --no-build --wait 2>&1 | tail -4
docker compose logs singletree | tail -4

say "backup"
sudo install -d -o 10001 -g 10001 -m 700 /srv/backups
docker compose run --rm --no-deps -v /srv/backups:/backups singletree backup /backups/one; echo "exit $?"
sudo ls -la /srv/backups /srv/backups/one /srv/backups/one/files
sudo cat /srv/backups/one/backup.json
docker compose run --rm --no-deps -v /srv/backups:/backups singletree backup /backups/one; echo "exit $? (not empty)"

say "a rehearsal on the same host, without serving"
sed "s/^#COMPOSE_PROJECT_NAME=.*/COMPOSE_PROJECT_NAME=rehearsal/; s/^#HTTP_PORT=.*/HTTP_PORT=8700/; s#^\#WORKSPACES_DIR=.*#WORKSPACES_DIR=/var/lib/singletree-rehearsal/workspaces#" deploy/.env > deploy/rehearsal.env
grep -v '^#' deploy/rehearsal.env | grep .
sudo install -d -o 10001 -g 10001 /var/lib/singletree-rehearsal/workspaces
docker compose --env-file deploy/rehearsal.env up -d --wait postgres 2>&1 | tail -3
docker compose --env-file deploy/rehearsal.env run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/one; echo "exit $?"
docker compose --env-file deploy/rehearsal.env run --rm --no-deps singletree export "$S" | head -c 600; echo
docker compose --env-file deploy/rehearsal.env run --rm --no-deps singletree keys list --tenant "$TENANT"
docker ps --format '{{.Names}} {{.Status}}'
sudo find /var/lib/singletree-rehearsal/workspaces -maxdepth 2
docker compose --env-file deploy/rehearsal.env down -v 2>&1 | tail -4
sudo rm -r /var/lib/singletree-rehearsal

say "restore over data"
docker compose exec -T singletree singletree keys create --tenant "$TENANT" --label "after the backup" > /dev/null
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/one; echo "exit $? (no --replace)"
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/one --replace; echo "exit $? (server running)"
docker compose stop singletree 2>&1 | tail -2
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/one --replace; echo "exit $?"
docker compose up -d --no-build --wait 2>&1 | tail -3
docker compose exec -T singletree singletree keys list --tenant "$TENANT"
api "http://127.0.0.1:8642/v1/sessions/$S/files/content?path=hello.txt"; echo
SMOKE_KEY=$KEY uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $?"

say "a second instance"
sed "s/^#COMPOSE_PROJECT_NAME=.*/COMPOSE_PROJECT_NAME=staging/; s/^#HTTP_PORT=.*/HTTP_PORT=8643/; s#^\#WORKSPACES_DIR=.*#WORKSPACES_DIR=/var/lib/singletree-staging/workspaces#" deploy/.env > deploy/staging.env
sudo install -d -o 10001 -g 10001 /var/lib/singletree-staging/workspaces
docker compose --env-file deploy/staging.env up -d --no-build --wait 2>&1 | tail -4
t=$(docker compose --env-file deploy/staging.env exec -T singletree singletree tenants create staging)
k=$(docker compose --env-file deploy/staging.env exec -T singletree singletree keys create --tenant "$t")
SMOKE_KEY=$k uv run singletree smoke --url http://127.0.0.1:8643; echo "exit $?"
SMOKE_KEY=$KEY uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $? (the first one)"
docker compose --env-file deploy/staging.env down -v 2>&1 | tail -2

say "stopping during a command"
api -X POST "http://127.0.0.1:8642/v1/sessions/$S/messages" -d '{"text":"!tool run {\"command\": \"sleep 60; echo done\"}"}'; echo
sleep 6
time docker compose stop singletree 2>&1 | tail -1
docker inspect --format '{{.State.ExitCode}}' "$(docker compose ps -aq singletree)"
docker compose logs singletree | tail -5
docker compose start singletree 2>&1 | tail -1
for _ in $(seq 1 60); do
  api "http://127.0.0.1:8642/v1/sessions/$S/events?after=0&limit=1000" | grep -o '"type":"run.completed"' | wc -l | grep -q 2 && break; sleep 1
done
echo "resumed after about $_ s"
api "http://127.0.0.1:8642/v1/sessions/$S/events?after=0&limit=1000" | python3 -c '
import json, sys
for e in json.load(sys.stdin)["events"][-8:]:
    d = e["data"]
    print(e["ts"], d["type"], d.get("ok"), d.get("status"), (d.get("error") or {}).get("message"))'

say "the database password"
docker compose exec -T postgres psql -U singletree -c "ALTER USER singletree PASSWORD 'secondpassword'"
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=secondpassword/" deploy/.env
docker compose up -d --no-build --wait 2>&1 | tail -4
SMOKE_KEY=$KEY uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $?"

say "going back: the image tag"
docker tag singletree:v1 singletree:v0; docker tag singletree-sandbox:v1 singletree-sandbox:v0
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=v0/" deploy/.env
docker compose up -d --no-build --wait 2>&1 | tail -4
docker compose ps --format '{{.Image}} {{.Status}}'
SMOKE_KEY=$KEY uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $?"

say "going back: a schema this build does not know"
docker compose exec -T postgres psql -U singletree -c "INSERT INTO schema_migrations (version, name) VALUES (999, 'future')"
docker compose restart singletree 2>&1 | tail -1; sleep 8
docker compose ps -a --format '{{.Service}} {{.Status}}'
docker compose logs singletree --no-log-prefix | tail -2
docker compose stop singletree 2>&1 | tail -1
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/one --replace; echo "exit $? (newer schema)"
docker compose exec -T postgres psql -U singletree -d postgres -c 'ALTER DATABASE singletree RENAME TO singletree_newer' -c 'CREATE DATABASE singletree'
docker compose run --rm --no-deps -v /srv/backups:/backups singletree restore /backups/one --replace; echo "exit $?"
docker compose up -d --no-build --wait 2>&1 | tail -3
api "http://127.0.0.1:8642/v1/sessions/$S/files/content?path=hello.txt"; echo
SMOKE_KEY=$KEY uv run singletree smoke --url http://127.0.0.1:8642; echo "exit $?"
docker compose exec -T postgres psql -U singletree -d postgres -c 'DROP DATABASE singletree_newer'

say "allowed hosts, forwarded addresses, metrics"
sed -i "s/^#ALLOWED_HOSTS=\$/ALLOWED_HOSTS=singletree.example.com,127.0.0.1,singletree/; s/^#FORWARDED_ALLOW_IPS=.*/FORWARDED_ALLOW_IPS=*/" deploy/.env
grep -E '^(ALLOWED|FORWARDED)' deploy/.env
docker compose up -d --no-build --wait 2>&1 | tail -2
curl -sS -H 'Host: other.example' http://127.0.0.1:8642/; echo
curl -sS -H 'Host: other.example' http://127.0.0.1:8642/healthz; echo
curl -sS http://127.0.0.1:8642/metrics | grep -c '^singletree_'
curl -sS http://127.0.0.1:8642/metrics | grep '^singletree_ready'

say "revoke"
ID=$(docker compose exec -T singletree singletree keys list --tenant "$TENANT" | grep laptop | cut -f1)
docker compose exec -T singletree singletree keys revoke "$ID"
api -i http://127.0.0.1:8642/v1/sessions | tail -1; echo
docker compose exec -T singletree singletree keys revoke "$ID"; echo "exit $?"
