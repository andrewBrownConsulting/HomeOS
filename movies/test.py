"""Runs the real server on a throwaway folder, with films made by ffmpeg. python3 test.py, and with BASE_PATH=/movies.
The page is checked in a real browser if node and Playwright are there (PLAYWRIGHT=its folder; SHOTS=a folder for pictures of it)."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 37200)), os.environ.get("BASE_PATH", "")
MADE = tempfile.TemporaryDirectory()
SRC = ["-f", "lavfi", "-i", "testsrc2=s=320x180:d=20:r=10", "-f", "lavfi", "-i", "sine=d=20"]
FILMS = {"The.Long.Film.1999.1080p.x264.mkv": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3"], "good.mp4": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
         "old.avi": ["-c:v", "mpeg4", "-c:a", "mp3"], "ten.mkv": ["-c:v", "libx264", "-pix_fmt", "yuv420p10le", "-c:a", "aac"], "hevc.mkv": ["-c:v", "libx265", "-x265-params", "log-level=none", "-c:a", "aac"],
         "sound.mp4": ["-map", "1", "-c:a", "aac"], "web.webm": ["-c:v", "libvpx", "-c:a", "libopus"]}


def made(name):
    path = Path(MADE.name, name)
    if not path.exists():
        subprocess.run(["ffmpeg", "-v", "error", *SRC, *FILMS[name], str(path)], check=True)
    return path


def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=20)
    c.request(method, BASE + path, json.dumps(body).encode() if isinstance(body, dict) else body, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if data and r.headers["Content-Type"] == "application/json" else data


class Test(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.data, self.files = Path(self.dir.name, "data"), Path(self.dir.name, "files")
        self.data.mkdir(), self.files.mkdir()
        self.start()

    def tearDown(self):
        self.stop()
        self.dir.cleanup()

    def start(self, **env):
        env = {**os.environ, "DATA": str(self.data), "FILES": str(self.files), "LISTEN": str(PORT), "SPARE": "0", "BASE_PATH": BASE, "PUBLIC_HOST": "", **env}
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

    def begin(self, name, size, modified=5):
        return call("POST", "/api/begin", {"name": name, "size": size, "modified": modified})

    def upload(self, name, data=None, step=10**5):
        data = data or made(name).read_bytes()
        id = self.begin(name, len(data))[1]["id"]
        for at in range(0, len(data), step):
            code, got = call("POST", f"/api/piece/{id}?from={at}", data[at:at + step])
            self.assertEqual((code, got["got"]), (200, min(at + step, len(data))))
        self.assertTrue(got["done"])
        return id

    def film(self, id):
        return next((m for m in call("GET", "/api/movies")[1]["movies"] if m["id"] == id), None)

    def part(self, name):
        return next(p for p in call("GET", "/api/movies")[1]["parts"] if p["name"] == name)

    def settled(self, id):
        for _ in range(200):
            if (m := self.film(id))["state"] in ("ready", "failed"):
                return m
            time.sleep(.1)
        self.fail(m)

    def streams(self, id):
        path = next((self.files / "films").glob(id + ".*"))
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
        return path.suffix, out.split()

    def test_ready(self):
        """What can be played as it is stays exactly the same, and what only needs another container gets one."""
        id = self.upload("good.mp4")
        m = self.settled(id)
        self.assertEqual((m["state"], m["title"], m["picture"], round(m["long"])), ("ready", "good", True, 20))
        self.assertEqual((self.files / f"films/{id}.mp4").read_bytes(), made("good.mp4").read_bytes())
        id = self.upload("The.Long.Film.1999.1080p.x264.mkv")
        self.assertEqual(self.settled(id)["title"], "The Long Film (1999)")
        self.assertEqual(self.streams(id), (".mp4", ["h264", "aac"]))
        self.assertEqual(self.streams(self.settled(self.upload("hevc.mkv"))["id"]), (".mp4", ["hevc", "aac"]))
        self.assertEqual(self.streams(self.settled(self.upload("web.webm"))["id"]), (".webm", ["vp8", "opus"]))
        self.assertEqual(list((self.files / "parts").iterdir()), [])
        self.assertEqual([p["state"] for p in call("GET", "/api/movies")[1]["parts"]][:2], ["ok", "ok"])
        self.assertEqual(call("GET", "/api/find?q=long+film")[1][0]["open"], "#play/" + id)
        self.assertEqual(call("GET", "/api/find?q=nothing")[1], [])

    def test_failed(self):
        """What can't be played says why, and can be fetched again or deleted."""
        for name, why in (("old.avi", "DivX"), ("ten.mkv", "10-bit"), ("sound.mp4", "no picture")):
            m = self.settled(self.upload(name))
            self.assertEqual(m["state"], "failed")
            self.assertIn(why, m["why"])
        m = self.settled(self.upload("junk.mp4", b"junk" * 1000))
        self.assertIn("damaged", m["why"])
        self.assertEqual(self.part("Getting ready")["state"], "bad")
        self.assertEqual(call("GET", f"/film/{m['id']}?save=1"), (200, b"junk" * 1000))
        self.assertEqual(call("POST", "/api/retry/" + m["id"], {})[0], 200)
        self.assertEqual(self.settled(m["id"])["state"], "failed")

    def test_playlist(self):
        """A file that points at other files on the server is never followed."""
        secret = made("good.mp4")
        for text in (f"#EXTM3U\n#EXT-X-TARGETDURATION:20\n#EXTINF:20,\n{secret}\n#EXT-X-ENDLIST\n", f"ffconcat version 1.0\nfile '{secret}'\n"):
            self.assertEqual(self.settled(self.upload(f"x{len(text)}.mp4", text.encode()))["state"], "failed")

    def test_interrupted(self):
        data = made("good.mp4").read_bytes()
        id = self.begin("good.mp4", len(data))[1]["id"]
        call("POST", f"/api/piece/{id}?from=0", data[:1000])
        s = socket.create_connection(("localhost", PORT))   # a connection that breaks in the middle of a piece
        s.sendall(f"POST {BASE}/api/piece/{id}?from=1000 HTTP/1.1\r\nHost: localhost\r\nX-HomeOS: 1\r\nContent-Length: 5000\r\n\r\n".encode() + data[1000:1700])
        time.sleep(.3)
        self.assertEqual(call("POST", f"/api/piece/{id}?from=1000", b"x")[0], 409)   # one at a time
        s.close()
        time.sleep(.3)
        self.assertEqual(self.begin("good.mp4", len(data))[1], {"id": id, "got": 1700, "done": False})
        self.stop(), self.start()   # and the server restarts
        self.assertEqual(self.begin("good.mp4", len(data))[1]["got"], 1700)
        self.assertEqual(call("POST", f"/api/piece/{id}?from=5", b"x")[1]["got"], 1700)
        self.assertEqual(call("POST", f"/api/piece/{id}?from=1700", data[1700:])[1]["done"], True)
        self.assertEqual(self.settled(id)["state"], "ready")
        self.assertEqual((self.files / f"films/{id}.mp4").read_bytes(), data)
        self.assertTrue(self.begin("good.mp4", len(data))[1]["done"])   # the same one again isn't sent twice
        self.assertNotEqual(self.begin("good.mp4", len(data) + 1)[1]["id"], id)

    def test_stopped(self):
        """An upload nobody goes on with says so, and one cut short while being made ready is done again after a restart."""
        import sqlite3
        id = self.begin("half.mp4", 1000)[1]["id"]
        call("POST", f"/api/piece/{id}?from=0", b"x" * 500)
        self.assertEqual(self.part("Uploads")["state"], "busy")
        with sqlite3.connect(self.data / "movies.db") as db:
            db.execute("UPDATE movie SET touched = touched - 1000")
        self.assertEqual(self.part("Uploads"), {"name": "Uploads", "state": "bad", "text": "half, 50%, stopped. Choose the same file again to carry on"})
        good = self.upload("good.mp4")
        self.settled(good)
        self.stop()
        with sqlite3.connect(self.data / "movies.db") as db:
            db.execute("UPDATE movie SET state = 'working' WHERE id = ?", (good,))
            db.execute("UPDATE movie SET touched = 5 WHERE id = ?", (id,))
        self.start()
        self.assertEqual(self.settled(good)["state"], "ready")
        self.assertIsNone(self.film(id))   # too old
        self.assertEqual(list((self.files / "parts").iterdir()), [])

    def test_no_drive(self):
        id = self.settled(self.upload("good.mp4"))["id"]
        self.files.rename(self.dir.name + "/away")
        self.files.mkdir()
        self.assertEqual(self.begin("x.mp4", 5)[0], 503)
        self.assertEqual(call("GET", "/film/" + id)[0], 503)
        self.assertEqual((self.part("Storage")["state"], self.film(id)["state"]), ("bad", "ready"))
        self.stop(), self.start()   # a restart doesn't take the empty folder for the drive
        self.assertEqual(self.part("Storage")["state"], "bad")
        self.assertEqual(list(self.files.iterdir()), [])
        self.files.rmdir(), Path(self.dir.name, "away").rename(self.files)
        self.assertEqual(call("GET", "/film/" + id)[0], 200)

    def test_full(self):
        self.stop(), self.start(SPARE=str(2**60))
        self.assertEqual(self.begin("x.mp4", 5)[0], 507)

    def test_watch(self):
        data, id = made("good.mp4").read_bytes(), self.settled(self.upload("good.mp4"))["id"]
        self.assertEqual(call("GET", "/film/" + id, headers={"Range": "bytes=10-19"}), (206, data[10:20]))
        self.assertEqual(call("GET", "/film/" + id, headers={"Range": "bytes=-5"}), (206, data[-5:]))
        self.assertEqual(call("GET", "/film/" + id, headers={"Range": "bytes=999999999-"})[0], 416)
        call("POST", "/api/place/" + id, {"at": 7.5})
        self.assertEqual(self.film(id)["place"], 7.5)
        call("POST", "/api/place/" + id, {"at": 19.9})
        self.assertEqual((self.film(id)["place"], bool(self.film(id)["watched"])), (0, True))
        for bad in (-1, 1e9, "x", None):
            self.assertEqual(call("POST", "/api/place/" + id, {"at": bad})[0], 400)
        call("POST", "/api/title/" + id, {"title": " A  <b>name "})
        self.assertEqual(self.film(id)["title"], "A <b>name")

    def test_delete(self):
        id = self.settled(self.upload("good.mp4"))["id"]
        self.assertEqual(call("POST", "/api/wipe/" + id, {})[0], 409)   # only from among the deleted
        call("POST", "/api/delete/" + id, {})
        self.assertIsNone(self.film(id))
        self.assertEqual(call("GET", "/api/movies")[1]["gone"][0]["id"], id)
        call("POST", "/api/restore/" + id, {})
        self.assertEqual(self.film(id)["state"], "ready")
        call("POST", "/api/delete/" + id, {}), call("POST", "/api/wipe/" + id, {})
        self.assertEqual((call("GET", "/api/movies")[1]["gone"], list((self.files / "films").iterdir()), call("GET", "/picture/" + id)[0]), ([], [], 404))

    def test_refused(self):
        self.assertEqual(call("POST", "/api/begin", {"name": "x", "size": 5, "modified": 1}, {})[0], 403)
        self.assertEqual(call("GET", "/", headers={"Host": "evil.example"})[0], 403)
        for body in ({"name": "x"}, {"name": "x", "size": "5", "modified": 1}, {"name": "", "size": 5, "modified": 1}, {"name": "x", "size": 0, "modified": 1}):
            self.assertEqual(call("POST", "/api/begin", body)[0], 400)
        id = self.begin("../../x.mp4", 5)[1]["id"]
        self.assertEqual(self.film(id)["name"], "x.mp4")
        self.assertEqual(call("POST", f"/api/piece/{id}?from=0", b"123456")[0], 400)   # more than it said
        self.assertEqual(call("GET", "/film/" + id)[0], 404)
        self.assertEqual(call("GET", "/film/../../etc/passwd")[0], 404)

    def test_page(self):
        try:
            subprocess.run(["node", "-e", 'require(process.env.PLAYWRIGHT || "playwright")'], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("The page was NOT checked: node or Playwright is missing")
        for name in FILMS:
            made(name)
        self.assertEqual(subprocess.run(["node", str(HERE / "test-page.js"), f"http://localhost:{PORT}{BASE}/", MADE.name]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
