#!/bin/sh
# Checks a throwaway copy, with made-up people, on its own and as part of a shared site. Needs Docker. The page is checked too if node
# and Playwright are there (PLAYWRIGHT=its folder); without them it says so. SHOTS=folder keeps screenshots.
cd "$(dirname "$0")" || exit 1
docker build -q -t homeos-agenda . >/dev/null || { echo "FAIL the image didn't build"; exit 1; }
T=$(mktemp -d); N=homeos-agenda-test-$$; PORT=${TEST_PORT:-37500}
trap 'docker rm -f $N $N-a $N-b >/dev/null 2>&1; rm -r "$T"' EXIT
part() { name=$1; shift; { "$@" && echo "PASS $name" || echo "FAIL $name"; } > "$T/$name" 2>&1; }
server() { docker run --rm -i --name "$N-$1" --memory 200m -e BASE_PATH="$2" -e APP=/app homeos-agenda sh -c 'cat > /test.py && python -W ignore /test.py' < test.py; }
page() {
  docker run -d --rm --name $N -p "127.0.0.1:$PORT:3700" -e BASE_PATH=/agenda homeos-agenda >/dev/null || return 1
  for _ in $(seq 60); do curl -sf "http://localhost:$PORT/agenda/api/health" >/dev/null && break; sleep 0.5; done
  node test-page.js "http://localhost:$PORT/agenda/" "$SHOTS"
}
part server server a "" & part site server b /agenda &
if node -e 'require(process.env.PLAYWRIGHT || "playwright")' 2>/dev/null; then part page page & else echo "The page was NOT checked: node or Playwright is missing"; fi
wait; cat "$T"/*; ! grep -q "^FAIL" "$T"/*
