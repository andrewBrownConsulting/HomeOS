"""The one place in HomeOS that has the Claude key. The other apps ask Claude through here, each with a pass of its own and its own money for the month, and never see the key.

Two doors: the site's, where the key is saved and the spending shown, and the apps', which answers like the Claude API itself."""
import hmac
import http.client
import json
import os
import re
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

DATA = os.environ.get("DATA", "/data")
BASE, PUBLIC = os.environ.get("BASE_PATH", ""), os.environ.get("PUBLIC_HOST")   # PUBLIC is set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
SITE = os.environ.get("SITE_NAME", "homeos-claude" if PUBLIC else "")   # our name on the tunnel's network, which no app is on
KEY_FILE = DATA + "/claude.key"
UPSTREAM = urlsplit(os.environ.get("UPSTREAM", "https://api.anthropic.com"))
PASSES = json.loads(os.environ.get("CLAUDE_APPS") or "{}")   # each app's pass, made by server/homeos
LIMITS = {n: float(v) for n, v in (x.split("=") for x in os.environ.get("CLAUDE_LIMITS", "").split())}   # dollars an app may spend in a calendar month
USUAL = 5   # for an app that isn't in there
# Dollars for one token in and one out, and what one read from the cache costs of the first. Only these models can be used. Haiku is five times as much beyond 100,000 tokens in
PRICES = {"claude-opus-5-6": (4e-6, 20e-6, .05), "claude-sonnet-5-6": (2e-6, 10e-6, .05), "claude-haiku-5-5": (.1e-6, .5e-6, .1)}
SEARCH, LOOKING = .01, .24   # dollars for a web search, and the most that one is taken to cost with all it brings back to read
FIELDS = {"model", "max_tokens", "messages", "system", "tools", "tool_choice", "output_config", "cache_control", "stream", "thinking", "stop_sequences", "metadata"}   # others may cost more than is counted here
BIGGEST, PATIENCE = 4 * 2**20, 900   # bytes of a question, and seconds without a word from Claude

os.makedirs(DATA, exist_ok=True)
DB = sqlite3.connect(DATA + "/claude.db", check_same_thread=False, isolation_level=None)
DB.row_factory = sqlite3.Row
LOCK = threading.RLock()
DB.executescript("""
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS call (id INTEGER PRIMARY KEY, at REAL NOT NULL, month TEXT NOT NULL, app TEXT NOT NULL, model TEXT NOT NULL,
    read INTEGER, written INTEGER, searches INTEGER, cost REAL NOT NULL, state TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_month ON call (month, app);
UPDATE call SET state = 'away' WHERE state = 'working';
""")   # a call that was cut off by a restart stays counted at the most it could cost


class Refused(Exception):
    """A status code, and why."""


def rows(sql, *args):
    with LOCK:
        return [dict(r) for r in DB.execute(sql, args)]


# ---- The key

def the_key():
    try:
        with open(KEY_FILE) as f:
            return f.read()
    except FileNotFoundError:
        return ""


def since():
    """When the key was saved. What went wrong before that says nothing about it."""
    try:
        return os.stat(KEY_FILE).st_mtime
    except FileNotFoundError:
        return 0


def connect(seconds):
    kind = http.client.HTTPSConnection if UPSTREAM.scheme == "https" else http.client.HTTPConnection
    return kind(UPSTREAM.hostname, UPSTREAM.port, timeout=seconds)


def set_key(new):
    """Keeps a key once Claude has accepted it. Asking which models there are costs nothing. An empty one takes the saved one away."""
    if new and not re.fullmatch(r"sk-ant-[A-Za-z0-9_-]{20,300}", new):
        raise Refused(422, "That isn't a whole Claude key. It starts with sk-ant- and has no spaces.")
    if new:
        try:
            c = connect(20)
            try:
                c.request("GET", "/v1/models?limit=1", headers={"x-api-key": new, "anthropic-version": "2023-06-01"})
                code = c.getresponse().status
            finally:
                c.close()
        except (OSError, http.client.HTTPException):
            code = 0
        if code in (401, 403):
            raise Refused(422, "Claude refused that key. Check that you copied all of it, and that it wasn't deleted.")
        if code != 200:
            raise Refused(503, "Claude can't check the key right now, so it wasn't saved. Try again in a minute.")
    with LOCK:
        if new:
            with open(os.open(KEY_FILE + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(new)
            os.replace(KEY_FILE + ".part", KEY_FILE)
        elif os.path.exists(KEY_FILE):
            os.remove(KEY_FILE)


# ---- The money

def month():
    return f"{datetime.now(timezone.utc):%Y-%m}"


def limit(app):
    return LIMITS.get(app, USUAL)


def spent(app):
    return rows("SELECT coalesce(sum(cost), 0) AS n FROM call WHERE month = ? AND app = ?", month(), app)[0]["n"]


def about(app):
    """How it goes for one app. This is also what the app itself gets to know."""
    last = rows("SELECT at, month, state FROM call WHERE app = ? AND state NOT IN ('working', 'before') ORDER BY id DESC LIMIT 1", app)
    trouble = last[0]["state"] if last and last[0]["state"] != "ok" and last[0]["at"] > since() else ""
    if trouble == "money" and last[0]["month"] != month():
        trouble = ""
    return {"set": bool(since()), "since": since(), "spent": round(spent(app), 4), "monthly": limit(app), "trouble": trouble if since() else "", "at": last[0]["at"] if last else None,
            "working": bool(rows("SELECT 1 FROM call WHERE app = ? AND state = 'working'", app))}


def price(model, u):
    """In dollars, from what Claude says it used."""
    in_, out, cached = PRICES[model]
    n = lambda k: u.get(k) or 0
    read = n("input_tokens") + n("cache_creation_input_tokens") + n("cache_read_input_tokens")
    times = 5 if "haiku" in model and read > 100_000 else 1
    return ((n("input_tokens") + n("cache_creation_input_tokens") * 1.25 + n("cache_read_input_tokens") * cached) * in_ + n("output_tokens") * out) * times + searched(u) * SEARCH


def searched(u):
    return (u.get("server_tool_use") or {}).get("web_search_requests") or 0


def most(q, size):
    """More than this question can cost: no text has a token for every 2 bytes."""
    if set(q) - FIELDS:
        raise Refused(400, "not allowed here: " + ", ".join(sorted(set(q) - FIELDS)))
    if q.get("model") not in PRICES:
        raise Refused(400, "no price known for this model")
    if type(q.get("max_tokens")) is not int or not 0 < q["max_tokens"] <= 64000:
        raise Refused(400, "max_tokens goes from 1 to 64000")
    in_, out, _ = PRICES[q["model"]]
    looks = 0
    for t in q.get("tools") or []:
        if t.get("type", "custom") != "custom":   # one that Claude's side runs
            if not str(t["type"]).startswith("web_search_") or type(t.get("max_uses")) is not int or not 0 < t["max_uses"] <= 10:
                raise Refused(400, "the only tool of Claude's own here is web search, up to 10 times")
            looks += t["max_uses"]
    times = 5 if "haiku" in q["model"] and size / 2 > 100_000 else 1
    return (size / 2 * 1.25 * in_ + q["max_tokens"] * out) * times + looks * LOOKING


def begin(app, model, cost, leave):
    """Puts the most it can cost aside, so that not even a crash or two questions at once can spend more than is counted."""
    with LOCK:
        if spent(app) + cost > limit(app) - min(leave, limit(app) / 2):
            if not leave:   # what is left for something else isn't trouble
                DB.execute("INSERT INTO call (at, month, app, model, cost, state) VALUES (?, ?, ?, ?, 0, 'money')", (time.time(), month(), app, model))
            return None
        return DB.execute("INSERT INTO call (at, month, app, model, cost, state) VALUES (?, ?, ?, ?, ?, 'working')", (time.time(), month(), app, model, cost)).lastrowid


def end(id, state, cost=None, u=None):
    u = u or {}
    read = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    with LOCK:
        DB.execute("UPDATE call SET state = ?, cost = coalesce(?, cost), read = ?, written = ?, searches = ? WHERE id = ?", (state, cost, read, u.get("output_tokens") or 0, searched(u), id))
        DB.execute("DELETE FROM call WHERE at < ?", (time.time() - 400 * 86400,))
    r = rows("SELECT * FROM call WHERE id = ?", id)[0]
    print(f"{r['app']}: {r['model']} ${r['cost']:.3f} {state}", flush=True)


class Used:
    """Reads along in an answer to find what it used."""
    def __init__(self, stream):
        self.stream, self.left, self.u, self.done, self.wrong = stream, b"", {}, False, False

    def feed(self, block):
        self.left += block
        if self.stream:
            *lines, self.left = self.left.split(b"\n")
            for line in lines:
                if line.startswith(b"data:"):
                    self.event(line[5:])

    def event(self, data):
        try:
            e = json.loads(data)
            if e["type"] == "message_start":
                self.u.update(e["message"]["usage"])
            elif e["type"] == "message_delta":   # these are totals, and leave out what didn't change
                self.u.update({k: v for k, v in e["usage"].items() if v is not None})
            self.done |= e["type"] == "message_stop"
            self.wrong |= e["type"] == "error"
        except (ValueError, KeyError, TypeError, AttributeError):
            pass

    def all(self):
        """What it used, or None when that isn't sure."""
        if not self.stream:
            try:
                return json.loads(self.left)["usage"]
            except (ValueError, KeyError, TypeError):
                return None
        return self.u if self.done and not self.wrong else None


def trouble(code, body):
    if code in (401, 403):
        return "key"
    if code == 402 or b"credit balance" in body:
        return "credit"
    return "refused" if code < 429 else "busy"


# ---- The two doors

class Door(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def reply(self, code, body, kind="application/json", **headers):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(data), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def handled(self, work, say):
        try:
            return work()
        except Refused as e:
            code, why = e.args
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
            return
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            code, why = 400, "Bad request"
        except (OSError, sqlite3.Error) as e:
            print("failed:", repr(e), flush=True)
            code, why = 503, "The storage isn't working right now"
        self.close_connection = True
        self.reply(code, say(why))

    def body(self, biggest):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= biggest:
            raise Refused(413, "Too big")
        return self.rfile.read(size)

    def log_message(self, *args):
        pass


class Site(Door):
    """For the front page's Settings, through the tunnel and its login."""
    def parse_request(self):
        if not super().parse_request():
            return False
        if BASE and (self.path + "/").startswith(BASE + "/"):   # on a site shared with other apps, our own path comes first
            self.path = self.path[len(BASE):] or "/"
        return True

    def ours(self):
        """The apps can reach this container too, but only at its address on their own networks. Those must not open this door."""
        if SITE and self.connection.getsockname()[0] not in {a[4][0] for a in socket.getaddrinfo(SITE, None, socket.AF_INET)}:
            return False
        return self.headers.get("Host", "").rsplit(":", 1)[0] in HOSTS and (self.command == "GET" or self.headers.get("X-HomeOS") == "1")

    def go(self, work):
        def checked():
            if not self.ours():
                raise Refused(403, "Not available at this address")
            work()
        self.handled(checked, lambda why: {"error": why})

    def do_GET(self):
        self.go(self.get)

    def do_POST(self):
        self.go(self.post)

    def get(self):
        if self.path == "/api/health":
            rows("SELECT 1")
            return self.reply(200, {"ok": True})
        if self.path == "/api/key":
            return self.reply(200, state())
        if self.path == "/" and BASE:
            return self.reply(302, b"", **{"Location": "/#settings"})
        raise Refused(404, "Not found")

    def post(self):
        if self.path != "/api/key":
            raise Refused(404, "Not found")
        set_key(json.loads(self.body(2**12))["key"].strip())
        self.reply(200, state())


def state():
    """All that ever leaves here about the key is whether there is one. Never the key, nor a part of it."""
    return {"set": bool(since()), "apps": [{"name": n, **{k: v for k, v in about(n).items() if k not in ("set", "since")}} for n in PASSES]}


class Apps(Door):
    """For the apps. Each shows its pass where the real key would be, so the usual library works. Our own refusals are of the type "homeos", and cost nothing."""
    def app(self):
        given = (self.headers.get("x-api-key") or self.headers.get("Authorization", "").removeprefix("Bearer ")).encode()   # Anthropic's library has used both
        found = [n for n, p in PASSES.items() if hmac.compare_digest(p.encode(), given)]
        if not found:
            raise Refused(403, "no such pass")
        return found[0]

    def do_GET(self):
        def work():
            if self.path != "/about":
                raise Refused(404, "Not found")
            self.reply(200, about(self.app()))
        self.handled(work, self.no)

    def do_POST(self):
        self.handled(self.ask, self.no)

    @staticmethod
    def no(why):
        return {"type": "error", "error": {"type": "homeos", "message": why}}

    def ask(self):
        app = self.app()
        if urlsplit(self.path).path != "/v1/messages":
            raise Refused(404, "Not found")
        raw = self.body(BIGGEST)
        q = json.loads(raw)
        cost, key, leave = most(q, len(raw)), the_key(), max(0, float(self.headers.get("X-Leave") or 0))
        if not key:
            raise Refused(403, "nokey")
        id = begin(app, q["model"], cost, leave)
        if id is None:
            raise Refused(402, "money")
        try:
            self.pass_on(id, q, raw, key)
        except BaseException:   # whatever it was, it stays counted at the most it could cost
            if rows("SELECT state FROM call WHERE id = ?", id)[0]["state"] == "working":
                end(id, "away")
            raise

    def pass_on(self, id, q, raw, key):
        c = connect(PATIENCE)
        try:
            try:
                c.connect()
            except OSError:
                end(id, "away", 0)
                raise Refused(502, "away") from None
            head = {k: self.headers[k] for k in ("anthropic-version", "anthropic-beta") if self.headers[k]}
            try:
                c.request("POST", self.path, raw, {**head, "Content-Type": "application/json", "x-api-key": key})
                r = c.getresponse()
            except (OSError, http.client.HTTPException):   # it may have begun, so it may be charged
                end(id, "away")
                self.close_connection = True   # hanging up tells the app the same
                return
            if r.status != 200:   # refused before any work
                body = r.read(2**20)
                end(id, trouble(r.status, body), 0)
                return self.reply(r.status, body, r.headers.get("Content-Type", "application/json"))
            self.stream(id, q, r)
        finally:
            c.close()

    def stream(self, id, q, r):
        """Every piece as it comes. When the app has gone, the rest is still read, to know what it cost."""
        used, there, whole = Used("event-stream" in r.headers.get("Content-Type", "")), True, True

        def send(data):
            nonlocal there
            if there:
                try:
                    self.wfile.write(data)
                except OSError:
                    there = False

        self.send_response(200)
        for k, v in (("Content-Type", r.headers.get("Content-Type", "application/json")), ("Transfer-Encoding", "chunked"), ("Connection", "close")):
            self.send_header(k, v)
        try:
            self.end_headers()
        except OSError:
            there = False
        self.close_connection = True
        try:
            while block := r.read1(2**16):
                used.feed(block)
                send(b"%x\r\n%b\r\n" % (len(block), block))
            whole = r.length in (None, 0)
        except (OSError, http.client.HTTPException):
            whole = False
        u = used.all() if whole else None
        end(id, "ok" if u else "away", price(q["model"], u) if u else None, u or used.u)   # before the last piece, so that the app finds it counted
        if whole:   # without the last piece the app knows that it was cut off
            send(b"0\r\n\r\n")


class Server(ThreadingHTTPServer):
    request_queue_size = 64

    def handle_error(self, request, address):
        if not isinstance(sys.exception(), ConnectionError):   # someone hanging up is no news
            super().handle_error(request, address)


if __name__ == "__main__":
    os.umask(0o077)
    site, apps = (Server(("0.0.0.0", int(os.environ.get(name, port))), door) for name, port, door in (("PORT", 4000, Site), ("APPS_PORT", 4100, Apps)))
    threading.Thread(target=apps.serve_forever, daemon=True).start()
    print("HomeOS Claude: for", ", ".join(f"{n} ${limit(n):g}" for n in PASSES) or "no app yet", flush=True)
    site.serve_forever()
