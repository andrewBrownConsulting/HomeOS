# Shelf

Books and podcasts on one page: `index.html` is the page, `server.py` the server behind it, and Audiobookshelf the hidden
engine. Start it with `docker compose up -d`, open http://localhost:3700, check it with `./test.sh`.

**Settings.** `FILES_DIR` is where books and episodes go, and must be mounted before the first start. `PUBLIC_HOST` is the
only host name it answers to. How many episodes to keep is chosen on the Podcasts page.

**What to back up.** `shelf-state` (the engine's password and key, the bin, the settings) and `shelf-engine` (its database,
with every reading and listening place), together, and the files. `homeos.json` leaves podcast episodes out, as they would
fill the backup and can be downloaded again: when an episode's file is gone, Shelf fetches it again and keeps its place. One
that has since left its feed can't come back.

**If the file drive dies** (not just drops off for a while), Shelf stays up and says the drive isn't connected. It sees the
drive again only after `docker compose restart`, once the drive is back. The shared server does that by itself.

**Books are strangers' web pages.** `reader.html` runs in a sealed frame with an origin of its own: no cookies, no way to
our pages or API, and nothing in it may load from any address. Scripts are taken out of the book first, and the browser is
told to run only ours. epub.js (BSD 2-Clause) and JSZip (MIT) open the file; the Dockerfile pins both by checksum.

**Shortcuts.** `?` lists them, on a site with the shared tabs, whose script listens for them. While a book has the focus its sealed
frame gets the keys instead: it turns pages itself and sends only `close`, `bigger`, `smaller` or `help`. Never make it pass on other keys.

**Feeds name addresses that the server then fetches.**

- The engine refuses private addresses as it connects, for feeds, episodes and pictures, and again after every redirect.
- We also check every address before the engine sees it, and allow only http and https. The engine sits on a network shared
  only with our app, and can't write a file over 2 GB.
- A feed is refused if the engine's reading of it is over 20 MB, about 10 MB of feed when the notes are long.
- A file of chapters that a feed points to is fetched by us, not the engine, under the same rules: no private address, checked
  again after every redirect and as it connects, 1 MB at most, and 20 seconds for each address.
- Not covered: the engine itself has no such limit. An enormous feed (over 100 MB) makes it run out of memory and restart,
  once an hour at most, until the show is unfollowed.

**Books that unpack to something enormous** are refused before the engine sees them: over 1 GB in all, 32 MB for one page,
2 MB for the book's own list of contents, or 20,000 files.

**Why our server clears old episodes, and streams files itself.** The engine's own "keep only" setting would delete a
part-played episode. It also tells files apart by inode number, and a network drive gives those out afresh each time.

**Morning News** is the one show that is made here: the News app brings an episode of each day's paper (`own_episode()`). It has no feed, so an episode whose file is lost doesn't come back. The rest is
as for any show: how many are kept, places, chapters. Unfollowed, it stays away until it's switched on again in News.

**Chapters** come from the episode's file, else a chapters file its feed points to, else a list of times in its notes. Times
in notes count only if there are at least two, each on its own line, all rising and within the episode.

## For a phone app

Everything the page does is plain HTTP, so an app can do the same, behind the same login. A `POST` needs the header
`X-HomeOS: 1`. Replies are JSON, and a refusal is `{"error": "why"}`. IDs come from the first call.

| Call | What it does |
| --- | --- |
| `GET /api/shelf` | Everything: `books`, `shows` with their `episodes`, and `deleted`. While `adding`, `waiting` or a show's `coming` is set, more is on its way: ask again in a few seconds. |
| `GET /api/find?q=TEXT` | The best 8 books, podcasts and episodes with all those words in their title (or a book's author), for the search on every page. `open` is the address on this page that opens one. |
| `POST /mcp` | For the assistant, over MCP: `find`, `books` and `podcasts`, which only look. They are `TOOLS` in `server.py`; `mcp.py` is shared by every app. |
| `GET /book/BOOK` | The EPUB file |
| `GET /audio/SHOW/EPISODE` | The sound. Ask for a `Range` to seek or carry on a download. |
| `GET /api/chapters/SHOW/EPISODE` | An episode's chapters in order: `[{"at": 62.5, "name": "The guest arrives"}]`, or `[]` if it has none |
| `GET /cover/ID` | A book's or show's picture, if its `cover` is true |
| `POST /api/place/BOOK` | Saves a place in a book: `{"place": "3:1520", "done": 0.4, "time": 1790000000000}` |
| `POST /api/place/SHOW/EPISODE` | Saves a place in an episode: `{"at": 754.2, "long": 3600, "time": 1790000000000}` |
| `POST /api/own?about=JSON` | For the News app: an MP3 for its show, with `day`, `title`, `about`, `chapters` (`start`, `title`) and `back` (bring the show back if it was unfollowed; else that is a 409). `POST /api/own/state` with `text`, `working` and `bad` says how far today's is, and comes back as `making` in `/api/shelf`. |
| `POST /api/delete/ID`, `POST /api/restore/ID` | Deletes a book or unfollows a show, and undoes it. `deleted` says until when it can be undone. |

- `place` is the chapter, counted from 0 in the book's reading order, then the letter in that chapter's text. `done` is how
  far through the whole book, 0 to 1. `at` and `long` are seconds. An episode with under 10 seconds left counts as played.
- **Always send `time`**: when he was at that place, in milliseconds since 1970, not when it is sent. A place older than the
  one we have is not saved, so places kept while offline can be sent late in any order. Without `time` it counts as now.
- Send `now` too: the device's own clock as it sends, in the same form. It puts `time` right if that clock is wrong.
- The reply is `{"ok": true, "saved": true}`, or `"saved": false` with the newer place and its `time`, to move to.
- Keep a place until the reply says `ok`, or is a 400 or 404. Anything else, such as a login page, means try again later.
- A chapter runs from its `at`, in seconds, to the next one's. The first may start later than 0. `name` is a stranger's plain
  text, never HTML. A new episode's chapters can come a moment after it, so ask again if `coming` was set.
- An episode that had to be downloaded again has a new ID. Its place moves with it.
