#!/usr/bin/env bash
# Outage test, fully local: fake "home" server, failover Worker, cloud Worker (stub). Run from cloud/.
# CLOUD_ORIGIN is a dead port on purpose: cloud replies can only arrive through the CLOUD service binding.
set -u; cd "$(dirname "$0")/.."
B=${PORT_BASE:-9920}; HOME_P=$((B+1)); CLOUD_P=$((B+2)); FO_P=$((B+3)); FO_I=$((B+11)); CLOUD_I=$((B+12)); fail=0
# A leftover server on these ports would mean testing old code.
for p in $HOME_P $CLOUD_P $FO_P $FO_I $CLOUD_I; do
  if lsof -nP -iTCP:$p -sTCP:LISTEN >/dev/null; then echo "FAIL port $p is in use; stop that process or set PORT_BASE"; exit 1; fi
done
killtree(){ local c; for c in $(pgrep -P "$1"); do killtree "$c"; done; kill "$1" 2>/dev/null; }
node -e 'const s=require("http").createServer((q,r)=>{r.writeHead(q.url=="/missing"?404:200,{"content-type":"text/html"});r.end("HOME-LANDING")}).listen('$HOME_P');
process.on("SIGUSR1",()=>s.close())' & HP=$!
npx wrangler dev --local --persist-to .wrangler/test-state2 --port $CLOUD_P --inspector-port $CLOUD_I >/tmp/c.log 2>&1 & CP=$!
(cd failover && npx wrangler dev --local --port $FO_P --inspector-port $FO_I --var HOME_ORIGIN:http://localhost:$HOME_P --var CLOUD_ORIGIN:http://localhost:9 --var TIMEOUT_MS:1500 >/tmp/f.log 2>&1) & FP=$!
trap 'killtree $HP; killtree $CP; killtree $FP' EXIT
npx wrangler d1 migrations apply homeos --local --persist-to .wrangler/test-state2 >/dev/null 2>&1
for i in $(seq 30); do curl -s localhost:$FO_P/ >/dev/null && curl -s localhost:$CLOUD_P/api/health >/dev/null && break; sleep 1; done
hdr(){ curl -s -D - -o /tmp/body "$1" | tr -d '\r' | grep -i '^x-homeos-origin' | awk '{print $2}'; }
chk(){ if [ "$2" = "$3" ]; then echo "PASS $1 ($2)"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
chk "home up -> home" "$(hdr localhost:$FO_P/)" home
chk "home 404 -> cloud" "$(hdr localhost:$FO_P/missing)" cloud
chk "/api -> cloud" "$(hdr localhost:$FO_P/api/health)" cloud
chk "binding returns real cloud reply" "$(curl -s localhost:$FO_P/api/health)" '{"ok":true}'
chk "force=cloud" "$(hdr "localhost:$FO_P/?force=cloud")" cloud
kill $HP; sleep 1   # real outage: home refuses connections
chk "home DOWN -> cloud" "$(hdr localhost:$FO_P/)" cloud
exit $fail
