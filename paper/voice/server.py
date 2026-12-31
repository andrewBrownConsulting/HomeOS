"""The voice of the news podcast. Only the News app gets here: POST /start with the script, GET /state until it's done, GET /sound. It waits its turn: not while memory is short or the nightly backup runs."""
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE, SOUND = os.path.dirname(os.path.abspath(__file__)), os.environ.get("SOUND", "/tmp/episode.mp3")
NEEDS = int(os.environ.get("NEEDS_MB", 1400))   # MB that must be free on the whole server: recording takes up to 1,050
BACKUP = ("03:25", "03:50")   # UTC
LONGEST = 2700   # seconds a recording may take; about five minutes is usual
LOCK, NOW = threading.Lock(), {"busy": False, "done": 0, "of": 0, "error": "", "starts": None, "long": 0}


def free():
    with open("/proc/meminfo") as f:   # the server's, not only this container's
        return next(int(line.split()[1]) // 1024 for line in f if line.startswith("MemAvailable"))


def why_not():
    if BACKUP[0] <= f"{datetime.now(timezone.utc):%H:%M}" < BACKUP[1]:
        return "backup"
    return "memory" if free() < NEEDS else ""


def record(parts):
    p = subprocess.Popen([sys.executable, HERE + "/record.py", SOUND], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    late = threading.Timer(LONGEST, p.kill)
    late.start()
    try:
        json.dump(parts, p.stdin)
        p.stdin.close()
        for line in p.stdout:
            if line.startswith("{"):
                NOW.update(json.loads(line))
    except (OSError, ValueError) as e:
        print("failed:", repr(e), flush=True)
    finally:
        p.wait()
        late.cancel()
        NOW.update(busy=False, error=NOW["error"] or ("" if p.returncode == 0 and NOW["starts"] else "stopped"))


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/state":
            return self.reply(200, NOW)
        if self.path == "/sound" and NOW["starts"] and not NOW["busy"]:
            with open(SOUND, "rb") as f:
                return self.reply(200, f.read(), "audio/mpeg")
        self.reply(404, {})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if self.path != "/start" or not 0 < size < 2**16:
            return self.reply(400, {})
        parts = json.loads(self.rfile.read(size))
        with LOCK:
            if no := "busy" if NOW["busy"] else why_not():
                return self.reply(503, {"wait": no})
            NOW.update(busy=True, done=0, of=len(parts), error="", starts=None, long=0)
        threading.Thread(target=record, args=[parts], daemon=True).start()
        self.reply(200, {})

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3900))), Handler).serve_forever()
