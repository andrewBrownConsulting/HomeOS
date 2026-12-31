#!/bin/sh
# Gives every app here that has a copy of mcp.py the latest one. With "check" it only says whether they are all the same.
cd "$(dirname "$0")/.." || exit 1
bad=0
for f in */mcp.py */app/mcp.py; do
  [ "$f" = server/mcp.py ] && continue
  cmp -s server/mcp.py "$f" && continue
  if [ "$1" = check ]; then echo "$f is not the latest"; bad=1; else cp server/mcp.py "$f"; fi
done
exit $bad
