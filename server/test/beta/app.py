import os, sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

def note():   # fails, and so does the health check, when the database can't be written
    db = sqlite3.connect("/state/notes.db")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)")
        db.execute("INSERT INTO notes (body) VALUES ('visit')")
    db.close()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        note()
        self.send_response(200 if self.headers.get("Host") == os.environ["PUBLIC_HOST"] else 403)
        self.end_headers()
        self.wfile.write(b"beta")

HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
