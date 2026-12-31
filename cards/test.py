"""Runs the real server on a throwaway folder. python3 test.py (3.14 or later, with fsrs and anthropic), and with BASE_PATH=/cards.
To run its parts at the same time: python3 test.py Test, and with other TEST_PORTs Making and Page.
The page is checked in a real browser if node and Playwright are there (PLAYWRIGHT=its folder; SHOTS=a folder for pictures of it)."""
import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37300)), os.environ.get("BASE_PATH", "")
sys.path.insert(0, str(HERE.parent / "claude"))
from for_tests import Service   # noqa: E402
DAY = 86400


def call(method, path, body=None, headers=None, raw=False):
    c = http.client.HTTPConnection("localhost", PORT, timeout=20)
    c.request(method, BASE + path, json.dumps(body).encode() if isinstance(body, dict) else body, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    if raw:
        return r, data
    return r.status, json.loads(data) if data and r.headers["Content-Type"] == "application/json" else data


class Claude(BaseHTTPRequestHandler):
    """Plays the Claude API for the real library in claude.py, so it costs nothing."""
    asked, say, models = [], None, (200, {"data": [], "has_more": False, "first_id": None, "last_id": None})

    def out(self, code, kind, data):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):   # which models there are, asked to check a key
        self.out(Claude.models[0], "application/json", json.dumps(Claude.models[1]).encode())

    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Claude.asked.append((dict(self.headers), q))
        code, body = Claude.say(q)
        if not code:
            return self.wfile.write(b"")   # hangs up without an answer
        self.out(code, *(("text/event-stream", stream(body)) if code == 200 else ("application/json", json.dumps(body).encode())))

    def log_message(self, *args):
        pass


def stream(m):
    events = [{"type": "message_start", "message": {**m, "content": [], "stop_reason": None, "usage": {"input_tokens": 10, "output_tokens": 1}}}]
    for i, b in enumerate(m["content"]):
        empty = {"text": {"text": ""}, "server_tool_use": {"input": {}}}.get(b["type"], {})
        events.append({"type": "content_block_start", "index": i, "content_block": {**b, **empty}})
        if b["type"] == "text":
            events.append({"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": b["text"]}})
        if b["type"] == "server_tool_use":
            events.append({"type": "content_block_delta", "index": i, "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}})
        events.append({"type": "content_block_stop", "index": i})
    events += [{"type": "message_delta", "delta": {"stop_reason": m["stop_reason"], "stop_sequence": None}, "usage": m["usage"]}, {"type": "message_stop"}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def said(*cards, name="Casablanca", problem="", stop="end_turn", search=True):
    looked = [{"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "Casablanca film"}},
              {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [{"type": "web_search_result", "url": u, "title": t, "encrypted_content": "x", "page_age": None} for u, t in (("https://en.example.org/Casablanca", "Casablanca (film)"), ("javascript:alert(1)", "Bad"))]}]
    return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": stop, "stop_sequence": None,
                 "usage": {"input_tokens": 50000, "output_tokens": 5000, "server_tool_use": {"web_search_requests": 1, "web_fetch_requests": 0}},
                 "content": [*(looked if search else []), *([] if stop == "pause_turn" else [{"type": "text", "text": json.dumps({"problem": problem, "name": name, "cards": [{"front": f, "back": b} for f, b in cards]})}])]}


ONE = .2 + .1 + .01   # dollars for said()


class Server(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        Claude.asked, Claude.say = [], lambda q: said(("Who directed Casablanca?", "Michael Curtiz"), ("Who played Rick?", "Humphrey Bogart"))
        self.claude = ThreadingHTTPServer(("127.0.0.1", 0), Claude)
        threading.Thread(target=self.claude.serve_forever, daemon=True).start()
        self.service = Service(PORT + 4, f"http://127.0.0.1:{self.claude.server_port}", "cards", key=False)
        self.start()

    def tearDown(self):
        self.stop()
        self.service.close()
        self.claude.shutdown(), self.claude.server_close()
        self.dir.cleanup()

    def start(self, **env):
        env = {**os.environ, "DATA": self.dir.name, "LISTEN": str(PORT), "SPARE": "0", "BASE_PATH": BASE, "PUBLIC_HOST": "", **self.service.env, **env}
        self.server = subprocess.Popen([sys.executable, str(HERE / "server.py")], env=env, stdout=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if call("GET", "/api/health")[0] == 200:
                    return
            except OSError:
                time.sleep(.1)
        self.fail("didn't start")

    def stop(self):
        self.server.kill()
        self.server.wait()

    def day(self):
        now = time.time()
        return {"start": now - 12 * 3600, "end": now + 12 * 3600}

    def ask(self, path, **q):
        code, got = call("GET", f"/api/{path}?" + "&".join(f"{k}={v}" for k, v in {**self.day(), **q}.items()))
        self.assertEqual(code, 200, got)
        return got

    def do(self, path, want=200, **b):
        code, got = call("POST", "/api/" + path, b)
        self.assertEqual(code, want, got)
        return got

    def add(self, *cards, deck="Test", **more):
        id = self.do("deck", name=deck)["id"]
        return id, [self.do("card", deck=id, front=f, back=b, **more)["id"] for f, b in cards]

    def sql(self, sql, *args):
        db = sqlite3.connect(self.dir.name + "/cards.db", isolation_level=None)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def bring(self, name, data=None, step=5000):
        data = data if data is not None else (HERE / "test-files" / name).read_bytes()
        id = self.do("begin", name=name, size=len(data), modified=len(data))["id"]
        for at in range(0, len(data), step):
            code, got = call("POST", f"/api/piece/{id}?from={at}", data[at:at + step])
            self.assertEqual(code, 200, got)
        for _ in range(100):
            found = next(i for i in self.ask("decks")["imports"] if i["id"] == id)
            if found["state"] in ("done", "failed"):
                return found
            time.sleep(.1)
        self.fail("never finished")

    def rate(self, turn, rating, deck=0):
        c = turn["card"]
        return self.do(f"answer/{c['id']}", rating=rating, reps=c["reps"], deck=deck, **self.day())


class Test(Server):
    def test_learn(self):
        deck, (one, two) = self.add(("uno", "one"), ("dos", "two"))
        t = self.ask("next", deck=deck)
        self.assertEqual((t["card"]["id"], t["card"]["says"], t["left"]), (one, ["1 min", "6 min", "10 min", t["card"]["says"][3]], {"new": 2, "learning": 0, "due": 0}))
        self.assertIn("days", t["card"]["says"][3])
        t = self.rate(t, 3, deck)
        self.assertEqual((t["card"]["id"], t["left"], t["undo"]), (two, {"new": 1, "learning": 1, "due": 0}, True))
        easy = t["card"]["says"][3]
        t = self.rate(t, 4, deck)
        due = self.sql("SELECT due FROM card WHERE id = ?", two)[0][0] - time.time()
        self.assertEqual(f"{round(due / DAY)} days", easy)   # a button keeps its word
        self.assertEqual(t["card"]["id"], one)   # still learning, and a little early as nothing else is left
        t = self.rate(t, 3, deck)
        self.assertEqual((t["card"], t["left"]), (None, {"new": 0, "learning": 0, "due": 0}))
        self.assertGreater(t["again"], time.time() + DAY)
        self.assertIn("3 answers today. All done", self.ask("decks")["parts"][0]["text"])

    def test_undo_and_double(self):
        deck, (one,) = self.add(("uno", "one"))
        t = self.ask("next", deck=deck)
        before = self.sql("SELECT * FROM card")
        self.rate(t, 1, deck)
        self.do(f"answer/{one}", 409, rating=1, reps=0, deck=deck, **self.day())   # the same answer again, or from another device
        t = self.do("undo", deck=deck, **self.day())
        self.assertEqual((t["card"]["id"], t["undo"], self.sql("SELECT * FROM card")), (one, False, before))
        self.do("undo", 409, deck=deck, **self.day())
        for rating in (0, 5, True, "3", None):
            self.do(f"answer/{one}", 400, rating=rating, reps=0, deck=deck, **self.day())

    def test_intervals_grow(self):
        deck, (one,) = self.add(("uno", "one"))
        t = self.rate(self.ask("next", deck=deck), 3, deck)
        self.rate(t, 3, deck)
        gaps = []
        for _ in range(4):   # each time, the days go by
            due, last = self.sql("SELECT due, last FROM card")[0]
            gaps.append(round((due - last) / DAY))
            self.sql("UPDATE card SET last = last - (due - ?), due = ?", time.time(), time.time())
            t = self.ask("next", deck=deck)
            self.assertEqual(t["left"], {"new": 0, "learning": 0, "due": 1})
            self.rate(t, 3, deck)
        self.assertEqual(gaps, sorted(set(gaps)))
        self.assertGreater(gaps[-1], 20)
        due, last = self.sql("SELECT due, last FROM card")[0]
        self.sql("UPDATE card SET last = last - (due - ?), due = ?", time.time(), time.time())
        self.rate(self.ask("next", deck=deck), 1, deck)
        self.assertEqual(self.sql("SELECT state, lapses FROM card"), [(3, 1)])   # forgotten: back in ten minutes
        # Last night and this morning are two days, though fewer than 24 hours apart
        now = time.time()
        for start, days in ((now - 3600, 1), (now - 12 * 3600, 0)):
            self.sql("UPDATE card SET state = 2, step = NULL, s = 1, d = 5, last = ?, due = ?", now - 10 * 3600, now)
            code, t = call("GET", f"/api/next?deck={deck}&start={start}&end={start + DAY}")
            self.assertEqual(t["left"]["due"], 1)
            self.assertEqual(int(t["card"]["says"][2].split()[0]) > 2, bool(days), t["card"]["says"])

    def test_new_a_day(self):
        deck, ids = self.add(*((f"f{i}", "b") for i in range(5)))
        self.do(f"deck/{deck}", name="Test", most=2)
        t = self.ask("next", deck=deck)
        self.assertEqual((t["left"]["new"], t["more"]), (2, 5))
        t = self.rate(self.rate(t, 4), 4)
        self.assertEqual((t["card"], t["more"]), (None, 3))
        self.do(f"deck/{deck}", name="Test", most=3)
        self.assertEqual(self.ask("next", deck=deck)["left"]["new"], 1)
        self.do(f"deck/{deck}", 400, name="Test", most=-1)

    def test_all_decks_are_shuffled(self):
        first, a = self.add(*((f"a{i}", "b") for i in range(15)))
        second, b = self.add(*((f"b{i}", "b") for i in range(15)), deck="Other")
        day = self.day()
        self.day = lambda: day
        self.do(f"deck/{first}", name="Test", most=10), self.do(f"deck/{second}", name="Other", most=10)
        due = a[10:12] + b[10:12]
        self.sql(f"UPDATE card SET state = 2, step = NULL, s = 5, d = 5, reps = 1, last = ?, due = ? WHERE id IN ({','.join(map(str, due))})", time.time() - 5 * DAY, time.time() - 60)
        t, seen = self.ask("next", deck=0), []
        while t["card"]:
            self.assertEqual(self.ask("next", deck=0)["card"]["id"], t["card"]["id"])   # the same after a reload
            seen.append(t["card"]["id"])
            t = self.rate(t, 4, 0)
        self.assertEqual(sorted(seen), sorted(a[:10] + b[:10] + due))   # today's cards, and each deck's new ones a day
        self.assertNotEqual([i for i in seen if i in a], sorted(a[:12]))
        self.assertNotEqual(set(seen[:4]), set(due))   # those to review don't all come first
        self.assertGreater(sum((x in a) != (y in a) for x, y in zip(seen, seen[1:])), 1)   # the decks are mixed
        self.sql("UPDATE card SET state = 1, step = 1, last = ?, due = ? + id WHERE state = 0", time.time() - 900, time.time() - 600)
        t, learning = self.ask("next", deck=0), []
        while t["card"]:
            learning.append(t["card"]["id"])
            t = self.rate(t, 4, 0)
        self.assertEqual(sorted(learning), a[12:] + b[12:])   # cards still being learned are shuffled too
        self.assertNotEqual(learning, sorted(learning))
        self.sql("UPDATE card SET state = 0, step = NULL, last = NULL, due = NULL, s = NULL, d = NULL, reps = 0 WHERE id = ?", a[12])
        self.sql("DELETE FROM log")
        self.do(f"deck/{first}", name="Test", most=13)
        self.assertEqual(self.ask("next", deck=first)["card"]["id"], a[12])   # one deck keeps its own order

    def test_cards(self):
        deck, (id,) = self.add(("Größe", "size"), both=True)
        got = self.ask("cards", deck=deck)
        self.assertEqual([(c["front"], c["back"]) for c in got["cards"]], [("size", "Größe"), ("Größe", "size")])
        self.assertEqual(self.ask("cards", deck=deck, q="grosse")["count"] + self.ask("cards", deck=deck, q="GROSSE")["count"], 4)
        self.assertEqual([f["open"] for f in self.ask("find", q="grosse")], [f"#card/{id}", f"#card/{id + 1}"])
        self.do(f"card/{id}", deck=deck, front="<div>a</div><script>x</script><img src=media/none.png onerror=x><a href=javascript:x>b</a>", back="1 < 2 & 3")
        c = self.ask(f"card/{id}")
        self.assertEqual((c["front"], c["back"]), ("<div>a</div>b", "1 &lt; 2 &amp; 3"))
        for front, back in (("", "x"), ("x", ""), ("<br> <div></div>", "x")):
            self.do("card", 400, deck=deck, front=front, back=back)
        self.do("card", 404, deck=99, front="a", back="b")
        self.do(f"card/{id}/pause")
        self.assertEqual(self.ask("next", deck=deck)["left"]["new"], 1)
        self.do(f"card/{id}/go"), self.do(f"card/{id}/wipe", 409), self.do(f"card/{id}/delete")
        self.assertEqual((self.ask("cards", deck=deck)["count"], [c["id"] for c in self.ask("cards", deck=deck)["gone"]]), (1, [id]))
        self.do(f"card/{id}/restore")
        self.do(f"deck/{deck}/delete")
        got = self.ask("decks")
        self.assertEqual((got["decks"], [(d["name"], d["total"]) for d in got["gone"]], self.ask("find", q="size"), self.ask("next", deck=0)["card"]), ([], [("Test", 2)], [], None))
        other = self.do("deck", name="Test")["id"]
        self.do(f"deck/{deck}/restore", 409)
        self.do(f"deck/{other}/delete"), self.do(f"deck/{deck}/restore")
        self.assertEqual(self.ask("decks")["decks"][0]["total"], 2)
        self.do(f"deck/{other}/wipe")
        self.assertEqual(self.ask("decks")["gone"], [])

    def test_anki(self):
        for name in ("old.apkg", "new.apkg"):
            with self.subTest(name):
                self.stop(), shutil.rmtree(self.dir.name), os.mkdir(self.dir.name), self.start()
                got = self.bring(name)
                self.assertEqual((got["state"], got["said"]), ("done", "7 cards added"))
                decks = {d["name"]: d for d in self.ask("decks")["decks"]}
                self.assertEqual({n: d["total"] for n, d in decks.items()}, {"Spanish": 5, "Spanish / Verbs": 1})   # and one that was paused
                spanish = {c["title"]: c for c in self.ask("cards", deck=decks["Spanish"]["id"])["cards"]}
                self.assertEqual({*spanish}, {"hello", "Picture", "Spain", "The capital of [country] is Madrid", "The capital of Spain is […]"})
                self.assertEqual(spanish["The capital of [country] is Madrid"]["back"], "The capital of <mark>Spain</mark> is Madrid<br>\nExtra words")
                picture, sound = spanish["Picture"]["front"], spanish["hello"]["front"]
                self.assertRegex(picture, r'^<img src="media/[0-9a-f]{64}\.png" alt="">$')
                self.assertRegex(sound, r'^hello <audio controls src="media/[0-9a-f]{64}\.wav"></audio>$')
                r, data = call("GET", "/" + picture.split('"')[1], raw=True)
                self.assertEqual((r.status, r.headers["Content-Type"], data[:4]), (200, "image/png", b"\x89PNG"))
                r, data = call("GET", "/" + sound.split('"')[1], headers={"Range": "bytes=0-3"}, raw=True)
                self.assertEqual((r.status, data), (206, b"RIFF"))
                verbs = {c["title"]: c for c in self.ask("cards", deck=decks["Spanish / Verbs"]["id"])["cards"]}
                self.assertEqual((verbs["to be"]["front"], verbs["to be"]["back"], verbs["paused"]["off"]), ("<b>to be</b>", "ser &amp; estar", 1))
                hello = spanish["hello"]
                self.assertEqual((hello["state"], hello["reps"], hello["lapses"]), (2, 4, 1))
                with zipfile.ZipFile(HERE / "test-files" / "old.apkg") as z, tempfile.NamedTemporaryFile() as f:   # when it was due in Anki
                    f.write(z.read("collection.anki21" if "collection.anki21" in z.namelist() else "collection.anki2")), f.flush()
                    db = sqlite3.connect(f.name)
                    crt, due = db.execute("SELECT crt, (SELECT due FROM cards WHERE type = 2) FROM col").fetchone()
                    db.close()
                self.assertEqual(hello["due"], crt + due * DAY)
                self.sql("UPDATE card SET reps = 9, front = 'old' WHERE title = 'hello'")
                call("POST", f"/api/forget/{got['id']}", {})
                self.assertEqual(self.bring(name)["said"], "7 cards brought up to date")   # again: nothing twice, and nothing forgotten
                self.assertEqual(self.sql("SELECT count(*), max(reps), sum(front = 'old') FROM card"), [(7, 9, 0)])

    def test_lists(self):
        self.assertEqual(self.bring("My_words.txt", "uno\tone\ndos\ttwo <b>\n\nbad\n".encode())["said"], "2 cards added, 1 card left out, as they can't be shown here")
        d = self.ask("decks")["decks"][0]
        self.assertEqual((d["name"], [c["back"] for c in self.ask("cards", deck=d["id"])["cards"]]), ("My words", ["two &lt;b&gt;", "one"]))
        self.assertEqual(self.bring("x.csv", b'"a, b",c\n')["state"], "done")
        self.assertEqual(self.bring("y.txt", b"#separator:tab\n#html:true\n#guid column:1\nid1\t<b>q</b>\ta\n")["state"], "done")
        self.assertEqual(self.ask("find", q="q")[0]["title"], "q")
        for name, data, why in (("bad.apkg", b"nonsense", "isn't an Anki file"), ("z.txt", b"only fronts\n", "a front and a back"), ("l.txt", b"\xff\x00\xfa", "UTF-8")):
            got = self.bring(name, data)
            self.assertEqual(got["state"], "failed")
            self.assertIn(why, got["said"])
        self.assertEqual([p["state"] for p in self.ask("decks")["parts"]], ["ok", "bad", "ok", "ok"])
        self.do("begin", 415, name="a.exe", size=1, modified=1)

    def test_import_goes_on(self):
        data = (HERE / "test-files" / "new.apkg").read_bytes()
        id = self.do("begin", name="new.apkg", size=len(data), modified=len(data))["id"]
        call("POST", f"/api/piece/{id}?from=0", data[:5000])
        self.stop(), self.start()
        self.assertEqual(self.do("begin", name="new.apkg", size=len(data), modified=len(data))["got"], 5000)
        self.assertEqual(call("POST", f"/api/piece/{id}?from=0", data[:5000]), (409, {"error": "That isn't the next piece", "got": 5000}))
        call("POST", f"/api/piece/{id}?from=5000", data[5000:])
        time.sleep(1)
        self.sql("UPDATE import SET state = 'working'")   # as if the server had stopped half-way: its file is gone, so it says so
        self.stop(), self.start(), time.sleep(.5)
        self.assertEqual((self.ask("decks")["imports"][0]["state"], self.sql("SELECT count(*) FROM card")), ("failed", [(7,)]))

    def test_media_and_tidying(self):
        code, got = call("POST", "/api/media?name=x.png", b"\x89PNG....")
        self.assertEqual((code, got["kind"]), (200, "image"))
        deck, (id,) = self.add((f'<img src="{got["at"]}">', "x"))
        self.assertEqual(self.ask("cards", deck=deck)["cards"][0]["title"], "Picture")
        self.assertEqual(call("POST", "/api/media?name=x.html", b"x")[0], 415)
        spare = call("POST", "/api/media?name=x.svg", b"<svg/>")[1]["at"]
        r, _ = call("GET", "/" + spare, raw=True)
        self.assertIn("sandbox", r.headers["Content-Security-Policy"])
        old = time.time() - 31 * DAY
        for f in Path(self.dir.name, "media").iterdir():
            os.utime(f, (old, old))
        gone = self.add(("a", "b"), deck="Old")[0]
        self.sql("UPDATE deck SET gone = ? WHERE id = ?", old, gone)
        self.stop(), self.start(), time.sleep(.5)
        self.assertEqual([f"media/{f.name}" for f in Path(self.dir.name, "media").iterdir()], [got["at"]])
        self.assertEqual(self.sql("SELECT name FROM deck"), [("Test",)])

    def test_doors(self):
        self.assertEqual(call("GET", "/api/decks", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("POST", "/api/deck", {"name": "x"}, headers={})[0], 403)
        for path in ("/media/../cards.db", "/media/x", "/server.py", "/api/card/9"):
            self.assertEqual(call("GET", path)[0], 404, path)
        self.assertEqual(call("GET", "/api/decks")[0], 400)
        self.assertEqual(call("GET", "/api/next?deck=0&start=nan&end=nan")[0], 400)
        self.assertEqual(call("POST", "/api/deck", b"[1]")[0], 400)
        self.assertEqual(call("GET", "/")[0], 200)
        self.stop()
        self.start(PUBLIC_HOST="home.example.com")
        self.assertEqual((call("GET", "/")[0], call("GET", "/", headers={"Host": "home.example.com"})[0]), (403, 200))

    def test_full_disk(self):
        self.stop(), self.start(SPARE=str(2**60))
        self.do("begin", 507, name="a.txt", size=1, modified=1)
        self.assertEqual(self.ask("decks")["parts"][3]["state"], "bad")


class Making(Server):
    def made(self, topic="the film Casablanca", many=20, id=None):
        id = id or self.do("make", topic=topic, many=many)["id"]
        for _ in range(150):
            m = next(m for m in self.ask("decks")["making"] if m["id"] == id)
            if m["state"] in ("done", "failed"):
                return m
            time.sleep(.1)
        self.fail("never made")

    def claude_part(self):
        p = next(p for p in self.ask("decks")["parts"] if p["name"] == "Claude")
        return p["state"], p["text"]

    def test_make_a_deck(self):
        self.do("make", 409, topic="Casablanca", many=20)   # no key yet
        self.assertEqual(self.claude_part(), ("ok", "Makes decks for you once it has a key, in HomeOS Settings"))
        self.service.key(), self.stop(), self.start()
        for b in ({"topic": " ", "many": 20}, {"topic": "x", "many": 4}, {"topic": "x", "many": 101}, {"topic": "x", "many": "20"}, {"topic": "x" * 501, "many": 20}, {"topic": 1, "many": 20}, {}):
            self.do("make", 400, **b)
        Claude.say = lambda q: said(("Who directed <Casablanca> & when?", "Michael Curtiz"), ("Who played Rick?", "Humphrey\nBogart"), ("who played rick?", "Twice"), ("Empty?", " "))
        m = self.made()
        self.assertEqual((m["state"], m["said"]), ("done", f"2 cards in Casablanca. It cost ${ONE:.2f}"))
        got = self.ask("cards", deck=m["deck"])
        self.assertEqual([(c["front"], c["back"]) for c in got["cards"]], [("Who played Rick?", "Humphrey Bogart"), ("Who directed &lt;Casablanca&gt; &amp; when?", "Michael Curtiz")])
        self.assertEqual(got["sources"], [["https://en.example.org/Casablanca", "Casablanca (film)"]])   # only real web addresses
        self.assertEqual(self.ask("next", deck=m["deck"])["card"]["title"], "Who directed <Casablanca> & when?")
        headers, q = Claude.asked[0]
        self.assertIn("sk-ant-test", " ".join(headers.values()))
        self.assertIn("What they want to learn: the film Casablanca\nCards: 20\n", q["messages"][0]["content"])
        self.assertEqual((q["model"], q["tools"][0]["max_uses"], q["output_config"]["format"]["type"]), ("claude-opus-5-6", 4, "json_schema"))
        self.assertEqual(self.claude_part(), ("ok", f"Ready to make decks. ${ONE:.2f} of $5.00 used this month"))
        self.assertEqual(self.sql("SELECT name FROM deck WHERE id = ?", self.made()["deck"]), [("Casablanca (2)",)])   # never into another deck
        self.do(f"make/{m['id']}/again", 409)
        self.do(f"make/{m['id']}/forget")
        self.assertEqual(len(self.ask("decks")["making"]), 1)

    def test_making_goes_wrong(self):
        self.service.key(), self.stop(), self.start()
        error = lambda code, kind: (code, {"type": "error", "error": {"type": kind, "message": "no"}})
        spent = 0
        for say, words, cost in ((error(401, "authentication_error"), "refused the key", 0), (error(402, "billing_error"), "no credit", 0), (error(529, "overloaded_error"), "too busy", 0), (error(400, "invalid_request_error"), "couldn't take", 0),
                                 (said(problem="Which Paris do you mean?"), "Which Paris", ONE), (said(("a", "b"), stop="max_tokens"), "didn't finish", ONE), (said(("a", "b"), stop="refusal"), "won't make", ONE), ((0, None), "was lost", 1.5)):
            Claude.say = lambda q: say
            m = self.made(words)
            spent += cost
            self.assertEqual((m["state"], words in m["said"], self.ask("decks")["decks"]), ("failed", True, []), m)
            self.assertAlmostEqual(self.service.about()["spent"], spent, msg=words, delta=.1 if words == "was lost" else .0001)
            self.assertEqual(self.claude_part()[0], "bad")
            if words != "was lost":
                self.do(f"make/{m['id']}/forget")
        Claude.say = lambda q: said(("a", "b"))
        self.do(f"make/{m['id']}/again")
        self.assertEqual(self.made(id=m["id"])["state"], "done")
        self.assertEqual(self.claude_part()[0], "ok")

    def test_a_long_turn(self):
        self.service.key(), self.stop(), self.start()
        Claude.say = lambda q: said(stop="pause_turn") if len(q["messages"]) == 1 else said(("a", "b"), search=False)
        self.assertEqual(self.made()["state"], "done")
        self.assertEqual([[m["role"] for m in q["messages"]] for _, q in Claude.asked], [["user"], ["user", "assistant"]])

    def test_never_past_the_months_money(self):
        self.service.key(), self.service.had(3.3)
        self.assertEqual(self.made()["state"], "done")
        self.assertIn("used up", self.do("make", 409, topic="x", many=20)["error"])
        self.assertEqual(len(Claude.asked), 1)
        self.service.sql("UPDATE call SET month = '2020-01'")   # a new month
        self.assertEqual(self.made("x")["state"], "done")

    def test_stopped_while_making(self):
        self.service.key(), self.stop(), self.start()
        held = threading.Event()
        Claude.say = lambda q: held.wait(20) and said(("a", "b"))
        id, waiting = self.do("make", topic="x", many=20)["id"], self.do("make", topic="y", many=20)["id"]
        self.assertEqual(self.do("make", topic="y", many=20)["id"], waiting)   # a double click
        for _ in range(100):
            if Claude.asked:
                break
            time.sleep(.1)
        self.assertEqual(self.claude_part(), ("busy", "Making a deck about x. Thinking about it"))
        self.do(f"make/{id}/forget", 409), self.do(f"make/{waiting}/forget")
        self.stop(), self.start(), held.set(), time.sleep(.5)
        self.assertEqual([(m["state"], "restarted" in m["said"]) for m in self.ask("decks")["making"]], [("failed", True)])
        self.assertEqual((len(Claude.asked), round(self.service.about()["spent"], 4)), (1, .31))   # not again by itself, and counted, since the Claude service heard the end of it

    def test_a_database_from_before(self):
        self.add(("a", "b"))
        self.stop()
        self.sql("ALTER TABLE deck DROP COLUMN sources"), self.sql("DROP TABLE making"), self.sql("DROP TABLE setting")
        self.start()
        self.assertEqual((len(self.ask("decks")["decks"]), self.ask("cards", deck=1)["sources"]), (1, []))


class Page(Server):
    def test_page(self):
        if subprocess.run(["node", "-e", "require(process.env.PLAYWRIGHT || 'playwright')"], capture_output=True).returncode:
            self.skipTest("node or Playwright is missing")
        self.service.key(), self.stop(), self.start()
        Claude.say = lambda q: time.sleep(2) or said(("Who directed Casablanca?", "Michael Curtiz"), ("Who played Rick?", "Humphrey Bogart"))
        r = subprocess.run(["node", str(HERE / "test-page.js"), f"http://localhost:{PORT}{BASE}/", str(HERE / "test-files")])
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
