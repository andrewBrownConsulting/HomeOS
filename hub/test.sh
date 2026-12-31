#!/bin/sh
# Starts a throwaway front page with made-up apps and checks it. Needs Docker and curl.
cd "$(dirname "$0")" || exit 1
mkdir -p "$HOME/.cache"; T=$(mktemp -d "$HOME/.cache/homeos-hub.XXXX") bad=0   # Docker on a Mac can only see the home folder
export COMPOSE_PROJECT_NAME=homeos-hub-test PORT=${TEST_PORT:-36100} STATUS_DIR=$T PUBLIC_HOST=
trap 'docker compose down -v -t 1 >/dev/null 2>&1; rm -r "$T"' EXIT
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: got '$2', want '$3'"; bad=1; fi; }
mkdir "$T/keep" "$T/shelf"; touch "$T/keep/last-backup"
export PUBLIC_HOST=home.example.com
echo '{"keep": "home.example.com/notes", "chess": "home.example.com/chess", "agenda": "home.example.com/agenda", "photos": "pics.example.com", "shelf": "home.example.com/shelf", "hub": "home.example.com", "../x": "home.example.com/x"}' > "$T/apps.json"
docker compose up -d --build --quiet-pull >/dev/null 2>&1 || { echo "FAIL didn't start"; exit 1; }
U=http://localhost:$PORT; for _ in $(seq 30); do curl -sf $U/api/health >/dev/null && break; sleep 1; done
H='Host: home.example.com'
code() { curl -s -m 10 -H "$H" -o /dev/null -w '%{http_code}' "$@"; }
get() { curl -s -m 10 -H "$H" $U/api/hub | python3 -c "import json,sys;s=json.load(sys.stdin);print($1)"; }
ok "the page opens" "$(code $U/)" 200
ok "every other app is listed, with its address" "$(get '[(a["name"], a["at"]) for a in s["apps"]]')" "[('photos', 'https://pics.example.com/'), ('shelf', '/shelf/'), ('keep', '/notes/'), ('agenda', '/agenda/'), ('chess', '/chess/')]"
ok "the tabs are this site's own apps" "$(curl -s -H "$H" $U/tabs.js | grep -o 'TABS = .*]], FINDS' | sed 's/FINDS$//')" 'TABS = [["Home", "/"], ["What'"'"'s new", "/#whats-new"], ["Books", "/shelf/#books"], ["Podcasts", "/shelf/#podcasts"], ["Notes", "/notes/#"], ["Files", "/notes/#Files/"], ["Calendar", "/agenda/#calendar"], ["Contacts", "/agenda/#contacts"], ["Chess", "/chess/"]], '
ok "the search asks this site's apps that can answer" "$(curl -s -H "$H" $U/tabs.js | grep -o 'FINDS = .*\], root')" 'FINDS = ["/shelf/", "/notes/", "/agenda/"], ASKS = "", TOOLS = [["/shelf/", "Books and Podcasts"], ["/notes/", "Notes and Files"], ["/agenda/", "Calendar and Contacts"]], root'
ok "backed up, and not yet" "$(get '[bool(a["backup"]) for a in s["apps"]]')" "[False, False, True, False, False]"
ok "memory and disk make sense" "$(get 'all(0 < s[k]["used"] < s[k]["total"] for k in ("memory", "disk"))')" True
ok "another address is refused" "$(H='Host: evil.example'; code $U/; code $U/api/hub; code $U/tabs.js)" 403403403
ok "nothing else is served, and nothing can be sent" "$(code $U/server.py) $(code --path-as-is $U/../status/apps.json) $(code -X POST $U/api/hub)" "404 404 501"
ok "no Storage Box, nothing said about it" "$(get 's["box"]')" None
echo '{"used": 5, "total": 10}' > "$T/box.json"; ok "how full the Storage Box is" "$(get 's["box"]')" "{'used': 5, 'total': 10, 'old': False}"
touch -t 202601010000 "$T/box.json"; ok "an old note says so" "$(get 's["box"]["old"]')" True
echo '{"keep": "home.example.com/notes"}' > "$T/apps.json"; ok "no tab for new things when no app has any" "$(curl -s -H "$H" $U/tabs.js | grep -c "TABS = .*whats-new")" 0
echo broken > "$T/apps.json"; ok "unreadable notes are an error, not an empty page" "$(code $U/api/hub)" 503
if node -e 'require(process.env.PLAYWRIGHT || "playwright")' 2>/dev/null; then node test-page.js $SHOTS || bad=1; else echo "The page was NOT checked: node or Playwright is missing"; fi
[ $bad = 0 ] && echo "ALL PASSED"; exit $bad
