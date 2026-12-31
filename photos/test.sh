#!/bin/sh
# Pauses the real app (two engines need too much memory), checks a throwaway library, deletes only that, then resumes it if it was running.
# With BASE_PATH=/photos: as on a shared site. The page is checked too if node and Playwright are there (PLAYWRIGHT=its folder).
cd "$(dirname "$0")" || exit 1
WAS=$(docker compose ps -q --status running 2>/dev/null)
[ -z "$WAS" ] || docker compose stop -t 5 >/dev/null 2>&1
export COMPOSE_PROJECT_NAME=homeos-photos-test PORT=${TEST_PORT:-36000}
U=http://localhost:$PORT${BASE_PATH:-} T=$(mktemp -d) bad=0
trap 'docker compose down -v -t 3 >/dev/null 2>&1; rm -r "$T"; unset COMPOSE_PROJECT_NAME PORT; [ -z "$WAS" ] || docker compose up -d >/dev/null 2>&1' EXIT
docker compose up -d --build --quiet-pull >/dev/null 2>&1
up() { for _ in $(seq 150); do curl -sf -m 3 $U/api/photos >/dev/null && return; sleep 1; done; echo "FAIL never started"; docker compose logs --tail 15 app immich; exit 1; }
up
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: got '$2', want '$3'"; bad=1; fi; }
count() { curl -s -m 20 $U/api/photos | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["items"]))'; }
put() { curl -s -m 20 -X POST -H 'X-HomeOS: 1' --data-binary "@$1" "$U/api/upload?name=$2&at=$3"; }
field() { python3 -c 'import json,sys;print(json.load(sys.stdin).get(sys.argv[1]))' "$1"; }
code() { curl -s -m 20 -o /dev/null -w '%{http_code}' "$@"; }
python3 - "$T" <<'P'
import struct, sys, zlib
def png(seed, w=600, h=400):
    rows = b"".join(b"\0" + bytes(v for x in range(w) for v in ((x + seed) % 256, y % 256, seed % 256)) for y in range(h))
    c = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + c(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + c(b"IDAT", zlib.compress(rows)) + c(b"IEND", b"")
for n in (1, 2): open(f"{sys.argv[1]}/{n}.png", "wb").write(png(n * 80))
for n in range(9): open(f"{sys.argv[1]}/many{n}.png", "wb").write(png(n * 20 + 7, 60, 40))
P
echo "not a photo" > "$T/bad.xyz"; : > "$T/empty.png"
ok "starts empty" "$(count)" 0
A=$(put "$T/1.png" "Holiday%20caf%C3%A9.png" 1796119200000 | field id); put "$T/2.png" two.png 1793872800000 >/dev/null
ok "two photos uploaded" "$(count)" 2
ok "newest first, name kept" "$(curl -s -m 20 $U/api/photos | python3 -c 'import json,sys;print(json.load(sys.stdin)["items"][0]["name"])')" "Holiday café.png"
ok "same photo again is a duplicate" "$(put "$T/1.png" x.png 1 | field duplicate)" True
S1=$(shasum < "$T/1.png" | cut -d' ' -f1) NEW=$(printf 'not here' | shasum | cut -d' ' -f1)
have() { curl -s -m 20 -X POST -H 'X-HomeOS: 1' -H 'Content-Type: application/json' -d "$1" $U/api/have; }
ok "the phone can ask what is stored" "$(have "[\"$S1\",\"$NEW\"]")" "{\"have\": {\"$S1\": \"$A\"}}"
ok "a bad question is refused" "$(code -X POST -H 'X-HomeOS: 1' -d '["../x"]' $U/api/have) $(code -X POST -H 'X-HomeOS: 1' -d '{"a":1}' $U/api/have)" "400 400"
ok "original is byte for byte the same" "$(curl -s -m 20 $U/original/$A | shasum | cut -d' ' -f1)" "$(shasum < "$T/1.png" | cut -d' ' -f1)"
for _ in $(seq 40); do [ "$(code $U/view/$A)" = 200 ] && break; sleep 1; done
ok "thumbnail" "$(code $U/thumb/$A)" 200; ok "full view" "$(code $U/view/$A)" 200; ok "full size" "$(code $U/full/$A)" 200
docker compose exec -T immich ffmpeg -loglevel error -f lavfi -i testsrc=duration=2:size=320x240 -pix_fmt yuv420p -f mp4 -movflags frag_keyframe+empty_moov - > "$T/v.mp4"
V=$(put "$T/v.mp4" clip.mp4 1796119300000 | field id)
ok "video plays from any point" "$(code -H 'Range: bytes=0-99' $U/video/$V)" 206
for _ in $(seq 30); do L=$(curl -s -m 20 $U/api/photos | python3 -c 'import json,sys;print(next(a["seconds"] for a in json.load(sys.stdin)["items"] if a["video"]))'); [ "$L" != None ] && break; sleep 1; done
ok "video length in seconds" "${L%.*}" 2
curl -s -m 20 -X POST -H 'X-HomeOS: 1' $U/api/delete/$A >/dev/null; ok "delete" "$(count)" 2
ok "a deleted photo still counts, so the phone won't send it again" "$(have "[\"$S1\"]" | grep -c "$A")" 1
curl -s -m 20 -X POST -H 'X-HomeOS: 1' $U/api/restore/$A >/dev/null; ok "undo" "$(count)" 3
ok "a file that isn't a photo is refused" "$(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/bad.xyz" "$U/api/upload?name=bad.xyz&at=1")" 415
ok "an empty file is refused" "$(code -X POST -H 'X-HomeOS: 1' --data-binary @"$T/empty.png" "$U/api/upload?name=e.png&at=1")" 400
# A 900 GB upload is refused before any of it is sent.
ok "an upload that won't fit is refused" "$(python3 - "$PORT" <<'P'
import http.client, sys
c = http.client.HTTPConnection("localhost", int(sys.argv[1]), timeout=20)
c.putrequest("POST", "/api/upload?name=big.jpg&at=1796119200000"); c.putheader("X-HomeOS", "1"); c.putheader("Content-Length", str(900 * 10**9)); c.endheaders()
print(c.getresponse().status)
P
)" 507
# A 60 MB video in two pieces, the second one sent twice, as after a dropped connection.
python3 -c 'import os,sys;d=open(sys.argv[1]+"/v.mp4","rb").read();n=60*10**6-len(d);open(sys.argv[1]+"/big.mp4","wb").write(d+n.to_bytes(4,"big")+b"free"+os.urandom(n-8))' "$T"
P=11111111-2222-4333-8444-555555555555
piece() { tail -c +$(($1 + 1)) "$T/big.mp4" | head -c "$2" | curl -s -m 20 -o /dev/null -w '%{http_code}' -X POST -H 'X-HomeOS: 1' --data-binary @- "$U/api/part?parts=$P&from=$1"; }
ok "a big file arrives in pieces" "$(piece 0 40000000) $(piece 40000000 9000) $(piece 40000000 20000000)" "200 200 200"
B=$(curl -s -m 30 -X POST -H 'X-HomeOS: 1' "$U/api/upload?name=big.mp4&at=1796119200000&parts=$P" | field id)
ok "and is put back together exactly" "$(curl -s -m 30 $U/original/$B | shasum)" "$(shasum < "$T/big.mp4")"
ok "a missing piece is noticed" "$(piece 90000000 1)" 409
curl -s -m 20 -X POST -H 'X-HomeOS: 1' $U/api/delete/$B >/dev/null
# The search over all apps. The photo was taken at 23:30 in Paris.
find() { curl -s -m 20 -G --data-urlencode "q=$1" $U/api/find; }
hits() { find "$1" | python3 -c 'import json,sys;print("|".join(h[sys.argv[1]] for h in json.load(sys.stdin)))' "${2:-from}"; }
docker compose exec -T immich sh -c 'ffmpeg -loglevel error -f lavfi -i testsrc=duration=1:size=640x480 -frames:v 1 /tmp/a.jpg && perl /usr/src/app/server/node_modules/.pnpm/node_modules/exiftool-vendored.pl/bin/exiftool -q -overwrite_original -codedcharacterset=utf8 \
  -GPSLatitude=48.8566 -GPSLatitudeRef=N -GPSLongitude=2.3522 -GPSLongitudeRef=E -DateTimeOriginal="2025:07:05 23:30:00" -Make=Canon -Model="EOS 5D" -ImageDescription="Été à la \"plage\", l'\''eau <b>100%</b> 🏖" /tmp/a.jpg && cat /tmp/a.jpg' > "$T/a.jpg"
F=$(put "$T/a.jpg" 'IMG_7*c.jpg' 1751754600000 | field id)
for n in 0 1 2 3 4 5 6 7 8; do put "$T/many$n.png" many$n.png $((1720180800000 + n * 864000000)) >/dev/null; done   # 5 July 2024, and every ten days
for _ in $(seq 60); do [ "$(hits canon open)" = "#$F" ] && [ "$(hits 'many 2024' | tr '|' '\n' | wc -l | tr -d ' ')" = 8 ] && break; sleep 1; done
ok "search: everything about one photo" "$(find canon)" "$(python3 - "$F" <<'P'
import json, sys
about = "Été à la \"plage\", l'eau <b>100%</b> 🏖 · IMG_7*c.jpg"
print(json.dumps([{"title": "France, 5 July 2025", "from": about, "kind": "Photo", "at": 1751751000, "picture": "thumb/" + sys.argv[1], "open": "#" + sys.argv[1]}]))
P
)"
for q in france 'FRANCE  july 2025' '2025-07-05' 'ete A LA' 'eos canon' 'france, 5 july' '100%' '_7' '"plage"' "l'eau" '7*c' '🏖' 'photo plage'; do ok "search: finds it by $q" "$(hits "$q" open)" "#$F"; done
for q in 'france 2024' '%' '_' "'" '"' '*' '🏖🏖' '.*' 'canon nothing'; do case $q in %|_|\'|\"|\*) want="#$F";; *) want=;; esac; ok "search: nothing else by $q" "$(hits "$q" open)" "$want"; done
ok "search: a backslash is only a character" "$(find '\')" "[]"
ok "search: without its accent" "$(hits 'cafe holi')" "Holiday café.png"
ok "search: a video" "$(hits clip kind) $(hits 'video december 2026')" "Video clip.mp4"
ok "search: nothing asked" "$(find '') $(find '   ') $(find ,) $(curl -s -m 20 $U/api/find)" "[] [] [] []"
ok "search: only the first 100 characters count" "$(hits "canon$(printf '%95s' '')zzz" open)" "#$F"
ok "search: eight at most, the newest first" "$(hits many | cut -c1-19) $(hits many | tr '|' '\n' | wc -l | tr -d ' ')" "many8.png|many7.png 8"
ok "search: 5 July before 15 and 25 July" "$(hits '5 july 2024')" "many0.png|many2.png|many1.png"
curl -s -m 20 -X POST -H 'X-HomeOS: 1' $U/api/delete/$F >/dev/null; ok "search: not what is in the bin" "$(find canon) $(code $U/api/photo/$F) $(code $U/api/photo/$P)" "[] 404 404"
curl -s -m 20 -X POST -H 'X-HomeOS: 1' $U/api/restore/$F >/dev/null; ok "search: and back from it" "$(hits canon open) $(code $U/api/photo/$F)" "#$F 200"
ok "search: what it finds can be seen" "$(code "$U/$(find canon | python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["picture"])')")" 200
tool() { curl -s -m 20 -X POST ${3:+-H "$3"} -H 'MCP-Protocol-Version: 2026-07-28' -H "Mcp-Method: $1" -H 'Mcp-Name: find' -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$1\",\"params\":{\"name\":\"find\",\"arguments\":{\"words\":\"$2\"},\"_meta\":{\"io.modelcontextprotocol/protocolVersion\":\"2026-07-28\",\"io.modelcontextprotocol/clientCapabilities\":{}}}}" $U/mcp; }
ok "the assistant can look, and gets whole addresses" "$(tool tools/list '' 'X-HomeOS: 1' | grep -c '"readOnlyHint": true') $(tool tools/call holiday 'X-HomeOS: 1' | python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; i=json.loads(r["content"][0]["text"])[0]; print(i["kind"], i["open"].split("#")[0])')" "1 Photo ${BASE_PATH:-}/"
ok "but only from the site" "$(tool tools/list '' | grep -c 'Not available')" 1
ok "search: only on this machine" "$(code -H 'Host: evil.example' "$U/api/find?q=canon") $(code -H 'Host: evil.example' $U/api/photo/$F)" "403 403"
# A live photo: a photo and a short video that belong together. Only the photo is in the grid, and it knows its video.
docker compose exec -T immich ffmpeg -loglevel error -f lavfi -i testsrc=duration=2:size=640x480:rate=24 -pix_fmt yuv420p -f mp4 -movflags frag_keyframe+empty_moov - > "$T/half.mp4"
docker compose exec -T immich ffmpeg -loglevel error -f lavfi -i testsrc=duration=1:size=640x480 -frames:v 1 -f image2pipe -c:v mjpeg - > "$T/still.jpg"
N=$(count); LP=$(put "$T/still.jpg" live.jpg 1690000000000 | field id); LV=$(put "$T/half.mp4" live.mov 1690000000000 | field id)
for _ in $(seq 40); do [ "$(code $U/view/$LP)" = 200 ] && break; sleep 1; done
docker compose exec -T app python - "$LP" "$LV" <<'P'
import json, sys, urllib.request
def ask(method, path, body, **headers):
    return json.load(urllib.request.urlopen(urllib.request.Request("http://immich:2283/api" + path, json.dumps(body).encode(), {"Content-Type": "application/json", **headers}, method=method)))
me = json.load(open("/state/engine.json"))
token = ask("POST", "/auth/login", {"email": me["email"], "password": me["password"]})["accessToken"]
ask("PUT", "/assets/" + sys.argv[1], {"livePhotoVideoId": sys.argv[2]}, Authorization="Bearer " + token)
P
ok "live photo: one more in the grid, not two" "$(count)" $((N + 1))
ok "live photo: it knows its moving half" "$(curl -s -m 20 $U/api/photo/$LP | field live) $(curl -s -m 20 $U/api/photo/$A | field live)" "$LV None"
ok "live photo: which plays" "$(code -H 'Range: bytes=0-99' $U/video/$LV)" 206
# What is in a photo, and people. The photos are drawings, so there is nobody to find. The first time, the models have to be fetched.
looks() { curl -s -m 60 -G --data-urlencode "q=$1" $U/api/photos | python3 -c 'import json,sys;print(len(json.load(sys.stdin).get("items",[])))'; }
for _ in $(seq 60); do [ "$(looks 'colourful stripes')" -gt 0 ] 2>/dev/null && break; sleep 2; done
ok "photos can be found by what is in them" "$([ "$(looks 'colourful stripes')" -gt 0 ] && echo yes)" yes
ok "nobody is found where nobody is" "$(curl -s -m 20 $U/api/people)" "[]"
ok "someone unknown has no photos, face or name" "$(curl -s -m 20 "$U/api/photos?person=$P" | grep -c '"items": \[\]') $(code $U/face/$P) $(code -X POST -H 'X-HomeOS: 1' -d '{"name":"x"}' $U/api/person/$P) $(code -X POST -H 'X-HomeOS: 1' -d '{}' $U/api/person/$P)" "1 404 502 400"
# Status. Each part as name:state, once the queues have run dry.
state() { curl -s -m 20 $U/api/status | python3 -c 'import json,sys;print(" ".join(p["name"]+":"+p["state"] for p in json.load(sys.stdin)["parts"]))'; }
for _ in $(seq 90); do [ "$(state)" = "Library:ok Previews:ok Videos:ok Search:ok Faces:ok Space:ok" ] && break; sleep 2; done
ok "status: everything done" "$(state)" "Library:ok Previews:ok Videos:ok Search:ok Faces:ok Space:ok"
sql() { docker compose exec -T db psql -U postgres -qAt immich -c "$1" >/dev/null; }
docker compose stop -t 2 eyes >/dev/null 2>&1; sql "DELETE FROM smart_search"; sleep 4
ok "status: nobody is looking, with work to do" "$(curl -s -m 20 $U/api/status | grep -c '"Search", "state": "bad", "text": "Stopped: the part')" 1
docker compose start eyes >/dev/null 2>&1
for _ in $(seq 60); do [ "$(state)" = "Library:ok Previews:ok Videos:ok Search:ok Faces:ok Space:ok" ] && break; sleep 2; done
ok "status: it catches up by itself" "$(state)" "Library:ok Previews:ok Videos:ok Search:ok Faces:ok Space:ok"
docker compose pause immich >/dev/null 2>&1; docker compose pause db >/dev/null 2>&1; docker compose unpause immich >/dev/null 2>&1; sleep 4
ok "status: a stuck database is told, not waited for" "$(curl -s -m 150 $U/api/status | grep -c 'Photo engine", "state": "bad')" 1
docker compose unpause db >/dev/null 2>&1; sleep 4
ok "status: and fine again" "$(state)" "Library:ok Previews:ok Videos:ok Search:ok Faces:ok Space:ok"
ok "other sites can't name anyone" "$(code -X POST -d '{"name":"x"}' $U/api/person/$P)" 403
if node -e 'require(process.env.PLAYWRIGHT || "playwright")' 2>/dev/null; then node test-page.js $U/ $F $A $V $LP || bad=1; else echo "The page was NOT checked: node or Playwright is missing"; fi
ok "other sites can't change anything" "$(code -X POST $U/api/delete/$A)" 403
ok "only opens on this machine" "$(code -H 'Host: evil.example' $U/api/photos)" 403
docker compose restart app >/dev/null 2>&1; up
ok "photos survive a restart" "$(count)" 14
ok "and can be found at once" "$(hits canon open)" "#$F"
[ $bad = 0 ] || docker compose logs --tail 15 app
exit $bad
