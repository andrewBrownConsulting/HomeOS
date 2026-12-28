"""HomeOS Keep: notes and small files from the phone, with every old version kept. Nothing is ever overwritten."""
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

DATA = os.environ.get("DATA", "/data")
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
LOG, BLOBS = f"{DATA}/log.jsonl", f"{DATA}/blobs"
BIGGEST, SPARE = 50 * 2**20, 2**30


class Clash(Exception):
    """The file changed since the sender last saw it."""


class Store:
    """An add-only list of changes plus one file per content, so a backup taken at any moment is good."""
    def __init__(self):
        os.makedirs(BLOBS, exist_ok=True)
        self.lock, self.history, self.lines = threading.Lock(), {}, 0
        good = 0
        if os.path.exists(LOG):
            with open(LOG, "rb") as f:
                for line in f:
                    try:
                        entry = json.loads(line) if line.endswith(b"\n") else None
                    except ValueError:
                        entry = None
                    if entry is None:   # only the last line can be cut short, by a power cut
                        if f.read(1):
                            raise SystemExit("log.jsonl is damaged in the middle: restore it from the backup")
                        break
                    good += len(line)
                    self.take(entry)
            if good < os.path.getsize(LOG):
                os.truncate(LOG, good)
        if not self.lines:
            self.add({"store": secrets.token_hex(8)})

    def take(self, entry):
        self.lines += 1
        if "store" in entry:
            self.name = entry["store"]
        else:
            self.history.setdefault(entry["path"], []).append(entry)

    def add(self, entry):
        with open(LOG, "ab") as f:
            f.write(json.dumps(entry, ensure_ascii=False).encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
        self.take(entry)

    def now(self, path):
        return self.history[path][-1]["sum"] if path in self.history else None

    def change(self, path, base, new, size, at, by):
        """new is None to delete. base is what the sender last saw, None for nothing."""
        with self.lock:
            now = self.now(path)
            if new != now:
                if base != now:
                    raise Clash(now)
                self.add({"path": path, "sum": new, "size": size, "at": at, "by": by, "saved": round(time.time(), 3)})
            return {"sum": new, "lines": self.lines}

    def files(self, under):
        with self.lock:
            last = {p: h[-1] for p, h in self.history.items() if p.startswith(under)}
            return {"store": self.name, "lines": self.lines, "files": {p: {k: e[k] for k in ("sum", "size", "at")} for p, e in last.items() if e["sum"]},
                    "deleted": {p: {"sum": self.history[p][-2]["sum"], "at": e["saved"]} for p, e in last.items() if not e["sum"]}}

    def versions(self, path):
        with self.lock:
            return [{k: e[k] for k in ("sum", "size", "at", "by", "saved")} for e in reversed(self.history.get(path, []))]


def blob(sum_):
    if not re.fullmatch(r"[0-9a-f]{64}", sum_):
        raise ValueError("bad name")
    return f"{BLOBS}/{sum_[:2]}/{sum_}"


def clean(path):
    if not path or len(path.encode()) > 500 or re.search(r"[\x00-\x1f\\]", path) or any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError("bad path")
    return path


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, code, body, kind="application/json", **headers):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(data), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def handled(self, work):
        if self.headers.get("Host", "").rsplit(":", 1)[0] not in HOSTS or self.command != "GET" and self.headers.get("X-HomeOS") != "1":
            self.close_connection = True
            return self.reply(403, {"error": "Not available at this address"})
        try:
            url = urlparse(self.path)
            work(url.path, {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()})
        except Clash as e:
            self.reply(409, {"error": "Changed somewhere else", "sum": e.args[0]})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (ValueError, KeyError, TypeError):
            self.close_connection = True
            self.reply(400, {"error": "Bad request"})
        except OSError as e:
            print("failed:", e, flush=True)
            self.close_connection = True
            self.reply(500, {"error": "Couldn't save that"})

    def do_GET(self):
        self.handled(self.get)

    def do_POST(self):
        self.handled(self.post)

    def get(self, path, q):
        if path == "/":
            with open(PAGE, "rb") as f:
                return self.reply(200, f.read(), "text/html; charset=utf-8", **{"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"})
        if path == "/api/files":
            return self.reply(200, STORE.files(q.get("under", "")))
        if path == "/api/versions":
            return self.reply(200, {"versions": STORE.versions(clean(q["path"]))})
        if path.startswith("/blob/"):
            file = blob(path[6:])
            if not os.path.exists(file):
                return self.reply(404, {"error": "Not found"})
            with open(file, "rb") as f:
                name = quote(os.path.basename(q.get("name", "file")), safe="")
                return self.reply(200, f.read(), "application/octet-stream", **{"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
        self.reply(404, {"error": "Not found"})

    def post(self, path, q):
        size = int(self.headers.get("Content-Length") or 0)
        if path not in ("/api/put", "/api/delete"):
            self.close_connection = True
            return self.reply(404, {"error": "Not found"})
        name, base, at, by = clean(q["path"]), q["base"] or None, round(float(q.get("at") or time.time()), 3), q.get("by", "")[:40]
        if path == "/api/delete":
            self.rfile.read(min(size, 2**16))
            return self.reply(200, STORE.change(name, base, None, 0, at, by))
        if size > BIGGEST or shutil.disk_usage(DATA).free - size < SPARE:
            self.close_connection = True
            return self.reply(413 if size > BIGGEST else 507, {"error": "Too big" if size > BIGGEST else "Not enough space left"})
        digest, left = hashlib.sha256(), size
        with tempfile.NamedTemporaryFile(dir=BLOBS, delete_on_close=False) as f:
            while left:
                block = self.rfile.read(min(left, 2**18))
                if not block:
                    raise ConnectionResetError("cut short")
                digest.update(block)
                f.write(block)
                left -= len(block)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            file = blob(digest.hexdigest())
            if not os.path.exists(file):
                os.makedirs(os.path.dirname(file), exist_ok=True)
                os.link(f.name, file)
        self.reply(200, STORE.change(name, base, digest.hexdigest(), size, at, by))

    def log_message(self, *args):
        pass


os.umask(0o077)
STORE = Store()
if __name__ == "__main__":
    print("HomeOS Keep:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3700))), Handler).serve_forever()
