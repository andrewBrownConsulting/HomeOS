"""Facebook Messenger for the phone. A Matrix server keeps the conversations and mautrix-meta signs in to Messenger; this is the only door to both,
and it adds their passwords, which never leave the server. The page only signs in and out: reading and writing happens in Texts on the phone."""
import http.client
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

KEYS, DATA = Path(os.environ.get("KEYS", "/keys")), Path(os.environ.get("DATA", "/data"))
BASE, PUBLIC = os.environ.get("BASE_PATH", ""), os.environ.get("PUBLIC_HOST")   # PUBLIC is set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
MATRIX, BRIDGE = os.environ.get("MATRIX", "matrix:6167"), os.environ.get("BRIDGE", "bridge:29319")
NAME = "homeos.local"
ME = f"@user:{NAME}"
BIGGEST, PATIENCE = 50 * 2**20, 120   # bytes of one photo or message, and seconds: longer than the phone's wait for news
# What the phone and the page may ask. Everything else, such as making accounts, stays shut.
OPEN = {"matrix": r"/_matrix/client/(versions|v3/(sync|join/[^/]+|rooms/[^/]+/(messages|read_markers|send/m\.room\.message/[^/]+))|v1/media/(download|thumbnail)/.+)|/_matrix/media/v3/upload",
        "bridge": r"/v3/(whoami|contacts|search_users|create_dm/[^/]+|logout/[^/]+|login/(flows|start/[^/]+|cancel/[^/]+|step/[^/]+/[^/]+/(user_input|cookies|display_and_wait)))"}
RULES = "default-src 'none'; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


# ---- Once, before the others start

def write(path, text):
    part = path.with_name(path.name + ".part")
    part.touch(0o600)
    part.write_text(text)
    part.replace(path)


def setup():
    """Writes everything before keys.json, so a setup that was cut off is done again from the start."""
    if (KEYS / "keys.json").exists():
        return
    k = {n: secrets.token_hex(32) for n in ("register", "bridge_as", "bridge_hs", "double_as", "double_hs", "provision", "pickle")}
    write(KEYS / "conduit.toml", f"""[global]
server_name = "{NAME}"
database_backend = "sqlite"
database_path = "/matrix"
address = "0.0.0.0"
port = 6167
max_request_size = {BIGGEST}
allow_registration = true
registration_token = "{k['register']}"
allow_federation = false
allow_check_for_updates = false
trusted_servers = []
""")
    # JSON is valid YAML
    write(DATA / "config.yaml", json.dumps({
        "network": {"displayname_template": '{{or .DisplayName .Username "Unknown user"}}', "e2ee_backfill": True, "marketplace_space": False},
        "bridge": {"personal_filtering_spaces": False, "private_chat_portal_meta": True, "permissions": {ME: "admin"}},
        "database": {"type": "sqlite3-fk-wal", "uri": "file:/data/bridge.db?_txlock=immediate"},
        "homeserver": {"address": f"http://{MATRIX}", "domain": NAME},
        "appservice": {"address": f"http://{BRIDGE}", "hostname": "0.0.0.0", "port": 29319, "id": "facebook", "bot": {"username": "facebookbot", "displayname": "Messenger", "avatar": ""},
                       "as_token": k["bridge_as"], "hs_token": k["bridge_hs"], "username_template": "facebook_{{.}}"},
        "matrix": {"federate_rooms": False},
        "provisioning": {"shared_secret": k["provision"], "allow_matrix_auth": False},
        "backfill": {"enabled": True, "max_initial_messages": 50},
        "double_puppet": {"secrets": {NAME: "as_token:" + k["double_as"]}},
        "encryption": {"pickle_key": k["pickle"]},
        "logging": {"min_level": "info", "writers": [{"type": "stdout", "format": "json"}]}}, indent=1))
    write(KEYS / "keys.json", json.dumps(k))


# ---- The way to the other two

def ask(where, method, path, body=None, headers=None, timeout=PATIENCE):
    c = http.client.HTTPConnection(where, timeout=timeout)
    c.request(method, path, body, headers or {})
    return c, c.getresponse()


def mx(method, path, body=None, token=None):
    c, r = ask(MATRIX, method, "/_matrix/client/v3/" + path, None if body is None else json.dumps(body), {"Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})}, 30)
    try:
        return json.loads(r.read())
    finally:
        c.close()


def registrations(k):
    """Tells the Matrix server about the bridge, and about the bridge writing in our own name what was sent from Messenger itself."""
    def one(name, url, own, bot, users):
        return json.dumps({"id": name, "url": url, "as_token": k[own + "_as"], "hs_token": k[own + "_hs"], "sender_localpart": bot, "rate_limited": False, "namespaces": {"users": users, "aliases": [], "rooms": []}}, indent=1)
    at = re.escape(":" + NAME)
    return {"facebook": one("facebook", f"http://{BRIDGE}", "bridge", "facebookbot", [{"regex": f"^@facebookbot{at}$", "exclusive": True}, {"regex": f"^@facebook_.*{at}$", "exclusive": True}]),
            "double": one("double", None, "double", "homeosdouble", [{"regex": f"^@.*{at}$", "exclusive": False}])}


def sign_in(k):
    """The user's token. The registrations are taken out of the Matrix server's admin room again, because their passwords would go along to the phone."""
    found = token(k)
    room = "rooms/" + quote(mx("GET", "directory/room/" + quote(f"#admins:{NAME}"), token=found)["room_id"])
    for e in mx("GET", room + "/messages?dir=b&limit=100", token=found)["chunk"]:
        if "register-appservice\n" in e["content"].get("body", "") and "event_id" not in mx("PUT", f"{room}/redact/{quote(e['event_id'])}/{secrets.token_hex(8)}", {}, found):
            raise RuntimeError("the registrations are still in the admin room")
    return found


def token(k):
    """Signs in as the one user, and makes the account and both registrations the first time."""
    double = lambda: mx("POST", "login", {"type": "m.login.application_service", "identifier": {"type": "m.id.user", "user": "user"}}, k["double_as"])
    if "access_token" in (me := double()):
        return me["access_token"]
    body = {"username": "user", "password": k["register"]}
    first = mx("POST", "register", body)
    if "session" in first:
        first = mx("POST", "register", {**body, "auth": {"type": "m.login.registration_token", "token": k["register"], "session": first["session"]}})
    if "access_token" not in first:   # there already, from a start that was cut off
        first = mx("POST", "login", {"type": "m.login.password", "identifier": {"type": "m.id.user", "user": "user"}, "password": k["register"]})
    room = mx("GET", "directory/room/" + quote(f"#admins:{NAME}"), token=first["access_token"])["room_id"]
    for text in registrations(k).values():
        mx("PUT", f"rooms/{quote(room)}/send/m.room.message/{secrets.token_hex(8)}", {"msgtype": "m.text", "body": f"@conduit:{NAME}: register-appservice\n```\n{text}\n```"}, first["access_token"])
    for _ in range(100):
        if "access_token" in (me := double()):
            return me["access_token"]
        time.sleep(.2)
    raise RuntimeError("the Matrix server didn't take the registrations")


class Way:
    """The passwords for both, once the Matrix server is up."""
    keys, token = None, None

    def open(self):
        self.keys = json.loads((KEYS / "keys.json").read_text())
        while not self.token:
            try:
                self.token = sign_in(self.keys)
            except (OSError, ValueError, KeyError, RuntimeError, http.client.HTTPException) as e:
                print("Waiting for the Matrix server:", type(e).__name__, flush=True)
                time.sleep(2)
        print("Ready", flush=True)


WAY = Way()


class Handler(BaseHTTPRequestHandler):
    protocol_version, timeout = "HTTP/1.1", 300

    def log_message(self, *args):   # addresses hold names and numbers
        pass

    def reply(self, status, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": len(data), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": RULES, "Referrer-Policy": "no-referrer"}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(data)

    def handle_one(self):
        size = self.headers.get("Content-Length", "0")
        if not size.isdecimal() or int(size) > BIGGEST or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self.reply(413, {"error": "Too big"})
        body = self.rfile.read(int(size))
        if self.headers.get("Host", "").rsplit(":", 1)[0] not in HOSTS or self.command != "GET" and self.headers.get("X-HomeOS") != "1":
            return self.reply(403, {"error": "Not from here"})
        url = urlsplit(self.path)
        if not url.path.startswith(BASE + "/"):
            return self.reply(404, {"error": "Not found"})
        path = url.path[len(BASE):]
        if self.command == "GET" and path == "/":
            return self.reply(200, Path(__file__).with_name("index.html").read_bytes(), "text/html; charset=utf-8")
        if self.command == "GET" and path == "/api/health":
            return self.reply(200, {"ok": True, "ready": bool(WAY.token)})
        for where, rule in OPEN.items():
            if path.startswith(f"/api/{where}/") and re.fullmatch(rule, rest := path[len(f"/api/{where}"):]) and "/.." not in rest and not re.search("%2e%2e|%00", rest, re.IGNORECASE):
                return self.relay(where, rest, dict(parse_qsl(url.query)), body)
        self.reply(404, {"error": "Not found"})

    def relay(self, where, path, query, body):
        if not WAY.token:
            return self.reply(503, {"error": "Still starting, try again in a minute"})
        for own in ("user_id", "access_token"):
            query.pop(own, None)
        if where == "bridge":
            query["user_id"] = ME
        headers = {"Authorization": "Bearer " + (WAY.token if where == "matrix" else WAY.keys["provision"]), "Content-Type": self.headers.get("Content-Type", "application/json")}
        try:
            # Signing in can wait minutes for a yes on another device
            c, r = ask(MATRIX if where == "matrix" else BRIDGE, self.command, ("/_matrix/provision" if where == "bridge" else "") + path + ("?" + urlencode(query) if query else ""), body or None, headers, 600 if where == "bridge" else PATIENCE)
            with r:
                data = r.read()
            c.close()
        except (OSError, http.client.HTTPException):
            return self.reply(502, {"error": "Messenger's part of the server isn't answering"})
        kind = r.headers.get("Content-Type", "application/json")
        # A stranger's file must never open as a page of this site
        self.reply(r.status, data, kind if re.match("application/json|image/(jpeg|png|gif|webp)$|video/|audio/", kind) else "application/octet-stream")

    do_GET = do_POST = do_PUT = handle_one


if __name__ == "__main__":
    if sys.argv[1:] == ["setup"]:
        setup()
    else:
        threading.Thread(target=WAY.open, daemon=True).start()
        ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3700))), Handler).serve_forever()
