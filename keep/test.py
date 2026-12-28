"""Runs the real server on a throwaway folder. python3 test.py (the page is checked in a browser)"""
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
from urllib.parse import urlencode

HERE, PORT = Path(__file__).parent, 37000
sha = lambda b: hashlib.sha256(b).hexdigest()


def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=10)
    c.request(method, path, body, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data


def put(path, body, base="", **q):
    return call("POST", "/api/put?" + urlencode({"path": path, "base": base, "by": "phone", **q}), body)


def files(under=""):
    return call("GET", "/api/files?" + urlencode({"under": under}))[1]


class Test(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.start()

    def start(self):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], env={**os.environ, "DATA": self.dir.name, "PORT": str(PORT)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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

    def test_damage_in_the_middle_stops_it(self):
        put("n", b"one")
        self.stop()
        log = Path(self.dir.name, "log.jsonl")
        log.write_bytes(b"garbage\n" + log.read_bytes())
        p = subprocess.run([sys.executable, HERE / "server.py"], env={**os.environ, "DATA": self.dir.name, "PORT": str(PORT)}, capture_output=True, timeout=10)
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
        self.assertEqual([p for p in Path(self.dir.name, "blobs").rglob("*") if p.is_file()], [])

    def test_refusals(self):
        for path in ("../x", "/x", "a//b", "a/../b", "", "a\nb", "x" * 501):
            self.assertEqual(put(path, b"x")[0], 400, path)
        self.assertEqual(call("POST", "/api/put?path=n", b"x")[0], 400)   # must say what it last saw
        self.assertEqual(call("POST", "/api/put?path=n&base=", b"x", {})[0], 403)
        self.assertEqual(call("GET", "/api/files", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("GET", "/blob/../../etc/passwd")[0], 400)
        self.assertEqual(call("GET", "/blob/" + "0" * 64)[0], 404)


unittest.main()
