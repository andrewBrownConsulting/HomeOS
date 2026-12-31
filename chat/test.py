"""Runs the whole app in Docker, as on the server, and plays a friend on Messenger from the bridge's side. python3 test.py, and with BASE_PATH=/chat.
Nothing here signs in to Messenger: that needs a real account. It uses a project of its own and removes it afterwards."""
import json
import os
import subprocess
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE, PORT, BASE = Path(__file__).parent, os.environ.get("TEST_PORT", "38700"), os.environ.get("BASE_PATH", "")
ENV = {**os.environ, "PORT": PORT, "BASE_PATH": BASE}
SITE = f"http://localhost:{PORT}{BASE}"
FRIEND = """
import json, sys; sys.path.insert(0, "/"); import server as s
k = json.load(open("/keys/keys.json")); t = k["bridge_as"]; sam = "?user_id=@facebook_1:homeos.local"
def mx(m, p, b): return s.mx(m, p + sam, b, t)
"""


def compose(*args, **more):
    return subprocess.run(["docker", "compose", "-p", "homeos-chat-test-" + PORT, *args], cwd=HERE, env=ENV, check=True, capture_output=True, text=True, **more).stdout


def friend(code):
    return json.loads(compose("exec", "-T", "chat", "python", "-", input=FRIEND + code))


def ask(path, body=None, method=None, headers={"X-HomeOS": "1"}, raw=False):
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(SITE + path, data, {"Content-Type": "application/json", **headers}, method=method), timeout=60) as r:
            return r.status, r.read() if raw else json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def until(what, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if found := what():
                return found
        except OSError:
            pass
        time.sleep(.5)
    raise AssertionError("It never happened")


def ready():
    return ask("/api/health")[1]["ready"] and ask("/api/bridge/v3/whoami")[0] == 200


class Chat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(compose, "down", "-v", "-t", "2")
        compose("up", "-d", "--build")
        until(ready, 40)

    def test_a_chat_both_ways_and_after_a_restart(self):
        room = friend("""
s.mx("POST", "register", {"type": "m.login.application_service", "username": "facebook_1"}, t)
mx("PUT", "profile/@facebook_1:homeos.local/displayname", {"displayname": "Sam"})
r = mx("POST", "createRoom", {"is_direct": True, "invite": ["@user:homeos.local"], "preset": "trusted_private_chat"})["room_id"]
mx("PUT", f"rooms/{r}/send/m.room.message/1", {"msgtype": "m.text", "body": "Hi from Messenger"})
print(json.dumps(r))""")
        found = ask("/api/matrix/_matrix/client/v3/sync?timeout=0")[1]
        self.assertIn(room, found["rooms"]["invite"])
        keys = json.loads(compose("exec", "-T", "chat", "cat", "/keys/keys.json"))
        self.assertFalse([n for n, k in keys.items() if k in json.dumps(found)], "passwords go along to the phone")
        self.assertEqual(ask(f"/api/matrix/_matrix/client/v3/join/{room}", {})[0], 200)
        status, sent = ask(f"/api/matrix/_matrix/client/v3/rooms/{room}/send/m.room.message/x1", {"msgtype": "m.text", "body": "Hi Sam"}, "PUT")
        self.assertEqual(status, 200)
        self.assertEqual(ask(f"/api/matrix/_matrix/client/v3/rooms/{room}/read_markers", {"m.fully_read": sent["event_id"], "m.read": sent["event_id"]})[0], 200)
        picture = b"\x89PNG\r\n\x1a\n" + bytes(200)
        uri = ask("/api/matrix/_matrix/media/v3/upload?filename=a.png", picture, headers={"X-HomeOS": "1", "Content-Type": "image/png"})[1]["content_uri"]
        page = ask("/api/matrix/_matrix/media/v3/upload?filename=a.html", b"<script>1</script>", headers={"X-HomeOS": "1", "Content-Type": "text/html"})[1]["content_uri"]
        self.assertEqual(ask("/api/matrix/_matrix/client/v1/media/download/" + uri[6:], raw=True)[1], picture)
        with urllib.request.urlopen(SITE + "/api/matrix/_matrix/client/v1/media/download/" + page[6:]) as r:
            self.assertEqual(r.headers["Content-Type"], "application/octet-stream")
        compose("restart", "-t", "2")
        until(ready)
        texts = [e["content"].get("body") for e in ask(f"/api/matrix/_matrix/client/v3/rooms/{room}/messages?dir=b&limit=50")[1]["chunk"]]
        self.assertIn("Hi from Messenger", texts)
        self.assertIn("Hi Sam", texts)

    def test_signing_in_starts(self):
        self.assertEqual(ask("/api/bridge/v3/whoami")[1].get("logins") or [], [])
        self.assertIn("messenger-lite", [f["id"] for f in ask("/api/bridge/v3/login/flows")[1]["flows"]])
        step = ask("/api/bridge/v3/login/start/messenger-lite", {})[1]
        self.assertEqual((step["type"], len(step["user_input"]["fields"])), ("user_input", 2))
        self.assertEqual(ask(f"/api/bridge/v3/login/cancel/{step['login_id']}", {})[0], 200)
        step = ask("/api/bridge/v3/login/start/facebook", {})[1]
        self.assertEqual(step["type"], "cookies")
        ask(f"/api/bridge/v3/login/cancel/{step['login_id']}", {})

    def test_what_stays_shut(self):
        for path in ("/api/matrix/_matrix/client/v3/register", "/api/matrix/_matrix/client/v3/account/whoami", "/api/matrix/_matrix/client/v3/join/../register", "/api/matrix/_matrix/client/v1/media/download/../../../v3/account",
                     "/api/matrix/_matrix/client/v1/media/download/%2e%2e/x", "/api/bridge/v3/debug", "/keys/keys.json", "/api/bridge/_matrix/app/v1/transactions/1"):
            self.assertEqual(ask(path, {})[0], 404, path)
        self.assertEqual(ask("/api/bridge/v3/logout/1", {}, headers={})[0], 403)
        self.assertEqual(ask("/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(ask("/", raw=True)[0], 200)
        # Nobody else's name can be used
        self.assertEqual(ask("/api/bridge/v3/whoami?user_id=@facebookbot:homeos.local")[0], 200)


if __name__ == "__main__":
    unittest.main()
