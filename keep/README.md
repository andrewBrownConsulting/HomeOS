# HomeOS Keep

Notes you can edit on the phone or the web, plus a safe copy of the phone's alarms and saved places. Every old version is kept.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `python3 test.py`. The phone half and its tests are in PhoneOS (`apps/keeper.py`, `tests/test_keeper.py`)
- Storage: `log.jsonl` is an add-only list of changes; `blobs/` has one file per content. Neither is ever rewritten, so a backup taken at any moment is good
- If a note changes on the phone and the web at the same time, both are kept
- An emptied or restored server never makes the phone delete its notes
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front
