# Shelf

Books and podcasts on one page: `index.html` is the page, `server.py` the server behind it, and Audiobookshelf the hidden
engine. Start it with `docker compose up -d`, open http://localhost:3700, check it with `./test.sh`.

**Settings.** `FILES_DIR` is where books and episodes go, and must be mounted before the first start. `PUBLIC_HOST` is the
only host name it answers to. How many episodes to keep is chosen on the Podcasts page.

**What to back up.** `shelf-state` (the engine's password and key, the bin, the settings) and `shelf-engine` (its database,
with every reading and listening place), together. Podcast episodes can be downloaded again; books can't.

**Books are strangers' web pages.** `reader.html` runs in a sealed frame with an origin of its own: no cookies, no way to
our pages or API, and nothing in it may load from any address. Scripts are taken out of the book first, and the browser is
told to run only ours. epub.js (BSD 2-Clause) and JSZip (MIT) open the file; the Dockerfile pins both by checksum.

**Feeds name addresses that the server then fetches.**

- The engine refuses private addresses as it connects, for feeds, episodes and pictures, and again after every redirect.
- We also check every address before the engine sees it, and allow only http and https. The engine sits on a network shared
  only with our app, and can't write a file over 2 GB.
- Not covered: the engine has no limit on the size of a feed itself. An enormous one (over 100 MB) makes it run out of memory
  and restart, once an hour at most, until the show is unfollowed.

**Why our server clears old episodes, and streams files itself.** The engine's own "keep only" setting would delete a
part-played episode. It also tells files apart by inode number, and a network drive gives those out afresh each time.
