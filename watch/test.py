"""Runs the real server against a stand-in YouTube on this computer. python3 test.py, and with BASE_PATH=/videos, as on a shared site"""
import contextlib
import http.client
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37200)), os.environ.get("BASE_PATH", "")
OWN = tempfile.TemporaryDirectory()
os.environ["DATA"] = OWN.name
import server   # noqa: E402  for the ranking, which needs no server
sys.path.insert(0, str(HERE.parent / "claude"))
from for_tests import Service   # noqa: E402

NOW, DAY = time.time(), 86400
JPEG = b"\xff\xd8\xff" + b"x" * 1000
vid = lambda *of: sha256(repr(of).encode()).hexdigest()[:11]
chan = lambda name: "UC" + sha256(name.encode()).hexdigest()[:22]
SAY, ASKED = {}, []   # what the stand-in says instead, by the start of an address, and everything it was asked


def feed(id_, name, videos):
    """videos: (id, title, description, age in days, short)"""
    text = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")
    return ('<?xml version="1.0"?><feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">'
            f"<title>{text(name)}</title>" + "".join(f'<entry><yt:videoId>{v}</yt:videoId><title>{text(t)}</title><link rel="alternate" href="https://www.youtube.com/{"shorts/" if s else "watch?v="}{v}"/>'
            f"<published>{datetime.fromtimestamp(NOW - a * DAY, timezone.utc).isoformat()}</published><media:group><media:description>{text(d)}</media:description></media:group></entry>" for v, t, d, a, s in videos) + "</feed>").encode()


def channel_page(id_):
    return f'<html><link rel="canonical" href="https://www.youtube.com/channel/{id_}"><meta property="og:image" content="https://yt3.googleusercontent.com/{id_}=s900-c">'.encode()


class YouTube(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.do_GET()

    def do_GET(self):
        ASKED.append(self.path)
        said = next((SAY[k] for k in sorted(SAY, key=len, reverse=True) if self.path.startswith(k)), None)
        if said is None and "videos.xml" in self.path:
            id_ = self.path.split("=")[1]
            said = 200, "text/xml", feed(id_, "Name of " + id_[-4:], [(vid(id_, i), f"Number {i}", "", i * 3 + 1, False) for i in range(5)])
        if said is None and self.path.startswith("/www.youtube.com/channel/"):
            said = 200, "text/html", channel_page(self.path.split("/")[-1])
        if said is None and self.path.startswith(("/i.ytimg.com/", "/yt3.")):
            said = 200, "image/jpeg", JPEG
        if isinstance(said, list):   # one answer after the other
            said = said.pop(0) if said else None
            if said is None:
                said = 200, "text/xml", feed(self.path.split("=")[1], "Late", [(vid("late"), "At last", "", 1, False)])
        code, kind, body = said or (404, "text/html", b"")
        self.send_response(code)
        self.send_header("Location" if 300 <= code < 400 else "Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass   # it stops reading a page once it has what it needs

    def log_message(self, *args):
        pass


def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=30)
    c.request(method, BASE + path, json.dumps(body) if body is not None else None, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if data and r.headers["Content-Type"] == "application/json" else data, r.headers


post = lambda path, **body: call("POST", path, body)[:2]
state = lambda count=48: call("GET", f"/api/state?count={count}")[1]
follow = lambda what: post("/api/follow", what=what)


def until(true, seconds=15):
    end = time.time() + seconds
    while not true():
        if time.time() > end:
            raise AssertionError("waited too long")
        time.sleep(0.05)


class Claude(BaseHTTPRequestHandler):
    """Plays the Claude API for the real library in claude.py."""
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
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def said(*list_, stop="end_turn"):
    return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 10000, "output_tokens": 2000},
                 "content": [{"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": json.dumps({"list": list_})}]}


def refusal(code, kind):
    return code, {"type": "error", "error": {"type": kind, "message": "no"}}


class Running(unittest.TestCase):
    claude = None

    def setUp(self):
        SAY.clear(), ASKED.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.start()

    def start(self, **env):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env={**os.environ, "DATA": self.dir.name, "PORT": str(PORT), "PACE": "0.01", "TEST_YOUTUBE": f"127.0.0.1:{PORT + 1}", "ANTHROPIC_BASE_URL": "", "ANTHROPIC_API_KEY": "", **env})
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

    def db(self, sql):
        with contextlib.closing(sqlite3.connect(self.dir.name + "/watch.db", timeout=10, isolation_level=None)) as c:
            return [r[0] for r in c.execute(sql)]

    def test_page_and_refusals(self):
        code, page, h = call("GET", "/", headers={})
        self.assertEqual((code, h["Referrer-Policy"], b"<!-- tabs -->" in page, b'<script src="/tabs.js"></script>' in page), (200, "no-referrer", False, bool(BASE)))
        rules = dict(r.strip().split(" ", 1) for r in h["Content-Security-Policy"].split(";"))
        self.assertEqual((rules["default-src"], rules["frame-src"], rules["img-src"], rules["connect-src"]), ("'none'", "https://www.youtube.com", "'self'", "'self'"))
        self.assertEqual("/tabs.js" in rules["script-src"], bool(BASE))
        for path in (b'src="/', b'href="/', b'fetch("/'):
            self.assertNotIn(path, page.replace(b'src="/tabs.js"', b""))
        self.assertEqual(call("GET", "/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("POST", "/api/me", {"add": []}, {})[0], 403)
        self.assertEqual([post("/api/me", bio=1, was="")[0], post("/api/me", bio="no was")[0], post("/api/me", add="abc")[0], post("/api/me")[0], post("/api/nothing")[0], post("/api/mark", video="nope", liked=1)[0], post("/api/me", bio="x" * 70000, was="")[0]], [400, 400, 400, 400, 404, 404, 413])
        if BASE:
            c = http.client.HTTPConnection("localhost", PORT)
            c.request("GET", BASE)
            r = c.getresponse()
            self.assertEqual((r.status, r.headers["Location"]), (308, BASE + "/"))
        self.stop(), self.start(PUBLIC_HOST="watch.example")
        self.assertEqual([call("GET", "/", headers={"Host": h})[0] for h in ("watch.example", "localhost", "other.example")], [200, 403, 403])

    def test_adding_channels(self):
        a, b, c = chan("a"), chan("b"), chan("c")
        SAY["/www.youtube.com/@some.one"] = 200, "text/html", b"x" * 900000 + channel_page(a) + b"y" * 3000000
        SAY["/www.youtube.com/watch?v=abcdefghijk"] = 200, "text/html", f'"channelId":"{chan("other")}" "externalChannelId":"{b}"'.encode()
        self.assertEqual(follow("https://m.youtube.com/@some.one/videos?x=1"), (200, {"id": a, "name": "Name of " + a[-4:]}))
        self.assertEqual(follow("youtu.be/abcdefghijk?t=3")[1]["id"], b)
        self.assertEqual(follow(f" {c} ")[1]["id"], c)
        self.assertEqual({(x["id"], x["picture"]) for x in state()["channels"]}, {(a, 1), (b, 1), (c, 1)})
        self.assertEqual(call("GET", f"/picture/channel/{a}")[1], JPEG)
        self.assertIn(f"/yt3.googleusercontent.com/{a}=s176-c", ASKED)
        for bad in ("some words", "https://evil.example/@some.one", "https://youtube.com.evil.example/@some.one", "youtube.com", "file:///etc/passwd", "http://[", ""):
            self.assertEqual(follow(bad)[0], 422, bad)
        self.assertEqual(follow("@nobody"), (422, {"error": "YouTube has no channel or video at that address."}))
        for page in (b"Sign in to confirm you're not a bot", b"<html>"):   # it may still be a channel
            SAY["/www.youtube.com/@bot.check"] = 200, "text/html", page
            code, reply = follow("@bot.check")
            self.assertTrue(code == 422 and "paste its ID" in reply["error"], reply)
        self.assertEqual({v["channel"] for v in state()["newest"]}, {a, b, c})
        post("/api/unfollow", id=a)
        self.assertNotIn(a, [x["id"] for x in state()["channels"]] + [v["channel"] for v in state()["newest"]])
        before = len(ASKED)
        self.assertEqual(follow(a)[0], 200)   # undo needs nothing from YouTube
        self.assertFalse([p for p in ASKED[before:] if a in p])
        self.assertIn(a, [v["channel"] for v in state()["newest"]])

    def test_a_blocked_page_says_so_and_an_id_still_works(self):
        a = chan("a")
        for said in ((302, "https://consent.youtube.com/m?continue=x", b""), (429, "text/html", b""), (302, "https://evil.example/", b""), (302, "http://www.youtube.com/@x", b"")):
            SAY["/www.youtube.com/@x"], SAY["/consent.youtube.com/"] = said, (200, "text/html", b"Before you continue")
            code, reply = follow("@xy")
            self.assertTrue(code in (422, 503) and "paste its ID" in reply["error"], (said, code, reply))
        self.assertFalse([p for p in ASKED if "evil" in p])
        SAY["/www.youtube.com/channel/"] = 429, "text/html", b""
        self.assertEqual((follow(a)[0], [(c["id"], c["picture"]) for c in state()["channels"]]), (200, [(a, 0)]))
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + chan("none")] = 404, "text/html", b""
        self.assertEqual((follow(chan("none"))[0], len(state()["channels"])), (503, 1))

    def test_a_feed_is_only_text(self):
        a, name = chan("a"), "<script>alert(1)</script>"
        where = "/www.youtube.com/feeds/videos.xml?channel_id=" + a
        SAY[where] = 200, "text/xml", feed(a, name, [("../../../etc", "bad id", "", 1, False), (vid(1), "<img src=x onerror=alert(1)>", "Buy http://shop.example", -5, True)])
        follow(a)
        s = state()
        self.assertEqual((s["channels"][0]["name"], [(v["title"], v["short"]) for v in s["newest"]]), (name, [("<img src=x onerror=alert(1)>", 1)]))
        self.assertLessEqual(s["newest"][0]["at"], time.time())   # never from the future
        for bad in (b'<!DOCTYPE x [<!ENTITY a "b">]><feed/>', b"<feed", b"", b"<feed>" + b"x" * 2**21):
            SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + chan("b")] = 200, "text/xml", bad
            self.assertEqual(follow(chan("b"))[0], 503)

    def test_pictures(self):
        a = chan("a")
        follow(a)
        v = state()["newest"][0]["id"]
        code, data, h = call("GET", f"/picture/video/{v}", headers={})
        self.assertEqual((code, data, h["Content-Type"], h["X-Content-Type-Options"]), (200, JPEG, "image/jpeg", "nosniff"))
        call("GET", f"/picture/video/{v}")
        self.assertEqual(sum(v in p for p in ASKED), 1)   # the second time from memory
        self.assertEqual([call("GET", p)[0] for p in (f"/picture/video/{vid('unknown')}", "/picture/video/..%2f..%2fetc", "/picture/video/http://evil.example")], [404] * 3)
        others = [x["id"] for x in state()["newest"][1:5]]
        for v, said in zip(others, ((200, "text/html", b"<script>"), (200, "image/jpeg", b"<svg onload=alert(1)>"), (200, "image/jpeg", JPEG * 2000), (302, "https://evil.example/x.jpg", b""))):
            SAY[f"/i.ytimg.com/vi/{v}/"] = said
            self.assertEqual(call("GET", f"/picture/video/{v}")[0], 404)

    def test_transcripts_and_pace(self):
        at, id_ = "/www.youtube.com/youtubei/v1/get_panel", "abcdefghij1"
        item = lambda text, stamp: {"macroMarkersPanelItemViewModel": {"item": {"x": [{"transcriptSegmentViewModel": {"simpleText": text, "timestamp": stamp}}]}}}
        head = {"macroMarkersPanelItemViewModel": {"item": {"header": "Chapter 1"}}}
        page = lambda items, times: (200, "application/json", json.dumps({"content": {"contents": items}, "updates": [{"timedSyncDataList": times}]}).encode())
        SAY["/www.youtube.com/"] = 200, "text/html", b'x "INNERTUBE_CLIENT_VERSION":"2.2026.1" x'
        SAY[at] = page([head, item("Hello  there", "0:00"), item("<b>you</b>", "0:06"), item("", "0:09")], [{"videoTimeMs": "0"}, {"videoTimeMs": "80", "endTimeMs": "5920"}, {"videoTimeMs": "6100", "endTimeMs": "6100"}, {"videoTimeMs": "9000", "endTimeMs": "9100"}])
        self.assertEqual(call("GET", "/api/transcript/" + id_)[:2], (200, [[.08, 5.92, "Hello there"], [6.1, 11.1, "<b>you</b>"]]))
        SAY[at] = page([item("One", "0:05"), item("Two", "1:02:03")], [])   # without exact times, the ones that are shown
        self.assertEqual(call("GET", "/api/transcript/abcdefghij2")[1], [[5, 3723, "One"], [3723, 3728, "Two"]])
        SAY[at] = page([item("One", "0:05"), item("Two", "0:20")], [{"videoTimeMs": "5100", "endTimeMs": "9000"}, {"videoTimeMs": "9000", "endTimeMs": "12000"}])
        self.assertEqual(call("GET", "/api/transcript/abcdefghij5")[1], [[5.1, 9, "One"], [20, 25, "Two"]])   # and where they disagree
        self.assertEqual(len(call("GET", "/api/transcript/" + id_)[1]), 2)   # kept
        SAY[at] = page([], [])
        self.assertEqual(call("GET", "/api/transcript/abcdefghij3")[:2], (200, []))
        for bad in ((429, "text/html", b""), (200, "text/html", b"Sign in")):
            SAY[at] = bad
            self.assertEqual(call("GET", "/api/transcript/abcdefghij4")[0], 503)
        self.assertEqual(sum("get_panel" in a for a in ASKED), 6)
        self.assertEqual(state()["pace"], {"on": False, "speed": 3})
        for asked, kept in ((99, 12), (0, 1), (4.26, 4.3)):
            post("/api/pace", on=True, speed=asked)
            self.assertEqual(state()["pace"], {"on": True, "speed": kept})
        for bad in ("fast", None):
            self.assertEqual(post("/api/pace", on=True, speed=bad)[0], 400, bad)
        self.assertEqual(state()["pace"], {"on": True, "speed": 4.3})

    def test_page_notices_an_update(self):
        self.assertEqual(state()["page"], sha256(open("index.html", "rb").read()).hexdigest()[:12])

    def test_new(self):
        self.assertEqual(call("GET", "/api/video/zzzzzzzzzzz")[0], 404)
        follow(chan("a"))
        got = call("GET", "/api/new")[1]
        self.assertEqual(got, sorted(got, key=lambda v: -v["at"]))
        self.assertTrue(got and all(set(v) == {"title", "from", "at", "picture", "open"} for v in got))
        id_ = got[0]["open"][6:]
        self.assertEqual([call("GET", "/api/video/" + id_)[1][k] for k in ("id", "title", "name", "watched")], [id_, got[0]["title"], got[0]["from"], 0])
        post("/api/mark", video=id_, watched=1)
        self.assertNotIn(id_, [v["open"][6:] for v in call("GET", "/api/new")[1]])
        self.assertEqual(call("GET", "/api/video/" + id_)[1]["watched"], 1)

    def test_find(self):
        a, b, stranger, starter = chan("a"), chan("b"), chan("stranger"), next(i for i, c in server.STARTERS.items() if c["name"] == "J. Kenji López-Alt")
        find = lambda q, **more: call("GET", "/api/find?q=" + quote(q), **more)[1]
        titles = lambda q: [v["title"] for v in find(q)]
        names = ("Crème brûlée at home", "Why CREME eggs melt", "100% wool_en \"socks\"", "It\u2019s a back\\slash * [test]", "Rocket 🚀 day", "Nothing in it", "<b>Bold</b> & Ødegård")
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + a] = 200, "text/xml", feed(a, "Café Zoë", [(vid(t), t, "secret words", i + 1, False) for i, t in enumerate(names)])
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + b] = 200, "text/xml", feed(b, "Second", [(vid(i), f"Knitting part {i}", "", i + 1, False) for i in range(12)])
        follow(a), follow(b)
        until(lambda: not state()["loading"])
        self.db(f"UPDATE stories SET what = 'A robot learns to juggle.' WHERE video = '{vid(names[5])}'")
        asked, before = len(ASKED), self.db("SELECT count(*) FROM marks")[0] + self.db("SELECT count(*) FROM places")[0]
        self.assertEqual(find("wool"), [{"title": names[2], "from": "Café Zoë", "kind": "Video", "at": find("wool")[0]["at"], "picture": "picture/video/" + vid(names[2]), "open": "#play/" + vid(names[2])}])
        self.assertAlmostEqual(find("wool")[0]["at"], NOW - 3 * DAY, delta=1)
        self.assertEqual((titles("creme"), titles("why"), titles("CRÈME")), ([names[0], names[1]], [names[1]], [names[0], names[1]]))
        self.assertEqual((titles("home creme"), titles("zoe rocket"), titles("creme rocket"), titles("robot JUGGLE"), titles("secret")), ([names[0]], [names[4]], [], [names[5]], []))   # over title, channel and Claude's words, not the channel's own adverts
        self.assertEqual((find("cafe zoe")[0], len(find("cafe zoe"))), ({"title": "Café Zoë", "from": "You follow it", "kind": "Channel", "at": None, "picture": "picture/channel/" + a, "open": "#channel/" + a}, 8))
        self.assertEqual([(v["from"], v["open"]) for v in find("lopez-alt") if v["kind"] == "Channel"], [("", "#channel/" + starter)])
        for q, title in (("%", 2), ("_", 2), ('"', 2), ("'", 3), ("\u2019", 3), ("it's", 3), ("\\", 3), ("*", 3), ("[", 3), ("🚀", 4), ("<b>", 6), ("&", 6), ("odegard", 6)):
            self.assertIn(names[title], titles(q), q)
            self.assertTrue(all(server.fold(q) in server.fold(v["title"] + v["from"]) for v in find(q)), q)   # it stands for itself, not for anything
        for q in ("", "   ", "\0", "' OR 1=1 --", "%%", "🦑", ".*", "\ud7ff", "x" * 5000):
            self.assertEqual(find(q), [], q)
        self.assertEqual((call("GET", "/api/find")[:2], call("GET", "/api/find?q=%ff%zz")[0]), ((200, []), 200))
        self.assertEqual(titles("  " + "knitting " * 11 + "x" * 50), [])   # still 99 letters long
        self.assertEqual(titles("knitting" + " " * 92 + "nonsense"), titles("knitting"))   # beyond the 100th nothing counts
        self.assertEqual(titles("knitting"), [f"Knitting part {i}" for i in range(8)])   # 8 at most, the newest first
        self.assertEqual((len(ASKED), self.db("SELECT count(*) FROM marks")[0] + self.db("SELECT count(*) FROM places")[0]), (asked, before))   # nothing asked, nothing changed
        for v in find("creme") + find("knitting"):
            self.assertEqual((call("GET", "/api/video/" + v["open"][6:])[1]["title"], call("GET", "/" + v["picture"])[:2]), (v["title"], (200, JPEG)))
        got = call("GET", "/api/channel/" + b)[1]
        self.assertEqual((got["name"], [v["title"] for v in got["videos"]], got["videos"][0]["name"]), ("Second", [f"Knitting part {i}" for i in range(12)], "Second"))
        self.assertEqual([call("GET", "/api/channel/" + c)[0] for c in (starter, stranger, "nonsense")], [200, 404, 404])
        post("/api/mark", video=vid(0), liked=-1), post("/api/mark", video=vid(1), watched=1), post("/api/place", video=vid(2), place=300, length=1000)
        self.assertNotIn("Knitting part 0", titles("knitting"))
        self.db(f"DELETE FROM videos WHERE id IN ('{vid(1)}', '{vid(2)}')")   # as when newer ones took their place
        for n, name in ((1, "Second"), (2, "Second")):
            v = next(v for v in find(f"second knitting part {n}") if v["title"] == f"Knitting part {n}")
            self.assertEqual((v["open"], v["from"], call("GET", "/api/video/" + vid(n))[1]["name"], call("GET", "/" + v["picture"])[0]), ("#play/" + vid(n), name, name, 200))
        self.assertEqual(post("/api/place", video=vid(1), place=100, length=1000), (200, {"watched": 0}))   # and watching it once more keeps its place
        self.assertEqual(call("GET", "/api/find?q=wool", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("GET", "/api/channel/" + b, headers={"Host": "evil.example"})[0], 403)
        self.stop(), self.start(PUBLIC_HOST="watch.example")
        self.assertEqual([call("GET", "/api/find?q=wool", headers={"Host": h})[0] for h in ("watch.example", "localhost")], [200, 403])

    def rpc(self, method, headers=None, able=None, **params):
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {"elicitation": {}} if able is None else able}
        return call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    {"X-HomeOS": "1", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method, **({"Mcp-Name": params["name"]} if "name" in params else {})} if headers is None else headers)[:2]

    def use(self, name, given=None, **more):
        """What a tool gives, or the sentence that says why not."""
        r = self.rpc("tools/call", name=name, arguments=given or {}, **more)[1]["result"]
        return r if r["resultType"] == "input_required" else r["content"][0]["text"] if r["isError"] else json.loads(r["content"][0]["text"])

    def test_tools_that_look(self):
        a, b, use = chan("a"), chan("b"), self.use
        until(lambda: not state()["loading"])
        self.assertEqual(use("following"), {"count": 0, "channels": [], "left_out": 0})
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + a] = 200, "text/xml", feed(a, "Café Zoë", [(vid(i), f"Knitting part {i}", "All about wool. " * 30, i + 1, i == 5) for i in range(9)])
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + b] = 200, "text/xml", feed(b, "Second", [(vid("b", i), f"Boats {i} " + "é" * 180, "ü" * 400, i + 1, False) for i in range(30)])
        follow(a), follow(b)
        post("/api/place", video=vid(2), place=754, length=4000), post("/api/mark", video=vid(3), liked=-1)
        kept = lambda: [self.db(f"SELECT count(*) FROM {t}")[0] for t in ("channels", "marks", "places", "settings", "transcripts")]
        asked, before = len(ASKED), kept()
        listed = self.rpc("tools/list")[1]["result"]["tools"]
        self.assertEqual([(t["name"], t["annotations"]["readOnlyHint"]) for t in listed], [("find", True), ("to_watch", True), ("following", True), ("follow_channel", False)])
        found = use("find", {"words": "zoe"})
        self.assertEqual((found[0], len(found)), ({"title": "Café Zoë", "kind": "Channel", "from": "You follow it", "open": f"{BASE}/#channel/{a}", "id": a}, 8))
        self.assertEqual((found[1]["open"], set(found[1])), (f"{BASE}/#play/{vid(0)}", {"title", "kind", "from", "when", "open"}))
        self.assertEqual(use("find", {"words": "nothing like it"}), [])
        got = use("to_watch")
        self.assertEqual(got["in_the_middle"], [{"title": "Knitting part 2", "channel": "Café Zoë", "stopped_at": "0:12:34", "length": "1:06:40", "about": ("All about wool. " * 30)[:150], "open": f"{BASE}/#play/{vid(2)}"}])
        shown = {v["open"][-11:] for v in got["suggested"]}
        self.assertTrue(shown and shown <= {v["id"] for v in state(12)["best"]} and not shown & {vid(2), vid(3)}, got)
        self.assertEqual(got["left_out"], {"in_the_middle": 0, "suggested": "more on the page"})
        self.assertEqual(use("following"), {"count": 2, "channels": [{"name": "Café Zoë", "open": f"{BASE}/#channel/{a}"}, {"name": "Second", "open": f"{BASE}/#channel/{b}"}], "left_out": 0})
        for name, given, says in (("find", {}, "Missing: words."), ("find", {"words": 1}, "type string"), ("find", {"words": "x" * 101}, "too long"), ("to_watch", {"count": 5}, "There is no 'count'"), ("following", {"x": 1}, "There is no 'x'")):
            self.assertIn(says, use(name, given))
        self.assertEqual((self.rpc("tools/call", name="unfollow", arguments={})[0], self.rpc("tools/list", {})[0], self.rpc("tools/list", {"X-HomeOS": "1", "Host": "evil.example"})[0]), (400, 403, 403))
        self.assertEqual((call("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/x"})[:2], post("/mcp", x="x" * 70000)[0]), ((202, b""), 413))
        self.assertEqual((len(ASKED), kept()), (asked, before))   # nothing asked, nothing changed
        for i in range(12):
            post("/api/place", video=vid("b", i), place=60, length=600)
        size = lambda x: len(json.dumps(x, ensure_ascii=False).encode())
        got = use("to_watch")
        self.assertEqual(len(got["in_the_middle"]) + got["left_out"]["in_the_middle"], 13)
        self.assertLess(size(got), 8192)
        with contextlib.closing(sqlite3.connect(self.dir.name + "/watch.db", timeout=10)) as c:
            c.executemany("INSERT INTO channels (id, name, followed, good, due) VALUES (?, ?, 1, 1, 1e12)", [(chan(f"many {i}"), f"Channel number {i}") for i in range(290)])
            c.commit()
        got = use("following")
        self.assertEqual((got["count"], len(got["channels"]), got["left_out"], got["channels"][0]), (292, 292, 0, "Café Zoë"))
        self.assertLess(size(got), 8192)
        self.db("UPDATE channels SET name = name || ' ' || hex(zeroblob(40)) WHERE name LIKE 'Channel number%'")
        got = use("following")
        self.assertEqual(len(got["channels"]) + got["left_out"], 292)
        self.assertTrue(got["left_out"] and size(got) < 8192)

    def test_the_tool_that_follows(self):
        use, (id_, name) = self.use, next((i, c["name"]) for i, c in server.STARTERS.items() if c["name"] == "J. Kenji López-Alt")
        until(lambda: not state()["loading"])
        followed = lambda: self.db("SELECT id FROM channels WHERE followed")
        given = {"id": next(f for f in use("find", {"words": "lopez-alt"}) if f["kind"] == "Channel")["id"]}
        self.assertEqual(given, {"id": id_})
        asked = len(ASKED)
        for bad in (chan("stranger"), "@some.one", "", "' OR 1=1 --"):
            self.assertIn("doesn't know a channel", use("follow_channel", {"id": bad}))
        self.assertIn("Missing", use("follow_channel"))
        self.assertIn("too long", use("follow_channel", {"id": "https://www.youtube.com/@some.one"}))
        self.assertEqual(self.rpc("tools/call", able={}, name="follow_channel", arguments=given)[0], 400)   # a client that can't ask him
        r = use("follow_channel", given)
        self.assertEqual(r["inputRequests"]["yes"]["params"]["message"], f"Follow the YouTube channel “{name}” in Videos. Its new videos will be listed under Newest, and suggested more often under For you.")
        yes = lambda r, action="accept": {"requestState": r["requestState"], "inputResponses": {"yes": {"action": action}}}
        self.assertEqual((use("follow_channel", given, **yes(r, "decline"))["resultType"], followed()), ("input_required", []))
        other = next(i for i in server.STARTERS if i != id_)
        self.assertEqual((use("follow_channel", {"id": other}, **yes(r))["resultType"], followed()), ("input_required", []))   # a yes is only to what was asked
        self.assertEqual((use("follow_channel", given, **yes(r)), followed()), ({"following": name, "open": f"{BASE}/#channel/{id_}"}, [id_]))
        for again in (yes(r), {}):
            self.assertEqual(use("follow_channel", given, **again), f"{name} is followed already.")
        post("/api/unfollow", id=id_)
        self.assertEqual((use("follow_channel", given, **yes(r))["resultType"], followed()), ("input_required", []))   # that yes was used
        r = use("follow_channel", given)
        post("/api/follow", what=id_)   # meanwhile, on the page
        self.assertEqual((use("follow_channel", given, **yes(r)), followed()), (f"{name} is followed already.", [id_]))
        self.assertEqual(len(ASKED), asked)   # all of it was here already
        with contextlib.closing(sqlite3.connect(self.dir.name + "/watch.db", timeout=10)) as c:
            c.executemany("INSERT INTO channels (id, name, followed, good, due) VALUES (?, ?, 1, 1, 1e12)", [(chan(f"many {i}"), f"Many {i}") for i in range(server.FOLLOWS)])
            c.commit()
        self.assertIn("the most it can follow", use("follow_channel", {"id": other}))

    def test_carrying_on(self):
        follow(chan("a"))
        one, two, three = [v["id"] for v in state()["newest"]][:3]
        pile = lambda: [(v["id"], v["place"]) for v in state()["going"]]
        at = lambda id_, place, length=1000: post("/api/place", video=id_, place=place, length=length)
        self.assertEqual((at(one, 5)[1], pile()), ({"watched": 0}, []))   # only looked at
        at(one, 300.5), at(two, 40)
        self.assertEqual(pile(), [(two, 40), (one, 300.5)])   # the last one first
        at(one, 310), at(two, 3)
        self.assertEqual(pile(), [(one, 310), (two, 40)])   # back at the start by accident keeps the place
        s = state()
        self.assertFalse({one, two} & {v["id"] for v in s["best"]})
        self.assertFalse({one, two} & {v["open"][6:] for v in call("GET", "/api/new")[1]})
        self.assertTrue({one, two} <= {v["id"] for v in s["newest"]})
        self.assertTrue(s["going"][0]["title"] and s["going"][0]["name"] and s["going"][0]["length"] == 1000)
        post("/api/mark", video=two, watched=1)
        self.assertEqual(pile(), [(one, 310)])
        post("/api/mark", video=two, watched=0)
        self.assertEqual(dict(pile())[two], 40)   # undone, with its place
        post("/api/mark", video=two, liked=-1)
        self.assertEqual(pile(), [(one, 310)])
        self.assertEqual((at(one, 940)[1], at(one, 960)[1], pile()), ({"watched": 0}, {"watched": 1}, []))
        self.assertIn(one, [v["id"] for v in state()["gone"]])
        self.assertEqual((at(one, 100)[1], pile()), ({"watched": 0}, [(one, 100)]))   # once more
        self.assertEqual((at(three, 9000, 10000)[1], at(three, 9890, 10000)[1]), ({"watched": 0}, {"watched": 1}))   # a long one, two minutes from its end
        for place, length in ((-1, 10), (5, 0), ("x", 10), (None, 10), (float("nan"), 10), (5, float("inf"))):
            self.assertEqual(at(one, place, length)[0], 400, (place, length))
        self.assertEqual(at("zzzzzzzzzzz", 50)[0], 404)
        post("/api/unfollow", id=chan("a"))
        self.assertEqual((pile(), call("GET", "/api/video/" + one)[0]), ([(one, 100)], 200))   # stays, though the channel is gone

    def test_search(self):
        at, id_, ch = "/www.youtube.com/youtubei/v1/search", "abcdefghij1", chan("someone")
        one = lambda i, **more: {"videoRenderer": {"videoId": i, "title": {"runs": [{"text": "<b>How</b> it"}, {"text": " works"}]}, "ownerText": {"runs": [{"text": "Some One", "navigationEndpoint": {"browseEndpoint": {"browseId": ch}}}]},
                                                    "publishedTimeText": {"simpleText": "Streamed 2 years ago"}, "lengthText": {"simpleText": "35:53"}, **more}}
        SAY["/www.youtube.com/"] = 200, "text/html", b'"INNERTUBE_CLIENT_VERSION":"2.1"'
        SAY[at] = 200, "application/json", json.dumps({"contents": [one(id_), one("../../../etc"), one("abcdefghij2", publishedTimeText=None, lengthText=None), one("abcdefghij3", ownerText={}), {"videoRenderer": {}}, one(id_)]}).encode()
        self.assertEqual(call("GET", "/picture/video/" + id_)[0], 404)
        code, got = call("POST", "/api/search", {"words": " How  it works "})[:2]
        self.assertEqual((code, [(v["id"], v["title"], v["name"], v["channel"], v["long"], v["liked"]) for v in got["videos"]]), (200, [(id_, "<b>How</b> it works", "Some One", ch, "35:53", 0), ("abcdefghij2", "<b>How</b> it works", "Some One", ch, "", 0)]))
        self.assertTrue(abs(time.time() - got["videos"][0]["at"] - 2 * 365.25 * 86400) < 100 and got["videos"][1]["at"] is None)
        self.assertEqual(got["channels"], [])
        self.assertEqual(call("GET", "/picture/video/" + id_)[0], 200)   # what was found can be seen and marked
        post("/api/mark", video=id_, liked=1)
        self.assertEqual([v["liked"] for v in call("POST", "/api/search", {"words": "how it works"})[1]["videos"]], [1, 0])
        self.assertEqual(sum(a.startswith(at) for a in ASKED), 1)   # asked once
        self.assertFalse(any("works" in a for a in ASKED))
        self.assertEqual(call("POST", "/api/search", {"words": "  "})[:2], (200, {"channels": [], "videos": []}))
        who = lambda id_, name, **more: {"channelRenderer": {"channelId": id_, "title": {"simpleText": name}, **more}}
        a = chan("a")
        SAY[at] = 200, "application/json", json.dumps({"contents": [who(a, "<i>A</i>", thumbnail={"thumbnails": [{"url": "//yt3.ggpht.com/small"}, {"url": "//yt3.ggpht.com/face"}]}, subscriberCountText={"simpleText": "@a"}, videoCountText={"simpleText": "2M subscribers"}),
            who("../../../etc", "Bad"), who(ch, ""), who(ch, "Some One", thumbnail={"thumbnails": [{"url": "http://127.0.0.1/x"}]}), who(a, "Again"), one(id_)]}).encode()
        SAY["/yt3.ggpht.com/face"] = 200, "image/jpeg", b"\xff\xd8\xffface"
        self.assertEqual(call("GET", "/picture/channel/" + a)[0], 404)
        got = call("POST", "/api/search", {"words": "a"})[1]
        self.assertEqual([(c["id"], c["size"]) for c in got["channels"]], [(a, "2M subscribers"), (ch, "")])
        self.assertEqual(len(got["videos"]), 1)
        self.assertEqual([call("GET", "/picture/channel/" + i)[0] for i in (a, ch)], [200, 404])   # its picture, but only from YouTube's hosts
        SAY.pop("/www.youtube.com/")
        self.assertEqual(follow(a)[0], 200)
        self.assertIn(a, [c["id"] for c in state()["channels"]])
        SAY[at] = 429, "text/html", b""
        self.assertEqual(call("POST", "/api/search", {"words": "other"})[0], 503)

    def test_comments(self):
        at, first, id_ = "/www.youtube.com/youtubei/v1/next", "tokentokentoken1", "abcdefghij1"
        SAY["/www.youtube.com/"] = 200, "text/html", b'"INNERTUBE_CLIENT_VERSION":"2.1"'
        said = lambda key, text, **more: {"commentEntityPayload": {"key": key, "properties": {"content": {"content": text}, "publishedTime": "7 years ago"}, "author": {"displayName": "@who", "isCreator": key == "k2"}, "toolbar": {"likeCountNotliked": "78K", "replyCount": "3"}, **more}}
        thread = lambda key, **more: {"commentThreadRenderer": {"commentViewModel": {"commentViewModel": {"commentKey": key, **more}}, "replies": {"x": {"token": "repliesreplies" + key}}}}
        SAY[at] = 200, "application/json", json.dumps({
            "contents": [{"itemSectionRenderer": {"sectionIdentifier": "other", "x": {"token": "wrongwrongwrong"}}}, {"itemSectionRenderer": {"sectionIdentifier": "comment-item-section", "x": {"token": first}}}],
            "a": {"continuationItems": [{"commentsHeaderRenderer": {"countText": {"runs": [{"text": "2,464"}, {"text": " Comments"}]}}}]},
            "b": {"continuationItems": [thread("k2", pinnedText={"x": 1}), thread("k1"), thread("gone"), {"commentViewModel": {"commentKey": "k3"}}, {"continuationItemRenderer": {"x": {"token": "nextnextnextnext"}}}]},
            "c": [said("k1", "<b>One</b>\n3:21"), said("k2", "Two"), said("k3", "A reply"), said("k4", "Not listed")]}).encode()
        ask = lambda **q: call("POST", "/api/comments", q)
        code, got = ask(video=id_)[:2]
        self.assertEqual((code, got["count"], got["more"], [(c["text"], c["creator"], c["pinned"], c["more"]) for c in got["comments"]]), (200, "2,464", "nextnextnextnext",
            [("Two", True, True, "repliesrepliesk2"), ("<b>One</b>\n3:21", False, False, "repliesrepliesk1"), ("A reply", False, False, None)]))
        self.assertEqual({k: got["comments"][0][k] for k in ("name", "likes", "replies", "ago")}, {"name": "@who", "likes": "78K", "replies": "3", "ago": "7 years ago"})
        ask(video=id_)
        self.assertEqual(sum(a.startswith(at) for a in ASKED), 2)   # the page and its comments, then kept for a while
        self.assertEqual(ask(video=id_, more="nextnextnextnext")[0], 200)
        self.assertEqual(sum(a.startswith(at) for a in ASKED), 3)
        self.assertEqual([ask(video=v, more=m)[0] for v, m in (("nope", None), (id_, "short"), (id_, "a b" * 9), (id_, 5), (id_, ["x" * 20]))], [400] * 5)
        SAY[at] = 200, "application/json", b"{}"
        self.assertEqual(ask(video="abcdefghij2")[1], {"count": "", "comments": [], "more": None})   # turned off
        SAY[at] = 429, "text/html", b""
        self.assertEqual(ask(video="abcdefghij3")[0], 503)

    def test_sponsored_parts(self):
        id_ = "abcdefghij1"
        at = "/sponsor.ajay.app/api/skipSegments/" + sha256(id_.encode()).hexdigest()[:4]
        part = lambda a, b, votes=0, category="sponsor": {"category": category, "actionType": "skip", "segment": [a, b], "votes": votes}
        SAY[at] = 200, "application/json", json.dumps([{"videoID": "another4242", "segments": [part(1, 99)]},
            {"videoID": id_, "segments": [part(60.5, 90), part(85, 100), part(5, 5.2), part(200, 220, -1), part(300, 320, 3, "intro"), part(10, 20, 4)]}]).encode()
        self.assertEqual(call("GET", "/api/sponsored/" + id_)[:2], (200, [[10, 20], [60.5, 100]]))
        call("GET", "/api/sponsored/" + id_)
        asked = [a for a in ASKED if "sponsor" in a]
        self.assertEqual((len(asked), any(id_ in a for a in asked)), (1, False))   # kept for a while, and never named
        self.assertEqual(call("GET", "/api/sponsored/abcdefghij2")[:2], (200, []))
        SAY["/sponsor.ajay.app/"] = 500, "text/html", b""
        self.assertEqual([call("GET", "/api/sponsored/" + i)[0] for i in ("abcdefghij3", "nope")], [503, 404])

    def test_keeps_up_gently_and_survives_without_youtube(self):
        a = chan("a")
        follow(a)
        until(lambda: state()["loading"] == 0)
        feeds = [p for p in ASKED if "videos.xml" in p]
        self.assertEqual(len(feeds), len(set(feeds)))   # nobody is asked twice within the hour
        waits = sorted(float(w) for w in self.db(f"SELECT (due - {time.time()}) / 3600 FROM channels WHERE starter"))
        self.assertTrue(10 < waits[0] < waits[-1] < 16 and waits[-1] - waits[0] > 1, waits)
        self.stop()
        SAY["/"] = 503, "text/html", b""
        self.db("UPDATE channels SET due = 0"), ASKED.clear()
        self.start()
        until(lambda: state()["away"])
        s = state()
        self.assertEqual((len(s["channels"]), len(s["newest"])), (1, 5))   # all still there
        self.assertAlmostEqual(s["away"]["since"], time.time(), delta=60)
        time.sleep(1)
        self.assertLess(len(ASKED), 12)   # slower after each failure
        self.assertGreater(float(self.db(f"SELECT due - {time.time()} FROM channels WHERE id = '{a}'")[0]), 300)

    def test_follow_while_youtube_fails_now_and_then(self):
        until(lambda: state()["loading"] == 0)
        a, b, c, no = chan("a"), chan("b"), chan("c"), (503, "text/html", b"")
        where = "/www.youtube.com/feeds/videos.xml?channel_id="
        SAY[where + a] = [no, no, no, no]
        self.assertEqual(follow(a), (200, {"id": a, "name": "Late"}))   # the fifth time it works
        SAY["/www.youtube.com/"] = 200, "text/html", b'"INNERTUBE_CLIENT_VERSION":"2.1"'
        SAY["/www.youtube.com/youtubei/v1/search"] = 200, "application/json", json.dumps({"contents": [{"channelRenderer": {"channelId": b, "title": {"simpleText": "Bee"}}}]}).encode()
        call("POST", "/api/search", {"words": "bee"})
        SAY[where + b] = SAY[where + c] = no
        ASKED.clear()
        self.assertEqual(follow(b), (200, {"id": b, "name": "Bee", "waiting": 1}))
        self.assertEqual(sum(p.startswith(where) for p in ASKED), 5)
        self.assertEqual([(x["name"], bool(x["good"])) for x in state()["channels"]], [("Bee", False), ("Late", True)])
        self.assertTrue(30 < float(self.db(f"SELECT due - {time.time()} FROM channels WHERE id = '{b}'")[0]) < 300)   # tried again soon
        self.assertEqual(follow(c)[0], 503)   # nothing shows that this one exists
        SAY.pop(where + b), SAY.pop("/www.youtube.com/")
        self.db(f"UPDATE channels SET due = 0 WHERE id = '{b}'")
        until(lambda: all(x["good"] for x in state()["channels"]))
        self.assertIn("Name of " + b[-4:], [v["name"] for v in state()["newest"]])

    def test_missing_channels_are_not_youtube_being_away(self):
        until(lambda: state()["loading"] == 0)
        for n in range(4):
            SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + chan(f"gone{n}")] = 404, "text/html", b""
            self.assertEqual(follow(chan(f"gone{n}"))[0], 503)
        self.assertIsNone(state()["away"])

    def test_a_full_disk_doesnt_hammer_youtube(self):
        until(lambda: state()["loading"] == 0)
        self.stop()
        some = self.db("SELECT id FROM channels ORDER BY id LIMIT 2")
        self.db(f"UPDATE channels SET due = 0 WHERE id = '{some[0]}'")
        self.db("CREATE TRIGGER full BEFORE UPDATE ON channels WHEN new.good != old.good BEGIN SELECT raise(ABORT, 'database or disk is full'); END"), ASKED.clear()
        self.start()   # read, but the result can't be saved
        until(lambda: ASKED)
        self.db(f"UPDATE channels SET due = 0 WHERE id = '{some[1]}'")
        until(lambda: len(ASKED) > 1)   # the others still get their turn
        time.sleep(1)
        self.assertEqual([p.split("=")[1] for p in ASKED], some)
        self.stop()
        self.db("DROP TRIGGER full"), self.db("UPDATE channels SET due = 0"), ASKED.clear()
        self.db("CREATE TRIGGER full BEFORE UPDATE OF due ON channels BEGIN SELECT raise(ABORT, 'database or disk is full'); END")
        self.start()   # nothing can be saved at all
        time.sleep(1)
        self.assertEqual(ASKED, [])

    def test_about_me_from_two_places(self):
        me = lambda **q: post("/api/me", **q)[1]
        self.assertEqual(me(bio="Long, from the laptop", was="")["bio"], "Long, from the laptop")
        self.assertEqual(me(add=["sailing"]), {"bio": "Long, from the laptop", "interests": ["sailing"]})   # an old page adds one
        self.assertEqual(me(bio="Short, from the phone", was="")["bio"], "Long, from the laptop")   # and can't replace what it never saw
        self.assertEqual(me(bio="Short", was="Long, from the laptop")["bio"], "Short")
        me(add=["Chess"])
        self.assertEqual(me(remove="chess"), {"bio": "Short", "interests": ["sailing"]})
        self.assertEqual((post("/api/me", add=[f"i{n}" for n in range(60)])[0], state()["me"]["interests"]), (422, ["sailing"]))

    def test_old_things_go(self):
        a = chan("a")
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + a] = 200, "text/xml", feed(a, "A", [(vid(i), f"T{i}", "", i, False) for i in range(60)])
        follow(a)
        self.assertEqual([v["title"] for v in state(500)["newest"]], [f"T{i}" for i in range(40)])
        post("/api/mark", video=vid(3), liked=-1)
        post("/api/unfollow", id=a)
        self.stop()
        self.db("UPDATE channels SET since = 1")
        self.start()
        time.sleep(0.5)
        self.assertEqual(self.db(f"SELECT count(*) FROM videos WHERE channel = '{a}' UNION ALL SELECT count(*) FROM marks"), [0, 1])
        follow(a)
        self.assertNotIn(vid(3), [v["id"] for v in state(500)["best"]])   # a refused one stays refused

    def test_taste_test(self):
        until(lambda: state()["loading"] == 0)
        post("/api/me", bio="I love gardening", was=""), post("/api/me", add=["Chess", "chess", " sailing  boats ", "Falconry"])
        self.assertEqual(state()["unmatched"], ["Falconry"])
        post("/api/me", remove="falconry")
        self.assertEqual(state()["me"], {"bio": "I love gardening", "interests": ["chess", "sailing boats"]})
        self.assertEqual(post("/api/taste/start")[0], 200)
        cards = state()["taste"]
        self.assertEqual((len(cards), len({c["channel"] for c in cards})), (20, 20))
        dealt = {s for c in cards for s in server.subjects(c["channel"])}
        self.assertTrue({"chess", "sailing", "gardening"} <= dealt and len(dealt) > 15, dealt)
        self.assertEqual(post("/api/taste/answer", video=vid("an older test"), answer="like")[0], 409)
        self.assertFalse(any(c["answer"] for c in state()["taste"]))
        for i, c in enumerate(cards):
            if i == 10:   # left half-way, and the server restarted
                self.stop(), self.start()
                self.assertEqual([bool(c["answer"]) for c in state()["taste"]], [True] * 10 + [False] * 10)
                self.assertIsNone(state()["lesson"])
            about = server.subjects(c["channel"])
            post("/api/taste/answer", video=c["id"], answer="like" if "chess" in about else "no" if "gardening" in about else "skip")
        s = state()
        chess = next(c for c in cards if "chess" in server.subjects(c["channel"]))
        self.assertEqual(s["lesson"], {"said": ["You liked 1 of 20, and 1 was not for you.", "You'll see more about chess.", "You'll see less about gardening."], "offer": [{"id": chess["channel"], "name": chess["name"]}]})
        follow(chess["channel"])
        self.assertEqual(state()["lesson"]["offer"], [])
        self.assertEqual((post("/api/taste/answer", video=cards[0]["id"], answer="maybe")[0], post("/api/taste/answer", answer="like")[0]), (400, 400))
        post("/api/taste/start")   # again: other videos than those judged
        judged = {c["id"] for c in cards if server.subjects(c["channel"])[0] in ("chess", "gardening")}
        self.assertFalse(judged & {c["id"] for c in state()["taste"]})

    def test_like_refuse_watched_and_undo(self):
        a = chan("a")
        follow(a)
        ids = lambda: [v["id"] for v in state()["best"] if v["channel"] == a]
        one, two, three = ids()[:3]
        post("/api/mark", video=one, liked=-1), post("/api/mark", video=two, watched=1), post("/api/mark", video=three, liked=1)
        self.assertEqual((one in ids(), two in ids(), three in ids()), (False, False, True))
        self.assertEqual({v["id"]: (v["liked"], v["watched"]) for v in state()["newest"]}[one], (-1, 0))   # Newest shows all
        self.assertEqual({(v["id"], v["liked"], v["watched"]) for v in state()["gone"]}, {(one, -1, 0), (two, 0, 1)})   # the way back
        post("/api/mark", video=one, liked=0)
        self.assertIn(one, ids())
        self.assertEqual(post("/api/mark", video=one, liked=5)[0], 400)


A, B, C = "channel-a", "channel-b", "channel-c"


def video(title, channel=A, age=1.0, about="", short=0):
    return {"id": title, "channel": channel, "name": channel.title(), "title": title, "about": about, "at": NOW - age * DAY, "short": short}


def marked(title, liked=0, watched=0, channel="elsewhere"):
    return {"video": title, "channel": channel, "title": title, "liked": liked, "watched": watched}


def ranked(videos, interests=(), bio="", marks=(), followed=(A, B, C), count=50):
    return server.rank(videos, {"bio": bio, "interests": list(interests)}, list(marks), set(followed), NOW, count)


titles = lambda found: [v["title"] for v in found]


@unittest.skipUnless(importlib.util.find_spec("anthropic"), "needs the anthropic library, see Dockerfile")
class Picking(Running):
    """Only the tests here, on a server that has a key. The stand-in answers, so it costs nothing."""
    def setUp(self):
        Claude.asked, Claude.say = [], lambda q: self.topics(q) if "The topics:" in q["messages"][0]["content"] else said({"number": 0, "text": "About <b>nought</b>"}, {"number": 1, "text": ""}, {"number": 999, "text": "Not there"}) if "or else its description:" in q["messages"][0]["content"] else said(3, 1, 3, 999, -1)
        self.claude = Service(PORT + 4, f"http://127.0.0.1:{PORT + 2}", "watch")
        super().setUp()

    def start(self, **env):
        super().start(**{**self.claude.env, "CLAUDE_QUIET": "0.3", **env})

    @staticmethod
    def topics(q):
        """Everything is about space, but the second is left out and the third gets a topic that isn't there."""
        listed = [l for l in q["messages"][0]["content"].split("start of its description:\n")[1].split("\n")]
        return said(*[{"number": n, "topic": "Nonsense" if n == 2 else "Space"} for n in range(len(listed)) if n != 1], {"number": 999, "topic": "Music"})

    def test_sorts_by_topic(self):
        self.ready()
        a = chan("a")
        SAY["/www.youtube.com/feeds/videos.xml?channel_id=" + a] = 200, "text/xml", feed(a, "A", [(vid(i), f"T{i}", "", i, False) for i in range(5)])
        follow(a)
        asked = lambda: [q for _, _, q in Claude.asked if "The topics:" in q["messages"][0]["content"]]
        until(lambda: not state()["sorting"]["left"])
        self.assertEqual({q["model"] for q in asked()}, {"claude-haiku-5-5"})
        self.assertEqual(asked()[0]["output_config"]["format"]["schema"]["properties"]["list"]["items"]["properties"]["topic"]["enum"], list(server.GROUPS))
        self.assertTrue(all(len(q["messages"][0]["content"].split("start of its description:\n")[1].split("\n")) <= 100 for q in asked()))
        s, about = state(500), lambda topic, count=500: call("GET", f"/api/state?count={count}&topic={quote(topic)}")[1]
        self.assertEqual({v["topic"] for v in s["newest"]} - {"Space", "Other"}, set())
        many, newest = dict(s["topics"]["best"]), dict(s["topics"]["newest"])
        self.assertEqual((set(many), sum(newest.values()), many["Other"]), ({"Space", "Other"}, 5, self.db("SELECT count(*) FROM topics WHERE topic = 'Other'")[0]))
        for topic in ("Space", "Other"):
            got = about(topic)
            self.assertEqual((got["topic"], len(got["best"]), len({v["id"] for v in got["best"]}), {v["topic"] for v in got["best"]}, len(got["newest"])), (topic, min(500, many[topic]), min(500, many[topic]), {topic}, newest.get(topic, 0)))   # all there is, also from channels he doesn't follow
            self.assertEqual(got["topics"], s["topics"])
        self.assertEqual((len(about("Space", 3)["best"]), about("Space", 3)["more"]["best"], about("' OR 1=1")["best"], about("' OR 1=1")["newest"]), (3, True, [], []))
        few = {part: dict(s["few"][part]) for part in ("best", "newest")}
        self.assertEqual({part: {t: len(v) for t, v in some.items()} for part, some in few.items()}, {"best": {t: min(4, n) for t, n in many.items()}, "newest": {t: min(4, n) for t, n in newest.items()}})
        for topic in ("Space", "Other"):   # the same ones that its own list begins with
            self.assertEqual([[v["id"] for v in few[p].get(topic, [])] for p in few], [[v["id"] for v in about(topic)[p][:4]] for p in few])
        self.assertEqual((s["few"]["best"][0][0], about("Space")["few"]), (s["best"][0]["topic"], None))
        gone = about("Space")["best"][0]["id"]
        post("/api/mark", video=gone, liked=-1)
        got = about("Space")
        self.assertEqual((gone in [v["id"] for v in got["best"]], dict(got["topics"]["best"])["Space"]), (False, many["Space"] - 1))
        times = len(asked())
        time.sleep(1), state()
        self.assertEqual(len(asked()), times)   # each once
        self.db(f"DELETE FROM topics WHERE video = '{vid(0)}'"), self.db(f"UPDATE topics SET topic = 'An old one' WHERE video = '{vid(1)}'")
        self.assertEqual(state()["sorting"], {"left": 2, "trouble": ""})
        self.assertEqual((state()["few"]["newest"][-1][0], {v["id"] for v in about("Not sorted yet")["newest"]}, dict(state()["topics"]["newest"])["Not sorted yet"]), ("Not sorted yet", {vid(0), vid(1)}, 2))   # still to be found
        self.claude.key(False)
        until(lambda: state()["sorting"] == {"left": 2, "trouble": "nokey"})
        self.assertTrue(about("Space")["best"])   # what is sorted stays so
        self.claude.key()
        until(lambda: not state()["sorting"]["left"])

    def test_sorting_says_why_it_stopped(self):
        self.stop(), self.db("DELETE FROM settings WHERE name = 'spent'")
        Claude.say = lambda q: refusal(529, "overloaded_error")
        self.start()
        self.ready()
        until(lambda: state()["sorting"]["trouble"] == "busy")
        self.assertTrue(state()["sorting"]["left"] and state()["topics"] == {"best": [], "newest": []} and state()["few"] is None and state()["best"] == [])
        self.stop()
        today = f"{datetime.now(timezone.utc):%F}"
        self.db("INSERT OR REPLACE INTO settings VALUES ('spent', '" + json.dumps({"day": today, "times": {"pick": 5, "tell": 12, "sort": 40}}) + "')")
        Claude.asked = []
        self.start()
        self.ready()
        self.assertEqual((state()["sorting"]["trouble"], Claude.asked), ("today", []))
        self.db("UPDATE settings SET value = '" + json.dumps({"day": today, "times": {"pick": 5, "tell": 12}}) + "' WHERE name = 'spent'")   # as an older version kept it
        Claude.say = self.topics
        until(lambda: not state()["sorting"]["left"])

    def ready(self):
        until(lambda: not state()["loading"])

    def test_picks_and_says_what_they_are(self):
        self.ready()
        first = self.db("SELECT id FROM videos ORDER BY at DESC")[0]
        post("/api/mark", video=first, liked=-1)
        post("/api/me", bio="I build bridges", was="")
        SAY["/www.youtube.com/"] = 200, "text/html", b'"INNERTUBE_CLIENT_VERSION":"2.1"'
        SAY["/www.youtube.com/youtubei/"] = 200, "application/json", json.dumps({"transcriptSegmentViewModel": {"simpleText": "hello bridge " * 40, "timestamp": "0:00"}}).encode()
        asked = lambda what: [q["messages"][0]["content"] for _, _, q in Claude.asked if what in q["messages"][0]["content"]]
        until(lambda: state()["claude"]["at"] and any("I build bridges" in a for a in asked("Pick up to")))
        time.sleep(1)
        path, headers, q = Claude.asked[0]
        self.assertEqual((path.split("?")[0], q["output_config"]["effort"], q["max_tokens"]), ("/v1/messages", "low", 8000))
        until(lambda: asked("or else its description:"))
        self.assertEqual({("Pick up to" in q["messages"][0]["content"], q["model"]) for _, _, q in Claude.asked}, {(True, "claude-opus-5-6"), (False, "claude-haiku-5-5")})
        self.assertIn("sk-ant-test", " ".join(headers.values()))
        listed = [l for l in asked("Pick up to")[-1].split("\n") if l.split(".")[0].isdigit()]
        self.assertTrue(200 < len(listed) <= 300, len(listed))
        now = state()
        self.assertTrue(all(listed[n].startswith(f"{n}. {v['title']} | ") for n, v in zip((3, 1), now["best"])))
        self.assertNotIn(first, [v["id"] for v in now["best"]])
        until(lambda: state()["claude"]["spent"] == round(sum(10000 * 4e-6 + 2000 * 20e-6 if q["model"] == "claude-opus-5-6" else 10000 * .1e-6 + 2000 * .5e-6 for _, _, q in Claude.asked), 2))
        gone = now["best"][0]["id"]   # refused, it goes at once, without asking anyone
        post("/api/mark", video=gone, liked=-1)
        self.assertNotIn(gone, [v["id"] for v in state()["best"]])
        until(lambda: state() and any(v["what"] == "About <b>nought</b>" for v in state()["best"]))   # what they are, once each
        self.assertIn(" | Said: hello bridge", asked("or else its description:")[0])
        told = [l.split(". ", 1)[1] for a in asked("or else its description:") for l in a.split("\n") if l.split(".")[0].isdigit()]
        self.assertEqual(len(told), len(set(told)))
        for i in range(30):
            post("/api/me", add=[f"thing {i}"])
            time.sleep(0.9), state()
            if len(asked("Pick up to")) >= 5 and i > 8:
                break
        for i in range(3):
            post("/api/me", add=[f"more {i}"])
            time.sleep(1.5), state()
        self.assertEqual(len(asked("Pick up to")), 5)   # a day's most
        self.assertLessEqual(len(asked("or else its description:")), 12)
        times = len(asked("Pick up to"))
        self.claude.key(False), self.stop(), self.start()   # without the key it is as before
        self.assertEqual((state()["claude"], [v["what"] for v in state()["best"] if v["what"]], len(asked("Pick up to"))), (None, [], times))

    def test_long_words(self):
        long, server.transcript = server.transcript, lambda id_: [[0, 0, "日本語の字幕です" * 5]] * 2000
        db, server.db = server.db, lambda *a: [1]
        try:
            self.assertTrue(4000 < len(server.said_in({"id": "x", "long": ""})) < 4300)
        finally:
            server.transcript, server.db = long, db

    def test_never_past_the_money(self):
        self.stop(), self.claude.had(4.999), self.start()
        self.ready()
        follow(chan("a"))
        post("/api/me", bio="I build bridges", was="")
        until(lambda: state()["claude"]["trouble"] == "money")
        time.sleep(1)
        self.assertEqual((Claude.asked, state()["claude"]["spent"], bool(state()["best"])), ([], 5, True))
        self.assertEqual({v["what"] for v in state()["best"]}, {None})
        self.stop(), self.claude.had(4.9), self.start()   # too little for picking, enough for saying what they are
        until(lambda: state() and Claude.asked)
        time.sleep(1), state()
        self.assertEqual({q["model"] for _, _, q in Claude.asked}, {"claude-haiku-5-5"})

    def test_when_it_goes_wrong(self):
        self.ready()
        follow(chan("a"))
        for say, trouble, free in ((lambda q: refusal(401, "authentication_error"), "key", True), (lambda q: refusal(402, "billing_error"), "credit", True), (lambda q: refusal(529, "overloaded_error"), "busy", True),
                                   (lambda q: refusal(400, "invalid_request_error"), "refused", True), (lambda q: said(stop="schema_enforcement_failed"), "unfinished", False), (lambda q: (0, 0), "away", False)):
            self.stop(), self.db("DELETE FROM settings WHERE name = 'spent'"), self.claude.had(0)
            Claude.asked, Claude.say = [], say
            self.start()
            until(lambda: state()["claude"]["trouble"])
            time.sleep(0.8)   # and it isn't asked again right away
            now = state()
            self.assertEqual((now["claude"]["trouble"], len(Claude.asked), self.claude.about()["spent"] == 0, bool(now["best"])), (trouble, 1, free, True))
        Claude.say = lambda q: said(0)
        self.claude.key()   # a new key is used at once
        until(lambda: not state()["claude"]["trouble"] and len(Claude.asked) > 1)


for name in [n for n in dir(Running) if n.startswith("test_")]:
    setattr(Picking, name, None)   # those ran already


class Ranking(unittest.TestCase):
    PLAIN = [video(f"{w} report", (A, B, C)[i % 3], 1 + i / 4) for i, w in enumerate("Tax Shoe Weather Banana Paint Carpet Tulip Bridge Salad Dentist Window Pencil Harbour Lemon Statue Tunnel Violin Pillow Cactus Ladder".split())]

    def test_words(self):
        same = lambda a, b: self.assertEqual(list(server.words(a)), list(server.words(b)))
        for a, b in (("Sailing", "sail"), ("boats", "BOAT"), ("biking", "bike"), ("running", "runs"), ("hobbies", "hobby"), ("cycling", "cycle"), ("watches", "watches")):
            same(a, b)
        same("movies", "movie"), same("cookies", "cookie")
        self.assertFalse(server.words("Training rides").keys() & server.words("trains").keys())
        self.assertNotEqual(list(server.words("wine")), list(server.words("win")))
        self.assertEqual(list(server.words("Why I don't make THE best video of 2026")), [])

    def test_what_he_wrote_comes_first(self):
        old = video("Sailing round Iceland", B, 20)
        for said in ({"interests": ["sailing"]}, {"bio": "I sail at weekends."}):
            best = ranked(self.PLAIN + [old], **said)
            self.assertEqual(best[0]["title"], old["title"])
        self.assertEqual(ranked(self.PLAIN + [old], ["sailing"])[0]["reason"], "Because you follow Channel-B · Matches: sailing")
        self.assertNotEqual(ranked(self.PLAIN + [old])[0]["title"], old["title"])
        self.assertNotEqual(ranked(self.PLAIN + [old], bio="I like tea. I don't like sailing.")[0]["title"], old["title"])
        self.assertNotIn("Matches", ranked([video("Machine shop tour", A)], ["machine learning"])[0]["reason"])   # half an interest is none

    STARTERS = [video(f"Upload {i}", id_) | {"id": id_, "name": c["name"]} for i, (id_, c) in enumerate(server.STARTERS.items())]

    def test_everyday_words_find_the_starter_channels(self):
        for said, name in {"Space travel": "PBS Space Time", "Baking bread": "Tasting History with Max Miller", "Soccer": "Tifo Football", "Computer science": "Jeff Geerling", "Personal finance": "Economics Explained",
                           "Ancient Rome": "Fall of Civilizations", "Investing": "Economics Explained", "Movies": "Thomas Flight", "Tech": "Marques Brownlee", "Bikes": "Global Cycling Network", "Food": "J. Kenji López-Alt",
                           "Trains": "Wendover Productions", "Machine learning": "Fireship", "Photos": "PetaPixel"}.items():
            found = {v["name"]: v["reason"] for v in ranked(self.STARTERS, [said], followed=())}
            self.assertIn(name, found, said)
            self.assertTrue(all(r.startswith("Matches: ") for r in found.values()), found)
        self.assertEqual({v["reason"] for v in ranked(self.STARTERS, ["Personal finance"], followed=())}, {"Matches: finance"})   # only what is true
        self.assertEqual(ranked([video("These pros' training rides", next(iter(server.STARTERS)))], ["Trains"], followed=()), [])

    def test_ordinary_words_in_the_bio_find_nothing(self):
        videos = [video(t, next(iter(server.STARTERS))) for t in ("A small boat cockpit", "All hands up", "Learn how to count", "Play this", "Home tour", "Good stories")]
        for bio in ("I like small businesses and people who make things by hand", "I used to play piano", "I'd like to learn more at home", "I like good stories"):
            self.assertEqual(ranked(videos, bio=bio, followed=()), [], bio)
        found = {v["name"] for v in ranked(self.STARTERS, bio="I'm a nurse who likes gardening, baking and history.", followed=())}
        self.assertEqual(found, {"Epic Gardening", "Fall of Civilizations", "Tasting History with Max Miller", "J. Kenji López-Alt"} & found)
        self.assertTrue({"Epic Gardening", "Fall of Civilizations", "Tasting History with Max Miller"} <= found, found)

    def test_many_channels_stay_quick(self):
        server.add_starters()
        try:
            for c in range(300):
                server.db("INSERT INTO channels (id, name, followed) VALUES (?, ?, 1)", f"many{c}", f"Many {c}")
                with server.DB:
                    server.DB.execute("BEGIN")
                    server.DB.executemany("INSERT INTO videos VALUES (?, ?, ?, '', ?, 0)", [(f"{c}-{i}", f"many{c}", f"Video {c} {i}", NOW - i * DAY) for i in range(40)])
            server.state(48)
            missed = server.telling.cache_info().misses
            self.assertEqual(len(server.state(48)["best"]), 48)
            self.assertEqual(server.telling.cache_info().misses, missed)   # no words worked out again
            before = time.time()
            self.assertEqual([len(server.find(q)) for q in ("video", "many 7", "e", "nothing at all")], [8, 8, 8, 0])
            self.assertLess(time.time() - before, 2)   # among 12,000 videos, four times
            videos = server.candidates()
            self.assertTrue(len(videos) <= server.CHOICE and len({v["channel"] for v in videos}) == 300)
        finally:
            server.db("DELETE FROM channels"), server.db("DELETE FROM videos")

    def test_learns_from_likes_and_refusals(self):
        rockets, knitting = video("Rocket engine explained", A, 6), video("Knitting a jumper", B, 5)
        place = lambda marks: titles(ranked(self.PLAIN + [rockets, knitting], marks=marks))
        self.assertLess(place([]).index(knitting["title"]), place([]).index(rockets["title"]))
        likes = [marked("Huge rocket engine test", 1), marked("Rocket landing", 1)]
        self.assertEqual(place(likes)[0], rockets["title"])
        self.assertIn("You liked others about: rocket", {v["title"]: v["reason"] for v in ranked([rockets], marks=likes)}[rockets["title"]])
        self.assertEqual(place([marked("Knitting socks", -1), marked("Easy knitting", -1)])[-1], knitting["title"])

    def test_learns_about_channels(self):
        videos = [video("One", A), video("Two", B)]
        self.assertEqual(titles(ranked(videos, marks=[marked("Xyz", 1, channel=B)])), ["Two", "One"])
        self.assertEqual(titles(ranked(videos, marks=[marked("Xyz", -1, channel=B)])), ["One", "Two"])

    def test_done_ones_never_come_back(self):
        self.assertEqual(titles(ranked([video("One"), video("Two"), video("Three")], marks=[marked("One", -1, channel=A), marked("Two", 1, 1, channel=A)])), ["Three"])
        only = ranked([video("Three")], marks=[marked("Three", 1, channel=A)])
        self.assertEqual(only[0]["reason"], "Because you follow Channel-A · You liked this one")   # and it doesn't praise itself

    def test_one_channel_doesnt_swamp(self):
        videos = [video(f"Sailing part {i}", A, i / 10) for i in range(30)] + [video(f"Thing {i}", c, i) for c in (B, C) for i in range(10)]
        first = [v["channel"] for v in ranked(videos, ["sailing"], count=12)]
        self.assertLessEqual(first.count(A), 8)
        self.assertTrue({B, C} <= set(first))

    def test_fresh_first_but_not_only(self):
        self.assertEqual(titles(ranked([video("Old", A, 30), video("New", B, 0)])), ["New", "Old"])
        self.assertEqual(ranked([video("Sailing home", A, 200), video("New", B, 0)], ["sailing"])[0]["title"], "Sailing home")

    def test_new_channels_only_when_they_fit(self):
        videos = self.PLAIN + [video("Sailing home", "x"), video("Cat", "y"), video("Dog", "z", about="We went sailing once")]
        found = {v["title"]: v for v in ranked(videos, ["sailing"])}
        self.assertEqual((found["Sailing home"]["new"], found["Sailing home"]["reason"], "Cat" in found, "Dog" in found), (True, "Matches: sailing", False, False))
        self.assertEqual(ranked([video("Cat", "y")], followed=()), [])
        weak = self.PLAIN + [video(f"Sail {i}", "x", 90) for i in range(3)]   # a place is kept for them among stronger ones
        self.assertEqual([v["new"] for v in ranked(weak, marks=[marked("Sail away", 1), marked("Sail home", 1)], count=5)], [False, False, False, True, False])


if __name__ == "__main__":
    ThreadingHTTPServer.request_queue_size = 64
    youtube = ThreadingHTTPServer(("127.0.0.1", PORT + 1), YouTube)
    threading.Thread(target=youtube.serve_forever, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", PORT + 2), Claude).serve_forever, daemon=True).start()
    unittest.main()
