"""HomeOS Shelf: books and podcasts. Audiobookshelf keeps the library and fetches the feeds behind it."""
import base64
import contextlib
import hashlib
import html
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import zipfile
from datetime import timedelta
from email.utils import mktime_tz, parsedate_tz
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse
from xml.etree import ElementTree

import mcp

ENGINE, STATE = os.environ.get("ENGINE", "shelf-engine:80"), "/state/shelf.json"
BASE = os.environ.get("BASE_PATH", "")   # such as "/shelf", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
PUBLIC = os.environ.get("PUBLIC_HOST")  # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
SEARCH = os.environ.get("SEARCH", "https://itunes.apple.com/search")
TEST_FEEDS = os.environ.get("TEST_FEEDS")       # test.sh only: the one private host feeds may come from
EVERY = float(os.environ.get("CHECK_EVERY", 3600))   # seconds between looks for new episodes
FILES, MARK = "/files", "/files/.homeos-shelf"  # the mark tells the real drive from the empty folder left when it drops off
SPARE = int(os.environ.get("SPARE", 3 * 2**30))   # a full disk would stop the database, so stop taking files in before that
PARTS = "/state/parts"   # Cloudflare refuses requests over 100 MB, so the page sends big files in pieces
BIN_DAYS = {"books": 30, "podcasts": 1}         # how long a deleted book or unfollowed show can come back
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
TIME = r"(?:(\d{1,2}):(?=[0-5]\d:))?(\d{1,3}):([0-5]\d)(?!:?\d)"   # 4:05 or 1:04:05
CHAPTER = re.compile(rf"\W*{TIME}(?:\s*[-–—]\s*{TIME})?+(?!\s*[ap]\.?m\b)[\s)\]:|–—•.-]*(.*)", re.I)   # a line of notes: "(4:05) - Guest"
HEADED = re.compile(r"[^\d:]{1,60}?(?::|(?<=[^\W\d])(?=\d)|(?=\W(?:0?0:)?0?0:00\b))")   # what a heading leaves before the first time: "Chapters: 0:00", "Chapters0:00"
ART = r"is\d(?:-ssl)?\.mzstatic\.com/image/[\w./%-]+\.(?:jpg|png|webp)"   # Apple's own picture store, nowhere else
SOUND = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".m4b": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac",
         ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav"}
S = {}                      # what we remember: the engine's password and key, the bin, the settings
LOCK = threading.RLock()    # guards S, and keeps "is it part-played?" and "delete it" together
WAKE, SCAN, SCANNING, DUE, TRIES = threading.Event(), threading.Event(), threading.Event(), set(), {}
FEED, ONE_FEED = 20 * 2**20, threading.Lock()   # reading a feed takes ten times its size in memory, so a limit, and one at a time
KNOWN, GATHER = {}, threading.Lock()   # what a search looks through, see known()


class Sorry(Exception):
    """A refusal the page can show as it is."""
    def __init__(self, code, why):
        self.code, self.why = code, why


def engine(method, path, body=None, most=None):
    head = {"Content-Type": "application/json"} | ({"Authorization": "Bearer " + S["key"]} if "key" in S else {})
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(f"http://{ENGINE}{path}", data, head, method=method), timeout=120) as r:
        raw = r.read(most and most + 1)
        if most and len(raw) > most:
            raise Sorry(422, "That podcast's feed is too big")
        raw = raw.decode()   # in place of the bytes, as a big feed hardly fits in memory twice
        return json.loads(raw) if "json" in r.headers.get("Content-Type", "") else None


def save():
    with LOCK:
        with open(STATE + ".part", "w") as f:
            json.dump(S, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(STATE + ".part", STATE)


def connect():
    """First run: makes the engine's only account, a key for us and the two libraries. All of it is kept in /state."""
    for _ in range(150):
        try:
            ready = engine("GET", "/status")
            break
        except (OSError, ValueError, HTTPException):
            time.sleep(2)
    os.umask(0o077)
    if os.path.exists(STATE):
        S.update(json.load(open(STATE)))
        if S.get("trying"):   # we stopped while adding this one, perhaps because of it, so it isn't tried again by itself
            couldnt_add(S["trying"])
    else:
        S.update({"password": secrets.token_urlsafe(24), "keep": 5, "bin": {}, "waiting": [], "failed": [], "authors": {}})
        save()
    if "key" not in S:
        login = {"username": "homeos", "password": S["password"]}
        if not ready["isInit"]:
            engine("POST", "/init", {"newRoot": login})
        user = engine("POST", "/login", login)["user"]
        S["key"] = user["accessToken"]   # lasts an hour, long enough to make one that lasts
        S["key"] = engine("POST", "/api/api-keys", {"name": "HomeOS Shelf", "userId": user["id"], "isActive": True})["apiKey"]["apiKey"]
        save()
    engine("PATCH", "/api/settings", {"scannerDisableWatcher": True})
    have = {lib["name"]: lib for lib in engine("GET", "/api/libraries")["libraries"]}
    for kind, name in (("books", "Books"), ("podcasts", "Podcasts")):
        lib = have.get(name) or engine("POST", "/api/libraries", {
            "name": name, "mediaType": kind[:-1], "folders": [{"fullPath": f"{FILES}/{kind}"}], "settings": {"disableWatcher": True}})
        S[kind], S[kind + "-folder"] = lib["id"], lib["folders"][0]["id"]
    if not S.get("marked"):
        open(MARK, "a").close()
        S["marked"] = True
    save()


def drive():
    return os.path.exists(MARK)


def need_drive():
    if not drive():
        raise Sorry(503, "The file drive isn't connected")


def items(kind):
    ids = [i["id"] for i in engine("GET", f"/api/libraries/{S[kind]}/items?limit=0&minified=1")["results"]]
    return engine("POST", "/api/items/batch/get", {"libraryItemIds": ids})["libraryItems"] if ids else []


def progress():
    return {(p["libraryItemId"], p["episodeId"]): p for p in engine("GET", "/api/me")["mediaProgress"]}


def downloading():
    """Shows with episodes on their way. The engine's queue leaves out the one it is fetching now: that is a task."""
    queue = engine("GET", f"/api/libraries/{S['podcasts']}/episode-downloads")["queue"]
    now = [t["data"] for t in engine("GET", "/api/tasks")["tasks"] if t["action"] == "download-podcast-episode" and not t["isFinished"]]
    return {d["libraryItemId"] for d in queue + now}


def keep_place(item, episode, new, when, first):
    """Saves a place in the engine, with the time it was reached. The engine ignores the time on a first save, so that goes twice."""
    for _ in range(2 if first else 1):
        engine("PATCH", f"/api/me/progress/{item}" + (f"/{episode}" if episode else ""), new | {"lastUpdate": when})


def dated(episodes):
    """Gives every episode in a feed a date to sort by. The engine leaves out any it can't read, such as one in "BST"."""
    for e in episodes:
        try:
            e["publishedAt"] = e.get("publishedAt") or mktime_tz(parsedate_tz(e.get("pubDate"))) * 1000
        except (TypeError, ValueError, OverflowError):
            e["publishedAt"] = None
    for way in (episodes, episodes[::-1]):   # still none: the same as the one beside it
        last = None
        for e in way:
            last = e["publishedAt"] = e["publishedAt"] or last
    return episodes


def newest(episodes):
    return sorted(episodes, key=lambda e: e.get("publishedAt") or 0, reverse=True)


def plain(text, most=600):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", text or "")).split())[:most]


def noted(notes, long):
    """The chapters listed in an episode's notes, one to a line, as (seconds, name). Any other times would mislead, so none at
    all unless every one is later than the last and within the episode."""
    lines = html.unescape(re.sub(r"<[^>]*>", "", re.sub(r"</?(?:br|p|li|ol|ul)\b[^>]*>", "\n", notes or ""))).splitlines()
    lines = [line for line in lines if line.strip()]
    read = lambda line: (m := CHAPTER.match(line)) and re.search(r"\w", m[7]) and (int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3]), " ".join(m[7].split())[:200])
    found = {i: c for i, line in enumerate(lines) if (c := read(line))}
    first = min(found, default=0)
    if first and (head := HEADED.match(lines[first - 1])) and (c := read(lines[first - 1][head.end():])) and c[0] < found[first][0]:
        found = {first - 1: c, **found}   # the engine runs a heading into the line below it
    found = list(found.values())
    times = [at for at, _ in found]
    return found if len(found) > 1 and times == sorted(set(times)) and times[-1] < long else []


def chapters(e):
    """An episode's chapters: those in its file, else its feed's (see add_chapters), else those in its notes. One is no use."""
    long = e.get("duration") or 0
    found = {c["start"]: " ".join(c["title"].split())[:200] for c in e.get("chapters") or [] if 0 <= c["start"] < long}
    found = sorted((at, name) for at, name in found.items() if name)
    return [{"at": at, "name": name} for at, name in (found if len(found) > 1 else noted(e.get("description"), long))[:500]]


def signed(book):
    """A book's title and author."""
    m = book["media"]["metadata"]
    return re.sub(r" [0-9a-f]{12}$", "", m.get("title") or "Untitled"), m.get("authorName") or S["authors"].get(book["path"][-12:], "")


def shelf():
    seen, coming, books, shows, deleted = progress(), downloading() | DUE, [], [], []

    def binned(i, kind, title):
        when = S["bin"].get(i["id"])
        if when:
            deleted.append({"id": i["id"], "kind": kind, "title": title, "until": int((when + BIN_DAYS[kind] * 86400) * 1000)})
        return when
    for i in items("books"):
        (title, author), p = signed(i), seen.get((i["id"], None), {})
        if binned(i, "books", title) or not i["media"].get("ebookFile"):
            continue
        books.append({"id": i["id"], "title": title, "author": author,
                      "cover": bool(i["media"].get("coverPath")), "place": p.get("ebookLocation"), "done": p.get("ebookProgress") or 0,
                      "used": p.get("lastUpdate") or i["addedAt"]})
    for i in items("podcasts"):
        m, episodes = i["media"]["metadata"], []
        if binned(i, "podcasts", m.get("title") or "Untitled"):
            continue
        for e in newest(i["media"]["episodes"]):
            p = seen.get((i["id"], e["id"]), {})
            episodes.append({"id": e["id"], "title": e.get("title") or "Untitled", "when": e.get("publishedAt"), "about": plain(e.get("description")),
                             "long": e.get("duration") or 0, "at": p.get("currentTime") or 0, "done": bool(p.get("isFinished")), "used": p.get("lastUpdate") or 0})
        shows.append({"id": i["id"], "title": m.get("title") or "Untitled", "author": m.get("author") or "", "cover": bool(i["media"].get("coverPath")),
                      "coming": i["id"] in coming, "episodes": episodes})
    return {"books": sorted(books, key=lambda b: -b["used"]), "shows": sorted(shows, key=lambda s: s["title"].lower()), "keep": S["keep"],
            "deleted": sorted(deleted, key=lambda d: -d["until"]), "adding": SCAN.is_set() or SCANNING.is_set(),
            "making": own_state(), "waiting": len(S["waiting"]) + bool(S.get("trying")), "failed": S["failed"], "drive": drive()}


def new():
    """For the front page: episodes not started yet, newest first."""
    found = [{"title": e["title"], "from": s["title"], "at": e["when"] / 1000, "picture": "cover/" + s["id"] if s["cover"] else None, "open": f"#podcasts/play/{s['id']}/{e['id']}"}
             for s in shelf()["shows"] for e in s["episodes"] if e["when"] and not e["at"] and not e["done"]]
    return sorted(found, key=lambda e: -e["at"])[:40]


CURLY = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")


def folded(text):
    """Text as a search compares it: no capitals, accents or curly quotes, and single spaces."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text.translate(CURLY)) if unicodedata.category(c) != "Mn")
    return " ".join(text.casefold().split())


def gather(kind):
    """Everything a search can find in one library, as (item, folded title, all its folded words, the answer)."""
    def one(i, what, title, by, at, address, more=""):
        return i["id"], folded(title), folded(title + " " + more), {
            "title": title, "from": by, "kind": what, "at": at / 1000 if at else None, "picture": "cover/" + i["id"] if i["media"].get("coverPath") else None, "open": address}
    if kind == "books":   # the short list says enough, and thousands of whole books would be slow
        for i in engine("GET", f"/api/libraries/{S[kind]}/items?limit=0&minified=1")["results"]:
            if i["media"].get("ebookFormat"):
                title, author = signed(i)
                yield one(i, "Book", title, author, i["addedAt"], "#books/read/" + i["id"], author)
        return
    for i in items(kind):
        m, episodes = i["media"]["metadata"], newest(i["media"]["episodes"])
        title = m.get("title") or "Untitled"
        yield one(i, "Podcast", title, m.get("author") or "", episodes and episodes[0].get("publishedAt"), "#podcasts/shows/" + i["id"])
        for e in episodes:
            yield one(i, "Episode", e.get("title") or "Untitled", title, e.get("publishedAt"), f"#podcasts/play/{i['id']}/{e['id']}")


def known(kind):
    """Kept until something changes, as the engine takes a second or two to list thousands, and a search asks at every letter."""
    with GATHER:
        if kind not in KNOWN:
            KNOWN[kind] = list(gather(kind))
        return KNOWN[kind]


def forget(kind):
    with GATHER:   # a list being made now may already be out of date
        KNOWN.pop(kind, None)


def find(q):
    """For the search on every page: the best 8. First the very title, then titles that start with it, then those with every word."""
    q = folded(q.strip()[:100])
    words, found = q.split(), []
    for kind in BIN_DAYS if words else ():
        for item, title, text, thing in known(kind):
            if all(w in text for w in words) and item not in S["bin"]:
                rank = (title != q) + (not title.startswith(q)) + (not all(w in title for w in words))
                found.append(((rank, ("Book", "Podcast", "Episode").index(thing["kind"]), -(thing["at"] or 0)), thing))
    return [thing for _, thing in sorted(found, key=lambda f: f[0])[:8]]


def short(name, things, most):
    """For the assistant: as many of these as fit in that many bytes, and how many didn't."""
    kept = []
    for t in things:
        most -= len(json.dumps(t, ensure_ascii=False).encode()) + 2
        if most < 0:
            break
        kept.append(t)
    return {name: kept, **({name + "_left_out": len(things) - len(kept)} if len(things) > len(kept) else {})}


def matching(things, words):
    words = folded(words).split()
    return [t for t in things if all(w in folded(t["title"] + " " + t["author"]) for w in words)]


def tool_find(words):
    return [{**t, "title": t["title"][:200], "from": t["from"][:200]} for t in mcp.linked(BASE, find(words))]   # a feed can call things what it likes, at any length


def tool_books(words=""):
    far = lambda done: "finished" if done >= 0.995 else f"{max(1, round(done * 100))}%" if done > 0 else "not started"   # as the page says it
    return short("books", [{"title": b["title"][:200], "author": b["author"][:200], "read": far(b["done"]), "open": f"{BASE}/#books/read/{b['id']}"} for b in matching(shelf()["books"], words)], 7500)


def tool_podcasts(words=""):
    shows, clock = matching(shelf()["shows"], words), lambda s: str(timedelta(seconds=int(s)))
    playing = lambda e: bool(e["at"]) and not e["done"]
    episodes = sorted(((s, e) for s in shows for e in s["episodes"]), key=lambda x: (playing(x[1]), x[1]["used"] if playing(x[1]) else x[1]["when"] or 0), reverse=True)
    return {**short("shows", [{"title": s["title"][:200], "open": f"{BASE}/#podcasts/shows/{s['id']}"} for s in shows], 3500),
            **short("episodes", [{"title": e["title"][:200], "show": s["title"][:200], **({"date": time.strftime("%Y-%m-%d", time.localtime(e["when"] / 1000))} if e["when"] else {}),
                                  **({"length": clock(e["long"])} if e["long"] else {}), "played": "finished" if e["done"] else f"stopped at {clock(e['at'])}" if e["at"] else "not started",
                                  "open": f"{BASE}/#podcasts/play/{s['id']}/{e['id']}"} for s, e in episodes], 4000)}


TOOLS = [mcp.tool("find", "Look for a book or podcast", "Finds the person's own books, and the podcasts they follow with their downloaded episodes: the best 8 with all the words in the title, or a book's author. when is the day a book was added or an episode came out.",
                  tool_find, {"words": mcp.text("A few words", maxLength=100)}),
         mcp.tool("books", "See the books", "The person's e-books, last read or added first, and how far they are in each. books_left_out: how many more there are.",
                  tool_books, takes={"words": mcp.text("Only books with these words in the title or author", maxLength=100)}),
         mcp.tool("podcasts", "See the podcasts", "The podcasts the person follows, and their downloaded episodes: first those they are in the middle of, then the newest. Times are h:mm:ss. shows_left_out, episodes_left_out: how many more there are.",
                  tool_podcasts, takes={"words": mcp.text("Only podcasts with these words in the name or maker", maxLength=100)})]


def public(ip):
    a = ipaddress.ip_address(ip.split("%")[0])
    return a.is_global and not a.is_multicast


def safe(address):
    """Feeds name addresses we then fetch, so allow only web addresses that lead outside. The engine checks again as it connects."""
    try:
        u = urlparse(address)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        if TEST_FEEDS and u.hostname == TEST_FEEDS:
            return True
        return all(public(a[4][0]) for a in socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM))
    except (OSError, ValueError):
        return False


def read_feed(address):
    if not safe(address):
        raise Sorry(400, "That address can't be used")
    try:
        with ONE_FEED:
            return engine("POST", "/api/podcasts/feed", {"rssFeed": address}, FEED)["podcast"]
    except urllib.error.HTTPError:
        raise Sorry(422, "No podcast found at that address") from None


def connect_outside(to, *more):
    """Checks again once connected, before anything is sent, as a name can lead somewhere else by then. Hangs up after 20 seconds."""
    s = socket.create_connection(to, *more)
    if to[0] != TEST_FEEDS and not public(s.getpeername()[0]):
        s.close()
        raise OSError("refused address")

    def hang_up(line):
        with line, contextlib.suppress(OSError):
            line.shutdown(socket.SHUT_RDWR)
    late = threading.Timer(20, hang_up, [s.dup()])
    late.daemon = True
    late.start()
    return s


class Outside(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """For addresses we fetch ourselves because a feed names them: never a private one, even after a redirect."""
    def visit(self, kind, request):
        def line(*args, **more):
            c = kind(*args, **more)
            c._create_connection = connect_outside
            return c
        if not safe(request.full_url):
            raise OSError("refused address")
        return self.do_open(line, request)

    def http_open(self, request):
        return self.visit(HTTPConnection, request)

    def https_open(self, request):
        return self.visit(HTTPSConnection, request)


OUTSIDE = urllib.request.OpenerDirector()   # knows only http and https; the usual one would open files too
for part in (Outside, urllib.request.HTTPRedirectHandler, urllib.request.HTTPErrorProcessor, urllib.request.HTTPDefaultErrorHandler, urllib.request.UnknownHandler):
    OUTSIDE.add_handler(part())


def fetch(address, most, opened=urllib.request.urlopen):
    with opened(urllib.request.Request(address, headers={"User-Agent": "HomeOS"}), timeout=15) as r:
        data = r.read(most + 1)
        if len(data) > most:
            raise ValueError("too big")
        return data, r.headers.get("Content-Type", "")


def search(words):
    if re.match(r"https?://", words):
        m = read_feed(words)["metadata"]
        return [{"title": m.get("title") or words, "author": m.get("author") or "", "feed": words, "art": None}]
    try:
        found = json.loads(fetch(SEARCH + "?" + urlencode({"media": "podcast", "country": "GB", "limit": 20, "term": words}), 2**21)[0])["results"]
    except urllib.error.HTTPError:   # Apple allows only so many searches a minute from one address
        raise Sorry(503, "Apple's podcast search is busy. Try again in a minute, or paste the feed address") from None
    art = lambda p: re.fullmatch("https://(" + ART + ")", p.get("artworkUrl100") or "")
    return [{"title": p.get("collectionName") or "Untitled", "author": p.get("artistName") or "", "feed": p["feedUrl"],
             "art": "art/" + art(p)[1] if art(p) else None} for p in found if p.get("feedUrl")]


# ---- The one show made here: the News app makes an episode of each day's paper, and brings it

OWN = "Morning News"


def own_show(back):
    """Its show in the engine, made the first time. Once unfollowed it stays away, until it's switched on again in News."""
    need_drive()
    had = S.get("own")
    if had and any(i["id"] == had for i in items("podcasts")) and (back or had not in S["bin"]):
        bring_back(had)
        return had
    if had and not back:
        raise Sorry(409, "It was unfollowed")
    folder = f"{FILES}/podcasts/{OWN}"   # the engine takes the name from it. Other shows' folders end in a code, so none has this one
    os.makedirs(folder, exist_ok=True)
    shutil.copyfile("/news-cover.jpg", folder + "/cover.jpg")
    show = engine("POST", "/api/podcasts", {"libraryId": S["podcasts"], "folderId": S["podcasts-folder"], "path": folder,
        "media": {"metadata": {"title": OWN, "author": "HomeOS", "description": "Your own paper of the day, read aloud.", "language": "en", "type": "episodic"}}})
    with LOCK:
        S["own"] = show["id"]
        save()
    return show["id"]


def own_episode(about, whole):
    """Files an episode that the News app brought. The same day's twice is the same one, as when it didn't hear our answer."""
    day, title = about["day"], plain(about["title"], 200)
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or not title or type(about["back"]) is not bool:
        raise ValueError("no such episode")
    marks = [{"start": float(c["start"]), "title": plain(c["title"], 200)} for c in about["chapters"][:100]]
    if not all(math.isfinite(c["start"]) and c["start"] >= 0 for c in marks):
        raise ValueError("no such chapters")
    with open(whole, "rb") as f:
        if not re.match(rb"ID3|\xff[\xe2-\xff]", f.read(4)):
            raise Sorry(415, "That isn't an MP3")
    item = own_show(about["back"])
    show = engine("GET", f"/api/items/{item}?expanded=1")
    path = f"{show['path']}/{day}.mp3"
    mine = lambda s: next((e for e in s["media"]["episodes"] if e["audioFile"]["metadata"]["path"] == path), None)
    if not mine(show) or not os.path.exists(path):
        coming = f"{FILES}/.coming-{day}"
        shutil.copyfile(whole, coming)
        os.rename(coming, path)   # all at once, so the engine never sees half of it
        engine("POST", f"/api/items/{item}/scan")
        show = engine("GET", f"/api/items/{item}?expanded=1")
    if not (e := mine(show)):
        os.remove(path)   # or it would come back later, without its name
        raise Sorry(502, "The engine didn't take the episode")
    engine("PATCH", f"/api/podcasts/{item}/episode/{e['id']}", {"title": title, "description": plain(about["about"], 1000), "publishedAt": e.get("publishedAt") or int(time.time() * 1000), "chapters": marks})
    S.pop("making", None)
    DUE.add(item)
    forget("podcasts")
    WAKE.set()


def own_state():
    """How far today's episode is, as the News app last told us. If it stops telling, it stopped."""
    now = S.get("making")
    if not now or not now["text"] or S.get("own") in S["bin"] or now["at"] < time.time() - (4 * 3600 if now["working"] else 86400):
        return None
    return {k: now[k] for k in ("text", "working", "bad")}


def clean(name):
    return re.sub(r"[^\w .,'()&!-]", " ", name).strip(" .")[:80].strip(" .") or "Untitled"


def bring_back(item):
    with LOCK:
        if S["bin"].pop(item, None):
            save()


def follow(address):
    need_drive()
    for show in items("podcasts"):
        if show["media"]["metadata"].get("feedUrl") == address:
            bring_back(show["id"])
            break
    else:
        m = read_feed(address)["metadata"]
        title = m.get("title") or "Untitled"
        keep = {k: m.get(k) for k in ("author", "description", "language", "type")}
        show = engine("POST", "/api/podcasts", {
            "libraryId": S["podcasts"], "folderId": S["podcasts-folder"],
            "path": f"{FILES}/podcasts/{clean(title)} {hashlib.sha256(address.encode()).hexdigest()[:12]}",
            "media": {"metadata": {**keep, "title": title, "feedUrl": address, "imageUrl": m["image"] if m.get("image") and safe(m["image"]) else None}}})
    DUE.add(show["id"])
    WAKE.set()


def couldnt_add(address, why="couldn't be read"):
    S["failed"].append(f"{re.sub('^https?://', '', address)[:60]}: {why}")
    S["trying"] = None


def names(episode):
    """What tells an episode from others, in a feed or in the engine."""
    return {x for x in (episode.get("guid"), (episode.get("enclosure") or {}).get("url"), (episode.get("title"), episode.get("publishedAt"))) if x}


def taken(show, e):
    """True if this episode's file is now a newer one's. The engine names files by title, so once a file is lost, the next
    episode with the same title gets its name."""
    path = lambda x: x["audioFile"]["metadata"]["path"]
    return any(path(x) == path(e) and x["addedAt"] > e["addedAt"] for x in show["media"]["episodes"])


def lost(show):
    """Episodes the engine lists but whose file has gone, as after a restore: backups leave episodes out."""
    gone = []
    for e in show["media"]["episodes"]:
        if taken(show, e):
            gone.append(e)
            continue
        try:
            os.stat(e["audioFile"]["metadata"]["path"])
        except FileNotFoundError:
            if e["addedAt"] < (time.time() - 10) * 1000:   # a shared drive may take a moment to show a new file
                gone.append(e)
    return gone if drive() else []


def mend(show):
    """A lost episode that has been downloaded again is a new one to the engine, often under the same file name. Give it the
    old one's place, and drop the old one."""
    for old in lost(show):
        new = next((e for e in show["media"]["episodes"] if e["addedAt"] > old["addedAt"] and names(e) & names(old)), None)
        if not new:
            continue
        with LOCK:
            seen = progress()
            p = seen.get((show["id"], old["id"]))
            if p and (show["id"], new["id"]) not in seen:
                keep_place(show["id"], new["id"], {k: p[k] for k in ("currentTime", "duration", "progress", "isFinished")}, p["lastUpdate"], True)
            engine("DELETE", f"/api/podcasts/{show['id']}/episode/{old['id']}")
        show["media"]["episodes"].remove(old)


def fill(show, wanted):
    """Asks the engine for any of these episodes we don't have. True if it asked."""
    gone = lost(show)
    have = {x for e in show["media"]["episodes"] if e not in gone for x in names(e)}
    want = []
    for e in wanted:
        link = e["enclosure"]["url"]
        if have & names(e):
            continue
        tried = (time.strftime("%j"), show["id"], e.get("guid") or link)
        TRIES[tried] = TRIES.get(tried, 0) + 1   # three goes a day; the second over https, as the engine can't follow http to https
        if TRIES[tried] > 3:
            continue
        if TRIES[tried] == 2:
            link = re.sub("^http:", "https:", link)
        if safe(link):
            want.append({k: e.get(k) for k in ("title", "subtitle", "description", "pubDate", "publishedAt", "guid", "season", "episode", "episodeType")}
                        | {"enclosure": {**e["enclosure"], "url": link}})
    size = sum(int(e["enclosure"].get("length") or 0) for e in want if str(e["enclosure"].get("length") or 0).isdigit())
    if want and min(shutil.disk_usage(FILES).free - size, shutil.disk_usage("/state").free) < SPARE:
        print("Not enough space left for new episodes", flush=True)
        return False
    if want:
        engine("POST", f"/api/podcasts/{show['id']}/download-episodes", want)
    return bool(want)


def add_chapters(show, feed):
    """Many feeds keep an episode's chapters in a file of their own. The engine doesn't fetch it, but it can keep what's in it."""
    until = time.time() + 60
    for e in show["media"]["episodes"]:
        link = len(e.get("chapters") or []) < 2 and next((f["chaptersUrl"] for f in feed if f.get("chaptersUrl") and names(f) & names(e)), None)
        tried = (time.strftime("%j"), "chapters", e["id"])
        if not link or TRIES.get(tried, 0) > 2 or time.time() > until:
            continue
        TRIES[tried] = TRIES.get(tried, 0) + 1
        try:
            found = [{"start": float(c["startTime"]), "title": str(c["title"])[:200]} for c in json.loads(fetch(link, 2**20, OUTSIDE.open)[0])["chapters"]
                     if c.get("title") and c.get("toc") is not False]   # "toc" false: not for the list, only a change of picture
            if len(found) > 1:
                engine("PATCH", f"/api/podcasts/{show['id']}/episode/{e['id']}", {"chapters": found[:500]})
        except Exception as x:   # the episode plays just as well without
            print("chapters:", show["media"]["metadata"].get("title"), repr(x), flush=True)


def part_played(p):
    return bool(p.get("currentTime")) and not p.get("isFinished")


def clear(show, latest):
    """Removes all but the newest few episodes, never one that is part-played, and any broken download left behind."""
    current = {x for e in latest for x in names(e)}   # these come first, whatever their dates say, or they'd only be fetched again
    for e in sorted(show["media"]["episodes"], key=lambda e: (bool(names(e) & current), e.get("publishedAt") or 0), reverse=True)[S["keep"]:]:
        with LOCK:
            if not part_played(progress().get((show["id"], e["id"]), {})):
                engine("DELETE", f"/api/podcasts/{show['id']}/episode/{e['id']}" + ("" if taken(show, e) else "?hard=1"))   # "hard" deletes the file too
    known = {os.path.basename(e["audioFile"]["metadata"]["path"]) for e in show["media"]["episodes"]}
    for f in os.scandir(show["path"]) if os.path.isdir(show["path"]) else ():
        if f.is_file() and f.name not in known and os.path.splitext(f.name)[1].lower() in SOUND and f.stat().st_mtime < time.time() - 3600:
            os.remove(f.path)


def look_after(item):
    """One show: fetch what is missing, and once nothing more is on its way, clear the old ones."""
    if item in downloading():
        return
    show = next((s for s in items("podcasts") if s["id"] == item and item not in S["bin"]), None)
    DUE.discard(item)   # first, so a feed that brings the engine down gets one try an hour, not one after another
    if not show:
        return
    if item == S.get("own"):   # it has no feed. One whose file is lost can't come back
        for e in lost(show):
            engine("DELETE", f"/api/podcasts/{item}/episode/{e['id']}")
            show["media"]["episodes"].remove(e)
        return clear(show, [])
    mend(show)
    latest = []
    try:
        feed = newest(dated(read_feed(show["media"]["metadata"]["feedUrl"])["episodes"]))
        latest, seen = feed[:S["keep"]], progress()
        halfway = {x for e in lost(show) if part_played(seen.get((item, e["id"]), {})) for x in names(e)}
        if fill(show, latest + [e for e in feed[S["keep"]:] if names(e) & halfway]):
            return DUE.add(item)   # come back when those have arrived
        add_chapters(show, feed)
    except Exception as e:
        print("feed:", show["media"]["metadata"].get("title"), getattr(e, "why", repr(e)), flush=True)
    clear(show, latest)


def scan():
    """A full look through the books. The engine's quicker "one new file" look goes by inode numbers, which a network
    drive hands out afresh each time it connects, so it could take a new book for an old one."""
    SCANNING.set()   # before SCAN is cleared, so the page never sees a moment with neither
    SCAN.clear()
    try:
        before = engine("GET", f"/api/libraries/{S['books']}").get("lastScan")
        engine("POST", f"/api/libraries/{S['books']}/scan")
        for _ in range(600):
            if engine("GET", f"/api/libraries/{S['books']}").get("lastScan") != before:
                break
            time.sleep(0.5)
    finally:
        forget("books")
        SCANNING.clear()


def empty_bin():
    for kind, days in BIN_DAYS.items():
        for i in items(kind):
            if S["bin"].get(i["id"], time.time()) < time.time() - days * 86400:
                engine("DELETE", f"/api/items/{i['id']}?hard=1")
                forget(kind)   # before it leaves the bin, or a search would find it again
                with LOCK:
                    S["authors"].pop(i["path"][-12:], None)
                    bring_back(i["id"])


def tend():
    """Everything that happens by itself, one job at a time."""
    while True:
        try:
            engine("GET", "/healthcheck")   # so that any failure after this is the feed's own doing
            if drive():
                if SCAN.is_set():
                    scan()
                elif S["waiting"]:
                    with LOCK:   # noted before it's tried, so one that brings us down isn't tried again on every start
                        address = S["trying"] = S["waiting"].pop(0)
                        save()
                    try:
                        follow(address)
                        S["trying"] = None
                    except Exception as e:
                        couldnt_add(address, getattr(e, "why", "couldn't be read"))
                    save()
                elif not time.time() < S.get("look", 0) <= time.time() + EVERY:   # kept in /state for the same reason
                    S["look"] = time.time() + EVERY
                    save()
                    empty_bin()
                    DUE.update(s["id"] for s in items("podcasts") if s["id"] not in S["bin"])
                for item in list(DUE):
                    if SCAN.is_set():
                        break
                    try:
                        look_after(item)
                    finally:
                        forget("podcasts")
                if not DUE:   # ready before anyone searches
                    for kind in BIN_DAYS:
                        known(kind)
        except Exception as e:   # this must outlive anything a feed or the engine throws at it
            print("tend:", repr(e), flush=True)
            time.sleep(2)
        WAKE.wait(0 if SCAN.is_set() or S["waiting"] else 2 if DUE else min(EVERY, 20))
        WAKE.clear()


class Outlines(HTMLParser):
    """The feed addresses in an OPML file."""
    def __init__(self, text):
        super().__init__()
        self.found = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        address = dict(attrs).get("xmlurl")
        if tag == "outline" and address:
            self.found.append(address.strip())

    handle_startendtag = handle_starttag


def piece(q):
    if not re.fullmatch(UUID, q["parts"][0]):
        raise ValueError("bad upload id")
    return f"{PARTS}/{q['parts'][0]}"


def look_inside(whole):
    """The authors an EPUB names, or an error if it isn't one we can take. A small file can unpack to an enormous one, and
    both we and the engine read parts of it whole."""
    with open(whole, "rb") as f:   # its list of contents, before Python reads all of that
        f.seek(max(f.seek(0, 2) - 65577, 0))
        tail = f.read()
    at = tail.rfind(b"PK\5\6", 0, max(len(tail) - 18, 0))
    entries, length = struct.unpack_from("<HI", tail, at + 10)
    if at < 0 or entries > 20000 or length > 2**22 or tail[max(at - 20, 0):at].startswith(b"PK\6\7"):   # the last is a zip over 4 GB
        raise ValueError("not a zip, or too much in it")
    with zipfile.ZipFile(whole) as z:
        inside = [i.filename for i in z.infolist()]
        if sum(i.file_size for i in z.infolist()) > 2**30 or any(i.file_size > 2**25 for i in z.infolist() if re.search(r"\.(x?html?|css|xml|ncx|svg)$", i.filename, re.I)):
            raise ValueError("too big")

        def small(name, most):
            i = z.getinfo(name)
            i.file_size = most + 1   # it may lie about its size, so go by what comes out
            data = z.read(i)
            if len(data) > most or inside.count(name) > 1:
                raise ValueError("too big, or there twice")
            return data
        cards = {e.get("full-path") for e in ElementTree.fromstring(small("META-INF/container.xml", 2**16)).iter() if e.tag.endswith("rootfile")}
        if not 0 < len(cards) < 10:
            raise ValueError("no book in it")
        text = "".join(small(c, 2**21).decode("utf-8", "replace") for c in sorted(cards))
        return re.findall(r"<dc:creator[^<>]{0,500}>([^<]{1,500})<", text)


def shelve(whole, name):
    """Checks an uploaded file really is an EPUB, and files it under its fingerprint so the same book is only kept once."""
    try:
        authors = look_inside(whole)
    except Exception:   # damaged, locked, too big or not a zip at all
        raise Sorry(415, "That isn't an EPUB book we can open") from None
    with open(whole, "rb") as f:
        mark = hashlib.file_digest(f, "sha256").hexdigest()[:12]
    folder = next((d.path for d in os.scandir(f"{FILES}/books") if d.name.endswith(" " + mark)), None)
    if folder:
        for i in items("books"):
            if i["path"] == folder:
                bring_back(i["id"])
    else:
        name = clean(re.sub(r"\.epub$", "", name, flags=re.I))
        coming, folder = f"{FILES}/.coming-{mark}", f"{FILES}/books/{name} {mark}"
        shutil.rmtree(coming, ignore_errors=True)
        os.mkdir(coming)
        shutil.copyfile(whole, f"{coming}/{name}.epub")
        os.rename(coming, folder)   # all at once, so the engine never sees half a book
        with LOCK:   # the engine only names an author the book marks with a role, and many don't
            S["authors"][mark] = plain(", ".join(authors), 200)
            save()
        mark = None
    SCAN.set()
    WAKE.set()
    return {"duplicate": mark is not None}


def page(path):
    """A page with its scripts written in, and a policy that lets those exact scripts run and no others."""
    text = re.sub(r"/\* include (\S+) \*/", lambda m: open(m[1]).read(), open(path).read())
    allowed = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in re.findall(r"<script>(.*?)</script>", text, re.S))
    return text.encode(), allowed


PAGE, OURS = page("/index.html")
if BASE:
    PAGE, OURS = PAGE.replace(b"<!-- tabs -->", TABS), f"{OURS} {PUBLIC or 'localhost:*'}/tabs.js"
READER, THEIRS = page("/reader.html")
CLOSED = "default-src 'none'; base-uri 'none'; form-action 'none'; "
PAGE_RULES = CLOSED + f"script-src {OURS}; style-src 'unsafe-inline'; img-src 'self'; media-src 'self'; connect-src 'self'; frame-src 'self'; frame-ancestors 'none'"
# Books are strangers' web pages. "sandbox" puts the reader in an origin of its own, with no way to our pages or API, and
# nothing in it may load from, or send to, any address at all.
READER_RULES = CLOSED + f"sandbox allow-scripts; script-src {THEIRS}; style-src 'unsafe-inline'; img-src blob:; font-src blob:; frame-ancestors 'self'"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def parse_request(self):
        """On a site shared with other apps, our own path comes first in every address."""
        if not super().parse_request():
            return False
        if BASE and self.path.split("?")[0] == BASE:
            self.send_response(308)
            self.send_header("Location", BASE + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        if BASE and self.path.startswith(BASE + "/"):
            self.path = self.path[len(BASE):]
        return True

    def head(self, code, kind, size, keep="no-store", rules=CLOSED + "sandbox", **more):
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": str(size), "Cache-Control": keep, "Content-Security-Policy": rules,
                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **more}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()

    def reply(self, code, body, kind="application/json", **more):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.head(code, kind, len(data), **more)
        self.wfile.write(data)

    def allowed(self):
        ok = self.headers.get("Host", "").rsplit(":", 1)[0] in HOSTS and (self.command == "GET" or self.headers.get("X-HomeOS") == "1")
        if not ok:
            self.close_connection = True
            self.reply(403, {"error": "Not available at this address"})
        return ok

    def picture(self, address):
        data, kind = fetch(address, 2**23)
        if kind.split(";")[0] not in ("image/jpeg", "image/png", "image/webp"):
            raise ValueError("not a picture")
        self.reply(200, data, kind, keep="private, max-age=86400")

    def cover(self, item):
        with urllib.request.urlopen(f"http://{ENGINE}/api/items/{item}/cover?width=400&format=jpeg", timeout=60) as r:
            self.reply(200, r.read(), "image/jpeg", keep="private, max-age=86400")

    def file(self, path, kind):
        """Sends a book or an episode straight from the drive, from any point, so seeking works."""
        path = os.path.realpath(path)
        if not path.startswith(FILES + "/") or not os.path.isfile(path):
            need_drive()
            raise Sorry(404, "That file is missing")
        with open(path, "rb") as f:
            whole = os.fstat(f.fileno()).st_size
            start, end, m = 0, whole - 1, re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m[1] or m[2]):
                start = int(m[1]) if m[1] else max(whole - int(m[2]), 0)
                end = min(int(m[2]), whole - 1) if m[1] and m[2] else whole - 1
                if start > end:
                    return self.head(416, kind, 0, Content_Range=f"bytes */{whole}")
                self.head(206, kind, end - start + 1, Accept_Ranges="bytes", Content_Range=f"bytes {start}-{end}/{whole}")
            else:
                self.head(200, kind, whole, Accept_Ranges="bytes")
            f.seek(start)
            left = end - start + 1
            while left:
                try:
                    block = f.read(min(left, 2**18))
                except OSError:   # the drive dropped off part-way: too late to say so, so just hang up
                    block = b""
                if not block:
                    raise ConnectionResetError
                self.wfile.write(block)
                left -= len(block)

    def book(self, item):
        self.file(engine("GET", f"/api/items/{item}?expanded=1")["media"]["ebookFile"]["metadata"]["path"], "application/epub+zip")

    def chapters(self, item, episode):
        e = next((e for e in engine("GET", f"/api/items/{item}?expanded=1")["media"]["episodes"] if e["id"] == episode), None)
        if not e:
            raise Sorry(404, "That isn't here any more")
        self.reply(200, chapters(e))

    def audio(self, item, episode):
        show = engine("GET", f"/api/items/{item}?expanded=1")
        e = next((e for e in show["media"]["episodes"] if e["id"] == episode), None)
        if not e or taken(show, e):
            raise Sorry(404, "That file is missing")
        path = e["audioFile"]["metadata"]["path"]
        self.file(path, SOUND.get(os.path.splitext(path)[1].lower(), "application/octet-stream"))

    def receive(self, whole, at):
        """Adds one piece of a file. A piece sent again replaces the first try."""
        size = int(self.headers.get("Content-Length") or 0)
        os.makedirs(PARTS, exist_ok=True)
        if size < 0 or at < 0:
            raise ValueError("bad size")
        if min(shutil.disk_usage(d).free for d in ("/state", FILES)) - at - size < SPARE:
            raise Sorry(507, "Not enough space left")
        for old in os.scandir(PARTS):   # abandoned uploads
            if old.stat().st_mtime < time.time() - 86400:
                os.remove(old.path)
        if at > (os.path.getsize(whole) if os.path.exists(whole) else 0):
            raise Sorry(409, "Upload lost its place")
        with open(whole, "r+b" if at else "wb") as f:
            f.truncate(at)
            f.seek(at)
            while size:
                block = self.rfile.read(min(size, 2**18))
                if not block:
                    raise ConnectionResetError
                f.write(block)
                size -= len(block)

    def upload(self, q):
        need_drive()
        name = q["name"][0]
        whole = piece(q) if "parts" in q else f"{PARTS}/{secrets.token_hex(16)}"
        try:
            if "parts" not in q:
                if not int(self.headers.get("Content-Length") or 0):
                    raise Sorry(400, "Empty file")
                self.receive(whole, 0)
            self.reply(200, shelve(whole, name))
        finally:
            if os.path.exists(whole):
                os.remove(whole)

    def own(self, q):
        """An episode of the show made here, with what is known of it in the address."""
        size, whole = int(self.headers.get("Content-Length") or 0), f"{PARTS}/{secrets.token_hex(16)}"
        if not 0 < size <= 50 * 2**20:
            raise Sorry(413, "Too big")
        try:
            self.receive(whole, 0)
            own_episode(mcp.parsed(q["about"][0].encode()), whole)
        finally:
            if os.path.exists(whole):
                os.remove(whole)
        self.reply(200, {"ok": True})

    def small(self, most=2**16):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= most:
            raise Sorry(413, "Too big")
        return self.rfile.read(size)

    def place(self, item, episode):
        """Remembers where he stopped: seconds into an episode, or chapter and letter in a book. A place sent late, with the
        time it was reached, never replaces a newer one: the newer one goes back instead. "now" is the device's own clock, which
        may be wrong, so what counts is how long before that the place was reached."""
        b, now = mcp.parsed(self.small()), time.time() * 1000
        when = float(b.get("time", now)) + (now - float(b.get("now", now)))   # in this order, or rounding can lose a millisecond
        if not (math.isfinite(when) and when > 0):
            raise ValueError("bad time")
        when = int(min(when, now))
        if episode:
            at, long = float(b["at"]), float(b["long"])
            if not (math.isfinite(at) and math.isfinite(long) and 0 <= at <= long + 1):
                raise ValueError("bad place")
            new = {"currentTime": at, "duration": long, "progress": min(at / long, 1) if long else 0}
        else:
            if not re.fullmatch(r"\d{1,5}:\d{1,9}", b["place"]) or not 0 <= b["done"] <= 1:
                raise ValueError("bad place")
            new = {"ebookLocation": b["place"], "ebookProgress": b["done"]}
        with LOCK:
            p = progress().get((item, episode))
            newer = p and "time" in b and p["lastUpdate"] > when
            if not newer:
                keep_place(item, episode, new, when, not p)
        if not newer:
            return self.reply(200, {"ok": True, "saved": True})
        self.reply(200, {"ok": True, "saved": False, "time": p["lastUpdate"]} | (
            {"at": p["currentTime"], "long": p["duration"], "done": p["isFinished"]} if episode else {"place": p["ebookLocation"], "done": p["ebookProgress"]}))

    def act(self, path, q):
        m = re.fullmatch(rf"/api/(place|delete|restore)/({UUID})(?:/({UUID}))?", path)
        if path == "/mcp":
            code, body = mcp.answer("books", TOOLS, self.headers, self.small(), (Sorry,))
            return self.reply(code, b"" if body is None else body)
        elif path == "/api/part":
            self.receive(piece(q), int(q["from"][0]))
        elif path == "/api/upload":
            return self.upload(q)
        elif path == "/api/own":
            return self.own(q)
        elif path == "/api/own/state":
            now = mcp.parsed(self.small())
            S["making"] = {"text": plain(now["text"], 300), "working": now["working"] is True, "bad": now["bad"] is True, "at": time.time()}
        elif path == "/api/follow":
            follow(mcp.parsed(self.small())["feed"])
        elif path == "/api/opml":
            found = Outlines(self.small(2**21).decode("utf-8", "replace")).found
            if not found:
                raise Sorry(415, "No podcasts found in that file")
            with LOCK:
                S["waiting"] = list(dict.fromkeys(S["waiting"] + found))[:1000]
                S["failed"] = []
                save()
            WAKE.set()
            return self.reply(200, {"found": len(set(found))})
        elif path == "/api/seen":   # he has read which podcasts couldn't be added
            self.small()
            with LOCK:
                S["failed"] = []
                save()
        elif path == "/api/keep":
            keep = mcp.parsed(self.small())["keep"]
            if type(keep) is not int or not 1 <= keep <= 50:
                raise ValueError("bad number")
            with LOCK:
                S["keep"] = keep
                save()
            DUE.update(s["id"] for s in items("podcasts") if s["id"] not in S["bin"])
            WAKE.set()
        elif m and m[1] == "place":
            return self.place(m[2], m[3])
        elif m and not m[3]:
            self.small()
            if m[1] == "delete":
                show = engine("GET", f"/api/items/{m[2]}")["mediaType"] == "podcast"
                with LOCK:
                    S["bin"][m[2]] = time.time()
                    save()
                if show:
                    engine("GET", f"/api/podcasts/{m[2]}/clear-queue")
            else:
                bring_back(m[2])
        else:
            self.small()
            return self.reply(404, {"error": "Not found"})
        self.reply(200, {"ok": True})

    def handled(self, work):
        """Runs one request. Anything refused closes the connection, as part of the request may still be unread."""
        try:
            return work()
        except Sorry as e:
            code, why = e.code, e.why
        except urllib.error.HTTPError as e:
            print("engine:", e.url, e.code, flush=True)
            code, why = (404, "That isn't here any more") if e.code == 404 else (502, "The engine refused that")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return
        except (OSError, HTTPException) as e:
            print("engine:", e, flush=True)
            code, why = 502, "That didn't answer. Try again in a moment"
        except (ValueError, KeyError, TypeError, IndexError):
            code, why = 400, "Bad request"
        self.close_connection = True
        self.reply(code, {"error": why})

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/health":   # says only yes or no, so the health check may use any host name
            return self.handled(lambda: (engine("GET", "/healthcheck"), need_drive(), self.reply(200, {"ok": True})))
        if not self.allowed():
            return
        m = re.fullmatch(rf"/(cover|book|audio)/({UUID})(?:/({UUID}))?", url.path)
        if url.path == "/":
            self.reply(200, PAGE, "text/html; charset=utf-8", rules=PAGE_RULES)
        elif url.path == "/reader":
            self.reply(200, READER, "text/html; charset=utf-8", rules=READER_RULES)
        elif url.path == "/api/shelf":
            self.handled(lambda: self.reply(200, shelf()))
        elif url.path == "/api/new":
            self.handled(lambda: self.reply(200, new()))
        elif url.path == "/api/find":
            self.handled(lambda: self.reply(200, find(parse_qs(url.query).get("q", [""])[0])))
        elif part := re.fullmatch(rf"/api/chapters/({UUID})/({UUID})", url.path):
            self.handled(lambda: self.chapters(part[1], part[2]))
        elif url.path == "/api/search":
            self.handled(lambda: self.reply(200, search(parse_qs(url.query)["q"][0].strip()[:500])))
        elif re.fullmatch("/art/" + ART, url.path):
            self.handled(lambda: self.picture("https://" + url.path[5:]))
        elif m and (m[1] == "audio") == bool(m[3]):
            self.handled(lambda: self.audio(m[2], m[3]) if m[3] else getattr(self, m[1])(m[2]))
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if self.allowed():
            url = urlparse(self.path)
            self.handled(lambda: self.act(url.path, parse_qs(url.query)))

    def log_message(self, *args):
        pass


def stop(*_):
    """Told to stop, as for an update: look at every show on the next start, as those still waiting for episodes are forgotten."""
    S["look"] = 0
    save()
    os._exit(0)


connect()
signal.signal(signal.SIGTERM, stop)
SCAN.set()   # catches a book filed just before a restart
threading.Thread(target=tend, daemon=True).start()
print("HomeOS Shelf:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
ThreadingHTTPServer(("0.0.0.0", 3700), Handler).serve_forever()
