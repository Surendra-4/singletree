# One-time check of the deploy files on a runner. Removed again in the next commits.
f=deploy/docker-compose.yml o=deploy/docker-compose.scripted.yml
mkdir -p .remote; W=/srv/staging/workspaces
sudo install -d -o 10001 -g 10001 $W
printf 'POSTGRES_PASSWORD=abc\nCOMPOSE_PROJECT_NAME=staging\nHTTP_PORT=8643\nWORKSPACES_DIR=%s\nIMAGE_PREFIX=check/\nIMAGE_TAG=0.1.0\nALLOWED_HOSTS=singletree.example.com,127.0.0.1\nFORWARDED_ALLOW_IPS=%s\nDOCKER_GID=%s\n' $W "$1" "$(getent group docker | cut -d: -f3)" > .remote/staging.env
dc() { docker compose --env-file .remote/staging.env -f $f -f $o "$@"; }
docker build -q -t check/singletree-sandbox:0.1.0 -f deploy/sandbox.Dockerfile deploy
touch deploy/secret.env
dc build 2>&1 | tail -4; docker images | grep check/
dc up --detach --no-build --wait --wait-timeout 180 2>&1 | tail -5
tenant=$(dc exec -T singletree singletree tenants create check)
key=$(dc exec -T singletree singletree keys create --tenant "$tenant")
SMOKE_KEY=$key uv run singletree smoke --url http://127.0.0.1:8643; echo "smoke rc $?"
SMOKE_KEY=wrong uv run singletree smoke --url http://127.0.0.1:8643; echo "smoke with a wrong key rc $?"
uv run singletree smoke --url http://localhost:8643; echo "smoke by a name not allowed rc $?"
for p in / /robots.txt /nothing /favicon.ico /theme.js /fonts/host-grotesk.woff2 /metrics; do printf "%s " $p; curl -s -o /dev/null -w '%{http_code} %{content_type}\n' http://127.0.0.1:8643$p; done
curl -s -H 'X-Forwarded-For: 203.0.113.9' -o /dev/null http://127.0.0.1:8643/forwarded; dc logs singletree 2>&1 | grep -E '/forwarded|/nothing'
bash .github/ship-check/proxies.sh check/singletree:0.1.0 staging_default "$key"
echo "-- addresses the server saw"; dc logs singletree 2>&1 | grep -oE 'INFO: +[0-9.]+' | sort | uniq -c
echo "-- another version and back"
docker tag check/singletree:0.1.0 check/singletree:0.1.1; docker tag check/singletree-sandbox:0.1.0 check/singletree-sandbox:0.1.1
IMAGE_TAG=0.1.1 dc up -d --no-build --wait 2>&1 | tail -1; docker ps --format '{{.Names}} {{.Image}}'
dc up -d --no-build --wait 2>&1 | tail -1; docker ps --format '{{.Names}} {{.Image}}'
SMOKE_KEY=$key uv run singletree smoke --url http://127.0.0.1:8643; echo "smoke rc $?"
dc logs singletree 2>&1 | grep -v '" 200\|" 20[0-9]' | tail -30
dc down -v 2>&1 | tail -3
