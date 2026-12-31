"""The real Claude service, for the tests of the apps that use it. The made-up Claude API behind it is each test's own."""
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


class Service:
    def __init__(self, port, upstream, app, monthly=5, key=True):
        self.dir, self.port, self.app = tempfile.TemporaryDirectory(), port, app
        self.passed = secrets.token_hex(8)   # its own, so that nothing left over from the test before gets in
        self.env = {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port + 1}", "ANTHROPIC_API_KEY": self.passed}   # for the app
        self.start(upstream, monthly)
        if key:
            self.key()

    def start(self, upstream, monthly=5):
        self.p = subprocess.Popen([sys.executable, Path(__file__).parent / "server.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "DATA": self.dir.name, "PORT": str(self.port),
            "APPS_PORT": str(self.port + 1), "UPSTREAM": upstream, "CLAUDE_APPS": json.dumps({self.app: self.passed}), "CLAUDE_LIMITS": f"{self.app}={monthly}", "PUBLIC_HOST": "", "BASE_PATH": ""})
        for _ in range(200):
            try:
                return self.about()
            except OSError:
                time.sleep(.05)
        raise AssertionError("the Claude service didn't start")

    def about(self):
        with urllib.request.urlopen(urllib.request.Request(self.env["ANTHROPIC_BASE_URL"] + "/about", headers={"x-api-key": self.passed}), timeout=5) as r:
            return json.load(r)

    def key(self, there=True):
        """Puts a key there, or takes it away, without asking Claude whether it's a good one."""
        path = Path(self.dir.name, "claude.key")
        path.write_text("sk-ant-test") if there else path.unlink(missing_ok=True)

    def sql(self, sql, *args):
        db = sqlite3.connect(self.dir.name + "/claude.db", isolation_level=None, timeout=10)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def had(self, dollars):
        """As if this much was spent this month, and nothing else."""
        self.sql("DELETE FROM call")
        self.sql("INSERT INTO call (at, month, app, model, cost, state) VALUES (?, strftime('%Y-%m'), ?, '', ?, 'before')", time.time(), self.app, dollars)

    def stop(self):
        self.p.kill(), self.p.wait()

    def close(self):
        self.stop(), self.dir.cleanup()
