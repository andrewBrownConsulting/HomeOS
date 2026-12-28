#!/bin/sh
# Copies the photo app to a fresh Ubuntu 26.04 server and starts it. Usage: server/setup.sh root@SERVER_IP
# Safe to run again: it updates the app and leaves the photos alone.
set -eu
cd "$(dirname "$0")/.."
[ $# = 1 ] || { echo "usage: server/setup.sh user@server"; exit 1; }
# First the server itself, which needs none of the private files below.
ssh "$1" 'set -e
	[ "$(id -u)" = 0 ] || { echo "Log in as root (only your SSH key can)"; exit 1; }
	if systemctl is-active -q homeos-box || systemctl is-enabled -q homeos-box 2>/dev/null || [ -n "$(docker ps -q --filter "name=^homeos-server-tunnel-1$" 2>/dev/null)" ]; then
		echo "Photos now runs on the shared server. To come back here, first follow \"Going back\" in server/README.md at the top of the repo"; exit 1
	fi
	export DEBIAN_FRONTEND=noninteractive
	command -v docker >/dev/null || { apt-get update -q && apt-get install -yq docker.io docker-compose-v2 unattended-upgrades rsync ufw >/dev/null; }
	# Only SSH may come in, and only with a key. The app is reached through the tunnel, which dials out.
	ufw allow OpenSSH >/dev/null && ufw --force enable >/dev/null
	printf "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n" > /etc/ssh/sshd_config.d/00-homeos.conf
	sshd -t && systemctl reload ssh
	# A cushion for busy moments on 4 GB of memory, and logs that cannot fill the disk.
	[ -e /swapfile ] || { fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile && echo "/swapfile none swap sw 0 0" >> /etc/fstab; }
	if [ ! -e /etc/docker/daemon.json ]; then
		mkdir -p /etc/docker
		echo "{\"log-driver\": \"local\", \"log-opts\": {\"max-size\": \"10m\", \"max-file\": \"3\"}}" > /etc/docker/daemon.json
		systemctl restart docker
	fi
	command -v sshfs >/dev/null || { apt-get update -q && apt-get install -yq sshfs >/dev/null; }
	mkdir -p photos /srv/photos && chmod 700 photos /srv/photos'
echo "Server ready"

for f in server.env tunnel/config.yml tunnel/credentials.json; do
	[ -s "server/$f" ] || { echo "Missing server/$f (see server/README.md)"; exit 1; }
done
grep -q 'required: true' server/tunnel/config.yml || { echo "server/tunnel/config.yml doesn't enforce the login"; exit 1; }
# Without backup storage the app still starts, with a red "Not backed up yet" on the page.
PARTS=
if [ ! -s server/backup.env ]; then PARTS="app immich db redis tunnel"; echo "NO BACKUPS: server/backup.env is missing"
elif ! grep -qE '^RESTIC_PASSWORD=.{20,}' server/backup.env; then echo "server/backup.env needs a RESTIC_PASSWORD of 20+ characters"; exit 1; fi
rsync -az --delete --exclude test.sh --exclude __pycache__ ./ "$1:photos/"
ssh "$1" "PARTS='$PARTS'"'
	cd photos
	# The tunnel runs as its own user, the only one who may read its key.
	chown -R 65532 server/tunnel && chmod 500 server/tunnel && chmod 400 server/tunnel/* && chmod 600 server/*.env
	# With BOX set in server.env, the originals live on the Storage Box. The folder under the mount is locked, so that
	# photos can never land on the small server disk by mistake while the box is away.
	if grep -q ^BOX= server/server.env; then
		AT=/srv/photos/upload
		if ! mountpoint -q $AT; then
			[ -z "$(ls -A $AT 2>/dev/null)" ] || { echo "$AT already holds photos: move them to the box first (see server/README.md)"; exit 1; }
			mkdir -p $AT && chattr +i $AT
		fi
		cp server/originals.service /etc/systemd/system/homeos-originals.service
		systemctl daemon-reload && systemctl enable -q --now homeos-originals
		for _ in $(seq 20); do mountpoint -q $AT && break; sleep 1; done
		mountpoint -q $AT || { echo "The Storage Box did not connect: journalctl -u homeos-originals"; exit 1; }
	fi
	docker compose --env-file server/server.env -f compose.yaml -f server/compose.yaml up -d --build --remove-orphans $PARTS && docker compose --env-file server/server.env -f compose.yaml -f server/compose.yaml ps'
