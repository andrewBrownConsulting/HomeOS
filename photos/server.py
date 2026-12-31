"""HomeOS Photos: a small upload-and-look app. Immich does the storing, thumbnails and video behind it."""
import heapq
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import mcp

ENGINE, EYES, STATE = os.environ.get("ENGINE", "immich:2283"), os.environ.get("EYES", "eyes:3003"), "/state/engine.json"
PUBLIC = os.environ.get("PUBLIC_HOST")  # set only on the server, where the tunnel refuses anyone without a Cloudflare login
BASE = os.environ.get("BASE_PATH", "")   # such as "/photos", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
BACKUP = "/status/last-backup"
SPARE = 3 * 2**30  # a full disk would stop the database, so refuse uploads before that
PARTS = "/state/parts"   # Cloudflare refuses requests over 100 MB, so the page sends big files in pieces
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
VIEWS = {"thumb": "thumbnail?size=thumbnail", "view": "thumbnail?size=preview", "full": "thumbnail?size=fullsize", "video": "video/playback", "original": "original"}
CAN = ["asset.read", "asset.view", "asset.download", "asset.upload", "asset.delete", "person.read", "person.update", "job.create", "job.read"]
KEY = ""


def engine(method, path, body=None, headers=None, timeout=120):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://{ENGINE}/api{path}", data, {"Content-Type": "application/json", **(headers or {"x-api-key": KEY})}, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def connect():
    """First run: makes the engine's only account and a limited key, both kept in /state."""
    for _ in range(150):
        try:
            engine("GET", "/server/ping", headers={"Accept": "*/*"})
            break
        except (OSError, ValueError):
            time.sleep(2)
    os.umask(0o077)
    saved = json.load(open(STATE)) if os.path.exists(STATE) else {"email": "photos@homeos.example", "password": secrets.token_urlsafe(24)}

    def save():
        with open(STATE + ".part", "w") as f:
            json.dump(saved, f)
        os.replace(STATE + ".part", STATE)

    save()
    if saved.get("can") != CAN:   # the first run, or this version may do more than the last
        login = {k: saved[k] for k in ("email", "password")}
        if not engine("GET", "/server/config", headers={"Accept": "*/*"})["isInitialized"]:
            engine("POST", "/auth/admin-sign-up", {**login, "name": "HomeOS"}, {"Accept": "*/*"})
        token = engine("POST", "/auth/login", login, {"Accept": "*/*"})["accessToken"]
        saved["key"] = engine("POST", "/api-keys", {"name": "HomeOS Photos", "permissions": CAN}, {"Authorization": "Bearer " + token})["secret"]
        saved["can"] = CAN
        save()
    return saved["key"]


def backup_age():
    """Hours since the last good backup; None where no backups are set up, -1 when none has finished yet."""
    if not PUBLIC:
        return None
    return round((time.time() - os.stat(BACKUP).st_mtime) / 3600) if os.path.exists(BACKUP) else -1


def piece(q):
    if not re.fullmatch(UUID, q["parts"][0]):
        raise ValueError("bad upload id")
    return f"{PARTS}/{q['parts'][0]}"


def seconds(length):
    """The engine gives milliseconds or h:mm:ss, depending on its version."""
    if isinstance(length, str):
        h, m, s = length.split(":")
        length = (int(h) * 3600 + int(m) * 60 + float(s)) * 1000
    return length / 1000 if length else None


def brief(a):
    return {"id": a["id"], "name": a["originalFileName"], "at": a["localDateTime"], "video": a["type"] == "VIDEO", "seconds": seconds(a.get("duration")),
            "live": a.get("livePhotoVideoId")}   # the moving half of a live photo, which is a hidden video of its own


def photos(page, words="", person=""):
    """The newest first, all of them or one person's. With words: the 100 that look most like them, the best first."""
    if words:
        found = engine("POST", "/search/smart", {"query": words[:200], "size": 100})["assets"]
        return {"items": [brief(a) for a in found["items"]], "next": None, "backup": backup_age()}
    who = {"personIds": [person]} if person else {}
    found = engine("POST", "/search/metadata", {"page": page, "size": 200, "order": "desc", "visibility": "timeline", **who})["assets"]
    return {"items": [brief(a) for a in found["items"]], "next": int(found["nextPage"]) if found.get("nextPage") else None, "backup": backup_age()}


def people():
    """Everyone the engine has seen in at least three photos, those with a name first."""
    return [{"id": p["id"], "name": p["name"]} for p in engine("GET", "/people?size=200")["people"]]


def photo(asset):
    """One photo, for the page to open by its address. None if it has gone."""
    try:
        a = engine("GET", "/assets/" + asset)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 404):   # the engine says 400 for one it doesn't have
            raise
        return None
    return None if a["isTrashed"] else brief(a)


# The search over all apps. The engine can't look for words in all of a photo's details at once, so their words are kept here, in memory.
WORDS, SEARCHING = {}, threading.Lock()   # id: (words, seconds, title, from, is it a video)
LOOKED = 0.0
MOST = 100   # pages of 1000, the newest first


def simple(text):
    """For comparing: no capitals, accents, commas or double spaces."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).replace(",", " ").split())


def described(a):
    exif, day, video = a.get("exifInfo") or {}, datetime.fromisoformat(a["localDateTime"]), a["type"] == "VIDEO"
    about, name = " ".join((exif.get("description") or "").split())[:1000], a["originalFileName"]
    title = ", ".join([p for p in (exif.get("city"), exif.get("country")) if p] + [f"{day.day} {day:%B} {day.year}"])
    more = [exif.get("state"), exif.get("make"), exif.get("model"), f"{day:%Y-%m-%d}", "video" if video else "photo", name, about]
    return (simple(title) + "\n " + simple(" ".join(m for m in more if m)), int(datetime.fromisoformat(a["fileCreatedAt"]).timestamp()),
            title, " · ".join(p for p in (about[:100], name) if p), video)


def look():
    """Brings the words up to date. After the first time it only asks what changed, the bin included."""
    global LOOKED
    with SEARCHING:
        now, page = time.time(), 1
        if now - LOOKED > 7 * 86400:   # the engine forgets what was in the bin after 30 days, and then can't say it has gone
            WORDS.clear()
        since = {"updatedAfter": datetime.fromtimestamp(LOOKED - 60, timezone.utc).isoformat().replace("+00:00", "Z")} if WORDS else {}   # a photo's details are saved a moment after it
        while page and page <= MOST:
            found = engine("POST", "/search/metadata", {"page": page, "size": 1000, "order": "desc", "withExif": True, "withDeleted": True, **since})["assets"]
            for a in found["items"]:
                if a["isTrashed"] or a["visibility"] == "hidden":   # hidden: the moving half of a live photo
                    WORDS.pop(a["id"], None)
                else:
                    WORDS[a["id"]] = described(a)
            page = int(found["nextPage"]) if found.get("nextPage") else None
        LOOKED = now
        return list(WORDS.items())


def find(text):
    q = simple(text.strip()[:100])
    parts = q.split()
    if not parts:
        return []

    def best(hit):   # then whole words before the middle of one, so that 5 July comes before 15 July
        words, at = hit[1][:2]
        title = words[:words.index("\n")]
        return not title.startswith(q), " " + q not in title, sum(" " + p not in " " + words for p in parts), -at, hit[0]
    return [{"title": title, "from": of, "kind": "Video" if video else "Photo", "at": at, "picture": "thumb/" + id_, "open": "#" + id_}
            for id_, (_, at, title, of, video) in heapq.nsmallest(8, (i for i in look() if all(p in i[1][0] for p in parts)), key=best)]


TOOLS = [mcp.tool("find", "Look in the photos", "The best 8 of the person's photos and videos with all of these words: country, date such as 5 July 2025 or July 2025, file name, description, camera, photo or video. "
                  "It can't see what is in a picture, and knows no towns.", lambda words: mcp.linked(BASE, [{**f, "at": None} for f in find(words)]), {"words": mcp.text("A few words", maxLength=100)})]


def warm():   # so that the first search needn't wait for the whole library
    try:
        look()
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as e:
        print("search:", repr(e), flush=True)


# --- Status: what is being worked on, what is done, and what isn't working ---------------------------------------------------

# The engine's queues only say how much is left, and a photo that failed leaves them like any other. So what is done is counted
# in its database, only reading. This fits the pinned version: after an upgrade, test.sh says if it no longer does.
COUNT = """WITH a AS (SELECT * FROM asset WHERE "deletedAt" IS NULL AND visibility <> 'hidden') SELECT count(*),
count(*) FILTER (WHERE EXISTS (SELECT FROM asset_file f WHERE f."assetId" = a.id AND f.type = 'thumbnail')),
count(*) FILTER (WHERE EXISTS (SELECT FROM smart_search s WHERE s."assetId" = a.id)),
count(*) FILTER (WHERE EXISTS (SELECT FROM asset_job_status j WHERE j."assetId" = a.id AND j."facesRecognizedAt" IS NOT NULL)),
(SELECT count(*) FROM person), coalesce(extract(epoch FROM max("createdAt"))::bigint, 0) FROM a"""
DATABASE = {"PGHOST": "db", "PGUSER": "postgres", "PGPASSWORD": "internal", "PGDATABASE": "immich", "PGCONNECT_TIMEOUT": "3",
            "PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=5000"}
STATUS, ASKING, RETRY = {"at": 0.0}, threading.Lock(), (60, 300, 1800, 6 * 3600)   # seconds until a failed photo's next try


def awake():
    """Does the part that looks at photos answer?"""
    try:
        urllib.request.urlopen(f"http://{EYES}/ping", timeout=3).close()
        return True
    except (OSError, http.client.HTTPException):
        return False


def part(name, state, text):
    return {"name": name, "state": state, "text": text}   # ok, busy or bad


def progress(name, done, total, queued, working, finished, stopped=""):
    """One job over all photos. Not done and not queued either means that it failed."""
    left = total - done
    if stopped and (left or queued):
        return part(name, "bad", f"{stopped} {done:,} of {total:,} done")
    if queued or (left and working):
        return part(name, "busy", f"{done:,} of {total:,} done")
    if left:
        return part(name, "bad", f"{left:,} of {total:,} failed, and will be tried again")
    return part(name, "ok", finished)


def look_around():
    parts = []
    try:
        jobs = {k: sum(v["jobCounts"][c] for c in ("active", "waiting", "delayed")) for k, v in engine("GET", "/jobs", timeout=8).items()}
        got = subprocess.run(["psql", "-XAt", "-F", " ", "-c", COUNT], env={**os.environ, **DATABASE}, capture_output=True, text=True, timeout=10, check=True)
        total, thumbs, seen, faced, known, newest = map(int, got.stdout.split())
        parts.append(part("Library", "ok", f"{total:,} photos and videos"))
        new = jobs["metadataExtraction"] + jobs["thumbnailGeneration"]
        parts.append(progress("Previews", thumbs, total, jobs["thumbnailGeneration"], new, "All made"))
        parts.append(part("Videos", *(("busy", f"{jobs['videoConversion']:,} left to convert") if jobs["videoConversion"] else ("ok", "Nothing left to convert"))))
        stopped = "" if awake() else "Stopped: the part that looks at photos isn't answering."
        parts.append(progress("Search", seen, total, jobs["smartSearch"], new, "Every photo can be found by what is in it", stopped))
        faces = progress("Faces", faced, total, jobs["faceDetection"], new, f"Every photo checked, {known:,} {'person' if known == 1 else 'people'} found", stopped)
        if faces["state"] == "ok" and jobs["facialRecognition"]:
            faces = part("Faces", "busy", f"Working out who is who, {jobs['facialRecognition']:,} faces left")
        parts.append(faces)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, subprocess.SubprocessError) as e:
        print("status:", repr(e), getattr(e, "stderr", None) or "", flush=True)
        known = newest = None
        parts.append(part("Photo engine", "bad", "It isn't answering, so nothing else can be checked"))
    age = backup_age()
    if age is not None:
        parts.append(part("Backup", "bad" if age < 0 or age >= 48 else "ok", "None has finished yet" if age < 0 else "The last one was less than an hour ago" if age < 1 else f"The last one was {age} hour{'s' * (age > 1)} ago" if age < 48 else f"The last one was {age // 24} days ago"))
    free = min(shutil.disk_usage(d).free for d in ("/state", "/library", "/library/upload") if os.path.isdir(d))
    parts.append(part("Space", "bad" if free < SPARE else "ok", f"{free / 10**9:,.0f} GB free" + (", too little for new photos" if free < SPARE else "")))
    return {"parts": parts, "people": known, "newest": newest}


def status():
    """Asked for by every open page, so it is worked out at most every three seconds."""
    with ASKING:
        if time.monotonic() - STATUS["at"] > 3 or "is" not in STATUS:
            STATUS.update({"is": look_around(), "at": time.monotonic()})
        return STATUS["is"]


def catch_up():
    """New photos join the engine's queues by themselves. This adds those that aren't done: from before, or failed."""
    tries, last = 0, 0.0
    while True:
        failed = [p for p in status()["parts"] if p["name"] in ("Search", "Faces") and p["state"] == "bad"]
        if not failed:
            tries = 0
        elif awake() and (not tries or time.monotonic() - last > RETRY[min(tries, len(RETRY)) - 1]):   # sent to it while it starts, they would fail again
            for queue in "smartSearch", "faceDetection":
                try:
                    engine("PUT", "/jobs/" + queue, {"command": "start", "force": False})
                except (OSError, ValueError, http.client.HTTPException) as e:   # 400 while it is still busy with the last lot
                    print("queue:", queue, repr(e), flush=True)
            tries, last = tries + 1, time.monotonic()
        time.sleep(10)


def have(sums):
    """Which of these files (by SHA-1) are stored, trash included. The phone asks before sending, and again after, to be sure."""
    if not isinstance(sums, list) or len(sums) > 500 or not all(isinstance(s, str) and re.fullmatch(r"[0-9a-f]{40}", s) for s in sums):
        raise ValueError("bad checksums")
    found = engine("POST", "/assets/bulk-upload-check", {"assets": [{"id": s, "checksum": s} for s in sums]})["results"] if sums else []
    return {"have": {r["id"]: r["assetId"] for r in found if r["action"] == "reject" and r.get("assetId")}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def parse_request(self):
        """On a site shared with other apps, our own path comes first in every address."""
        if not super().parse_request():
            return False
        if BASE and self.path.split("?")[0] == BASE:
            self.send_response(308)
            self.send_header("Location", BASE + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        if BASE and self.path.startswith(BASE + "/"):
            self.path = self.path[len(BASE):]
        return True

    def reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        ok = self.headers.get("Host", "").rsplit(":", 1)[0] in HOSTS and (self.command == "GET" or self.headers.get("X-HomeOS") == "1")
        if not ok:
            self.close_connection = True
            self.reply(403, {"error": "Not available at this address"})
        return ok

    def relay(self, path, kind=None):
        headers = {"x-api-key": KEY} | ({"Range": self.headers["Range"]} if self.headers.get("Range") else {})
        try:
            r = urllib.request.urlopen(urllib.request.Request(f"http://{ENGINE}/api/{path}", headers=headers), timeout=120)
        except urllib.error.HTTPError as e:
            return self.reply(e.code, {"error": "Not ready"})
        with r:
            self.send_response(r.status)
            for k in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Content-Disposition"):
                if r.headers.get(k):
                    self.send_header(k, r.headers[k])
            if not r.headers.get("Content-Length"):
                self.close_connection = True
                self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=86400" if kind != "original" else "no-store")
            self.end_headers()
            try:
                shutil.copyfileobj(r, self.wfile, 2**18)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def part(self, q):
        """Adds one piece of a big file. A piece sent again replaces the first try."""
        size, at, whole = int(self.headers.get("Content-Length") or 0), int(q["from"][0]), piece(q)
        if shutil.disk_usage("/state").free - size < SPARE:
            self.close_connection = True
            return self.reply(507, {"error": "Not enough space left"})
        os.makedirs(PARTS, exist_ok=True)
        for old in os.scandir(PARTS):   # abandoned uploads
            if old.stat().st_mtime < time.time() - 86400:
                os.remove(old.path)
        if at > (os.path.getsize(whole) if os.path.exists(whole) else 0):
            self.close_connection = True
            return self.reply(409, {"error": "Upload lost its place"})
        with open(whole, "r+b" if at else "wb") as f:
            f.truncate(at)
            f.seek(at)
            while size:
                block = self.rfile.read(min(size, 2**18))
                if not block:
                    raise OSError("upload cut short")
                f.write(block)
                size -= len(block)
        self.reply(200, {"ok": True})

    def upload(self, q):
        """Streams one file straight through, so a big video never sits in memory."""
        if "parts" not in q:
            return self.forward(q, self.rfile, int(self.headers.get("Content-Length") or 0))
        whole = piece(q)
        with open(whole, "rb") as f:
            self.forward(q, f, os.path.getsize(whole))
        os.remove(whole)

    def forward(self, q, source, size):
        name = re.sub(r'[\r\n"\\/]', "_", q.get("name", [""])[0])[:200]
        if not size or not name:
            self.close_connection = True
            return self.reply(400, {"error": "Empty file"})
        if min(shutil.disk_usage(d).free for d in ("/state", "/library", "/library/upload") if os.path.isdir(d)) - size < SPARE:
            self.close_connection = True
            return self.reply(507, {"error": "Not enough space left"})
        when = datetime.fromtimestamp(float(q.get("at", ["0"])[0]) / 1000 or time.time(), timezone.utc).isoformat()
        edge = "homeos" + secrets.token_hex(12)
        fields = {"deviceAssetId": f"{name}-{size}-{when}", "deviceId": "homeos-photos", "fileCreatedAt": when, "fileModifiedAt": when}
        head = "".join(f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
        head = (head + f'--{edge}\r\nContent-Disposition: form-data; name="assetData"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        tail = f"\r\n--{edge}--\r\n".encode()
        out = http.client.HTTPConnection(ENGINE, timeout=600)
        try:
            out.putrequest("POST", "/api/assets")
            for k, v in {"x-api-key": KEY, "Content-Type": "multipart/form-data; boundary=" + edge, "Content-Length": str(len(head) + size + len(tail))}.items():
                out.putheader(k, v)
            out.endheaders()
            out.send(head)
            while size:
                block = source.read(min(size, 2**18))
                if not block:
                    raise OSError("upload cut short")
                out.send(block)
                size -= len(block)
            out.send(tail)
            r = out.getresponse()
            body = json.loads(r.read() or b"{}")
        finally:
            out.close()
        if r.status not in (200, 201):
            why = body.get("message", "The photo engine refused it")
            return self.reply(415 if "nsupported" in str(why) else 502, {"error": why if isinstance(why, str) else "; ".join(map(str, why))})
        self.reply(200, {"id": body["id"], "duplicate": body.get("status") == "duplicate"})

    def handled(self, work):
        try:
            work()
        except urllib.error.HTTPError as e:
            print("engine:", e.url, e.code, e.read()[:300], flush=True)
            self.reply(502, {"error": "The photo engine refused that"})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (OSError, http.client.HTTPException) as e:
            print("engine:", e, flush=True)
            self.close_connection = True
            self.reply(502, {"error": "The photo engine isn't answering"})
        except (ValueError, KeyError, TypeError):
            self.close_connection = True
            self.reply(400, {"error": "Bad request"})

    def do_GET(self):
        if not self.allowed():
            return
        url = urlparse(self.path)
        m = re.fullmatch(rf"/(thumb|view|full|video|original)/({UUID})", url.path)
        if url.path == "/":
            self.reply(200, open("/index.html", "rb").read().replace(b"<!-- tabs -->", TABS), "text/html; charset=utf-8")
        elif url.path == "/icloud.js":
            self.reply(200, open("/icloud.js", "rb").read(), "text/javascript; charset=utf-8")
        elif url.path == "/api/photos":
            q = {k: v[0].strip() for k, v in parse_qs(url.query).items()}
            self.handled(lambda: self.reply(200, photos(int(q.get("page", "1")), q.get("q", ""), q.get("person", ""))))
        elif url.path == "/api/status":
            self.handled(lambda: self.reply(200, status()))
        elif url.path == "/api/people":
            self.handled(lambda: self.reply(200, people()))
        elif face := re.fullmatch(rf"/face/({UUID})", url.path):
            self.handled(lambda: self.relay(f"people/{face[1]}/thumbnail"))
        elif url.path == "/api/find":
            self.handled(lambda: self.reply(200, find(parse_qs(url.query).get("q", [""])[0])))
        elif one := re.fullmatch(rf"/api/photo/({UUID})", url.path):
            self.handled(lambda: self.reply(200, a) if (a := photo(one[1])) else self.reply(404, {"error": "That photo isn't here any more"}))
        elif m:
            self.handled(lambda: self.relay(f"assets/{m[2]}/{VIEWS[m[1]]}", m[1]))
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.allowed():
            return
        url = urlparse(self.path)
        m = re.fullmatch(rf"/api/(delete|restore)/({UUID})", url.path)
        if url.path == "/api/part":
            return self.handled(lambda: self.part(parse_qs(url.query)))
        if url.path == "/api/upload":
            return self.handled(lambda: self.upload(parse_qs(url.query)))
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 2**16))
        if url.path == "/mcp":
            def use():
                code, got = mcp.answer("photos", TOOLS, self.headers, body)
                self.reply(code, b"" if got is None else got)
            return self.handled(use)
        if url.path == "/api/have":
            return self.handled(lambda: self.reply(200, have(mcp.parsed(body))))
        if who := re.fullmatch(rf"/api/person/({UUID})", url.path):
            def name():
                engine("PUT", "/people/" + who[1], {"name": str(mcp.parsed(body)["name"]).strip()[:100]})
                self.reply(200, {"ok": True})
            return self.handled(name)
        if not m:
            return self.reply(404, {"error": "Not found"})

        def change():
            engine(*(("DELETE", "/assets", {"ids": [m[2]], "force": False}) if m[1] == "delete" else ("POST", "/trash/restore/assets", {"ids": [m[2]]})))
            self.reply(200, {"ok": True})
        self.handled(change)

    def log_message(self, *args):
        pass


KEY = connect()
threading.Thread(target=warm, daemon=True).start()
threading.Thread(target=catch_up, daemon=True).start()
print("HomeOS Photos:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3600", flush=True)
ThreadingHTTPServer(("0.0.0.0", 3600), Handler).serve_forever()
