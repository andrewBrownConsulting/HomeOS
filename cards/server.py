"""HomeOS Flash Cards: decks to learn from. FSRS, the method Anki uses, decides when each card comes back."""
import base64
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from fsrs import Card, Rating, Scheduler, State

import anki

DATA, STATUS = os.environ.get("DATA", "/data"), os.environ.get("STATUS", "/status")
BASE, PUBLIC = os.environ.get("BASE_PATH", ""), os.environ.get("PUBLIC_HOST")   # PUBLIC is set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
MEDIA, PARTS = f"{DATA}/media", f"{DATA}/parts"
PIECE, BIGGEST, PICTURE = 16 * 2**20, 2 * 2**30, 20 * 2**20   # Cloudflare refuses requests over 100 MB, so files to import come in pieces
SPARE = int(os.environ.get("SPARE", 3 * 2**30))   # left free on the server's small disk, for everything else on it
BIN_DAYS, LIMIT = 30, 20   # days that deleted things can be put back; new cards a day for a new deck
AHEAD = 20 * 60   # a card you are still learning may come this much early, when nothing else is left
NEW, LEARNING, REVIEW, AGAIN = 0, 1, 2, 3   # 1 to 3 as in FSRS
FILE = r"[0-9a-f]{64}\.[a-z0-9]{3,4}"

GIVEN, KEY_FILE = os.environ.get("ANTHROPIC_API_KEY", ""), DATA + "/claude.key"
MONTHLY = float(os.environ.get("CLAUDE_MONTHLY") or 5)   # dollars it may spend on making decks in a calendar month. The other apps have their own
MODEL, IN, OUT, SEARCH = "claude-opus-5-6", 4e-6, 20e-6, .01   # dollars for one token in, one out, and one search
SEARCHES, MOST, SECONDS, RESERVE = 4, 24000, 600, 1.5   # RESERVE: dollars set aside while a deck is made, more than one should ever cost
HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude.py")

SCHEDULER = Scheduler()   # aims at remembering 9 of 10
EXACT = Scheduler(enable_fuzzing=False)


class Sorry(Exception):
    def __init__(self, code, why, **more):
        self.code, self.why, self.more = code, why, more


for folder in (MEDIA, PARTS):
    os.makedirs(folder, exist_ok=True)
DB = sqlite3.connect(f"{DATA}/cards.db", check_same_thread=False, isolation_level=None)
DB.row_factory = sqlite3.Row
LOCK, WAKE, BUSY, NOW = threading.RLock(), threading.Event(), set(), {}   # NOW: how far each import is
MAKE, DOING, TROUBLE = threading.Event(), "", ""   # DOING: what Claude is doing for the deck being made. TROUBLE: what is wrong with the key or the money
DB.executescript("""
PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS deck (id INTEGER PRIMARY KEY, name TEXT NOT NULL, most INTEGER NOT NULL, gone REAL);
CREATE UNIQUE INDEX IF NOT EXISTS deck_name ON deck (name) WHERE gone IS NULL;
CREATE TABLE IF NOT EXISTS card (id INTEGER PRIMARY KEY, deck INTEGER NOT NULL REFERENCES deck ON DELETE CASCADE, front TEXT NOT NULL, back TEXT NOT NULL,
  alone INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL, words TEXT NOT NULL, origin TEXT UNIQUE, off INTEGER NOT NULL DEFAULT 0, made REAL NOT NULL, gone REAL,
  state INTEGER NOT NULL DEFAULT 0, step INTEGER, s REAL, d REAL, due REAL, last REAL, reps INTEGER NOT NULL DEFAULT 0, lapses INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS card_turn ON card (deck, state, due);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, card INTEGER NOT NULL REFERENCES card ON DELETE CASCADE, at REAL NOT NULL, rating INTEGER NOT NULL, new INTEGER NOT NULL, before TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS log_at ON log (at);
CREATE INDEX IF NOT EXISTS log_card ON log (card);
CREATE TABLE IF NOT EXISTS import (id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL, modified INTEGER NOT NULL, got INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, said TEXT, touched REAL NOT NULL);
CREATE TABLE IF NOT EXISTS making (id INTEGER PRIMARY KEY, topic TEXT NOT NULL, many INTEGER NOT NULL, state TEXT NOT NULL, said TEXT, deck INTEGER, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS setting (name TEXT PRIMARY KEY, value TEXT NOT NULL);
""")
if "sources" not in [c["name"] for c in DB.execute("PRAGMA table_info(deck)")]:   # the pages a deck made by Claude was looked up on
    DB.execute("ALTER TABLE deck ADD COLUMN sources TEXT")
HERE = "card.gone IS NULL AND card.off = 0 AND card.deck IN (SELECT id FROM deck WHERE gone IS NULL)"
STUDY = ("state", "step", "s", "d", "due", "last", "reps", "lapses")   # what an answer changes, and undo brings back


def rows(sql, *args):
    with LOCK:
        return [dict(r) for r in DB.execute(sql, args)]


@contextmanager
def together():
    """All of it or nothing."""
    with LOCK:
        DB.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            DB.execute("ROLLBACK")
            raise
        DB.execute("COMMIT")


def change(table, id, **new):
    with LOCK:
        DB.execute(f"UPDATE {table} SET {', '.join(k + ' = ?' for k in new)} WHERE id = ?", (*new.values(), id))


def one(table, id, what):
    found = rows(f"SELECT * FROM {table} WHERE id = ?", id)
    if not found:
        raise Sorry(404, f"That {what} isn't here any more")
    return found[0]


def free():
    return shutil.disk_usage(DATA).free


def room(size=0):
    if free() - size < SPARE:
        raise Sorry(507, "The server's disk is nearly full")


def folded(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


# --- Decks and cards ------------------------------------------------------------------------------------------------------

def deck_named(name):
    name = " ".join(str(name).split())[:200]
    if not name:
        raise Sorry(400, "A deck needs a name")
    with LOCK:
        found = rows("SELECT id FROM deck WHERE name = ? AND gone IS NULL", name)
        return found[0]["id"] if found else DB.execute("INSERT INTO deck (name, most) VALUES (?, ?)", (name, LIMIT)).lastrowid


def ours(at):
    """The address of a picture or sound that is already here."""
    m = re.fullmatch(rf"(?:.*/)?media/({FILE})", at)
    return f"media/{m[1]}" if m and os.path.exists(f"{MEDIA}/{m[1]}") else None


def written(front, back, media):
    """What the card table keeps of two sides."""
    (front, a), (back, b) = anki.clean(front, media), anki.clean(back, media)
    show = lambda side, text: side if text or "<img" in side or "<audio" in side else ""
    front, back = show(front, a), show(back, b)
    return {"front": front, "back": back, "title": a[:200] or ("Picture" if "<img" in front else "Sound"), "words": folded(f"{a} {b}")}


def side(b, name):
    if not isinstance(b[name], str):
        raise ValueError
    return b[name]


def save(b, id=None):
    new = written(side(b, "front"), side(b, "back"), ours)
    if not new["front"] or not new["back"]:
        raise Sorry(400, "A card needs a front and a back")
    if id:
        one("card", id, "card")
        change("card", id, **new, deck=one("deck", int(b["deck"]), "deck")["id"])
        return {"id": id}
    with together():
        deck = one("deck", int(b["deck"]), "deck")["id"]
        both = [new, written(new["back"], new["front"], ours)] if b.get("both") else [new]
        ids = [insert(deck, n) for n in both]
    return {"id": ids[0], "made": len(ids)}


def insert(deck, new, **more):
    new = {"deck": deck, "made": time.time(), **new, **more}
    return DB.execute(f"INSERT INTO card ({', '.join(new)}) VALUES ({', '.join('?' * len(new))})", (*new.values(),)).lastrowid


def keep_file(source, end):
    """Stores a picture or sound under the sum of what is in it, so the same one is kept once."""
    digest, part = hashlib.sha256(), f"{PARTS}/{threading.get_ident()}.media"
    try:
        with open(part, "wb") as f:
            while block := source.read(2**18):
                digest.update(block)
                f.write(block)
        name = f"{digest.hexdigest()}.{end}"
        os.replace(part, f"{MEDIA}/{name}")
    finally:
        if os.path.exists(part):
            os.remove(part)
    return f"media/{name}"


def shown(c):
    return {k: c[k] for k in ("id", "deck", "front", "back", "title", "off", "gone", "state", "due", "reps", "lapses")}


def cards(deck, q, skip):
    words = folded(q[:200]).split()
    where = "deck = ? AND gone IS NULL" + " AND instr(words, ?)" * len(words)
    sources = rows("SELECT sources FROM deck WHERE id = ?", deck)
    return {"sources": json.loads(sources[0]["sources"] or "[]") if sources else [], "cards": [shown(c) for c in rows(f"SELECT * FROM card WHERE {where} ORDER BY id DESC LIMIT 100 OFFSET ?", deck, *words, skip)],
            "count": rows(f"SELECT count(*) n FROM card WHERE {where}", deck, *words)[0]["n"],
            "gone": [shown(c) for c in rows("SELECT * FROM card WHERE deck = ? AND gone IS NOT NULL ORDER BY gone DESC LIMIT 100", deck)]}


def find(q):
    words = folded(q[:200]).split()
    if not words:
        return []
    hits = rows(f"SELECT card.id, card.title, card.made, deck.name FROM card JOIN deck ON deck.id = card.deck WHERE card.gone IS NULL AND deck.gone IS NULL {'AND instr(card.words, ?) ' * len(words)} "
                "ORDER BY instr(card.words, ?) = 1 DESC, card.id DESC LIMIT 8", *words, words[0])
    return [{"title": h["title"], "from": h["name"], "kind": "Flash card", "at": h["made"], "picture": None, "open": f"#card/{h['id']}"} for h in hits]


# --- Studying. A day begins at 4 in the morning where the person is, so the page says when that is --------------------------

def day(b):
    start, end = float(b["start"]), float(b["end"])
    if not (math.isfinite(start) and 22 * 3600 <= end - start <= 26 * 3600 and abs(time.time() - start) < 3 * 86400):
        raise ValueError
    return start, end


def counts(start, end):
    """What is left today, for each deck."""
    now, found = time.time(), {}
    for d in rows("SELECT id, name, most FROM deck WHERE gone IS NULL ORDER BY name COLLATE NOCASE"):
        found[d["id"]] = {**d, "new": 0, "learning": 0, "due": 0, "total": 0, "fresh": 0}
    for r in rows(f"SELECT deck, state, count(*) n, sum(state != 0 AND due < ?) due FROM card WHERE {HERE} GROUP BY deck, state", end):
        d = found[r["deck"]]
        d["total"] += r["n"]
        if r["state"] == NEW:
            d["fresh"] = r["n"]
        else:
            d["due" if r["state"] == REVIEW else "learning"] += r["due"]
    begun = {r["deck"]: r["n"] for r in rows("SELECT card.deck, count(*) n FROM log JOIN card ON card.id = log.card WHERE log.new = 1 AND log.at >= ? GROUP BY card.deck", start)}
    for d in found.values():
        d["new"] = max(min(d["fresh"], d["most"] - begun.get(d["id"], 0)), 0)
    return found


def elapsed(last, start, now):
    """Days since the last answer, by the calendar: a card from last night was seen a day ago this morning."""
    return max(1 + math.floor((start - last) / 86400), 1) if last < start else 0


def answered(c, rating, start, now, scheduler=EXACT):
    """The card after an answer."""
    stamp = lambda t: datetime.fromtimestamp(t, timezone.utc)
    last = None if c["last"] is None else stamp(now - 86400 * elapsed(c["last"], start, now))
    fresh = c["state"] == NEW
    card = Card(card_id=c["id"], state=State(LEARNING if fresh else c["state"]), step=0 if fresh else c["step"], stability=c["s"], difficulty=c["d"], due=stamp(now), last_review=last)
    after, _ = scheduler.review_card(card, Rating(rating), stamp(now))
    return {"state": after.state.value, "step": after.step, "s": after.stability, "d": after.difficulty, "due": after.due.timestamp(), "last": now,
            "reps": c["reps"] + 1, "lapses": c["lapses"] + (c["state"] == REVIEW and rating == 1)}


def sure(c, rating, start, now):
    """The same with a little chance in it, so cards learned together don't stay together. The chance is the same each time you ask, so a button keeps its word."""
    with LOCK:
        random.seed(f"{c['id']}:{c['reps']}")
        try:
            return answered(c, rating, start, now, SCHEDULER)
        finally:
            random.seed()


def span(seconds):
    if seconds < 3600:
        return f"{max(math.floor(seconds / 60 + .501), 1)} min"   # always 6 for five and a half
    if seconds < 86400 * .99:
        return f"{round(seconds / 3600)} h"
    days = round(seconds / 86400)
    return f"{days} day{'s' * (days != 1)}" if days < 31 else f"{days / 30.4:.1f} months".replace(".0", "") if days < 365 else f"{days / 365.25:.1f} years".replace(".0", "")


def turn(deck, b, show=None):
    """The next card, with what each button would do."""
    start, end = day(b)
    now, left = time.time(), counts(start, end)
    if deck and deck not in left:
        raise Sorry(404, "That deck isn't here any more")
    some = [left[deck]] if deck else [*left.values()]
    ids = ",".join(str(d["id"]) for d in some) or "0"
    pick = lambda where, *args: next(iter(rows(f"SELECT * FROM card WHERE {HERE} AND deck IN ({ids}) AND {where} LIMIT 1", *args)), None)
    c = pick("id = ?", show) if show else None
    c = c or pick("state IN (1, 3) AND due <= ? ORDER BY due", now) or pick("state = 2 AND due < ? ORDER BY due, id", end)
    fresh = [str(d["id"]) for d in some if d["new"]]
    if not c and fresh:
        c = pick(f"state = 0 AND deck IN ({','.join(fresh)}) ORDER BY id")
    c = c or pick("state IN (1, 3) AND due <= ? ORDER BY due", now + AHEAD)
    later = None if c else pick("state != 0 AND due >= ? ORDER BY due", now)
    past = rows("SELECT 1 FROM log WHERE at >= ? LIMIT 1", start)
    return {"card": c and {**shown(c), "alone": c["alone"], "in": left[c["deck"]]["name"], "says": [span(sure(c, r, start, now)["due"] - now) for r in (1, 2, 3, 4)]},
            "left": {k: sum(d[k] for d in some) for k in ("new", "learning", "due")}, "undo": bool(past), "again": later and later["due"],
            "more": sum(d["fresh"] for d in some), "total": sum(d["total"] for d in some)}


def answer(id, b):
    start, _ = day(b)
    rating, now = b["rating"], time.time()
    if type(rating) is not int or not 1 <= rating <= 4:
        raise ValueError
    with together():
        c = one("card", id, "card")
        if c["reps"] != b["reps"] or c["gone"]:
            raise Sorry(409, "That card was answered already")
        DB.execute("INSERT INTO log (card, at, rating, new, before) VALUES (?, ?, ?, ?, ?)", (id, now, rating, c["state"] == NEW, json.dumps({k: c[k] for k in STUDY})))
        change("card", id, **sure(c, rating, start, now))
    return turn(int(b["deck"]), b)


def undo(b):
    start, _ = day(b)
    with together():
        last = rows("SELECT * FROM log WHERE at >= ? ORDER BY id DESC LIMIT 1", start)
        if not last:
            raise Sorry(409, "There is nothing to undo")
        change("card", last[0]["card"], **json.loads(last[0]["before"]))
        DB.execute("DELETE FROM log WHERE id = ?", (last[0]["id"],))
    return turn(int(b["deck"]), b, last[0]["card"])


# --- Importing. The file comes in pieces, and one after the other is read in the background ---------------------------------

def begin(name, size, modified):
    name = os.path.basename(str(name))[:200]
    if type(size) is not int or type(modified) is not int or size <= 0:
        raise ValueError
    if not name.lower().endswith((".apkg", ".colpkg", ".txt", ".csv", ".tsv")):
        raise Sorry(415, "Choose an Anki file (.apkg or .colpkg) or a list (.txt, .csv or .tsv)")
    if size > BIGGEST:
        raise Sorry(413, "A file can be 2 GB at most")
    id = hashlib.sha256(f"{name}\n{size}\n{modified}".encode()).hexdigest()[:16]
    with LOCK:
        found = rows("SELECT * FROM import WHERE id = ?", id)
        if not found or found[0]["state"] in ("done", "failed"):
            room(size)
            open(f"{PARTS}/{id}", "wb").close()
            DB.execute("INSERT OR REPLACE INTO import (id, name, size, modified, state, touched) VALUES (?, ?, ?, ?, 'coming', ?)", (id, name, size, modified, time.time()))
        return {"id": id, "got": one("import", id, "file")["got"]}


def receive(id, start, size, read):
    with LOCK:
        i = one("import", id, "file")
        if id in BUSY:
            raise Sorry(409, "A piece is still arriving", got=i["got"])
        if i["state"] != "coming" or start != i["got"]:
            raise Sorry(409, "That isn't the next piece", got=i["got"])
        if not 0 < size <= PIECE or start + size > i["size"]:
            raise Sorry(413, "That piece doesn't fit")
        room(size)
        BUSY.add(id)
    try:
        with open(f"{PARTS}/{id}", "r+b") as f:
            f.truncate(start)
            f.seek(start)
            left = size
            while left:
                block = read(min(left, 2**18))
                if not block:
                    raise ConnectionResetError
                f.write(block)
                left -= len(block)
        done = start + size == i["size"]
        change("import", id, got=start + size, touched=time.time(), state="waiting" if done else "coming")
    finally:
        BUSY.discard(id)
    if done:
        WAKE.set()
    return {"got": start + size, "done": done}


def forget(id):
    with LOCK:
        if id in BUSY or one("import", id, "file")["state"] == "working":
            raise Sorry(409, "That is being worked on. Try again in a moment")
        DB.execute("DELETE FROM import WHERE id = ?", (id,))
    if os.path.exists(f"{PARTS}/{id}"):
        os.remove(f"{PARTS}/{id}")


def bring(i):
    """Reads one file into decks. Cards that are here already are brought up to date and keep what you learned, so doing it twice does no harm."""
    path, added, updated, skipped, kept = f"{PARTS}/{i['id']}", 0, 0, 0, {}
    plain = os.path.splitext(i["name"])[0].replace("_", " ").strip() or "Imported"
    package = anki.opened(path, i["name"], room)

    def media(name):
        if name not in kept:
            kept[name], found = None, package.file(name)
            if found:
                with found[0] as source:
                    room()
                    kept[name] = keep_file(source, found[1])
        return kept[name]
    try:
        batch, seen = [], 0

        def put():
            nonlocal added, updated
            with together():
                decks = {}
                for deck, origin, new, off, known in batch:
                    decks[deck] = decks.get(deck) or deck_named(deck)
                    there = rows("SELECT id FROM card WHERE origin = ?", origin)
                    if there:
                        updated += 1
                        change("card", there[0]["id"], **new, deck=decks[deck], gone=None)
                    else:
                        added += 1
                        insert(decks[deck], new, origin=origin, off=off, **known)
            batch.clear()
        for c in package.cards():
            seen += 1
            new = c and written(c["front"], c["back"], media)
            if not new or not new["front"]:
                skipped += 1
            else:
                deck = plain if c["deck"] == "Default" else c["deck"]
                origin = c["origin"] or "list:" + hashlib.sha256(f"{deck}\n{c['front']}".encode()).hexdigest()
                l = c["learned"]
                known = {"state": REVIEW, "due": l["due"] or time.time(), "last": l["last"] or time.time() - 86400, "s": l["s"], "d": l["d"], "reps": l["reps"], "lapses": l["lapses"]} if l else {}
                batch.append((deck, origin, {**new, "alone": c["alone"]}, c["off"], known))
            if len(batch) >= 200:
                put()
            NOW[i["id"]] = seen / max(package.total, 1)
        put()
    finally:
        package.close()
    if not added + updated:
        raise anki.Unreadable("No cards were found in it that can be shown here")
    many = lambda n: f"{n:,} card{'s' * (n != 1)}"
    return ", ".join(s for s in (f"{many(added)} added" if added else "", f"{many(updated)} brought up to date" if updated else "", f"{many(skipped)} left out, as they can't be shown here" if skipped else "") if s)


# --- Decks made by Claude, one after the other, in a thread of their own so that a long one doesn't hold up an import --------

def spent():
    """This month's dollars."""
    found, month = rows("SELECT value FROM setting WHERE name = 'spent'"), f"{datetime.now(timezone.utc):%Y-%m}"
    then, dollars = json.loads(found[0]["value"]) if found else (month, 0)
    return dollars if then == month else 0


def spend(dollars):
    with LOCK:
        DB.execute("INSERT OR REPLACE INTO setting VALUES ('spent', ?)", (json.dumps([f"{datetime.now(timezone.utc):%Y-%m}", max(spent() + dollars, 0)]),))


def use_key():
    """The key saved on the front page's Settings, or else the one this was started with. claude.py finds it in its environment."""
    try:
        with open(KEY_FILE) as f:
            os.environ["ANTHROPIC_API_KEY"] = f.read()
    except FileNotFoundError:
        os.environ["ANTHROPIC_API_KEY"] = GIVEN


def has_key():
    return bool(os.environ["ANTHROPIC_API_KEY"])


def key():
    """All that ever leaves here about it. Never the key, nor a part of it."""
    return {"set": has_key(), "own": os.path.exists(KEY_FILE), "spent": round(spent(), 2), "monthly": MONTHLY, "trouble": TROUBLE if has_key() else ""}


def set_key(new):
    """Keeps a key once Claude has accepted it, which costs nothing. An empty one takes the saved one away."""
    global TROUBLE
    if new and not re.fullmatch(r"sk-ant-[A-Za-z0-9_-]{20,300}", new):
        raise Sorry(422, "That isn't a whole Claude key. It starts with sk-ant- and has no spaces.")
    if new:
        try:
            p = subprocess.run([sys.executable, HELPER], input='{"job": "check"}', capture_output=True, text=True, timeout=60, env={**os.environ, "ANTHROPIC_API_KEY": new})
            wrong = json.loads(p.stdout).get("error")
        except (subprocess.TimeoutExpired, ValueError):
            wrong = "broken"
        if wrong == "key":
            raise Sorry(422, "Claude refused that key. Check that you copied all of it, and that it wasn't deleted.")
        if wrong:
            raise Sorry(503, "Claude can't check the key right now, so it wasn't saved. Try again in a minute.")
    with LOCK:
        if new:
            with open(os.open(KEY_FILE + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(new)
            os.replace(KEY_FILE + ".part", KEY_FILE)
        elif os.path.exists(KEY_FILE):
            os.remove(KEY_FILE)
        use_key()
        TROUBLE = ""
    return key()


def enough():
    """Never past the month's money: a deck begins only if the most it could cost is still there."""
    if not has_key():
        raise Sorry(409, "Claude needs a key first. Add one in HomeOS Settings")
    if spent() + RESERVE > MONTHLY:
        raise Sorry(409, f"This month's money for making decks is used up (${spent():.2f} of ${MONTHLY:.2f}, and a new deck needs ${RESERVE:.2f} left). It starts again next month")


def wish(b):
    topic, many = " ".join(side(b, "topic").split()), b["many"]
    if not topic:
        raise Sorry(400, "Say what the deck should be about")
    if len(topic) > 500:
        raise Sorry(400, "Say it in 500 letters or fewer")
    if type(many) is not int or not 5 <= many <= 100:
        raise Sorry(400, "A deck can have 5 to 100 cards")
    enough()
    with LOCK:
        if rows("SELECT count(*) n FROM making WHERE state IN ('waiting', 'working')")[0]["n"] >= 5:
            raise Sorry(409, "Five decks are on their way already. Wait for one to be done")
        same = rows("SELECT id FROM making WHERE topic = ? AND many = ? AND state IN ('waiting', 'working')", topic, many)   # a double click
        id = same[0]["id"] if same else DB.execute("INSERT INTO making (topic, many, state, at) VALUES (?, ?, 'waiting', ?)", (topic, many, time.time())).lastrowid
    MAKE.set()
    return {"id": id}


def again(id):
    with LOCK:
        if one("making", id, "deck")["state"] != "failed":
            raise Sorry(409, "That deck is being made already")
        enough()
        change("making", id, state="waiting", said=None, at=time.time())
    MAKE.set()


def dismiss(id):
    with LOCK:
        if one("making", id, "deck")["state"] == "working":
            raise Sorry(409, "That is being made right now")
        DB.execute("DELETE FROM making WHERE id = ?", (id,))


WRONG = {"key": "Claude refused the key. Save a new one in HomeOS Settings", "credit": "The Claude account has no credit left", "busy": "Claude is too busy right now. Try again in a few minutes",
         "away": "The connection to Claude was lost. Try again", "declined": "Claude won't make a deck about this", "unfinished": "Claude didn't finish the deck. Try again, or ask for fewer cards",
         "refused": "Claude couldn't take this. Try again later"}


def ask_claude(text):
    """The last line claude.py says. What it cost is counted, whatever comes of it."""
    global DOING, TROUBLE
    with_, got = os.environ["ANTHROPIC_API_KEY"], {}
    spend(RESERVE)   # first, so that a crash can't spend more than it counts
    p = subprocess.Popen([sys.executable, HELPER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    late = threading.Timer(SECONDS, p.kill)
    late.start()
    try:
        with p:
            p.stdin.write(json.dumps({"job": "make", "text": text, "model": MODEL, "most": MOST, "searches": SEARCHES, "seconds": SECONDS}))
            p.stdin.close()
            for line in p.stdout:
                got = json.loads(line)
                DOING = got.get("doing", DOING)
    except (OSError, ValueError):
        got = {}
    finally:
        late.cancel()
    if "deck" not in got and "error" not in got:   # it was stopped
        got = {"error": "unfinished", "free": False}
    u = got.get("used")
    cost = u["in"] * IN + u["out"] * OUT + u["searches"] * SEARCH if u else 0 if got.get("free") else RESERVE
    spend(cost - RESERVE)
    print(f"claude: ${cost:.3f}", u or "", got.get("error", ""), got.get("code", ""), flush=True)
    if with_ == os.environ["ANTHROPIC_API_KEY"]:   # what went wrong with the old key says nothing about the new one
        TROUBLE = got.get("error", "") if got.get("error") in ("key", "credit") else ""
    return got, cost


def made(m):
    """Makes one deck, and says how it went."""
    got, cost = ask_claude(f"What they want to learn: {m['topic']}\nCards: {m['many']}\nToday is {datetime.now(timezone.utc):%-d %B %Y}.")
    if "error" in got:
        raise Sorry(502, WRONG.get(got["error"], WRONG["refused"]))
    seen, new, plain = set(), [], lambda text: html.escape(" ".join(str(text).split()), quote=False)
    for c in got["deck"]["cards"][:m["many"]]:
        card = written(plain(c["front"]), plain(c["back"]), ours)
        if card["front"] and card["back"] and card["front"].casefold() not in seen:
            seen.add(card["front"].casefold())
            new.append(card)
    if not new:
        raise Sorry(502, " ".join(got["deck"]["problem"].split())[:300] or WRONG["unfinished"])
    with together():
        name = wanted = " ".join(got["deck"]["name"].split())[:100] or m["topic"][:100]
        n = 1
        while rows("SELECT 1 FROM deck WHERE name = ? AND gone IS NULL", name):   # never into a deck that is there already
            n += 1
            name = f"{wanted} ({n})"
        deck = deck_named(name)
        pages = [[url, title] for url, title in got["sources"] if re.match(r"https?://", url)]
        change("deck", deck, sources=json.dumps(pages[:50]))
        for card in new:
            insert(deck, card)
        many = f"{len(new)} card{'s' * (len(new) != 1)}"
        change("making", m["id"], state="done", deck=deck, at=time.time(), said=f"{many} in {name}. It cost ${cost:.2f}")


def make():
    global DOING
    with LOCK:   # not again by itself, as the first time was charged
        DB.execute("UPDATE making SET state = 'failed', said = 'The server restarted while Claude was at it. Try again' WHERE state = 'working'")
    while True:
        m = next(iter(rows("SELECT * FROM making WHERE state = 'waiting' ORDER BY at LIMIT 1")), None)
        if not m:
            MAKE.wait(3600)
            MAKE.clear()
            continue
        DOING = "Thinking about it"
        with LOCK:
            begun = DB.execute("UPDATE making SET state = 'working', at = ? WHERE id = ? AND state = 'waiting'", (time.time(), m["id"])).rowcount
        if not begun:   # it was cancelled just now
            continue
        try:
            enough()
            made(m)
        except Sorry as e:
            change("making", m["id"], state="failed", said=e.why, at=time.time())
        except Exception as e:   # one deck must not stop the next
            print("making failed:", type(e).__name__, e, flush=True)
            change("making", m["id"], state="failed", said="The deck couldn't be saved. Try again", at=time.time())


use_key()


def tidy():
    """What was deleted long ago goes for good, and so do the pictures and sounds that no card has any more."""
    old = time.time() - BIN_DAYS * 86400
    with together():
        DB.execute("DELETE FROM deck WHERE gone < ?", (old,))
        DB.execute("DELETE FROM card WHERE gone < ?", (old,))
        DB.execute("DELETE FROM making WHERE state = 'done' AND at < ?", (time.time() - 7 * 86400,))
        stale = [i["id"] for i in rows("SELECT id FROM import WHERE state != 'waiting' AND touched < ?", time.time() - 7 * 86400)]
    for id in stale:
        try:
            forget(id)
        except Sorry:
            pass
    files = {n for n in os.listdir(MEDIA) if os.stat(f"{MEDIA}/{n}").st_mtime < time.time() - 86400}   # a newer one may be for a card that is being written
    with LOCK:
        for front, back in DB.execute("SELECT front, back FROM card WHERE front LIKE '%media/%' OR back LIKE '%media/%'"):
            files.difference_update(re.findall(FILE, front + back))
    for name in files:
        os.remove(f"{MEDIA}/{name}")


def work():
    with LOCK:
        DB.execute("UPDATE import SET state = 'waiting' WHERE state = 'working'")   # the server stopped half-way
    tidied = 0
    while True:
        i = next(iter(rows("SELECT * FROM import WHERE state = 'waiting' ORDER BY touched LIMIT 1")), None)
        if not i:
            try:
                if time.time() - tidied > 86400:
                    tidied = time.time()
                    tidy()
            except (OSError, sqlite3.Error) as e:
                print("tidying failed:", e, flush=True)
            WAKE.wait(3600)
            WAKE.clear()
            continue
        change("import", i["id"], state="working")
        try:
            state, said = "done", bring(i)
        except anki.Unreadable as e:
            state, said = "failed", str(e)
        except Sorry as e:
            state, said = "failed", e.why
        except Exception as e:   # a broken file can break in any way, and must not stop the next one
            print("import failed:", type(e).__name__, e, flush=True)
            state, said = "failed", "This file is damaged, or of a kind that can't be read yet"
        change("import", i["id"], state=state, said=said, touched=time.time())
        NOW.pop(i["id"], None)
        if os.path.exists(f"{PARTS}/{i['id']}"):
            os.remove(f"{PARTS}/{i['id']}")


# --- What the page shows --------------------------------------------------------------------------------------------------

def state(decks, imports, making, done, again):
    parts = []
    say = lambda name, state, text: parts.append({"name": name, "state": state, "text": text})
    left = {k: sum(d[k] for d in decks) for k in ("due", "learning", "new")}
    total, many = sum(left.values()), lambda n: f"{n:,} card{'s' * (n != 1)}"
    did = f"{done:,} answer{'s' * (done != 1)} today. " if done else ""
    if total:
        say("Today", "ok", f"{many(total)} left: " + ", ".join(f"{n:,} {w}" for n, w in ((left["due"], "to review"), (left["learning"], "still learning"), (left["new"], "new")) if n) + (f". {done:,} answered so far" if done else ""))
    else:
        say("Today", "ok", did + (f"All done. The next card is due in {span(max(again - time.time(), 60))}" if again else "Nothing to learn yet" if not any(d["total"] for d in decks) else "All done"))
    failed, going = [i for i in imports if i["state"] == "failed"], [i for i in imports if i["state"] in ("coming", "waiting", "working")]
    if failed:
        say("Imports", "bad", f"{failed[0]['name']}: {failed[0]['said']}")
    elif going:
        i = going[0]
        stopped = i["state"] == "coming" and not i["going"]
        say("Imports", "bad" if stopped else "busy", f"{i['name']}, " + ("stopped. Choose the same file again to carry on" if stopped else f"{math.floor(100 * i['done'])}% {'uploaded' if i['state'] == 'coming' else 'read'}"))
    else:
        say("Imports", "ok", "Nothing on its way")
    broken, going = [m for m in making if m["state"] == "failed"], [m for m in making if m["state"] in ("waiting", "working")]
    money = f"${spent():.2f} of ${MONTHLY:.2f} used this month"
    if broken:
        say("Claude", "bad", f"{broken[0]['topic']}: {broken[0]['said']}")
    elif going:
        say("Claude", "busy", f"Making a deck about {going[0]['topic']}. {going[0]['doing'] or 'Starting'}")
    elif TROUBLE and has_key():
        say("Claude", "bad", WRONG[TROUBLE])
    else:
        say("Claude", "ok", f"Ready to make decks. {money}" if has_key() else "Makes decks for you once it has a key, in HomeOS Settings")
    space = max(free() - SPARE, 0)
    say("Space", "bad" if space < 2**29 else "ok", f"{space / 1e9:.1f} GB free for cards, pictures and sounds" + (". Nearly full" if space < 2**29 else ""))
    if PUBLIC:
        try:
            old = time.time() - os.stat(STATUS + "/last-backup").st_mtime
            say("Backup", "bad" if old > 172800 else "ok", "Everything was backed up " + ("in the last day" if old < 90000 else f"{math.floor(old / 86400)} days ago"))
        except OSError:
            say("Backup", "ok", "The first backup is made tonight")
    return parts


def overview(b):
    start, end = day(b)
    decks = [*counts(start, end).values()]
    imports = [{"id": i["id"], "name": i["name"], "state": i["state"], "said": i["said"], "size": i["size"], "got": i["got"], "going": i["id"] in BUSY or time.time() - i["touched"] < 90,
                "done": i["got"] / i["size"] if i["state"] == "coming" else NOW.get(i["id"], 0)} for i in rows("SELECT * FROM import ORDER BY touched")]
    making = [{**m, "doing": DOING if m["state"] == "working" else ""} for m in rows("SELECT * FROM making ORDER BY state = 'waiting', at")]
    done = rows("SELECT count(*) n FROM log WHERE at >= ?", start)[0]["n"]
    again = rows(f"SELECT min(due) due FROM card WHERE {HERE} AND state != 0 AND due >= ?", end)[0]["due"]
    return {"decks": decks, "gone": rows("SELECT id, name, gone, (SELECT count(*) FROM card WHERE deck = deck.id AND card.gone IS NULL) total FROM deck WHERE gone IS NOT NULL ORDER BY gone DESC"),
            "imports": imports, "making": making, "claude": key(), "parts": state(decks, imports, making, done, again), "days": BIN_DAYS}


# --- The web side ---------------------------------------------------------------------------------------------------------

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), encoding="utf-8") as page:
    PAGE = page.read()
OURS = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in re.findall(r"<script>(.*?)</script>", PAGE, re.S))
if BASE:
    PAGE, OURS = PAGE.replace("<!-- tabs -->", '<script src="/tabs.js"></script>'), f"{OURS} {PUBLIC or 'localhost:*'}/tabs.js"
CLOSED = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
RULES = CLOSED + f"script-src {OURS}; style-src 'unsafe-inline'; img-src 'self'; media-src 'self'; connect-src 'self'"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def parse_request(self):
        """On a site shared with other apps, our own path comes first in every address."""
        if not super().parse_request():
            return False
        if BASE and self.path.split("?")[0] == BASE:
            self.head(308, "text/plain", 0, Location=BASE + "/")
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

    def file(self, name):
        """A picture or sound. Safari plays a sound only if it can ask for a part of it."""
        try:
            with open(f"{MEDIA}/{name}", "rb") as f:
                size = os.fstat(f.fileno()).st_size
                start, end, r = 0, size - 1, re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
                more = {"keep": "private, max-age=31536000, immutable", "Accept_Ranges": "bytes"}
                kind = anki.KINDS.get(name.rsplit(".", 1)[1], "application/octet-stream")
                if r:
                    start, end = int(r[1]), min(int(r[2] or end), end)
                    if start > end:
                        return self.head(416, kind, 0, Content_Range=f"bytes */{size}")
                    more["Content_Range"] = f"bytes {start}-{end}/{size}"
                self.head(206 if r else 200, kind, end - start + 1, **more)
                f.seek(start)
                left = end - start + 1
                while left and (block := f.read(min(left, 2**18))):
                    self.wfile.write(block)
                    left -= len(block)
        except FileNotFoundError:
            raise Sorry(404, "That file isn't here") from None

    def small(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= 2**20:
            raise Sorry(413, "Too big")
        b = json.loads(self.rfile.read(size) or b"{}")
        if not isinstance(b, dict):
            raise ValueError
        return b

    def upload(self, name):
        size, end = int(self.headers.get("Content-Length") or 0), name.rsplit(".", 1)[-1].lower()
        if end not in anki.KINDS:
            raise Sorry(415, "Only pictures and sounds can go on a card")
        if not 0 < size <= PICTURE:
            raise Sorry(413, "A picture or sound can be 20 MB at most")
        room(size)
        left = size

        class Body:
            def read(_, n):
                nonlocal left
                block = self.rfile.read(min(n, left))
                left -= len(block)
                if not block and left:
                    raise ConnectionResetError
                return block
        return {"at": keep_file(Body(), end), "kind": anki.KINDS[end].split("/")[0]}

    def act(self, path, q):
        if path == "/api/media":
            return self.upload(q["name"][0])
        m = re.fullmatch(r"/api/piece/([0-9a-f]{16})", path)
        if m:
            return receive(m[1], int(q["from"][0]), int(self.headers.get("Content-Length") or 0), self.rfile.read)
        b = self.small()
        if path == "/api/begin":
            return begin(b["name"], b["size"], b["modified"])
        if path == "/api/undo":
            return undo(b)
        if path == "/api/card":
            return save(b)
        if path == "/api/make":
            return wish(b)
        if path == "/api/key":
            return set_key(side(b, "key").strip())
        m = re.fullmatch(r"/api/make/(\d{1,15})/(again|forget)", path)
        if m:
            (again if m[2] == "again" else dismiss)(int(m[1]))
            return {"ok": True}
        if path == "/api/deck":
            return {"id": deck_named(b["name"])}
        m = re.fullmatch(r"/api/forget/([0-9a-f]{16})", path)
        if m:
            forget(m[1])
            return {"ok": True}
        m = re.fullmatch(r"/api/(answer|card|deck)/(\d{1,15})(?:/(delete|restore|wipe|pause|go))?", path)
        if not m or m[1] == "answer" and m[3]:
            raise Sorry(404, "Not found")
        what, id, how = m[1], int(m[2]), m[3]
        if what == "answer":
            return answer(id, b)
        thing = one(what, id, what)
        if how is None and what == "card":
            return save(b, id)
        if how is None:
            name, most = " ".join(str(b["name"]).split())[:200], b["most"]
            if not name:
                raise Sorry(400, "A deck needs a name")
            if type(most) is not int or not 0 <= most <= 9999:
                raise Sorry(400, "New cards a day goes from 0 to 9999")
            self.unique(name, id)
            change("deck", id, name=name, most=most)
        elif how in ("pause", "go") and what == "card":
            change("card", id, off=how == "pause")
        elif how == "delete":
            change(what, id, gone=time.time())
        elif how == "restore":
            if what == "deck":
                self.unique(thing["name"], id)
            change(what, id, gone=None)
        elif how == "wipe" and thing["gone"]:
            with LOCK:
                DB.execute(f"DELETE FROM {what} WHERE id = ?", (id,))
        else:
            raise Sorry(409, "That can't be done")
        return {"ok": True}

    @staticmethod
    def unique(name, id):
        if rows("SELECT 1 FROM deck WHERE name = ? AND gone IS NULL AND id != ?", name, id):
            raise Sorry(409, "There is already a deck with that name")

    def handled(self, work):
        """Runs one request. Anything refused closes the connection, as part of the request may still be unread."""
        more = {}
        try:
            return work()
        except Sorry as e:
            code, why, more = e.code, e.why, e.more
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
            return
        except (OSError, sqlite3.OperationalError) as e:
            print("storage:", e, flush=True)
            code, why = 503, "The server couldn't save or read that. Try again in a moment"
        except (ValueError, KeyError, TypeError, IndexError):
            code, why = 400, "Bad request"
        self.close_connection = True
        try:
            self.reply(code, {"error": why, **more}, Connection="close")
        except OSError:
            pass

    def allowed(self):
        ok = self.headers.get("Host", "").rsplit(":", 1)[0] in HOSTS and (self.command == "GET" or self.headers.get("X-HomeOS") == "1")
        if not ok:
            self.close_connection = True
            self.reply(403, {"error": "Not available at this address"})
        return ok

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/health":   # says only yes, so the health check may use any host name
            return self.reply(200, {"ok": True})
        if not self.allowed():
            return
        q = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        media, card = re.fullmatch(rf"/media/({FILE})", url.path), re.fullmatch(r"/api/card/(\d{1,15})", url.path)
        if url.path == "/":
            self.reply(200, PAGE.encode(), "text/html; charset=utf-8", rules=RULES)
        elif url.path == "/api/decks":
            self.handled(lambda: self.reply(200, overview(q)))
        elif url.path == "/api/next":
            self.handled(lambda: self.reply(200, turn(int(q["deck"]), q)))
        elif url.path == "/api/cards":
            self.handled(lambda: self.reply(200, cards(int(q["deck"]), q.get("q", ""), max(int(q.get("skip", 0)), 0))))
        elif url.path == "/api/key":
            self.reply(200, key())
        elif url.path == "/api/find":
            self.handled(lambda: self.reply(200, find(q.get("q", ""))))
        elif card:
            self.handled(lambda: self.reply(200, shown(one("card", int(card[1]), "card"))))
        elif media:
            self.handled(lambda: self.file(media[1]))
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if self.allowed():
            url = urlparse(self.path)
            self.handled(lambda: self.reply(200, self.act(url.path, parse_qs(url.query))))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=work, daemon=True).start()
    threading.Thread(target=make, daemon=True).start()
    print("HomeOS Flash Cards:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
    ThreadingHTTPServer(("", int(os.environ.get("LISTEN", 3700))), Handler).serve_forever()
