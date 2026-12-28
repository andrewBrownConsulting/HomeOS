#!/usr/bin/env bash
# Tests real-model wiring against a local MOCK Anthropic server (no network, no real key).
# Run from cloud/: bash test/real-mode.test.sh
set -u
cd "$(dirname "$0")/.."
MOCK=9911; DEV=8798; fail=0
node -e '
require("http").createServer((q,r)=>{let b="";q.on("data",d=>b+=d);q.on("end",()=>{
 const ok=q.headers["x-api-key"]==="fake-key"&&q.url==="/v1/messages";
 r.writeHead(ok?200:401,{"content-type":"application/json"});
 r.end(JSON.stringify({content:[{text:"MOCK-REPLY to "+JSON.parse(b||"{}").messages.slice(-1)[0].content}]}))})}).listen('$MOCK')' &
MP=$!
rm -rf .wrangler/test-state
npx wrangler d1 migrations apply homeos --local --persist-to .wrangler/test-state >/dev/null 2>&1
npx wrangler dev --local --persist-to .wrangler/test-state --port $DEV \
  --var MODEL_MODE:anthropic --var ANTHROPIC_API_KEY:fake-key --var ANTHROPIC_BASE_URL:http://localhost:$MOCK --var MAX_REAL_CALLS_PER_DAY:2 >/tmp/wdev.log 2>&1 &
WP=$!
trap 'kill $MP $WP 2>/dev/null; pkill -P $WP 2>/dev/null' EXIT
for i in $(seq 30); do curl -s localhost:$DEV/api/health >/dev/null && break; sleep 1; done
ask(){ curl -s -w ' [%{http_code}]' -XPOST localhost:$DEV/api/ask -d "{\"prompt\":\"$1\"}"; }
check(){ if echo "$2" | grep -q "$3"; then echo "PASS $1"; else echo "FAIL $1: $2"; fail=1; fi; }
check "real path via mock" "$(ask hello)" 'MOCK-REPLY to hello.*\[200\]'
check "second call" "$(ask two)" 'MOCK-REPLY to two'
check "daily cap blocks 3rd" "$(ask three)" 'daily cap reached.*\[429\]'
exit $fail
