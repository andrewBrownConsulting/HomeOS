#!/bin/sh
# Proves a backup can be restored: fills a throwaway library, backs it up, destroys it, restores it on a blank one.
# Pauses the real app meanwhile (not enough memory here for two) and never touches its data.
cd "$(dirname "$0")/.." || exit 1
docker compose stop -t 5 >/dev/null 2>&1
export COMPOSE_PROJECT_NAME=homeos-photos-restore PORT=36001
U=http://localhost:$PORT D=homeos-photos-restore R=homeos-photos-restore-repo T=$(mktemp -d) bad=0
clean() {
	docker compose down -v -t 3 >/dev/null 2>&1; docker volume rm $R >/dev/null 2>&1; rm -r "$T"
	unset COMPOSE_PROJECT_NAME PORT; docker compose up -d >/dev/null 2>&1
}
trap clean EXIT
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: got '$2', want '$3'"; bad=1; fi; }
up() { for _ in $(seq 70); do curl -sf -m 3 $U/api/photos >/dev/null && return; sleep 1; done; echo "FAIL never started"; docker compose logs --tail 15 app immich; exit 1; }
backup() {
	docker run --rm --network ${D}_default -v ${D}_library:/data/library -v ${D}_state:/data/state -v $R:/repo -v ${R}:/status \
		-e RESTIC_REPOSITORY=/repo/restic -e RESTIC_PASSWORD="${PASS:-throwaway}" homeos-photos-backup "$1"
}
names() { curl -s -m 10 $U/api/photos | python3 -c 'import json,sys;print(*[i["name"] for i in json.load(sys.stdin)["items"]])'; }
docker compose up -d >/dev/null 2>&1; up
python3 - "$T" <<'P'
import struct, sys, zlib
rows = b"".join(b"\0" + bytes(v for x in range(500) for v in (x % 256, y % 256, 90)) for y in range(400))
c = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
open(sys.argv[1] + "/a.png", "wb").write(b"\x89PNG\r\n\x1a\n" + c(b"IHDR", struct.pack(">IIBBBBB", 500, 400, 8, 2, 0, 0, 0)) + c(b"IDAT", zlib.compress(rows)) + c(b"IEND", b""))
P
A=$(curl -s -m 20 -X POST -H 'X-HomeOS: 1' --data-binary "@$T/a.png" "$U/api/upload?name=wedding.png&at=1796119200000" | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
ok "photo uploaded" "$(names)" wedding.png
backup now > "$T/log" 2>&1; ok "backup" "$?" 0; tail -1 "$T/log"
(PASS=wrong; backup now) > "$T/log2" 2>&1; [ $? -ne 0 ]; ok "a failed backup is reported as failed" "$?" 0
backup restore > "$T/log3" 2>&1; ok "restore refuses to overwrite a library" "$?" 1
docker compose down -v -t 3 >/dev/null 2>&1
ok "original library destroyed" "$(docker volume ls -q | grep -c ${D}_)" 0
docker compose create >/dev/null 2>&1; docker compose up -d --wait db >/dev/null 2>&1
backup restore > "$T/log4" 2>&1; ok "restore" "$?" 0; tail -3 "$T/log4"
docker compose up -d >/dev/null 2>&1; up
ok "photo is back in the library" "$(names)" wedding.png
ok "and is byte for byte the same" "$(curl -s -m 10 $U/original/$A | shasum | cut -d' ' -f1)" "$(shasum < "$T/a.png" | cut -d' ' -f1)"
exit $bad
