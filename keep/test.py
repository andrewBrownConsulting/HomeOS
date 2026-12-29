"""Runs the real server on a throwaway folder. python3 test.py, and with BASE_PATH=/notes, as on a shared site (the page is checked in a browser)"""
import hashlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlencode

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37000)), os.environ.get("BASE_PATH", "")
sha = lambda b: hashlib.sha256(b).hexdigest()
BIG = os.urandom(3 * 10**6)   # over 1 MB, so it goes to the folder for big files


def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=10)
    c.request(method, BASE + path, body, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data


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


unittest.main()
