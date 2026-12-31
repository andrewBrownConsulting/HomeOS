"""HomeOS Watch: YouTube videos picked for one person, from channels he follows and a few he may like. The picking happens here, with plain words and dates."""
import http.client
import json
import math
import os
import random
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import unicodedata
import xml.etree.ElementTree as ET
from base64 import b64encode
from hashlib import sha256
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

import mcp

DATA = os.environ.get("DATA", "/data")
BASE = os.environ.get("BASE_PATH", "")   # such as "/videos", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
HERE = os.path.dirname(os.path.abspath(__file__))
STAND_IN = os.environ.get("TEST_YOUTUBE")   # test.py only: "127.0.0.1:port" that plays every YouTube host
PACE = float(os.environ.get("PACE", 2))   # seconds between two feeds
PAGES = {"www.youtube.com", "consent.youtube.com"}   # in Europe YouTube sends visitors past its cookie page, and usually straight back
SPONSORS = {"sponsor.ajay.app"}   # SponsorBlock, where viewers mark the sponsored parts of videos
PICTURES = {"i.ytimg.com", "yt3.googleusercontent.com", "yt3.ggpht.com"}
HOUR, DAY = 3600, 86400
KEPT, MARKS, FOLLOWS, CARDS, PILE = 40, 3000, 300, 20, 50   # videos kept of each channel, marks kept, channels at most, cards in a taste test, videos in the pile he is watching
CHOICE = 4000   # videos to choose from at most, over all channels, so that choosing stays quick
BY_ID = "YouTube wouldn't show this server a channel there. If it is one, paste its ID instead: on YouTube open the channel, tap its description, then Share channel, then Copy channel ID. It starts with UC."
AWAY = "YouTube can't be reached right now. Try again later."
SERVICE = os.environ.get("ANTHROPIC_BASE_URL") or ""   # the Claude service, see claude/README.md. It has the key and counts the money, and ANTHROPIC_API_KEY is only our pass there
KNOWN, KNOWN_AT = {"set": bool(SERVICE), "since": 0, "spent": 0, "monthly": 5, "trouble": ""}, -9
MODELS = {"pick": "claude-opus-5-6", "tell": "claude-haiku-5-5", "sort": "claude-haiku-5-5"}   # judging taste takes the better one, saying what a video is doesn't
QUIET = float(os.environ.get("CLAUDE_QUIET", 120))   # seconds without a change before it picks again
NO_WORDS = 0   # when to ask for transcripts again
SHOWN, PICKS, TOLD, MOST, SECONDS = 300, 40, 25, 8000, 240   # videos it chooses from, picks, videos described at once, tokens in an answer, how long it may take
DAILY = {"pick": 5, "tell": 12, "sort": 40}   # times a day at most
SORTED, FEW = 100, 20   # videos sorted by topic at once, and how many are few enough to wait for more
GROUPS = {   # the topics videos are sorted into, in the order they are shown, and what Claude is told belongs there. After a change here, those whose topic is gone are sorted again
    "Physics & maths": "physics, maths and the ideas behind them", "Space": "astronomy, rockets and spaceflight", "Science & nature": "other sciences, such as biology, medicine, chemistry and the earth, and animals",
    "AI & software": "AI, programming, how software and the internet work", "Tech & gadgets": "phones, computers, home servers, their reviews, and technology companies' products",
    "Engineering & making": "how things are designed, built, made or repaired: structures, machines, tools, woodworking, electronics projects", "Business & money": "companies, economics, work and personal finance",
    "History & society": "history, politics, news, law, languages, how people live", "Mind & people": "psychology, philosophy, relationships, friendship, living well", "Music": "songs, concerts, instruments, how music is made",
    "Film & games": "films, television, animation, comedy, video games, chess and other games", "Art & photography": "art, design, architecture, cameras and photographs", "Food & drink": "cooking, coffee, restaurants",
    "Sport & outdoors": "every sport, sailing, skiing, cycling, fitness, yoga, camping", "Travel & transport": "places, journeys, cars, planes, trains and ships", "Home & garden": "gardening, houses, pets, everyday life at home", "Other": "only what fits nowhere else"}

with open(HERE + "/starters.json") as f:
    STARTERS = {c["id"]: c for c in json.load(f)}

UNSORTED, EACH = "Not sorted yet", 4   # where those without a topic are meanwhile, and how many of each topic the lists begin with


class Refused(Exception):
    """A status code, and why."""


class Away(Exception):
    """YouTube didn't give what was asked. Has its status code, or None if it couldn't be reached."""


# ---- YouTube

def fetch(url, hosts, limit, until=None, ask=None):
    """The only way out to the internet: only over https, only to these hosts, also after a redirect, with a limit on size and time.
    Stops reading once `until` is found, as YouTube's pages are 3 MB. Sends `ask` as JSON, where there is one."""
    end = time.monotonic() + 25
    for _ in range(5):
        u = urlsplit(url)
        if u.scheme != "https" or u.netloc not in hosts:
            raise Away(403)
        path = u.path + ("?" + u.query if u.query else "")
        web = http.client.HTTPConnection(STAND_IN, timeout=5) if STAND_IN else http.client.HTTPSConnection(u.netloc, timeout=10)
        try:
            web.request("POST" if ask else "GET", f"/{u.netloc}{path}" if STAND_IN else path, json.dumps(ask) if ask else None, {"User-Agent": "HomeOS", "Accept-Language": "en", **({"Content-Type": "application/json"} if ask else {})})
            r = web.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urljoin(url, r.headers.get("Location", ""))
                continue
            if r.status != 200:
                raise Away(r.status)
            data = bytearray()
            while block := r.read1(2**16):
                data += block
                if len(data) > limit or time.monotonic() > end:
                    raise Away(413)
                if until and re.search(until, data[-len(block) - 500:]):
                    break
            return bytes(data), url, r.headers.get("Content-Type", "")
        except (OSError, http.client.HTTPException, ValueError):
            raise Away(None) from None
        finally:
            web.close()
    raise Away(310)


def read_feed(id_):
    """A channel's name and its newest videos, about 15, from its official feed. All of it is only text to us."""
    raw = fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + id_, PAGES, 2**21)[0]
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise Away(422)
    ns = {"a": "http://www.w3.org/2005/Atom", "y": "http://www.youtube.com/xml/schemas/2015", "m": "http://search.yahoo.com/mrss/"}
    try:
        root, found = ET.fromstring(raw), []
        for e in root.iterfind("a:entry", ns):
            video, title, link = e.findtext("y:videoId", "", ns), " ".join(e.findtext("a:title", "", ns).split()), e.find("a:link", ns)
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", video) and title:
                about = " ".join(l for l in e.findtext("m:group/m:description", "", ns).splitlines() if "http" not in l)   # links are adverts
                found.append((video, " ".join(about.split())[:1500], title[:200], " ".join(about.split())[:400], min(time.time(), datetime.fromisoformat(e.findtext("a:published", "", ns)).timestamp()),
                              link is not None and "/shorts/" in link.get("href", "")))
        return " ".join(root.findtext("a:title", "", ns).split())[:100], found
    except Exception:   # whatever is wrong with it, it's this feed
        raise Away(422) from None


def look_up(line):
    """The channel someone means by an address, @handle, ID or video address: its ID, and its picture if its page would show."""
    line = line.strip()
    try:
        u = urlsplit(line if "://" in line else "https://" + line)
        host, parts = re.sub(r"^(www|m|music)\.", "", (u.hostname or "")), [p for p in unquote(u.path).split("/") if p] + ["", ""]
    except ValueError:
        host, parts = "", []
    id_ = page = None
    if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", line):
        id_ = line
    elif re.fullmatch(r"@[\w.·-]{2,60}", line):
        page = line
    elif host == "youtu.be" or host == "youtube.com" and parts[0] in ("watch", "shorts", "live", "embed"):
        video = parts[0] if host == "youtu.be" else parse_qs(u.query).get("v", [""])[0] if parts[0] == "watch" else parts[1]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
            page = "watch?v=" + video
    elif host == "youtube.com" and parts[0] == "channel" and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", parts[1]):
        id_ = parts[1]
    elif host == "youtube.com" and parts[0]:
        page = "/".join(parts[:2] if parts[0] in ("c", "user") else parts[:1])
    if not id_ and not page:
        raise Refused(422, "That isn't a channel address, an @handle or a video address.")
    if page:
        id_ = next((c["id"] for c in STARTERS.values() if c["handle"].lower() == page.lower()), None)
    if id_ in STARTERS:
        return id_, STARTERS[id_]["picture"]
    try:
        if page and page.startswith("watch?v="):
            data, _, _ = fetch("https://www.youtube.com/" + page, PAGES, 2**22, rb'"externalChannelId":"UC[\w-]{22}"')
            m = re.search(rb'"externalChannelId":"(UC[\w-]{22})"', data)
            if not m:
                raise Refused(422, BY_ID)
            id_, page = m[1].decode(), None
        try:
            data, _, _ = fetch("https://www.youtube.com/" + (quote(page, safe="/@") if page else "channel/" + id_), PAGES, 2**22, rb'property="og:image" content="[^"]+"')
        except Away:
            if page:
                raise
            return id_, None   # only the picture is missing then
        m = re.search(rb'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"', data)
        if not m and page:
            raise Refused(422, BY_ID)   # a cookie page, a check for bots, or really no channel
        picture = re.search(rb'property="og:image" content="(https://[^"]+)"', data) if m else None
        return id_ or m[1].decode(), re.sub(r"=s\d+", "=s176", picture[1].decode()) if picture else None
    except Away as e:
        if e.args[0] == 404:
            raise Refused(422, "YouTube has no channel or video at that address.") from None
        raise Refused(503, BY_ID if e.args[0] else AWAY) from None


# ---- What is kept

os.makedirs(DATA, exist_ok=True)
DB, LOCK = sqlite3.connect(DATA + "/watch.db", check_same_thread=False, isolation_level=None), threading.RLock()
DB.row_factory = sqlite3.Row
DB.executescript("""
CREATE TABLE IF NOT EXISTS channels (id TEXT PRIMARY KEY, name TEXT, picture TEXT, starter INT DEFAULT 0, followed INT DEFAULT 0, since REAL DEFAULT 0, due REAL DEFAULT 0, good REAL DEFAULT 0, fails INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS videos (id TEXT PRIMARY KEY, channel TEXT, title TEXT, about TEXT, at REAL, short INT);
CREATE INDEX IF NOT EXISTS by_channel ON videos (channel, at);
CREATE TABLE IF NOT EXISTS marks (video TEXT PRIMARY KEY, channel TEXT, title TEXT, liked INT DEFAULT 0, watched INT DEFAULT 0, at REAL);
CREATE TABLE IF NOT EXISTS places (id TEXT PRIMARY KEY, channel TEXT, title TEXT, name TEXT, at REAL, place REAL, length REAL, seen REAL);
CREATE TABLE IF NOT EXISTS stories (video TEXT PRIMARY KEY, long TEXT, what TEXT);
CREATE TABLE IF NOT EXISTS topics (video TEXT PRIMARY KEY, topic TEXT);
CREATE TABLE IF NOT EXISTS transcripts (video TEXT PRIMARY KEY, lines TEXT, at REAL);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT);""")   # a mark keeps the title, so it still teaches when the video is gone. A place, where he is in a video, keeps all it takes to show it


def db(sql, *args):
    with LOCK:
        return [dict(r) for r in DB.execute(sql, args)]


def setting(name, other):
    found = db("SELECT value FROM settings WHERE name = ?", name)
    return json.loads(found[0]["value"]) if found else other


def set_(name, value):
    db("INSERT OR REPLACE INTO settings VALUES (?, ?)", name, json.dumps(value, ensure_ascii=False))


def add_starters():
    db("UPDATE channels SET starter = 0")
    for c in STARTERS.values():
        db("INSERT INTO channels (id, name, picture, starter) VALUES (?, ?, ?, 1) ON CONFLICT (id) DO UPDATE SET starter = 1", c["id"], c["name"], c["picture"])


MISSED = 0   # feeds that failed one after the other. A few in a row means YouTube, not a channel


def update(id_, tries=1):
    """Reads one channel's feed. After a failure it waits longer each time."""
    global MISSED
    now = time.time()
    db("UPDATE channels SET due = ? WHERE id = ?", now + HOUR, id_)   # first, so that whatever goes wrong, and if nothing can be saved, YouTube isn't asked again and again
    try:
        for left in reversed(range(tries)):
            try:
                name, found = read_feed(id_)
                break
            except Away as e:   # some days YouTube fails three times in four, and is fine a second later
                if not left or (e.args[0] or 0) < 500:
                    raise
                time.sleep(min(PACE, 1))
    except Away as e:
        MISSED += e.args[0] not in (404, 410)   # there YouTube did answer: the channel is gone
        db("UPDATE channels SET fails = fails + 1, due = ? + min(?, CASE WHEN good THEN 600 ELSE 120 END * (1 << min(fails, 8))) WHERE id = ?", now, DAY if e.args[0] else HOUR, id_)
        raise
    MISSED = 0
    with LOCK, DB:
        DB.execute("BEGIN")
        for video, long, *rest in found:
            db("INSERT INTO videos VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET title = excluded.title, about = excluded.about, short = excluded.short WHERE channel = excluded.channel", video, id_, *rest)
            db("INSERT INTO stories (video, long) VALUES (?, ?) ON CONFLICT (video) DO UPDATE SET long = excluded.long", video, long)   # also without a key, as one may come
        db("DELETE FROM videos WHERE channel = ? AND id NOT IN (SELECT id FROM videos WHERE channel = ? ORDER BY at DESC LIMIT ?)", id_, id_, KEPT)
        # followed channels about hourly, the starter ones twice a day, never all at once
        db("UPDATE channels SET name = CASE WHEN ? != '' AND NOT starter THEN ? ELSE name END, fails = 0, good = ?, due = ? + ? * CASE WHEN followed THEN 1 ELSE 12 END WHERE id = ?", name, name, now, now, HOUR * random.uniform(0.9, 1.3), id_)


def tidy():
    db("DELETE FROM channels WHERE NOT followed AND NOT starter AND since < ?", time.time() - DAY)
    db("DELETE FROM videos WHERE channel NOT IN (SELECT id FROM channels)")
    kept = [c["id"] for c in setting("taste", [])]
    db(f"DELETE FROM stories WHERE video NOT IN (SELECT id FROM videos) AND video NOT IN ({','.join('?' * len(kept))})", *kept)
    db("DELETE FROM topics WHERE video NOT IN (SELECT id FROM videos)")
    db("DELETE FROM transcripts WHERE at < ? AND (lines = '[]' OR video NOT IN (SELECT id FROM videos))", time.time() - DAY)
    db("DELETE FROM marks WHERE video NOT IN (SELECT video FROM marks ORDER BY at DESC LIMIT ?)", MARKS)
    db("DELETE FROM places WHERE id NOT IN (SELECT id FROM places ORDER BY seen DESC LIMIT ?)", PILE * 4)


def keep_up():
    """One feed at a time, for ever, and ever slower while YouTube refuses."""
    tidied = 0
    while True:
        try:
            if time.time() > tidied + HOUR:
                tidy()
                tidied = time.time()
            for c in db("SELECT id FROM channels WHERE (followed OR starter) AND due <= ? ORDER BY followed DESC, due LIMIT 1", time.time()):
                update(c["id"])
        except Away as e:
            print("feed:", c["id"], e.args[0] or "can't be reached", flush=True)
        except Exception as e:   # this must outlive anything a feed throws at it
            print("failed:", repr(e), flush=True)
            time.sleep(PACE * 30)
        time.sleep(PACE * 2 ** min(MISSED, 7) if MISSED > 2 else PACE)


# ---- Picking

STOP = set("""a about after again all also am an and any are as at back be because been before being best but by can cant could day did do does doing dont down each ep episode even ever
every few first for from full get gets getting go goes going good got great had has have he her here him his how i id if im in interested into is it its ive just know last less let lets life like
liked likes little live ll long look lot lots love loved loves made make makes making man many me more most much my need never new next no not nothing now of off official ok old on one only or other
our out over own part people really s season see she should so some someone something still stuff such t take than that thats the their them then there these they thing things think this those three
through time to today too top trailer try two up us use using ve very video videos want wants was watch watching way we week well were what whats when where which while who whole why will with work
world would year years you your youre youtube""".split())
# Ordinary in what someone writes about himself, so they say nothing about what to watch. As an interest of its own each still counts
PLAIN = set("""always anything big book books born build builds built busy buy children city company cool country currently curious daughter different documentary documentaries easy enjoy enjoyed enjoying especially
evening everything explain explained explaining family fan father favourite favorite free friend friends fun good hand hands happy hard help helping hobby hobbies home house husband idea ideas interest interesting interests
job keen kid kids large lately learn learning learnt live lives living mainly married month months morning mostly mother move moved near nice night often place places play played playing plays quick quiet read
reading reads recently relax retired run runs save share short show shows simple sit small sometimes son spare spend start started stories story talk talking teach think tired town try trying understand usually
used using walk weekend weekends wife wish young""".split())
WHOLE = {"bowling", "boxing", "dating", "housing", "training", "wedding"}   # not about bowls, boxes, dates, houses or trains


def words(text):
    """The telling words in a text, each as (its root, itself), so that "sailing" finds "sail" and "boats" finds "boat"."""
    found = {}
    for w in re.findall(r"\w+", re.sub(r"['’]", "", text.lower())):
        if w in STOP or len(w) < 2 and not w.isdigit() or re.fullmatch(r"(19|20)\d\d", w):
            continue
        root = w
        if w in WHOLE:
            pass
        elif w.endswith("ing") and len(w) > 5 and re.search("[aeiouy]", w[:-3]):
            root = w[:-3]
            if root[-1] == root[-2] and root[-1] not in "ls":
                root = root[:-1]
            elif re.search(r"^[^aeiou]*[aeiou][cdgkmnrsvz]$|[bcdgkpt]l$", root):
                root += "e"
        elif w.endswith("ies") and len(w) > 5:
            root = w[:-3] + "y"
        elif w.endswith("ie") and len(w) > 4:
            root = w[:-2] + "y"   # as "movies" becomes too
        elif re.search(r"(ch|sh|x|ss)es$", w):
            root = w[:-2]
        elif re.search(r"[^sui]s$", w) and len(w) > 3:
            root = w[:-1]
        found.setdefault(root, w)
    return found


@lru_cache(CHOICE + MARKS + 1000)   # room for all that rank() goes through, or it would never find anything here
def telling(title, about, subjects):
    """{root: (how much it says about the video, the word)}"""
    found = {}
    for text, weight in ((about, .4), (" ".join(subjects), .6), (title, 1)):
        found.update({sys.intern(root): (weight, sys.intern(w)) for root, w in words(text).items()})
    return found


def subjects(channel):
    return tuple(STARTERS.get(channel, {}).get("about", ()))


ALSO = {id_: (*c["about"], *c["also"]) for id_, c in STARTERS.items()}   # with other everyday words for the same, only to find it by
TOPICS = {id_: set(words(" ".join(also))) for id_, also in ALSO.items()}


def tells(v):
    return telling(v["title"], v["about"], ALSO.get(v["channel"], ()))


def wishes(me):
    """What he wrote: his interests, each with its words by root, and the roots in his bio, without ordinary words and the sentences on what he doesn't like."""
    bio = " ".join(s for s in re.split(r"[.!?;\n]+|\bbut\b", me["bio"]) if not re.search(r"n['’]t\b|\b(not|no|never|hate|dislike|bored|without)\b", s, re.I))
    return [(i, words(i) or {i.lower(): i}) for i in me["interests"]], {root for root, w in words(bio).items() if w not in PLAIN}


def suits(interest, roots, has, channel):
    """How one interest fits a video: the words that do, how well, and whether that is clear enough to say.
    All its words may be anywhere. If some are missing, the others count only if they are what the channel is about: "space travel" finds space, but "machine learning" no machine shop."""
    if all(r in has for r in roots):
        n = 3 * sum(has[r][0] for r in roots) / len(roots)
        return interest, n, n > 1.5
    part = [r for r in roots if r in TOPICS.get(channel, ())]
    return ", ".join(roots[r] for r in part), 3 * sum(has[r][0] for r in part) / len(roots), bool(part)


def rank(videos, me, marks, followed, now, count):
    """The best `count` videos, best first, each with its true reasons. Everything that decides is in here:
    what he wrote, what he liked and refused, whether he follows the channel, how new it is, and variety.
    videos have id, channel, name, title, about, at, short. marks have video, channel, title, liked, watched."""
    interests, bio = wishes(me)
    in_how_many = Counter(root for v in videos for root in tells(v))
    rare = lambda root: 1 - math.log(in_how_many[root] + 1) / math.log(len(videos) + 2)   # a word that is everywhere says little
    learnt, channels, liked = Counter(), Counter(), set()   # likes minus refusals
    for m in marks:
        liked |= {m["video"]} if m["liked"] > 0 else set()
        channels[m["channel"]] += m["liked"]
        learnt.update({root: m["liked"] for root in telling(m["title"], "", subjects(m["channel"])) if not root.isdigit()})
    pull = lambda n: n / (1 + abs(n))   # the first few count most, and it never passes 1
    done, waiting = {m["video"] for m in marks if m["watched"] or m["liked"] < 0}, defaultdict(list)
    for v in videos:
        if v["id"] in done:
            continue
        has, channel, follows = tells(v), v["channel"], v["channel"] in followed
        topics = TOPICS.get(channel, set())
        fits = [f for i, roots in interests if (f := suits(i, roots, has, channel))[1]]
        hits = {i: n for i, n, _ in fits}
        wrote = bio & (has.keys() if follows else topics)   # one word in a title is too little for a new channel, it has to be about that
        said = {has[r][1]: 2.5 * has[r][0] * max(rare(r), .5 * (r in topics)) for r in wrote}
        own = v["id"] in liked   # what a video taught mustn't come back to itself
        others = {r: n for r in has if has[r][0] > .5 and (n := learnt[r] - own)}
        taught = {has[r][1]: 1.5 * pull(n) * has[r][0] * rare(r) for r, n in others.items()}
        fit = min(5, sum(hits.values())) + min(3, sum(said.values())) + max(-4, min(3, sum(taught.values()))) + 2 * pull(channels[channel] - own) + own
        if not follows and fit < .5:
            continue
        why = [f"Because you follow {v['name']}"] if follows else []
        clear = [i for i, _, sure in fits if sure] + sorted((has[r][1] for r in wrote if has[r][0] > .5), key=said.get, reverse=True)
        if clear:
            why.append("Matches: " + ", ".join(list(dict.fromkeys(clear))[:3]))
        elif follows and (about := [*hits, *said][:2]):   # only in the description, which is too little for a new channel
            why.append("Mentions: " + ", ".join(about))
        elif like := [has[r][1] for r in sorted(others, key=others.get, reverse=True) if others[r] > (0 if has[r][0] < 1 else 1)][:2]:
            why.append("You liked others about: " + ", ".join(like))
        elif channels[channel] - own > 0:
            why.append(f"You liked another one from {v['name']}")
        elif own:
            why.append("You liked this one")
        elif not follows:
            continue
        score = fit + 2 * follows + 2.5 * .5 ** ((now - v["at"]) / DAY / 10) - 1.5 * v["short"]
        waiting[channel].append((score, v["at"], {**v, "reason": " · ".join(why), "new": not follows}))
    for some in waiting.values():
        some.sort(key=lambda s: s[:2])
    best, had = [], Counter()
    while waiting and len(best) < count:   # each one more from the same channel has to be that much better, and every fifth place is for something new
        recent, open_ = [v["channel"] for v in best[-3:]], [c for c in waiting if c not in followed] if len(best) % 5 == 3 else []
        channel = max(open_ or waiting, key=lambda c: waiting[c][-1][0] - had[c] - 4 * (c in recent))
        best.append(waiting[channel].pop()[2])
        had[channel] += 1
        if not waiting[channel]:
            del waiting[channel]
    return best


def candidates():
    """The videos to choose from. This is the place to add more, such as a search by topic; a better way of choosing would take the place of rank()."""
    channels = db("SELECT count(*) AS n FROM channels WHERE followed OR starter")[0]["n"]
    return db("""SELECT * FROM (SELECT v.*, c.name, row_number() OVER (PARTITION BY v.channel ORDER BY v.at DESC) AS place FROM videos v JOIN channels c ON c.id = v.channel
        WHERE c.followed OR c.starter) WHERE place <= ?""", CHOICE // max(1, channels))


# ---- Claude's picks, on top of rank()'s, which carry on by themselves whenever Claude can't be asked

SINCE = 0   # when the key was saved that Claude is asked with
OPENED, CHANGED, SEEN_TASTE, TOLD_AT, SORTED_AT = 0, 0, None, 0, 0   # when the page was last open, when the taste last changed, what it was, when it last described videos, and when it last sorted some
RETRY, TROUBLE = {}, {}   # for each job, when to try again and what went wrong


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


def times():
    """How often it did each job today."""
    s, today = setting("spent", {}), f"{datetime.now(timezone.utc):%F}"
    return {**dict.fromkeys(DAILY, 0), **(s["times"] if s.get("day") == today else {})}


def question(me, marks, followed):
    """What Claude gets to read, and the videos behind its numbers."""
    done, everything = {m["video"] for m in marks if m["watched"] or m["liked"]}, not_begun(candidates())
    likely = [v["id"] for v in rank(everything, me, marks, followed, time.time(), SHOWN // 5)]
    by_id = {v["id"]: v for v in everything}
    spread = sorted(everything, key=lambda v: (v["place"] - 5 * (v["channel"] in followed), -v["at"]))   # the newest of every channel first
    videos = [by_id[i] for i in dict.fromkeys(likely + [v["id"] for v in spread]) if i not in done][:SHOWN]
    line = lambda s, n: " ".join(s.split())[:n]
    titles = lambda true: "\n".join("- " + line(m["title"], 100) for m in sorted(marks, key=lambda m: -m["at"]) if true(m))[:6000] or "- nothing yet"
    age = lambda v: f"{max(0, int((time.time() - v['at']) / DAY))} days old"
    shown = "\n".join(f"{n}. {line(v['title'], 100)} | {line(v['name'], 40)}{', followed' if v['channel'] in followed else ''} | {age(v)}{', short' if v['short'] else ''} | {line(v['about'], 120)}" for n, v in enumerate(videos))
    return videos, f"""About them:
{me['bio'] or '(nothing written)'}

Interested in now: {', '.join(me['interests']) or '(nothing written)'}

Liked:
{titles(lambda m: m['liked'] > 0)}

Refused:
{titles(lambda m: m['liked'] < 0)}

Watched:
{titles(lambda m: m['watched'] and not m['liked'])}

The videos, as number. title | channel | age | start of its description:
{shown}

Pick up to {PICKS}."""


def ask_claude(job, text, **more):
    """The list claude.py brings back, or None. Never past the day's times, and the Claude service keeps to the month's money."""
    if not service()["set"] or (had := times())[job] >= DAILY[job]:
        return None
    set_("spent", {"day": f"{datetime.now(timezone.utc):%F}", "times": {**had, job: had[job] + 1}})
    begun = time.time()
    try:
        p = subprocess.run([sys.executable, HERE + "/claude.py"], input=json.dumps({"job": job, "text": text, "model": MODELS[job], "most": MOST, "seconds": SECONDS, **more}), capture_output=True, text=True, timeout=SECONDS + 60)
        got = json.loads(p.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        got = {"error": "broken", "free": False}
    if got.get("error") in ("money", "nokey"):   # it was never asked, so it doesn't count
        set_("spent", {"day": f"{datetime.now(timezone.utc):%F}", "times": had})
    if "error" in got:
        print(f"claude: {job}", got["error"], got.get("code", ""), flush=True)
    if service(True)["since"] > begun:   # what went wrong with the old key says nothing about the new one
        return got.get("list")
    TROUBLE.pop(job, None)
    if "error" in got:
        TROUBLE[job] = got["error"]
        for j in [job] if got["error"] == "money" else DAILY:   # too little for picking may still be enough for saying what they are
            RETRY[j] = time.time() + HOUR
    return got.get("list")


def pick():
    """Picks again when it's worth it: the taste changed, or a day went by."""
    global CHANGED, SEEN_TASTE
    now, me, marks = time.time(), setting("me", NOBODY), db("SELECT * FROM marks")
    followed = {c["id"] for c in db("SELECT id FROM channels WHERE followed")}
    taste = json.dumps([me, sorted((m["video"], m["liked"]) for m in marks if m["liked"]), sorted(followed)])
    if taste != SEEN_TASTE:
        SEEN_TASTE, CHANGED = taste, now
    had = setting("picks", {"at": 0, "taste": None})
    known = me["bio"] or me["interests"] or followed or any(m["liked"] for m in marks)
    if not known or had["taste"] == taste and now - had["at"] < 20 * HOUR or now - CHANGED < QUIET:
        return
    videos, text = question(me, marks, followed)
    if videos and (numbers := ask_claude("pick", text)) is not None:
        set_("picks", {"at": time.time(), "taste": taste, "list": [videos[n]["id"] for n in dict.fromkeys(numbers) if 0 <= n < len(videos)][:PICKS]})


def said_in(v):
    """What Claude reads of a video: the start of what is said in it and three later parts, or its description if nobody can say."""
    try:
        if time.time() > NO_WORDS:
            if not db("SELECT video FROM transcripts WHERE video = ?", v["id"]):
                time.sleep(0 if STAND_IN else 2)   # gently
            words = re.sub(r"\[[^\]]*\]|♪", " ", " ".join(line[2] for line in transcript(v["id"]))).split()
            if len(words) > 50:
                return "Said: " + " … ".join(" ".join(words[a:a + n])[:n * 7] for a, n in ([(0, 300), *((len(words) * i // 4, 100) for i in (2, 3)), (len(words) - 100, 100)] if len(words) > 1000 else [(0, 600)]))   # in letters too: some languages write whole lines without a space
    except Refused:
        globals()["NO_WORDS"] = time.time() + HOUR
    return "Description: " + (v["long"] or "none")


def tell():
    """Says what the videos on the first pages are. Each is described once, and kept."""
    global TOLD_AT
    if time.time() - TOLD_AT < QUIET * 5:
        return
    s = state(48)
    ids = list(dict.fromkeys([c["id"] for c in s["taste"] if not c["answer"]] + [v["id"] for v in s["best"] + s["newest"]]))
    marks = ",".join("?" * len(ids))
    found = {v["id"]: v for v in db(f"SELECT v.id, v.title, c.name, s.long FROM videos v JOIN channels c ON c.id = v.channel JOIN stories s ON s.video = v.id WHERE s.what IS NULL AND v.id IN ({marks})", *ids)}
    videos = [found[i] for i in ids if i in found][:TOLD]
    if not videos:
        return
    TOLD_AT = time.time()
    told = ask_claude("tell", "The videos, as number. title | channel | what is said, or else its description:\n\n" + "\n\n".join(f"{n}. {v['title']} | {v['name']} | {said_in(v)}" for n, v in enumerate(videos)))
    if told is not None:
        said = {t["number"]: " ".join(t["text"].split())[:300] for t in told}
        for n, v in enumerate(videos):   # one it left out isn't asked about again
            db("UPDATE stories SET what = ? WHERE video = ?", said.get(n, ""), v["id"])


def unsorted():
    """The videos without a topic, those he sees first at the front."""
    return db(f"""SELECT v.id, v.title, v.about, c.name FROM videos v JOIN channels c ON c.id = v.channel LEFT JOIN topics t ON t.video = v.id
                  WHERE (c.followed OR c.starter) AND (t.topic IS NULL OR t.topic NOT IN ({','.join('?' * len(GROUPS))})) ORDER BY c.followed DESC, v.at DESC""", *GROUPS)


def sort():
    """Gives each video its topic, once, and keeps it. A few new ones wait a while for others."""
    global SORTED_AT
    waiting = unsorted()
    if not waiting or len(waiting) < FEW and time.time() - SORTED_AT < QUIET * 5:
        return
    SORTED_AT, videos = time.time(), waiting[:SORTED]
    got = ask_claude("sort", "The topics:\n" + "\n".join(f"- {name}: {what}" for name, what in GROUPS.items()) + "\n\nThe videos, as number. title | channel | start of its description:\n"
                     + "\n".join(f"{n}. {v['title'][:120]} | {v['name'][:40]} | {v['about'][:160]}" for n, v in enumerate(videos)), topics=list(GROUPS))
    if got is not None:
        topics = {g["number"]: g["topic"] for g in got if g["topic"] in GROUPS}
        with LOCK, DB:
            DB.execute("BEGIN")
            for n, v in enumerate(videos):   # one it left out isn't asked about again
                db("INSERT OR REPLACE INTO topics VALUES (?, ?)", v["id"], topics.get(n, "Other"))


def sorting():
    """For the page: how many videos have no topic yet, and why that isn't getting less, if it isn't."""
    left = len(unsorted())
    return {"left": left, "trouble": "" if not left else "nokey" if not service()["set"] else TROUBLE.get("sort") or ("away" if time.time() < RETRY.get("sort", 0) else "today" if times()["sort"] >= DAILY["sort"] else "")}


def think():
    """Only while the page is in use, and once the first videos are here."""
    for job in (sort, pick, tell):   # sorting is quick
        if time.time() - OPENED < HOUR and time.time() > RETRY.get(job.__name__, 0) and not (MISSED < 3 and db("SELECT id FROM channels WHERE starter AND NOT good AND NOT fails")):
            job()


def keep_thinking():
    global SINCE
    while True:
        try:
            now = service()
            if now["since"] != SINCE:   # a new key, so it needn't wait
                SINCE = now["since"]
                RETRY.clear(), TROUBLE.clear()
            if now["set"]:
                think()
        except Exception as e:   # as in keep_up
            print("failed:", repr(e), flush=True)
            time.sleep(min(60, QUIET))
        time.sleep(min(5, QUIET))


def picked(videos, marks, followed):
    """Claude's picks that still stand. What was watched or refused since is out at once."""
    done, by_id = {m["video"] for m in marks if m["watched"] or m["liked"] < 0}, {v["id"]: v for v in videos}
    return [{**by_id[i], "new": by_id[i]["channel"] not in followed} for i in setting("picks", {"list": []})["list"] if i in by_id and i not in done] if service()["set"] else []


# ---- The taste test

def deal():
    """New cards: one recent video from each of the starter channels that suit him best, over many subjects, with some chance in it."""
    interests, bio = wishes(setting("me", NOBODY))
    seen, by_channel = {m["video"] for m in db("SELECT video FROM marks")}, defaultdict(list)
    for v in db("SELECT v.*, c.name FROM videos v JOIN channels c ON c.id = v.channel WHERE c.starter AND NOT c.followed ORDER BY v.short, v.at DESC"):
        if v["id"] not in seen:
            by_channel[v["channel"]].append(v)
    if not by_channel or len(by_channel) < CARDS and MISSED < 3 and db("SELECT id FROM channels WHERE starter AND NOT good AND NOT fails"):
        raise Refused(503, AWAY if MISSED > 2 else "The first videos are still on their way. Try again in a minute.")
    cards, used = [], Counter()
    while by_channel and len(cards) < CARDS:
        def wanted_now(c):
            has = tells({**by_channel[c][0], "about": ""})
            wanted = sum(suits(*i, has, c)[2] for i in interests) + .5 * len(bio & TOPICS[c])
            return min(wanted, 2) - .8 * sum(used[s] for s in subjects(c)) - 3 * used[c] + random.random()
        channel = max(by_channel, key=wanted_now)
        some = by_channel[channel]
        v = some.pop(random.randrange(min(3, sum(not v["short"] for v in some) or 1, len(some))))
        cards.append({"id": v["id"], "title": v["title"], "channel": channel, "name": v["name"], "at": v["at"], "answer": None})
        used.update([channel, *subjects(channel)])
        if not some:
            del by_channel[channel]
    set_("taste", cards)


def plainly(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def lesson(cards, followed):
    """What the answers say, in plain words, and which channels to offer. None until all are answered."""
    if not cards or any(c["answer"] is None for c in cards):
        return None
    counts, tally = Counter(c["answer"] for c in cards), Counter()
    for c in cards:
        tally.update({s: {"like": 1, "no": -1, "skip": 0}[c["answer"]] for s in subjects(c["channel"])})
    more, less = [s for s, n in tally.most_common() if n > 0][:6], [s for s, n in reversed(tally.most_common()) if n < 0][:6]
    said = [f"You liked {counts['like']} of {len(cards)}, and {counts['no']} {'was' if counts['no'] == 1 else 'were'} not for you."]
    said += [f"You'll see more about {plainly(more)}."] if more else []
    said += [f"You'll see less about {plainly(less)}."] if less else []
    said += [] if more or less else ["Nothing stood out yet. Run it again, or write down a few interests under About me."]
    return {"said": said, "offer": [{"id": i, "name": n} for i, n in dict((c["channel"], c["name"]) for c in cards if c["answer"] == "like").items() if i not in followed]}


# ---- What the page asks for

NOBODY = {"bio": "", "interests": []}
with open(HERE + "/index.html", "rb") as f:
    PAGE = sha256(f.read()).hexdigest()[:12]   # so that a page left open notices an update


def pace():
    p = setting("pace", {"on": False, "speed": 3})
    return {"on": p["on"], "speed": p["speed"] if "speed" in p else max(1, min(round(p["words"] / 60, 1), 8))}   # it was words a minute at first


def begun():
    """What he is part-way through, the last one first, each with where he is, in seconds."""
    return db("""SELECT p.*, coalesce(m.liked, 0) AS liked, 0 AS watched FROM places p LEFT JOIN marks m ON m.video = p.id
                 WHERE NOT coalesce(m.watched, 0) AND coalesce(m.liked, 0) >= 0 ORDER BY p.seen DESC LIMIT ?""", PILE)


def not_begun(videos):
    going = {v["id"] for v in begun()}
    return [v for v in videos if v["id"] not in going]


def keep_place(video, place, length):
    """Where he is in a video. Near the end it counts as watched: the last twentieth, though never more than two minutes."""
    place, length = float(place), float(length)
    if not (0 <= place < 1e6 and 0 < length < 1e6):
        raise ValueError("bad place")
    v = known(video)
    ended = length - place < min(120, length / 20)
    with LOCK:
        watched = bool(db("SELECT video FROM marks WHERE video = ? AND watched", video))
        if not ended and place < 10:   # only looked at
            return {"watched": int(watched)}
        db("INSERT OR REPLACE INTO places VALUES (?, ?, ?, ?, ?, ?, ?, ?)", video, *(v[k] for k in ("channel", "title", "name", "at")), place, length, time.time())
        if ended != watched:   # also back again, if he watches it once more
            mark(video, watched=int(ended))
        if ended:
            db("DELETE FROM places WHERE id = ?", video)
    return {"watched": int(ended)}


def state(count, topic=None):
    """What the page shows. With a topic, only the videos about that: first those that suit him, then all others here. Without, also the first few of every topic."""
    channels = db("SELECT id, name, picture IS NOT NULL AS picture, good, fails FROM channels WHERE followed ORDER BY name COLLATE NOCASE")
    followed, marks, me, cards = {c["id"] for c in channels}, db("SELECT * FROM marks"), setting("me", NOBODY), setting("taste", [])
    marked = {m["video"]: m for m in marks}
    what = {s["video"]: s["what"] for s in db("SELECT video, what FROM stories WHERE what != ''")} if service()["set"] else {}
    topics = {t["video"]: t["topic"] for t in db("SELECT * FROM topics") if t["topic"] in GROUPS}
    show = lambda v: {**{k: v.get(k) for k in ("id", "title", "channel", "name", "at", "short", "reason", "new")}, "topic": topics.get(v["id"]), "what": what.get(v["id"]), "liked": marked.get(v["id"], {}).get("liked", 0), "watched": marked.get(v["id"], {}).get("watched", 0)}
    going = begun()
    videos, gone = not_begun(candidates()), sorted((m for m in marks if m["watched"] or m["liked"] < 0), key=lambda m: -m["at"])[:30]
    done, newest = {m["video"] for m in marks if m["watched"] or m["liked"] < 0}, db("SELECT v.*, c.name FROM videos v JOIN channels c ON c.id = v.channel WHERE c.followed ORDER BY v.at DESC")
    def by_topic(found):
        groups = defaultdict(list)
        for v in found if topics else ():
            groups[topics.get(v["id"], UNSORTED)].append(v)
        return groups
    def suited(videos, most, all_):
        """The best of these: Claude's picks, then rank()'s. With all_ also those that say nothing about him, the newest first."""
        best = picked(videos, marks, followed)
        for more in (lambda: rank(videos, me, marks, followed, time.time(), most + len(best)), lambda: [{**v, "new": v["channel"] not in followed} for v in sorted(videos, key=lambda v: -v["at"]) if v["id"] not in done] if all_ else []):
            if len(best) < most:
                had = {v["id"] for v in best}
                best += [v for v in more() if v["id"] not in had]
        return best[:most]
    in_best, in_newest = by_topic(v for v in videos if v["id"] not in done), by_topic(newest)
    many = {part: [[g, len(groups[g])] for g in (*GROUPS, UNSORTED) if g in groups] for part, groups in (("best", in_best), ("newest", in_newest))}
    few = None if topic or not topics else {"best": [[g, [show(v) for v in suited(some, EACH, True)]] for g, some in in_best.items()], "newest": [[g, [show(v) for v in some[:EACH]]] for g, some in in_newest.items()]}
    everything = videos
    if topic:
        videos, newest = in_best.get(topic, []), in_newest.get(topic, [])
    best = suited(videos, count + 1, topic)
    if few:   # the topic of what suits him best comes first, and under Newest that of the newest one. Those not sorted yet come last
        order = {g: n for n, g in reversed(list(enumerate(topics.get(v["id"], UNSORTED) for v in best)))}
        few["best"].sort(key=lambda g: (g[0] == UNSORTED, order.get(g[0], len(best))))
        few["newest"].sort(key=lambda g: g[0] == UNSORTED)
    claude = {"at": setting("picks", {"at": 0})["at"], "spent": round(service()["spent"], 2), "monthly": service()["monthly"], "trouble": next(iter(TROUBLE.values()), "")} if service()["set"] else None
    loading = db("SELECT count(*) AS n FROM channels WHERE starter AND NOT good AND NOT fails")[0]["n"]
    unmatched = [] if loading else [i for i, roots in wishes(me)[0] if not any(suits(i, roots, tells(v), v["channel"])[2] for v in everything)]
    good = db("SELECT max(good) AS at FROM channels")[0]["at"]
    return {"page": PAGE, "topic": topic, "topics": many, "few": few, "sorting": sorting(), "me": me, "pace": pace(), "going": [{**v, "what": what.get(v["id"])} for v in going], "channels": channels, "best": [show(v) for v in best[:count]], "newest": [show(v) for v in newest[:count]], "more": {"best": len(best) > count, "newest": len(newest) > count},
            "gone": [{"id": m["video"], "title": m["title"], "liked": m["liked"], "watched": m["watched"]} for m in gone], "unmatched": unmatched, "taste": [{**c, "what": what.get(c["id"])} for c in cards], "lesson": lesson(cards, followed), "loading": loading, "claude": claude, "away": {"since": good} if MISSED > 2 else None}


def new():
    """For the front page: the latest from the channels he follows, or else what suits him, without what he has seen, begun or refused."""
    done = {m["video"] for m in db("SELECT video FROM marks WHERE watched OR liked < 0")} | {v["id"] for v in begun()}
    found = db("SELECT v.*, c.name FROM videos v JOIN channels c ON c.id = v.channel WHERE c.followed AND NOT v.short ORDER BY v.at DESC LIMIT 200")
    if not found:
        found = sorted(rank(candidates(), setting("me", NOBODY), db("SELECT * FROM marks"), set(), time.time(), 20), key=lambda v: -v["at"])
    return [{"title": v["title"], "from": v["name"], "at": v["at"], "picture": "picture/video/" + v["id"], "open": "#play/" + v["id"]} for v in found if v["id"] not in done][:40]


def known(video):
    """A video from wherever it is still remembered. Of one that is long gone, a mark only keeps the title and the channel's ID."""
    found = db("SELECT v.id, v.title, v.channel, v.at, c.name FROM videos v JOIN channels c ON c.id = v.channel WHERE v.id = ?", video) or db("SELECT id, title, channel, at, name FROM places WHERE id = ?", video) or \
        ([FOUND[video]] if video in FOUND else []) or db("SELECT m.video AS id, m.title, m.channel, NULL AS at, coalesce(c.name, '') AS name FROM marks m LEFT JOIN channels c ON c.id = m.channel WHERE m.video = ?", video)
    if not found:
        raise Refused(404, "That video isn't here any more")
    return found[0]


def one(video):
    v = known(video)
    marks = db("SELECT liked, watched FROM marks WHERE video = ?", video) or [{"liked": 0, "watched": 0}]
    what = db("SELECT what FROM stories WHERE video = ?", video) if service()["set"] else []
    return {**v, **marks[0], "what": what[0]["what"] if what else None}


def channel(id_):
    """One channel, with what is kept of its videos."""
    found = db("SELECT id, name, picture IS NOT NULL AS picture FROM channels WHERE id = ?", id_)
    if not found:
        raise Refused(404, "That channel isn't here any more")
    videos = db("""SELECT v.id, v.title, v.channel, v.at, v.short, coalesce(m.liked, 0) AS liked, coalesce(m.watched, 0) AS watched, s.what FROM videos v
                   LEFT JOIN marks m ON m.video = v.id LEFT JOIN stories s ON s.video = v.id WHERE v.channel = ? ORDER BY v.at DESC""", id_)
    return {**found[0], "videos": [{**v, "name": found[0]["name"], "what": v["what"] if service()["set"] else None} for v in videos]}


ALIKE = str.maketrans("øłđı‘’“”", "oldi''\"\"")   # what taking accents off leaves as it was, and the quotes a phone types
ACCENTS = re.compile(r"[\u0300-\u036f\u0591-\u05c7\u064b-\u065f\u20d0-\u20ff\ufe00-\ufe0f]+")   # once they stand apart. Also what makes a sign an emoji


def fold(text):
    """Without capitals and accents, to compare by."""
    text = text.casefold()
    return text if text.isascii() else ACCENTS.sub("", unicodedata.normalize("NFKD", text)).casefold().translate(ALIKE)


def find(q):
    """For the search on every page: videos and channels that are here already, without what he refused. YouTube isn't asked, and q never gets near the database."""
    asked, found = fold(q.strip()[:100]).split(), []
    start, asked = " ".join(asked), set(asked)
    if not asked:
        return []
    def look(title, others, at, **thing):
        name = fold(title)
        if all(w in name or w in others for w in asked):
            fit = 0 if name.startswith(start) else 1 if all(" " + w in " " + name for w in asked) else 2 if all(w in name for w in asked) else 3
            found.append((fit, thing["kind"] != "Channel", -(at or 0), {"title": title, **thing, "at": at}))
    for c in db("SELECT id, name, picture, followed FROM channels WHERE (followed OR starter) AND name != ''"):
        look(c["name"], "", None, kind="Channel", **{"from": "You follow it" if c["followed"] else ""}, picture="picture/channel/" + c["id"] if c["picture"] else None, open="#channel/" + c["id"])
    videos = {v["id"]: v for v in db("""SELECT m.video AS id, m.title, coalesce(c.name, '') AS name, NULL AS at, '' AS what FROM marks m LEFT JOIN channels c ON c.id = m.channel
        UNION ALL SELECT id, title, name, at, '' FROM places
        UNION ALL SELECT v.id, v.title, c.name, v.at, coalesce(s.what, '') FROM videos v JOIN channels c ON c.id = v.channel LEFT JOIN stories s ON s.video = v.id WHERE c.followed OR c.starter""")}   # the last one knows most
    refused = {m["video"] for m in db("SELECT video FROM marks WHERE liked < 0")}
    for v in videos.values():
        if v["id"] not in refused:
            look(v["title"], fold(v["name"] + "\n" + v["what"]), v["at"], kind="Video", **{"from": v["name"]}, picture="picture/video/" + v["id"], open="#play/" + v["id"])
    return [f[3] for f in sorted(found, key=lambda f: f[:3])[:8]]


def follow(what):
    known = db("SELECT id FROM channels WHERE id = ? AND good", what)   # a starter, one just removed, or a button on this page
    if not known and db("SELECT count(*) AS n FROM channels WHERE followed")[0]["n"] >= FOLLOWS:
        raise Refused(422, f"That's {FOLLOWS} channels, the most it can follow.")
    id_, picture = (what, None) if known else look_up(what)
    if not db("SELECT id FROM channels WHERE id = ? AND good", id_):
        db("INSERT INTO channels (id, name, since) VALUES (?, ?, ?) ON CONFLICT (id) DO NOTHING", id_, id_, time.time())
        try:
            update(id_, 5)
        except Away as e:
            name = NAMES.get(id_) or next((v["name"] for v in list(FOUND.values()) if v["channel"] == id_), "") or (what.strip() if picture and what.strip().startswith("@") else "A new channel" if picture else "")
            if name and (e.args[0] or 0) >= 500:   # YouTube has just shown that it exists: its videos come when they can be read
                db("UPDATE channels SET name = CASE WHEN name = id THEN ? ELSE name END WHERE id = ?", name, id_)
            else:
                if not db("SELECT starter FROM channels WHERE id = ?", id_)[0]["starter"]:
                    db("DELETE FROM channels WHERE id = ? AND NOT followed", id_)
                raise Refused(503, "YouTube gives no videos for that channel. Check it, or try again later." if e.args[0] else AWAY) from None
    db("UPDATE channels SET followed = 1, since = ?, picture = coalesce(?, picture), due = min(due, ?) WHERE id = ?", time.time(), picture, time.time() + HOUR, id_)
    got = db("SELECT id, name, good FROM channels WHERE id = ?", id_)[0]
    return {"id": got["id"], "name": got["name"], **({} if got["good"] else {"waiting": 1})}


def mark(video, liked=None, watched=None):
    if liked not in (None, -1, 0, 1) or watched not in (None, 0, 1):
        raise ValueError("bad mark")
    known = db("SELECT channel, title FROM videos WHERE id = ? UNION SELECT channel, title FROM marks WHERE video = ? UNION SELECT channel, title FROM places WHERE id = ?", video, video, video)
    known = known or [FOUND[video]] if video in FOUND else known
    if not known:
        raise Refused(404, "That video isn't here any more")
    with LOCK:
        db("INSERT INTO marks (video, channel, title, at) VALUES (?, ?, ?, ?) ON CONFLICT (video) DO NOTHING", video, known[0]["channel"], known[0]["title"], time.time())
        db("UPDATE marks SET liked = coalesce(?, liked), watched = coalesce(?, watched), at = ? WHERE video = ?", liked, watched, time.time(), video)
        db("DELETE FROM marks WHERE video = ? AND NOT liked AND NOT watched", video)


def answer(video, said):
    likes = {"like": 1, "no": -1, "skip": 0}[said]
    with LOCK:
        cards = setting("taste", [])
        card = next((c for c in cards if c["id"] == video), None)
        if not card:
            raise Refused(409, "The test was started again somewhere else. These are the new videos.")
        db("INSERT INTO marks (video, channel, title, at) VALUES (?, ?, ?, ?) ON CONFLICT (video) DO NOTHING", card["id"], card["channel"], card["title"], time.time())
        mark(card["id"], liked=likes)
        card["answer"] = said
        set_("taste", cards)


def about_me(q):
    """One change at a time, so that an old page can't undo what was written on another: interests to add, one to remove, or a new bio
    with the one it was made from. If that isn't the bio here any more, nothing changes. Answers with what is here now."""
    with LOCK:
        me = setting("me", NOBODY)
        kept = {i.lower(): i for i in me["interests"]}
        if "bio" in q:
            if type(q["bio"]) is not str or type(q["was"]) is not str:
                raise ValueError("bad words")
            if q["was"] == me["bio"]:
                me["bio"] = q["bio"][:4000]
        elif "add" in q:
            if type(q["add"]) is not list or any(type(i) is not str for i in q["add"]):
                raise ValueError("bad words")
            kept.update({i.lower(): i for i in (" ".join(i.split())[:60] for i in q["add"]) if i})
            if len(kept) > 60:
                raise Refused(422, "That's more than 60 interests, the most it can keep.")
        else:
            kept.pop(str(q["remove"]).lower(), None)
        me = {"bio": me["bio"], "interests": list(kept.values())}
        set_("me", me)
        return me


# Pictures come through here, so that nothing of Google's loads until he plays something. The newest few hundred stay in memory.
SEEN, SEEN_LOCK, SEEN_MOST, FETCHING = OrderedDict(), threading.Lock(), 24 * 2**20, threading.Semaphore(6)


def picture(kind, id_):
    if kind == "channel":
        addresses = [c["picture"] for c in db("SELECT picture FROM channels WHERE id = ?", id_) if c["picture"]] or [FACES[i] for i in [id_] if i in FACES]
    else:
        known = db("SELECT id FROM videos WHERE id = ? UNION SELECT id FROM places WHERE id = ? UNION SELECT video FROM marks WHERE video = ?", id_, id_, id_) or any(c["id"] == id_ for c in setting("taste", [])) or id_ in FOUND
        addresses = [f"https://i.ytimg.com/vi/{id_}/{size}.jpg" for size in ("hq720" if kind == "big" else "sddefault", "hqdefault")] if known else []
    with SEEN_LOCK:
        if (kind, id_) in SEEN:
            SEEN.move_to_end((kind, id_))
            return SEEN[kind, id_]
    for address in addresses:
        try:
            with FETCHING:
                data, _, type_ = fetch(address, PICTURES, 2**20)
        except Away as e:
            if e.args[0]:
                continue
            break
        type_ = type_.split(";")[0]
        if (type_, data[:3]) in (("image/jpeg", b"\xff\xd8\xff"), ("image/png", b"\x89PN"), ("image/webp", b"RIF")):
            with SEEN_LOCK:
                SEEN[kind, id_] = data, type_
                while sum(len(d) for d, _ in SEEN.values()) > SEEN_MOST:
                    SEEN.popitem(last=False)
            return data, type_
    raise Refused(404, "No picture")


@lru_cache(500)
def sponsored(id_, hour):
    """The sponsored parts of a video, as [from, to] in seconds. SponsorBlock only hears the first 4 letters of a scrambled ID, which many videos share."""
    try:
        found = json.loads(fetch(f"https://sponsor.ajay.app/api/skipSegments/{sha256(id_.encode()).hexdigest()[:4]}?category=sponsor&actionType=skip", SPONSORS, 2**22)[0])
    except Away as e:
        if e.args[0] == 404:   # nothing known for any of them
            return []
        raise Refused(503, "Sponsored parts can't be looked up right now") from None
    parts = []
    for a, b in sorted((float(a), float(b)) for v in found if v["videoID"] == id_ for s in v["segments"] if s["category"] == "sponsor" and s["votes"] >= 0 for a, b in [s["segment"]]):
        if parts and a <= parts[-1][1] + 1:
            parts[-1][1] = max(b, parts[-1][1])
        elif b - a >= 1:
            parts.append([a, b])
    return parts


def inside(o, key):
    """Everything under this name, however deep, in order."""
    for k, v in o.items() if isinstance(o, dict) else enumerate(o) if isinstance(o, list) else ():
        if k == key:
            yield v
        else:
            yield from inside(v, key)


MORE = r"[A-Za-z0-9_%=-]{10,4000}"   # what YouTube gives to ask for the next ones with


@lru_cache(1)
def version(day):
    """What YouTube's own page calls itself today. Its transcripts are asked for in that name."""
    found = re.search(rb'"INNERTUBE_CLIENT_VERSION":"([\d.]+)"', fetch("https://www.youtube.com/", PAGES, 2**22, rb'"INNERTUBE_CLIENT_VERSION":"[\d.]+"')[0])
    if not found:
        raise Away(None)
    return found[1].decode()


def transcript(id_):
    """What is said in a video, as [from, to, text] in seconds, as YouTube's own "Show transcript" gives it. Empty when it has none."""
    if had := db("SELECT lines FROM transcripts WHERE video = ?", id_):
        return json.loads(had[0]["lines"])
    try:
        ask = b"\x0a\x0b" + id_.encode() + b"\x18\x01"
        got = json.loads(fetch("https://www.youtube.com/youtubei/v1/get_panel?prettyPrint=false", PAGES, 2**24, ask={"context": {"client": {"clientName": "WEB", "clientVersion": version(time.time() // DAY), "hl": "en"}},
            "panelId": "PAmodern_transcript_view", "params": b64encode(b"\xaa\x09" + bytes([len(ask)]) + ask).decode()})[0])
    except (Away, ValueError):
        raise Refused(503, "The transcript can't be reached right now") from None
    items, lines = list(inside(got, "transcriptSegmentViewModel")), []
    times = [t for part in inside(got, "timedSyncDataList") for t in part if "endTimeMs" in t]   # the others are chapter headings
    for n, said in enumerate(items):
        text = " ".join((said.get("simpleText") or (said.get("text") or {}).get("content") or "").split())[:1000]
        shown = sum(int(x) * 60**i for i, x in enumerate(reversed(said["timestamp"].split(":"))))
        start, end = (int(times[n]["videoTimeMs"]) / 1000, int(times[n]["endTimeMs"]) / 1000) if len(times) == len(items) else (shown, 0)
        if abs(start - shown) > 2:   # the exact times are in some other order
            start, end = shown, 0
        if text:
            lines.append([start, end, text])
    for line, after in zip(lines, lines[1:] + [[lines[-1][0] + 5]] if lines else []):
        if line[1] <= line[0]:
            line[1] = max(after[0], line[0] + .1)
    db("INSERT OR REPLACE INTO transcripts VALUES (?, ?, ?)", id_, json.dumps(lines, ensure_ascii=False), time.time())
    return lines


@lru_cache(200)
def comments(id_, more, quarter):
    """What people wrote under a video, the best first, 20 at a time, as YouTube's own page asks for it. `more` is what YouTube gave for the next ones, or for the replies to one."""
    def ask(**what):
        return json.loads(fetch("https://www.youtube.com/youtubei/v1/next?prettyPrint=false", PAGES, 2**24, ask={"context": {"client": {"clientName": "WEB", "clientVersion": version(time.time() // DAY), "hl": "en"}}, **what})[0])
    token = lambda x: next((t for t in inside(x, "token") if isinstance(t, str) and re.fullmatch(MORE, t)), None)
    try:
        if not more and not (more := token([s for s in inside(ask(videoId=id_), "itemSectionRenderer") if s.get("sectionIdentifier") == "comment-item-section"])):
            return {"count": "", "comments": [], "more": None}   # turned off
        got = ask(continuation=more)
    except (Away, ValueError):
        raise Refused(503, "The comments can't be reached right now") from None
    written, found, after = {c.get("key"): c for c in inside(got, "commentEntityPayload")}, [], None
    for item in (i for items in inside(got, "continuationItems") for i in items):
        c = written.get(next(inside(item, "commentKey"), None))
        if "continuationItemRenderer" in item:
            after = token(item)
        elif c and (text := str(((c.get("properties") or {}).get("content") or {}).get("content") or "").strip()[:10000]):
            by, bar = c.get("author") or {}, c.get("toolbar") or {}
            short = lambda x: str(x or "").strip()[:60]
            found.append({"name": short(by.get("displayName")), "creator": by.get("isCreator") is True, "text": text, "ago": short(c["properties"].get("publishedTime")),
                          "likes": short(bar.get("likeCountNotliked")), "pinned": any(inside(item, "pinnedText")), "replies": short(bar.get("replyCount")), "more": token((item.get("commentThreadRenderer") or {}).get("replies"))})
    count = next(inside(got, "commentsHeaderRenderer"), {}).get("countText") or {}
    return {"count": next(iter(re.findall(r"[\d,.]+[KMB]?", "".join(str(r.get("text")) for r in count.get("runs") or []))), ""), "comments": found, "more": after}


FOUND, FACES, NAMES = {}, {}, {}   # the videos the last searches found, by ID, so that those can be shown, liked and refused too, and the pictures and names of the channels


@lru_cache(50)
def search(words, hour):
    """What YouTube itself finds. Only ever when he asks."""
    try:
        got = json.loads(fetch("https://www.youtube.com/youtubei/v1/search?prettyPrint=false", PAGES, 2**23, ask={"context": {"client": {"clientName": "WEB", "clientVersion": version(time.time() // DAY), "hl": "en"}}, "query": words})[0])
    except (Away, ValueError):
        raise Refused(503, "YouTube's search can't be reached right now") from None
    text, found = lambda x: " ".join(((x or {}).get("simpleText") or "".join(r.get("text", "") for r in (x or {}).get("runs", []))).split())[:200], {}
    for v in inside(got, "videoRenderer"):
        id_, by = str(v.get("videoId")), (v.get("ownerText") or {}).get("runs") or [{}]
        channel = str(next(inside(by, "browseId"), ""))
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", id_) and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel) and text(v.get("title")):
            age = re.search(r"(\d+) (minute|hour|day|week|month|year)s? ago", text(v.get("publishedTimeText")))
            found[id_] = {"id": id_, "title": text(v["title"]), "channel": channel, "name": text(v["ownerText"]), "long": text(v.get("lengthText")),
                          "at": time.time() - int(age[1]) * {"minute": 60, "hour": HOUR, "day": DAY, "week": 7 * DAY, "month": 30.5 * DAY, "year": 365.25 * DAY}[age[2]] - 60 if age else None}
    channels = {}
    for c in inside(got, "channelRenderer"):
        id_, face = str(c.get("channelId")), next((str(t.get("url")) for t in reversed((c.get("thumbnail") or {}).get("thumbnails") or [])), "")
        if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", id_) and text(c.get("title")) and id_ not in channels and len(channels) < 3:
            NAMES.pop(id_, None)
            NAMES[id_] = text(c["title"])
            channels[id_] = {"id": id_, "name": text(c["title"]), "size": next((t for t in (text(c.get("subscriberCountText")), text(c.get("videoCountText"))) if "subscriber" in t), "")}   # YouTube puts it in either
            if face:
                FACES.pop(id_, None)
                FACES[id_] = "https:" + face if face.startswith("//") else face
    for id_, v in found.items():
        FOUND.pop(id_, None)
        FOUND[id_] = v
    for kept, most in ((FOUND, 500), (FACES, 200), (NAMES, 200)):
        for id_ in list(kept)[:-most]:
            kept.pop(id_, None)
    return {"channels": list(channels.values()), "videos": list(found.values())}


def look_for(words):
    if not (words := " ".join(words.split())[:200]):
        return {"channels": [], "videos": []}
    marks = {m["video"]: m for m in db("SELECT video, liked, watched FROM marks")}
    got = search(words.lower(), time.time() // HOUR)
    return {**got, "videos": [{**v, "liked": marks.get(v["id"], {}).get("liked", 0), "watched": marks.get(v["id"], {}).get("watched", 0)} for v in got["videos"]]}


# ---- For the assistant on every page, by mcp.py

def fitting(found, most):
    """As many of these as fit in so many bytes, and how many were left out."""
    kept = []
    for f in found:
        most -= len(json.dumps(f, ensure_ascii=False).encode()) + 2
        if most < 0:
            break
        kept.append(f)
    return kept, len(found) - len(kept)


def find_known(words):
    return [{**f, **({"id": f["open"].split("#channel/")[1]} if f["kind"] == "Channel" else {})} for f in mcp.linked(BASE, find(words))]


def to_watch():
    s, most = state(12), 10
    videos = s["going"][:most] + s["best"]
    about = {v["id"]: v["about"] for v in db(f"SELECT id, about FROM videos WHERE id IN ({','.join('?' * len(videos))})", *(v["id"] for v in videos))}
    clock = lambda seconds: str(timedelta(seconds=int(seconds)))
    def show(v, **more):
        what = (v["what"] or about.get(v["id"]) or "")[:150]
        return {"title": v["title"], "channel": v["name"], **more, **({"about": what} if what else {}), "open": f"{BASE}/#play/{v['id']}"}
    middle, _ = fitting([show(v, stopped_at=clock(v["place"]), length=clock(v["length"])) for v in s["going"][:most]], 3500)
    best, _ = fitting([show(v, **({"length": "a YouTube Short"} if v["short"] else {})) for v in s["best"]], 4000)
    return {"in_the_middle": middle, "suggested": best, "left_out": {"in_the_middle": len(s["going"]) - len(middle), "suggested": "more on the page" if s["more"]["best"] or len(best) < len(s["best"]) else 0},
            **({"note": "The first videos are still on their way."} if s["loading"] else {})}


def following():
    channels = db("SELECT id, name FROM channels WHERE followed ORDER BY name COLLATE NOCASE")
    kept, left = fitting([{"name": c["name"], "open": f"{BASE}/#channel/{c['id']}"} for c in channels], 7500)
    if left:   # then only their names, which find turns into addresses: rather all channels than all fields
        kept, left = fitting([c["name"] for c in channels], 7500)
    return {"count": len(channels), "channels": kept, "left_out": left}


def follow_channel(id):
    def check():
        found = db("SELECT name, followed FROM channels WHERE id = ? AND (followed OR starter OR good) AND name != ''", id)
        if not found:
            raise mcp.Wrong("Videos doesn't know a channel with that id. Use an id that find gives. Other channels can be added on the page, under Channels.")
        if found[0]["followed"]:
            raise mcp.Wrong(f"{found[0]['name']} is followed already.")
        if db("SELECT count(*) AS n FROM channels WHERE followed")[0]["n"] >= FOLLOWS:
            raise mcp.Wrong(f"That's {FOLLOWS} channels, the most it can follow.")
        return found[0]["name"]
    def do():
        check()
        got = follow(id)
        return {"following": got["name"], "open": f"{BASE}/#channel/{got['id']}", **({"note": "Its videos come when YouTube gives them."} if "waiting" in got else {})}
    return mcp.Change(f"Follow the YouTube channel “{check()}” in Videos. Its new videos will be listed under Newest, and suggested more often under For you.", do)


TOOLS = [mcp.tool("find", "Look in Videos", "Finds videos and channels that the app already has, 8 at most. It doesn't search YouTube. All the words must be in the title, channel or summary. Channels have an id, for follow_channel.", find_known, {"words": mcp.text("A few words", maxLength=100)}),
         mcp.tool("to_watch", "What to watch", "Videos begun but not finished, the last one first, and about 12 suggested now, the best first. Times are h:mm:ss. The length is only known of those begun.", to_watch),
         mcp.tool("following", "Channels followed", "The YouTube channels the person follows, by name. If there are very many, only their names.", following),
         mcp.tool("follow_channel", "Follow a channel", "Follows a YouTube channel that the app already knows.", follow_channel, {"id": mcp.text("The channel's id, from find", maxLength=24)}, changes=True)]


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
        url = urlsplit(self.path)
        if url.path == "/":
            with open(HERE + "/index.html", "rb") as f:
                return self.reply(200, f.read().replace(b"<!-- tabs -->", TABS), "text/html; charset=utf-8", **{"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                    f"script-src 'unsafe-inline' {self.headers['Host'] + '/tabs.js' if BASE else ''}; connect-src 'self'; img-src 'self'; frame-src https://www.youtube.com; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        if url.path == "/api/health":
            db("SELECT 1")
            return self.reply(200, {"ok": True})
        if url.path == "/api/state":
            global OPENED
            OPENED = time.time()
            q = parse_qs(url.query)
            return self.reply(200, state(max(1, min(int(q.get("count", ["48"])[0]), 500)), q.get("topic", [""])[0][:40] or None))
        if url.path == "/api/new":
            return self.reply(200, new())
        if url.path == "/api/find":
            return self.reply(200, find(parse_qs(url.query).get("q", [""])[0]))
        if m := re.fullmatch(r"/api/channel/(UC[A-Za-z0-9_-]{22})", url.path):
            return self.reply(200, channel(m[1]))
        if m := re.fullmatch(r"/api/video/([A-Za-z0-9_-]{11})", url.path):
            return self.reply(200, one(m[1]))
        if m := re.fullmatch(r"/api/sponsored/([A-Za-z0-9_-]{11})", url.path):
            return self.reply(200, sponsored(m[1], time.time() // HOUR))
        if m := re.fullmatch(r"/api/transcript/([A-Za-z0-9_-]{11})", url.path):
            return self.reply(200, transcript(m[1]))
        if m := re.fullmatch(r"/picture/(video|big|channel)/([A-Za-z0-9_-]{11,24})", url.path):
            data, kind = picture(*m.groups())
            return self.reply(200, data, kind, **{"Cache-Control": "private, max-age=86400"})
        self.reply(404, {"error": "Not found"})

    def post(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= 2**16:
            self.close_connection = True
            return self.reply(413, {"error": "Too big"})
        path, raw = urlsplit(self.path).path, self.rfile.read(size)
        if path == "/mcp":
            code, body = mcp.answer("videos", TOOLS, self.headers, raw, (Refused,))
            return self.reply(code, b"" if body is None else body)
        q = mcp.parsed(raw or b"{}")
        if path == "/api/follow":
            return self.reply(200, follow(str(q["what"])[:500]))
        if path == "/api/search":   # not in the address, so that it stays out of any log
            return self.reply(200, look_for(str(q["words"])))
        if path == "/api/comments":
            video, more = str(q["video"]), q.get("more")
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video) or more is not None and not re.fullmatch(MORE, str(more)):
                raise ValueError("bad comments")
            return self.reply(200, comments(video, more, time.time() // 900))
        if path == "/api/unfollow":
            db("UPDATE channels SET followed = 0, since = ? WHERE id = ?", time.time(), str(q["id"]))
        elif path == "/api/me":
            return self.reply(200, about_me(q))
        elif path == "/api/pace":
            set_("pace", {"on": bool(q["on"]), "speed": max(1, min(round(float(q["speed"]), 1), 12))})
        elif path == "/api/place":
            return self.reply(200, keep_place(str(q["video"]), q["place"], q["length"]))
        elif path == "/api/mark":
            mark(str(q["video"]), q.get("liked"), q.get("watched"))
        elif path == "/api/taste/start":
            deal()
        elif path == "/api/taste/answer":
            answer(str(q["video"]), q["answer"])
        else:
            return self.reply(404, {"error": "Not found"})
        self.reply(200, {"ok": True})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    os.umask(0o077)
    add_starters()
    db("UPDATE channels SET due = 0 WHERE NOT good AND NOT fails")   # one that was being read when it stopped
    threading.Thread(target=keep_up, daemon=True).start()
    threading.Thread(target=keep_thinking, daemon=True).start()
    print("HomeOS Watch:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
    ThreadingHTTPServer.request_queue_size = 64   # a page of pictures asks for many at once
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3700))), Handler).serve_forever()
