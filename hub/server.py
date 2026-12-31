"""The HomeOS front page, and the tabs every app shows on top. It only reads: which apps there are, when each was backed up, and
how full the server is."""
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATUS, HOST = os.environ.get("STATUS", "/status"), os.environ.get("PUBLIC_HOST", "")
HERE = os.path.dirname(os.path.abspath(__file__))
# Each app's tabs: name, and the part of its page. In this order; an app that isn't here still gets one, with its own name.
TABS = {"photos": [("Photos", "")], "shelf": [("Books", "#books"), ("Podcasts", "#podcasts")], "music": [("Music", "")], "watch": [("Videos", "")], "movies": [("Movies", "")], "paper": [("News", "")], "keep": [("Notes", "#"), ("Files", "#Files/")],
        "agenda": [("Calendar", "#calendar"), ("Contacts", "#contacts")], "mail": [("Mail", "")], "chat": [("Messenger", "")], "cards": [("Flash Cards", "")],
        "claude": []}   # it has no page of its own, only Settings
FINDS = {"photos", "shelf", "music", "watch", "movies", "paper", "keep", "agenda", "cards"}   # the apps that answer the search box on every page
TOOLS = {"photos", "shelf", "music", "watch", "paper", "keep", "agenda"}   # the apps that let the assistant do things, over MCP
FEEDS = {"paper", "watch", "shelf"}   # the apps with new things to show, as in index.html
RULES = "default-src 'none'; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def memory():
    with open("/proc/meminfo") as f:
        m = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":") for line in f)}
    return {"used": m["MemTotal"] - m["MemAvailable"], "total": m["MemTotal"]}


def disk():
    d = os.statvfs(STATUS)
    return {"used": (d.f_blocks - d.f_bfree) * d.f_frsize, "total": (d.f_blocks - d.f_bfree + d.f_bavail) * d.f_frsize}


def box():
    """How full the Storage Box is, as the server last noted it. Nothing without a box, or when the note is old: then it can't be reached."""
    try:
        with open(STATUS + "/box.json") as f:
            return {**json.load(f), "old": time.time() - os.fstat(f.fileno()).st_mtime > 1800}
    except (OSError, ValueError):
        return None


def backed_up(name):
    try:
        return os.stat(f"{STATUS}/{name}/last-backup").st_mtime
    except OSError:
        return None


def apps():
    """Every app's address: a path on this site, or a whole one elsewhere."""
    with open(STATUS + "/apps.json") as f:
        found = json.load(f)
    order = [*TABS, *found]
    return {n: at[len(HOST):] + "/" if at.startswith(HOST + "/") else f"https://{at}/" for n, at in sorted(found.items(), key=lambda a: order.index(a[0]))
            if n != "hub" and re.fullmatch("[a-z0-9-]+", n)}


def tabs():
    """The tabs, written into the script, so they are there from the first moment."""
    here = {n: at for n, at in apps().items() if at[0] == "/"}
    found = [["Home", "/"]] + ([["What's new", "/#whats-new"]] if FEEDS & {*here} else []) + [[name, at + part] for n, at in here.items() for name, part in TABS.get(n, [(n.capitalize(), "")])]
    with open(HERE + "/tabs.js") as f:
        return f.read().replace("/* tabs */ []", json.dumps(found)).replace("/* finds */ []", json.dumps([at for n, at in here.items() if n in FINDS])) \
            .replace('/* asks */ ""', json.dumps(here.get("paper", ""))).replace("/* tools */ []", json.dumps([[at, " and ".join(t[0] for t in TABS[n])] for n, at in here.items() if n in TOOLS])).encode()


def hub():
    return {"apps": [{"name": n, "at": at, "backup": backed_up(n)} for n, at in apps().items()],
            "memory": memory(), "disk": disk(), "box": box()}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        host = self.headers.get("Host", "").lower()
        if self.path == "/api/health":   # says only yes, so the health check may use any host name
            return self.reply(200, b'{"ok": true}')
        if host != HOST if HOST else not re.fullmatch(r"(localhost|127\.0\.0\.1)(:\d+)?", host):
            return self.reply(403, b'{"error": "Wrong address"}')
        if self.path == "/":
            with open(HERE + "/index.html", "rb") as f:
                return self.reply(200, f.read(), "text/html; charset=utf-8")
        if self.path in ("/api/hub", "/tabs.js"):
            try:
                return self.reply(200, json.dumps(hub()).encode()) if self.path == "/api/hub" else self.reply(200, tabs(), "text/javascript; charset=utf-8")
            except (OSError, ValueError) as e:
                print("can't read the server's notes:", e, flush=True)
                return self.reply(503, b'{"error": "The server\'s notes can\'t be read"}')
        self.reply(404, b'{"error": "Not found"}')

    def reply(self, code, body, kind="application/json"):
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", len(body)), ("Cache-Control", "no-store"), ("Content-Security-Policy", RULES),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("", int(os.environ.get("LISTEN", 3700))), Handler).serve_forever()
