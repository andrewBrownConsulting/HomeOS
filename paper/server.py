"""HomeOS Paper: a daily newspaper for one reader, made from the papers' public feeds. Claude picks and writes it; without Claude it is made here from the feeds alone."""
import contextlib
import html
import http.client
import json
import math
import os
import random
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import mcp

DATA = os.environ.get("DATA", "/data")
BASE = os.environ.get("BASE_PATH", "")   # such as "/paper", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
HERE = os.path.dirname(os.path.abspath(__file__))
STAND_IN = os.environ.get("TEST_PAPERS")   # test.py only: "127.0.0.1:port" that plays every paper
PACE = float(os.environ.get("PACE", 1.5))   # seconds between two requests to the papers
LONGEST = 25   # seconds one request to them may take
LONDON, HOUR, DAY = ZoneInfo("Europe/London"), 3600, 86400
KEPT_DAYS, KEPT_PICTURES, SHOWN, STORIES, BRIEFS = 60, 150 * 2**20, 700, 16, 6   # back issues, bytes of pictures, items Claude sifts, stories and one-liners in a plain paper
GROUPS, PICKED, PAGES, PAGE_WORDS, ALL_WORDS = 25, 60, 10, 900, 5000   # what the writer gets: groups, items, whole articles a day, words of one, words of all of them
CHAT_LEAVES = 2   # dollars of the month's money that the assistant leaves for the paper
ASKING = threading.Semaphore(2)   # each question to Claude takes about 70 MB while it lasts
ASKS, AHEADS = 3, 20   # times a day "Write today's now" works, and times it writes up tomorrow, once for every change in the calendar

SERVICE = os.environ.get("ANTHROPIC_BASE_URL") or ""   # the Claude service, see claude/README.md. It has the key and counts the money, and ANTHROPIC_API_KEY is only our pass there
KNOWN, KNOWN_AT = {"set": bool(SERVICE), "since": 0, "spent": 0, "monthly": 5, "trouble": ""}, -9
# model, tokens in an answer at most, seconds it may take
JOBS = {"chat": ("claude-opus-5-6", 4000, 120), "ahead": ("claude-opus-5-6", 3000, 60), "podcast": ("claude-opus-5-6", 8000, 240), "sift": ("claude-haiku-5-5", 8000, 240), "write": ("claude-opus-5-6", 16000, 540)}
SIFT_BYTES = 180_000   # stays below 100,000 tokens, where Haiku's price is five times as much
WAITS = [float(w) for w in os.environ.get("WAITS", "300 900").split()]   # before asking again, only when it cost nothing

# The podcast: the voice is our own, in voice/. The Podcasts app is another one, which server/homeos lets us reach, and answers only to its own host name
VOICE, SHELF, SHELF_HOST = (os.environ.get(k) or "" for k in ("VOICE_URL", "SHELF_URL", "SHELF_HOST"))
BEAT, TRIES, PATIENCE = float(os.environ.get("BEAT", 5)), 3, 3 * 3600   # seconds between two looks at the voice, tries a day, and seconds it waits for a quiet moment

# Each paper: its name, the hosts its articles are on, and its sections: name, address of the feed. The first is its front page.
PAPERS = {
    "bbc": ("BBC News", {"www.bbc.co.uk", "www.bbc.com"}, {k: (n, f"https://feeds.bbci.co.uk/{at}rss.xml") for k, n, at in (("top", "Top stories", "news/"), ("uk", "UK", "news/uk/"), ("world", "World", "news/world/"),
        ("politics", "Politics", "news/politics/"), ("business", "Business", "news/business/"), ("technology", "Technology", "news/technology/"), ("science", "Science", "news/science_and_environment/"), ("health", "Health", "news/health/"),
        ("culture", "Culture", "news/entertainment_and_arts/"), ("sport", "Sport", "sport/"))}),
    "guardian": ("The Guardian", {"www.theguardian.com"}, {k: (n, f"https://www.theguardian.com/{at}/rss") for k, n, at in (("top", "Top stories", "uk"), ("world", "World", "world"), ("politics", "Politics", "politics"), ("business", "Business", "uk/business"),
        ("money", "Money", "uk/money"), ("technology", "Technology", "uk/technology"), ("science", "Science", "science"), ("environment", "Environment", "uk/environment"), ("culture", "Culture", "uk/culture"), ("sport", "Sport", "uk/sport"), ("opinion", "Opinion", "uk/commentisfree"))}),
    "nyt": ("New York Times", {"www.nytimes.com"}, {k: (n, f"https://rss.nytimes.com/services/xml/rss/nyt/{at}.xml") for k, n, at in (("top", "Top stories", "HomePage"), ("world", "World", "World"), ("business", "Business", "Business"), ("technology", "Technology", "Technology"),
        ("science", "Science", "Science"), ("health", "Health", "Health"), ("environment", "Environment", "Climate"), ("culture", "Culture", "Arts"))}),
    "independent": ("The Independent", {"www.independent.co.uk"}, {k: (n, f"https://www.independent.co.uk/{at}rss") for k, n, at in (("top", "Top stories", ""), ("uk", "UK", "news/uk/"), ("world", "World", "news/world/"), ("business", "Business", "news/business/"),
        ("technology", "Technology", "tech/"), ("environment", "Environment", "climate-change/"), ("culture", "Culture", "arts-entertainment/"), ("sport", "Sport", "sport/"))}),
    "economist": ("The Economist", {"www.economist.com"}, {k: (n, f"https://www.economist.com/{at}/rss.xml") for k, n, at in (("top", "Latest", "latest"), ("opinion", "Leaders", "leaders"), ("uk", "Britain", "britain"), ("world", "International", "international"), ("business", "Business", "business"),
        ("money", "Finance", "finance-and-economics"), ("science", "Science and technology", "science-and-technology"), ("culture", "Culture", "culture"))}),
}
FEEDS = {f"{p}/{s}": url for p, (_, _, sections) in PAPERS.items() for s, (_, url) in sections.items()}
FEED_HOSTS = {urlsplit(u).netloc for u in FEEDS.values()}
PICTURES = {"ichef.bbci.co.uk", "i.guim.co.uk", "static01.nyt.com", "static.independent.co.uk"}
LABELS = {"top": "News", "uk": "UK"}   # a section's name in a plain paper, where it isn't just its own with a capital
# What an article's own address says about its section
PATHS = {"sport": "sport football athletic", "culture": "culture film music books tv-and-radio stage artanddesign games arts-entertainment arts movies theater", "opinion": "commentisfree opinion voices leaders by-invitation", "technology": "technology tech",
         "business": "business", "money": "money finance-and-economics", "science": "science science-and-technology", "health": "health well", "environment": "environment climate climate-change", "politics": "politics",
         "life": "lifeandstyle life-style food travel fashion style dining", "uk": "uk uk-news britain", "world": "world us-news international us asia europe china africa americas middleeast australia-news united-states the-americas middle-east-and-africa"}
PATHS = {part: section for section, parts in PATHS.items() for part in parts.split()}


class Refused(Exception):
    """A status code, and why."""


class Away(Exception):
    """A paper didn't give what was asked. Has its status code, or None if it couldn't be reached."""


# ---- The papers

def cut(sock):
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)   # wakes whoever is still reading from it
    except OSError:
        pass


def fetch(url, hosts, limit, **headers):
    """The only way out to the internet: only over https, only to these hosts, also after a redirect, with a limit on size and time,
    also on what comes out when it is unpacked. Returns None for the contents if nothing changed since last time."""
    end = time.monotonic() + LONGEST
    for _ in range(5):
        u = urlsplit(url)
        if u.scheme != "https" or u.netloc not in hosts:
            raise Away(403)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        web = http.client.HTTPConnection(STAND_IN, timeout=5) if STAND_IN else http.client.HTTPSConnection(u.netloc, timeout=10)
        clock = None
        try:
            web.connect()
            clock = threading.Timer(max(0, end - time.monotonic()), cut, [web.sock])   # the timeout above only counts the silence between two bytes
            clock.start()
            web.request("GET", f"/{u.netloc}{path}" if STAND_IN else path, None, {"User-Agent": "HomeOS-Paper/1 (one person's news reader)", "Accept-Encoding": "gzip", "Accept-Language": "en-GB,en", **headers})
            r = web.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urljoin(url, r.headers.get("Location", ""))
                continue
            if r.status == 304:
                return None, r.headers
            if r.status != 200:
                raise Away(r.status)
            data, unpack = bytearray(), None
            while block := r.read1(2**16):
                if not data and unpack is None and block[:2] == b"\x1f\x8b":   # some answer gzip even when not asked
                    unpack = zlib.decompressobj(31)
                data += unpack.decompress(block, limit + 1 - len(data)) if unpack else block
                if len(data) > limit or time.monotonic() > end:
                    raise Away(413)
            if time.monotonic() >= end:
                raise Away(413)
            if unpack and not unpack.eof:
                raise Away(422)
            return bytes(data), r.headers
        except (OSError, http.client.HTTPException, ValueError, zlib.error):
            raise Away(None) from None
        finally:
            if clock:
                clock.cancel()
            web.close()
    raise Away(310)


def plain(text, most):
    """Only words: no markup, no control or direction-changing characters, on one line. Takes time in step with the length, also when nothing is ever closed."""
    text = re.sub(r"(?is)<(script|style)\b.*?(</\1>|\Z)|<!--.*?(-->|\Z)", " ", text or "")
    last = text.rfind(">") + 1   # after it no tag can end, so none is looked for
    text = html.unescape(re.sub(r"<[^>]*>", " ", text[:last]) + text[last:])
    return " ".join(re.sub(r"[\ud800-\udfff\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", " ", text).split())[:most].strip()


def when(text):
    """A feed's date in seconds, whatever it looks like, or None."""
    for read in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            d = read((text or "").strip())
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
        except (ValueError, TypeError, OverflowError, IndexError):
            pass


def picture_in(item, paper):
    """The picture a feed gives with an item: its addresses, words for who can't see it, and who made it."""
    found, alt, credit = [], "", ""
    for e in item.iter():
        tag = e.tag.split("}")[-1] if type(e.tag) is str else ""
        if tag in ("content", "thumbnail", "enclosure") and e.get("url"):
            try:
                u, width = urlsplit(e.get("url").strip()), int(re.sub(r"\D", "", e.get("width") or "") or 0)
                if u.scheme == "https" and u.netloc in PICTURES and len(e.get("url")) < 1000 and not re.search(r"[\s\x00-\x1f\x7f]|[^\x00-\x7f]", e.get("url").strip()):
                    found.append((width, e.get("url").strip()))
            except ValueError:
                pass
        elif tag == "credit" and not credit:
            credit = plain(e.text, 120)
        elif tag in ("text", "description") and "search.yahoo.com/mrss" in e.tag and not alt:
            alt = plain(e.text, 300)
    return {"urls": [u for _, u in sorted(found)][-4:], "alt": alt, "credit": credit} if found else None


def read_feed(raw, key):
    """The items in a feed. All of it is only text to us."""
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw or b"\0" in raw:   # no feed needs these, and a bomb does. The last is how it would look in another alphabet
        raise Away(422)
    paper, found = key.split("/")[0], []
    try:
        items = ET.fromstring(raw).findall("./channel/item")
    except (ET.ParseError, ValueError, LookupError):
        raise Away(422) from None
    for place, e in enumerate(items[:400]):
        try:
            u = urlsplit((e.findtext("link") or "").strip())
            title = plain(e.findtext("title"), 250)
            if u.scheme != "https" or u.netloc not in PAPERS[paper][1] or not title or not re.fullmatch(r"/[\w./%~+,;:@!$&'()*=-]*", u.path, re.A):
                continue
            text = re.sub(r"\s*Continue reading\.*$", "", plain(e.findtext("description"), 6000))
            about = " ".join(plain(c.text, 60) for c in e.findall("category")[:12])
            found.append({"url": f"https://{u.netloc}{u.path}"[:500], "title": title, "text": text, "about": about, "at": when(e.findtext("pubDate")), "place": place, "picture": picture_in(e, paper)})
        except (ValueError, TypeError):
            pass   # one odd item doesn't spoil the rest
    if not found and items:
        raise Away(422)
    return found


def section_of(item):
    """Where an item belongs, from its address, or else from the feed it was in."""
    parts = [p for p in urlsplit(item["url"]).path.lower().split("/") if p and not p.isdigit()]
    parts = [p for p in parts if p not in ("news", "articles", "live", "interactive", "video")][:3]
    if "politics" in parts and "us-politics" not in parts and "us" not in parts:
        return "politics"
    return next((PATHS[p] for p in parts if p in PATHS), None) or next((f.split("/")[1] for f in item["feeds"].split() if not f.endswith("/top")), "top")


class Article(HTMLParser):
    """The article's own paragraphs in one of The Independent's pages: those right inside its main part, or else all without a class in <article>."""
    EMPTY = set("area base br col embed hr img input link meta param source track wbr".split())
    SKIP = set("aside figure form nav footer header button script style svg ul ol noscript template".split())

    def __init__(self):
        super().__init__()
        self.open, self.main, self.taking, self.right, self.loose, self.paid = [], 0, None, [], [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and "data-is-premium" in attrs:
            self.paid = attrs["data-is-premium"] != "false"
        if tag == "p" and self.open and self.open[-1] == "p":   # one that was never closed
            self.handle_endtag("p")
        if attrs.get("id") == "main" and "article" in self.open and not self.main:
            self.main = len(self.open) + 1
        elif tag == "p" and "article" in self.open and not self.SKIP & set(self.open):
            self.taking = ("right" if self.main and len(self.open) == self.main else "" if attrs.get("class") else "loose", [])
        if tag not in self.EMPTY:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag in self.open:
            while self.open.pop() != tag:
                pass
            if self.taking and tag == "p":
                where, text = self.taking
                if where and (text := plain(html.escape("".join(text)), 5000)):
                    getattr(self, where).append(text)
                self.taking = None
            if self.main and len(self.open) < self.main:
                self.main = -1   # the main part is over

    def handle_data(self, data):
        if self.taking:
            self.taking[1].append(data)


def article_in(page):
    """The words of an article page, or nothing if it is only for subscribers or can't be made out."""
    text = page.decode("utf-8", "replace")
    a = Article()
    a.feed(text), a.close()
    if a.paid or re.search(r'"isAccessibleForFree"\s*:\s*"?false', text, re.I):
        return ""
    found = " ".join(a.right or a.loose).split()
    return " ".join(found) if len(found) >= 60 else ""


def allowed(robots, path, names=("homeos-paper", "claudebot", "claude-user", "anthropic-ai")):
    """Whether robots.txt lets us read this page. What it says to Claude's own readers counts too, since Claude gets the text."""
    groups, now, fresh = {}, [], True
    for line in robots.splitlines():
        field, _, value = (s.strip() for s in line.split("#")[0].partition(":"))
        if field.lower() == "user-agent":
            now = [value.lower()] if fresh is False or not now else now + [value.lower()]
            fresh = True
        elif field.lower() in ("allow", "disallow"):
            fresh = False
            for n in now:
                groups.setdefault(n, []).append((value, field.lower() == "allow"))
    def fit(rule):
        first, *rest = rule.removesuffix("$").split("*")
        if not path.startswith(first):
            return False
        at = len(first)
        for part in rest:
            if (found := path.find(part, at)) < 0:
                return False
            at = found + len(part)
        return not rule.endswith("$") or (path.endswith(rest[-1]) if rest else at == len(path))
    def says(name):
        rules = groups.get(name, groups.get("*", []))
        fits = [(len(v), yes) for v, yes in rules if v and fit(v)]
        return max(fits, default=(0, True))[1]
    return all(says(n) for n in names)


# ---- What is kept

os.makedirs(DATA + "/pictures", exist_ok=True)
DB, LOCK = sqlite3.connect(DATA + "/paper.db", check_same_thread=False, isolation_level=None), threading.RLock()
DB.row_factory = sqlite3.Row
DB.executescript("""
CREATE TABLE IF NOT EXISTS feeds (key TEXT PRIMARY KEY, due REAL DEFAULT 0, good REAL DEFAULT 0, fails INT DEFAULT 0, tag TEXT, changed TEXT);
CREATE TABLE IF NOT EXISTS items (url TEXT PRIMARY KEY, paper TEXT, feeds TEXT, title TEXT, text TEXT, about TEXT, at REAL, place INT, picture TEXT, page TEXT, listed REAL);
CREATE TABLE IF NOT EXISTS editions (day TEXT PRIMARY KEY, at REAL, kind TEXT, why TEXT, paper TEXT);
CREATE TABLE IF NOT EXISTS pictures (id TEXT PRIMARY KEY, urls TEXT, at REAL);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT);""")
NOBODY = {"bio": "", "interests": [], "version": 0}


def db(sql, *args):
    with LOCK:
        return [dict(r) for r in DB.execute(sql, args)]


def setting(name, other):
    found = db("SELECT value FROM settings WHERE name = ?", name)
    return json.loads(found[0]["value"]) if found else other


def set_(name, value):
    db("INSERT OR REPLACE INTO settings VALUES (?, ?)", name, json.dumps(value, ensure_ascii=False))


def wanted():
    """The feeds that aren't switched off, by section or by paper."""
    off = set(setting("off", []))
    return [k for k in FEEDS if k not in off and k.split("/")[0] not in off]


READING = threading.Lock()   # one request to the papers at a time


def update(key):
    """Reads one feed. After a failure it waits longer each time."""
    now, had = time.time(), db("SELECT * FROM feeds WHERE key = ?", key)[0]
    db("UPDATE feeds SET due = ? WHERE key = ?", now + HOUR, key)   # first, so that whatever goes wrong, the paper isn't asked again and again
    try:
        raw, h = fetch(FEEDS[key], FEED_HOSTS, 3 * 2**20, **{k: v for k, v in (("If-None-Match", had["tag"]), ("If-Modified-Since", had["changed"])) if v})
        found = read_feed(raw, key) if raw is not None else []
    except Away as e:
        db("UPDATE feeds SET fails = fails + 1, due = ? + min(?, 1800 * (1 << min(fails, 6))) WHERE key = ?", now, DAY, key)
        print("feed:", key, e.args[0] or "can't be reached", flush=True)
        return
    with LOCK, DB:
        DB.execute("BEGIN")
        for i in found:
            at = min(i["at"], now) if i["at"] else now   # without a date it counts from when it was first seen
            if at < now - 3 * DAY:
                continue
            db("""INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?) ON CONFLICT (url) DO UPDATE SET title = excluded.title, text = excluded.text, about = excluded.about, picture = coalesce(excluded.picture, picture), listed = excluded.listed,
                  at = CASE WHEN ? THEN excluded.at ELSE at END, place = min(place, excluded.place), feeds = CASE WHEN instr(feeds, excluded.feeds) THEN feeds ELSE feeds || excluded.feeds END""",
               i["url"], key.split("/")[0], f" {key} ", i["title"], i["text"], i["about"], at, i["place"] if key.endswith("/top") else 999, json.dumps(i["picture"]) if i["picture"] else None, now, bool(i["at"]))
        # about five times a day, never all at once
        db("UPDATE feeds SET fails = 0, good = ?, due = ? + ?, tag = CASE WHEN ? THEN ? ELSE tag END, changed = CASE WHEN ? THEN ? ELSE changed END WHERE key = ?", now, now, random.uniform(4, 6) * HOUR,
           raw is not None, h.get("ETag"), raw is not None, h.get("Last-Modified"), key)


def tidy():
    db("DELETE FROM items WHERE listed < ? OR at < ?", time.time() - 3 * DAY, time.time() - 4 * DAY)
    db("DELETE FROM editions WHERE day < ?", f"{datetime.now(LONDON) - timedelta(days=KEPT_DAYS):%F}")
    used = set(re.findall(r'"picture": \{"id": "([0-9a-f]{24})"', " ".join(e["paper"] for e in db("SELECT paper FROM editions"))))
    for p in db("SELECT id FROM pictures"):
        if p["id"] not in used:
            db("DELETE FROM pictures WHERE id = ?", p["id"])
    room, folder = KEPT_PICTURES, DATA + "/pictures/"
    for name, size in sorted(((n, os.path.getsize(folder + n)) for n in os.listdir(folder)), key=lambda f: -os.path.getmtime(folder + f[0])):
        room -= size
        if name not in used or room < 0:   # oldest first
            os.remove(folder + name)


def keep_up():
    """One feed at a time, for ever."""
    for k in FEEDS:   # spread out from the first day on
        db("INSERT OR IGNORE INTO feeds (key) VALUES (?)", k)
    tidied = 0
    while True:
        try:
            if time.time() > tidied + HOUR and not MAKING:
                tidy()
                tidied = time.time()
            with READING:
                if ready := {f["key"] for f in db("SELECT key FROM feeds WHERE due <= ?", time.time())} & set(wanted()):
                    update(random.choice(sorted(ready)))
                    time.sleep(PACE)
                    continue
        except Exception as e:   # this must outlive anything a feed throws at it
            print("failed:", repr(e), flush=True)
            time.sleep(60)
        time.sleep(min(PACE, 1))


def refresh():
    """Before a paper is made: reads again what was last read a while ago, and waits for it. Feeds in trouble keep waiting their turn."""
    for k in random.sample(w := wanted(), len(w)):
        with READING:
            f = db("SELECT * FROM feeds WHERE key = ?", k)[0]
            if f["fails"] == 0 and f["good"] < time.time() - 1.5 * HOUR or f["due"] <= time.time():
                update(k)
                time.sleep(PACE)


# ---- Choosing without Claude, with plain words and dates

STOP = set("""a about after again against all also am amid among an and any are as at back be because been before being best between but by can could day days did do does dont down each even ever every few first for from full get
gets go goes going good got great had has have he her here him his how i if im in into is it its just know last latest less let life like live long look lot made make makes making man many may me more most much my need never new news
next no not now of off old on one only or other our out over own part people really reveal reveals said say says see set she should show shows since so some still such take takes tell than that thats the their them then there these they
thing things think this those three through time to today too top two uk under up us use using very want wants was way we week well were what when where which while who why will with work world would year years yet you your
always come comes run runs running ride rides eat work works working buy cost costs year's month months monday tuesday wednesday thursday friday saturday sunday anything children city company especially enjoy everything family favourite friends fun hand hands happy help home house husband interested job keen kids large learn learning living love married moved place plays quite reading
small sometimes spare started stories story town try trying usually wife young""".split())
LITTLE = set("a about an and any are as at be but by do for from how i in into is it its me my of on or our out so that the their them then they things this to up we what with you your".split())   # all that is left out of an interest
DULL = re.compile(r"\b(crossword|sudoku|quiz|wordle|connections (hints|answers)|horoscopes?|newsletter|sign up|podcast|in pictures|cartoon|best deals|discount codes?|how to watch|tv tonight|corrections and clarifications)\b|\b(live|video|as it happened)$", re.I)
dull = lambda i: DULL.search(i["title"]) or "daily podcast" in i["text"]
SOFT = {"sport", "culture", "life", "opinion"}
ALSO = {"tech": "technology", "finance": "money", "economy": "business", "climate": "environment", "arts": "culture", "sports": "sport"}   # other words for a section


def words(text, but=STOP):
    """The telling words in a text by their root, so that "sailing" finds "sail" and "boats" finds "boat"."""
    found = {}
    for w in re.findall(r"\w+", re.sub(r"['’]s?\b", "", text.lower())):
        if w in but or len(w) < 2 or re.fullmatch(r"\d{1,2}|(19|20)\d\d", w):
            continue
        root = w
        if w.endswith("ies") and len(w) > 5:
            root = w[:-3] + "y"
        elif w.endswith("ing") and len(w) > 5 and re.search("[aeiouy]", w[:-3]):
            root = re.sub(r"([^ls])\1$", r"\1", w[:-3])
        elif re.search(r"(ch|sh|x|ss)es$", w):
            root = w[:-2]
        elif re.search(r"[^sui]s$", w) and len(w) > 3:
            root = w[:-1]
        found.setdefault(root.removesuffix("e") if len(root) > 4 else root, w)
    return found


def todays(day):
    """The last day's items from what is switched on, the newest first, without what the paper of the day before already told."""
    on = set(wanted())
    papers, off = {k.split("/")[0] for k in on}, set(FEEDS) - on
    told = {s["url"] for e in db("SELECT paper FROM editions WHERE day < ? ORDER BY day DESC LIMIT 1", day) for story in json.loads(e["paper"])["stories"] for s in story["sources"]}
    had, items = set(), []
    for i in db("SELECT * FROM items ORDER BY at DESC"):
        i["section"], same = section_of(i), (i["paper"], re.sub(r"\W+", " ", i["title"].lower()))
        if i["paper"] in papers and set(i["feeds"].split()) & on and f"{i['paper']}/{i['section']}" not in off and i["url"] not in told and same not in had:
            had.add(same)
            i["picture"] = json.loads(i["picture"] or "null")
            i["opinion"] = i["section"] == "opinion"
            items.append(i)
    fresh = [i for i in items if i["at"] > time.time() - 26 * HOUR]
    return fresh if len(fresh) >= 40 else [i for i in items if i["at"] > time.time() - 50 * HOUR]


def note_usual(day, items):
    """Keeps how much of the headlines each word usually has, so that a name that is there every day isn't taken for big news, and a sudden one is."""
    def share(items):
        n = Counter(w for i in items for w in words(i["title"]))
        return {w: c / max(50, len(items)) for w, c in n.items() if c > 1}
    had, now = setting("usual", None), share(items)
    if not had:   # the first time, from what the feeds still have of the days before
        before = share(db("SELECT title FROM items WHERE at < ?", time.time() - 26 * HOUR))
    elif had["day"] == day:
        before = had["before"]
    else:
        before = {w: v for w in had["before"] | had["now"] if (v := .93 * had["before"].get(w, 0) + .07 * had["now"].get(w, 0)) > .001}
    set_("usual", {"day": day, "before": before, "now": now})


def names_in(items):
    """The words that are names: in the texts they nearly always have a capital, also in the middle of a sentence."""
    big, small = Counter(), Counter()
    for i in items:
        for w in re.findall(r"[^\s.!?:–—”\"]\s+[‘“'\"(]?([^\W\d]\w+)", i["text"]):
            (big if w[0].isupper() else small).update(list(words(w)))
    return {w for w in big if big[w] >= 3 * small[w]}


def liking(items, me):
    """For each item: points for what he wrote, and how many different signs of it there are. One word that happens to be the same is a weak sign."""
    bio = " ".join(s for s in re.split(r"[.!?;\n]+|\bbut\b", me["bio"]) if not re.search(r"n['’]t\b|\b(not|no|never|hate|dislike|bores?|bored|without)\b", s, re.I))
    about, found = words(bio), []
    interests = [("-".join(i.lower().split()), words(i, LITTLE) or words(i, ())) for i in me["interests"]]
    one = lambda w: w.removesuffix("s")
    for i in items:
        title, text = words(i["title"], LITTLE), words(f"{i['text'][:400]} {i['about']}", LITTLE)
        where = {i["section"], *urlsplit(i["url"]).path.lower().split("/")[:-1]}
        points = signs = 0
        for name, ws in interests:
            if ALSO.get(name, name) in where:
                points, signs = points + 1.5, signs + 1
            if ws and all(w in title or w in text for w in ws):
                # "sails through" isn't sailing, and "work" says little
                sure = not all(w in STOP for w in ws.values()) and all(one(f) in (one(title.get(w, "")), one(text.get(w, ""))) or not (f + title.get(w, text.get(w, ""))).count("ing") for w, f in ws.items())
                points += (3 if sure else 1) * sum(1 if w in title else .5 for w in ws) / len(ws)
                signs += len(ws) if sure else 0
        mine = [1 if w in title else .5 for w in about if w in title or w in text]
        found.append((min(7, points + min(3, .8 * sum(mine))), signs + len(mine)))
    return found


def rank(items, me, most):
    """The plain way to choose: words in common with what he wrote, how many papers tell it, and variety. Returns groups of items on the same event, the best first, and as the first one that is fit to lead."""
    if not items:
        return []
    every = range(len(items))
    has = [{**dict.fromkeys(words(i["about"]), .5), **dict.fromkeys(words(i["text"][:400]), .5), **dict.fromkeys(words(i["title"]), 1)} for i in items]
    known = Counter(w for h in has for w in h)
    rare = {w: math.log(1 + len(items) / n) for w, n in known.items()}
    size = [math.sqrt(sum((v * rare[w]) ** 2 for w, v in h.items())) or 1 for h in has]
    near = lambda a, b: sum(v * has[b][w] * rare[w] ** 2 for w, v in has[a].items() if w in has[b]) / size[a] / size[b]
    names = {w for w in names_in(items) if known[w] <= max(3, .03 * len(items))}   # those that few items have
    who = [names & h.keys() for h in has]
    # The same event: much in common, and also a name. Without one it takes more, and not each a name of its own: two murders share every other word
    same = lambda a, b: a != b and (n := near(a, b)) > .3 and (bool(who[a] & who[b]) or n > .35 and not (who[a] and who[b]))
    alike = [[b for b in every if same(a, b)] for a in every]

    told = {}   # the items that have a word in the headline: one that most papers have today is the day's big news
    for a in every:
        for w in words(items[a]["title"]):
            told.setdefault(w, set()).add(a)
    usual, huge = setting("usual", {}).get("before", {}), len(items) / 10
    told = {w: s for w, s in told.items() if len(s) <= huge or len(s) / len(items) > 3 * (usual.get(w, 0) + .01)}   # but not one that is there every day
    event, bonus, main, free = [None] * len(items), [0] * len(items), {}, set(every)
    weight = lambda w: (len({items[a]["paper"] for a in told[w] & free}) - 2) * math.log2(len(told[w] & free) or 1) * .3
    while told and weight(w := max(told, key=lambda w: (weight(w), w))) > 0:   # the biggest first, and what belongs to it doesn't count for another
        its, worth, is_huge = told[w] & free, weight(w), len(told[w] & free) > huge
        if is_huge:   # one story tells what happened, the one most like all the others, and at most two go with it
            its |= {a for a in free if any(x.startswith(w) for x in has[a])}
            fit = [a for a in its if w in words(items[a]["title"]) and not items[a]["opinion"] and not dull(items[a])]
            if fit:
                main[w] = max(fit, key=lambda a: sum(near(a, b) for b in its) / len(its) * (1.3 if items[a]["place"] < 15 else 1))
        for a in its:
            event[a], bonus[a] = w, 6 if main.get(w) == a else 1.5 if is_huge else min(4, worth)
        free -= its
        del told[w]

    likes, score = liking(items, me), []
    for a, i in enumerate(items):
        liked, signs = likes[a]
        papers = len({items[b]["paper"] for b in alike[a]} - {i["paper"]})
        score.append(liked + max(bonus[a], min(4, 1.3 * papers + bonus[a])) + (1.5 * (1 - i["place"] / 30) if i["place"] < 30 else 0) + .5 * (i["at"] - time.time()) / DAY - (2 if i["section"] in SOFT and liked < 1.5 else 0) - (6 if dull(i) else 0) + (.3 if i["picture"] else 0))
        likes[a] = liked, signs + papers
    lead = lambda n: (0 if likes[n][1] > 1 else -max(0, likes[n][0] - .8) - (2 if items[n]["section"] in SOFT else 0)) + (1.5 if items[n]["picture"] else 0)   # never by one chance word
    left, groups, paper, part, close = set(every), [], Counter(), Counter(), [0] * len(items)
    times = Counter()   # stories so far on the same big news
    while left and len(groups) < most:
        a = max(left, key=lambda n: score[n] - .35 * paper[items[n]["paper"]] - .35 * part[items[n]["section"]] - 6 * close[n] - (.9 * times[event[n]] if event[n] else 0) + (0 if groups else lead(n)))
        with_it = []
        for b in sorted(alike[a], key=lambda b: -near(a, b)):
            if b in left and items[b]["paper"] not in {items[x]["paper"] for x in (a, *with_it)}:
                with_it.append(b)
        groups.append([items[x] for x in (a, *with_it)])
        left -= {a, *alike[a]}
        paper[items[a]["paper"]] += 1
        part[items[a]["section"]] += 1
        times[event[a]] += 1
        if event[a] in main and times[event[a]] > 2:
            left = {n for n in left if event[n] != event[a]}
        for n in left:
            close[n] = max(close[n], near(a, n))
    return groups


# ---- Claude

TROUBLE, AGAIN = "", False   # what went wrong with Claude last time, and whether asking again is safe: only when it cost nothing


def service(fresh=False):
    """What the Claude service says about us: whether it has a key and since when, dollars spent this month, how many there are, and what went wrong last. When it can't be reached, what it said before."""
    global KNOWN, KNOWN_AT
    if SERVICE and (fresh or time.monotonic() - KNOWN_AT > 2):
        try:
            with urllib.request.urlopen(urllib.request.Request(SERVICE + "/about", headers={"x-api-key": os.environ.get("ANTHROPIC_API_KEY", "")}), timeout=3) as r:
                KNOWN = json.load(r)
        except (OSError, ValueError):
            KNOWN = {**KNOWN, "trouble": "away"}
        KNOWN_AT = time.monotonic()
    return KNOWN


def paid(job, **ask):
    """What claude.py brings back. The Claude service keeps to the month's money."""
    model, most, seconds = JOBS[job]
    try:
        with ASKING:
            p = subprocess.run([sys.executable, HERE + "/claude.py"], input=json.dumps({"job": job, "model": model, "most": most, "seconds": seconds, **ask}), capture_output=True, text=True, timeout=seconds + 30)
        got = json.loads(p.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        got = {"error": "broken", "free": False}
    if "error" in got:
        print(f"claude: {job}", got["error"], got.get("code", ""), flush=True)
    service(True)   # so that the page shows what it cost at once
    return got


def chat(q):
    """The next turn of the assistant on every page. The page keeps the conversation and uses the tools: the apps can't reach each other."""
    if not service()["set"]:
        return {"error": "nokey"}
    names = [t["name"] for t in q["tools"]]
    if not 0 < len(names) <= 80 or len(set(names)) < len(names) or not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", n) for n in names) or any(set(t) != {"name", "description", "input_schema"} for t in q["tools"]):
        raise ValueError("no such tools")
    kinds = {"user": {"text", "tool_result"}, "assistant": {"text", "thinking", "redacted_thinking", "tool_use"}}
    for n, m in enumerate(q["messages"]):
        if set(m) != {"role", "content"} or m["role"] != ("assistant" if n % 2 else "user") or not m["content"] or any(b["type"] not in kinds[m["role"]] for b in m["content"]):
            raise ValueError("no such conversation")
        for b in m["content"] if m["role"] == "user" else ():   # nothing that Claude would fetch, as its size isn't in the money put aside
            inside = [b] if b["type"] == "text" else b["content"]
            if set(b) - {"type", "text", "tool_use_id", "content", "is_error"} or any(set(i) != {"type", "text"} or i["type"] != "text" or type(i["text"]) is not str for i in inside):
                raise ValueError("no such conversation")
    if len(q["messages"]) % 2 == 0:
        raise ValueError("nothing to answer")
    got = paid("chat", leave=CHAT_LEAVES, tools=q["tools"], messages=q["messages"])
    return got["answer"] if "answer" in got else {"error": got["error"]}


def ask_claude(job, text):
    """What Claude answers, or None."""
    global TROUBLE, AGAIN
    ours = job != "ahead"   # an agenda that fails says nothing about the paper, which may be on its way at the same time
    if ours:
        AGAIN = False
    if not service()["set"]:   # it was taken away meanwhile
        TROUBLE = "nokey" if ours else TROUBLE
        return None
    got = paid(job, text=text)
    if not ours:
        return got.get("answer")
    TROUBLE = got.get("error", "")
    AGAIN = TROUBLE in ("busy", "away") and bool(got.get("free"))
    return got.get("answer")


AHEAD, AHEAD_FAILED = threading.Lock(), {}


def ahead(q):
    """Tomorrow in words, from the events that the front page read in the calendar. The text is null when there is none: the front page shows the
    events themselves in any case. The same day with the same events is written once."""
    day, lines, times = date.fromisoformat(q["day"]), [], set()
    if abs((day - datetime.now(LONDON).date()).days) > 3 or not 0 < len(q["events"]) <= 40:
        raise ValueError("not a day to write up")
    for e in q["events"]:
        a, b = (datetime.fromisoformat(e[k]) for k in ("start", "end"))
        if type(e["allday"]) is not bool or a.tzinfo or b.tzinfo:
            raise ValueError("no such event")
        if e["allday"]:
            n, days = (day - a.date()).days + 1, (b - a).days
            when = "all day" + (f", day {n} of {days}" if days > 1 else "")
        else:
            here = [f"{t:%H:%M}" if t.date() == day else None for t in (a, b)]
            midnight = b == datetime.combine(day + timedelta(days=1), datetime.min.time())
            if midnight and here[0] == "00:00":
                here[0] = None
            times |= {t for t in here if t} | ({"00:00", "24:00"} if midnight else set())
            when = "all day" if not any(here) else f"until {here[1]}, since the day before" if not here[0] else here[0] + (" to midnight" if midnight else f", and goes on until {b:%A}" if not here[1] else " to " + here[1] if b > a else "")
        name, place = (" ".join(str(e[k]).split())[:200] for k in ("title", "place"))
        lines.append(f"- {when}: {name or '(no name)'}{f' (place: {place})' if place else ''}")
    text = f"The day: {day:%A %-d %B %Y}\n\nThe calendar:\n" + "\n".join(lines)
    same = sha256(text.encode()).hexdigest()
    with AHEAD:   # two pages open at once ask one after the other, and the second finds it written
        was, today = setting("ahead", {}), f"{datetime.now(LONDON):%F}"
        texts, times_ = was.get("texts", {}), was.get("times", 0) if was.get("on") == today else 0
        if same in texts:
            return {"text": texts[same]}
        if not service()["set"] or times_ >= AHEADS or AHEAD_FAILED.get(same, 0) > time.time():
            return {"text": None}
        got = ask_claude("ahead", text)
        said = str(got["text"]).strip() if isinstance(got, dict) and "text" in got else ""
        clock = r"\b\d{1,2}[:.]\d\d\b|\b\d{1,2} ?[ap]\.?m\b|\bo['’]clock\b|\b(?:half|quarter) (?:past|to)\b"
        wrong = set(re.findall(clock, said.lower())) - times - set(re.findall(clock, "\n".join(lines).lower()))   # a time may also be part of a name
        if not said or len(said) > 1500 or wrong or re.search(r"https?:|www\.", said):
            AHEAD_FAILED[same] = time.time() + 1800
            set_("ahead", {"texts": texts, "on": today, "times": times_ + 1})
            print("no agenda:", "a wrong time" if wrong else "nothing usable", flush=True)
            return {"text": None}
        set_("ahead", {"texts": dict([*texts.items(), (same, said)][-20:]), "on": today, "times": times_ + 1})
        return {"text": said}


def ask_patiently(job, text):
    """Asks again later, but only when Claude was too busy or couldn't be reached at all, which costs nothing."""
    for wait in (*WAITS, None):
        got = ask_claude(job, text)
        if not AGAIN or wait is None:
            return got
        time.sleep(wait)


def about_him(me):
    return f"What the reader says about themselves:\n{me['bio'].strip() or '(nothing yet)'}\n\nWhat they are interested in: {', '.join(me['interests']) or '(nothing yet)'}\n\nNow it is {datetime.now(LONDON):%A %-d %B %Y, %H:%M} in London.\n\nThe items"


def label(i):
    return f"{PAPERS[i['paper']][0]}, {datetime.fromtimestamp(i['at'], LONDON):%A %H:%M}{', opinion' if i['opinion'] else ''}"


def sift(items, me):
    """Haiku's pick of all the items, in groups by event. If that comes to nothing, the plain way picks."""
    items, lines, size = [i for i in items if not dull(i)][:SHOWN], [], 0
    for n, i in enumerate(items):
        line = f"{n}. {label(i)}, {i['section']}: {i['title'][:160]} | {i['text'][:180]}"
        if (size := size + len(line.encode()) + 1) > SIFT_BYTES:
            break
        lines.append(line)
    got = ask_patiently("sift", about_him(me) + ", as number. paper, time, section: headline | start of its text\n" + "\n".join(lines))
    groups, had = [], set()
    try:
        for g in sorted(got["groups"], key=lambda g: -g["weight"]) if got else []:
            numbers = [n for n in dict.fromkeys(g["items"]) if 0 <= n < len(lines) and n not in had][:5]
            had.update(numbers)
            if numbers:
                groups.append(([items[n] for n in numbers], plain(g["section"], 30), max(1, min(g["weight"], 10))))
    except (TypeError, KeyError, AttributeError) as e:   # not the shape that was asked for
        print("sift:", repr(e), flush=True)
        groups = []
    if len(groups) < 8 and TROUBLE not in ("money", "key", "credit"):
        print("sift: the plain way picks instead", flush=True)
        groups = [(g[:5], LABELS.get(g[0]["section"], g[0]["section"].capitalize()), max(1, 10 - n // 2)) for n, g in enumerate(rank(items, me, GROUPS))]
    left = PICKED
    for n, (g, *rest) in enumerate(groups := groups[:GROUPS]):
        groups[n] = (g[:max(0, left)], *rest)
        left -= len(groups[n][0])
    return [g for g in groups if g[0]]


def read_pages(groups):
    """The whole articles for what was picked, only from The Independent, which allows it. The others' robots.txt and terms don't, so their pages are never opened."""
    items = [i for g, *_ in groups for i in g if i["paper"] == "independent"]
    day, count = f"{datetime.now(LONDON):%F}", setting("pages", {})
    count, robots = count["times"] if count.get("day") == day else 0, None
    for i in items:
        if i["page"] is not None or count >= PAGES:
            continue
        with READING:
            try:
                if robots is None:
                    raw, _ = fetch("https://www.independent.co.uk/robots.txt", PAPERS["independent"][1], 2**19)
                    robots = raw.decode("utf-8", "replace")
                    time.sleep(PACE * 2)
                if not allowed(robots, urlsplit(i["url"]).path):
                    continue
                count += 1
                set_("pages", {"day": day, "times": count})
                raw, _ = fetch(i["url"], PAPERS["independent"][1], 3 * 2**20)
                i["page"] = " ".join(article_in(raw).split()[:PAGE_WORDS])
                db("UPDATE items SET page = ? WHERE url = ?", i["page"], i["url"])
            except Away as e:
                print("article:", e.args[0] or "can't be reached", flush=True)
                if robots is None:
                    return   # without its rules, nothing is read
            except Exception as e:   # a page can hold anything
                print("article:", repr(e), flush=True)
            time.sleep(PACE * 2)


def bare(text):
    return " ".join(re.findall(r"\w+", re.sub(r"['’]", "", text.lower())))


def quoted(text):
    """What a text puts in quotation marks. A single mark can also be an apostrophe: one after a letter s may be either, any other that ends a word closes the quote."""
    found = [[q] for q in re.findall(r'["“]([^"“”]*)["”]', text)]
    for part in re.split(r"(?:^|(?<=[\s(\[“\"—–-]))(?:‘|'(?!\d0s|em\b|til\b|tis\b|cause\b))(?=\S)", text)[1:]:
        ends = []
        for m in re.finditer(r"(?<=\S)['’](?!\w)", part):
            ends.append(part[:m.start()])
            if not re.search(r"s$", ends[-1]) or not re.match(r"\s\w", part[m.end():]):
                break
        else:
            ends = ends[:1]   # no sure end, so the first is the likely one
        if ends:
            found.append(ends)
    return found


def honest(text, sources):
    """Whether a text keeps to its sources where that can be checked: no quote of two words or more that isn't there, no long run of words copied, no web address."""
    given = " " + bare(" ".join(f"{i['title']} {i['text']} {i['page'] or ''}" for i in sources)) + " "
    there = lambda q: all(len(bare(p).split()) < 2 or f" {bare(p)} " in given for p in re.split(r"\.\.\.|…|\[[^\]]*\]", q))
    for ends in quoted(text):
        if not there(ends[-1]) and not any(there(q) and len(bare(q).split()) > 1 for q in ends):
            return False
    own = bare(re.sub(r'["“]([^"“”]*)["”]', " | ", text)).split()
    return not re.search(r"https?:|www\.", text) and not any(f" {' '.join(own[n:n + 14])} " in given for n in range(len(own) - 13))


def link(i):
    return {"paper": PAPERS[i["paper"]][0], "title": i["title"], "url": i["url"]}


def compose(groups, me):
    """Opus writes the paper. Its numbers become links here, and what has none, or isn't honest, is dropped."""
    global TROUBLE
    items, parts = [], []
    share = min(PAGE_WORDS, ALL_WORDS // max(1, sum(bool(i["page"]) for g, *_ in groups for i in g)))
    for g, section, weight in groups:
        parts.append(f"\nGroup: {section}, weight {weight}")
        for i in g:
            items.append(i)
            text = " ".join(i["page"].split()[:share]) if i["page"] else i["text"]
            parts.append(f"[{len(items)}] {label(i)}: {i['title']} | {i['text'] + ' | ' if i['page'] else ''}{text or '(no text)'}")
    got = ask_patiently("write", about_him(me) + ", in groups, as [number] paper, time: headline | text\n" + "\n".join(parts))
    if got is None:
        return None
    is_story = lambda s, *texts: type(s) is dict and type(s.get("sources")) is list and all(type(s.get(k)) is str for k in texts)
    told, short = ((got.get(k) if type(got) is dict else None) for k in ("stories", "briefs"))
    told = [s for s in told if is_story(s, "section", "headline", "text")] if type(told) is list else []
    short = [b for b in short if is_story(b, "text")] if type(short) is list else []
    of = lambda s: [items[n - 1] for n in dict.fromkeys(n for n in s["sources"] if type(n) is int) if 0 < n <= len(items)]
    stories, briefs, used = [], [], set()
    for s in told[:20]:
        sources, headline, text = of(s), plain(html.escape(s["headline"]), 160), plain(html.escape(s["text"]), 1500)
        if not sources or not headline or not text or not honest(f"{headline} . {text}", sources):
            print("dropped a story:", "no source" if not sources else "a quote or a sentence that isn't right", flush=True)
            continue
        used.update(i["url"] for i in sources)
        stories.append({"section": plain(html.escape(s["section"]), 30) or "News", "headline": headline, "text": text, "opinion": s.get("opinion") is True, "sources": [link(i) for i in sources], "picture": picture_for(sources, not stories, stories)})
    for b in short[:8]:
        sources, text = of(b), plain(html.escape(b["text"]), 300)
        if sources and text and honest(text, sources) and not used & {i["url"] for i in sources}:
            briefs.append({"text": text, "sources": [link(i) for i in sources]})
    if len(stories) < 4:
        TROUBLE = "nonsense"
        return None
    return {"stories": stories, "briefs": briefs}


# ---- The paper

def picture_for(sources, big, stories):
    """The first picture from a story's own sources that no other story has."""
    had = {s["picture"]["id"] for s in stories if s["picture"]}
    for i in sources:
        if i["picture"]:
            urls = sizes(i["paper"], i["picture"]["urls"], big)
            id_ = sha256(json.dumps(urls).encode()).hexdigest()[:24]
            if id_ in had:
                continue
            db("INSERT OR REPLACE INTO pictures VALUES (?, ?, ?)", id_, json.dumps(urls), time.time())
            return {"id": id_, "alt": i["picture"]["alt"], "credit": i["picture"]["credit"] or PAPERS[i["paper"]][0], **link(i)}
    return None


def sizes(paper, urls, big):
    """The addresses to try for a picture about as wide as it is shown, and last the one the feed gave."""
    last, better = urls[-1], []   # the widest
    if paper == "bbc":
        better = [re.sub(r"/standard/\d+/", f"/standard/{1024 if big else 640}/", re.sub(r"/ic/\d+x\d+/", "/ic/1024x576/" if big else "/ic/640x360/", last))]
    elif paper == "guardian" and not big:   # each address is signed, so only the ones it gives
        better = [u for u in urls if re.search(r"[?&]width=4\d\d&", u)]
    elif paper == "nyt":
        size = ("articleLarge" if big else "mediumThreeByTwo440") if last.endswith(".png") else "jumbo" if big else "articleLarge"
        better = [re.sub(r"-mediumSquareAt3X((-v\d+)?\.\w+)$", rf"-{size}\1", last)]
    elif paper == "independent":
        better = [re.sub(r"([?&]width=)\d+", rf"\g<1>{1024 if big else 640}", last)]
    return list(dict.fromkeys([*better, last]))


KINDS = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"RIFF", "image/webp"))
GETTING, MISSING = threading.Semaphore(3), {}


def kind_of(data):
    return next((k for start, k in KINDS if data.startswith(start) and (k != "image/webp" or data[8:12] == b"WEBP")), None)


def picture(id_):
    """A picture of a kept paper, from the disk or the first time from the paper it came with."""
    at = f"{DATA}/pictures/{id_}"
    with GETTING:
        try:
            with open(at, "rb") as f:
                data = f.read()
            return data, kind_of(data)
        except FileNotFoundError:
            pass
        found = db("SELECT urls FROM pictures WHERE id = ?", id_)
        if found and MISSING.get(id_, 0) < time.time() - HOUR:
            for url in json.loads(found[0]["urls"]):
                try:
                    data, _ = fetch(url, PICTURES, 3 * 2**19, Accept="image/webp,image/jpeg,image/png")
                except Away:
                    continue
                if data and kind_of(data):
                    with open(f"{at}.{threading.get_ident()}", "wb") as f:
                        f.write(data)
                    os.replace(f.name, at)
                    return data, kind_of(data)
            MISSING[id_] = time.time()
    raise Refused(404, "No picture")


def plain_paper(items, me):
    """The paper without Claude: the feeds' own headlines and the start of their own short texts."""
    def short(text):
        w = text.split()
        return " ".join(w[:25]).rstrip(",;:–—-") + "…" if len(w) > 25 else text
    groups, stories = rank(items, me, STORIES + BRIEFS), []
    for g in groups[:STORIES]:
        i = g[0]
        stories.append({"section": LABELS.get(i["section"], i["section"].capitalize()), "headline": i["title"], "text": short(i["text"]), "opinion": i["opinion"], "sources": [link(x) for x in g], "picture": picture_for([i], not stories, stories)})
    return {"stories": stories, "briefs": [{"text": g[0]["title"], "sources": [link(g[0])]} for g in groups[STORIES:]]}


def save(day, kind, why, paper):
    order = list(dict.fromkeys(s["section"] for s in paper["stories"][1:]))   # each section once, the lead before them all
    paper["stories"][1:] = sorted(paper["stories"][1:], key=lambda s: order.index(s["section"]))
    db("INSERT OR REPLACE INTO editions VALUES (?, ?, ?, ?, ?)", day, time.time(), kind, why, json.dumps(paper, ensure_ascii=False))


MAKING, NOW, NEXT_TRY, FAILED = "", threading.Event(), 0, ""   # what it is doing, "Write today's now", when to try again, why it couldn't


def make():
    """Today's paper. The plain one is there first, and stays if Claude can't write a better one. One by Claude is only replaced by another by Claude."""
    global MAKING, FAILED, TROUBLE
    day, me = f"{datetime.now(LONDON):%F}", setting("me", NOBODY)
    MAKING, FAILED, TROUBLE = "Reading the papers", "", ""
    refresh()
    items = todays(day)
    if len(items) < 5:
        FAILED = "papers"
        return
    note_usual(day, items)
    had = db("SELECT kind FROM editions WHERE day = ?", day)
    if not (had and had[0]["kind"] == "claude"):
        save(day, "plain", "cut" if service()["set"] else "nokey", plain_paper(items, me))   # "cut" stays only if it is stopped halfway
        had = None
    if service()["set"]:
        before, paper = service(True)["spent"], None
        try:
            MAKING = "Choosing the stories"
            groups = sift(items, me)
            if groups:
                MAKING = "Reading further"
                read_pages(groups)
                MAKING = "Writing"
                if paper := compose(groups, me):
                    save(day, "claude", "", paper)
        except Exception as e:   # an answer can hold anything. The plain paper then says why it is there
            paper, TROUBLE = None, "broken"
            print("failed:", repr(e), flush=True)
        if paper:
            set_("cost", max(0, service(True)["spent"] - before))
        elif had:
            FAILED = TROUBLE or "broken"
        else:
            db("UPDATE editions SET why = ? WHERE day = ?", TROUBLE or "broken", day)
    MAKING = "Fetching the pictures"
    for s in json.loads(db("SELECT paper FROM editions WHERE day = ?", day)[0]["paper"])["stories"]:
        if s["picture"]:
            try:
                picture(s["picture"]["id"])
            except (Refused, OSError):
                pass


def due():
    """Whether it's time: once a day, at his hour or when the server is back, and at once if there has never been one."""
    now = datetime.now(LONDON)
    return time.time() > NEXT_TRY and not db("SELECT day FROM editions WHERE day = ?", f"{now:%F}") and (f"{now:%H:%M}" >= setting("time", "05:30") or not db("SELECT day FROM editions LIMIT 1"))


def keep_making():
    global MAKING, NEXT_TRY, FAILED
    while True:
        try:
            if NOW.wait(min(PACE * 10, 20)) or due():
                NEXT_TRY, MAKING = time.time() + 600, "Starting"
                make()
        except Exception as e:   # tomorrow's paper must still come
            FAILED = "broken"
            print("failed:", repr(e), flush=True)
        finally:
            if MAKING:
                MAKING = ""
                NOW.clear()


# ---- The podcast

TALK = threading.Event()   # "Try again"


class Trouble(Exception):
    """Why there is no episode, and whether trying again by itself makes sense."""


def episode():
    """Today's episode: how far it is. It's kept, script and all, so that a restart doesn't pay Claude twice."""
    e = setting("episode", {})
    return e if e.get("day") == f"{datetime.now(LONDON):%F}" else {}


def podcast_on():
    return bool(VOICE and SHELF) and setting("podcast", True)


def ask_shelf(path, data, kind="application/json", seconds=30):
    r = urllib.request.Request(SHELF + path, data, {"Content-Type": kind, "X-HomeOS": "1", **({"Host": SHELF_HOST} if SHELF_HOST else {})})
    with urllib.request.urlopen(r, timeout=seconds) as answer:
        return json.load(answer)


def ask_voice(path, body=None, seconds=30):
    with urllib.request.urlopen(urllib.request.Request(VOICE + path, None if body is None else json.dumps(body).encode()), timeout=seconds) as r:
        return r.read()


WORKING = {"writing": "Writing today's episode", "waiting": "Today's episode is waiting for a quiet moment on the server", "recording": "Recording today's episode", "sending": "Putting today's episode in Podcasts"}
NO_PODCAST = {"nokey": "this server has no key for Claude", "money": "what's left of this month's money for Claude is kept for the paper", "key": "the key for Claude was refused", "credit": "the Claude account has no credit left", "plain": "Claude couldn't write today's paper", "busy": "Claude was too busy", "away": "Claude couldn't be reached", "refused": "Claude's service refused the request", "unfinished": "Claude didn't finish the script",
              "nonsense": "Claude's script couldn't be used", "voice": "the voice stopped", "crowded": "the server stayed too busy", "shelf": "Podcasts didn't take it"}


def episode_says(e):
    """The state in words, the same in News and in Podcasts."""
    if e.get("state") in WORKING:
        return WORKING[e["state"]] + (f", {e['part']}% done" if e["state"] == "recording" and e.get("part") else "") + "…"
    if e.get("state") in ("again", "failed", "skipped"):
        why = NO_PODCAST.get(e.get("why"), "something went wrong")
        return f"There's no episode today, because {why}." if e["state"] != "again" else f"Today's episode didn't work, because {why}. It tries again at {datetime.fromtimestamp(e['next'], LONDON):%H:%M}."
    return ""


def note_episode(**new):
    """Keeps how far today's episode is, and tells Podcasts, where it shows too."""
    e = {**episode(), "day": f"{datetime.now(LONDON):%F}", **new}
    set_("episode", e)
    with contextlib.suppress(OSError, ValueError):
        ask_shelf("/api/own/state", json.dumps({"text": episode_says(e), "working": e["state"] in WORKING, "bad": e["state"] in ("again", "failed", "skipped")}).encode(), seconds=5)
    return e


def leave_for_papers():
    """Dollars that this month's other papers will need. An episode never takes those."""
    now = datetime.now(LONDON)
    days = (now.replace(day=28) + timedelta(days=4)).replace(day=1).date() - now.date()
    return round(max(0, days.days - 1) * setting("cost", .15) * 1.1, 2)


def script(paper, day):
    """What the voice will say: a title, and parts with a name and a text."""
    if not service()["set"]:
        raise Trouble("nokey", False)
    told = [f"{s['section']}: {s['headline']} | {s['text']} | from {', '.join(dict.fromkeys(x['paper'] for x in s['sources']))}" for s in paper["stories"]] + [f"In brief: {b['text']} | from {', '.join(dict.fromkeys(x['paper'] for x in b['sources']))}" for b in paper["briefs"]]
    got = paid("podcast", leave=leave_for_papers(), text=f"The paper of {date.fromisoformat(day):%A %-d %B %Y}:\n\n" + "\n\n".join(told))
    if "answer" not in got:
        raise Trouble(got["error"], got["error"] in ("busy", "away") and bool(got.get("free")))
    a = got["answer"]
    parts = [{"name": plain(html.escape(p["name"]), 60), "text": plain(html.escape(re.sub(r'["“”*_#<>\[\]]', "", p["text"])), 3000)} for p in a["parts"][:20]]
    parts, words_ = [p for p in parts if p["name"] and p["text"]], sum(len(p["text"].split()) for p in parts)
    if len(parts) < 3 or not 200 < words_ < 1300 or any(re.search(r"https?:|www\.", p["text"]) for p in parts):
        raise Trouble("nonsense", False)
    return {"title": plain(html.escape(a["title"]), 120) or "Your morning news", "parts": parts}


def record(e):
    """The sound, and where each part starts."""
    until = time.time() + PATIENCE
    while True:
        try:
            ask_voice("/start", [p["text"] for p in e["script"]["parts"]])
            break
        except urllib.error.HTTPError as x:
            if x.code != 503:
                raise
            if time.time() > until:
                raise Trouble("crowded", False) from None
            if episode().get("state") != "waiting":
                note_episode(state="waiting")
            time.sleep(BEAT * 6)
    note_episode(state="recording", part=0)
    while True:
        time.sleep(BEAT)
        now = json.loads(ask_voice("/state"))
        if not now["busy"]:
            break
        part = 10 * (now["done"] * 10 // max(1, now["of"]))
        if part != episode().get("part"):
            note_episode(state="recording", part=part)
    if now["error"] or len(now["starts"] or ()) != len(e["script"]["parts"]):
        raise Trouble("voice", True)
    return ask_voice("/sound", seconds=60), now["starts"]


def talk():
    """Makes today's episode, from the paper that is there, and puts it in Podcasts."""
    day = f"{datetime.now(LONDON):%F}"
    e = episode()
    tries = e.get("tries", 0) + 1
    try:
        if not e.get("script"):
            note_episode(state="writing", tries=tries, why="")
            e = note_episode(state="writing", script=script(json.loads(db("SELECT paper FROM editions WHERE day = ?", day)[0]["paper"]), day))
        else:
            note_episode(state="waiting", tries=tries, why="")
        try:
            sound, starts = record(e)
        except (OSError, ValueError) as x:
            print("voice:", repr(x), flush=True)
            raise Trouble("voice", True) from None
        note_episode(state="sending")
        said = e["script"]
        about = {"day": day, "title": said["title"], "about": "Your paper of today, read aloud. AI wrote and read it, so check anything important in the paper itself. The voice is Anna, from Kyutai's Pocket TTS (CC BY 4.0).",
                 "chapters": [{"start": s, "title": p["name"]} for s, p in zip(starts, said["parts"])], "back": bool(setting("podcast_back", False))}
        try:
            ask_shelf("/api/own?" + urlencode({"about": json.dumps(about)}), sound, "audio/mpeg", 180)
        except urllib.error.HTTPError as x:
            if x.code != 409:
                raise
            set_("podcast", False)   # it was unfollowed there, which says it all
            return set_("episode", {"day": day, "state": "off"})
        set_("podcast_back", False)
        note_episode(state="ready", script=None, at=time.time())
    except Trouble as x:
        why, again = x.args
        note_episode(why=why, **({"state": "again", "next": time.time() + 600} if again and tries < TRIES else {"state": "failed"}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as x:
        print("podcast:", repr(x), flush=True)
        late = isinstance(x, OSError)   # Podcasts didn't answer. Otherwise the script had the wrong shape
        note_episode(why="shelf" if late else "nonsense", **({"state": "again", "next": time.time() + 600} if late and tries < TRIES else {"state": "failed"}))


def talk_due():
    """Once a day, as soon as Claude's paper is there. One that was cut off by a restart goes on."""
    if MAKING or not podcast_on():
        return False
    e, paper = episode(), db("SELECT kind FROM editions WHERE day = ?", f"{datetime.now(LONDON):%F}")
    if not paper:
        return False
    if paper[0]["kind"] != "claude":
        if e.get("state") != "skipped":
            note_episode(state="skipped", why="plain")
        return False
    state = e.get("state")
    return not state or state in WORKING or state == "skipped" or state == "again" and time.time() > e["next"] or state == "failed" and TALK.is_set()


def keep_talking():
    while True:
        try:
            TALK.wait(min(PACE * 10, 20))
            if talk_due():
                if TALK.is_set() and episode().get("state") == "failed":
                    set_("episode", {**episode(), "tries": 0})
                TALK.clear()
                talk()
            TALK.clear()
        except Exception as e:   # tomorrow's must still come
            print("podcast:", repr(e), flush=True)
            time.sleep(BEAT)


def podcast_state():
    e = episode()
    return {"on": podcast_on(), "state": e.get("state", ""), "says": episode_says(e), "working": e.get("state") in WORKING} if VOICE and SHELF else None


# ---- For the page

def write_now():
    with LOCK:
        day, asked = f"{datetime.now(LONDON):%F}", setting("asked", {})
        times = asked["times"] if asked.get("day") == day else 0
        if MAKING or NOW.is_set():
            raise Refused(409, "It's already being made.")
        if times >= ASKS:
            raise Refused(429, f"That's {ASKS} times today, the most it does in a day.")
        set_("asked", {"day": day, "times": times + 1})
        NOW.set()


def state():
    day, off, asked = f"{datetime.now(LONDON):%F}", set(setting("off", [])), setting("asked", {})
    feeds = {f["key"]: f for f in db("SELECT * FROM feeds")}
    return {"me": setting("me", NOBODY), "time": setting("time", "05:30"), "today": day, "making": MAKING or ("Starting" if NOW.is_set() else ""), "failed": FAILED,
            "podcast": podcast_state(), "left": ASKS - (asked["times"] if asked.get("day") == day else 0),
            "claude": {"spent": round(service()["spent"], 2), "monthly": service()["monthly"], "cost": round(setting("cost", .15), 2)} if service()["set"] else None,
            "editions": [{**e, "lead": e["lead"]} for e in db("SELECT day, at, kind, json_extract(paper, '$.stories[0].headline') AS lead FROM editions ORDER BY day DESC")],
            "papers": [{"id": p, "name": name, "on": p not in off, "sections": [{"id": f"{p}/{s}", "name": label, "on": f"{p}/{s}" not in off, "trouble": feeds.get(f"{p}/{s}", {}).get("fails", 0) > 2} for s, (label, _) in sections.items()]} for p, (name, _, sections) in PAPERS.items()]}


def new():
    """For the front page: the top of the latest paper."""
    found = db("SELECT day, at, paper FROM editions ORDER BY day DESC LIMIT 1")
    return [{"title": s["headline"], "from": s["sources"][0]["paper"], "at": e["at"], "picture": "picture/" + s["picture"]["id"] if s["picture"] else None, "open": f"#{e['day']}/{n}"}
            for e in found for n, s in enumerate(json.loads(e["paper"])["stories"][:8], 1)]


def find(q):
    """For the search box on every page: stories from the kept papers with all of these words in them, in the headline first, then the newest."""
    alike = str.maketrans("‘’“”øłđıØŁĐ", "''\"\"oldiold")
    plainly = lambda s: "".join(c for c in unicodedata.normalize("NFD", s.translate(alike)) if not unicodedata.combining(c)).casefold()
    words, found = plainly(q.strip()[:100]).split(), []
    for e in db("SELECT day, at, paper FROM editions ORDER BY day DESC") if words else ():
        for n, s in enumerate(json.loads(e["paper"])["stories"], 1):
            title = plainly(s["headline"])
            if all(w in title or w in plainly(s["text"]) for w in words):
                found.append((0 if title.startswith(" ".join(words)) else 1 if all(w in title for w in words) else 2, e, n, s))
    found.sort(key=lambda f: f[0])
    return [{"title": s["headline"], "from": f"{date.fromisoformat(e['day']):%-d %B %Y}", "kind": "News", "at": e["at"], "picture": "picture/" + s["picture"]["id"] if s["picture"] else None, "open": f"#{e['day']}/{n}"} for _, e, n, s in found[:8]]


def one_paper(day=None):
    """For the assistant: what a paper says, in short. Without a day, the latest."""
    e = db("SELECT day, paper FROM editions WHERE day = ?", day) if day else db("SELECT day, paper FROM editions ORDER BY day DESC LIMIT 1")
    if not e:
        raise mcp.Wrong(f"There is no paper of {day}." if day else "There is no paper yet.")
    day, p = e[0]["day"], json.loads(e[0]["paper"])
    return {"day": day, "stories": [{"section": s["section"], "headline": s["headline"], "text": s["text"], "from": [x["paper"] for x in s["sources"]], "open": f"{BASE}/#{day}/{n}"} for n, s in enumerate(p["stories"], 1)], "briefs": [b["text"] for b in p["briefs"]]}


TOOLS = [mcp.tool("find", "Look in the newspapers", "Finds stories in the person's own daily newspapers of the last 60 days. All the words must be in the story.", lambda words: mcp.linked(BASE, find(words)), {"words": mcp.text("A few words", maxLength=100)}),
         mcp.tool("paper", "Read a newspaper", "The whole newspaper of one day, or the latest one if no day is given.", one_paper, takes={"day": mcp.text("YYYY-MM-DD", maxLength=10)})]


def about_me(q):
    """Saves the whole form, unless it was changed on another device in the meantime."""
    if type(q["bio"]) is not str or type(q["interests"]) is not list or any(type(i) is not str for i in q["interests"]):
        raise ValueError("bad words")
    interests = list({i.lower(): i for i in (" ".join(i.split())[:80] for i in q["interests"]) if i}.values())
    if len(interests) > 60 or len(q["bio"]) > 4000:
        raise Refused(422, "That's more than it can keep: 60 interests, and 4,000 letters about you.")
    with LOCK:
        me = setting("me", NOBODY)
        if q["version"] != me["version"]:
            raise Refused(409, "This was changed on another device. Load the page again to see it. Copy what you wrote first.")
        set_("me", me := {"bio": q["bio"].strip(), "interests": interests, "version": me["version"] + 1})
    return me


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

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

    def reply(self, code, body, kind="application/json", **headers):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(data), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def handled(self, work):
        try:
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in HOSTS or self.command != "GET" and self.headers.get("X-HomeOS") != "1":
                self.close_connection = True
                return self.reply(403, {"error": "Not available at this address"})
            work()
        except Refused as e:
            self.reply(e.args[0], {"error": e.args[1]})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except (ValueError, KeyError, TypeError):
            self.close_connection = True
            self.reply(400, {"error": "Bad request"})
        except (OSError, sqlite3.Error) as e:
            print("failed:", repr(e), flush=True)
            self.close_connection = True
            self.reply(503, {"error": "The storage isn't working right now"})

    def do_GET(self):
        self.handled(self.get)

    def do_POST(self):
        self.handled(self.post)

    def get(self):
        path = urlsplit(self.path).path
        if path == "/":
            with open(HERE + "/index.html", "rb") as f:
                return self.reply(200, f.read().replace(b"<!-- tabs -->", TABS), "text/html; charset=utf-8", **{"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                    f"script-src 'unsafe-inline' {self.headers['Host'] + '/tabs.js' if BASE else ''}; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        if path == "/api/health":
            db("SELECT 1")
            return self.reply(200, {"ok": True})
        if path == "/api/state":
            return self.reply(200, state())
        if path == "/api/new":
            return self.reply(200, new())
        if path == "/api/find":
            return self.reply(200, find(parse_qs(urlsplit(self.path).query).get("q", [""])[0]))
        if m := re.fullmatch(r"/api/edition/(\d{4}-\d\d-\d\d)", path):
            if found := db("SELECT * FROM editions WHERE day = ?", m[1]):
                return self.reply(200, {**found[0], **json.loads(found[0]["paper"]), "paper": None})
        if m := re.fullmatch(r"/picture/([0-9a-f]{24})", path):
            data, kind = picture(m[1])
            return self.reply(200, data, kind, **{"Cache-Control": "private, max-age=604800"})
        self.reply(404, {"error": "Not found"})

    def post(self):
        size = int(self.headers.get("Content-Length") or 0)
        path = urlsplit(self.path).path
        if not 0 <= size <= (2**19 if path == "/api/ask" else 2**16):
            self.close_connection = True
            return self.reply(413, {"error": "Too big"})
        raw = self.rfile.read(size)
        if path == "/mcp":
            code, body = mcp.answer("news", TOOLS, self.headers, raw, (Refused,))
            return self.reply(code, b"" if body is None else body)
        q = mcp.parsed(raw or b"{}")
        if path == "/api/ask":
            return self.reply(200, chat(q))
        if path == "/api/ahead":
            return self.reply(200, ahead(q))
        if path == "/api/me":
            return self.reply(200, about_me(q))
        if path == "/api/switch":
            if q["id"] not in FEEDS and q["id"] not in PAPERS or type(q["on"]) is not bool:
                raise ValueError("no such paper")
            with LOCK:
                set_("off", sorted(set(setting("off", [])) - {q["id"]} | (set() if q["on"] else {q["id"]})))
        elif path == "/api/time":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", q["time"]):
                raise ValueError("no such time")
            set_("time", q["time"])
        elif path == "/api/podcast":   # on, off, or try today's again
            if type(q["on"]) is not bool:
                raise ValueError("on or off")
            if q["on"] and not setting("podcast", True):   # also when it was unfollowed in Podcasts: then this brings it back
                set_("podcast_back", True)
                if episode().get("state") == "off":
                    set_("episode", {})
            set_("podcast", q["on"])
            if q["on"]:
                TALK.set()
        elif path == "/api/write":
            write_now()
        else:
            return self.reply(404, {"error": "Not found"})
        self.reply(200, {"ok": True})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    os.umask(0o077)
    threading.Thread(target=keep_up, daemon=True).start()
    while not db("SELECT count(*) AS n FROM feeds")[0]["n"] >= len(FEEDS):
        time.sleep(.05)
    threading.Thread(target=keep_making, daemon=True).start()
    if VOICE and SHELF:
        threading.Thread(target=keep_talking, daemon=True).start()
    print("HomeOS Paper:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3800", flush=True)
    ThreadingHTTPServer.request_queue_size = 64   # a page of pictures asks for many at once
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3800))), Handler).serve_forever()
