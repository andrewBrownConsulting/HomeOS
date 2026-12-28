#!/bin/sh
# Prepares an Ubuntu 26.04 server and starts the apps chosen in private/settings.json. Usage: server/setup.sh root@SERVER
# Safe to run again: it updates the apps and leaves their data alone.
# With "prepare" at the end it does everything but start the apps, for restoring onto a blank server.
set -eu
cd "$(dirname "$0")"
[ $# = 1 ] || [ "$#-${2:-}" = 2-prepare ] || { echo "usage: server/setup.sh root@server [prepare]"; exit 1; }
SSH=${SSH:-ssh}
# Wrong settings, above all an app without a login, stop here, before the server is touched.
python3 homeos check
BOX=$(python3 -c 'import json; print(json.load(open("private/settings.json")).get("box") or "")')

$SSH "$1" "BOX='$BOX'"'
	set -e
	[ "$(id -u)" = 0 ] || { echo "Log in as root (only your SSH key can)"; exit 1; }
	export DEBIAN_FRONTEND=noninteractive
	for p in docker rsync ufw sshfs python3; do command -v $p >/dev/null || MISSING=1; done
	docker compose version >/dev/null 2>&1 || MISSING=1
	[ -z "${MISSING:-}" ] || { apt-get update -q && apt-get install -yq docker.io docker-compose-v2 docker-buildx unattended-upgrades rsync ufw sshfs python3 >/dev/null; }
	# Only SSH may come in, and only with a key. The apps are reached through the tunnel, which dials out.
	ufw allow OpenSSH >/dev/null && ufw --force enable >/dev/null
	printf "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n" > /etc/ssh/sshd_config.d/00-homeos.conf
	sshd -t && systemctl try-reload-or-restart ssh
	# A cushion for busy moments on 4 GB of memory, and logs that cannot fill the disk.
	[ -e /swapfile ] || { fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile && echo "/swapfile none swap sw 0 0" >> /etc/fstab; }
	if [ ! -e /etc/docker/daemon.json ]; then
		mkdir -p /etc/docker
		echo "{\"log-driver\": \"local\", \"log-opts\": {\"max-size\": \"10m\", \"max-file\": \"3\"}}" > /etc/docker/daemon.json
		systemctl restart docker
	fi
	mkdir -p homeos/server homeos/apps && chmod 700 homeos
	[ -n "$BOX" ] || exit 0
	# The server has its own key for the Storage Box (port 23 for files, 22 for backups).
	mkdir -p backup-ssh && chmod 700 backup-ssh
	[ -e backup-ssh/key ] || ssh-keygen -q -t ed25519 -N "" -C homeos -f backup-ssh/key
	if [ ! -s backup-ssh/known_hosts ]; then
		{ ssh-keyscan -t ed25519 "${BOX#*@}"; ssh-keyscan -t ed25519 -p 23 "${BOX#*@}"; } > backup-ssh/known_hosts 2>/dev/null
		[ -s backup-ssh/known_hosts ] || { echo "The Storage Box does not answer. Is SSH support switched on?"; exit 1; }
		echo "Two things to do once, then run this again:"
		echo "1. Add this key to the Storage Box:"; cat backup-ssh/key.pub
		echo "2. Check that this is really the box, by comparing with the fingerprint Hetzner publishes:"; ssh-keygen -lf backup-ssh/known_hosts
		exit 1
	fi'
echo "Server ready"

# -rlpt and not -a: everything belongs to root there, whoever owns it here.
rsync -rlptz --delete -e "$SSH" --exclude /private/made --exclude /test --exclude __pycache__ ./ "$1:homeos/server/"
python3 homeos folders | while IFS="$(printf '\t')" read -r name folder; do
	# What git ignores (caches, local data, private files) stays here.
	{ git -C "$folder" ls-files -oi --exclude-standard --directory 2>/dev/null | sed 's|^|/|' || true; } |
		rsync -rlptz --delete -e "$SSH" --exclude-from=- --exclude .git --exclude __pycache__ "$folder/" "$1:homeos/apps/$name/"
done
$SSH "$1" "chmod 700 homeos/server/private && chmod 600 homeos/server/private/*.* && homeos/server/homeos ${2:-up} && docker ps --format 'table {{.Names}}\t{{.Status}}'"
