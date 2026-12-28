#!/bin/sh
# Pauses the real app, checks a throwaway shelf fed only by files it makes itself, deletes only that, then resumes.
# The reading tests need node and Playwright; without them it says they did not run. SHOTS=folder keeps screenshots.
cd "$(dirname "$0")" || exit 1
was=$(docker compose ps -q 2>/dev/null)
[ -z "$was" ] || docker compose stop -t 5 >/dev/null 2>&1
T=$(mktemp -d) bad=0
(
export COMPOSE_PROJECT_NAME=homeos-shelf-test PORT=${TEST_PORT:-37000} FILES_DIR=$T/files FILES_MOUNT=rprivate COMPOSE_FILE=compose.yaml:$T/test.yaml PUBLIC_HOST=
U=http://localhost:$PORT
trap 'docker compose exec -T shelf sh -c "rm -rf /files/* /files/.[!.]*" >/dev/null 2>&1; docker compose down -v -t 3 >/dev/null 2>&1' EXIT
mkdir "$T/files"; python3 test-files.py "$T" all
# The feed server is on the private test network, so both guards against private addresses are told of this one name.
cat > "$T/test.yaml" <<Y
services:
  shelf: { environment: { TEST_FEEDS: feeds, SEARCH: "http://feeds:8000/search", CHECK_EVERY: 4 } }
  shelf-engine: { environment: { SSRF_REQUEST_FILTER_WHITELIST: feeds } }
  feeds: { image: homeos-shelf, command: python -m http.server -d /feeds 8000, volumes: ["$T/feeds:/feeds:ro"], networks: [default, shelf-engine], stop_signal: SIGKILL }
Y
docker compose build -q >/dev/null 2>&1; docker compose up -d --quiet-pull >/dev/null 2>&1
up() { for _ in $(seq 90); do curl -sf -m 3 $U/api/health >/dev/null && return; sleep 1; done; echo "FAIL never started"; docker compose logs --tail 15 shelf shelf-engine; exit 1; }
up
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: got '$2', want '$3'"; bad=1; fi; }
# look 'expression' : reads the shelf, as s, in Python. soon 'expression' want : waits up to a minute for it.
look() { curl -s -m 20 $U/api/shelf | python3 -c 'import json,sys;s=json.load(sys.stdin);show=lambda t:next((x for x in s["shows"] if x["title"]==t),{"episodes":[]});book=lambda t:next(x for x in s["books"] if x["title"]==t);num=lambda t:" ".join(e["title"][8:] for e in show(t)["episodes"]);print(eval(sys.argv[1]))' "$1" 2>/dev/null; }
soon() { for _ in $(seq 60); do [ "$(look "$1")" = "$2" ] && break; sleep 1; done; look "$1"; }
do_() { curl -s -m 60 -o /dev/null -w '%{http_code}' -X POST -H 'X-HomeOS: 1' -d "$2" "$U/api/$1"; }
put() { curl -s -m 60 -X POST -H 'X-HomeOS: 1' --data-binary "@$1" "$U/api/upload?name=$2"; }
code() { curl -s -m 20 -o /dev/null -w '%{http_code}' "$@"; }
sum() { shasum | cut -d' ' -f1; }
docker compose exec -T shelf-engine ffmpeg -loglevel error -f lavfi -i sine=duration=60 -b:a 64k -f mp3 - > "$T/feeds/1.mp3"
for n in 2 3 4 5 6 7 8; do cp "$T/feeds/1.mp3" "$T/feeds/$n.mp3"; done

ok "starts empty" "$(look 'len(s["books"]), len(s["shows"])')" "(0, 0)"
put "$T/plain.epub" "Plain%20caf%C3%A9.epub" >/dev/null; put "$T/hostile.epub" hostile.epub >/dev/null
ok "two books on the shelf" "$(soon 'sorted((b["title"],b["author"],b["cover"]) for b in s["books"])' "[('A Hostile Book', 'HomeOS Tests', True), ('A Plain Book', 'HomeOS Tests', True)]")" "[('A Hostile Book', 'HomeOS Tests', True), ('A Plain Book', 'HomeOS Tests', True)]"
A=$(look 'book("A Plain Book")["id"]') H=$(look 'book("A Hostile Book")["id"]')
ok "cover" "$(curl -s $U/cover/$A | head -c 3 | od -An -tx1)" " ff d8 ff"
ok "same book again is a duplicate" "$(put "$T/plain.epub" other.epub)" '{"duplicate": true}'
ok "the book is byte for byte the same" "$(curl -s $U/book/$A | sum)" "$(sum < "$T/plain.epub")"
ok "delete" "$(do_ delete/$A '') $(look 'len(s["books"])')" "200 1"; ok "undo" "$(do_ restore/$A '') $(look 'len(s["books"])')" "200 2"
ok "files that aren't books are refused" "$(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/bad.epub" "$U/api/upload?name=b.epub") $(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/zip.epub" "$U/api/upload?name=z.epub")" "415 415"
ok "an empty file is refused" "$(code -X POST -H 'X-HomeOS: 1' "$U/api/upload?name=e.epub")" 400
# A 900 GB upload is refused before any of it is sent.
ok "an upload that won't fit is refused" "$(python3 - "$PORT" <<'P'
import http.client, sys
c = http.client.HTTPConnection("localhost", int(sys.argv[1]), timeout=20)
c.putrequest("POST", "/api/upload?name=big.epub"); c.putheader("X-HomeOS", "1"); c.putheader("Content-Length", str(900 * 10**9)); c.endheaders()
print(c.getresponse().status)
P
)" 507
ok "place in a book is saved" "$(do_ place/$A '{"place":"1:1520","done":0.4}') $(look 'book("A Plain Book")["place"]')" "200 1:1520"
ok "a nonsense place is refused" "$(do_ place/$A '{"place":"<b>","done":0.4}') $(do_ place/$A '{"place":"1:1","done":9}')" "400 400"

ok "search" "$(curl -s "$U/api/search?q=garden" | python3 -c 'import json,sys;print([(r["title"],r["art"]) for r in json.load(sys.stdin)])')" "[('The Test Garden', None)]"
do_ keep '{"keep":3}' >/dev/null
ok "follow" "$(do_ follow '{"feed":"http://feeds:8000/garden.xml"}')" 200
ok "only the newest few download, by themselves" "$(soon 'num("The Test Garden")' "5 4 3")" "5 4 3"
G=$(look 'show("The Test Garden")["id"]') E3=$(look 'show("The Test Garden")["episodes"][2]["id"]')
ok "notes about an episode are plain text" "$(look '"<" in show("The Test Garden")["episodes"][0]["about"]')" False
S=$(curl -s $U/audio/$G/$E3 -o "$T/e3" -w '%{size_download}'); tail -c +20001 "$T/e3" | head -c 500 > "$T/bit"
ok "seeking in an episode" "$(code -H 'Range: bytes=20000-20499' $U/audio/$G/$E3) $(curl -s -H 'Range: bytes=20000-20499' $U/audio/$G/$E3 | sum)" "206 $(sum < "$T/bit")"
ok "seeking to the end, and past it" "$(curl -s -H 'Range: bytes=-100' $U/audio/$G/$E3 | sum) $(code -H "Range: bytes=$S-" $U/audio/$G/$E3)" "$(tail -c 100 "$T/e3" | sum) 416"
do_ place/$G/$E3 '{"at":20,"long":60}' >/dev/null
python3 test-files.py "$T" more
ok "new episodes arrive, old ones go, the part-played one stays" "$(soon 'num("The Test Garden")' "7 6 5 3")" "7 6 5 3"
ok "and its place is kept" "$(look 'show("The Test Garden")["episodes"][3]["at"]')" 20
ok "cleared episodes are gone from the drive" "$(docker compose exec -T shelf sh -c 'ls /files/podcasts/*Garden*/*.mp3 | wc -l' | tr -d ' ')" 4
do_ place/$G/$E3 '{"at":59,"long":60}' >/dev/null
ok "once finished it goes too" "$(soon 'num("The Test Garden")' "7 6 5")" "7 6 5"
E5=$(look 'show("The Test Garden")["episodes"][2]["id"]'); do_ place/$G/$E5 '{"at":30.5,"long":60}' >/dev/null
ok "OPML import" "$(do_ opml "$(cat "$T/list.opml")")" 200
ok "adds new shows once, and says what it refused" "$(soon '[x["title"] for x in s["shows"]], s["waiting"], num("Second Show")' "(['Second Show', 'The Test Garden'], 0, '8')") $(look 's["failed"]')" "(['Second Show', 'The Test Garden'], 0, '8') [\"192.168.0.1/feed: That address can't be used\"]"
ok "unfollow" "$(do_ delete/$G '') $(look 'len(s["shows"])')" "200 1"; ok "undo keeps the episodes" "$(do_ restore/$G '') $(look 'num("The Test Garden")')" "200 7 6 5"

for a in http://127.0.0.1/ http://[::1]/ http://2130706433/ http://169.254.169.254/latest http://shelf-engine/ http://shelf:3700/ http://10.0.0.1/ file:///etc/passwd gopher://feeds/; do x="$x$(do_ follow "{\"feed\":\"$a\"}") "; done
ok "feeds at private addresses are refused" "$x" "400 400 400 400 400 400 400 400 400 "
do_ follow '{"feed":"http://feeds:8000/sneaky.xml"}' >/dev/null
ok "episodes at private addresses are never fetched" "$(soon 'show("Sneaky Show").get("coming")' False) $(look 'num("Sneaky Show")')" "False "
ok "the engine refuses them too, if ever asked" "$(docker compose exec -T shelf python -c '
import json, urllib.error, urllib.request
for a in ("http://shelf:3700/", "http://127.0.0.1/", "http://169.254.169.254/"):
    try: urllib.request.urlopen(urllib.request.Request("http://shelf-engine/api/podcasts/feed", json.dumps({"rssFeed": a}).encode(), {"Content-Type": "application/json", "Authorization": "Bearer " + json.load(open("/state/shelf.json"))["key"]})); print("fetched")
    except urllib.error.HTTPError as e: print(e.code)' | tr '\n' ' ')$(docker compose logs shelf-engine | grep -c 'Error: Call to .* is blocked' | sed 's/^[1-9].*/blocked/')" "404 404 404 blocked"
ok "pictures come only from Apple's store" "$(code "$U/art/evil.example/image/a.jpg") $(code "$U/art/is1-ssl.mzstatic.com@evil.example/image/a.jpg")" "404 404"

ok "other sites can't change anything" "$(code -X POST $U/api/delete/$A) $(code -X POST -d '{"keep":1}' $U/api/keep)" "403 403"
ok "only opens on this machine" "$(code -H 'Host: evil.example' $U/) $(code -H 'Host: evil.example' $U/api/shelf)" "403 403"
ok "the engine can't be reached from outside" "$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$(docker compose ps -q shelf-engine)")" "{}"
ok "the reader page is sealed" "$(curl -s -D - -o /dev/null $U/reader | grep -c "sandbox allow-scripts; script-src 'sha256-[^;]*; style-src 'unsafe-inline'; img-src blob:; font-src blob:; frame-ancestors 'self'")" 1

# A 60 MB book in two pieces, the second one sent twice, as after a dropped connection.
python3 -c 'import os,sys,zipfile;z=zipfile.ZipFile(sys.argv[1]+"/second.epub","a");z.writestr("OEBPS/big.bin",os.urandom(60*10**6));z.close()' "$T"
P=11111111-2222-4333-8444-555555555555
part() { tail -c +$(($1 + 1)) "$T/second.epub" | head -c "$2" | curl -s -m 20 -o /dev/null -w '%{http_code}' -X POST -H 'X-HomeOS: 1' --data-binary @- "$U/api/part?parts=$P&from=$1"; }
ok "a big book arrives in pieces" "$(part 0 40000000) $(part 40000000 9000) $(part 40000000 90000000)" "200 200 200"
ok "a missing piece is noticed" "$(part 90000000 1)" 409

# What a network drive does when it drops off and comes back: first nothing there, then every file with a new number.
docker compose exec -T shelf mv /files/.homeos-shelf /files/.away
ok "with the drive away, nothing is taken in" "$(code -X POST -H 'X-HomeOS: 1' "$U/api/upload?name=s.epub&parts=$P") $(code $U/api/health) $(look 's["drive"]')" "503 503 False"
docker compose exec -T shelf mv /files/.away /files/.homeos-shelf
docker compose stop -t 3 shelf shelf-engine >/dev/null 2>&1
docker compose run --rm --no-deps -T shelf sh -c 'cd /files && for d in books podcasts; do cp -a $d new && rm -r $d && mv new $d; done' >/dev/null 2>&1
docker compose start shelf-engine shelf >/dev/null 2>&1; up
ok "places survive a restart" "$(look 'book("A Plain Book")["place"], show("The Test Garden")["episodes"][2]["at"]')" "('1:1520', 30.5)"
B=$(part 0 40000000; part 40000000 90000000; curl -s -m 60 -X POST -H 'X-HomeOS: 1' "$U/api/upload?name=s.epub&parts=$P")
ok "a book added after the drive comes back takes no other's place" "$B $(soon 'sorted((b["title"], b["place"]) for b in s["books"])' "[('A Hostile Book', None), ('A Plain Book', '1:1520'), ('A Second Book', None)]")" "200200{\"duplicate\": false} [('A Hostile Book', None), ('A Plain Book', '1:1520'), ('A Second Book', None)]"
ok "each file is still the right one" "$(curl -s $U/book/$A | sum) $(curl -s $U/book/"$(look 'book("A Second Book")["id"]')" | sum) $(code $U/audio/$G/$E5)" "$(sum < "$T/plain.epub") $(sum < "$T/second.epub") 200"

if node -e 'require("playwright")' 2>/dev/null; then node test-reader.js $U "$A" "$H" "${SHOTS:-}" || bad=1
else echo "NOT RUN  reading, playing and the hostile book in a real browser: needs node and playwright"; fi
echo "Memory: $(docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' $(docker compose ps -q shelf shelf-engine) | tr '\n' ' ')"
[ $bad = 0 ] || docker compose logs --tail 15 shelf
exit $bad
)
bad=$?
rm -rf "$T"
[ -z "$was" ] || docker compose start >/dev/null 2>&1
exit $bad
