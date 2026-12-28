import os
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.headers.get("Host") == os.environ["PUBLIC_HOST"] else 403)
        self.end_headers()
        self.wfile.write(b"beta")

HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
