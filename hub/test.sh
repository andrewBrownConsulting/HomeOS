#!/bin/sh
# Starts a throwaway front page with made-up apps and checks it. Needs Docker and curl.
cd "$(dirname "$0")" || exit 1
mkdir -p "$HOME/.cache"; T=$(mktemp -d "$HOME/.cache/homeos-hub.XXXX") bad=0   # Docker on a Mac can only see the home folder
export COMPOSE_PROJECT_NAME=homeos-hub-test PORT=${TEST_PORT:-36100} STATUS_DIR=$T PUBLIC_HOST=
trap 'docker compose down -v -t 1 >/dev/null 2>&1; rm -r "$T"' EXIT
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: got '$2', want '$3'"; bad=1; fi; }
mkdir "$T/keep" "$T/shelf"; touch "$T/keep/last-backup"
echo '{"keep": "notes.example.com", "shelf": "shelf.example.com", "hub": "hub.example.com", "../x": "bad.example.com"}' > "$T/apps.json"
docker compose up -d --build --quiet-pull >/dev/null 2>&1 || { echo "FAIL didn't start"; exit 1; }
U=http://localhost:$PORT; for _ in $(seq 30); do curl -sf $U/api/health >/dev/null && break; sleep 1; done
code() { curl -s -m 10 -o /dev/null -w '%{http_code}' "$@"; }
get() { curl -s -m 10 $U/api/hub | python3 -c "import json,sys;s=json.load(sys.stdin);print($1)"; }
ok "the page opens" "$(code $U/)" 200
ok "every other app is listed, with its address" "$(get '[(a["name"], a["host"]) for a in s["apps"]]')" "[('keep', 'notes.example.com'), ('shelf', 'shelf.example.com')]"
ok "backed up, and not yet" "$(get '[bool(a["backup"]) for a in s["apps"]]')" "[True, False]"
ok "memory and disk make sense" "$(get 'all(0 < s[k]["used"] < s[k]["total"] for k in ("memory", "disk"))')" True
ok "another address is refused" "$(code -H 'Host: evil.example' $U/) $(code -H 'Host: evil.example' $U/api/hub)" "403 403"
ok "nothing else is served, and nothing can be sent" "$(code $U/server.py) $(code --path-as-is $U/../status/apps.json) $(code -X POST $U/api/hub)" "404 404 501"
echo broken > "$T/apps.json"; ok "unreadable notes are an error, not an empty page" "$(code $U/api/hub)" 503
[ $bad = 0 ] && echo "ALL PASSED"; exit $bad
