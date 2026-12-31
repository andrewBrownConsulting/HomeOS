"""Runs the real service in front of a made-up Claude API, so it costs nothing. python3 test.py, and with BASE_PATH=/claude."""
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
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 36400)), os.environ.get("BASE_PATH", "")
KEY, OPUS, HAIKU = "sk-ant-api03-" + "a" * 40, "claude-opus-5-6", "claude-haiku-5-5"
PASSES = {"paper": "p" * 64, "cards": "c" * 64}


class Claude(BaseHTTPRequestHandler):
    protocol_version, asked, say, models = "HTTP/1.1", [], None, 200

    def do_GET(self):
        Claude.asked.append((self.path, dict(self.headers), None))
        self.answer(Claude.models, {})

    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Claude.asked.append((self.path, dict(self.headers), q))
        self.answer(*Claude.say(q))

    def answer(self, code, body, cut=False):
        if not code:
            self.close_connection = True
            return
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/event-stream" if isinstance(body, bytes) else "application/json")
        self.send_header("Content-Length", str(len(data) + (100 if cut else 0)))
        self.end_headers()
        self.wfile.write(data)
        if cut:
            self.close_connection = True

    def log_message(self, *args):
        pass


def said(**usage):
    return 200, {"type": "message", "content": [], "usage": {"input_tokens": 10000, "output_tokens": 2000, **usage}}


def streamed(end=True):
    events = [{"type": "message_start", "message": {"usage": {"input_tokens": 50000, "output_tokens": 1, "cache_read_input_tokens": 0}}}, {"type": "content_block_delta", "delta": {"text": "é\u2028"}},
              {"type": "message_delta", "usage": {"output_tokens": 5000, "input_tokens": None, "server_tool_use": {"web_search_requests": 2}}}, *([{"type": "message_stop"}] if end else [{"type": "error", "error": {"type": "overloaded_error"}}])]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode()


def refusal(code, message="no"):
    return code, {"type": "error", "error": {"type": "x", "message": message}}


def call(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        c.request(method, path, json.dumps(body) if body is not None else None, {"Host": "localhost", **(headers or {})})
        r = c.getresponse()
        data = r.read()
        return r.status, json.loads(data) if "json" in r.headers.get("Content-Type", "") and data else data
    finally:
        c.close()


site = lambda method="GET", path="/api/key", body=None, **h: call(PORT, method, BASE + path, body, {"X-HomeOS": "1", **h})
question = lambda model=OPUS, most=4000, **more: {"model": model, "max_tokens": most, "messages": [{"role": "user", "content": "Hello"}], **more}
ask = lambda q=None, app="paper", **h: call(PORT + 1, "POST", "/v1/messages", q or question(), {"x-api-key": PASSES.get(app, app), "anthropic-version": "2023-06-01", **h})
about = lambda app="paper": call(PORT + 1, "GET", "/about", None, {"x-api-key": PASSES.get(app, app)})[1]
no = lambda why: {"type": "error", "error": {"type": "homeos", "message": why}}


class Service(unittest.TestCase):
    def setUp(self):
        Claude.asked, Claude.say, Claude.models = [], lambda q: said(), 200
        self.dir = tempfile.TemporaryDirectory()
        self.upstream = ThreadingHTTPServer(("127.0.0.1", PORT + 2), Claude)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.start()

    def start(self, **env):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, "DATA": self.dir.name, "PORT": str(PORT), "APPS_PORT": str(PORT + 1),
            "UPSTREAM": f"http://127.0.0.1:{PORT + 2}", "CLAUDE_LIMITS": "paper=10", "CLAUDE_APPS": json.dumps(PASSES), "PUBLIC_HOST": "", "BASE_PATH": BASE, **env})
        for _ in range(100):
            try:
                if site(path="/api/health", Host=env.get("PUBLIC_HOST") or "localhost")[0]:
                    return
            except OSError:
                time.sleep(.05)
        self.fail("didn't start")

    def stop(self):
        self.p.kill()
        self.p.wait()
        said = self.p.stdout.read()
        self.p.stdout.close()
        return said

    def tearDown(self):
        said = self.stop()
        self.upstream.shutdown(), self.upstream.server_close(), self.dir.cleanup()
        self.assertNotIn("Traceback", said)
        self.assertNotIn(KEY, said)

    def key(self):
        self.assertEqual(site("POST", body={"key": KEY})[0], 200)
        Claude.asked.clear()

    def sql(self, sql, *args):
        db = sqlite3.connect(self.dir.name + "/claude.db", isolation_level=None, timeout=10)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def test_the_key(self):
        self.assertEqual((site()[1]["set"], about()["set"], ask()), (False, False, (403, no("nokey"))))
        for bad in ("nonsense", "sk-ant-short", KEY + " x", KEY + "\n\nx"):
            self.assertEqual(site("POST", body={"key": bad})[0], 422)
        self.assertEqual([site("POST", body=b)[0] for b in ({}, [], {"key": 1})], [400] * 3)
        self.assertEqual((site("POST", body={"key": KEY}, **{"X-HomeOS": "0"})[0], site("POST", body={"key": KEY}, Host="evil.example")[0], site("POST", body={"key": "x" * 5000})[0], Claude.asked), (403, 403, 413, []))
        for Claude.models, want in ((401, 422), (500, 503)):
            self.assertEqual((site("POST", body={"key": KEY})[0], site()[1]["set"]), (want, False))
        Claude.models = 200
        code, got = site("POST", body={"key": f" {KEY} "})
        kept = Path(self.dir.name, "claude.key")
        self.assertEqual((code, got["set"], KEY in json.dumps([got, site()[1], about()]), kept.read_text(), kept.stat().st_mode & 0o777), (200, True, False, KEY, 0o600))
        self.stop(), self.start()
        self.assertTrue(site()[1]["set"] and about()["since"])
        self.assertEqual((site("POST", body={"key": ""})[1]["set"], kept.exists(), about()["set"]), (False, False, False))

    def test_asking(self):
        self.key()
        code, got = ask(**{"anthropic-beta": "x"})
        (path, headers, q), = Claude.asked
        self.assertEqual((code, got, path, q, headers["x-api-key"], headers["anthropic-beta"], PASSES["paper"] in json.dumps(headers)), (200, said()[1], "/v1/messages", question(), KEY, "x", False))
        self.assertEqual((about()["spent"], about()["trouble"], about("cards")["spent"]), (.08, "", 0))   # each its own
        Claude.say = lambda q: (200, streamed())
        self.assertEqual(ask(question(stream=True), "cards"), (200, streamed()))
        self.assertAlmostEqual(about("cards")["spent"], .2 + .1 + .02)
        paper, cards = site()[1]["apps"]
        self.assertEqual((paper["name"], paper["spent"], paper["monthly"], cards["monthly"], cards["working"], bool(cards["at"])), ("paper", .08, 10, 5, False, True))

    def test_prices(self):
        self.key()
        for usage, model, cost in (({"cache_creation_input_tokens": 1000, "cache_read_input_tokens": 100000}, OPUS, .04 + .005 + .02 + .04), ({}, HAIKU, .002), ({"input_tokens": 100000}, HAIKU, .011), ({"input_tokens": 100001}, HAIKU, .055),
                                   ({"input_tokens": 1, "cache_read_input_tokens": 100000}, HAIKU, 5 * (.0001 * .001 + .001 + .001))):
            self.sql("DELETE FROM call")
            Claude.say = lambda q: said(**usage)
            ask(question(model))
            self.assertAlmostEqual(self.sql("SELECT cost FROM call")[0][0], cost, 6)

    def test_who_may_ask_what(self):
        self.key()
        self.assertEqual([ask(app=a)[0] for a in ("", "nobody", KEY)], [403] * 3)
        self.assertEqual([call(PORT + 1, "GET", "/about", None, {"Authorization": "Bearer " + p})[0] for p in (PASSES["paper"], "nobody", "")], [200, 403, 403])   # the way Anthropic's library gives it
        self.assertEqual([call(PORT + 1, m, p, {}, {"x-api-key": PASSES["paper"]})[0] for m, p in (("GET", "/api/key"), ("POST", "/api/key"), ("POST", "/v1/files"), ("GET", "/v1/models"))], [404] * 4)   # an app can't change the key
        web = {"type": "web_search_20260318", "name": "web_search"}
        for q in (question("claude-fable-5-2"), question(most=0), question(most=10**6), question(most="5"), question(speed="fast"), question(service_tier="priority"), question(tools=[{"type": "code_execution_20260120", "name": "x"}]), question(tools=[web]), question(tools=[{**web, "max_uses": 99}]), [], {}, question(tools=[1])):
            self.assertEqual((ask(q or [[]])[0], Claude.asked), (400, []), q)
        self.assertEqual(ask(question(tools=[{**web, "max_uses": 4}, {"name": "find", "input_schema": {}}]))[0], 200)
        try:
            self.assertEqual(ask(question(messages="x" * 5 * 2**20))[0], 413)
        except OSError:   # it may hang up while the rest is still being sent
            pass
        self.assertEqual(len(Claude.asked), 1)

    def test_never_past_the_money(self):
        self.key()
        self.sql("INSERT INTO call (at, month, app, model, cost, state) VALUES (?, strftime('%Y-%m'), 'paper', '', 7.95, 'before')", time.time())
        self.assertEqual((ask(**{"X-Leave": "2"}), about()["trouble"]), ((402, no("money")), ""))   # what is kept for something else isn't trouble
        self.assertEqual(ask()[0], 200)
        self.sql("UPDATE call SET cost = 9.95 WHERE state = 'before'")
        self.assertEqual((ask(), about()["trouble"], ask(app="cards")[0], len(Claude.asked)), ((402, no("money")), "money", 200, 2))
        self.sql("UPDATE call SET month = '2020-01'")
        self.assertEqual((about()["spent"], about()["trouble"], ask()[0]), (0, "", 200))   # a new month
        self.sql("DELETE FROM call")
        Claude.asked.clear()
        Claude.say = lambda q: time.sleep(1) or said()
        with ThreadPoolExecutor(20) as pool:   # all at once, at 1.28 dollars put aside for each
            codes = [r[0] for r in pool.map(lambda _: ask(question(most=64000)), range(20))]
        self.assertEqual((codes.count(200), codes.count(402), len(Claude.asked)), (7, 13, 7))

    def test_when_it_goes_wrong(self):
        self.key()
        aside = (len(json.dumps(question())) / 2 * 1.25 * 4e-6) + 4000 * 20e-6
        for say, code, why, cost in ((refusal(401), 401, "key", 0), (refusal(402), 402, "credit", 0), (refusal(400, "Your credit balance is too low"), 400, "credit", 0), (refusal(400), 400, "refused", 0), (refusal(529), 529, "busy", 0),
                                     ((0, 0), None, "away", aside), ((200, b"data: x", True), None, "away", aside), ((200, streamed(False)), 200, "away", aside)):
            self.sql("DELETE FROM call")
            Claude.say = lambda q: say
            try:
                got = ask()
            except (OSError, http.client.HTTPException):   # it hangs up too, so the app knows it may be charged
                got = None, None
            self.assertEqual((got[0], about()["trouble"]), (code, why))
            self.assertAlmostEqual(about()["spent"], cost, 4)
            if code and code != 200:
                self.assertEqual(got[1], say[1])
        site("POST", body={"key": KEY})
        self.assertEqual(about()["trouble"], "")   # a new key
        self.upstream.shutdown(), self.upstream.server_close()
        spent = about()["spent"]
        self.assertEqual((ask(), about()["trouble"], about()["spent"]), ((502, no("away")), "away", spent))   # never got there, so it's free
        self.upstream = ThreadingHTTPServer(("127.0.0.1", PORT + 2), Claude)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()

    def test_the_app_leaves(self):
        self.key()
        Claude.say = lambda q: time.sleep(1) or (200, streamed())
        c = http.client.HTTPConnection("127.0.0.1", PORT + 1)
        c.request("POST", "/v1/messages", json.dumps(question()), {"x-api-key": PASSES["paper"]})
        time.sleep(.4)
        self.assertTrue(site()[1]["apps"][0]["working"])
        c.close()
        time.sleep(1.2)
        self.assertEqual((about()["spent"], about()["working"]), (.32, False))   # still counted right

    def test_a_restart_halfway(self):
        self.key()
        Claude.say = lambda q: time.sleep(2) or said()
        threading.Thread(target=lambda: self.assertRaises(Exception, ask), daemon=True).start()
        time.sleep(.5)
        self.stop(), self.start()
        self.assertEqual((about()["spent"] > .08, about()["working"], about()["trouble"]), (True, False, "away"))

    def test_the_site(self):
        self.assertEqual((site(path="/server.py")[0], site(path="/api/nothing", method="POST", body={})[0], site(Host="evil.example")[0]), (404, 404, 403))
        self.assertEqual(site(path="/")[0], 302 if BASE else 404)
        self.stop(), self.start(PUBLIC_HOST="home.example.com", SITE_NAME="localhost")
        self.assertEqual((site()[0], site(Host="home.example.com")[0]), (403, 200))
        self.stop(), self.start(PUBLIC_HOST="home.example.com", SITE_NAME="192.0.2.1")   # as it is for someone on an app's network
        self.assertEqual((site(Host="home.example.com")[0], site("POST", body={"key": ""}, Host="home.example.com")[0]), (403, 403))


if __name__ == "__main__":
    ThreadingHTTPServer.request_queue_size = 64
    unittest.main()
