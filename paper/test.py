"""Runs the real server against stand-in papers and a stand-in Claude on this computer. python3 test.py, and with BASE_PATH=/paper, as on a shared site.
The tests with Claude need its library: pip install anthropic==2.25.0"""
import contextlib
import gzip
import http.client
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 38410)), os.environ.get("BASE_PATH", "")
OWN = tempfile.TemporaryDirectory()
os.environ["DATA"], os.environ["TEST_PAPERS"], os.environ["PACE"] = OWN.name, f"127.0.0.1:{PORT + 1}", "0"
import server   # noqa: E402  for its parts, which need no running server
sys.path.insert(0, str(HERE.parent / "claude"))
from for_tests import Service   # noqa: E402

JPEG, SAY, ASKED = b"\xff\xd8\xff" + b"x" * 1000, {}, []   # SAY: what the stand-in says instead, by the start of an address. ASKED: everything it was asked, with its headers
ART = '<html><script type="application/ld+json">{"isAccessibleForFree":true}</script><article data-is-premium="false"><p class="x">Log in</p><div id="main"><p>%s</p><aside><p>Advert words</p></aside><div><p>Boxed</p></div><p>The <a href="/x">second</a> part &amp; end.</p></div><p>After</p></article>'
WHERE = "Leeds Otley Cardiff Derry Perth Truro Oban Whitby Exeter Dover Ludlow Fishguard".split()
FACTS = "bridge", "volcano", "tariff", "orchestra", "vaccine", "glacier", "parliament", "satellite", "harvest", "railway", "museum", "earthquake"


def item(host, path, title, text, hours=2, more="", date=None):
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")
    return f"<item><title>{esc(title)}</title><link>https://{host}{path}?at_medium=RSS</link><description>{esc(text)}</description><pubDate>{date if date is not None else format_datetime(datetime.now(timezone.utc) - timedelta(hours=hours))}</pubDate>{more}</item>"


def feed(*items):
    return ('<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>x</title>' + "".join(items) + "</channel></rss>").encode()


def papers():
    """Twelve events. The Independent and the BBC both tell the first four."""
    pic = lambda url, credit="": f'<media:content url="{url}" width="240"><media:credit>{credit}</media:credit><media:text>A {credit} picture</media:text></media:content>'
    SAY["/feeds.bbci.co.uk/news/rss.xml"] = 200, {}, feed(*[item("www.bbc.co.uk", f"/news/articles/b{n}", f"{WHERE[n]} gets its {w}", f"The {w} in {WHERE[n]} opened after nine years of work, officials say.", 2 + n / 10, pic(f"https://ichef.bbci.co.uk/ace/standard/240/{n}.jpg")) for n, w in enumerate(FACTS[:8])])
    SAY["/www.independent.co.uk/rss"] = 200, {}, gzip.compress(feed(*[item("www.independent.co.uk", f"/news/uk/i{n}.html", f"A {w} for {WHERE[n]}", f"<p>What the {w} looks like.</p>", 3, pic(f"https://static.independent.co.uk/{n}.jpg?width=1200&amp;auto=webp", "Reuters")) for n, w in enumerate(FACTS[:4])]))
    SAY["/www.theguardian.com/uk/rss"] = 200, {"ETag": '"one"'}, feed(*[item("www.theguardian.com", f"/business/g{n}", f"{WHERE[n + 8]} pays more for {w} insurance", f"{WHERE[n + 8]} " * 60 + f"about the {w}", 4) for n, w in enumerate(FACTS[8:])])


class Papers(BaseHTTPRequestHandler):
    def do_GET(self):
        ASKED.append((self.path, self.headers))
        if self.path.endswith("/drip"):   # one letter of the headers at a time, for ever
            with contextlib.suppress(OSError):
                self.wfile.write(b"HTTP/1.1 200 OK\r\nX: ")
                while True:
                    self.wfile.write(b"x"), time.sleep(.05)
            return
        said = next((SAY[k] for k in sorted(SAY, key=len, reverse=True) if self.path.startswith(k)), None)
        if not said and self.path.endswith(("rss", ".xml")):
            said = 200, {}, feed()
        if not said and self.path.split("/")[1] in server.PICTURES:
            said = 200, {}, JPEG
        if not said and self.path.startswith("/www.independent.co.uk/news/"):
            said = 200, {}, (ART % ("Whole article words. " * 40)).encode()
        code, headers, body = said or (404, {}, b"")
        if code == 200 and headers.get("ETag") and self.headers.get("If-None-Match") == headers["ETag"]:
            code, body = 304, b""
        self.send_response(code)
        for k, v in {**headers, "Content-Length": len(body)}.items():
            self.send_header(k, str(v))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class Claude(BaseHTTPRequestHandler):
    """Plays the Claude API, as a stream, for the real library in claude.py."""
    protocol_version, asked, say, models = "HTTP/1.1", [], None, None

    def do_GET(self):   # which models there are, asked to check a key
        Claude.asked.append((self.path, dict(self.headers), None))
        code, body = Claude.models
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Claude.asked.append((self.path, dict(self.headers), q))
        code, body = Claude.say(q)
        if not code:
            self.close_connection = True   # hangs up without an answer
            return
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/event-stream" if isinstance(body, bytes) else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def said(answer, stop="end_turn", used=(10000, 2000), text=None):
    text = json.dumps(answer) if text is None else text
    events = [{"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": "x", "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": used[0], "output_tokens": 1}}},
              {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}}, {"type": "content_block_stop", "index": 0},
              {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
              *({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text[n:n + 500]}} for n in range(0, len(text), 500)), {"type": "content_block_stop", "index": 1},
              {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": used[1]}}, {"type": "message_stop"}]
    return 200, "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def refusal(code, kind, message="no"):
    return code, {"type": "error", "error": {"type": kind, "message": message}}


asked_of = lambda q: q["messages"][0]["content"]
numbered = lambda text, start: {int(m[1]): m[2] for m in re.finditer(start, text, re.M)}


def good(q, change=lambda a: a):
    """A sensible answer to either question, from what is really in it."""
    if "haiku" in q["model"]:
        shown = numbered(asked_of(q), r"^(\d+)\. (.*)$")
        return said({"groups": [{"items": [n for n, line in shown.items() if w in line], "section": "UK", "weight": 9 - i // 2} for i, w in enumerate(FACTS)]}, used=(20000, 1000))
    shown = numbered(asked_of(q), r"^\[(\d+)\] (.*)$")
    stories = [{"section": "Leeds" if i % 2 else "Money", "headline": f"Your {w} is here", "text": f"You can use the <b>{w}</b> from now on.", "opinion": False, "sources": [n for n, line in shown.items() if w in line]} for i, w in enumerate(FACTS[:10])]
    return said(change({"stories": stories, "briefs": [{"text": f"More about the {w}.", "sources": [n for n, line in shown.items() if w in line]} for w in FACTS[10:]]}))


def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=30)
    c.request(method, BASE + path, json.dumps(body) if body is not None else None, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data, r.headers


post = lambda path, **body: call("POST", path, body)[:2]
state = lambda: call("GET", "/api/state")[1]
TOMORROW = datetime.now(server.LONDON).date() + timedelta(days=1)
event = lambda title, a, b, place="", on=TOMORROW, to=None: {"title": title, "place": place, "allday": len(a) > 5, "start": a if len(a) > 5 else f"{on}T{a}", "end": b if len(b) > 5 else f"{to or on}T{b}"}
ahead = lambda *events, day=TOMORROW: post("/api/ahead", day=str(day), events=list(events))


def until(true, seconds=20):
    end = time.time() + seconds
    while not true():
        if time.time() > end:
            raise AssertionError("waited too long")
        time.sleep(0.05)


class Running(unittest.TestCase):
    MONEY = 0   # dollars a month, on a server that has a key

    def setUp(self):
        SAY.clear(), ASKED.clear(), papers()
        Claude.asked, Claude.say = [], good
        self.dir = tempfile.TemporaryDirectory()
        self.claude = Service(PORT + 4, f"http://127.0.0.1:{PORT + 2}", "paper", self.MONEY) if self.MONEY else None
        self.start()

    def start(self, **env):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env={**os.environ, "DATA": self.dir.name, "PORT": str(PORT), "PACE": "0.01", "WAITS": "0.1 0.1", "ANTHROPIC_API_KEY": "", "ANTHROPIC_BASE_URL": "", **(self.claude.env if self.claude else {}), **env})
        def up():
            try:
                return call("GET", "/api/health", headers={"Host": env.get("PUBLIC_HOST", "localhost")})[0] == 200
            except OSError:
                return False
        until(up)

    def stop(self):
        self.p.terminate(), self.p.wait()

    def tearDown(self):
        self.stop(), self.dir.cleanup()
        if self.claude:
            self.claude.close()

    def db(self, sql, *args):
        with contextlib.closing(sqlite3.connect(self.dir.name + "/paper.db", timeout=10, isolation_level=None)) as c:
            return [r[0] for r in c.execute(sql, args)]

    def paper(self):
        """Today's, once it is finished."""
        until(lambda: (s := state())["editions"] and not s["making"])
        return call("GET", "/api/edition/" + state()["editions"][0]["day"])[1]


class Plain(Running):
    def test_page_and_refusals(self):
        code, page, h = call("GET", "/", headers={})
        self.assertEqual((code, h["Referrer-Policy"], b"<!-- tabs -->" in page, b'<script src="/tabs.js"></script>' in page), (200, "no-referrer", False, bool(BASE)))
        rules = dict(r.strip().split(" ", 1) for r in h["Content-Security-Policy"].split(";"))
        self.assertEqual((rules["default-src"], rules["img-src"], rules["connect-src"], "/tabs.js" in rules["script-src"]), ("'none'", "'self'", "'self'", bool(BASE)))
        for path in (b'src="/', b'href="/', b'fetch("/'):
            self.assertNotIn(path, page.replace(b'src="/tabs.js"', b""))
        self.assertEqual([call("GET", "/", headers={"Host": "evil.example"})[0], call("POST", "/api/write", {}, {})[0]], [403, 403])
        self.assertEqual([post("/api/me", bio=1, interests=[], version=0)[0], post("/api/me")[0], post("/api/switch", id="nope", on=True)[0], post("/api/time", time="25:00")[0], post("/api/nothing")[0], post("/api/me", bio="x" * 70000)[0], post("/api/me", bio="x" * 5000, interests=[], version=0)[0]], [400, 400, 400, 400, 404, 413, 422])
        self.assertEqual([call("GET", p)[0] for p in ("/api/edition/1999-01-01", "/picture/" + "0" * 24, "/picture/../paper.db", "/server.py")], [404] * 4)
        if BASE:
            c = http.client.HTTPConnection("localhost", PORT)
            c.request("GET", BASE)
            r = c.getresponse()
            self.assertEqual((r.status, r.headers["Location"]), (308, BASE + "/"))
        self.stop(), self.start(PUBLIC_HOST="paper.example")
        self.assertEqual([call("GET", "/", headers={"Host": h})[0] for h in ("paper.example", "localhost", "other.example")], [200, 403, 403])

    def test_plain_paper(self):
        e = self.paper()
        self.assertEqual((e["kind"], e["why"], len(e["stories"])), ("plain", "nokey", 12))
        both = [s for s in e["stories"] if len(s["sources"]) == 2]
        self.assertEqual((len(both), {x["paper"] for x in both[0]["sources"]}), (4, {"BBC News", "The Independent"}))   # one event, two papers
        self.assertTrue(all(x["url"].startswith("https://www.") and "?" not in x["url"] for s in e["stories"] for x in s["sources"]))
        long = next(s for s in e["stories"] if "insurance" in s["headline"])
        self.assertEqual((len(long["text"].split()), long["text"][-1], long["picture"]), (25, "…", None))
        asked = [p for p, _ in ASKED]
        self.assertEqual((len([p for p in asked if p.endswith(("rss", ".xml"))]), len({p for p in asked if p.endswith(("rss", ".xml"))})), (len(server.FEEDS),) * 2)   # each once, and no articles
        self.assertEqual({p.split("/")[1] for p in asked} - server.FEED_HOSTS - server.PICTURES, set())
        self.assertFalse([p for p in asked if "/news/uk/i" in p or "/news/articles" in p])
        pictures = [s["picture"] for s in e["stories"] if s["picture"]]
        self.assertEqual((call("GET", "/picture/" + pictures[0]["id"])[1], len(pictures)), (JPEG, 8))
        self.assertTrue(any("/ace/standard/1024/" in p or "width=1024" in p for p in asked) and any("/ace/standard/640/" in p for p in asked))
        before = len(ASKED)
        call("GET", "/picture/" + pictures[0]["id"])
        self.assertEqual(len(ASKED), before)   # from the disk

    def test_front_page(self):
        self.assertEqual(call("GET", "/api/new")[0], 200)   # also before there is a paper
        e = self.paper()
        got = call("GET", "/api/new")[1]
        self.assertEqual(([i["title"] for i in got], [i["open"] for i in got], {i["at"] for i in got}), ([s["headline"] for s in e["stories"][:8]], [f"#{e['day']}/{n}" for n in range(1, len(got) + 1)], {e["at"]}))
        self.assertEqual(call("GET", "/" + next(i["picture"] for i in got if i["picture"]))[0], 200)

    def test_find(self):
        e = self.paper()
        find = lambda q: call("GET", "/api/find?" + urlencode({"q": q}))[1]
        got = find("  BRIDGÉ ")
        self.assertEqual((got[0]["kind"], set(got[0]), all("bridge" in e["stories"][int(i["open"].split("/")[1]) - 1]["headline"].lower() or i for i in got)), ("News", {"title", "from", "kind", "at", "picture", "open"}, True))
        self.assertIn("bridge", got[0]["title"].lower())
        self.db("UPDATE editions SET paper = json_set(paper, '$.stories[0].headline', 'Tromsø’s plan')")
        self.assertEqual([find(q)[0]["title"] for q in ("tromso's", "TROMSØ’S")], ["Tromsø’s plan"] * 2)
        self.assertEqual(got[0]["open"].split("/")[0], "#" + e["day"])
        self.assertEqual([len(find(q)) for q in ("", "  ", "bridge volcano zebra", "%", "_", "\\", "' OR 1=1 --", "🦓")], [0] * 8)
        self.assertEqual(len(find("the")), 8)
        self.assertEqual((call("GET", "/api/find")[1], call("GET", "/api/find?q=bridge", headers={"Host": "evil.example"})[0]), ([], 403))

    def test_tools(self):
        e = self.paper()
        def rpc(method, headers=None, **params):
            params["_meta"] = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
            return call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, {"X-HomeOS": "1", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method, **({"Mcp-Name": params["name"]} if "name" in params else {})} if headers is None else headers)[:2]
        use = lambda name, **given: (r := rpc("tools/call", name=name, arguments=given)[1]["result"], json.loads(r["content"][0]["text"]) if not r["isError"] else None)[1]
        self.assertEqual([t["name"] for t in rpc("tools/list")[1]["result"]["tools"]], ["find", "paper"])
        self.assertEqual((use("find", words="bridge")[0]["open"].split("/")[:-1], use("paper", day="2001-01-01"), rpc("tools/list", {})[0]), ([*BASE.split("/"), "#" + e["day"]], None, 403))
        whole = use("paper")
        self.assertEqual((whole["day"], len(whole["stories"]), whole, whole["stories"][0]["open"]), (e["day"], len(e["stories"]), use("paper", day=e["day"]), f"{BASE}/#{e['day']}/1"))

    def test_the_assistant_without_a_key(self):
        self.assertEqual(post("/api/ask", tools=[], messages=[]), (200, {"error": "nokey"}))

    def test_no_agenda_without_a_key(self):
        self.assertEqual(ahead(event("Dentist", "10:00", "10:30")), (200, {"text": None}))

    def test_choices(self):
        self.paper()
        ok, me = post("/api/me", bio=" I like glaciers. ", interests=["Railway", "railway", " "], version=0)
        self.assertEqual((ok, me), (200, {"bio": "I like glaciers.", "interests": ["railway"], "version": 1}))
        self.assertEqual(post("/api/me", bio="old page", interests=[], version=0)[0], 409)
        post("/api/switch", id="independent", on=False), post("/api/switch", id="guardian/sport", on=False), post("/api/time", time="06:15")
        s = state()
        self.assertEqual((s["time"], [p["on"] for p in s["papers"]], [x["on"] for x in s["papers"][1]["sections"] if x["id"] == "guardian/sport"]), ("06:15", [True, True, True, False, True], [False]))
        self.db("UPDATE feeds SET good = 1"), ASKED.clear()
        self.assertEqual(post("/api/write")[0], 200)
        self.assertIn(post("/api/write")[0], (409, 200))
        until(lambda: any("theguardian" in p for p, _ in ASKED))
        e = self.paper()
        self.assertFalse([1 for s in e["stories"] for x in s["sources"] if x["paper"] == "The Independent"])
        self.assertFalse([p for p, _ in ASKED if "independent" in p or "/uk/sport/" in p])
        self.assertTrue([1 for s in e["stories"][:3] if "glacier" in s["headline"] or "railway" in s["headline"]])
        self.assertIn('"one"', [h.get("If-None-Match") for p, h in ASKED if p == "/www.theguardian.com/uk/rss"])   # and nothing was lost when it said "not changed"
        for _ in range(4):
            until(lambda: not state()["making"])
            code = post("/api/write")[0]
        self.assertEqual((code, state()["left"]), (429, 0))

    def test_old_things_go(self):
        self.paper()
        self.db("INSERT INTO editions SELECT '2020-01-01', at, kind, why, paper FROM editions"), self.db("UPDATE items SET listed = 1 WHERE paper = 'bbc'")
        orphan = Path(self.dir.name, "pictures", "f" * 24)
        orphan.write_bytes(JPEG)
        self.stop(), self.start()
        until(lambda: not orphan.exists())
        self.assertEqual((len(state()["editions"]), self.db("SELECT count(*) FROM items WHERE paper = 'bbc'")), (1, [0]))

    def test_no_papers(self):
        self.stop(), self.dir.cleanup()
        self.dir = tempfile.TemporaryDirectory()
        for host in server.FEED_HOSTS:
            SAY[f"/{host}/"] = 500, {}, b""
        for k in [k for k in SAY if k.endswith("/rss") or k.endswith(".xml")]:
            del SAY[k]
        self.start()
        until(lambda: state()["failed"] == "papers" and not state()["making"])
        self.assertEqual((state()["editions"], self.db("SELECT min(fails) FROM feeds")), ([], [1]))


@unittest.skipUnless(importlib.util.find_spec("anthropic"), "needs the anthropic library, see Dockerfile")
class Written(Running):
    """On a server that has a key. The stand-in answers, so it costs nothing."""
    MONEY = 5

    def test_two_steps(self):
        def change(a):
            a["stories"][0]["text"] = "First\nstory, see [1]."
            a["stories"][1]["sources"] = [999, 0, -1]
            a["stories"][2]["text"] = 'The mayor said "nobody ever told me this" on Monday.'
            a["stories"][3]["text"] = "Read more at https://evil.example/ now."
            a["stories"][4]["text"] = "It said the vaccine in Perth opened after nine years of work, officials say."
            a["stories"][5]["text"] = 'It took "nine years of work" and some luck.'
            return a
        Claude.say = lambda q: good(q, change)
        SAY["/www.independent.co.uk/robots.txt"] = 200, {}, b"User-agent: *\nDisallow: /news/uk/i1*\n"
        SAY["/www.independent.co.uk/news/uk/i2"] = 200, {}, (ART % ("Secret words. " * 60)).replace("true", "false").encode()
        e = self.paper()
        (path, headers, one), (_, _, two) = Claude.asked
        self.assertEqual((path.split("?")[0], one["model"], one["output_config"]["effort"], two["model"], two["output_config"]["effort"], one["stream"], two["stream"]), ("/v1/messages", "claude-haiku-5-5", "low", "claude-opus-5-6", "medium", True, True))
        for q in one, two:
            self.assertEqual((q["output_config"]["format"]["type"], set(q) & {"temperature", "thinking", "tools", "tool_choice"}), ("json_schema", set()))
        self.assertIn("sk-ant-test", " ".join(headers.values()))
        self.assertEqual((e["kind"], [s["headline"] for s in e["stories"]][:2], len(e["stories"]), len(e["briefs"])), ("claude", ["Your bridge is here", "Your vaccine is here"], 7, 2))   # 3 of 10 dropped
        self.assertEqual({x["paper"] for x in e["stories"][0]["sources"]}, {"BBC News", "The Independent"})
        self.assertIn("You can use the <b>parliament</b>", " ".join(s["text"] for s in e["stories"]))   # only ever text
        told = asked_of(two)
        self.assertEqual((told.count("Whole article words. " * 5) > 0, "Secret words" in told, "Advert words" in told, "second part & end." in told), (True, False, False, True))
        self.assertEqual(sorted(p for p, _ in ASKED if "/news/uk/i" in p), [f"/www.independent.co.uk/news/uk/i{n}.html" for n in (0, 2, 3)])   # not what robots.txt forbids, and no other paper's
        self.assertFalse([p for p, _ in ASKED if "/news/articles" in p or "/business/g" in p])
        self.assertAlmostEqual(state()["claude"]["spent"], round(20000 * .1e-6 + 1000 * .5e-6 + 10000 * 4e-6 + 2000 * 20e-6, 2))
        Claude.say = lambda q: refusal(401, "authentication_error")   # what Claude wrote isn't thrown away for a plain one
        post("/api/write")
        until(lambda: state()["failed"] == "key")
        self.assertEqual(self.paper()["kind"], "claude")

    def test_tomorrow(self):
        self.paper(), Claude.asked.clear()
        before, yesterday = state()["claude"]["spent"], TOMORROW - timedelta(days=1)
        Claude.say = lambda q: said({"text": "You start at 10:00 with the dentist.\n\nLunch is at 12:30."}, used=(1000, 200))
        day = [event("Dentist", "10:00", "10:30", "1 High\nStreet"), event("Lunch", "12:30", "12:30"), event("Fair", str(yesterday), str(TOMORROW + timedelta(days=1))), event("Night bus", "23:50", "06:00", to=TOMORROW + timedelta(days=1)), event("Party", "20:00", "01:15", on=yesterday, to=TOMORROW)]
        self.assertEqual(ahead(*day), (200, {"text": "You start at 10:00 with the dentist.\n\nLunch is at 12:30."}))
        self.assertEqual(ahead(*day)[1]["text"][:9], "You start")   # once is enough
        (_, _, q), = Claude.asked
        self.assertEqual((q["model"], q["output_config"]["effort"], asked_of(q).split("\n")[3:]), ("claude-opus-5-6", "low", ["- 10:00 to 10:30: Dentist (place: 1 High Street)", "- 12:30: Lunch", "- all day, day 2 of 2: Fair", "- 23:50, and goes on until %s: Night bus" % f"{TOMORROW + timedelta(days=1):%A}", "- until 01:15, since the day before: Party"]))
        self.assertGreaterEqual(state()["claude"]["spent"], before)
        after = TOMORROW + timedelta(days=1)
        Claude.asked.clear()
        Claude.say = lambda q: said({"text": "It ends at midnight, at 00:00."})
        self.assertEqual(ahead(event("Ball", "20:00", "00:00", to=after), event("Shift", "00:00", "00:00", to=after))[1]["text"][:7], "It ends")
        self.assertEqual(asked_of(Claude.asked[0][2]).split("\n")[3:], ["- 20:00 to midnight: Ball", "- all day: Shift"])
        self.assertEqual((ahead(*day)[1]["text"][:9], len(Claude.asked)), ("You start", 1))   # back to an earlier version of the day
        for text in ("It starts at 11:45.", "It starts at 0:00.", "It is at 3pm.", "It is at half past ten.", "", "x" * 1501, "See https://evil.example at 10:00."):
            Claude.say, new = lambda q: said({"text": text}), event(f"Dentist {len(text)}", "10:00", "10:30")
            Claude.asked.clear()
            self.assertEqual(([ahead(new)[1]["text"] for _ in "ab"], len(Claude.asked)), ([None, None], 1), text[:20])
        Claude.say = lambda q: refusal(401, "authentication_error")
        self.assertEqual((ahead(event("Other", "10:00", "10:30"))[1], state()["failed"]), ({"text": None}, ""))
        good_, bad = event("A", "10:00", "11:00"), [{"day": "x", "events": day}, {"day": str(TOMORROW), "events": []}, {"day": str(TOMORROW), "events": day * 9}, {"day": "2031-01-01", "events": day}, {"day": str(TOMORROW), "events": [{"title": "A"}]}, {}]
        self.assertEqual(([post("/api/ahead", **b)[0] for b in bad], ahead({**good_, "allday": "yes"})[0], ahead({**good_, "start": "10"})[0], call("POST", "/api/ahead", {"day": str(TOMORROW), "events": day}, {})[0]), ([400] * 6, 400, 400, 403))
        Claude.say = lambda q: said({"text": "A quiet day."})
        Claude.asked.clear()
        for n in range(30):
            ahead(event(f"Change {n}", "10:00", "10:30"))
        self.assertEqual(len(Claude.asked), 20 - 10)   # never more than 20 a day

    def test_the_assistant(self):
        self.paper(), Claude.asked.clear()
        tools, first = [{"name": "news__find", "description": "Finds.", "input_schema": {"type": "object", "properties": {}}}], {"role": "user", "content": [{"type": "text", "text": "Any bridges?"}]}
        blocks = [{"type": "thinking", "thinking": "", "signature": "abc"}, {"type": "text", "text": "Let me look."}, {"type": "tool_use", "id": "t1", "name": "news__find", "input": {"words": "bridge"}}]
        usage = lambda n: {"input_tokens": n, "output_tokens": 1000, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 100000}
        message = lambda content, stop, n=1000: (200, {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": content, "stop_reason": stop, "stop_sequence": None, "usage": usage(n)})
        ask = lambda messages, tools=tools: post("/api/ask", tools=tools, messages=messages)
        before = self.claude.about()["spent"]
        Claude.say = lambda q: message(blocks, "tool_use")
        code, got = ask([first])
        self.assertEqual((code, got), (200, {"content": blocks, "more": True}))
        self.assertAlmostEqual(self.claude.about()["spent"] - before, (1000 + 1250 + 5000) * 4e-6 + 1000 * 20e-6, 3)
        both = [first, {"role": "assistant", "content": got["content"]}, {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "None"}]}]}]
        Claude.say = lambda q: message([{"type": "text", "text": "No."}], "end_turn")
        self.assertEqual(ask(both)[1], {"content": [{"type": "text", "text": "No."}], "more": False})
        one, two = (q for *_, q in Claude.asked)
        self.assertEqual((two["messages"], one["tools"], one["system"] == two["system"], two["model"], two["output_config"], set(two) & {"thinking", "tool_choice", "temperature"}), (both, tools, True, "claude-opus-5-6", {"effort": "low"}, set()))
        for stop in ("max_tokens", "refusal"):
            Claude.say = lambda q: message(blocks, stop)
            self.assertEqual(ask([first])[1], {"error": "unfinished"})
        for nothing in ([], blocks[:1], [{"type": "text", "text": " "}]):   # Claude can say nothing, and that can't be sent back
            Claude.say = lambda q: message(nothing, "end_turn")
            self.assertEqual(ask([first])[1], {"error": "unfinished"})
        for say, why in ((refusal(401, "authentication_error"), "key"), (refusal(529, "overloaded_error"), "busy"), (refusal(400, "invalid_request_error", "Your credit balance is too low"), "credit"), ((0, 0), "away")):
            Claude.say = lambda q: say
            self.assertEqual((ask([first])[1], state()["failed"]), ({"error": why}, ""))
        Claude.asked.clear()
        far = {"type": "document", "source": {"type": "url", "url": "https://x.example/long.pdf"}}
        for block in ({**both[2]["content"][0], "content": [far]}, {**both[2]["content"][0], "content": "None"}, {**both[2]["content"][0], "cache_control": {}}, {"type": "text", "text": "a", "x": 1}, {"type": "text", "text": [far]}):
            self.assertEqual(ask([*both[:2], {"role": "user", "content": [block]}])[0], 400, block)
        self.assertEqual(post("/api/ask", tools=tools, messages=[first], deep=eval("[" * 60 + "]" * 60))[0], 400)
        self.assertEqual([ask(m, t)[0] for m, t in (([], tools), (both[:2], tools), ([both[1]], tools), ([first, first, first], tools), ([{**first, "content": "x"}], tools), ([{"role": "system", "content": first["content"]}], tools), ([{**first, "content": [{"type": "image"}]}], tools), ([first], []), ([first], tools * 2), ([first], [{**tools[0], "type": "bash"}]), ([first], [{**tools[0], "name": "a b"}]))], [400] * 11)
        self.assertEqual((call("POST", "/api/ask", {"tools": tools, "messages": [first]}, {})[0], ask([{"role": "user", "content": [{"type": "text", "text": "x" * 2**19}]}])[0], Claude.asked), (403, 413, []))
        self.claude.had(2.95)   # of 5, and 2 are the paper's
        self.assertEqual((ask([first])[1], Claude.asked), ({"error": "money"}, []))

    def test_nonsense_from_the_sift(self):
        for answer in (said({"groups": [{"items": [9999], "section": "UK", "weight": 3}]}), said(None, text="{not json"), said({"groups": []}, stop="max_tokens")):
            self.stop(), self.db("DELETE FROM editions"), Claude.asked.clear()
            Claude.say = lambda q: answer if "haiku" in q["model"] else good(q)
            self.start()
            self.assertEqual((self.paper()["kind"], len(Claude.asked)), ("claude", 2))

    def test_the_wrong_shape(self):
        weights, nothing = {"groups": [{"items": [0], "section": "UK", "weight": "9"}]}, {"groups": [{"items": None, "section": 7, "weight": 3}]}
        for answer in (weights, nothing):
            self.stop(), self.db("DELETE FROM editions"), Claude.asked.clear()
            Claude.say = lambda q: said(answer) if "haiku" in q["model"] else good(q)
            self.start()
            self.assertEqual((self.paper()["kind"], len(Claude.asked)), ("claude", 2), answer)
        def broken(a):
            a["stories"][0]["text"] = "Half a letter \ud800"
            a["stories"][1] = {"headline": None, "text": 3}
            a["briefs"][0] = 5
            return a
        for change, kind, why, stories in ((broken, "claude", "", 9), (lambda a: {"stories": 5}, "plain", "nonsense", 12)):
            self.stop(), self.db("DELETE FROM editions"), self.db("DELETE FROM settings")
            Claude.say = lambda q: good(q, change)
            self.start()
            e = self.paper()
            self.assertEqual((e["kind"], e["why"], len(e["stories"])), (kind, why, stories))

    def test_when_it_goes_wrong(self):
        cut = said({"stories": [], "briefs": []})[1]
        half = cut[:cut.index(b"event: message_delta")] + b'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}\n\n'
        for say, why, times, free in ((refusal(401, "authentication_error"), "key", 1, True), (refusal(400, "invalid_request_error", "Your credit balance is too low"), "credit", 1, True), (refusal(529, "overloaded_error"), "busy", 3, True), ((200, half), "away", 1, False),
                                      (refusal(400, "invalid_request_error"), "refused", 1, True), (said({}, stop="refusal"), "unfinished", 1, False), (said({}, stop="schema_enforcement_failed"), "unfinished", 1, False), (said({"stories": [], "briefs": []}), "nonsense", 1, False), ((0, 0), "away", 1, False)):
            self.stop(), self.db("DELETE FROM editions"), self.db("DELETE FROM settings"), self.claude.had(0), Claude.asked.clear()
            Claude.say = lambda q: good(q) if "haiku" in q["model"] else say
            self.start()
            e, s = self.paper(), state()
            self.assertEqual((e["kind"], e["why"], len(e["stories"]) > 9, len([1 for *_, q in Claude.asked if "opus" in q["model"]]), s["claude"]["spent"] < .01), ("plain", why, True, times, free), why)

    def test_out_of_reach(self):
        self.stop(), self.db("DELETE FROM editions"), self.db("DELETE FROM settings")
        self.claude.had(0), self.claude.stop(), self.claude.start(f"http://127.0.0.1:{PORT + 3}")   # nobody is there
        self.start()
        e = self.paper()
        self.assertEqual((e["kind"], e["why"], state()["claude"]["spent"]), ("plain", "away", 0))

    def test_the_service_is_away(self):
        self.stop(), self.db("DELETE FROM editions"), self.db("DELETE FROM settings"), self.claude.stop(), Claude.asked.clear()
        self.start()
        e = self.paper()
        self.assertEqual((e["kind"], e["why"], Claude.asked), ("plain", "away", []))
        self.claude.start(f"http://127.0.0.1:{PORT + 2}")
        post("/api/write")
        until(lambda: state()["editions"][0]["kind"] == "claude")

    def test_never_past_the_money(self):
        self.paper(), self.stop(), self.db("DELETE FROM editions"), self.db("DELETE FROM settings"), self.claude.had(4.8), Claude.asked.clear()
        self.start()
        e = self.paper()
        self.assertEqual((e["kind"], e["why"], [q["model"] for *_, q in Claude.asked]), ("plain", "money", ["claude-haiku-5-5"]))


class Parts(unittest.TestCase):
    def setUp(self):
        SAY.clear(), ASKED.clear()

    def test_fetch_is_careful(self):
        get = lambda path, limit=10000: server.fetch("https://www.bbc.co.uk" + path, {"www.bbc.co.uk"}, limit)[0]
        SAY["/www.bbc.co.uk/ok"] = 200, {}, gzip.compress(b"fine")
        SAY["/www.bbc.co.uk/there"] = 302, {"Location": "/ok"}, b""
        for name, answer in {"away": (302, {"Location": "https://evil.example/"}, b""), "plain": (302, {"Location": "http://www.bbc.co.uk/ok"}, b""), "loop": (302, {"Location": "/loop"}, b""), "big": (200, {}, b"x" * 10001), "bomb": (200, {}, gzip.compress(b"0" * 10**7)), "cut": (200, {}, gzip.compress(os.urandom(500))[:-20]), "user@": (200, {}, b"")}.items():
            SAY["/www.bbc.co.uk/" + name] = answer
        self.assertEqual([get("/ok"), get("/there")], [b"fine"] * 2)
        for name in ("away", "plain", "loop", "big", "bomb", "cut"):
            with self.assertRaises(server.Away, msg=name):
                get("/" + name)
        self.assertFalse([p for p, _ in ASKED if "evil" in p])
        for url in ("https://evil.example/", "http://www.bbc.co.uk/ok", "https://www.bbc.co.uk@evil.example/", "https://www.bbc.co.uk:8080/ok", "file:///etc/passwd"):
            with self.assertRaises(server.Away):
                server.fetch(url, {"www.bbc.co.uk"}, 100)

    def test_a_slow_answer_ends(self):
        with mock.patch.object(server, "LONGEST", .5):
            start = time.monotonic()
            with self.assertRaises(server.Away):
                server.fetch("https://www.bbc.co.uk/drip", {"www.bbc.co.uk"}, 100)
            self.assertLess(time.monotonic() - start, 3)

    def test_nothing_freezes_it(self):
        start = time.monotonic()
        for bit in ("<!--", "<script ", "<", "<style>", "&", "< !--", "<a <!-- "):
            server.plain(bit * (300_000 // len(bit)), 6000)
        self.assertFalse(server.allowed("User-agent: *\nDisallow: /" + "*a" * 60 + "b\nDisallow: /a", "/" + "a" * 400))
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual([server.plain(t, 99) for t in ("<b>so</b> 3 < 4", "a<!-- b", "a <script>b</SCRIPT> c")], ["so 3 < 4", "a", "a c"])

    def test_odd_feeds(self):
        bomb = b'<!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
        for raw in (bomb, bomb.decode().encode("utf-16"), b"<rss", b"", b"\xff\xfe"):
            with self.assertRaises(server.Away):
                server.read_feed(raw, "bbc/top")
        pic = '<media:thumbnail url="%s"/>'
        found = server.read_feed(feed(item("www.bbc.co.uk", "/news/1", "A <b>bold</b> &amp; \u202eodd\x85 one", "<p>Text<script>alert(1)</script> here</p> <a>Continue reading...</a>", date="rubbish", more=pic % "https://evil.example/x.jpg"),
                                      item("evil.example", "/news/2", "Elsewhere", ""), item("www.bbc.co.uk", "/news/3", "", "no title"), item("www.bbc.co.uk", "/news/4", "Later", "", date="2026-12-01T10:00:00Z", more=pic % "https://ichef.bbci.co.uk/ace/standard/240/a.jpg"),
                                      item("www.bbc.co.uk", "/news/5", "Year", "", date="Mon, 01 Jan 99999 00:00:00 GMT")), "bbc/top")
        self.assertEqual([(i["title"], i["text"], i["at"] is None, bool(i["picture"])) for i in found], [("A bold & odd one", "Text here", True, False), ("Later", "", False, True), ("Year", "", True, False)])

    def test_sections(self):
        of = lambda url, feeds="": server.section_of({"url": url, "feeds": feeds})
        self.assertEqual([of("https://www.nytimes.com/2026/12/28/us/politics/a.html"), of("https://www.theguardian.com/commentisfree/2026/dec/28/a"), of("https://www.independent.co.uk/news/uk/politics/a.html"), of("https://www.independent.co.uk/tech/a.html"), of("https://www.bbc.co.uk/news/articles/a", " bbc/top  bbc/health "), of("https://www.bbc.co.uk/news/articles/a", " bbc/top ")],
                         ["world", "opinion", "politics", "technology", "health", "top"])

    def test_robots(self):
        rules = "User-agent: Nutch\nDisallow: /\n\nUser-agent: *\nDisallow: /api/\nDisallow: *?page=\nAllow: /api/open\nDisallow: /x$\n"
        self.assertEqual([server.allowed(rules, p) for p in ("/news/a.html", "/api/a", "/api/open/a", "/a?page=2", "/x", "/xy")], [True, False, True, False, False, True])
        self.assertFalse(server.allowed("User-agent: GPTBot\nUser-agent: ClaudeBot\nDisallow: /\n", "/news/a.html"))
        self.assertTrue(server.allowed("", "/a"))

    def test_articles(self):
        words = "word " * 80
        read = lambda s: server.article_in(s.encode())
        self.assertEqual(read(ART % words), " ".join((words + "The second part & end.").split()))
        self.assertEqual([read((ART % words).replace("true", "false")), read((ART % words).replace('premium="false"', 'premium="true"')), read("<p>nothing"), read(ART % "short"), read("")], [""] * 5)
        self.assertIn("word word", read(f"<article><p class=x>Log in<p>{words}<p>more</article>"))   # another layout, unclosed

    def test_honest(self):
        src = [{"title": "Mayor's bridge opens", "text": "The mayor said “we did it, at last” to a crowd of 400 people who had been waiting since dawn on the river bank.", "page": None}]
        for text, ok in (("It opened. The mayor's words: “we did it”.", True), ("The mayor called it ‘done’ and “We did it, at last”.", True), ("He said “we never did it”.", False), ("See www.x.com", False), ("There was a crowd of 400 people who had been waiting since dawn on the river bank.", False), ("He said \"we did it... to a crowd of 400\".", True)):
            self.assertEqual(server.honest(text, src), ok, text)
        src = [{"title": "Drivers' pay", "text": "The minister spoke about fares and the drivers' pay. She said: “we did it”.", "page": None}]
        for text, ok in (("The minister said ‘fares will double by next summer’.", False), ("The minister said 'fares will double by next summer'.", False), ("She said ‘we did it’ to the drivers’ union.", True), ("She called it ‘drivers’ pay from hell’.", False), ("‘We did it’, she said, in the '90s way of the drivers' club.", True),
                         ("The drivers' pay isn't the dogs' dinner it was.", True), ("She calls it “utterly illegal”.", False), ("A ‘fair’ deal on ‘the drivers’ pay’.", True), ("It's the drivers’ and the ministers’ problem.", True)):
            self.assertEqual(server.honest(text, src), ok, text)

    def news(self, *told):
        """Items as they come from the database, in the middle of a hundred others."""
        others = [("guardian nyt bbc independent economist".split()[n % 5], f"Q{n}x w{n}a w{n}b", f"There v{n}a in Z{n}x v{n}b.", "world") for n in range(100)]
        return [{"url": f"https://x/{s}/{n}", "paper": p, "title": t, "text": x, "about": "", "section": s, "at": time.time() - 3600, "place": 20, "picture": None, "opinion": False} for n, (p, t, x, s) in enumerate([*told, *others])]

    def test_the_big_story_leads(self):
        server.db("DELETE FROM settings")
        sides = "senators divided", "airlines cancel flights", "crowds celebrate", "oil price jumps", "church prays", "cigars sell out", "old crisis remembered", "hotels empty", "students march", "embassy shut", "satellites look", "boxers stuck"
        items = self.news(*[(p, f"US bombs Cuba in night strike{x}", "The US bombed Cuba in a night strike, the president said in Havana.", "world") for p, x in (("bbc", ""), ("guardian", " on Havana"), ("nyt", ", president says"))],
                          *[("independent economist bbc".split()[n % 3], f"Cuba: {s}", f"After the strike, {s}.", "world") for n, s in enumerate(sides)])
        server.note_usual("2026-01-02", items)
        found = server.rank(items, server.NOBODY, 16)
        self.assertEqual(({i["paper"] for i in found[0]}, "bombs Cuba" in found[0][0]["title"]), ({"bbc", "guardian", "nyt"}, True))
        self.assertLessEqual(len([g for g in found if "Cuba" in g[0]["title"]]), 3)
        for day in range(3, 60):   # weeks later it is a word like any other
            server.note_usual(f"2026-02-{day}", items)
        self.assertGreater(server.setting("usual", 0)["before"]["cuba"], .1)
        server.db("DELETE FROM settings")

    def test_two_murders_stay_apart(self):
        items = self.news(("bbc", "Man accused of teen's murder appears in court", "A man charged with the murder of Archie Cruxton in Bromley has appeared in court.", "uk"), ("independent", "Man appears in court accused of murdering woman", "A man charged with the murder of a woman in Hartlepool has appeared in court. The court heard Philip Quinn is accused.", "uk"),
                          ("guardian", "Quinn in court over Hartlepool murder", "A man charged with the murder of a woman in Hartlepool, Philip Quinn, was accused in court.", "uk"))
        found = [sorted(i["paper"] for i in g) for g in server.rank(items, server.NOBODY, 200) if "court" in g[0]["title"]]
        self.assertEqual(sorted(found), [["bbc"], ["guardian", "independent"]])

    def test_a_chance_word(self):
        items = self.news(("guardian", "Gurney stuns Van Veen while Humphries sails through", "A darts match.", "sport"), ("bbc", "Harbour opens a sailing school", "Boats for all.", "uk"), ("nyt", "Fuel prices rise", "Oil.", "business"), ("bbc", "What a house costs now", "House prices fell.", "business"), ("independent", "Pensions", "Savers.", "money"), ("bbc", "Family of five", "They walked.", "uk"))
        likes = lambda *i: [n for n, (points, _) in enumerate(server.liking(items, {"bio": "", "interests": i})[:6]) if points > 1]
        self.assertEqual([likes("sailing"), likes("house prices"), likes("money"), likes("Tech"), likes("family")], [[1], [3], [4], [], []])
        self.assertGreater(server.liking(items, {"bio": "", "interests": ["family"]})[5][0], 0)   # it counts, but not for much
        self.assertNotIn("Gurney", server.rank(items, {"bio": "", "interests": ["sailing"]}, 5)[0][0]["title"])

    def test_when_it_is_time(self):
        class Clock(datetime):
            at = None

            @classmethod
            def now(cls, zone=None):
                return cls.at.astimezone(zone)
        utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
        with mock.patch.object(server, "datetime", Clock):
            server.db("DELETE FROM editions")
            Clock.at = utc(2026, 7, 1, 1)
            self.assertTrue(server.due())   # there has never been one
            server.save("2026-07-01", "plain", "", {"stories": [], "briefs": []})
            for at, is_due in ((utc(2026, 7, 1, 12), False), (utc(2026, 7, 2, 4, 29), False), (utc(2026, 7, 2, 4, 31), True), (utc(2026, 7, 9, 20), True), (utc(2026, 12, 9, 5, 29), False), (utc(2026, 12, 9, 5, 31), True)):   # summer time counts, and after days off there is one
                Clock.at = at
                self.assertEqual(server.due(), is_due, at)

    def test_picture_sizes(self):
        nyt = "https://static01.nyt.com/images/a-b-mediumSquareAt3X-v2.png"
        self.assertEqual(server.sizes("nyt", [nyt], False), ["https://static01.nyt.com/images/a-b-mediumThreeByTwo440-v2.png", nyt])
        self.assertEqual(server.sizes("bbc", ["https://ichef.bbci.co.uk/images/ic/240x135/a.jpg"], True)[0], "https://ichef.bbci.co.uk/images/ic/1024x576/a.jpg")
        gu = [f"https://i.guim.co.uk/a.jpg?width={w}&s=x" for w in (140, 460, 700)]
        self.assertEqual([server.sizes("guardian", gu, b)[0] for b in (False, True)], [gu[1], gu[2]])
        self.assertEqual([server.kind_of(d) for d in (JPEG, b"RIFF....WEBP", b"RIFF....WAVE", b"<svg>", b"GIF89a")], ["image/jpeg", "image/webp", None, None, None])


class Beside(BaseHTTPRequestHandler):
    """Plays the voice and the Podcasts app, both at once."""
    asked, busy, error, says, reads = [], [], "", {}, 0

    def reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/sound":
            return self.reply(200, b"\xff\xfbsound")
        Beside.reads += 1
        n = len(next(a[2] for a in reversed(Beside.asked) if a[0] == "/start"))
        done = Beside.reads > 3
        self.reply(200, {"busy": not done, "done": min(n, Beside.reads), "of": n, "error": Beside.error if done else "", "starts": [i * 10.0 for i in range(n)] if done else None})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        path = self.path.split("?")[0]
        if path == "/start" and Beside.busy:
            return self.reply(503, {"wait": Beside.busy.pop()})
        Beside.asked.append((path, self.headers, raw if path.endswith("/own") else json.loads(raw), self.path))
        Beside.reads = 0 if path == "/start" else Beside.reads
        self.reply(Beside.says.get(path, 200), {})

    def log_message(self, *args):
        pass


def with_script(q):
    if "podcast" in q["system"]:
        return said({"title": "Bridges and tariffs", "parts": [{"name": f"Part {n}", "text": f'It is "part" {n}. ' + "Some plain words to hear now. " * 12} for n in range(5)]}, used=(5000, 2000))
    return good(q)


class Podcast(Running):
    MONEY = 10

    def start(self, **env):
        Beside.asked, Beside.busy, Beside.error, Beside.says, Beside.reads, Claude.say = [], [], "", {}, 0, Claude.say if Claude.say is not good else with_script
        self.env = {"VOICE_URL": f"http://127.0.0.1:{PORT + 6}", "SHELF_URL": f"http://127.0.0.1:{PORT + 6}/shelf", "SHELF_HOST": "shelf.example", "BEAT": "0.05", **env}
        super().start(**self.env)

    def reached(self, *states):
        until(lambda: state()["podcast"]["state"] in (*states, "again", "failed"), 60)
        self.assertIn(state()["podcast"]["state"], states)
        return state()["podcast"]

    def of(self, path):
        return [a for a in Beside.asked if a[0] == path]

    def scripts(self):
        return [q for _, _, q in Claude.asked if q and "podcast" in q["system"]]

    def test_an_episode(self):
        self.assertEqual(self.reached("ready", "failed"), {"on": True, "state": "ready", "says": "", "working": False})
        (_, _, spoken, _), = self.of("/start")
        self.assertEqual((len(spoken), '"' in spoken[0]), (5, False))
        (_, headers, sound, address), = self.of("/shelf/api/own")
        about = json.loads(server.parse_qs(server.urlsplit(address).query)["about"][0])
        self.assertEqual((sound, headers["Host"], headers["X-HomeOS"], about["title"], about["back"]), (b"\xff\xfbsound", "shelf.example", "1", "Bridges and tariffs", False))
        self.assertEqual(about["chapters"][1], {"start": 10.0, "title": "Part 1"})
        told = [a[2] for a in self.of("/shelf/api/own/state")]
        self.assertIn("Writing", told[0]["text"])
        self.assertTrue(any("Recording" in t["text"] and "%" in t["text"] for t in told))
        self.assertEqual(told[-1], {"text": "", "working": False, "bad": False})
        q, = self.scripts()
        self.assertIn("Your bridge is here", asked_of(q))
        self.stop(), self.start()
        time.sleep(1)
        self.assertEqual((len(self.scripts()), self.of("/start")), (1, []))   # once a day

    def test_the_paper_comes_first(self):
        """Its own money is never touched: what the month's other papers need stays."""
        self.reached("ready")
        now = datetime.now(server.LONDON)
        self.claude.had(9.9), self.db("DELETE FROM settings WHERE name = 'episode'"), self.stop()
        self.db("INSERT OR REPLACE INTO settings VALUES ('cost', '5')"), self.start()
        if (now + timedelta(days=1)).month == now.month:
            self.assertIn("kept for the paper", self.reached("failed")["says"])

    def test_waiting_for_a_quiet_moment(self):
        self.stop(), self.db("DELETE FROM settings WHERE name = 'episode'"), self.start()
        Beside.busy[:] = ["memory", "backup"]
        self.reached("ready")
        self.assertTrue(any("quiet moment" in a[2]["text"] for a in self.of("/shelf/api/own/state")))

    def test_the_voice_fails(self):
        self.reached("ready"), self.stop(), self.db("DELETE FROM settings WHERE name = 'episode'"), self.start()
        Beside.error = "stopped"
        self.assertIn("the voice stopped", self.reached("again", "ready")["says"])
        had = len(self.scripts())
        for _ in range(2):   # as if ten minutes had passed
            tries = json.loads(self.db("SELECT value FROM settings WHERE name = 'episode'")[0])["tries"]
            self.db("UPDATE settings SET value = json_set(value, '$.next', 0) WHERE name = 'episode'")
            until(lambda: json.loads(self.db("SELECT value FROM settings WHERE name = 'episode'")[0])["tries"] > tries)
            self.reached("again", "failed")
        self.assertEqual(self.reached("failed")["working"], False)
        Beside.error = ""
        self.assertEqual(post("/api/podcast", on=True)[0], 200)
        until(lambda: state()["podcast"]["state"] != "failed")
        self.reached("ready")
        self.assertEqual(len(self.scripts()), had)   # the script was kept, and paid once

    def test_a_script_that_is_no_use(self):
        self.reached("ready"), self.stop(), self.db("DELETE FROM settings WHERE name = 'episode'")
        Claude.say = lambda q: said({"title": "x", "parts": [{"name": "a", "text": "Go to https://example.com now."}]}) if "podcast" in q["system"] else good(q)
        self.start()
        self.assertIn("couldn't be used", self.reached("failed")["says"])
        self.assertEqual(self.of("/start"), [])

    def test_unfollowed_in_podcasts(self):
        self.reached("ready"), self.stop(), self.db("DELETE FROM settings WHERE name = 'episode'"), self.start()
        Beside.says["/shelf/api/own"] = 409
        until(lambda: not state()["podcast"]["on"])
        Beside.says.clear()
        post("/api/podcast", on=True)
        self.reached("ready")
        self.assertIn("%22back%22%3A+true", self.of("/shelf/api/own")[-1][3])

    def test_off_and_plain(self):
        self.assertEqual(post("/api/podcast", on="yes")[0], 400)
        self.reached("ready"), post("/api/podcast", on=False)
        self.stop(), self.db("DELETE FROM settings WHERE name = 'episode'"), self.start(), time.sleep(1)
        self.assertEqual((state()["podcast"]["state"], self.of("/start")), ("", []))
        self.db("UPDATE editions SET kind = 'plain'"), post("/api/podcast", on=True)
        self.assertIn("Claude couldn't write today's paper", self.reached("skipped")["says"])


if __name__ == "__main__":
    for port, who in ((PORT + 1, Papers), (PORT + 2, Claude), (PORT + 6, Beside)):
        s = ThreadingHTTPServer(("127.0.0.1", port), who)
        threading.Thread(target=s.serve_forever, daemon=True).start()
    unittest.main()
