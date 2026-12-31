#!/bin/sh
# Proves the whole thing on a throwaway server: a container with the real server's Ubuntu, systemd and Docker, set up by the
# real setup.sh over SSH, and a second one as the Storage Box. Your own containers and server/private are never touched.
# Needs Docker, which must be able to see TMPDIR (with Colima: TMPDIR="$HOME/.cache" server/test.sh). Cannot prove: the Cloudflare login itself, and (on some computers) that memory limits bite.
# Runs its five parts at the same time, each on servers of its own. For one part: server/test.sh settings | running | connection | backup | restore
cd "$(dirname "$0")" || exit 1
I=homeos-server-test T=$(mktemp -d "${TMPDIR:-/tmp}/homeos.XXXXXX") bad=0
F=cloudflare/cloudflared:2026.12.2
if [ $# = 0 ]; then
	docker build -q --network host --build-arg HTTPS_PROXY --build-arg HTTP_PROXY -t $I test >/dev/null || { echo "FAIL the stand-in server didn't build"; exit 1; }
	for i in $F restic/restic:0.20.0 python:3.13-alpine postgres:17-alpine; do docker image inspect $i >/dev/null 2>&1 || docker pull -q $i >/dev/null || exit 1; done
	docker save -o "$T/images.tar" $F restic/restic:0.20.0 python:3.13-alpine postgres:17-alpine
	for part in settings running connection backup restore; do { IMAGES="$T/images.tar" ./test.sh $part > "$T/$part" 2>&1; echo $? > "$T/$part.code"; } & done
	wait
	for part in settings running connection backup restore; do cat "$T/$part"; [ "$(cat "$T/$part.code")" = 0 ] || bad=1; done
	rm -rf "$T"
	[ $bad = 0 ] && echo "ALL PASSED" || echo "SOMETHING FAILED"
	exit $bad
fi
PART=$1 N=$I-$1
trap 'docker rm -fv $N $N-box >/dev/null 2>&1; docker network rm $N >/dev/null 2>&1; rm -rf "$T"' EXIT
ok() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: got '$2', want '$3'"; bad=1; fi; }
has() { case "$2" in *"$3"*) echo "PASS $1" ;; *) echo "FAIL $1: '$3' isn't in: $(echo "$2" | tail -15)"; bad=1 ;; esac; }
on() { docker exec -i $N sh -c "$1" 2>&1; }
homeos() { on "/root/homeos/server/homeos $*"; }
die() { echo "FAIL $1"; exit 1; }
echo "--- $PART"

if [ "$PART" = settings ]; then
	python3 test/settings.py "$T/config.yml" || bad=1
	chmod 755 "$T"
	rule() { docker run --rm -v "$T/config.yml:/c.yml:ro" $F tunnel --config /c.yml ingress "$@" 2>&1; }
	has "cloudflared accepts the generated file" "$(rule validate)" OK
	has "it sends alpha to alpha" "$(rule rule https://alpha.example.com/x)" http://homeos-alpha:8000
	has "it answers an unknown hostname with 404" "$(rule rule https://else.example.com/)" http_status:404
	exit $bad
fi

# A blank server and a Storage Box.
docker rm -fv $N $N-box >/dev/null 2>&1; docker network rm $N >/dev/null 2>&1
docker network create $N >/dev/null
docker run -d --name $N-box --network $N $I sh -c 'ssh-keygen -A >/dev/null; exec /usr/sbin/sshd -D -p 22 -p 23' >/dev/null
docker run -d --name $N --network $N -p 127.0.0.1::22 --privileged --cgroupns private --tmpfs /run --tmpfs /tmp \
	-v /var/lib/docker -v /var/lib/containerd -v /srv -v /mnt $I >/dev/null || die "the stand-in server didn't start"
for _ in $(seq 60); do on "docker info" >/dev/null && break; sleep 1; done
docker exec -i $N docker load < "${IMAGES:?run server/test.sh without a part first, or set IMAGES}" >/dev/null || die "no images on the stand-in server"
IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $N-box)
ssh-keygen -q -t ed25519 -N "" -f "$T/key"
on "umask 077; cat > /root/.ssh/authorized_keys" < "$T/key.pub"
cat > "$T/ssh" <<S
Host test-server
	HostName 127.0.0.1
	User root
	IdentitiesOnly yes
	Port $(docker port $N 22 | sed 's/.*://')
	IdentityFile $T/key
	StrictHostKeyChecking no
	UserKnownHostsFile /dev/null
	LogLevel ERROR
S
# A copy with its own private files, so that real ones are never used.
mkdir "$T/server" && cp -R homeos setup.sh ./*.service ./*.timer test "$T/server/" && mkdir "$T/server/private"
python3 - "$T/server/private" "$IP" <<'P'
import json, sys
apps = {n: {"host": n + ".example.com", "access_tag": c * 64, "memory": "200M", "folder": "server/test/" + n} for n, c in (("alpha", "a"), ("beta", "b"))}
tunnel = "11111111-2222-4333-8444-555555555555"
def put(name, text): open(f"{sys.argv[1]}/{name}", "w").write(text)
put("settings.json", json.dumps({"tunnel": tunnel, "team": "team", "box": "box@" + sys.argv[2], "apps": apps}))
put("credentials.json", json.dumps({"AccountTag": "0" * 32, "TunnelID": tunnel, "TunnelSecret": "A" * 43 + "="}))
put("backup.env", f"RESTIC_REPOSITORY=sftp:box@{sys.argv[2]}:backups\nRESTIC_PASSWORD=throwaway-throwaway-throwaway\n")
P
setup() { SSH="ssh -F $T/ssh" "$T/server/setup.sh" test-server 2>&1; }

if [ "$PART" = running ]; then
mv "$T/server/private/settings.json" "$T/good.json"
sed 's/"access_tag": "a*", //' "$T/good.json" > "$T/server/private/settings.json"
R=$(setup); ok "setup refuses an app with no login tag" "$?" 1; has "and says so" "$R" "alpha: REFUSED"
ok "before touching the server" "$(on 'ls /root/homeos')" "ls: cannot access '/root/homeos': No such file or directory"
mv "$T/good.json" "$T/server/private/settings.json"
fi
R=$(setup); ok "the first run stops to ask for the box's key" "$?" 1; has "and shows it" "$R" "ssh-ed25519"
on "cat /root/backup-ssh/key.pub" | docker exec -i $N-box sh -c 'umask 022; cat > /home/box/.ssh/authorized_keys'
R=$(setup); ok "setup" "$?" 0; [ $bad = 0 ] || { echo "$R" | tail -30; on "journalctl -u homeos-box --no-pager | tail -20"; exit 1; }
saved() { on "cat /var/lib/homeos/status/$1/last-backup"; }
for _ in $(seq 90); do [ "$(on 'ls /var/lib/homeos/status/*/last-backup' | grep -c ^/var)" = 2 ] && break; sleep 1; done
ok "the first backup runs by itself" "$(on 'ls /var/lib/homeos/status/*/last-backup' | grep -c ^/var)" 2

ids() { on "docker ps --no-trunc -q --filter label=com.docker.compose.project=homeos-$1 | sort | xargs docker inspect -f '{{.Id}} {{.State.StartedAt}}'"; }
web() { on "docker exec homeos-$1-web-1 python -c '
import sys, urllib.request, urllib.error
try: print(urllib.request.urlopen(urllib.request.Request(\"http://$2:${4:-8000}/\", headers={\"Host\": \"$3\"}), timeout=3).status)
except urllib.error.HTTPError as e: print(e.code)
except OSError: print(\"no way there\")'"; }
if [ "$PART" = running ]; then
A=$(ids alpha) B=$(ids beta)
R=$(setup); ok "setup can run again" "$?" 0; ok "and restarts nothing" "$(ids alpha) $(ids beta)" "$A $B"
ok "no app has an open port" "$(on "docker ps --format '{{.Ports}}' | grep -c -e '->'")" 0
ok "an app knows its own hostname" "$(web alpha homeos-alpha alpha.example.com) $(web alpha homeos-alpha evil.example)" "200 403"
ok "one app can't reach another" "$(web alpha homeos-beta beta.example.com)" "no way there"
ok "the tunnel can only be read by the tunnel" "$(on "stat -c '%u %a' /root/homeos/server/private/made/tunnel/credentials.json")" "65532 400"
ok "memory limit set for the whole app" "$(on 'systemctl show -P MemoryMax homeos-alpha.slice; cat /proc/$(docker inspect -f "{{.State.Pid}}" homeos-alpha-web-1)/cgroup | grep -c homeos-alpha.slice' | xargs)" "209715200 1"
ok "and it can't fill the swap" "$(on 'systemctl show -P MemorySwapMax homeos-alpha.slice')" 536870912
ok "an app can't look into the tunnel" "$(web alpha tunnel x 20241)" "no way there"
for _ in $(seq 20); do on 'test -s /var/lib/homeos/status/box.json' && break; sleep 1; done
ok "how full the box is gets noted, where the front page may read it" "$(on 'python3 -c "import json;b=json.load(open(\"/var/lib/homeos/status/box.json\"));print(0 < b[\"used\"] < b[\"total\"])"; stat -c %a /var/lib/homeos/status/box.json' | xargs)" "True 644"
ok "backups are planned for tonight" "$(on 'systemctl is-active homeos-backup.timer')" active
# The Claude service joins, which alpha uses and beta doesn't.
mkdir "$T/claude" && cp ../claude/server.py ../claude/Dockerfile ../claude/compose.yaml ../claude/homeos.json "$T/claude/"
sed 's/}$/, "claude": true}/' test/alpha/homeos.json > "$T/server/test/alpha/homeos.json"
cp "$T/server/private/settings.json" "$T/good.json"
python3 - "$T/server/private/settings.json" <<'P'
import json, sys
s = json.load(open(sys.argv[1]))
s["apps"]["claude"] = {"host": "claude.example.com", "access_tag": "c" * 64, "memory": "96M", "folder": "claude"}
json.dump(s, open(sys.argv[1], "w"))
P
R=$(setup); ok "the Claude service joins" "$?" 0; [ $bad = 0 ] || echo "$R" | tail -20
about() { on "docker exec homeos-$1-web-1 python -c '
import json, os, sys, urllib.request, urllib.error
try: print(json.load(urllib.request.urlopen(urllib.request.Request(\"http://claude:4100/about\", headers={\"x-api-key\": os.environ.get(\"ANTHROPIC_API_KEY\", \"\")}), timeout=3))[\"set\"])
except urllib.error.HTTPError as e: print(e.code)
except OSError: print(\"no way there\")'"; }
ok "the app that uses it gets there with its pass, the other doesn't" "$(about alpha) $(about beta)" "False no way there"
ok "no app gets to where the key is saved" "$(web alpha claude claude.example.com 4000) $(web alpha claude homeos-claude 4000) $(web beta homeos-claude claude.example.com 4000)" "403 403 no way there"
ok "the apps still can't reach each other" "$(web alpha homeos-beta beta.example.com) $(web beta homeos-alpha alpha.example.com)" "no way there no way there"
sed 's/}$/, "asks": ["beta"]}/' test/alpha/homeos.json > "$T/server/test/alpha/homeos.json"; R=$(setup)
ok "an app that brings things to another gets there by its ordinary door" "$(web alpha homeos-beta beta.example.com) $(web alpha homeos-beta evil.example) $(on "docker exec homeos-alpha-web-1 printenv BETA_URL BETA_HOST" | xargs)" "200 403 http://homeos-beta:8000 beta.example.com"
sed 's/}$/, "claude": true}/' test/alpha/homeos.json > "$T/server/test/alpha/homeos.json"; R=$(setup)
PASSES=$(on "cat /root/homeos/server/private/made/claude-passes.json"); A=$(ids alpha) C=$(ids claude)
R=$(setup); ok "the pass stays, and nothing restarts" "$(on "cat /root/homeos/server/private/made/claude-passes.json") $(ids alpha) $(ids claude)" "$PASSES $A $C"
ok "and only root can read it" "$(on "stat -c '%u %a' /root/homeos/server/private/made/claude-passes.json")" "0 600"
cp "$T/good.json" "$T/server/private/settings.json"; cp test/alpha/homeos.json "$T/server/test/alpha/"; on "docker rm -f homeos-claude-claude-1" >/dev/null; R=$(setup); ok "and it can leave again" "$?" 0; A=$(ids alpha)

sed 's/^\(.*\)if self.headers.get("Host").*else 403)/\1)/' test/beta/app.py > "$T/server/test/beta/app.py"
sed 's/"beta-state:\/state"/"beta-state:\/state", ".\/homeos.json:\/changed:ro"/' test/beta/compose.yaml > "$T/server/test/beta/compose.yaml"
R=$(setup); has "an app that answers to any hostname is stopped" "$R" "beta: stopped, because it answers to any hostname"
ok "while the other keeps running" "$(ids alpha)" "$A"
cp test/beta/app.py "$T/server/test/beta/"; B=$(ids beta)
sed 's/^  web:/  web:\n    network_mode: host/' test/beta/compose.yaml > "$T/server/test/beta/compose.yaml"
on "docker rm -f homeos-server-tunnel-1" >/dev/null; R=$(setup); has "an app with a dangerous compose file is refused" "$R" "beta: web in compose.yaml can't have network_mode"
ok "the others and the tunnel still start" "$(ids alpha) $(on "docker ps -q --filter name=homeos-server-tunnel-1 | wc -l")" "$A 1"
cp test/beta/compose.yaml "$T/server/test/beta/"; R=$(setup); ok "and starts once it is mended" "$?" 0
mkdir -p "$T/photos/server" "$T/bin" && cp ../photos/server/setup.sh "$T/photos/server/" && printf '#!/bin/sh\nexec %s -F "%s" "$@"\n' "$(command -v ssh)" "$T/ssh" > "$T/bin/ssh" && chmod +x "$T/bin/ssh"
has "the photo app's old setup refuses to run here" "$(PATH="$T/bin:$PATH" "$T/photos/server/setup.sh" test-server 2>&1)" "now runs on the shared server"
exit $bad
fi

if [ "$PART" = connection ]; then
on "mkdir /srv/alpha/books && touch /srv/alpha/books/a.epub"
A=$(ids alpha); docker exec $N-box sh -c "pkill -u box sshd"; sleep 2
for _ in $(seq 20); do [ "$(on 'docker exec homeos-alpha-web-1 ls /files/books')" = a.epub ] && break; sleep 1; done
ok "a dropped connection comes back by itself" "$(on 'docker exec homeos-alpha-web-1 ls /files/books') $(ids alpha)" "a.epub $A"
on "pkill -9 sshfs"; sleep 6
for _ in $(seq 40); do [ "$(on 'docker exec homeos-alpha-web-1 ls /files/books')" = a.epub ] && [ "$(on 'systemctl is-active homeos-box')" = active ] && break; sleep 1; done
ok "so does a crashed one" "$(on 'docker exec homeos-alpha-web-1 ls /files/books')" a.epub
# Two more containers of alpha's use the box. It stays away while one ends, so Docker can't start it again. The other was stopped on purpose.
state() { on "docker inspect -f '{{.State.Status}}' $1"; }
for c in ended stopped; do on "docker run -d --name $c --restart unless-stopped --label com.docker.compose.project=homeos-alpha --mount type=bind,source=/srv/alpha/books,target=/books python:3.13-alpine sleep 9999" >/dev/null; done
on "docker stop -t 0 stopped; iptables -I OUTPUT -d $IP -j REJECT; pkill -9 sshfs; sleep 1; kill -9 \$(docker inspect -f '{{.State.Pid}}' ended)" >/dev/null
for _ in $(seq 20); do [ "$(state ended)" = exited ] && break; sleep 1; done
ok "an app that ended without its files can't start" "$(state ended)" exited
on "iptables -D OUTPUT -d $IP -j REJECT"
for _ in $(seq 60); do [ "$(state ended)" = running ] && break; sleep 1; done
ok "until the box is back, but one stopped on purpose is left alone" "$(on 'docker exec ended ls /books') $(state stopped)" "a.epub exited"
on "docker rm -f ended stopped" >/dev/null
docker restart $N >/dev/null
for _ in $(seq 60); do [ "$(web alpha homeos-alpha alpha.example.com) $(web beta homeos-beta beta.example.com)" = "200 200" ] && break; sleep 1; done
ok "everything returns after a server restart" "$(web alpha homeos-alpha alpha.example.com) $(web beta homeos-beta beta.example.com) $(on 'docker exec homeos-alpha-web-1 ls /files/books')" "200 200 a.epub"
exit $bad
fi

# Saving.
on 'cd /srv/alpha && mkdir -p books "odd name [1]" cache && head -c 3000000 /dev/urandom > books/a.epub && echo hi > "odd name [1]/é *.txt" && echo x > cache/big && echo x > cache/.keep
	V=$(docker volume inspect -f "{{.Mountpoint}}" homeos-alpha_state) && cd $V && mkdir sub && head -c 200000 /dev/urandom > sub/blob && chown -R 1234:1234 sub && chmod 640 sub/blob
	head -c 500000 /dev/urandom > /srv/beta/b.bin; cd $(docker volume inspect -f "{{.Mountpoint}}" homeos-beta_beta-state) && echo beta > note
	docker exec homeos-beta-web-1 python -c "import sqlite3; d = sqlite3.connect(\"/state/notes.db\"); d.execute(\"INSERT INTO notes (body) VALUES (?)\", [\"keep me\"]); d.commit()"
	docker exec homeos-beta-db-1 psql -qU postgres beta -c "CREATE TABLE t AS SELECT g AS id, md5(g::text) AS body FROM generate_series(1, 5000) g"'
# Every file with its owner, permissions and checksum. On the box, owners always read as root.
files() { on "cd /srv/$1 && find . -type f ! -path './cache/big' -exec stat -c '%n %u %g %a %s %Y' {} + -exec sha256sum {} + | sort
	cd \$(docker volume inspect -f '{{.Mountpoint}}' homeos-$1_$2) && find . -type d -exec stat -c '%n %u %g %a' {} + | sort && find . -type f ! -name 'notes.db*' -exec stat -c '%n %u %g %a %s %Y' {} + -exec sha256sum {} + | sort"; }
rows() { on "docker exec homeos-alpha-web-1 python -c '
import hashlib, sqlite3
db = sqlite3.connect(\"/state/notes.db\")
print(db.execute(\"PRAGMA integrity_check\").fetchone()[0], hashlib.sha256(repr(db.execute(\"SELECT * FROM notes WHERE id <= $1\").fetchall()).encode()).hexdigest())'"; }
note() { on "docker exec homeos-beta-web-1 python -c '
import sqlite3
print(sqlite3.connect(\"/state/notes.db\").execute(\"SELECT count(*) FROM notes WHERE body = ?\", [\"keep me\"]).fetchone()[0])'"; }
table() { on 'docker exec homeos-beta-db-1 psql -qAtU postgres beta -c "SELECT count(*), md5(string_agg(id || body, chr(10) ORDER BY id)) FROM t"'; }
snapshots() { homeos restic snapshots --json --host "$1" 2>/dev/null | python3 -c 'import json,sys; print(*[s["id"][:8] + s["tags"][0] for s in json.loads([l for l in sys.stdin if l.startswith("[")][0] )])'; }
MAX=$(on "docker exec homeos-alpha-web-1 python -c 'import sqlite3; print(sqlite3.connect(\"/state/notes.db\").execute(\"SELECT max(id) FROM notes\").fetchone()[0])'")
FA=$(files alpha state) FB=$(files beta beta-state) RA=$(rows "$MAX") TB=$(table)
has "alpha's database has something in it" "$RA" "ok "; has "and so has beta's" "$TB" "5000|"; ok "and its SQLite one" "$(note)" 1
# What the live photo app leaves behind in the same backup storage must survive.
homeos restic backup --host photos /etc/hostname >/dev/null
R=$(homeos backup); ok "backup" "$?" 0; [ $bad = 0 ] || echo "$R" | tail -40
SA=$(snapshots homeos-alpha) SB=$(snapshots homeos-beta) WA=$(saved alpha); sleep 1

if [ "$PART" = backup ]; then
on "umount -l /srv/alpha"
ok "without the box, nothing can land in the folder" "$(on 'touch /srv/alpha/x' | grep -c 'cannot touch')" 1
R=$(homeos backup); ok "a missing files folder stops the backup" "$?" 1; has "and says so" "$R" "alpha: the files folder isn't there"
ok "alpha has no new copy, and doesn't claim one" "$(snapshots homeos-alpha) $(saved alpha)" "$SA $WA"
[ "$(snapshots homeos-beta)" != "$SB" ]; ok "beta was still saved" "$?" 0
# Docker started alpha on the empty folder, and only then the box came.
on "docker restart homeos-alpha-web-1 && mount --bind /mnt/homeos-box/alpha /srv/alpha" >/dev/null
R=$(homeos reattach); has "an app that started before its files is restarted" "$R" "alpha: restarted"
ok "but only once" "$(homeos reattach)" ""
ok "alpha sees them" "$(on "docker exec homeos-alpha-web-1 ls /files/books")" a.epub
on "mv /srv/alpha/.homeos /srv/alpha/.gone"
R=$(homeos backup); ok "an emptied files folder stops the backup too" "$?" 1; on "mv /srv/alpha/.gone /srv/alpha/.homeos"
homeos compose alpha down -v >/dev/null
R=$(homeos up); has "an app is not started blank when only its volumes are lost" "$R" "alpha: NOT started"
ok "and no empty volume is left behind" "$(on 'docker volume ls -q | grep -c homeos-alpha_')" 0
R=$(homeos blank alpha); has "except when asked to" "$R" "alpha: running"
# As on a replaced server, for an app without files: only the backups still know that it ran before.
homeos compose alpha down -v >/dev/null
on "rm -f /var/lib/homeos/status/alpha/last-backup; sed -i 's/\"files\": \"alpha\"/\"files\": null/' /root/homeos/apps/alpha/homeos.json"
R=$(homeos up); has "nor is it on a new server, when there is a backup of it" "$R" "alpha: NOT started, because it ran before"
on "sed -i 's/throwaway-/something-else-/' /root/homeos/server/private/backup.env"
R=$(homeos up); has "or when the backups can't be read" "$R" "alpha: NOT started, because the backup storage can't be opened"
ok "and there is still no empty volume" "$(on 'docker volume ls -q | grep -c homeos-alpha_')" 0
exit $bad
fi

R=$(homeos restore alpha); ok "restore refuses to overwrite an app" "$?" 1; has "and says so" "$R" "isn't empty"
R=$(homeos restore beta); has "also when only its database is left" "$R" "isn't empty"
B=$(ids beta)
homeos compose alpha down -v >/dev/null; on 'find /srv/alpha -mindepth 1 -delete'
ok "alpha destroyed" "$(on 'ls -A /srv/alpha; docker volume ls -q | grep -c homeos-alpha_')" 0
R=$(homeos up); has "a destroyed app is not started blank" "$R" "alpha: its files have gone"
homeos compose alpha down -v >/dev/null
has "another app's copy is refused" "$(homeos restore alpha "$(snapshots homeos-beta | cut -c1-8)")" "has no such backup"
R=$(homeos restore alpha); ok "restore" "$?" 0; [ $bad = 0 ] || echo "$R" | tail -30
has "only the box's owner errors were let through" "$R" "kept its own owner"
ok "alpha is back, byte for byte" "$(files alpha state)" "$FA"
ok "and so is its database, copied while in use" "$(rows "$MAX")" "$RA"
ok "beta never noticed" "$(files beta beta-state) $(table) $(ids beta)" "$FB $TB $B"
A=$(ids alpha)
homeos compose beta down -v >/dev/null; on 'find /srv/beta -mindepth 1 -delete'
# A restore that is cut short, just after it began.
SB=$(snapshots homeos-beta)
on '/root/homeos/server/homeos restore beta >/dev/null 2>&1 & P=$!; until [ -e /var/lib/homeos/status/beta/restoring ] || [ ! -e /proc/$P ]; do sleep 0.1; done; sleep 2; kill -9 $P'
R=$(homeos backup); has "a half-finished restore is not backed up" "$R" "beta: its last restore didn't finish"
ok "so the newest backup is still the good one" "$(snapshots homeos-beta)" "$SB"
R=$(homeos up); has "and it is not started" "$R" "beta: its last restore didn't finish"
homeos compose beta down -v >/dev/null
R=$(homeos restore beta); ok "restore of the one with Postgres" "$?" 0; [ $bad = 0 ] || echo "$R" | tail -30
ok "beta is back, byte for byte" "$(files beta beta-state) $(table)" "$FB $TB"
ok "and so is its SQLite database, though it doesn't run as root" "$(note) $(web beta homeos-beta beta.example.com)" "1 200"
ok "alpha never noticed" "$(ids alpha)" "$A"
ok "older photo backups are still there" "$(homeos restic snapshots --host photos | grep -c hostname)" 1

exit $bad
