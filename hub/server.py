"""The HomeOS front page. It only reads: which apps there are, when each was backed up, and how full the server is."""
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATUS, HOST = os.environ.get("STATUS", "/status"), os.environ.get("PUBLIC_HOST", "")
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
RULES = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def memory():
    with open("/proc/meminfo") as f:
        m = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":") for line in f)}
    return {"used": m["MemTotal"] - m["MemAvailable"], "total": m["MemTotal"]}


def disk():
    d = os.statvfs(STATUS)
    return {"used": (d.f_blocks - d.f_bfree) * d.f_frsize, "total": (d.f_blocks - d.f_bfree + d.f_bavail) * d.f_frsize}


def backed_up(name):
    try:
        return os.stat(f"{STATUS}/{name}/last-backup").st_mtime
    except OSError:
        return None


def hub():
    with open(STATUS + "/apps.json") as f:
        apps = json.load(f)
    return {"apps": [{"name": n, "host": h, "backup": backed_up(n)} for n, h in apps.items() if n != "hub" and re.fullmatch("[a-z0-9-]+", n)],
            "memory": memory(), "disk": disk()}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        host = self.headers.get("Host", "").lower()
        if self.path == "/api/health":   # says only yes, so the health check may use any host name
            return self.reply(200, b'{"ok": true}')
        if host != HOST if HOST else not re.fullmatch(r"(localhost|127\.0\.0\.1)(:\d+)?", host):
            return self.reply(403, b'{"error": "Wrong address"}')
        if self.path == "/":
            with open(PAGE, "rb") as f:
                return self.reply(200, f.read(), "text/html; charset=utf-8")
        if self.path == "/api/hub":
            try:
                return self.reply(200, json.dumps(hub()).encode())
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
