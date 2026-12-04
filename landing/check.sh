#!/bin/sh
while true; do
  out='{'
  for u in $(jq -r '[.apps[], .server[]] | .[] | .check // empty' /site/services.json); do
    code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$u")
    out="$out\"$u\":$code,"
  done
  printf '%s"at":"%s"}' "$out" "$(date -u +%FT%TZ)" > /status/status.json.tmp
  mv /status/status.json.tmp /status/status.json
  sleep 60
done
