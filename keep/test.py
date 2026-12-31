"""Runs the real server on a throwaway folder. python3 test.py, and with BASE_PATH=/notes, as on a shared site (what a search finds is opened in a browser too, if node and Playwright are there: PLAYWRIGHT=its folder)"""
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, unquote, urlencode

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37000)), os.environ.get("BASE_PATH", "")
sha = lambda b: hashlib.sha256(b).hexdigest()
BIG = os.urandom(3 * 10**6)   # over 1 MB, so it goes to the folder for big files


def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=10)
    c.request(method, BASE + path, body, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if data and r.headers["Content-Type"] == "application/json" else data


def put(path, body, base="", **q):
    return call("POST", "/api/put?" + urlencode({"path": path, "base": base, "by": "phone", **q}), body)


def have(data):
    return call("GET", f"/api/have?sum={sha(data)}&size={len(data)}")


def piece(data, offset, n=None, sum_=None):
    return call("POST", f"/api/piece?sum={sum_ or sha(data)}&size={len(data)}&offset={offset}", data[offset:None if n is None else offset + n])


def put_sum(path, data, base=""):
    return call("POST", "/api/put?" + urlencode({"path": path, "base": base, "by": "phone", "at": 5, "sum": sha(data), "size": len(data)}))


def files(under=""):
    return call("GET", "/api/files?" + urlencode({"under": under}))[1]



def find(q, **more):
    return call("GET", "/api/find?" + urlencode({"q": q}), **more)


def rpc(method, headers=None, able={"elicitation": {}}, **params):
    params["_meta"] = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": able}
    return call("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, ensure_ascii=False).encode(), {"X-HomeOS": "1", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method, **({"Mcp-Name": params["name"]} if "name" in params else {})} if headers is None else headers)


def use(tool, **given):
    """What a tool gives, or the sentence that says what is wrong."""
    r = rpc("tools/call", name=tool, arguments=given)[1]["result"]
    text = r["content"][0]["text"]
    return text if r["isError"] else json.loads(text)


def asks(tool, **given):
    """The question, and a way to answer it."""
    r = rpc("tools/call", name=tool, arguments=given)[1]["result"]
    return r["inputRequests"]["yes"]["params"]["message"], lambda action="accept", **other: rpc("tools/call", name=tool, arguments={**given, **other}, requestState=r["requestState"], inputResponses={"yes": {"action": action}})[1]["result"]


def titles(q):
    return [t["title"] for t in find(q)[1]]


class Test(unittest.TestCase):
    def setUp(self):
        self.dir, self.box = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.mark = Path(self.box.name, ".homeos")
        self.start()

    def start(self, **env):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], env={**os.environ, "DATA": self.dir.name, "FILES": self.box.name, "PORT": str(PORT), **env}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                return call("GET", "/api/files")
            except OSError:
                time.sleep(0.05)
        self.fail("never started")

    def stop(self):
        self.p.kill()
        self.p.wait()

    def tearDown(self):
        self.stop()
        self.dir.cleanup()
        self.box.cleanup()

    def kept(self, home):
        """Every file there except the log and the marks."""
        return sorted(p.name for top in ("blobs", "pieces") for p in Path(home.name, top).rglob("*") if p.is_file())

    def test_keeps_every_version(self):
        a = put("Notes/é 1.md", b"one", at=5)[1]["sum"]
        b = put("Notes/é 1.md", b"two", a)[1]["sum"]
        self.assertEqual((a, b), (sha(b"one"), sha(b"two")))
        self.assertEqual(call("POST", "/api/delete?" + urlencode({"path": "Notes/é 1.md", "base": b}))[0], 200)
        now = files("Notes/")
        self.assertEqual((now["files"], now["deleted"]["Notes/é 1.md"]["sum"]), ({}, b))
        versions = call("GET", "/api/versions?" + urlencode({"path": "Notes/é 1.md"}))[1]["versions"]
        self.assertEqual([v["sum"] for v in versions], [None, b, a])
        self.assertEqual(call("GET", f"/blob/{a}")[1], b"one")
        self.assertEqual(put("Notes/é 1.md", b"one")[0], 200)

    def test_an_old_copy_never_overwrites(self):
        a = put("n", b"one")[1]["sum"]
        b = put("n", b"two", a)[1]["sum"]
        self.assertEqual(put("n", b"three", a), (409, {"error": "Changed somewhere else", "sum": b}))
        self.assertEqual(put("n", b"three")[0], 409)
        self.assertEqual(call("POST", f"/api/delete?path=n&base={a}")[0], 409)
        self.assertEqual(files()["files"]["n"]["sum"], b)
        self.assertEqual(put("n", b"two", a)[0], 200)   # the same change twice, after a lost reply

    def test_only_one_of_many_at_once_wins(self):
        a = put("n", b"start")[1]["sum"]
        with ThreadPoolExecutor(12) as pool:
            codes = list(pool.map(lambda i: put("n", b"%d" % i, a)[0], range(12)))
        self.assertEqual(sorted(codes), [200] + [409] * 11)

    def test_survives_restart_and_a_cut_short_line(self):
        a = put("n", b"one")[1]["sum"]
        before = files()
        self.stop()
        with open(f"{self.dir.name}/log.jsonl", "ab") as f:
            f.write(b'{"path": "n", "su')
        self.start()
        self.assertEqual(files(), before)
        self.assertEqual(put("n", b"two", a)[0], 200)
        after = files()
        self.stop(), self.start()
        self.assertEqual(files(), after)

    def test_a_full_disk_never_spoils_the_log(self):
        """A limit on file size stands in for the full disk: it too lets half a line through before it fails."""
        self.stop()
        subprocess.run([sys.executable, "-c", """
import os, resource, server
s, change = server.STORE, lambda name, base=None, new="a": server.STORE.change(name, base, new, 1, 0, "")
change("one")
before, most = os.path.getsize(server.LOG), resource.getrlimit(resource.RLIMIT_FSIZE)[1]
for spare in (0, 1, 40):
    resource.setrlimit(resource.RLIMIT_FSIZE, (before + spare, most))
    for what in (("two",), ("one", "a", None)):
        try:
            change(*what)
        except OSError:
            pass
        else:
            raise SystemExit("nothing failed")
        assert os.path.getsize(server.LOG) == before and s.lines == 2 and list(s.files("")["files"]) == ["one"]
resource.setrlimit(resource.RLIMIT_FSIZE, (most, most))
change("two"), change("three")
assert server.Store().history == s.history and s.lines == 4
"""], cwd=HERE, env={**os.environ, "DATA": self.dir.name, "FILES": self.box.name, "PYTHONDONTWRITEBYTECODE": "1"}, check=True, timeout=20)
        self.start()
        self.assertEqual(sorted(files()["files"]), ["one", "three", "two"])

    def test_the_backup_never_sees_a_database_in_the_volume(self):
        """The shared server's backup rewrites every file there that starts like SQLite, and fails on a damaged one."""
        start = b"SQLite format 3\0"
        for i, data in enumerate((start + b"whole", start, start[:15], start + bytes(2**20 - 16))):
            for ways in range(3):
                data += b"%d" % ways if len(data) < 2**20 else b""
                if ways == 0:
                    self.assertEqual(put(f"a{i}", data)[0], 200)
                elif ways == 1:
                    self.assertTrue(piece(data, 0)[1]["done"])
                else:   # cut inside the start and just after it, with a restart in between
                    piece(data, 0, 7), piece(data, 7, 10)
                    self.assertEqual(have(data)[1]["offset"], min(17, len(data)) if len(data) < 2**20 else len(data))
                    self.stop(), self.start()
                    self.assertTrue(have(data)[1]["done"] or piece(data, 17)[1]["done"])
                self.assertEqual(call("GET", f"/blob/{sha(data)}")[1], data)
                self.assertEqual(call("GET", f"/blob/{sha(data)}", headers={"Range": "bytes=0-3"}), (206, data[:4]))
        piece(start + b"never finished", 0, 20)
        other = b"sQLite format 3\0"
        self.assertTrue(piece(other, 0)[1]["done"])
        self.assertEqual(call("GET", f"/blob/{sha(other)}")[1], other)
        volume = [p for p in Path(self.dir.name).rglob("*") if p.is_file()]
        self.assertTrue(any(p.parent.name == "pieces" for p in volume))
        self.assertEqual([p for p in volume if p.read_bytes().startswith(start)], [Path(self.dir.name, "blobs", sha(other)[:2], sha(other))])   # the one price, for a start nobody uses
        big = start + BIG   # these go to the other folder, which is copied as it is
        self.assertTrue(piece(big, 0)[1]["done"])
        self.assertEqual(Path(self.box.name, "blobs", sha(big)[:2], sha(big)).read_bytes(), big)

    def test_damage_in_the_middle_stops_it(self):
        put("n", b"one")
        self.stop()
        log = Path(self.dir.name, "log.jsonl")
        log.write_bytes(b"garbage\n" + log.read_bytes())
        p = subprocess.run([sys.executable, HERE / "server.py"], env={**os.environ, "DATA": self.dir.name, "FILES": self.box.name, "PORT": str(PORT)}, capture_output=True, timeout=10)
        self.assertIn(b"damaged", p.stderr)

    def test_half_an_upload_is_not_saved(self):
        c = http.client.HTTPConnection("localhost", PORT, timeout=10)
        c.putrequest("POST", "/api/put?path=n&base=")
        c.putheader("X-HomeOS", "1")
        c.putheader("Content-Length", "100")
        c.endheaders()
        c.send(b"half")
        c.close()
        time.sleep(0.3)
        self.assertEqual(files()["files"], {})
        self.assertEqual(self.kept(self.dir), [])

    def test_refusals(self):
        for path in ("../x", "/x", "a//b", "a/../b", "", "a\nb", "x" * 501):
            self.assertEqual(put(path, b"x")[0], 400, path)
        self.assertEqual(call("POST", "/api/put?path=n", b"x")[0], 400)   # must say what it last saw
        self.assertEqual(call("POST", "/api/put?path=n&base=", b"x", {})[0], 403)
        self.assertEqual(call("GET", "/api/files", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("GET", "/blob/../../etc/passwd")[0], 400)
        self.assertEqual(call("GET", "/blob/" + "0" * 64)[0], 404)
        self.assertEqual(call("POST", f"/api/piece?sum={sha(b'x')}&size=1&offset=0", b"x", {})[0], 403)
        for q in (f"sum=x&size=1&offset=0", f"sum={sha(b'x')}&size=-1&offset=0", f"sum={sha(b'x')}&size=1&offset=1", f"sum={sha(b'x')}&size=1&offset=-1", f"sum={sha(b'x')}&size=1"):
            self.assertEqual(call("POST", "/api/piece?" + q, b"x")[0], 400, q)

    def test_a_big_file_in_pieces(self):
        name = "Files/Documents/taxes/2026.pdf"
        self.assertEqual(have(BIG), (200, {"offset": 0, "done": False}))
        self.assertEqual(put_sum(name, BIG)[0], 404)
        self.assertEqual(piece(BIG, 0, 10**6), (200, {"offset": 10**6, "done": False}))
        code, reply = piece(BIG, 2 * 10**6, 10)
        self.assertEqual((code, reply["offset"]), (409, 10**6))
        self.assertEqual(piece(BIG, 0, 10**6)[1]["offset"], 10**6)   # sent again after a lost reply
        self.assertEqual(have(BIG), (200, {"offset": 10**6, "done": False}))
        self.assertEqual(put_sum(name, BIG)[0], 404)
        self.assertEqual(piece(BIG, 10**6), (200, {"offset": len(BIG), "done": True}))
        self.assertEqual(piece(BIG, 10**6), (200, {"offset": len(BIG), "done": True}))
        self.assertEqual(have(BIG), (200, {"offset": len(BIG), "done": True}))
        code, reply = put_sum(name, BIG)
        self.assertEqual((code, reply["sum"]), (200, sha(BIG)))
        self.assertEqual(files("Files/")["files"], {name: {"sum": sha(BIG), "size": len(BIG), "at": 5.0}})
        self.assertEqual(call("GET", f"/blob/{sha(BIG)}")[1], BIG)
        self.assertEqual((self.kept(self.dir), self.kept(self.box)), ([], [sha(BIG)]))
        self.assertEqual(put_sum(name, BIG[:5])[0], 404)
        put("n", BIG[:5])
        self.assertEqual(put_sum(name, BIG[:5]), (409, {"error": "Changed somewhere else", "sum": sha(BIG)}))
        self.assertEqual(put_sum(name, BIG[:5], sha(BIG))[0], 200)

    def test_small_and_empty_files(self):
        for data in (b"", b"small", b"x" * 2**20):
            self.assertEqual(piece(data, 0), (200, {"offset": len(data), "done": True}))
            self.assertEqual(have(data), (200, {"offset": len(data), "done": True}))
            self.assertEqual(put_sum(f"Files/a/{len(data)}", data)[0], 200)
            self.assertEqual(call("GET", f"/blob/{sha(data)}")[1], data)
        self.assertEqual((len(self.kept(self.dir)), self.kept(self.box)), (3, []))

    def test_carries_on_after_a_restart(self):
        piece(BIG, 0, 10**6)
        self.stop(), self.start()
        self.assertEqual(have(BIG)[1]["offset"], 10**6)
        piece(BIG, 10**6, 10**6)
        self.assertEqual(piece(BIG, 2 * 10**6)[1]["done"], True)
        self.assertEqual(call("GET", f"/blob/{sha(BIG)}")[1], BIG)

    def test_stopped_just_before_the_last_check(self):
        """All bytes are there, but the server went away before saying so: an empty piece finishes it."""
        Path(self.box.name, "pieces").mkdir()
        Path(self.box.name, "pieces", f"{sha(BIG)}-{len(BIG)}").write_bytes(BIG)
        self.assertEqual(have(BIG), (200, {"offset": len(BIG), "done": False}))
        self.assertEqual(piece(BIG, len(BIG)), (200, {"offset": len(BIG), "done": True}))

    def test_a_wrong_sum_is_thrown_away(self):
        wrong = sha(b"something else")
        for restart in (False, True):
            piece(BIG, 0, 10**6, wrong)
            if restart:
                self.stop(), self.start()
            self.assertEqual(piece(BIG, 10**6, sum_=wrong)[0], 422)
            self.assertEqual(self.kept(self.box), [])
            self.assertEqual(call("GET", f"/blob/{wrong}")[0], 404)
        self.assertEqual(piece(BIG, 0)[1]["done"], True)

    def test_a_cut_off_piece_counts_as_far_as_it_came(self):
        c = http.client.HTTPConnection("localhost", PORT, timeout=10)
        c.putrequest("POST", f"/api/piece?sum={sha(BIG)}&size={len(BIG)}&offset=0")
        c.putheader("X-HomeOS", "1")
        c.putheader("Content-Length", str(len(BIG)))
        c.endheaders()
        c.send(BIG[:10**6])
        c.close()
        time.sleep(0.5)
        self.assertEqual(have(BIG)[1], {"offset": 10**6, "done": False})
        self.assertEqual(piece(BIG, 10**6)[1]["done"], True)

    def test_many_senders_of_the_same_file(self):
        def send(i):
            at, done = 0, False
            while not done:
                code, reply = piece(BIG, at, 300000 + i * 1000)
                self.assertIn(code, (200, 409))
                at, done = reply["offset"], reply.get("done")
            return put_sum(f"Files/a/{i}", BIG)[0]
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(send, range(8))), [200] * 8)
            self.assertEqual([r[0] for r in pool.map(lambda i: put(f"n{i}", BIG[1:]), range(8))], [200] * 8)
        self.assertEqual(call("GET", f"/blob/{sha(BIG)}")[1], BIG)
        self.assertEqual(self.kept(self.box), sorted([sha(BIG), sha(BIG[1:])]))

    def test_part_of_a_file(self):
        put("n", BIG)
        def part(r):
            c = http.client.HTTPConnection("localhost", PORT, timeout=10)
            c.request("GET", f"/blob/{sha(BIG)}?name={quote('é.mp4')}", headers={"Range": r})
            r = c.getresponse()
            return r.status, r.headers["Content-Range"], r.read()
        n = len(BIG)
        self.assertEqual(part("bytes=5-9"), (206, f"bytes 5-9/{n}", BIG[5:10]))
        self.assertEqual(part("bytes=2000000-"), (206, f"bytes 2000000-{n - 1}/{n}", BIG[2000000:]))
        self.assertEqual(part("bytes=-7"), (206, f"bytes {n - 7}-{n - 1}/{n}", BIG[-7:]))
        self.assertEqual(part(f"bytes=0-{n * 2}"), (206, f"bytes 0-{n - 1}/{n}", BIG))
        self.assertEqual(part(f"bytes={n}-")[:2], (416, f"bytes */{n}"))
        self.assertEqual(part("lines=1-2"), (200, None, BIG))

    def test_a_missing_drive_is_never_a_missing_file(self):
        put("Files/a/big", BIG)
        piece(BIG[1:], 0, 10**6)
        away = Path(self.box.name + "-away")
        os.rename(self.box.name, away)
        os.mkdir(self.box.name)   # the empty folder underneath
        try:
            for restart in (False, True):
                if restart:
                    self.stop(), self.start()
                for code, reply in (have(BIG), have(BIG[1:]), piece(BIG[1:], 10**6), put_sum("Files/a/b", BIG), put("n", BIG[2:]), call("GET", f"/blob/{sha(BIG)}")):
                    self.assertEqual((code, list(reply)), (503, ["error"]))
                self.assertEqual(os.listdir(self.box.name), [])
                self.assertIn("Files/a/big", files()["files"])
                self.assertEqual((put(f"small{restart}", b"x")[0], piece(b"y", 0)[0]), (200, 200))   # those don't need it
        finally:
            os.rmdir(self.box.name)
            os.rename(away, self.box.name)
        self.assertEqual(call("GET", f"/blob/{sha(BIG)}")[1], BIG)
        self.assertEqual(piece(BIG[1:], 10**6)[1]["done"], True)

    def test_on_the_server_only_the_server_marks_the_folder(self):
        self.stop()
        self.mark.unlink()
        Path(self.dir.name, "files-marked").unlink()
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], env={**os.environ, "DATA": self.dir.name, "FILES": self.box.name, "PORT": str(PORT), "PUBLIC_HOST": "keep.example"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        ask = lambda: call("GET", f"/api/have?sum={sha(BIG)}&size={len(BIG)}", headers={"Host": "keep.example"})[0]
        self.assertEqual((ask(), self.mark.exists()), (503, False))
        self.mark.touch()
        self.assertEqual(ask(), 200)

    def test_no_space_and_too_big(self):
        self.assertEqual(call("GET", f"/api/have?sum={sha(b'')}&size={10 * 2**30 + 1}")[0], 413)
        self.assertEqual(call("POST", f"/api/piece?sum={sha(b'')}&size={10 * 2**30 + 1}&offset=0", b"x")[0], 413)
        self.assertEqual(call("POST", f"/api/piece?sum={sha(b'')}&size={2**30}&offset=0", bytes(20 * 2**20 + 1))[0], 413)
        piece(BIG, 0, 10**6)
        self.stop(), self.start(SPARE=str(2**60))
        self.assertEqual((piece(BIG, 10**6)[0], put("n", b"x")[0], put("n", BIG)[0]), (507, 507, 507))
        self.assertEqual(have(BIG)[1]["offset"], 10**6)

    def test_old_big_files_stay_in_the_volume(self):
        old = Path(self.dir.name, "blobs", sha(BIG)[:2], sha(BIG))
        old.parent.mkdir(parents=True)
        old.write_bytes(BIG)
        self.mark.unlink()
        self.assertEqual((have(BIG)[1]["done"], put_sum("Files/a/b", BIG)[0], call("GET", f"/blob/{sha(BIG)}")[1]), (True, 200, BIG))

    def test_forgotten_pieces_are_cleared(self):
        piece(BIG, 0, 10**6), piece(BIG[1:], 0, 10**6)
        old = Path(self.box.name, "pieces", f"{sha(BIG)}-{len(BIG)}")
        os.utime(old, (time.time() - 8 * 86400,) * 2)
        self.stop(), self.start()
        time.sleep(0.3)
        self.assertEqual((have(BIG)[1]["offset"], have(BIG[1:])[1]["offset"]), (0, 10**6))


    def test_find(self):
        note = "# Café plans\n\nBring the crème brûlée torch, and call Zoë about 100% of the_tickets.\n" + "é filler words " * 50 + "ends with a zebra"
        put("Notes/20260101-100000.md", note.encode(), at=50)
        put("Notes/Trips/2.md", b"Old cafe list\n\nnothing else", at=60)
        put("Notes/3.md", b"Shopping\nmilk for the cafe", at=70)
        put("Files/Documents/taxes 2026/Caf\u00e9 receipt.pdf", b"x", at=80)
        put("Files/top.txt", b"zebra inside a file isn't searched", at=90)
        put("Notes/picture.png", b"cafe", at=95), put("Phone/alarms.json", b"cafe", at=95)
        code, all_ = find("CAFE")
        self.assertEqual((code, [t["title"] for t in all_]), (200, ["Caf\u00e9 receipt.pdf", "Café plans", "Old cafe list", "Shopping"]))
        self.assertEqual(all_[0], {"title": "Caf\u00e9 receipt.pdf", "from": "Documents / taxes 2026", "kind": "File", "at": 80, "picture": None, "open": "#Files/Documents/taxes%202026/Caf%C3%A9%20receipt.pdf"})
        self.assertEqual(all_[3], {"title": "Shopping", "from": "milk for the cafe", "kind": "Note", "at": 70, "picture": None, "open": "#Notes/3.md"})
        self.assertEqual(titles("  café   PLANS "), ["Café plans"])
        self.assertEqual(titles("zoe torch creme"), ["Café plans"])   # every word, in any order
        self.assertEqual(titles("zoe milk"), [])
        self.assertEqual(titles("taxes receipt"), ["Caf\u00e9 receipt.pdf"])   # one word is the folder's
        self.assertEqual((titles("files"), titles("pdf documents")), ([], ["Caf\u00e9 receipt.pdf"]))
        self.assertEqual(find("top")[1][0]["from"], "")
        about = find("zebra")[1][0]["from"]
        self.assertTrue(about.startswith("…") and about.endswith("ends with a zebra") and len(about) < 170, about)
        self.assertIn("Zoë", find("zoe")[1][0]["from"])

    def test_find_odd_words(self):
        for q in ("", "   ", "\u0301"):
            self.assertEqual(find(q), (200, []))
        self.assertEqual(call("GET", "/api/find"), (200, []))
        put("Notes/plain.md", b"plain\nnothing odd")
        for i, odd in enumerate(("100%", "a_b", "it's", 'say "hi"', "2*3", "back\\slash", "🎉 party", "[x](", "<b>", "../..", "# x")):
            put(f"Notes/{i}.md", f"Note {i}\n\nhas {odd} in it".encode())
            self.assertEqual(titles(odd), [f"Note {i}"], odd)
        for q in ("%", "_", "'", '"', "*", "🎉"):
            self.assertEqual(len(find(q)[1]), 1, q)
        put("Files/😀 & #1?.txt", b"x")
        self.assertEqual(find("😀 #1?")[1][0]["open"], "#Files/%F0%9F%98%80%20%26%20%231%3F.txt")
        put("Notes/broken.md", b"\xef\xbb\xbfbroken \xff\x00 text\r\nmore"), put("Notes/empty.md", b""), put("Notes/hash.md", b"###")
        self.assertEqual((find("broken")[1][0]["from"], titles("###")), ("more", ["New note"]))
        put("Notes/long.md", b"y" * 99 + b"z")
        self.assertEqual((len(titles("  " + "y" * 99 + "z" + "never")), titles("y" * 101)), (1, []))

    def test_find_best_eight(self):
        for i in range(12):
            put(f"Notes/{i}.md", f"Trip {i}\nto the sea".encode(), at=i)
            put(f"Files/sea/{i}.jpg", b"x", at=100 + i)
        self.assertEqual(titles("trip"), [f"Trip {i}" for i in range(11, 3, -1)])   # newest first
        put("Notes/a.md", b"By the sea", at=1), put("Notes/b.md", b"Sea shells", at=1)
        self.assertEqual(titles("sea")[:3], ["Sea shells", "By the sea", "11.jpg"])
        self.assertEqual(len(find("sea")[1]), 8)

    def test_find_leaves_out_what_is_gone(self):
        a = put("Notes/n.md", b"apple")[1]["sum"]
        self.assertEqual(titles("apple"), ["apple"])
        b = put("Notes/n.md", b"banana", a)[1]["sum"]
        put("Files/pear.txt", b"x")
        self.assertEqual((titles("apple"), titles("banana"), titles("pear")), ([], ["banana"], ["pear.txt"]))
        before = (files(), self.kept(self.dir))
        call("POST", f"/api/delete?path=Notes/n.md&base={b}"), call("POST", f"/api/delete?path=Files/pear.txt&base={sha(b'x')}")
        self.assertEqual((titles("banana"), titles("pear")), ([], []))
        self.assertEqual(before[1], self.kept(self.dir))

    def test_find_needs_the_right_host_and_no_drive(self):
        put("Notes/n.md", b"apple"), put("Notes/big.md", b"apple " + BIG)
        self.assertEqual(find("apple", headers={"Host": "evil.example"})[0], 403)
        self.mark.unlink()
        self.assertEqual((find("apple")[0], titles("apple")), (200, ["apple"]))
        self.stop(), self.start(PUBLIC_HOST="localhost")
        self.assertEqual((titles("apple"), find("apple", headers={"Host": "127.0.0.1"})[0]), (["apple"], 403))

    def test_find_is_quick_and_bounded(self):
        """Thousands of notes and files, written straight into the folder, and more text than is kept in memory."""
        self.stop()
        with open(f"{self.dir.name}/log.jsonl", "a") as log:
            def add(path, data, at):
                where = Path(self.dir.name, "blobs", sha(data)[:2], sha(data))
                where.parent.mkdir(parents=True, exist_ok=True)
                where.write_bytes(data)
                log.write(json.dumps({"path": path, "sum": sha(data), "size": len(data), "at": at, "by": "", "saved": at}) + "\n")
            for i in range(4000):
                add(f"Notes/{i}.md", f"Note {i}\n".encode() + "some wörds here ".encode() * 100, 1000 + i)
                log.write(json.dumps({"path": f"Files/Pictures/é{i}/photo {i}.jpg", "sum": sha(b""), "size": 0, "at": i, "by": "", "saved": i}) + "\n")
            for i in range(60):
                add(f"Notes/big{i}.md", b"big %d\n" % i + os.urandom(2**18).hex().encode() + "ö".encode() * 2**16, i)
        self.start()
        find("warm up")
        start = time.time()
        titles("e"), titles("f")   # in nearly every one
        self.assertEqual((titles("note 3999 words"), titles("photo 3999"), len(find("o")[1])), (["Note 3999"], ["photo 3999.jpg"], 8))
        self.assertLess(time.time() - start, 1.5)
        self.assertEqual((titles("big 59")[0], "big 0" in titles("big 0")), ("big 59", False))   # the oldest don't fit
        if sys.platform == "linux":
            most = int(next(l for l in open(f"/proc/{self.p.pid}/status") if l.startswith("VmHWM")).split()[1])
            self.assertLess(most, 120000)

    def test_tools_that_look(self):
        put("Notes/a.md", "Café plans\n\nBring a torch".encode(), at=1000), put("Notes/Trips & more/50% #1?.md", b"Second\none", at=2000)
        put("Files/Docs/é 1.pdf", b"x", at=3000), put("Notes/other.txt", b"torch"), put("Phone/places.json", b"torch")
        before = files()
        self.assertEqual([t["name"] for t in rpc("tools/list")[1]["result"]["tools"]], ["find", "read_note", "recent", "add_note", "add_to_note"])
        cafe = {"title": "Café plans", "kind": "Note", "from": "Bring a torch", "when": "1970-01-01", "open": BASE + "/#Notes/a.md", "id": "Notes/a.md"}
        self.assertEqual((use("find", words="cafe torch"), use("find", words="nowhere")), ([cafe], []))
        pdf = {"title": "é 1.pdf", "kind": "File", "from": "Docs", "when": "1970-01-01", "open": BASE + "/#" + quote("Files/Docs/é 1.pdf")}
        self.assertEqual(use("find", words="pdf"), [pdf])
        r = use("recent")
        self.assertEqual(([n["id"] for n in r["notes"]], r["notes"][1], r["files"]), (["Notes/Trips & more/50% #1?.md", "Notes/a.md"], cafe, [pdf]))
        self.assertEqual(use("read_note", id="Notes/Trips & more/50% #1?.md"), {"title": "Second", "when": "1970-01-01", "text": "Second\none", "open": BASE + "/#" + quote("Notes/Trips & more/50% #1?.md")})
        for id_ in ("Notes/none.md", "Notes/other.txt", "Phone/places.json", "Files/Docs/é 1.pdf", "../log.jsonl", ""):
            self.assertIn("no such note", use("read_note", id=id_), id_)
        self.assertEqual((use("find"), use("find", words="a", more="b"), use("read_note", id=5)), ("Missing: words.", "There is no 'more' here.", "id must be of type string."))
        self.assertEqual(files(), before)

    def test_tools_with_long_and_many_notes(self):
        long = "Long\n" + "é123456789" * 1000
        put("Notes/long.md", long.encode()), put("Notes/huge.md", b"x" * (2**20 + 1))
        for i in range(12):
            put(f"Notes/{i}.md", b"Note %d" % i, at=i)
            put(f"Files/{i}", b"", at=i)
        one = use("read_note", id="Notes/long.md")
        two = use("read_note", id="Notes/long.md", start=8000)
        self.assertEqual((one["text"] + two["text"], one["more"], "more" in two), (long, "2005 more characters were left out. Go on with start 8000.", False))
        self.assertIn("over 1 MB", use("read_note", id="Notes/huge.md"))
        self.assertIn("over 1 MB", use("add_to_note", id="Notes/huge.md", text="a"))
        r = use("recent")
        self.assertEqual(([n["title"] for n in r["notes"]], [f["title"] for f in r["files"]]), (["Long"] + [f"Note {i}" for i in range(11, 4, -1)], [str(i) for i in range(11, 3, -1)]))

    def test_the_assistant_makes_a_note(self):
        put("Notes/old.md", b"Shopping\n\nEggs")
        before, text = files(), "Milk\n" + "é" * 19994 + "\n"
        says, answer = asks("add_note", title=" # Shopping\n list ", text=text)
        self.assertEqual(says, "Make a new note called “Shopping list”? This is its text:\n\n" + text.strip())
        self.assertEqual([answer(a).get("isError") for a in ("decline", "cancel")] + [answer(text="Something else").get("isError")], [None] * 3)
        self.assertEqual(files(), before)
        done = json.loads(answer()["content"][0]["text"])
        self.assertEqual((done["saved"], done["open"]), ("Shopping list", f"{BASE}/#{quote(done['id'])}"))
        self.assertRegex(done["id"], r"^Notes/\d{8}-\d{6}\.md$")
        self.assertEqual(call("GET", "/blob/" + files()["files"][done["id"]]["sum"])[1].decode(), "Shopping list\n\n" + text.strip())
        after = files()
        self.assertEqual((answer()["resultType"], files(), len(after["files"])), ("input_required", after, 2))   # a yes counts once
        self.assertTrue(asks("add_note", title="Gap", text="a\n  b\n\nc" + "\n \n" * 60 + "d\n")[0].endswith("text:\n\na\n  b\n\nc\n\nd"))   # nothing pushed out of sight
        says, answer = asks("add_note", title="Shopping", text="Bread")
        self.assertEqual(says, "Make a new note called “Shopping”? There is already a note with that name, and it stays as it is. This is its text:\n\nBread")
        more = [asks("add_note", title="Shopping", text=f"Bread {i}")[1] for i in range(4)]
        ids = [json.loads(a()["content"][0]["text"])["id"] for a in [answer, *more]]   # in the same second
        now = files()["files"]
        self.assertEqual((len(set(ids)), len(now), now["Notes/old.md"]["sum"]), (5, 7, sha(b"Shopping\n\nEggs")))
        for wrong in ({"title": " # ", "text": "a"}, {"title": "a", "text": " \n"}, {"title": "a" * 201, "text": "a"}, {"title": "a", "text": "a" * 20001}, {"title": "a"}, {"title": "a", "text": "\x00"}):
            self.assertIs(type(use("add_note", **wrong)), str)
        self.assertEqual(files()["files"], now)

    def test_the_assistant_adds_to_a_note(self):
        note = "Notes/Home/x.md"
        a = put(note, "\ufeffShopping\r\nEggs".encode(), at=1000)[1]["sum"]
        text = lambda: call("GET", "/blob/" + files()["files"][note]["sum"])[1].decode()
        says, answer = asks("add_to_note", id=note, text="Milk\nBread\n")
        self.assertEqual(says, "Add text at the end of the note “Shopping” in the folder “Home”, last changed on 1 January 1970? The note as it is now (version 1) is kept under Old versions. This is added:\n\nMilk\nBread")
        self.assertEqual((answer("decline")["resultType"], files()["files"][note]["sum"]), ("input_required", a))
        self.assertEqual(json.loads(answer()["content"][0]["text"]), {"saved": "Shopping", "id": note, "open": BASE + "/#" + quote(note)})
        self.assertEqual((answer()["resultType"], text()), ("input_required", "\ufeffShopping\r\nEggs\nMilk\nBread"))
        versions = call("GET", "/api/versions?" + urlencode({"path": note}))[1]["versions"]
        self.assertEqual(([v["sum"] for v in versions][1:], versions[0]["by"]), ([a], "web"))
        _, answer = asks("add_to_note", id=note, text="Tea")   # it changes before the yes, but looks the same in the question
        b = put(note, b"Shopping\nHam\n", versions[0]["sum"], at=versions[0]["at"])[1]["sum"]
        again = answer()
        self.assertEqual((again["resultType"], files()["files"][note]["sum"]), ("input_required", b))
        self.assertIn("(version 3)", again["inputRequests"]["yes"]["params"]["message"])
        self.assertFalse(asks("add_to_note", id=note, text="Tea")[1]()["isError"])
        self.assertEqual(text(), "Shopping\nHam\nTea")
        _, answer = asks("add_to_note", id=note, text="Jam")
        call("POST", "/api/delete?" + urlencode({"path": note, "base": files()["files"][note]["sum"]}))
        self.assertTrue(answer()["isError"])
        self.assertIn("no such note", use("add_to_note", id=note, text="Jam"))
        put("Notes/full.md", b"x" * (2**20 - 5))
        self.assertIn("over 1 MB", use("add_to_note", id="Notes/full.md", text="12345"))
        self.assertIn("no text", use("add_to_note", id="Notes/full.md", text="\n "))
        self.assertEqual(list(files()["files"]), ["Notes/full.md"])

    def test_a_change_at_the_very_last_moment(self):
        """After the yes was checked, but before it is written."""
        self.stop()
        subprocess.run([sys.executable, "-c", """
import mcp, server
put = lambda text, base: server.STORE.change("Notes/a.md", base, *server.whole(len(text), [text]), 1, "phone")["sum"]
a = put(b"One", None)
change = server.add_to_note("Notes/a.md", "more")
b = put(b"Two", a)
try:
    change.do()
except mcp.Wrong as e:
    assert "nothing was saved" in str(e)
else:
    raise SystemExit("it was overwritten")
assert server.STORE.now("Notes/a.md") == b
"""], cwd=HERE, env={**os.environ, "DATA": self.dir.name, "FILES": self.box.name, "SPARE": "0", "PYTHONDONTWRITEBYTECODE": "1"}, check=True, timeout=20)

    def test_who_may_use_the_tools(self):
        self.assertEqual(rpc("tools/list", {})[0], 403)
        self.assertEqual(rpc("tools/list", {"X-HomeOS": "1", "Host": "evil.example"})[0], 403)
        self.assertEqual(rpc("tools/call", able={}, name="add_note", arguments={"title": "a", "text": "b"})[0], 400)
        self.assertEqual(rpc("tools/call", name="delete", arguments={})[0], 400)
        self.assertEqual((call("POST", "/mcp", b" " * (2**16 + 1))[0], call("POST", "/mcp", b"{")[0]), (413, 400))
        self.assertEqual(call("POST", "/mcp", b'{"jsonrpc": "2.0", "method": "notifications/initialized"}'), (202, b""))
        self.assertEqual(files()["files"], {})

    def test_found_things_open(self):
        put("Notes/20260101-100000.md", "Café plans\n\nBring a torch".encode()), put("Notes/Trips & more/50% #1?.md", b"Second\none")
        put("Files/Docs/taxes 2026/é 100% #1?.pdf", b"x"), put("Files/top", b"x")
        things = []
        for q in ("cafe", "second", "taxes", "top"):
            t, = find(q)[1]
            path = unquote(t["open"][1:])
            text = call("GET", "/blob/" + files()["files"][path]["sum"])[1].decode()
            things.append({**t, "name": path.split("/")[-1], "text": text})
        made = json.loads(asks("add_note", title="Made by the assistant", text="Hello")[1]()["content"][0]["text"])   # a whole address, which starts with BASE
        things.append({"kind": "Note", "open": made["open"].removeprefix(BASE + "/"), "name": "", "text": "Made by the assistant\n\nHello"})
        if subprocess.run(["node", "-e", 'require(process.env.PLAYWRIGHT || "playwright")'], capture_output=True, cwd=HERE).returncode if shutil.which("node") else True:
            self.skipTest("the page was NOT checked: node or Playwright is missing")
        p = subprocess.run(["node", "test-page.js", f"http://localhost:{PORT}{BASE}/", json.dumps(things)], capture_output=True, text=True, cwd=HERE, timeout=180)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


unittest.main()
