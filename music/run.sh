#!/bin/sh
set -e

if [ -f /data/options.json ]; then
  eval "$(python3 -c '
import json, shlex
for k, v in json.load(open("/data/options.json")).items():
    if v not in (None, ""):
        print(f"export {k.upper()}={shlex.quote(str(v).lower() if isinstance(v, bool) else str(v))}")
')"
  : "${DATA_ROOT:=/config}" "${MUSIC_DIR:=/media/Music}"
fi
: "${DATA_ROOT:=/data}" "${MUSIC_DIR:=/music}"

case "$DOWNLOADS" in off|OFF|Off|false|False|no|0) DOWNLOADS=off ;; *) DOWNLOADS=on ;; esac
case "$UPLOADS" in on|ON|On|true|True|yes|1) UPLOADS=on ;; *) UPLOADS=off ;; esac
export DOWNLOADS UPLOADS

no_songs_yet() {
  python3 -c 'import sqlite3, sys; sys.exit(sqlite3.connect(sys.argv[1]).execute("select count(*) from media_file").fetchone()[0] > 0)' \
    "$DATA_ROOT/navidrome/navidrome.db" 2>/dev/null
}

if [ "$LOGIN" = site ]; then
  # Nobody signs in here, so only behind a tunnel that does check who visits, and only for its hostname
  [ -n "$PUBLIC_HOST" ] || { echo "LOGIN=site needs PUBLIC_HOST, then start Home Music again." >&2; exit 1; }
  if [ -z "$USERNAME$PASSWORD" ]; then  # the engine still wants an account: make one that only this app knows
    own="$DATA_ROOT/app/engine-password"
    mkdir -p "$DATA_ROOT/app"
    [ -s "$own" ] || (umask 077; head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9 > "$own.part"; mv "$own.part" "$own")
    USERNAME=music PASSWORD=$(cat "$own")
    export USERNAME PASSWORD
  fi
fi

required="USERNAME PASSWORD"
[ "$DOWNLOADS" = off ] || required="$required SOULSEEK_USERNAME SOULSEEK_PASSWORD"
for var in $required; do
  eval "[ -n \"\${$var}\" ]" || { echo "Set $var, then start Home Music again." >&2; exit 1; }
done

mkdir -p "$DATA_ROOT/app" "$DATA_ROOT/navidrome"
if [ "$DOWNLOADS" = on ]; then
  mkdir -p "$DATA_ROOT/slskd" "$MUSIC_DIR/Soulseek" "$MUSIC_DIR/YouTube"
  secrets="$DATA_ROOT/secrets.env"
  [ -f "$secrets" ] || printf 'SLSKD_API_KEY=%s\nSLSKD_WEB_PASSWORD=%s\n' \
    "$(head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9)" "$(head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9)" > "$secrets"
  . "$secrets"
else
  # The app starts the scans itself, after checking that the music is really there
  export ND_SCANNER_ENABLED=false
  # Navidrome still finishes an interrupted scan by itself; an empty folder would hide the whole library
  # (unless it knows no songs yet and waits for the first upload)
  if [ -f "$DATA_ROOT/navidrome/navidrome.db" ] && [ -z "$(ls -A "$MUSIC_DIR" 2>/dev/null)" ] && ! { [ "$UPLOADS" = on ] && no_songs_yet; }; then
    echo "The music folder is empty or not connected. Home Music restarts itself when it's back." >&2
    scan_dir="$MUSIC_DIR/not-connected"
    export MUSIC_MISSING=1 # the app restarts once the music is back, so Navidrome gets the real folder again
  fi
fi

keep_running() {
  name=$1; shift
  ( while true; do "$@" || true; echo "$name stopped; restarting in 5 seconds" >&2; sleep 5; done ) &
}

ND_MUSICFOLDER="${scan_dir:-$MUSIC_DIR}" ND_DATAFOLDER="$DATA_ROOT/navidrome" ND_PORT=4533 ND_SCANSCHEDULE="@every 15m" \
  ND_ENABLEINSIGHTSCOLLECTOR=false keep_running navidrome navidrome

if [ "$DOWNLOADS" = on ]; then
  SLSKD_APP_DIR="$DATA_ROOT/slskd" SLSKD_DOWNLOADS_DIR="$MUSIC_DIR/Soulseek" SLSKD_INCOMPLETE_DIR="$DATA_ROOT/slskd/incomplete" \
    SLSKD_REMOTE_CONFIGURATION=true SLSKD_NO_HTTPS=true SLSKD_NO_VERSION_CHECK=true \
    SLSKD_SLSK_USERNAME="$SOULSEEK_USERNAME" SLSKD_SLSK_PASSWORD="$SOULSEEK_PASSWORD" \
    SLSKD_USERNAME=slskd SLSKD_PASSWORD="$SLSKD_WEB_PASSWORD" SLSKD_API_KEY="role=ReadWrite;cidr=127.0.0.1/32;$SLSKD_API_KEY" \
    keep_running slskd sh -c 'cd /slskd && exec ./slskd'
fi

until curl -sf -o /dev/null http://127.0.0.1:4533/ping; do sleep 1; done
curl -sf -o /dev/null -H 'Content-Type: application/json' \
  -d "$(python3 -c 'import json, os; print(json.dumps({"username": os.environ["USERNAME"], "password": os.environ["PASSWORD"]}))')" \
  http://127.0.0.1:4533/auth/createAdmin || true
if [ "$LOGIN" = site ] && [ "$(curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' \
  -d "$(python3 -c 'import json, os; print(json.dumps({"username": os.environ["USERNAME"], "password": os.environ["PASSWORD"]}))')" \
  http://127.0.0.1:4533/auth/login)" = 401 ]; then
  echo "This library came with its own account. Set its USERNAME and PASSWORD, then start Home Music again." >&2
  exit 1
fi

export NAVIDROME_URL=http://127.0.0.1:4533 NAVIDROME_USERNAME="$USERNAME" NAVIDROME_PASSWORD="$PASSWORD"
export SLSKD_URL=http://127.0.0.1:5030 SLSKD_API_KEY SLSKD_DIR="$MUSIC_DIR/Soulseek" YOUTUBE_DIR="$MUSIC_DIR/YouTube" DATA_DIR="$DATA_ROOT/app"
exec python3 -m uvicorn --app-dir /app server:app --host 0.0.0.0 --port 8090 \
  --proxy-headers --forwarded-allow-ips='*' --no-access-log
