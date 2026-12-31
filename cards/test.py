"""Runs the real server on a throwaway folder. python3 test.py (3.14 or later, with fsrs), and with BASE_PATH=/cards.
To run its two parts at the same time: python3 test.py Test, and with another TEST_PORT python3 test.py Page.
The page is checked in a real browser if node and Playwright are there (PLAYWRIGHT=its folder; SHOTS=a folder for pictures of it)."""
import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37300)), os.environ.get("BASE_PATH", "")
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


class Server(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.start()

    def tearDown(self):
        self.stop()
        self.dir.cleanup()

    def start(self, **env):
        env = {**os.environ, "DATA": self.dir.name, "LISTEN": str(PORT), "SPARE": "0", "BASE_PATH": BASE, "PUBLIC_HOST": "", **env}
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
        self.assertEqual([p["state"] for p in self.ask("decks")["parts"]], ["ok", "bad", "ok"])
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
        self.assertEqual(self.ask("decks")["parts"][2]["state"], "bad")


class Page(Server):
    def test_page(self):
        if subprocess.run(["node", "-e", "require(process.env.PLAYWRIGHT || 'playwright')"], capture_output=True).returncode:
            self.skipTest("node or Playwright is missing")
        r = subprocess.run(["node", str(HERE / "test-page.js"), f"http://localhost:{PORT}{BASE}/", str(HERE / "test-files")])
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
