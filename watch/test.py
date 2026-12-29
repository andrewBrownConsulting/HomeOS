"""Runs the real server against a stand-in YouTube on this computer. python3 test.py, and with BASE_PATH=/videos, as on a shared site"""
import contextlib
import http.client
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

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37200)), os.environ.get("BASE_PATH", "")
OWN = tempfile.TemporaryDirectory()
os.environ["DATA"] = OWN.name
import server   # noqa: E402  for the ranking, which needs no server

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
    return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data, r.headers


post = lambda path, **body: call("POST", path, body)[:2]
state = lambda count=48: call("GET", f"/api/state?count={count}")[1]
follow = lambda what: post("/api/follow", what=what)


def until(true, seconds=15):
    end = time.time() + seconds
    while not true():
        if time.time() > end:
            raise AssertionError("waited too long")
        time.sleep(0.05)


class Running(unittest.TestCase):
    def setUp(self):
        SAY.clear(), ASKED.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.start()

    def start(self, **env):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env={**os.environ, "DATA": self.dir.name, "PORT": str(PORT), "PACE": "0.01", "TEST_YOUTUBE": f"127.0.0.1:{PORT + 1}", **env})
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

    def db(self, sql):
        with contextlib.closing(sqlite3.connect(self.dir.name + "/watch.db", timeout=10, isolation_level=None)) as c:
            return [r[0] for r in c.execute(sql)]

    def test_page_and_refusals(self):
        code, page, h = call("GET", "/", headers={})
        self.assertEqual((code, h["Referrer-Policy"], b"<!-- tabs -->" in page, b'<script src="/tabs.js"></script>' in page), (200, "no-referrer", False, bool(BASE)))
        rules = dict(r.strip().split(" ", 1) for r in h["Content-Security-Policy"].split(";"))
        self.assertEqual((rules["default-src"], rules["frame-src"], rules["img-src"], rules["connect-src"]), ("'none'", "https://www.youtube-nocookie.com", "'self'", "'self'"))
        self.assertEqual("/tabs.js" in rules["script-src"], bool(BASE))
        for path in (b'src="/', b'href="/', b'fetch("/'):
            self.assertNotIn(path, page.replace(b'src="/tabs.js"', b""))
        self.assertEqual(call("GET", "/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("POST", "/api/me", {"bio": "", "interests": []}, {})[0], 403)
        self.assertEqual([post("/api/me", bio=1, interests=[])[0], post("/api/me")[0], post("/api/nothing")[0], post("/api/mark", video="nope", liked=1)[0], post("/api/me", bio="x" * 70000, interests=[])[0]], [400, 400, 404, 404, 413])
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
            self.assertTrue(code in (422, 503) and "Paste the channel's ID" in reply["error"], (said, code, reply))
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
        post("/api/me", bio="I love gardening", interests=["Chess", "chess", " sailing  boats "])
        self.assertEqual(state()["me"], {"bio": "I love gardening", "interests": ["chess", "sailing boats"]})
        self.assertEqual(post("/api/taste/start")[0], 200)
        cards = state()["taste"]
        self.assertEqual((len(cards), len({c["channel"] for c in cards})), (20, 20))
        dealt = {s for c in cards for s in server.subjects(c["channel"])}
        self.assertTrue({"chess", "sailing", "gardening"} <= dealt and len(dealt) > 15, dealt)
        for i, c in enumerate(cards):
            if i == 10:   # left half-way, and the server restarted
                self.stop(), self.start()
                self.assertEqual([bool(c["answer"]) for c in state()["taste"]], [True] * 10 + [False] * 10)
                self.assertIsNone(state()["lesson"])
            about = server.subjects(c["channel"])
            post("/api/taste/answer", card=i, answer="like" if "chess" in about else "no" if "gardening" in about else "skip")
        s = state()
        chess = next(c for c in cards if "chess" in server.subjects(c["channel"]))
        self.assertEqual(s["lesson"], {"said": ["You liked 1 of 20, and 1 was not for you.", "You'll see more about chess.", "You'll see less about gardening."], "offer": [{"id": chess["channel"], "name": chess["name"]}]})
        follow(chess["channel"])
        self.assertEqual(state()["lesson"]["offer"], [])
        self.assertEqual((post("/api/taste/answer", card=20, answer="like")[0], post("/api/taste/answer", card=0, answer="maybe")[0]), (400, 400))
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


class Ranking(unittest.TestCase):
    PLAIN = [video(f"{w} report", (A, B, C)[i % 3], 1 + i / 4) for i, w in enumerate("Tax Shoe Weather Banana Paint Carpet Tulip Bridge Salad Dentist Window Pencil Harbour Lemon Statue Tunnel Violin Pillow Cactus Ladder".split())]

    def test_words(self):
        same = lambda a, b: self.assertEqual(list(server.words(a)), list(server.words(b)))
        for a, b in (("Sailing", "sail"), ("boats", "BOAT"), ("biking", "bike"), ("running", "runs"), ("hobbies", "hobby"), ("cycling", "cycle"), ("watches", "watches")):
            same(a, b)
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
    unittest.main()
