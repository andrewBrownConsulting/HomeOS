#!/bin/sh
# Pauses the real app, checks a throwaway shelf fed only by files it makes itself, deletes only that, then resumes.
# Docker must be able to see the temporary folder: on a Mac set TMPDIR to one inside your home folder.
# The reading tests need node and Playwright; without them it says they did not run. SHOTS=folder keeps screenshots.
cd "$(dirname "$0")" || exit 1
was=$(docker compose ps -q 2>/dev/null)
[ -z "$was" ] || docker compose stop -t 5 >/dev/null 2>&1
T=$(mktemp -d "${TMPDIR:-/tmp}/shelf-test.XXXXXX") bad=0
(
export COMPOSE_PROJECT_NAME=homeos-shelf-test PORT=${TEST_PORT:-37000} FILES_DIR=$T/files FILES_MOUNT=rprivate COMPOSE_FILE=compose.yaml:$T/test.yaml PUBLIC_HOST=
U=http://localhost:$PORT${BASE_PATH:-}   # run it with BASE_PATH=/shelf too: that is how it lives on a shared site
trap 'docker compose exec -T shelf sh -c "rm -rf /files/* /files/.[!.]*" >/dev/null 2>&1; docker compose down -v -t 3 >/dev/null 2>&1' EXIT
mkdir "$T/files"; python3 -W ignore test-files.py "$T" all
# The feed server is on the private test network, so both guards against private addresses are told of this one name.
cat > "$T/test.yaml" <<Y
services:
  shelf: { environment: { TEST_FEEDS: feeds, SEARCH: "http://feeds:8000/search", CHECK_EVERY: 4, SPARE: 300000000 } }
  shelf-engine: { environment: { SSRF_REQUEST_FILTER_WHITELIST: feeds } }
  feeds: { image: homeos-shelf, command: python /feeds/serve.py, volumes: ["$T/feeds:/feeds:ro"], networks: { default: { aliases: [inside] }, shelf-engine: }, stop_signal: SIGKILL }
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
# The drive's own connection dies, as when sshfs is killed: every look at it fails until something puts it back. This takes
# most of a minute, so a second shelf goes through it while the first is being checked.
drive() { for c in $(docker compose ps -q shelf shelf-engine); do docker run --rm --privileged --network none --pid "container:$c" homeos-shelf python -c '
import ctypes, os, sys
c = ctypes.CDLL(None); dev = os.open("/dev/fuse", os.O_RDWR); os.setns(os.open("/proc/1/ns/mnt", os.O_RDONLY), os.CLONE_NEWNS)
if sys.argv[1] == "back": sys.exit(c.umount2(b"/files", 2))
sys.exit(c.mount(b"dead", b"/files", b"fuse", 0, b"fd=%d,rootmode=40000,user_id=0,group_id=0" % dev))' "$1" || echo "couldn't change the drive"; done; }
dying() (
  export COMPOSE_PROJECT_NAME=homeos-shelf-dying PORT=$((PORT + 1)) FILES_DIR=$T/dying; U=http://localhost:$PORT${BASE_PATH:-}
  trap 'docker compose exec -T shelf sh -c "rm -rf /files/* /files/.[!.]*" >/dev/null 2>&1; docker compose down -v -t 3 >/dev/null 2>&1' EXIT
  mkdir "$FILES_DIR"; docker compose up -d shelf >/dev/null 2>&1; up
  drive dead; dead=$(docker compose exec -T shelf-engine ls /files 2>&1 | grep -c "not connected"); sleep 40
  ok "when the drive dies we stay up and say so" "$dead $(code $U/api/health) $(look 's["drive"]') $(docker inspect -f '{{.State.Running}} {{.RestartCount}}' $(docker compose ps -q shelf shelf-engine) | tr '\n' ' ')" "1 503 False true 0 true 0 "
  drive back; ok "and carry on when it's back" "$(code $U/api/health)" 200
  exit $bad
)
dying > "$T/dying.log" 2>&1 & D=$!
docker compose exec -T shelf-engine ffmpeg -loglevel error -f lavfi -i sine=duration=60 -b:a 64k -f mp3 - > "$T/feeds/1.mp3"
for n in 2 3 4 5 6 7 8; do cp "$T/feeds/1.mp3" "$T/feeds/$n.mp3"; done
docker compose exec -T shelf-engine ffmpeg -loglevel error -f lavfi -i sine=duration=60 -f ffmetadata -i - -map_chapters 1 -b:a 64k -f mp3 - < "$T/marks.txt" > "$T/feeds/marked.mp3"
for n in 1 2 3 4 6 7 8; do docker compose exec -T shelf-engine ffmpeg -loglevel error -f lavfi -i sine=duration=${n}0 -b:a 64k -f mp3 - > "$T/feeds/news$n.mp3"; done

ok "starts empty" "$(look 'len(s["books"]), len(s["shows"])')" "(0, 0)"
put "$T/plain.epub" "Plain%20caf%C3%A9.epub" >/dev/null; [ "$(soon 'len(s["books"])' 1)" = 1 ]
ok "it says a book is being added until it is there" "$(python3 - "$U" "$T/hostile.epub" <<'P'
import json, sys, urllib.request as u
u.urlopen(u.Request(sys.argv[1] + "/api/upload?name=hostile.epub", open(sys.argv[2], "rb").read(), {"X-HomeOS": "1"})).read()
s = {"adding": True}
while s["adding"]: s = json.load(u.urlopen(sys.argv[1] + "/api/shelf"))
print(len(s["books"]))
P
)" 2
ok "two books on the shelf" "$(soon 'sorted((b["title"],b["author"],b["cover"]) for b in s["books"])' "[('A Hostile Book', 'HomeOS Tests', True), ('A Plain Book', 'HomeOS Tests', True)]")" "[('A Hostile Book', 'HomeOS Tests', True), ('A Plain Book', 'HomeOS Tests', True)]"
A=$(look 'book("A Plain Book")["id"]') H=$(look 'book("A Hostile Book")["id"]')
ok "cover" "$(curl -s $U/cover/$A | head -c 3 | od -An -tx1 | tr -d ' ')" ffd8ff
ok "same book again is a duplicate" "$(put "$T/plain.epub" other.epub)" '{"duplicate": true}'
ok "the book is byte for byte the same" "$(curl -s $U/book/$A | sum)" "$(sum < "$T/plain.epub")"
ok "delete" "$(do_ delete/$A '') $(look 'len(s["books"])')" "200 1"; ok "undo" "$(do_ restore/$A '') $(look 'len(s["books"])')" "200 2"
ok "files that aren't books are refused" "$(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/bad.epub" "$U/api/upload?name=b.epub") $(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/zip.epub" "$U/api/upload?name=z.epub")" "415 415"
for f in card lying box nocard twice page many; do x="$x$(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/$f.epub" "$U/api/upload?name=$f.epub") "; done
ok "books that would swamp us or the engine are refused" "$x$(docker inspect -f '{{.RestartCount}}' $(docker compose ps -q shelf shelf-engine) | tr '\n' ' ')" "415 415 415 415 415 415 415 0 0 "; x=
ok "a book made to waste time doesn't" "$(curl -s -m 5 -X POST -H 'X-HomeOS: 1' --data-binary @"$T/slow.epub" "$U/api/upload?name=Slow.epub") $(soon 'len(s["books"])' 3)" '{"duplicate": false} 3'
do_ delete/"$(look 'next(b["id"] for b in s["books"] if b["title"] not in ("A Plain Book", "A Hostile Book"))')" '' >/dev/null
ok "a deleted book is listed, with 30 days to go" "$(look 'len(s["books"]), [(d["kind"], round((d["until"] / 1000 - __import__("time").time()) / 86400)) for d in s["deleted"]]')" "(2, [('books', 30)])"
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
ok "a nonsense place is refused" "$(do_ place/$A '{"place":"<b>","done":0.4}') $(do_ place/$A '{"place":"1:1","done":9}') $(do_ place/$A '{"place":"1:1","done":0.1,"time":"x"}')" "400 400 400"
# late 'place' seconds-ago slow : sends a place in the hostile book, reached that long ago, from a device that many seconds slow
late() { curl -s -X POST -H 'X-HomeOS: 1' -d "{\"place\":\"$1\",\"done\":0.1,\"time\":$((($(date +%s) - $2 - ${3:-0}) * 1000))${3:+,\"now\":$((($(date +%s) - $3) * 1000))}}" $U/api/place/$H | python3 -c 'import json,sys;r=json.load(sys.stdin);print(r["saved"],r.get("place"))'; }
for n in $(seq 20); do t=$((($(date +%s) - 5000 + n) * 1000)); do_ place/$H "{\"place\":\"0:1\",\"done\":0.1,\"time\":$t}" >/dev/null; x="$x$(look "book(\"A Hostile Book\")[\"used\"] - $t") "; done
ok "the time of a place is kept to the millisecond" "$x" "$(printf '0 %.0s' $(seq 20))"; x=
ok "a place sent late never replaces a newer one" "$(late 0:20 1000) $(late 0:10 2000) $(late 0:30 500) $(look 'book("A Hostile Book")["place"]')" "True None False 0:20 True None 0:30"
ok "a clock that runs slow doesn't lose places" "$(late 0:7 0) $(late 0:8 0 300) $(late 0:9 1000 300)" "True None True None False 0:8"
ok "a clock that runs fast can't block later places" "$(late 0:40 -90000) $(sleep 2; late 0:5 0) $(look 'book("A Hostile Book")["place"]')" "True None True None 0:5"

ok "search" "$(curl -s "$U/api/search?q=garden" | python3 -c 'import json,sys;print([(r["title"],r["art"]) for r in json.load(sys.stdin)])')" "[('The Test Garden', None)]"
do_ keep '{"keep":3}' >/dev/null
ok "follow" "$(do_ follow '{"feed":"http://feeds:8000/garden.xml"}')" 200
do_ follow '{"feed":"http://feeds:8000/news.xml"}' >/dev/null
# Every episode of this show has the same title, so the engine gives a new one the file name of any that was lost. Number n
# is n0 seconds long: this lists each episode's number, and the number of the one that really plays.
news() { look '" ".join("%d:%s/%s" % (round((e["when"] / 1000 - 1.79e9) / 86400), show("Daily News")["id"], e["id"]) for e in show("Daily News")["episodes"])' | tr ' ' '\n' | while IFS=: read -r n at; do echo "$n:$((($(curl -s -m 20 -o /dev/null -w '%{size_download}' "$U/audio/$at") + 40000) / 80000))"; done | tr '\n' ' '; }
soonnews() { for _ in $(seq 40); do [ "$(news)" = "$1" ] && break; sleep 1; done; news; }
losenews() { docker compose exec -T shelf sh -c 'rm /files/podcasts/Daily*/*.mp3'; }
ok "only the newest few download, by themselves" "$(soon 'num("The Test Garden")' "5 4 3")" "5 4 3"
G=$(look 'show("The Test Garden")["id"]') E3=$(look 'show("The Test Garden")["episodes"][2]["id"]')
ok "notes about an episode are plain text" "$(look '"<" in show("The Test Garden")["episodes"][0]["about"]')" False
S=$(curl -s $U/audio/$G/$E3 -o "$T/e3" -w '%{size_download}'); tail -c +20001 "$T/e3" | head -c 500 > "$T/bit"
ok "seeking in an episode" "$(code -H 'Range: bytes=20000-20499' $U/audio/$G/$E3) $(curl -s -H 'Range: bytes=20000-20499' $U/audio/$G/$E3 | sum)" "206 $(sum < "$T/bit")"
ok "seeking to the end, and past it" "$(curl -s -H 'Range: bytes=-100' $U/audio/$G/$E3 | sum) $(code -H "Range: bytes=$S-" $U/audio/$G/$E3)" "$(tail -c 100 "$T/e3" | sum) 416"
do_ place/$G/$E3 '{"at":20,"long":60}' >/dev/null
N=$(soonnews "3:3 2:2 1:1 "); python3 test-files.py "$T" more
ok "new episodes arrive, old ones go, the part-played one stays" "$(soon 'num("The Test Garden")' "7 6 5 3")" "7 6 5 3"
ok "and its place is kept" "$(look 'show("The Test Garden")["episodes"][3]["at"]')" 20
ok "cleared episodes are gone from the drive" "$(docker compose exec -T shelf sh -c 'ls /files/podcasts/*Garden*/*.mp3 | wc -l' | tr -d ' ')" 4
do_ place/$G/$E3 '{"at":59,"long":60}' >/dev/null
ok "once finished it goes too" "$(soon 'num("The Test Garden")' "7 6 5")" "7 6 5"
E5=$(look 'show("The Test Garden")["episodes"][2]["id"]'); do_ place/$G/$E5 '{"at":30.5,"long":60}' >/dev/null
ok "OPML import" "$(do_ opml "$(cat "$T/list.opml")")" 200
ok "episodes that share a title each play their own sound" "$N$(soonnews "4:4 3:3 2:2 ")" "3:3 2:2 1:1 4:4 3:3 2:2 "
ok "adds new shows once, and says what it refused" "$(soon '[x["title"] for x in s["shows"]], s["waiting"], num("Second Show")' "(['Daily News', 'Second Show', 'The Test Garden'], 0, '8')") $(look 's["failed"]')" "(['Daily News', 'Second Show', 'The Test Garden'], 0, '8') [\"192.168.0.1/feed: That address can't be used\"]"
# As after a restore: the engine still lists the episode and its place, but its file is gone.
W='show("Second Show")' Y=$((($(date +%s) - 86400) * 1000))
E8=$(look "$W[\"id\"]")/$(look "$W[\"episodes\"][0][\"id\"]"); do_ place/$E8 "{\"at\":12,\"long\":60,\"time\":$Y}" >/dev/null
docker compose exec -T shelf sh -c 'rm /files/podcasts/Second*/*.mp3'; losenews
ok "a lost episode is downloaded again, with its place and time" "$(soon "[e[\"id\"] == \"${E8#*/}\" for e in $W[\"episodes\"]]" "[False]") $(soon "[(e[\"at\"], e[\"used\"] == $Y) for e in $W[\"episodes\"]]" "[(12, True)]") $(code $U/audio/${E8%/*}/"$(look "$W[\"episodes\"][0][\"id\"]")")" "[False] [(12, True)] 200"
ok "and still do when they were lost and downloaded again" "$(soonnews "4:4 3:3 2:2 ")" "4:4 3:3 2:2 "
E4=$(look 'show("Daily News")["id"] + "/" + show("Daily News")["episodes"][0]["id"]'); do_ place/$E4 '{"at":20,"long":40}' >/dev/null; python3 test-files.py "$T" news; losenews
do_ follow '{"feed":"http://feeds:8000/summer.xml"}' >/dev/null; do_ follow '{"feed":"http://feeds:8000/undated.xml"}' >/dev/null
ok "dates the engine can't read still count" "$(soon 'num("Summer Show")' "6 5 4")" "6 5 4"
ok "with no dates at all, the feed's own order does" "$(soon 'sorted(num("No Dates").split())' "['2', '3', '4']")" "['2', '3', '4']"
python3 test-files.py "$T" undated
ok "and a new one stays when it comes" "$(soon 'sorted(num("No Dates").split())' "['3', '4', '5']") $(sleep 6; look 'sorted(num("No Dates").split())')" "['3', '4', '5'] ['3', '4', '5']"
ok "one that can't come back doesn't play another's" "$(soonnews "8:8 7:7 6:6 4:0 ") $(code $U/audio/$E4)" "8:8 7:7 6:6 4:0  404"; do_ place/$E4 '{"at":39,"long":40}' >/dev/null
ok "and takes no other's file with it when it goes" "$(soon 'len(show("Daily News")["episodes"])' 3) $(news)" "3 8:8 7:7 6:6 "
ok "a feed too big for us is refused, and we stay up" "$(curl -s -m 60 "$U/api/search?q=http://feeds:8000/huge.xml") $(docker inspect -f '{{.RestartCount}}' $(docker compose ps -q shelf shelf-engine) | tr '\n' ' ')" '{"error": "That podcast'"'"'s feed is too big"} 0 0 '
ok "unfollow" "$(do_ delete/$G '') $(look 'len(s["shows"])')" "200 4"; ok "undo keeps the episodes" "$(do_ restore/$G '') $(look 'num("The Test Garden")')" "200 7 6 5"

for f in odd chapters wrong headed points; do do_ follow "{\"feed\":\"http://feeds:8000/$f.xml\"}" >/dev/null; done
# chapters 'show' : each of its episodes' chapters, newest first
chapters() { for e in $(look "\" \".join(show(\"$1\")[\"id\"] + \"/\" + e[\"id\"] for e in show(\"$1\")[\"episodes\"])"); do curl -s -m 20 $U/api/chapters/$e | python3 -c 'import json,sys;print(" ".join("%g:%s" % (c["at"], c["name"][:32]) for c in json.load(sys.stdin)) or "none", end=" | ")'; done; }
got='all(len(show(t)["episodes"]) == 3 and not show(t)["coming"] for t in ("Chapter Show", "Wrong Times", "Headed Show", "Pointing Show"))'
soon "$got" True >/dev/null   # a dozen downloads, one at a time, can take over a minute on a busy machine
ok "episodes with chapters arrive" "$(soon "$got")" True
ok "chapters come from the file, or a list in the notes" "$(chapters "Chapter Show")" "2:The start 20.5:<b>The middle</b> of a chapter w 45:The end | 0:Intro 20:Guest & friend, at 10:30 40:<img src=x onerror=pwned=1> Good | none | "
ok "other times in the notes aren't taken for chapters" "$(chapters "Wrong Times")" "none | none | none | "
ok "a heading before the first is no trouble, and hours of the day are left out" "$(chapters "Headed Show")" "none | 5:Intro 20:News | 0:Intro 20:News 40:End | "
for _ in $(seq 30); do chapters "Pointing Show" | grep -q "^0:" && break; sleep 1; done   # these come a moment after the sound
ok "or from a file the feed points to, never at a private address" "$(chapters "Pointing Show")$(docker compose logs shelf | grep -c 'chapters: Pointing Show.*refused address' | sed 's/^[1-9].*/refused/')" "0:From the feed 30.5:Later on | none | none | refused"
ok "chapters of an episode that isn't there" "$(code $U/api/chapters/$G/$G)" 404

# found 'expression' 'words' : reads what a search finds, as f, in Python. find 'words' : only the titles.
found() { curl -s -m 20 -G --data-urlencode "q=$2" $U/api/find | python3 -c 'import json,sys;f=json.load(sys.stdin);print(eval(sys.argv[1]))' "$1"; }
find() { found '" | ".join(t["title"] for t in f)' "$1"; }
soon 'len(show("Café Olé")["episodes"]), show("Café Olé")["coming"]' "(2, False)" >/dev/null
for _ in $(seq 20); do [ "$(found 'len(f)' brulee)" = 2 ] && break; sleep 1; done
ok "a search finds a book, with all there is to say of it" "$(found '[{**t, "at": round(t["at"] / 1e6) == round(__import__("time").time() / 1e6)} for t in f]' "PLAIN book")" "[{'title': 'A Plain Book', 'from': 'HomeOS Tests', 'kind': 'Book', 'at': True, 'picture': 'cover/$A', 'open': '#books/read/$A'}]"
ok "a show, and an episode" "$(found '[(t["title"], t["from"], t["kind"], t["at"], t["picture"], t["open"]) for t in f]' "test garden") $(found '(f[0]["title"], f[0]["from"], f[0]["kind"], f[0]["at"])' "the news")" "[('The Test Garden', 'HomeOS Tests', 'Podcast', $(look 'show("The Test Garden")["episodes"][0]["when"] / 1000'), 'cover/$G', '#podcasts/shows/$G')] ('The News', 'Daily News', 'Episode', 1790691200.0)"
ok "every word must be there, in the title or the author" "$(find "homeos  book hostile") / $(find "plain hostile")" "A Hostile Book / "
ok "accents don't matter, either way" "$(find "cafe ole") $(find "CAFÉ") $(find "hôstile") $(found 'len(f)' "creme brulee's")" "Café Olé Café Olé A Hostile Book 2"
ok "nor do odd characters: they are only letters to find" "$(for q in % _ '*' '"' "'" '\' 🎧 '100%_* "best" \ 🎧'; do found 'len(f), len({t["from"] for t in f})' "$q"; done | sort | uniq -c | xargs) $(for q in '%%' '.*' "' OR 1=1 --" '<b>' '../' '$(id)'; do found 'len(f)' "$q"; done | xargs)" "8 (2, 1) 0 0 0 0 0 0"
ok "nothing asked, nothing found" "$(find "") $(find "   ") $(curl -s $U/api/find) $(code "$U/api/find?q=%ff%00%cc%81")" "  [] 200"
ok "titles that start with it come first" "$(found '" | ".join(t["title"] for t in f[:3])' s)" "Second Show | Summer Show | A Hostile Book"
ok "at most 8, and only 100 characters count" "$(found 'len(f)' episode) $(find "hostile$(printf '%93s')zzz")" "8 A Hostile Book"
do_ delete/$A '' >/dev/null; do_ delete/$G '' >/dev/null
ok "what is deleted isn't found, until it is put back" "$(find plain)$(find "test garden") $(do_ restore/$A '') $(do_ restore/$G '') $(find plain) $(find "test garden")" " 200 200 A Plain Book The Test Garden"

# mcp method 'params' [header] : asks as the assistant does, and gives the status and the reply. tool 'expression' name 'arguments' : reads what a
# tool gives, as t, in Python, or the sentence if it refuses.
mcp() { curl -s -m 20 -w '\n%{http_code}' -X POST -H "${3:-X-HomeOS: 1}" -H 'MCP-Protocol-Version: 2026-07-28' -H "Mcp-Method: $1" -H "Mcp-Name: $(python3 -c 'import json,sys;print(json.loads(sys.argv[1]).get("name",""))' "$2")" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$1\",\"params\":$(python3 -c 'import json,sys;print(json.dumps({**json.loads(sys.argv[1]),"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}}))' "$2")}" $U/mcp; }
tool() { mcp tools/call "{\"name\":\"$2\",\"arguments\":$3}" | python3 -c 'import json,sys;r=json.loads(sys.stdin.readline())["result"];x=r["content"][0]["text"];t=x if r["isError"] else json.loads(x);print(eval(sys.argv[1]))' "$1"; }
before=$(look '{**s, "adding": 0}') O=${BASE_PATH:-}/#
ok "the assistant's tools, which only look" "$(mcp tools/list '{}' | python3 -c 'import json,sys;print([(t["name"], t["annotations"]["readOnlyHint"]) for t in json.loads(sys.stdin.readline())["result"]["tools"]])')" "[('find', True), ('books', True), ('podcasts', True)]"
ok "it finds a book" "$(tool '[{**x, "when": len(x["when"])} for x in t]' find '{"words":"plain book"}')" "[{'title': 'A Plain Book', 'kind': 'Book', 'from': 'HomeOS Tests', 'when': 10, 'open': '${O}books/read/$A'}]"
ok "it sees the books, and how far he is" "$(tool 'sorted((b["title"], b["author"], b["read"]) for b in t["books"]), "books_left_out" in t' books '{}') $(tool 't' books '{"words":"PLAIN tests"}')" "([('A Hostile Book', 'HomeOS Tests', '10%'), ('A Plain Book', 'HomeOS Tests', '40%')], False) {'books': [{'title': 'A Plain Book', 'author': 'HomeOS Tests', 'read': '40%', 'open': '${O}books/read/$A'}]}"
ok "it sees the podcasts, with the episode he is in the middle of first" "$(tool 't["shows"], t["episodes"][0], [(e["title"], e["date"], e["played"]) for e in t["episodes"][1:]]' podcasts '{"words":"test garden"}')" "([{'title': 'The Test Garden', 'open': '${O}podcasts/shows/$G'}], {'title': 'Episode 5', 'show': 'The Test Garden', 'date': '2026-09-26', 'length': '0:01:00', 'played': 'stopped at 0:00:30', 'open': '${O}podcasts/play/$G/$E5'}, [('Episode 7', '2026-09-28', 'not started'), ('Episode 6', '2026-09-27', 'not started')])"
ok "and all of them, in little room, saying what was left out" "$(tool 'len(t["shows"]) == '"$(look 'len(s["shows"])')"', len(t["episodes"]) + t.get("episodes_left_out", 0) == '"$(look 'sum(len(x["episodes"]) for x in s["shows"])')"', t["episodes"][0]["title"], len(x.encode()) < 8000' podcasts '{}')" "(True, True, 'Episode 5', True)"
ok "a long list is cut, and says so" "$(python3 -c 'import ast,json;exec(next(ast.unparse(f) for f in ast.parse(open("server.py").read()).body if getattr(f,"name","")=="short"));t=short("books",[{"title":"é"*200}]*100,7500);print(len(t["books"]),t["books_left_out"])')" "18 82"
ok "nothing is there: an empty list" "$(tool t find '{"words":"zzz"}') $(tool t books '{"words":"zzz"}') $(tool t podcasts '{"words":"zzz"}')" "[] {'books': []} {'shows': [], 'episodes': []}"
ok "wrong questions are refused in words" "$(tool t find '{}') $(tool t books '{"title":"x"}') $(tool t podcasts '{"words":5}') $(tool t find "{\"words\":\"$(printf '%101s')\"}")" "Missing: words. There is no 'title' here. words must be of type string. words is too long, or has characters that can't be used."
ok "so are a tool that isn't there, another site, and too much" "$(mcp tools/call '{"name":"delete","arguments":{}}' | tail -1) $(mcp tools/list '{}' 'X-Other: 1' | tail -1) $(head -c 70000 /dev/zero | curl -s -m 20 -o /dev/null -w '%{http_code}' -X POST -H 'X-HomeOS: 1' --data-binary @- $U/mcp)" "400 403 413"
ok "a note needs no answer" "$(curl -s -w '%{http_code}' -X POST -H 'X-HomeOS: 1' -d '{"jsonrpc":"2.0","method":"notifications/x"}' $U/mcp)" 202
ok "and none of it changed anything" "$([ "$before" = "$(look '{**s, "adding": 0}')" ] && echo same)" same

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
ok "only opens on this machine" "$(code -H 'Host: evil.example' $U/) $(code -H 'Host: evil.example' $U/api/shelf) $(code -H 'Host: evil.example' "$U/api/find?q=plain")" "403 403 403"
ok "the engine can't be reached from outside" "$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$(docker compose ps -q shelf-engine)")" "{}"
ok "the reader page is sealed" "$(curl -s -D - -o /dev/null $U/reader | grep -c "sandbox allow-scripts; script-src 'sha256-[^;]*; style-src 'unsafe-inline'; img-src blob:; font-src blob:; frame-ancestors 'self'")" 1

# The show made here, whose episodes the News app brings.
own() { curl -s -m 60 -X POST -H 'X-HomeOS: 1' --data-binary "@$1" "$U/api/own?about=$(python3 -c 'import json, sys, urllib.parse as u
print(u.quote(json.dumps({"day": sys.argv[1], "title": f"The {sys.argv[1]} news", "about": "Read <b>aloud</b>", "back": sys.argv[2] == "true", "chapters": [{"start": 0, "title": "Hello"}, {"start": 30, "title": "Weather"}]})))' "$2" "${3:-false}")"; }
own "$T/bad.epub" 2027-01-01 >/dev/null
ok "an episode made here is there, with its name and chapters" "$(own "$T/feeds/1.mp3" 2027-01-01)$(own "$T/feeds/1.mp3" 2027-01-01) $(look '[(e["title"], round(e["long"]), e["about"]) for e in show("Morning News")["episodes"]], show("Morning News")["cover"]') $(curl -s "$U/api/chapters/$(look '"%s/%s" % (show("Morning News")["id"], show("Morning News")["episodes"][0]["id"])')")" '{"ok": true}{"ok": true} ([('"'The 2027-01-01 news', 60, 'Read aloud')], True) "'[{"at": 0, "name": "Hello"}, {"at": 30, "name": "Weather"}]'
for d in 2 3 4; do own "$T/feeds/$d.mp3" 2027-01-0$d >/dev/null; sleep 1; done
ok "its old ones go too" "$(soon '[e["title"][12:14] for e in show("Morning News")["episodes"]]' "['04', '03', '02']")" "['04', '03', '02']"
do_ own/state '{"text":"Recording","working":true,"bad":false}' >/dev/null; x=$(look 's["making"]["text"]'); W=$(look 'show("Morning News")["id"]'); do_ delete/$W '' >/dev/null
ok "unfollowed, it stays away until it's asked back" "$x $(look 's["making"]') $(own "$T/feeds/5.mp3" 2027-01-05) $(own "$T/feeds/5.mp3" 2027-01-05 true) $(look '"Morning News" in [x["title"] for x in s["shows"]]')" 'Recording None {"error": "It was unfollowed"} {"ok": true} True'
do_ delete/$W '' >/dev/null; x=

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
ok "a restart looks at every show at once, not in an hour" "$(docker compose run --rm --no-deps -T shelf python -c 'import json;print(json.load(open("/state/shelf.json"))["look"])' 2>/dev/null)" 0
docker compose run --rm --no-deps -T shelf sh -c 'cd /files && for d in books podcasts; do cp -a $d new && rm -r $d && mv new $d; done' >/dev/null 2>&1
# And as if adding a podcast had brought us down.
docker compose run --rm --no-deps -T shelf python -c 'import json;p="/state/shelf.json";s=json.load(open(p));s["trying"]="http://feeds:8000/fatal.xml";json.dump(s,open(p,"w"))' >/dev/null 2>&1
docker compose start shelf-engine shelf >/dev/null 2>&1; up
ok "a podcast that brought us down isn't tried on every start" "$(look 's["waiting"], s["failed"][-1]')" "(0, \"feeds:8000/fatal.xml: couldn't be read\")"; do_ seen '' >/dev/null
ok "places survive a restart" "$(look 'book("A Plain Book")["place"], show("The Test Garden")["episodes"][2]["at"]')" "('1:1520', 30.5)"
B=$(part 0 40000000; part 40000000 90000000; curl -s -m 60 -X POST -H 'X-HomeOS: 1' "$U/api/upload?name=s.epub&parts=$P")
ok "a book added after the drive comes back takes no other's place" "$B $(soon 'sorted((b["title"], b["place"]) for b in s["books"])' "[('A Hostile Book', '0:5'), ('A Plain Book', '1:1520'), ('A Second Book', None)]")" "200200{\"duplicate\": false} [('A Hostile Book', '0:5'), ('A Plain Book', '1:1520'), ('A Second Book', None)]"
ok "each file is still the right one" "$(curl -s $U/book/$A | sum) $(curl -s $U/book/"$(look 'book("A Second Book")["id"]')" | sum) $(code $U/audio/$G/$E5)" "$(sum < "$T/plain.epub") $(sum < "$T/second.epub") 200"

if node -e 'require("playwright")' 2>/dev/null; then node test-reader.js $U "$A" "$H" "${SHOTS:-}" || bad=1
else echo "NOT RUN  reading, playing and the hostile book in a real browser: needs node and playwright"; fi
wait $D || bad=1; cat "$T/dying.log"
echo "Memory: $(docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' $(docker compose ps -q shelf shelf-engine) | tr '\n' ' ')"
[ $bad = 0 ] || docker compose logs --tail 15 shelf
exit $bad
)
bad=$?
rm -rf "$T"
[ -z "$was" ] || docker compose start >/dev/null 2>&1
exit $bad
