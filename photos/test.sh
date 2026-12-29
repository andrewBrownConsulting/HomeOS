#!/bin/sh
# Pauses the real app (two engines need too much memory), checks a throwaway library, deletes only that, then resumes.
cd "$(dirname "$0")" || exit 1
docker compose stop -t 5 >/dev/null 2>&1
export COMPOSE_PROJECT_NAME=homeos-photos-test PORT=${TEST_PORT:-36000}
U=http://localhost:$PORT${BASE_PATH:-} T=$(mktemp -d) bad=0
trap 'docker compose down -v -t 3 >/dev/null 2>&1; rm -r "$T"; unset COMPOSE_PROJECT_NAME PORT; docker compose up -d >/dev/null 2>&1' EXIT
docker compose up -d --build --quiet-pull >/dev/null 2>&1
up() { for _ in $(seq 60); do curl -sf -m 3 $U/api/photos >/dev/null && return; sleep 1; done; echo "FAIL never started"; docker compose logs --tail 15 app immich; exit 1; }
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
ok "other sites can't change anything" "$(code -X POST $U/api/delete/$A)" 403
ok "only opens on this machine" "$(code -H 'Host: evil.example' $U/api/photos)" 403
docker compose restart app >/dev/null 2>&1; up
ok "photos survive a restart" "$(count)" 3
[ $bad = 0 ] || docker compose logs --tail 15 app
exit $bad
