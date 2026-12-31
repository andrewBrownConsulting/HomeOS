# HomeOS Claude

The one place with the Claude key. Every app that uses Claude asks through here, and never sees the key.

- Start here: `docker compose up -d`. On the site the key is saved in the front page's Settings, which also shows what each app spends and what went wrong
- By hand: `curl -X POST localhost:4000/api/key -H 'X-HomeOS: 1' -H 'Content-Type: application/json' -d @key.json`, with `{"key": "…"}` in the file. An empty one removes it
- Test: `python3 test.py`, and with `BASE_PATH=/claude`. It uses a stand-in Claude, so it costs nothing. The apps' own tests use the real service, through `for_tests.py`

## How it works

- **Two doors.** The site's (port 4000) is only for the tunnel, behind the login: `api/key` checks, keeps and removes the key, and never gives it back.
  The apps' (4100) answers `POST /v1/messages` like the Claude API itself, so an app uses Anthropic's ordinary library, and `GET /about` with the app's own money and trouble.
- **A new app** needs only `"claude": true` in its `homeos.json`. `server/homeos` then gives it a pass of its own, in `ANTHROPIC_API_KEY`, and this address, in `ANTHROPIC_BASE_URL`, and has
  this service join its network. The apps still can't reach each other.
- **Money**: `CLAUDE_LIMITS` is the most each app may spend in a calendar month (UTC), in dollars, such as `paper=10 watch=5 cards=5`. Others get 5. The most a call can cost is put aside before it is
  sent and put right after. One that breaks off halfway stays counted at the most. With `X-Leave: 2` a call only goes ahead if $2 would still be left, as the assistant does for the paper.
- **Only what can be counted** gets through: the models in `PRICES`, and the fields in `FIELDS`. A new model or tool needs its price there first.
- **When it says no itself** the error has the type `homeos` and a word: `nokey`, `money` or `away`. That costs nothing. Everything else is Claude's own answer, passed on as it comes.
- **Kept**, in the volume and so in the encrypted backup: the key, and for each call the app, the model, the tokens and the cost. Never what was asked or answered.

Set a limit in the Claude Console too.
