# HomeOS Flash Cards

Learn anything, as in Anki: write cards, and each one comes back just before you'd forget it.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `python3 test.py`, and with `BASE_PATH=/cards`. It needs Python 3.14 or later with `fsrs` and `anthropic`, and node with Playwright for the page
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## How it works

- **When a card comes back** is decided by FSRS, the method in Anki itself, from its makers' own package (`fsrs`). It aims at remembering 9 of 10.
  New cards go through 1 and 10 minutes first. Each button says what it will do, and keeps its word.
- **A day** begins at 4 in the morning where you are, so a late evening still counts as today. 20 new cards a day for each deck, unless you change it.
- **Studying** starts with a click on a deck's name; View beside it lists its cards. It shows cards you're still learning first, then those to review, then new ones. All decks together are shuffled. The last answers of today can be undone.
- **Cards** hold text, pictures and sounds. "Backwards" makes a second card of its own: changing one doesn't change the other.
- **Make a deck** asks Claude (`claude.py`) for one about whatever you type. It looks the subject up first, and the deck keeps links to the pages it found, so you can check.
  It needs a key in the Claude service (`claude/`). It has its own $5 a month (`cards` in `CLAUDE_LIMITS`), apart from News and Videos, and a deck begins only while $1.50 of it is left.
- **The status line** always shows what is left today, what is being imported or made and what is wrong. Click it for imports, Claude, space and backup.
- **Deleted** decks and cards can be put back for 30 days.
- **Everything is in one volume**, the pictures and sounds too, and in the nightly backup. 3 GB of the server's disk is always left free.
- **Search on every page** asks `GET api/find?q=`, and `#card/ID` opens a card.

## Importing

- Anki's `.apkg` and `.colpkg`, old and new, with pictures, sounds and what you had learned, and lists (`.txt`, `.csv`, `.tsv`) with a front and a back on each line.
- The same file again brings its cards up to date and keeps your progress.
- A deck by a stranger can't do harm: only simple HTML is kept, without scripts, styles or links (`anki.py`). So special layouts, formulas
  (they show as written) and image occlusion (left out, and counted) don't come along.
- `test-files/` were made by Anki's own library with `make.py`.
