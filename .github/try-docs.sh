# Temporary: what docs/OPERATIONS.md says about a stop, a rollback and options, tried once on a runner.
set -uo pipefail
say() { echo; echo "=================== $*"; }
api() { curl -sS -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' "$@"; }
ends() { api "http://127.0.0.1:8642/v1/sessions/$S/events?after=0&limit=1000" | python3 -c '
import json, sys
for e in json.load(sys.stdin)["events"][-5:]:
    d = e["data"]
    print(e["ts"], d["type"], d.get("ok"), d.get("status"), (d.get("error") or {}).get("message"))'; }

cp deploy/.env.example deploy/.env
gid=$(getent group docker | cut -d: -f3)
sed -i "s/^DOCKER_GID=.*/DOCKER_GID=$gid/; s/^#IMAGE_TAG=.*/IMAGE_TAG=v1/" deploy/.env
sudo install -d -o 10001 -g 10001 /var/lib/singletree/data/workspaces
docker build -q -t singletree-sandbox:v1 -f deploy/sandbox.Dockerfile deploy
cat > deploy/local.yml <<'YML'
services:
  singletree:
    environment:
      SINGLETREE_LOG_FORMAT: json
    logging:
      options: { max-size: 50m, max-file: "5" }
YML
export COMPOSE_FILE=deploy/docker-compose.yml:deploy/docker-compose.scripted.yml:deploy/local.yml
docker compose up -d --build --wait 2>&1 | tail -2
docker inspect --format '{{json .HostConfig.LogConfig}}' singletree-singletree-1
TENANT=$(docker compose exec -T singletree singletree tenants create me)
KEY=$(docker compose exec -T singletree singletree keys create --tenant "$TENANT" --label laptop)
S=$(api -X POST http://127.0.0.1:8642/v1/sessions -d '{"title":"kept"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')

say "stop -t 60, a command that ends within the grace"
api -X POST "http://127.0.0.1:8642/v1/sessions/$S/messages" -d '{"text":"!tool run {\"command\": \"sleep 12; echo done\"}"}'; echo
sleep 4; time docker compose stop -t 60 singletree 2>&1 | tail -1
docker inspect --format '{{.State.ExitCode}}' singletree-singletree-1
docker compose up -d --no-build --wait 2>&1 | tail -1; sleep 3; ends

say "stop -t 60, a command that does not"
api -X POST "http://127.0.0.1:8642/v1/sessions/$S/messages" -d '{"text":"!tool run {\"command\": \"sleep 100; echo done\"}"}'; echo
sleep 4; time docker compose stop -t 60 singletree 2>&1 | tail -1
docker inspect --format '{{.State.ExitCode}}' singletree-singletree-1
docker compose up -d --no-build --wait 2>&1 | tail -1; sleep 4; ends

say "a log and a session with something this build does not know"
sql() { docker compose exec -T postgres psql -U singletree -c "$1"; }
O=$(api -X POST http://127.0.0.1:8642/v1/sessions -d '{"title":"other"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
sql "UPDATE events SET data = data || '{\"newer\": 1}' WHERE session_id = '$S' AND seq = 2"
for p in "sessions" "sessions/$S" "sessions/$S/events" "sessions/$O/events"; do api -o /dev/null -w "%{http_code} $p\n" "http://127.0.0.1:8642/v1/$p"; done
sql "UPDATE sessions SET config = jsonb_set(config, '{features,newer}', 'true') WHERE id = '$S'"
for p in "sessions" "sessions/$S" "sessions/$O"; do api -o /dev/null -w "%{http_code} $p\n" "http://127.0.0.1:8642/v1/$p"; done
docker compose logs --no-log-prefix singletree | grep '"error"' | cut -c1-300 | tail -3

say "an option this build does not know"
docker compose run --rm --no-deps -e SINGLETREE_NEWER_OPTION=1 singletree; echo "exit $?"

say "a fallback in a file of one's own"
cat > deploy/fallback.yml <<'YML'
services:
  singletree:
    environment:
      SINGLETREE_ENDPOINTS: '[{"name": "default", "base_url": "http://llama:8080/v1", "model": "default",
        "backend": "llamacpp", "retry_window_s": 180, "fallback": "spare"},
        {"name": "spare", "base_url": "http://10.0.0.5:8080/v1", "model": "default"}]'
YML
sql "UPDATE sessions SET config = config #- '{features,newer}' WHERE id = '$S'"
COMPOSE_FILE=$COMPOSE_FILE:deploy/fallback.yml docker compose up -d --no-build 2>&1 | tail -1; sleep 6
curl -sS -i http://127.0.0.1:8642/readyz | sed -n '1p;$p'; echo
curl -sS -o /dev/null -w "%{http_code} healthz\n" http://127.0.0.1:8642/healthz
SMOKE_KEY=$KEY docker compose exec -T -e SMOKE_KEY singletree singletree smoke --url http://127.0.0.1:8642; echo "exit $?"
docker compose logs --no-log-prefix singletree | grep '"warning"' | cut -c1-260 | head -4
