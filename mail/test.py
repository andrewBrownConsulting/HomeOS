"""Runs the real server against a stand-in mail server on this computer. python3 test.py, and with BASE_PATH=/mail, as on a shared site.
Nothing here ever connects to a real mail server. Everything goes over TLS with a certificate made for this one run."""
import base64
import contextlib
import email
import http.client
import json
import os
import re
import shlex
import socketserver
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

HERE, PORT, BASE = Path(__file__).parent, int(os.environ.get("TEST_PORT", 38600)), os.environ.get("BASE_PATH", "")
OWN = tempfile.TemporaryDirectory()
CERT, KEY = OWN.name + "/cert.pem", OWN.name + "/key.pem"
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", KEY, "-out", CERT, "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, stderr=subprocess.DEVNULL)
ME, PASSWORD = "me@home.example", "correct horse 42"
os.environ.update(DATA=OWN.name, PACE="0.02", TEST_CA=CERT)
import server   # noqa: E402  for the parts that need no mail server

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
NOW, DAY = time.time(), 86400


# ---- The stand-in

class Box:
    def __init__(self, flags=""):
        self.flags, self.validity, self.next, self.mail = flags, 7, 1, {}


class Post:
    """One mailbox with its folders, and what the stand-in should do wrong."""
    def __init__(self, gmail=False, caps="IDLE MOVE UIDPLUS", special=True):
        self.lock, self.gmail, self.password, self.caps = threading.RLock(), gmail, PASSWORD, caps + (" X-GM-EXT-1" if gmail else "")
        self.folders = {"INBOX": Box(), "[Gmail]/All Mail": Box(r"\All"), "[Gmail]/Sent Mail": Box(r"\Sent"), "[Gmail]/Bin": Box(r"\Trash")} if gmail else \
            {"INBOX": Box(), "Sent": Box(r"\Sent" * special), "Archive": Box(r"\Archive" * special), "Trash": Box(r"\Trash" * special)}
        self.said, self.logins, self.went, self.lines, self.threads = [], [], [], set(), {}
        self.slow, self.poison, self.refuse, self.smtp, self.full, self.cut = 0, None, None, None, False, False

    def add(self, raw, folder="INBOX", at=None, seen=False, thread=None):
        raw = raw.as_bytes() if isinstance(raw, EmailMessage) else raw
        raw = re.sub(rb"\r?\n", b"\r\n", raw)
        with self.lock:
            if self.gmail and thread is None:
                m = email.message_from_bytes(raw)
                known = [m["Message-ID"], *re.findall("<[^>]+>", str(m["References"] or ""))]
                thread = next((self.threads[k] for k in known if k in self.threads), 1000 + len(self.threads))
                for k in known:
                    self.threads.setdefault(k, thread)
            one = {"raw": raw, "flags": {r"\Seen"} if seen else set(), "at": at or time.time(), "thread": thread}
            uid = self.put(folder, one)
            if self.gmail and folder == "INBOX":
                self.put("[Gmail]/All Mail", one)
            return uid

    def put(self, folder, one):
        f = self.folders[folder]
        uid, f.next = f.next, f.next + 1
        f.mail[uid] = one
        return uid

    def drop(self):
        for s in list(self.lines):
            with contextlib.suppress(OSError):
                s.shutdown(2)


def build(m):
    if m["X-Build"]:   # what the server says about it, without having to make it
        return eval(m["X-Build"], {})
    q = lambda x: "NIL" if x is None else '"' + str(x).replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", " ") + '"'
    if m.is_multipart() and m.get_content_maintype() == "multipart":
        return "(" + "".join(build(p) for p in m.get_payload()) + f" {q(m.get_content_subtype())})"
    coded = lambda k, v: (k + "*", f"{v[0]}''{quote(v[2].encode("latin-1"))}") if isinstance(v, tuple) else (k, v)
    params = lambda l: "(" + " ".join(q(x) for kv in l for x in coded(*kv)) + ")" if l else "NIL"
    raw = payload(m)
    shown = m.get_params(header="content-disposition") or []
    text = f" {raw.count(b'\n')}" if m.get_content_maintype() == "text" else ""
    return (f"({q(m.get_content_maintype())} {q(m.get_content_subtype())} {params((m.get_params() or [])[1:])} {q(m['Content-ID'])} NIL {q(m.get('Content-Transfer-Encoding', '7bit'))} {len(raw)}{text} NIL "
            + (f"({q(shown[0][0])} {params(shown[1:])})" if shown else "NIL") + " NIL)")


def payload(m):
    p = m.get_payload()
    return re.sub(rb"\r?\n", b"\r\n", b"".join(x.as_bytes() for x in p) if isinstance(p, list) else str(p).encode("utf-8", "surrogateescape"))


def part(raw, at):
    if not at:
        return raw
    head, _, body = raw.partition(b"\r\n\r\n")
    if at == "TEXT":
        return body
    if at.startswith("HEADER"):
        wanted = at.split("(")[1].strip(")").lower().split()
        return b"".join(l + b"\r\n" for l in re.split(rb"\r\n(?![ \t])", head) if l.split(b":")[0].decode("latin-1").lower() in wanted) + b"\r\n"
    m = email.message_from_bytes(raw)
    for n in at.split("."):
        if m.is_multipart():
            m = m.get_payload()[int(n) - 1]
    return payload(m)


class Lines(socketserver.StreamRequestHandler):
    def setup(self):
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        super().setup()
        self.post = self.server.post
        self.post.lines.add(self.request)

    def handle(self):
        with contextlib.suppress(OSError, ssl.SSLError):
            self.talk()

    def finish(self):
        self.post.lines.discard(self.request)
        with contextlib.suppress(OSError):
            super().finish()

    def say(self, *lines):
        self.wfile.write(b"".join((x.encode() if isinstance(x, str) else x) + b"\r\n" for x in lines))
        self.wfile.flush()


class IMAP(Lines):
    def talk(self):
        self.folder, self.writes = None, False
        self.say("* OK ready")
        while line := self.rfile.readline():
            literals = []
            while m := re.search(rb"\{(\d+)\}\r\n$", line):
                self.say("+ go on")
                literals.append(self.rfile.read(int(m[1])))
                line = line[:m.start()] + f"LITERAL{len(literals) - 1}".encode() + self.rfile.readline()
            tag, _, rest = line.decode().strip().partition(" ")
            p = self.post
            p.said.append(rest)
            time.sleep(p.slow)
            words = shlex.split(rest.replace("\\", "\\\\"), posix=True) if "(" not in rest else rest.split(" ")
            words = [literals[int(w[7:])].decode() if w.startswith("LITERAL") else w for w in words]
            name = words[0].upper()
            if name == "UID":
                name = words.pop(1).upper()
            if name == "IDLE":
                self.idle(tag)
                continue
            with p.lock:
                answer = getattr(self, "do_" + name.lower())(words[1:], rest, literals)
            self.say(f"{tag} {answer or 'OK done'}")

    def do_capability(self, w, rest, l):
        self.say("* CAPABILITY IMAP4rev1 " + self.post.caps)

    def do_login(self, w, rest, l):
        self.post.logins.append(time.time())
        if self.post.refuse:
            return "NO " + self.post.refuse
        if w != [ME, self.post.password]:
            return f"NO [AUTHENTICATIONFAILED] Invalid credentials for {w}"   # some do quote what they got

    def do_noop(self, w, rest, l):
        pass

    def do_list(self, w, rest, l):
        self.say(*(f'* LIST (\\HasNoChildren{" " + f.flags if f.flags else ""}) "/" "{n}"' for n, f in self.post.folders.items()))

    def do_create(self, w, rest, l):
        self.post.folders[w[0]] = Box()

    def do_select(self, w, rest, l, writes=True):
        if w[0] not in self.post.folders:
            return "NO no such folder"
        self.folder, self.writes = self.post.folders[w[0]], writes
        self.say("* FLAGS (\\Seen \\Deleted)", f"* {len(self.folder.mail)} EXISTS", "* 0 RECENT", f"* OK [UIDVALIDITY {self.folder.validity}] fine")
        return "OK [READ-WRITE] in" if writes else "OK [READ-ONLY] in"

    def do_examine(self, w, rest, l):
        return self.do_select(w, rest, l, False)

    def do_search(self, w, rest, l):
        hits, i, raw = dict(self.folder.mail), 0, lambda m: m["raw"].lower().decode("utf-8", "replace")
        while i < len(w):
            key, i = w[i].upper(), i + 1
            if key == "CHARSET":
                i += 1
            elif key == "SINCE":
                since = datetime.strptime(w[i], "%d-%b-%Y").replace(tzinfo=timezone.utc).timestamp()
                hits, i = {u: m for u, m in hits.items() if m["at"] >= since}, i + 1
            elif key == "UNDELETED":
                hits = {u: m for u, m in hits.items() if r"\Deleted" not in m["flags"]}
            elif key == "UNSEEN":
                hits = {u: m for u, m in hits.items() if r"\Seen" not in m["flags"]}
            elif key in ("TEXT", "X-GM-RAW"):
                hits, i = {u: m for u, m in hits.items() if all(x in raw(m) for x in w[i].lower().split())}, i + 1
            elif key == "UID":
                hits, i = {u: hits[u] for u in self.chosen(w[i]) if u in hits}, i + 1
            elif key == "HEADER":
                hits, i = {u: m for u, m in hits.items() if w[i + 1] in str(email.message_from_bytes(m["raw"])[w[i]])}, i + 2
            else:
                return "BAD what is " + key
        self.say("* SEARCH " + " ".join(map(str, hits)))

    def chosen(self, text):
        out = []
        for x in text.split(","):
            a, _, b = x.partition(":")
            out += [u for u in self.folder.mail if int(a) <= u <= int(b or a)]
        return sorted(out)

    def do_fetch(self, w, rest, l):
        for n, u in enumerate(self.chosen(w[0]), 1):
            m, out = self.folder.mail[u], [b"* %d FETCH (UID %d" % (n, u)]
            if self.post.poison and self.post.poison in m["raw"]:
                if self.post.cut:
                    self.request.shutdown(2)
                    raise OSError
                return "NO some messages could not be fetched"
            if "FLAGS" in rest:
                at = datetime.fromtimestamp(m["at"], timezone.utc)
                out.append(f' FLAGS ({" ".join(m["flags"])}) INTERNALDATE "{at:%d}-{at:%b-%Y %H:%M:%S} +0000" RFC822.SIZE {len(m["raw"])}'.encode())
            if "X-GM-THRID" in rest:
                out.append(f" X-GM-THRID {m['thread']}".encode())
            if "BODYSTRUCTURE" in rest:
                try:
                    out.append(b" BODYSTRUCTURE " + build(email.message_from_bytes(m["raw"])).encode("utf-8", "replace"))
                except Exception:
                    out.append(b" BODYSTRUCTURE NIL")
            if x := re.search(r"BODY\.PEEK\[(.*?)\]<(\d+)\.(\d+)>", rest):
                data = part(m["raw"], x[1])[int(x[2]):][:int(x[3])]
                out.append(f" BODY[{x[1]}]<{x[2]}> {{{len(data)}}}\r\n".encode() + data)
            self.say(b"".join(out) + b")")

    def do_store(self, w, rest, l):
        if not self.writes:
            return "NO read only"
        flags = set(re.findall(r"\\\w+", " ".join(w[2:])))
        for u in self.chosen(w[0]):
            m = self.folder.mail[u]
            m["flags"] = m["flags"] | flags if w[1][0] == "+" else m["flags"] - flags

    def do_copy(self, w, rest, l, move=False):
        if self.post.full:
            return "NO [OVERQUOTA] full"
        name = re.search(r'"((?:[^"\\]|\\.)*)"\s*$', rest)[1] if '"' in rest else w[1]
        to, uids = self.post.folders[name], self.chosen(w[0])
        new = []
        for u in uids:
            one = self.folder.mail[u]
            if to.flags == r"\All":   # Gmail: it is there already
                new.append(next(k for k, v in to.mail.items() if v is one))
            else:
                new.append(self.post.put(name, one if self.post.gmail else {**one, "flags": set(one["flags"])}))
            if move and self.folder.flags != r"\All":
                del self.folder.mail[u]
        if uids and "UIDPLUS" in self.post.caps:
            code = f"[COPYUID {to.validity} {','.join(map(str, uids))} {','.join(map(str, new))}]"
            if not move:
                return f"OK {code} done"
            self.say(f"* OK {code} moved")

    def do_move(self, w, rest, l):
        return self.do_copy(w, rest, l, True)

    def do_expunge(self, w, rest, l):
        for u in self.chosen(w[0]):
            if r"\Deleted" in self.folder.mail[u]["flags"]:
                del self.folder.mail[u]

    def do_append(self, w, rest, l):
        self.post.add(l[-1], re.match(r'APPEND "?([^"]+?)"? \(', rest)[1], seen=True)

    def idle(self, tag):
        if self.post.refuse == "idle":
            return self.say(f"{tag} BAD not today")
        self.say("+ idling")
        look = lambda: {u: frozenset(m["flags"]) for u, m in self.folder.mail.items()}
        had, over = look(), threading.Event()
        def wait():
            nonlocal had
            while not over.wait(.02):
                with self.post.lock:
                    now = look()
                if now != had:
                    had = now
                    with contextlib.suppress(OSError):
                        self.say(f"* {len(now)} EXISTS")
        t = threading.Thread(target=wait, daemon=True)
        t.start()
        try:
            self.rfile.readline()
        finally:
            over.set(), t.join()
        self.say(f"{tag} OK done")


class SMTP(Lines):
    def talk(self):
        to, p = [], self.post
        self.say("220 ready")
        while line := self.rfile.readline().decode().strip():
            word = line.split()[0].upper()
            if word == "EHLO":
                self.say("250-hello", "250 AUTH PLAIN")
            elif word == "AUTH":
                good = base64.b64decode(line.split()[2]).decode() == f"\0{ME}\0{p.password}"
                self.say("235 in" if good else "535 no")
            elif word == "RCPT":
                bad = p.smtp == "nobody" and "nobody" in line
                to.append(line.split("<")[1].split(">")[0])
                self.say("550 no such person" if bad else "250 fine")
            elif word == "DATA":
                self.say("354 go on")
                data = b""
                while (x := self.rfile.readline()) not in (b".\r\n", b""):
                    data += x[1:] if x.startswith(b"..") else x
                time.sleep(p.slow)
                if p.smtp == "lost":   # it got it, but the answer never arrives
                    p.went.append((to, data))
                    p.add(data, "Sent", seen=True)
                    return self.request.shutdown(2)
                if p.smtp == "cut":
                    return self.request.shutdown(2)
                if p.smtp == "spam":
                    self.say("554 no")
                    continue
                p.went.append((to, data))
                if p.gmail:
                    p.add(data, "[Gmail]/Sent Mail", seen=True)
                self.say("250 taken")
            else:
                self.say("250 fine")


class Pictures(BaseHTTPRequestHandler):
    asked = []

    def do_GET(self):
        self.asked.append((self.path, dict(self.headers)))
        name = self.path.split("/")[-1]
        if name == "inside.png":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{PORT}/api/state")
            return self.end_headers()
        if name == "drip.png":   # a byte now and then, for ever
            with contextlib.suppress(OSError):
                self.wfile.write(b"HTTP/1.1 200 OK\r\nX: ")
                while True:
                    time.sleep(.2)
                    self.wfile.write(b"x")
            return
        body = {"wide.png": PNG + b"x" * 4_900_000, "big.png": PNG + b"x" * 6 * 2**20, "page.png": b"<script>alert(1)</script>"}.get(name, PNG)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True
    request_queue_size = 50

    def __init__(self, port, what, post):
        super().__init__(("127.0.0.1", port), what)
        self.post, self.tls = post, ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(CERT, KEY)
        threading.Thread(target=self.serve_forever, args=(.02,), daemon=True).start()

    def handle_error(self, *args):
        pass


def letter(subject="Hello", text="Some words", who="Ann Example <ann@friends.example>", id_=None, refs=None, html=None, to=ME, **heads):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = who, to, subject
    m["Message-ID"] = id_ or f"<{os.urandom(6).hex()}@friends.example>"
    if refs:
        m["References"] = refs
    for k, v in heads.items():
        m[k.replace("_", "-")] = v
    if text is not None:
        m.set_content(text)
    if html is not None:
        m.set_content(html, subtype="html") if text is None else m.add_alternative(html, subtype="html")
    return m


# ---- Asking the real server

def call(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", PORT, timeout=30)
    c.request(method, BASE + path, json.dumps(body) if body is not None else None, {"X-HomeOS": "1"} if headers is None else headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data, r.headers


get = lambda path: call("GET", path)[1]
post = lambda path, **body: call("POST", path, body)[:2]
state = lambda: get("/api/state")
subjects = lambda: [c["subject"] for c in state()["list"]]


def until(true, seconds=15):
    end = time.time() + seconds
    while True:
        with contextlib.suppress(StopIteration):   # not in the list yet
            if got := true():
                return got
        if time.time() > end:
            raise AssertionError("waited too long")
        time.sleep(.03)


class Running(unittest.TestCase):
    def begin(self, post_=None, **env):
        self.tearDown()
        self.post = post_ or Post()
        self.dir = tempfile.TemporaryDirectory()
        self.servers = [Server(PORT + 1, IMAP, self.post), Server(PORT + 2, SMTP, self.post)]
        self.env = {**os.environ, "DATA": self.dir.name, "PORT": str(PORT), "TEST_PICTURES": f"127.0.0.1:{PORT + 3}", "MAIL_USER": ME, "MAIL_PASSWORD": PASSWORD,
                    "MAIL_IMAP": f"localhost:{PORT + 1}", "MAIL_SMTP": f"localhost:{PORT + 2}", **env}
        self.log = open(self.dir.name + "/log", "w+")
        self.start()

    def start(self):
        self.p = subprocess.Popen([sys.executable, HERE / "server.py"], stdout=self.log, stderr=self.log, env=self.env)
        def up():
            with contextlib.suppress(OSError):
                return call("GET", "/api/health", headers={"Host": self.env.get("PUBLIC_HOST", "localhost")})[0] == 200
        until(up)

    def stop(self):
        self.p.terminate(), self.p.wait()

    def tearDown(self):
        if hasattr(self, "p"):
            self.stop()
            del self.p
            self.log.seek(0)
            said = self.log.read()
            self.log.close()
            for s in self.servers:
                s.shutdown(), s.server_close()
            self.post.drop()
            with contextlib.closing(sqlite3.connect(self.dir.name + "/mail.db")) as c:
                kept = "\n".join(c.iterdump())
            self.dir.cleanup()
            self.assertNotIn(PASSWORD, said + kept)   # never written down anywhere
            self.assertNotIn("Traceback", said)
            self.assertFalse([s for s in self.post.said if re.search(r"BODY\[|RFC822[^.]", s)])   # nothing that marks as read

    def have(self, *names):
        until(lambda: sorted(subjects()) == sorted(names) and not state()["accounts"][0]["busy"])

    def first(self, subject=None):
        return next(c for c in state()["list"] if subject in (None, c["subject"]))

    def test_page_and_refusals(self):
        self.begin()
        code, page, h = call("GET", "/", headers={})
        self.assertEqual((code, h["Referrer-Policy"], b"<!-- tabs -->" in page, b'<script src="/tabs.js"></script>' in page), (200, "no-referrer", False, bool(BASE)))
        rules = dict(r.strip().split(" ", 1) for r in h["Content-Security-Policy"].split(";"))
        self.assertEqual((rules["default-src"], rules["frame-src"], rules["connect-src"], rules["frame-ancestors"], "img-src" in rules), ("'none'", "'self'", "'self'", "'none'", False))
        self.assertEqual("/tabs.js" in rules["script-src"], bool(BASE))
        for path in (b'src="/', b'href="/', b'fetch("/', b"innerHTML", b"insertAdjacentHTML", b"document.write"):
            self.assertNotIn(path, page.replace(b'src="/tabs.js"', b""))
        self.assertEqual([call("GET", p, headers={"Host": "evil.example"})[0] for p in ("/", "/api/state")], [403, 403])
        for path in ("mark", "move", "send", "search", "sent"):
            self.assertEqual(call("POST", "/api/" + path, {}, {})[0], 403)
        self.assertEqual([post("/api/mark", ids=[], seen=1)[0], post("/api/mark", ids=[99], seen=1)[0], post("/api/move", ids=[1], to="elsewhere")[0], post("/api/nothing")[0], call("POST", "/api/send", None, {"X-HomeOS": "1", "Content-Length": "99999999"})[0], call("GET", "/api/open/9999")[0], call("GET", "/attachment/../x")[0]],
                         [400, 404, 400, 404, 413, 404, 404])
        if BASE:
            c = http.client.HTTPConnection("localhost", PORT)
            c.request("GET", BASE)
            r = c.getresponse()
            self.assertEqual((r.status, r.headers["Location"]), (308, BASE + "/"))
            c.close()

    def test_public_host(self):
        self.begin(PUBLIC_HOST="mail.example.org")
        self.assertEqual([call("GET", "/", headers={"Host": h})[0] for h in ("localhost", "mail.example.org")], [403, 200])

    def test_says_what_is_missing(self):
        self.begin(MAIL_USER="", MAIL_PASSWORD="")
        self.assertEqual((state()["accounts"], state()["missing"], get("/api/new")), ([], [], []))
        self.stop()
        self.env.update(MAIL_USER=ME, MAIL_USER_2="x", MAIL_PASSWORD_2="y", MAIL_IMAP_2="nonsense")
        self.start()
        self.assertEqual((state()["accounts"], state()["missing"]), ([], ["MAIL_PASSWORD is missing", "MAIL_IMAP_2 must look like imap.gmail.com:993", "MAIL_USER_2 must be an email address"]))

    def test_account_from_settings(self):
        self.begin(MAIL_USER="", MAIL_PASSWORD="")
        self.post.add(letter("First"))
        good = {"user": ME, "password": PASSWORD, "imap": f"localhost:{PORT + 1}", "smtp": f"localhost:{PORT + 2}"}
        file = Path(self.dir.name + "/account.json")
        self.assertEqual(get("/api/account"), {"set": False, "own": False, "user": "", "error": None, "busy": False})
        for wrong in ({"user": "me"}, {"password": ""}, {"password": "wrong"}, {"imap": "a b"}, {"smtp": "x:y"}):
            self.assertEqual(post("/api/account", **{**good, **wrong})[0], 422, wrong)
        self.assertEqual([post("/api/account", **{**good, k: "localhost:1"})[0] for k in ("imap", "smtp")], [503, 503])
        self.assertEqual((file.exists(), state()["accounts"]), (False, []))
        self.assertEqual(call("POST", "/api/account", good, {})[0], 403)
        code, got = post("/api/account", **good)[:2]
        self.assertEqual((code, got["set"], got["own"], got["user"], PASSWORD in json.dumps(got)), (200, True, True, ME, False))
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.have("First")
        self.stop(), self.start()   # it is still there after a restart
        self.have("First")
        self.assertEqual(post("/api/account", **good)[0], 200)   # the same one again keeps its mail
        self.post.add(letter("Second", id_="<second@a>"))
        self.have("First", "Second")
        began = time.monotonic()
        self.assertEqual((post("/api/account", user="")[1]["set"], file.exists()), (False, False))
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual((state()["accounts"], subjects()), ([], []))
        with contextlib.closing(sqlite3.connect(self.dir.name + "/mail.db")) as c:
            self.assertEqual([c.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in ("mail", "links", "words")], [0, 0, 0])

    def test_takes_in_and_follows(self):
        p = Post()
        a = p.add(letter("Boat trip", id_="<1@a>"), at=NOW - 3 * DAY, seen=True)
        p.add(letter("Re: Boat trip", "Yes please", "Bo Berg <bo@friends.example>", "<2@a>", "<1@a>"), at=NOW - 2 * DAY)
        p.add(letter("Old one"), at=NOW - 200 * DAY)
        p.add(letter("Bill", "Pay by Friday"), at=NOW - DAY)
        p.add(letter("Re: Boat trip", "Great", f"My Name <{ME}>", "<3@a>", "<1@a> <2@a>"), "Sent", at=NOW - DAY / 2, seen=True)
        self.begin(p)
        self.have("Re: Boat trip", "Bill")
        until(lambda: self.first("Re: Boat trip")["count"] == 3)
        boat = self.first("Re: Boat trip")
        self.assertEqual((boat["unread"], boat["count"], boat["who"], boat["snip"], len(boat["ids"])), (True, 3, "Ann, Bo, Me", "Yes please", 2))
        self.assertEqual([m["text"] for m in get(f"/api/open/{boat['id']}")["messages"]], ["Some words", "Yes please", "Great"])
        self.assertEqual([m["mine"] for m in get(f"/api/open/{boat['id']}")["messages"]], [False, False, True])
        self.assertEqual(len(p.logins), 1)   # nothing so far needed a second connection
        self.assertTrue(all(r"\Seen" not in m["flags"] for u, m in p.folders["INBOX"].mail.items() if u != a))   # opening it here told nobody
        new = get("/api/new")
        self.assertEqual([(n["title"], n["from"], n["picture"]) for n in new], [("Bill", "Ann Example", None), ("Re: Boat trip", "Bo Berg", None)])
        self.assertTrue(new[0]["at"] > new[1]["at"] and re.fullmatch(r"#open/\d+", new[0]["open"]))
        began = time.time()   # it arrives by itself, and quickly
        p.add(letter("News", "Fresh"))
        until(lambda: "News" in subjects())
        self.assertLess(time.time() - began, 2)
        with p.lock:   # read, and deleted, somewhere else
            p.folders["INBOX"].mail[4]["flags"].add(r"\Seen")
            del p.folders["INBOX"].mail[2]
        until(lambda: not self.first("Bill")["unread"] and self.first("Boat trip")["count"] == 2)
        with p.lock:   # the server renumbers everything
            box = p.folders["INBOX"]
            box.validity, box.mail = 8, {u + 50: m for u, m in box.mail.items()}
            box.next += 50
        p.drop()
        until(lambda: sorted(subjects()) == ["Bill", "Boat trip", "News"] and self.db("SELECT DISTINCT validity FROM mail WHERE place = 'inbox'") == [8])
        self.stop(), self.start()   # after a restart it is all still there at once
        self.assertEqual(sorted(subjects()), ["Bill", "Boat trip", "News"])

    def db(self, sql):
        with contextlib.closing(sqlite3.connect(self.dir.name + "/mail.db", timeout=10)) as c:
            return [r[0] for r in c.execute(sql)]

    def test_groups_late_parents(self):
        p = Post()
        p.add(letter("Re: Plan", id_="<c@a>", refs="<a@a> <b@a>"), at=NOW - 10)
        self.begin(p)
        self.have("Re: Plan")
        p.add(letter("Other", id_="<x@a>", In_Reply_To="<y@a>"))
        until(lambda: len(subjects()) == 2)
        p.add(letter("Plan", id_="<a@a>"))
        until(lambda: self.first("Plan")["count"] == 2)
        p.add(letter("Both", id_="<y@a>", refs="<b@a>"))   # joins the two
        until(lambda: subjects() == ["Both"] and self.first()["count"] == 4)

    def test_mark_archive_bin_and_undo(self):
        for post_ in (Post(), Post(caps="IDLE", special=False), Post(caps="", special=False), Post(gmail=True)):
            with self.subTest(caps=post_.caps):
                p = post_
                p.add(letter("One", id_="<1@a>")), p.add(letter("Re: One", id_="<2@a>", refs="<1@a>")), p.add(letter("Two"))
                self.begin(p)
                until(lambda: len(subjects()) == 2 and not state()["accounts"][0]["busy"])
                box, one = p.folders["INBOX"].mail, self.first("Re: One")
                flags = lambda: [r"\Seen" in m["flags"] for m in list(box.values())[:2]]
                here = lambda: sum(r"\Deleted" not in m["flags"] for m in box.values())
                self.assertEqual(post("/api/mark", ids=one["ids"], seen=True)[0], 200)
                self.assertEqual((flags(), self.first("Re: One")["unread"], self.first("Two")["unread"]), ([True, True], False, True))
                post("/api/mark", ids=one["ids"][1:], seen=False)
                self.assertEqual((sorted(flags()), self.first("Re: One")["unread"]), ([False, True], True))
                for to, folder in (("archive", "[Gmail]/All Mail" if p.gmail else "Archive"), ("bin", "[Gmail]/Bin" if p.gmail else "Trash")):
                    code, got = post("/api/move", ids=one["ids"], to=to)
                    self.assertEqual((code, len(got["undo"]), subjects(), here()), (200, 2, ["Two"], 1))
                    self.assertGreaterEqual(len(p.folders[folder].mail), 2)
                    self.assertEqual(get(f"/api/open/{got['undo'][0]}")["messages"][0]["place"], to)
                    self.assertEqual((post("/api/move", ids=got["undo"], to="back")[0], here()), (200, 3))
                    self.assertEqual(sorted(subjects()), ["Re: One", "Two"])
                    time.sleep(.3)
                    self.assertEqual((sorted(subjects()), self.first("Re: One")["count"], self.first("Re: One")["ids"]), (["Re: One", "Two"], 2, one["ids"]))
                self.assertEqual(post("/api/mark", ids=[*one["ids"], *self.first("Two")["ids"]], seen=True)[0], 400)   # never two conversations at once
                p.full = True
                code, got = post("/api/move", ids=one["ids"], to="archive")
                self.assertEqual((code, "full" in got["error"], here()), (507, True, 3))

    def test_archive_folder_is_made(self):
        p = Post()
        del p.folders["Archive"], p.folders["Trash"]
        p.add(letter("One"))
        self.begin(p)
        self.have("One")
        self.assertEqual(post("/api/move", ids=self.first()["ids"], to="bin"), (409, {"error": "This mail server has no bin, so nothing was moved."}))
        self.assertEqual((post("/api/move", ids=self.first()["ids"], to="archive")[0], len(p.folders["Archive"].mail)), (200, 1))

    def test_renumbered_mail_is_never_touched(self):
        p = Post(caps="MOVE UIDPLUS")
        p.add(letter("One")), p.add(letter("Two"))
        self.begin(p, PACE="1")
        self.have("One", "Two")
        box = p.folders["INBOX"]
        box.validity, box.mail = 9, {1: box.mail[2], 2: box.mail[1]}
        self.assertEqual((post("/api/move", ids=self.first("One")["ids"], to="bin")[0], len(box.mail)), (409, 2))
        until(lambda: self.db("SELECT DISTINCT validity FROM mail") == [9])
        self.assertEqual((post("/api/move", ids=self.first("One")["ids"], to="bin")[0], b"Two" in box.mail[1]["raw"]), (200, True))

    def test_password_refused_and_storms(self):
        p = Post()
        p.password = "another"
        self.begin(p)
        until(lambda: state()["accounts"][0]["error"])
        self.assertIn("refused the password", state()["accounts"][0]["error"])
        time.sleep(1)
        self.assertLessEqual(len(p.logins), 2)
        self.stop()
        p.password, p.logins, p.refuse = PASSWORD, [], "[ALERT] Too many simultaneous connections"
        self.start()
        until(lambda: state()["accounts"][0]["error"])
        self.assertIn("later", state()["accounts"][0]["error"])

    def test_drops(self):
        p = Post()
        p.add(letter("One"))
        self.begin(p)
        self.have("One")
        self.assertEqual(post("/api/mark", ids=self.first()["ids"], seen=True)[0], 200)
        p.drop()
        self.assertEqual(post("/api/mark", ids=self.first()["ids"], seen=False)[0], 200)   # finds its line dead and takes a new one
        p.add(letter("Two"))
        until(lambda: "Two" in subjects())
        for s in self.servers[:1]:
            s.shutdown(), s.server_close()
        p.drop()
        self.assertEqual(post("/api/mark", ids=self.first("One")["ids"], seen=True)[0], 503)
        until(lambda: state()["accounts"][0]["error"])
        self.assertEqual((sorted(subjects()), get(f"/api/open/{self.first('One')['id']}")["messages"][0]["text"]), (["One", "Two"], "Some words"))   # what is here stays readable
        p.add(letter("Three"))
        self.servers[0] = Server(PORT + 1, IMAP, p)
        until(lambda: "Three" in subjects() and not state()["accounts"][0]["error"], 30)

    def test_accepts_then_hangs_up(self):
        p = Post()
        p.add(letter("Bad", "poison"))
        p.poison, p.cut = b"poison", True
        p.add(letter("Good"), at=NOW - 5)
        self.begin(p, PACE="0.1")
        time.sleep(3)
        self.assertLess(len(p.logins), 7)   # ever slower
        until(lambda: sorted(subjects()) == ["(This message couldn't be read)", "Good"], 40)   # and the bad one is given up on

    def test_one_bad_message_holds_up_nothing(self):
        p = Post()
        for i in range(5):
            p.add(letter(f"Good {i}"))
        p.add(letter("Bad", "poison")), p.add(letter("Later"))
        p.poison = b"poison"
        self.begin(p)
        self.have("(This message couldn't be read)", "Later", *(f"Good {i}" for i in range(5)))

    def test_no_idle(self):
        for p in (Post(caps=""), Post()):
            p.add(letter("One"))
            p.refuse = "idle" if p.caps else None
            if p.caps:
                IMAP.do_login, kept = lambda *a: None, IMAP.do_login
            try:
                self.begin(p)
                self.have("One")
                p.add(letter("Two"))
                self.have("One", "Two")
            finally:
                if p.caps:
                    IMAP.do_login = kept

    def test_wrong_certificate(self):
        self.begin(TEST_CA="/etc/ssl/cert.pem" if os.path.exists("/etc/ssl/cert.pem") else "/etc/ssl/certs/ca-certificates.crt")
        until(lambda: state()["accounts"][0]["error"])
        self.assertIn("couldn't prove who it is", state()["accounts"][0]["error"])
        self.assertEqual((self.post.logins, self.post.said), ([], []))
        code, got = post("/api/send", request="r" * 20, account=ME, to="a@b.example", cc="", subject="x", text="y")
        self.assertEqual((got["state"], self.post.went), ("failed", []))

    def test_search(self):
        for gmail in (False, True):
            with self.subTest(gmail=gmail):
                p = Post(gmail=gmail)
                p.add(letter("Dentist", "See you at the Zahnärztin in Málaga"))
                p.add(letter("Ferry tickets", "Booking 4711 zürich"), at=NOW - 300 * DAY)
                p.add(letter("Sent by me", "ferry times", f"Me <{ME}>"), "[Gmail]/Sent Mail" if gmail else "Sent", seen=True)
                self.begin(p)
                self.have("Dentist")
                look = lambda words, **more: post("/api/search", words=words, **more)[1]
                names = lambda got: [c["subject"] for c in got["list"]]
                until(lambda: names(look("ferry")) == ["Sent by me"])
                self.assertEqual([names(look(w)) for w in ("malaga", "dent zahn", "ann", "nothing", '" OR *', "", "NEAR(")], [["Dentist"], ["Dentist"], ["Dentist"], [], [], [], []])
                found = look("ferry", there=True)
                self.assertIn("Ferry tickets", names(found))
                self.assertEqual(names(look("4711 zürich", there=True)), ["Ferry tickets"])
                self.assertEqual(names(look('a" b\\', there=True)), [])
                old = next(c for c in found["list"] if c["subject"] == "Ferry tickets")
                self.assertEqual((old["place"], old["ids"], subjects()), ("old", [], ["Dentist"]))
                self.assertIn("4711", get(f"/api/open/{old['id']}")["messages"][0]["text"])
                time.sleep(.2)
                self.assertEqual(call("GET", f"/api/open/{old['id']}")[0], 200)   # a later look at the inbox doesn't lose it
                self.assertEqual(names(look("dentist", there=True)), ["Dentist"])

    def test_search_doesnt_keep_mail_out_of_the_inbox(self):
        p = Post()
        for i in range(60):
            p.add(letter(f"Budget {i}"), at=NOW - i)
        p.slow = .15
        self.begin(p)
        until(lambda: self.db("SELECT count(*) FROM mail")[0] >= 20)
        self.assertEqual(post("/api/search", words="budget", there=True)[0], 200)
        p.slow = 0
        until(lambda: not state()["accounts"][0]["busy"])
        self.assertEqual((self.db("SELECT place FROM mail GROUP BY place"), state()["unread"]), (["inbox"], 60))

    def test_two_with_one_number(self):
        p = Post()
        p.add(letter("Contract", "The real terms", "Bob <bob@friends.example>", "<c@a>"), at=NOW - 9)
        p.add(letter("Contract", "Other text entirely", "Eve <eve@evil.example>", "<c@a>"), at=NOW - 5)
        p.add(letter("Blackmail", "I have your password", f"Someone Else <{ME}>", "<s@a>"), at=NOW - 20)
        self.begin(p)
        until(lambda: len(subjects()) == 2 and not state()["accounts"][0]["busy"])
        c = self.first("Contract")
        self.assertEqual((c["count"], len(c["ids"]), [m["text"] for m in get(f"/api/open/{c['id']}")["messages"]]), (2, 2, ["The real terms", "Other text entirely"]))
        post("/api/mark", ids=c["ids"], seen=True)
        self.assertEqual((state()["unread"], self.first("Contract")["unread"]), (1, False))
        post("/api/move", ids=c["ids"], to="archive")
        time.sleep(.3)
        self.assertEqual(subjects(), ["Blackmail"])
        c = self.first()   # his own address as the sender proves nothing
        m = get(f"/api/open/{c['id']}")["messages"][0]
        self.assertEqual((c["who"], m["mine"], m["name"]), ("Someone Else", False, "Someone Else"))

    def test_moving_what_is_gone_and_from_two_folders(self):
        for gmail in (False, True):
            p = Post(gmail=gmail)
            p.add(letter("One", id_="<1@a>"), at=NOW - 9)
            p.add(letter("Re: One", id_="<2@a>", refs="<1@a>")), p.add(letter("Gone"), at=NOW - 20)
            self.begin(p, PACE="1")
            until(lambda: len(subjects()) == 2 and not state()["accounts"][0]["busy"])
            gone, one = self.first("Gone")["ids"], self.first("Re: One")["ids"]
            with p.lock:
                for f in p.folders.values():
                    f.mail = {u: m for u, m in f.mail.items() if b"Subject: Gone" not in m["raw"]}
            self.assertIn(post("/api/move", ids=gone, to="archive"), ((200, {"undo": [], "gone": 1}), (404, {"error": server.GONE})))   # the second: it was noticed already
            post("/api/move", ids=one[:1], to="archive")
            got = post("/api/move", ids=one, to="bin")[1]
            self.assertEqual((sorted(got["undo"]), got["gone"], subjects()), (sorted(one), 0, []))
            self.assertEqual(post("/api/move", ids=one, to="back")[1], {"undo": one, "gone": 0})
            places = {m["id"]: m["place"] for m in get(f"/api/open/{one[0]}")["messages"]}
            self.assertEqual(places, {one[0]: "archive", one[1]: "inbox"})
            for f in p.folders.values():
                f.mail = {}
            self.assertEqual(post("/api/move", ids=one[:1], to="bin")[1], {"undo": [], "gone": 1})

    def test_nearest_archive_and_bin(self):
        p = Post()
        p.folders = {n: Box() for n in ("INBOX", "Clients/Archive", "Archive", "Old/Trash", "Sent", "Trash")}
        p.add(letter("One")), p.add(letter("Two"))
        self.begin(p)
        self.have("One", "Two")
        post("/api/move", ids=self.first("One")["ids"], to="archive"), post("/api/move", ids=self.first("Two")["ids"], to="bin")
        self.assertEqual([len(f.mail) for f in p.folders.values()], [0, 0, 1, 0, 0, 1])

    def test_text_after_an_attachment(self):
        p = Post()
        m = letter("Map", "Here is the map.")
        m.add_attachment(b"%PDF", "application", "pdf", filename="map.pdf")
        late = EmailMessage()
        late.set_content("IMPORTANT: we meet at six, not seven.")
        m.attach(late)
        p.add(m)
        self.begin(p)
        self.have("Map")
        got = get(f"/api/open/{self.first()['id']}")["messages"][0]
        self.assertEqual((got["text"], [f["name"] for f in got["files"]], got["cut"]), ("Here is the map.\n\nIMPORTANT: we meet at six, not seven.", ["map.pdf"], False))
        self.assertEqual(len(post("/api/search", words="seven")[1]["list"]), 1)

    def test_thousands_of_parts_and_big_html_in_little_memory(self):
        p, most = Post(), [0]   # the container has 128 MB
        for i in range(20):
            p.add(letter(f"Parts {i}", X_Build="'(' + '(\"a\" \"b\" NIL NIL NIL \"7bit\" 0)' * 10000 + ' \"mixed\")'"))
        for i in range(4):
            p.add(letter(f"Big {i}", "x", html="\U0001f600<img src='//x.example/a.png'>" + ("<a href='https://x.example/?" + "&" * 3900 + "'>x</a>\n") * 260))
        self.begin(p)
        def watch(it=self.p):
            while it.poll() is None:
                most[0] = max(most[0], int(subprocess.run(["ps", "-o", "rss=", "-p", str(it.pid)], capture_output=True, text=True).stdout or 0) // 1024)
                time.sleep(.05)
        threading.Thread(target=watch, daemon=True).start()
        until(lambda: len(subjects()) == 24 and not state()["accounts"][0]["busy"], 40)
        for i in range(4):
            id_ = self.first(f"Big {i}")["id"]
            self.assertTrue(get(f"/api/body/{id_}")["cut"])
            self.assertLess(len(call("GET", f"/message/{id_}?pictures=1")[1]), 2.2 * 2**20)
        self.assertTrue(0 < most[0] < 110, most)

    def test_tries_survive_a_restart(self):
        p = Post()
        p.add(letter("Bad", "poison")), p.add(letter("Good"))
        p.poison, p.cut = b"poison", True
        self.begin(p, PACE="0.1")
        until(lambda: self.db("SELECT max(n) FROM tries") >= [2] if self.db("SELECT count(*) FROM tries") != [0] else False)
        self.p.kill(), self.p.wait()   # as when it runs out of memory
        n = self.db("SELECT max(n) FROM tries")[0]
        self.assertGreaterEqual(n, 2)
        logins = len(p.logins)
        self.start()
        until(lambda: sorted(subjects()) == ["(This message couldn't be read)", "Good"], 40)
        self.assertLessEqual(len(p.logins) - logins, 6 - n)
        self.assertEqual(self.db("SELECT count(*) FROM tries"), [0])

    def test_slow_picture_servers(self):
        p = Post()
        p.add(letter("Drip", "x", html='<img src="//x.example/drip.png">' * 2 + "".join(f'<img src="//x.example/{i}/drip.png">' for i in range(4)) + '<img src="//x.example/ok.png">'))
        self.begin(p)
        self.have("Drip")
        id_, began, got = self.first()["id"], time.time(), {}
        ts = [threading.Thread(target=lambda n=n: got.update({n: call("GET", f"/remote/{id_}/{n}")[0]})) for n in range(6)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(got, {**dict.fromkeys(range(5), 502), 5: 200})
        self.assertLess(time.time() - began, 6)   # two seconds each here, and three at once

    def test_many_pictures_at_once(self):
        p, lines = Post(), []
        p.add(letter("Wide", "x", html="".join(f'<img src="//x.example/{i}/wide.png">' for i in range(40))))
        self.begin(p)
        self.have("Wide")
        id_ = self.first()["id"]
        for n in range(40):   # asked for all at once, by someone who reads nothing
            c = http.client.HTTPConnection("localhost", PORT, timeout=30)
            c.request("GET", f"{BASE}/remote/{id_}/{n}")
            lines.append(c)
        time.sleep(2)
        self.assertLess(int(subprocess.run(["ps", "-o", "rss=", "-p", str(self.p.pid)], capture_output=True, text=True).stdout) // 1024, 110)
        self.assertEqual([len(c.getresponse().read()) for c in lines[:4]], [len(PNG) + 4_900_000] * 4)
        [c.close() for c in lines]

    def test_send(self):
        for gmail in (False, True):
            with self.subTest(gmail=gmail):
                p, sent = Post(gmail=gmail), "[Gmail]/Sent Mail" if gmail else "Sent"
                p.add(letter("Before", "x", f"Zoë Me <{ME}>"), sent, seen=True)
                p.add(letter("Hello", id_="<q@a>", refs="<" + "p" * 50 + "@a> <p2@a>", to=f"{ME}, Cy <cy@friends.example>", Cc="di@friends.example", Reply_To="ann+reply@friends.example"))
                self.begin(p)
                self.have("Hello")
                m = get(f"/api/open/{self.first()['id']}")["messages"][0]
                self.assertEqual(m["reply"], {"ids": ["<" + "p" * 50 + "@a>", "<p2@a>", "<q@a>"], "to": [["", "ann+reply@friends.example"]], "cc": [["Cy", "cy@friends.example"], ["", "di@friends.example"]]})
                until(lambda: self.db("SELECT count(*) FROM mail WHERE place = 'sent'") == [1])
                q = dict(request="a" * 20, account=ME, to='"Ann, the" <ann@friends.example>; bo@friends.example', cc="di@friends.example", subject="Re: Hello\r\nBcc: spy@evil.example", text="Grüße\n.\n.dot\nBcc: x\n", ids=m["reply"]["ids"])
                p.slow = .3
                answers = []
                ts = [threading.Thread(target=lambda: answers.append(post("/api/send", **q))) for _ in range(5)]   # pressed five times
                [t.start() for t in ts], [t.join() for t in ts]
                p.slow = 0
                self.assertEqual((sorted({a[1]["state"] for a in answers}), len(p.went)), (["sending", "sent"], 1))
                self.assertEqual((post("/api/send", **q)[1]["state"], post("/api/sent", request="a" * 20)[1]["state"], len(p.went)), ("sent", "sent", 1))
                to, data = p.went[0]
                self.assertEqual(to, ["ann@friends.example", "bo@friends.example", "di@friends.example"])
                got = email.message_from_bytes(data, policy=email.policy.default)
                self.assertEqual((got["Subject"], got["Bcc"], got["In-Reply-To"], got["From"]), ("Re: Hello Bcc: spy@evil.example", None, "<q@a>", f"Zoë Me <{ME}>"))
                self.assertIn(b"References: <" + b"p" * 50 + b"@a>\r\n <p2@a>\r\n <q@a>\r\n", data)
                self.assertEqual(got.get_content().replace("\r\n", "\n"), "Grüße\n.\n.dot\nBcc: x\n")
                self.assertEqual(sum(got["Message-ID"].encode() in x["raw"] for x in p.folders[sent].mail.values()), 1)
                until(lambda: self.first("Hello")["count"] == 2)   # the answer is in the conversation

    def test_not_sent_or_not_known(self):
        p = Post()
        p.add(letter("Hello"))
        self.begin(p)
        self.have("Hello")
        q = lambda n, **more: post("/api/send", **{**dict(request=n * 20, account=ME, to="ann@friends.example", cc="", subject="Hi", text="x"), **more})
        self.assertEqual([q("a", to=t)[0] for t in ("", "ann", "a b@c.example", "<x@y.example>\n<evil", "ä@x.example", "x@y", "a@b.example\r\nBcc: spy@evil.example")], [422] * 7)
        self.assertEqual((q("a", request="short")[0], q("a", account="x@y.example")[0], q("a", ids=[7])[0], post("/api/sent", request="a" * 20)[1]["state"]), (400, 409, 400, "none"))
        self.assertEqual([q(n, to=t)[1]["state"] for n, t in (("h", "a@b.example,"), ("i", "a@b.example; "), ("j", ", a@b.example , Bo <c@b.example>"))], ["sent"] * 3)
        self.assertEqual(p.went[-1][0], ["a@b.example", "c@b.example"])
        q("k", ids=["<ok@a>", "<x@a>\r\nBcc: spy@evil.example", "<y@a>"])
        self.assertIn(b"References: <ok@a>\r\n <y@a>\r\n", p.went[-1][1])
        self.assertNotIn(b"spy", p.went[-1][1])
        self.assertEqual((q("k", text="other words")[1], q("k", ids=["<ok@a>", "<y@a>"])[1]["state"], len(p.went)), ({"state": "other"}, "sent", 4))   # the same draft in a second window
        p.went.clear()
        p.smtp = "nobody"
        self.assertEqual(q("b", cc="nobody@x.example")[1], {"state": "failed", "why": "Not sent to anyone, because the mail server refused nobody@x.example."})
        p.smtp = "spam"
        self.assertEqual((q("c")[1]["state"], p.went), ("failed", []))
        p.smtp = None
        self.assertEqual((q("c")[1]["state"], len(p.went)), ("sent", 1))   # what surely failed may be tried again
        p.smtp = "cut"
        self.assertEqual((q("d")[1]["state"], q("d")[1]["state"], len(p.went)), ("unknown", "unknown", 1))
        p.smtp = "lost"
        self.assertEqual(q("e")[1]["state"], "unknown")
        until(lambda: post("/api/sent", request="e" * 20)[1]["state"] == "sent")   # it turned up in Sent
        self.assertEqual((q("e")[1]["state"], len(p.went)), ("sent", 2))
        p.smtp = None
        self.servers[1].shutdown(), self.servers[1].server_close()
        self.assertEqual(q("f")[1]["state"], "failed")
        self.servers[1] = Server(PORT + 2, SMTP, p)
        p.slow = 1
        t = threading.Thread(target=self.quietly, args=(q, "g"))
        t.start()
        until(lambda: post("/api/sent", request="g" * 20)[1]["state"] == "sending")
        self.p.kill(), self.p.wait(), t.join()   # the power goes
        p.slow = 0
        self.start()
        self.assertIn(post("/api/sent", request="g" * 20)[1]["state"], ("unknown", "sent"))

    @staticmethod
    def quietly(work, *args):
        with contextlib.suppress(OSError, http.client.HTTPException):
            work(*args)

    def test_html_frame_pictures_and_attachments(self):
        p = Post()
        m = letter("Shop", "plain", html='<p onclick="x()">Hi<script>evil()</script><img src="cid:logo"><img src="https://pics.example/a.png?u=1&v=2" width=300><img src="http://pics.example/track.gif" width=1 height=1>'
                   '<img src="http://pics.example/inside.png"><img src="http://pics.example/big.png"><img src="http://pics.example/page.png"><img src="http://127.0.0.1/x.png"><a href="https://evil.example/x">www.bank.example</a>')
        m.get_payload()[1].add_related(PNG, "image", "png", cid="<logo>")
        big = os.urandom(1_700_001)
        m.add_attachment(big, "application", "octet-stream", filename="../../etc/pass\u202egpj.exe")
        m.add_attachment("<script>alert(1)</script>", subtype="html", filename="page.html")
        m.add_attachment("köln\nline\n" * 9000, filename="Bericht für dich.txt", cte="quoted-printable")
        m.add_attachment(letter("Inner", "deep"))
        p.add(m)
        self.begin(p)
        self.have("Shop")
        id_ = self.first()["id"]
        got = get(f"/api/open/{id_}")["messages"][0]
        self.assertEqual([f["name"] for f in got["files"]], ["_.._etc_passgpj.exe", "page.html", "Bericht für dich.txt", "message.eml"])
        about = get(f"/api/body/{id_}")
        self.assertEqual((about["rich"], about["remote"], about["warnings"]), (True, 5, ["A link here says bank.example, but goes to evil.example."]))
        code, page, h = call("GET", f"/message/{id_}")
        page, rules = page.decode(), h["Content-Security-Policy"]
        self.assertNotIn("script-src", rules)
        self.assertNotIn("allow-scripts", rules)
        self.assertIn("default-src 'none'", rules)
        self.assertNotIn("/remote/", page + rules)
        self.assertFalse(re.search("(?i)onclick|<script|evil\\(|pics.example", page))
        self.assertIn(f'<img src="../picture/{id_}/', page)
        code, page, h = call("GET", f"/message/{id_}?pictures=1")
        self.assertIn(f"/remote/{id_}/;", h["Content-Security-Policy"])
        self.assertIn(f'<img src="../remote/{id_}/0"', page.decode())
        Pictures.asked.clear()
        code, data, h = call("GET", f"/remote/{id_}/0")
        self.assertEqual((code, data, h["Content-Type"], "sandbox" in h["Content-Security-Policy"]), (200, PNG, "image/png", True))
        path, heads = Pictures.asked[0]
        self.assertEqual((path, "Cookie" in heads, "Referer" in heads), ("/pics.example/a.png?u=1&v=2", False, False))
        self.assertEqual([call("GET", f"/remote/{id_}/{n}")[0] for n in (1, 2, 3, 4, 5)], [403, 413, 415, 403, 404])   # a way back inside, too big, no picture, this computer, not there
        logo = re.search(rf"\.\./picture/{id_}/(\d+)", page.decode())[1]
        self.assertEqual(call("GET", f"/picture/{id_}/{logo}")[:2], (200, PNG))
        ns = [f["n"] for f in got["files"]]
        self.assertEqual(call("GET", f"/picture/{id_}/{ns[1]}")[0], 415)
        files = [call("GET", f"/attachment/{id_}/{n}") for n in ns]
        self.assertTrue(files[0][1] == big)
        self.assertEqual(files[1][1].strip(), b"<script>alert(1)</script>")
        self.assertEqual(files[2][1].decode().replace("\r\n", "\n"), "köln\nline\n" * 9000)
        self.assertIn(b"deep", files[3][1])
        for _, _, h in files:
            self.assertEqual((h["Content-Type"], h["Content-Disposition"].split(";")[0], h["X-Content-Type-Options"]), ("application/octet-stream", "attachment", "nosniff"))
        self.assertIn(b"Subject: Shop", call("GET", f"/attachment/{id_}/all")[1])
        self.assertEqual(call("GET", f"/attachment/{id_}/99")[0], 404)
        self.assertFalse(p.folders["INBOX"].mail[1]["flags"])

    def test_hostile_and_broken_mail(self):
        p = Post()
        head = b"From: a@b.example\r\nMessage-ID: <%d@h>\r\nDate: Thu, 99 Foo 9999 99:99:99\r\nSubject: %s\r\n"
        broken = [
            head % (1, b"=?utf-8?B?w5xiZXI") + b"\r\nhello",
            head % (2, b"=?nonsense?B?//79?= =?utf-7?Q?+ADw-?= \x00\xff\xfe") + b"Content-Type: text/plain; charset=unicode_escape\r\n\r\n\\x41\xff\x00bc",
            head % (3, b"no end") + b"Content-Type: multipart/mixed; boundary=x\r\n\r\n--x\r\nContent-Type: text/html\r\nContent-Transfer-Encoding: base64\r\n\r\n!!!PGI+aGk=\r\n",
            head % (4, b"many parts") + b"Content-Type: multipart/mixed; boundary=x\r\n\r\n" + b"--x\r\nContent-Disposition: attachment; filename=\"" + b"a" * 300 + b".txt\"\r\n\r\nz\r\n" * 1 + b"--x\r\nContent-Type: image/png\r\n\r\nz\r\n" * 3000 + b"--x--\r\n",
            head % (5, b"S" * 60000) + b"\r\n" + b"a" * 3_000_000,
            b"\r\n\r\n", b"", b"nonsense without any header",
            b"From: " + b"<" * 5000 + b"\r\nTo: " + b"a@b.example, " * 5000 + b"\r\nSubject: =?utf-8?Q?" + b"=C3" * 3000 + b"?=\r\n\r\nx",
            head % (6, b"deep") + b"".join(b"Content-Type: multipart/mixed; boundary=b%d\r\n\r\n--b%d\r\n" % (i, i) for i in range(60)) + b"\r\nbottom",
            head % (7, b"html bomb") + b"Content-Type: text/html\r\n\r\n" + b"<div><a href='http://x.example/" * 40000]
        for b in broken:
            p.add(b)
        p.add(letter("Fine"))
        self.begin(p)
        began = time.time()
        until(lambda: "Fine" in subjects() and not state()["accounts"][0]["busy"], 40)
        self.assertGreaterEqual(sum(c["count"] for c in state()["list"]), len(broken) + 1)
        for c in state()["list"]:
            code, got, _ = call("GET", f"/api/open/{c['id']}")
            self.assertEqual(code, 200)
            for m in got["messages"]:
                code, about, _ = call("GET", f"/api/body/{m['id']}")
                self.assertEqual(code, 200, about)
                self.assertLessEqual(len(m["files"]), 100)
                if about["html"]:
                    self.assertEqual(call("GET", f"/message/{m['id']}")[0], 200)
        self.assertLess(time.time() - began, 30)
        self.assertTrue(all(c["at"] <= time.time() for c in state()["list"]))

    def test_many_stay_quick(self):
        p = Post()
        for i in range(1200):
            p.add(letter(f"Number {i}", "words " * 50), at=NOW - i * 60)
        self.begin(p, KEEP_MOST="1000")
        until(lambda: not state()["accounts"][0]["busy"], 40)
        self.assertEqual(self.db("SELECT count(*) FROM mail"), [1000])
        began = time.time()
        got = state()
        self.assertEqual((len(got["list"]), got["more"], got["unread"], len(get("/api/new"))), (50, True, 1000, 40))
        self.assertLess(time.time() - began, .5)

    def test_two_accounts(self):
        self.begin(MAIL_USER_2=ME.upper(), MAIL_PASSWORD_2="wrong", MAIL_IMAP_2=f"localhost:{PORT + 1}", MAIL_SMTP_2=f"localhost:{PORT + 2}")
        self.post.add(letter("One"))
        until(lambda: state()["accounts"][1]["error"] and subjects() == ["One"])
        self.assertIsNone(state()["accounts"][0]["error"])


# ---- The parts by themselves

class Alone(unittest.TestCase):
    def clean(self, html, pictures=True):
        c = server.Clean(html, {})
        return re.search(r'<body style="[^>]*">(.*)</body></html>$', c.page(1, pictures).decode(), re.S)[1], c

    def test_cleaning(self):
        for bad in ('<script>x</script>', '<img src=x onerror=alert(1)>', '<svg><script>alert(1)</script></svg>', '<a href="javascript:alert(1)">x</a>', '<a href=" java\nscript:alert(1)">x</a>', '<iframe src="//x"></iframe>', '<form action="//x"><input name=q></form>',
                    '<meta http-equiv=refresh content="0;url=//x">', '<base href="//x">', '<link rel=stylesheet href="//x">', '<style>@import "//x"</style>', '<p style="background:url(//x)">', '<p style="background:u\\72l(//x)">', '<p style="position:fixed;top:0">', '<object data="//x"></object>',
                    '<table background="//x">', '<img srcset="//x 1x">', '<math><mtext><table><mglyph><style><img src onerror=alert(1)>', '<noscript><p title="</noscript><img src=x onerror=alert(1)>">', '<p style="margin:-500px">', '<div style="height:100vh">', '<a href="data:text/html,x">x</a>', "<!--><img src=x onerror=alert(1)>-->", '<p id=x class=homeos name=y>',
                    '<video poster="//x">', '<img src="data:image/svg+xml,x">', "<textarea><img onerror=x></textarea>", '<a href="https://x.example" target="_top" ping="//y">x.example</a>', '<img src="file:///etc/passwd">', '<p style="color:red;}body{background:x">'):
            out = self.clean(bad)[0]
            self.assertFalse(re.search(r"(?i)<(script|svg|iframe|form|input|meta|base|link|style|object|math|noscript|video|textarea)|\son\w+=|javascript:|url\(|position|srcset|\sid=|-500|100vh|data:|file:|_top|ping|[{}]|class=\"?homeos\"? name", out), (bad, out))
        self.assertEqual(self.clean('<p style="color: red; font-size:12px" align=center>a<b>b<i>c</p>d &lt;x&gt;')[0], '<p align="center" style="color:red;font-size:12px">a<b>b<i>c</i></b></p>d &lt;x&gt;')
        self.assertIn('alt="&quot;&gt;&lt;script&gt;"', self.clean('<img src="https://x.example/&quot;onerror=x" alt="&quot;><script>">')[0])
        for heavy in ("<div>" * 200000, "<a href=http://x.example>" * 20000, "</p>" * 200000, "<!--" * 100000, "<table><tr><td>" * 50000, "&" * 500000, "<" * 200000, "<p " + "a " * 200000 + ">", "\u2003" * 300000, "\n " * 200000, "<a href='" + " " * 400000 + "x'>", "<p style='" + "a:b;" * 100000 + "'>"):
            began = time.time()
            self.clean(heavy), server.text_of(heavy), server.snippet(heavy), server.worded(heavy), server.people(heavy), server.headers(heavy.encode()[:32768])
            self.assertLess(time.time() - began, 6, heavy[:20])

    def test_links_say_where_they_go(self):
        def link(href, text):
            out, c = self.clean(f'<a href="{href}">{text}</a>')
            return bool(c.warnings), "Really goes to" in out, (re.findall(r'class="homeos[^>]*> (?:Really goes to )?(.*?) </span>', out) or [None])[0]
        for href, text, warned, shown in (
                ("https://shop.example/a", "Our shop", False, "shop.example"), ("https://www.shop.example/a", "shop.example", False, None), ("https://login.shop.example/", "https://shop.example/login", False, "login.shop.example"),
                ("https://evil.example", "https://paypal.com/login", True, "evil.example"), ("https://evil.example", "pay<b>pal</b>.com", True, "evil.example"), ("https://paypal.com@evil.example/", "paypal.com", True, "evil.example"), ("https://evil.example\\@paypal.com/", "paypal.com", True, "evil.example"),
                ("https://paypal.com.evil.example", "paypal.com", True, "paypal.com.evil.example"), ("https://xn--pypal-4ve.com", "paypal.com", True, "xn--pypal-4ve.com"), ("https://evil.example", "<img alt='www.paypal.com'>", True, "evil.example"), ("https://evil.example", "pay\u200bpal.com", True, "evil.example"),
                ("mailto:ann@a.example", "ann@a.example", False, None), ("mailto:thief@a.example", "ann@a.example", True, "thief@a.example"), ("https://a.example", "Read report.pdf now.Then go", False, "a.example"), ("https://a.example", "first.last@a.example", False, "a.example"), ("https://evil.example", "paypal。com", True, "evil.example"),
                ("https://evil.example/x", 'paypal.<span style="display:none">1</span>com<span style="display:none"> evil.example</span>', True, "evil.example"), ("https://evil.example/x", 'Log in<span style="color:#fff"> evil.example</span>', False, "evil.example"),
                ("https://evil.example/x", 'Log in<font size="1"> evil.example</font>', False, "evil.example"), ("https://evil.example/x", '<i style="font-size:0px">1</i><b>paypal.com</b>', True, "evil.example"), ("https://evil.example/x", "Log in evil.example", False, "evil.example"),
                ("https://xn--80ak6aa92e.com/", "https://\u0430\u0440\u0440\u04cf\u0435.com", False, "xn--80ak6aa92e.com"), ("https://shop.example/a", "<b>https://www.shop.example/a?b=1</b>", False, None), ("mailto:ann@a.example", "Ann ann@a.example", False, "ann@a.example"),
                ("https://evil.example", "https://paypal.com:443/x", True, "evil.example"), ("https://evil.example", "x..paypal.com.", True, "evil.example")):
            with self.subTest(href=href, text=text):
                self.assertEqual(link(href, text), (warned, warned, shown))
        self.assertIn('href="https://evil.example/@paypal.com/" title="https://evil.example/@paypal.com/" target="_blank" rel="noopener noreferrer"', self.clean('<a href="https://evil.example\\@paypal.com/">x</a>')[0])

    def test_heavy_links_and_sizes(self):
        for heavy in ("<a href='mailto:x@y.example'>" + "a@" * 2000 + "</a>", "<a href='mailto:x@y.example'>" + "a" * 4000 + "</a>", "<a href='http://x.example'>" + "a." * 2000 + "</a>", "<a href='http://x.example'>" + "ä.öö " * 800 + "</a>", "<a href='http://x.example'>" + "<b>x</b>" * 500 + "</a>"):
            began = time.time()
            self.clean(heavy * (2**20 // len(heavy)))
            self.assertLess(time.time() - began, 6, heavy[:40])
        for many in ("<a href='https://x.example/?" + "&" * 3900 + "'>x</a>", "&amp;" * 1000, "<p>", "<img src='https://x.example/a.png' alt='" + "&amp;" * 200 + "'>"):
            c = server.Clean("\U0001f600" + many * (2**20 // len(many)), {})
            self.assertLess(len(c.page(1, True)), 2.2 * 2**20)
            self.assertEqual(c.cut, "&" * 9 in many)

    def test_colours_of_the_page(self):
        page = server.Clean('<html><body bgcolor="#101030" text=white style="background:#101030;color:#ffffff;display:none;position:fixed;background-image:url(//x)"><p style="color:#fff">Hi</p></body></html>', {}).page(1, False)
        self.assertIn(b'<body style="background-color:#101030;color:white;background:#101030;color:#ffffff"><p style="color:#fff">Hi</p></body>', page)
        self.assertIn(b'<body style=""><p>', server.Clean('<body bgcolor="red;}x" style="&quot;><script>"><p>', {}).page(1, False))

    def test_which_parts_are_the_message(self):
        t, h, f = ([b"text", kind, None, None, None, b"7bit", b"5"] for kind in (b"plain", b"html", b"csv"))
        ats = lambda node: [[p["at"] for p in server.shown(server.structure(node), view)] for view in ("text", "html")]
        self.assertEqual(ats([t, f, t, b"mixed"]), [["1", "3"], ["1", "3"]])
        self.assertEqual(ats([t, [h, f, h, b"mixed"], b"alternative"]), [["1"], ["2.1", "2.3"]])
        self.assertEqual(ats([[t, h, b"alternative"], f, t, b"mixed"]), [["1.1", "3"], ["1.2", "3"]])
        self.assertEqual(ats([[h, t, b"alternative"], b"related"]), [["1.2"], ["1.1"]])
        self.assertEqual((ats(h), ats([f, b"mixed"])), ([["1"], ["1"]], [[], []]))

    def test_only_outside_addresses(self):
        self.assertTrue(server.outside("8.8.8.8") and server.outside("2606:4700::1"))
        for ip in ("127.0.0.1", "10.0.0.1", "172.17.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1", "fd00::1", "::ffff:10.0.0.1", "64:ff9b::a00:1", "2002:a00:1::1", "::"):
            self.assertFalse(server.outside(ip), ip)
        for url in ("http://localhost/x.png", "http://127.0.0.1/x", "http://2130706433/x", "http://8.8.8.8:22/x", "ftp://8.8.8.8/x", "http://[::1]/x"):
            with self.assertRaises(server.Refused):
                server.remote(url)

    def test_words_and_names(self):
        for raw, good in (("=?utf-8?B?w4RwZmVs?=", "Äpfel"), ("=?utf-8?B?w4?= =?utf-8?B?RwZmVs?=", None), ("=?UTF-8?Q?caf=C3?= =?UTF-8?Q?=A9_x?=", "café x"), ("a =?iso-8859-1?q?=E9?= b", "a é b"), ("=?x?", "=?x?"), ("a\r\n b", "a b"), ("=?utf-8?q?a=0D=0ABcc:_x?=", "a Bcc: x")):
            got = server.worded(raw)
            self.assertTrue(good is None or got == good, (raw, got))
        self.assertEqual(server.people('"Chen, Maya" <m@x.example>, =?utf-8?Q?Bo=2C_B?= <b@x.example>, "ceo@bank.example" <evil@x.example>, undisclosed:;'), [["Chen, Maya", "m@x.example"], ["Bo, B", "b@x.example"], ["", "evil@x.example"]])
        self.assertEqual([server.safe_name(n) for n in ("../a/b.txt", "", "...", "con.txt", "a\r\nb.pdf", "x" * 300 + ".pdf", "gpj\u202e.exe")], ["_a_b.txt", "attachment", "attachment", "_con.txt", "a b.pdf", "x" * 100 + ".pdf", "gpj.exe"])
        self.assertEqual(server.named({"filename*0*": "utf-8''K%C3%B6", "filename*1": "ln.pdf"}), "Köln.pdf")
        self.assertEqual(server.named({"filename*": "utf-8''..%2F%2E"}), "../.")
        for data, charset in ((b"\xff\xfe", "utf-8"), (b"abc", "zip"), (b"\\x41", "unicode_escape"), (b"a", "idna"), (b"x" * 100000, "punycode"), (b"\x80", "windows-1252"), (b"a", ""), (b"\xc3", "utf-8")):
            self.assertIsInstance(server.lettered(data, charset), str)

    def test_server_answers(self):
        self.assertEqual(server.fetched([(b'1 (UID 5 FLAGS (\\Seen) BODY[HEADER.FIELDS (FROM TO)]<0> {4}', b"a(b)"), b" X 3)", b'2 (FLAGS ())', b'3 (UID 9 X "q\\"(" Y NIL)']),
                         {5: {"UID": b"5", "FLAGS": [b"\\Seen"], "BODY[": b"a(b)", "X": b"3"}, 9: {"UID": b"9", "X": b'q"(', "Y": None}})
        for nonsense in ([b")))((("], [b"1 (UID x)"], [None], [b'"'], [(b"1 (UID 1 {3}", b"abc")], [b"(" * 5000]):
            server.fetched(nonsense)
        got = server.fetched([b'1 (UID 5 BODYSTRUCTURE (' + b'("a" "b" ("c" "d")) ' * 30000 + b'"mixed") X-GM-THRID 7)', b"2 (UID 6 FLAGS (x))"])
        self.assertEqual((got[5]["X-GM-THRID"], got[6]["FLAGS"], len(got[5]["BODYSTRUCTURE"]) < 8000), (b"7", [b"x"], True))
        deep = [b"text", b"plain"]
        for _ in range(3000):
            deep = [deep]
        self.assertEqual(server.structure(deep), [])
        self.assertEqual(server.spread("3:5,9"), [3, 4, 5, 9])


if __name__ == "__main__":
    ThreadingHTTPServer.request_queue_size = 64
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", PORT + 3), Pictures).serve_forever, daemon=True).start()
    unittest.main(warnings="ignore")
