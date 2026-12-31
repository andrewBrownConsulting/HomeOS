# HomeOS Keep

Notes you can edit on the phone or the web, plus a safe copy of the phone's files, alarms and saved places. Every old version is kept.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `python3 test.py` (needs Python 3.13, and node with Playwright to check the page too). The phone half and its tests are in PhoneOS
- If a note changes on the phone and the web at the same time, both are kept
- On a shared site it has shortcuts: N starts a note, E writes in the open one, Escape leaves the text, Backspace goes up a folder. `?` lists them all
- `GET /api/find?q=` is for the site's search: at most 8 present notes (title and text) and files (name and folder). It leaves out notes over 1 MB, and the oldest ones once the texts take 32 MB of memory. `#Notes/<name>` and `#Files/<path>` open one
- `POST /mcp` is for the site's assistant (`mcp.py`): it finds and reads notes, lists what changed last, and after a yes from you makes a note or adds to the end of one
- An emptied or restored server never makes the phone delete its notes
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## Where things are

- The volume has `log.jsonl`, an add-only list of changes, and `blobs/`, one file per content up to 1 MB. Neither is ever rewritten.
  A small SQLite file has its first letter in lower case there, as the shared server's backup would take it for a live database
- Bigger contents go to `blobs/` in the folder for big files: `FILES_DIR`, or `files/` here without it. Back up both together
- Uploads that aren't finished wait in `pieces/`, beside the `blobs/` they will go to. After 7 days without progress they are cleared
- That folder has a marker file, `.homeos`. While it is missing, the drive counts as not connected: big files get a 503, nothing is
  written there, and notes and small files carry on. The shared server makes the marker, and on a laptop Keep does, once, on its
  very first start. If you empty the folder on purpose, make it again: `touch files/.homeos`

## For the phone

A `POST` needs the header `X-HomeOS: 1`. Names are `Files/<folder in the phone's home>/<path>`, `Notes/...` and `Phone/...`.

| Call | What it does |
| --- | --- |
| `GET /api/files?under=Files/` | What is there: `{"store", "lines", "files": {name: {"sum", "size", "at"}}, "deleted"}` |
| `GET /api/have?sum=&size=` | `{"offset": bytes here so far, "done": whether all of it is stored}` |
| `POST /api/piece?sum=&size=&offset=` | Adds up to 20 MB. Same reply. 409 with the right `offset` if that isn't where it was; 422 if the whole thing doesn't match its SHA-256, and then it starts again from 0. An empty file is one empty piece |
| `POST /api/put?path=&base=&at=&by=&sum=&size=` | Records a file whose content is stored, or 404 if it isn't. `base` is the sum last seen there, empty for none; 409 with the present `sum` if it has changed since |
| `POST /api/put?path=&base=&at=&by=` | The same with the content as the body, up to 50 MB |
| `POST /api/delete?path=&base=&by=` | Deletes it. Old versions stay |
| `GET /api/versions?path=` | Every version, newest first |
| `GET /blob/<sum>` | The content. Ask for a `Range` to carry on a download |

If `have` says all bytes are here but not `done`, send one empty piece at the end: that checks them. 413 means over 10 GB. 503 (drive
not connected) and 507 (no space) mean try again later.
