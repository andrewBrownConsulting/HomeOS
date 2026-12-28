import os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def busy():
    db = sqlite3.connect("/state/notes.db", timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)")
    while True:
        with db:
            db.execute("INSERT INTO notes (body) VALUES (hex(randomblob(500)))")
        time.sleep(0.02)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code = 200 if self.headers.get("Host") == os.environ["PUBLIC_HOST"] else 403
        try:
            body = "\n".join(sorted(os.listdir("/files"))).encode()
        except OSError:
            code, body = 502, b"files are away"
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

threading.Thread(target=busy, daemon=True).start()
ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
