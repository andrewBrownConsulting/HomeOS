#!/bin/sh
cd "$(dirname "$0")"
V=$PWD/voice
X=$PWD/exchange
mkdir -p $V/heard $V/exam $V/out $X/inbox $X/outbox
echo "$(date): start"
for f in $X/inbox/*; do
	[ -f "$f" ] || continue
	name=$(basename "$f")
	case $name in
		heard-*) mv "$f" "$V/heard/${name#heard-}" ;;
		exam-*) mv "$f" "$V/exam/${name#exam-}" ;;
		context.txt) mv "$f" "$V/context.txt" ;;
		*) rm "$f" ;;
	esac
done
docker build -q -t voice-tune . >/dev/null && docker run --rm -v $V:/voice -v $PWD/cache:/root/.cache voice-tune
mv $V/out/*.bin $X/outbox/ 2>/dev/null
python3 -c "
import json, os, time
learned = json.load(open('$V/learned.json'))
learned['models'] = {f: int(os.path.getmtime('$X/outbox/' + f)) for f in os.listdir('$X/outbox') if f.endswith('.bin')}
json.dump(learned, open('$X/outbox/learned.json', 'w'))
"
echo "$(date): end"
