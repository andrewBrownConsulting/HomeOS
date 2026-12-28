#!/bin/sh
# Copies the whole iCloud photo library into a folder on this Mac. Only downloads: nothing in iCloud is changed or deleted.
# You type the Apple password and code yourself; the password isn't saved. Run it again to carry on where it stopped.
DIR="${1:-$HOME/Pictures/iCloud Download}" KEEP=25 # GB to leave free on the disk
free() { df -k "$DIR" | awk 'NR==2 { print int($4 / 1048576) }'; }
mkdir -p "$DIR" || exit 1
[ "$(free)" -gt "$KEEP" ] || { echo "Only $(free) GB free. Not starting: $KEEP GB must stay free."; exit 1; }
[ -n "$APPLE_ID" ] || { printf 'Apple account email: '; read -r APPLE_ID; }
echo "Saving to $DIR. $(free) GB free; stops when $KEEP GB is left."
me=$$
(
	trap '' INT
	while sleep 5; do
		kill -0 $me 2>/dev/null || exit
		[ "$(free)" -gt "$KEEP" ] || { printf '\nSTOPPED: only %s GB left free. Make room, then run this again.\n' "$(free)"; kill -TERM 0; }
	done
) &
guard=$!
trap 'kill $guard 2>/dev/null' EXIT
trap 'exit 130' INT
# "script" keeps what was on screen (never the password, which isn't shown) in case it stops with an error.
LOG="$HOME/Library/Logs/icloud-download.log"; : > "$LOG"; chmod 600 "$LOG"
script -q -t 1 "$LOG" caffeinate -i uvx --from "${ICLOUDPD:-icloudpd==1.36.2}" icloudpd --password-provider console --log-level info \
	--directory "$DIR" --folder-structure '{:%Y/%m}' --username "$APPLE_ID"
echo "Stopped or finished. Files saved: $(find "$DIR" -type f | wc -l | tr -d " "). Log: $LOG"
