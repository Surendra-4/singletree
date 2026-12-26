# usage: proxies.sh <image> <network> <key> ; checks both proxy examples against a running deployment
image=$1 net=$2 key=$3
d=$PWD/.remote/proxy; mkdir -p $d
name=singletree.example.com
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=$name -addext subjectAltName=DNS:$name -keyout $d/key.pem -out $d/cert.pem 2>/dev/null; chmod 644 $d/*.pem
echo "-- syntax as shipped"
docker run --rm -v $PWD/deploy/Caddyfile.example:/etc/caddy/Caddyfile:ro caddy:2 sh -c 'caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1 | tail -1; caddy fmt --diff /etc/caddy/Caddyfile >/tmp/f || echo NOT FORMATTED; grep "^[-+]" /tmp/f | head'
docker run --rm -v $PWD/deploy/nginx.example.conf:/etc/nginx/conf.d/default.conf:ro -v $d/cert.pem:/etc/letsencrypt/live/$name/fullchain.pem:ro -v $d/key.pem:/etc/letsencrypt/live/$name/privkey.pem:ro nginx:1 nginx -t 2>&1 | tail -4
sed "s/127.0.0.1:8642/singletree:8642/; s#^$name {#$name {\n\ttls /certs/cert.pem /certs/key.pem#" deploy/Caddyfile.example > $d/Caddyfile
sed "s/127.0.0.1:8642/singletree:8642/" deploy/nginx.example.conf > $d/nginx.conf
python3 -c "print('x'*(2*1024*1024))" > $d/2m; python3 -c "print('x'*(33*1024*1024))" > $d/33m
client() { docker run --rm --network $net -v $d:/d:ro -e SSL_CERT_FILE=/d/cert.pem -e SMOKE_KEY=$key "$@"; }
for p in caddy nginx; do
  echo "== $p"
  if [ $p = caddy ]; then docker run -d --name shipcheck-proxy --network $net --network-alias $name -v $d:/certs:ro -v $d/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2 >/dev/null
  else docker run -d --name shipcheck-proxy --network $net --network-alias $name -v $d/nginx.conf:/etc/nginx/conf.d/default.conf:ro -v $d/cert.pem:/etc/letsencrypt/live/$name/fullchain.pem:ro -v $d/key.pem:/etc/letsencrypt/live/$name/privkey.pem:ro nginx:1 >/dev/null; fi
  sleep 3
  client $image smoke --url https://$name; echo "smoke rc $?"
  client nginx:1 bash -c '
    c="curl -s --cacert /d/cert.pem"; u=https://'$name'; a="Authorization: Bearer $SMOKE_KEY"
    echo "metrics: $($c -o /dev/null -w %{http_code} $u/metrics)  http->: $(curl -s -o /dev/null -w "%{http_code} %{redirect_url}" http://'$name'/x)"
    echo "page:"; $c -D - -o /dev/null -H "Accept-Encoding: gzip" $u/ | grep -iE "^HTTP|strict|encoding|etag|robots"
    echo "app js:"; js=$($c $u/ | grep -oE "/assets/[^\"]+\.js" | head -1); $c -D - -o /dev/null -H "Accept-Encoding: gzip" $u$js | grep -iE "^HTTP|encoding|etag|cache-control|content-type"
    tag=$($c -D - -o /dev/null -H "Accept-Encoding: gzip" $u/theme.js | grep -i ^etag | cut -d" " -f2 | tr -d "\r"); echo "theme.js again with If-None-Match $tag: $($c -o /dev/null -w %{http_code} -H "Accept-Encoding: gzip" -H "If-None-Match: $tag" $u/theme.js)"
    echo "import 2 MB: $($c -o /tmp/o -w %{http_code} -H "$a" -H "Content-Type: application/x-ndjson" --data-binary @/d/2m $u/v1/sessions/import) $(head -c 150 /tmp/o)"
    echo "import 33 MB: $($c -o /tmp/o -w %{http_code} -H "$a" -H "Content-Type: application/x-ndjson" --data-binary @/d/33m $u/v1/sessions/import) $(head -c 150 /tmp/o | head -1)"
    id=$($c -H "$a" -X POST $u/v1/sessions | grep -oE "ses_[A-Za-z0-9]+" | head -1)
    ( sleep 1; $c -o /dev/null -H "$a" -H "Content-Type: application/json" -d "{\"text\":\"!say one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty\"}" $u/v1/sessions/$id/messages ) &
    echo "stream through the proxy, seconds at which frames came:"
    $c -N --max-time 5 -D /tmp/h -H "Accept-Encoding: gzip" -H "$a" $u/v1/sessions/$id/stream | while IFS= read -r l; do case $l in event:*) printf "%s " $(date +%s.%N | cut -c9-13);; esac; done; echo
    grep -iE "^HTTP|content-type|encoding|cache-control" /tmp/h
    $c -o /dev/null -H "$a" -X DELETE $u/v1/sessions/$id
    hostname -i > /dev/null; echo "client address: $(hostname -i)"'
  docker rm -f shipcheck-proxy >/dev/null
done
