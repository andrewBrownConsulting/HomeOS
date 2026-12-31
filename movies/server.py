"""HomeOS Movies: your own films, uploaded in pieces from the browser, made playable where that is quick, and watched there."""
import base64
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

DATA, FILES = os.environ.get("DATA", "/data"), os.environ.get("FILES", "/files")
STATUS = os.environ.get("STATUS", "/status")   # the shared server puts the date of the last backup here
BASE = os.environ.get("BASE_PATH", "")   # such as "/movies", when it shares its site with other apps
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
SPARE = int(os.environ.get("SPARE", 20 * 2**30))   # the drive also holds the photos and the backups, so films never fill it
PIECE = 64 * 2**20   # the most in one request. Cloudflare refuses over 100 MB; the page sends 16
BIN_DAYS, PART_DAYS = 7, 14   # how long a deleted film can come back, and a stopped upload can go on
FILMS, PARTS, PICTURES, MARK = FILES + "/films", FILES + "/parts", DATA + "/pictures", FILES + "/.homeos-movies"
ID = r"[0-9a-f]{16}"
KINDS = "mov,matroska,webm,avi,mpegts,mpeg,asf,flv,ogg"   # no playlists or lists of files, which could point at other files here
OLD = {"mpeg4": "MPEG-4 (DivX or Xvid)", "mpeg2video": "MPEG-2", "mpeg1video": "MPEG-1", "vc1": "VC-1", "wmv3": "Windows Media", "h264": "10-bit H.264"}

LOCK, WAKE = threading.RLock(), threading.Event()   # LOCK guards the database and BUSY
BUSY = set()   # uploads with a piece on its way in
NOW = {}   # how far the film being made ready is: {id: part done}


class Sorry(Exception):
    """A refusal the page can show as it is."""
    def __init__(self, code, why, **more):
        self.code, self.why, self.more = code, why, more


# --- What is kept ---------------------------------------------------------------------------------------------------------

os.makedirs(PICTURES, exist_ok=True)
DB = sqlite3.connect(DATA + "/movies.db", check_same_thread=False, isolation_level=None)
DB.row_factory = sqlite3.Row
DB.executescript("""
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS movie (
  id TEXT PRIMARY KEY, name TEXT, modified INTEGER, size INTEGER, got INTEGER DEFAULT 0, touched REAL, added REAL, title TEXT,
  state TEXT DEFAULT 'coming',   -- coming, waiting, working, ready, failed
  why TEXT, tries INTEGER DEFAULT 0, file TEXT, kind TEXT, video TEXT, height INTEGER, long REAL,
  place REAL DEFAULT 0, watched REAL, gone REAL);
CREATE TABLE IF NOT EXISTS kept (name TEXT PRIMARY KEY, value TEXT);
""")


def rows(sql, *given):
    with LOCK:
        return [dict(r) for r in DB.execute(sql, given)]


def movie(id):
    found = rows("SELECT * FROM movie WHERE id = ?", id)
    if not found:
        raise Sorry(404, "That movie isn't here any more")
    return found[0]


def change(id, **to):
    with LOCK:
        DB.execute(f"UPDATE movie SET {', '.join(k + ' = ?' for k in to)} WHERE id = ?", (*to.values(), id))


def drive():
    """Whether the films' drive is there, and not the empty folder left when it drops off."""
    return os.path.exists(MARK)


def need_drive():
    if not drive():
        raise Sorry(503, "The movie drive isn't connected")


def titled(name):
    """The.Long.Film.1999.1080p.BluRay.x264.mkv -> The Long Film (1999)"""
    text = re.sub(r"\.\w{2,4}$", "", name)
    if " " not in text:
        text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    if m := re.match(r"(.*\S)\s*[ (]((?:19|20)\d\d)\b(?!p)(?!.*[ (](?:19|20)\d\d\b(?!p))", text):
        text = f"{m[1].rstrip(' (-')} ({m[2]})"
    else:
        text = re.sub(r"\s(?:\d{3,4}p|4k|uhd|blu-?ray|web-?(?:dl|rip)|dvdrip|bdrip|hdtv|[xh] ?26[45]|hevc)\b.*", "", text, flags=re.I)
    return " ".join(text.split())[:200] or name[:200]


# --- Uploads --------------------------------------------------------------------------------------------------------------

def free():
    return shutil.disk_usage(FILES).free


def begin(name, size, modified):
    """Starts an upload, or finds the same file's earlier one, so it goes on where it stopped."""
    name = re.split(r"[/\\]", str(name))[-1][:300]
    if not name or type(size) is not int or type(modified) is not int:
        raise ValueError
    if size <= 0:
        raise Sorry(400, "That file is empty")
    need_drive()
    with LOCK:
        same = rows("SELECT * FROM movie WHERE name = ? AND size = ? AND modified = ? AND gone IS NULL", name, size, modified)
        if same:
            return {"id": same[0]["id"], "got": same[0]["got"], "done": same[0]["state"] != "coming"}
        coming = rows("SELECT coalesce(sum(size - got), 0) AS n FROM movie WHERE state = 'coming'")[0]["n"]
        # A film that has to be put in another container is there twice for a while.
        if free() - coming - 2 * size < SPARE:
            raise Sorry(507, "Not enough space left for this movie")
        id, now = secrets.token_hex(8), time.time()
        DB.execute("INSERT INTO movie (id, name, modified, size, touched, added, title) VALUES (?, ?, ?, ?, ?, ?, ?)", (id, name, modified, size, now, now, titled(name)))
    return {"id": id, "got": 0, "done": False}


def receive(id, at, size, read):
    """Adds one piece. What arrived before a connection broke counts too."""
    need_drive()
    with LOCK:
        m = movie(id)
        if m["state"] != "coming":
            raise Sorry(409, "This movie is already here", got=m["got"], done=True)
        if id in BUSY:   # another tab, or a broken connection we haven't noticed yet
            raise Sorry(409, "This movie is already being uploaded", got=None)
        if at != m["got"]:
            raise Sorry(409, "Upload lost its place", got=m["got"])
        if not 0 < size <= min(PIECE, m["size"] - at):
            raise ValueError
        BUSY.add(id)
    path, got = f"{PARTS}/{id}", at
    try:
        if at and (not os.path.exists(path) or os.path.getsize(path) < at):   # the drive lost some of it
            change(id, got=0)
            raise Sorry(409, "Upload lost its place", got=0)
        broke = None
        with open(path, "r+b" if at else "wb") as f:   # closed before it counts: a network drive may only say then that it couldn't write
            f.seek(at)
            f.truncate()
            while got < at + size:
                try:
                    block = read(min(at + size - got, 2**20))
                except OSError as e:
                    broke = e
                    break
                if not block:
                    broke = ConnectionResetError()
                    break
                f.write(block)
                got += len(block)
            f.flush()
            os.fsync(f.fileno())
        with LOCK:
            full = got == m["size"]
            change(id, got=got, touched=time.time(), **({"state": "waiting", "added": time.time()} if full else {}))
        if full:
            WAKE.set()
        if broke:
            raise broke
    finally:
        with LOCK:
            BUSY.discard(id)
    return {"got": got, "done": full}


# --- Making a film playable -----------------------------------------------------------------------------------------------

class Unplayable(Exception):
    pass


READS = ["-protocol_whitelist", "file", "-format_whitelist", KINDS]


def look(path):
    r = subprocess.run(["ffprobe", "-v", "error", *READS, "-print_format", "json", "-show_format", "-show_streams", "file:" + path], capture_output=True, timeout=600)
    found = json.loads(r.stdout or b"{}")
    if r.returncode or not found.get("streams"):
        raise Unplayable("This isn't a video that can be read. It may be damaged")
    return found


def plan(found):
    """What a browser needs of this film: (its type if it can stay as it is or None, the picture, the sound)."""
    pictures = [s for s in found["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    if not pictures:
        raise Unplayable("There is no picture in this file")
    v = pictures[0]
    sounds = [s for s in found["streams"] if s["codec_type"] == "audio"]
    a = next((s for s in sounds if s.get("disposition", {}).get("default")), sounds[0] if sounds else None)
    codec, sound, kind = v["codec_name"], a and a["codec_name"], found["format"]["format_name"].split(",")
    if codec not in ("h264", "hevc", "vp8", "vp9", "av1") or codec == "h264" and v.get("pix_fmt") not in ("yuv420p", "yuvj420p"):
        raise Unplayable(f"Browsers can't show this kind of picture, {OLD.get(codec, codec)}. Convert it to an H.264 MP4 on your computer, such as with HandBrake, and upload that")
    if "webm" in kind and codec in ("vp8", "vp9", "av1") and sound in (None, "opus", "vorbis"):
        return "video/webm", v, a
    if "mp4" in kind and sound in (None, "aac", "mp3") and (codec != "hevc" or v.get("codec_tag_string") == "hvc1"):
        return "video/mp4", v, a
    if codec == "vp8":
        raise Unplayable("Browsers can't play this mix of picture and sound. Convert it to an H.264 MP4 on your computer, and upload that")
    return None, v, a


def repack(m, path, v, a, long):
    """Puts the film in an MP4. The picture is copied as it is, which is quick, and only sound that browsers can't play is converted."""
    to = f"{PARTS}/{m['id']}.mp4"
    sound = [] if not a else ["-map", f"0:{a['index']}", *(["-c:a", "copy"] if a["codec_name"] in ("aac", "mp3") else ["-c:a", "aac", "-ac", "2", "-b:a", "192k"])]
    p = subprocess.Popen(["nice", "ffmpeg", "-nostdin", "-y", "-v", "error", "-fflags", "+genpts", *READS, "-i", "file:" + path, "-map", f"0:{v['index']}", "-c:v", "copy",
                          *(["-tag:v", "hvc1"] if v["codec_name"] == "hevc" else []), *sound, "-sn", "-dn", "-map_chapters", "-1", "-progress", "pipe:1", "-f", "mp4", "file:" + to],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    said = []
    hears = threading.Thread(target=lambda: said.extend(line for line in p.stderr if len(said) < 50), daemon=True)
    hears.start()
    limit = threading.Timer(6 * 3600, p.kill)
    limit.daemon = True
    limit.start()
    try:
        for line in p.stdout:
            if (t := re.match(r"out_time_us=(\d+)", line)) and long:
                NOW[m["id"]] = min(int(t[1]) / 1e6 / long, 1)
    finally:
        code = p.wait()
        limit.cancel()
    hears.join(5)
    if code:
        print("ffmpeg:", m["id"], code, "".join(said)[-500:], flush=True)
        need_drive()
        raise Unplayable("This movie couldn't be made playable. It may be damaged")
    made = float(look(to)["format"].get("duration") or 0)
    if long and made < long * .98 - 2:   # never throw the original away for less than all of it
        raise Unplayable("Only part of this movie could be read. It may be damaged")
    return to


def take_picture(id, path, long):
    to = f"{PICTURES}/{id}.jpg"
    for at in (long * .1, 0):
        r = subprocess.run(["nice", "ffmpeg", "-nostdin", "-y", "-v", "error", "-threads", "1", "-ss", f"{at:.1f}", *READS, "-i", "file:" + path, "-frames:v", "1", "-vf", "scale=640:-2",
                            "-q:v", "4", "-f", "mjpeg", to + ".part"], capture_output=True, timeout=600)
        if not r.returncode and os.path.exists(to + ".part") and os.path.getsize(to + ".part"):
            return os.replace(to + ".part", to)


def make_ready(m):
    id, path = m["id"], f"{PARTS}/{m['id']}"
    end = {"video/mp4": "mp4", "video/webm": "webm"}
    found = None
    for was in (f"{FILMS}/{id}.mp4", f"{FILMS}/{id}.webm"):   # we stopped just after moving it
        if not found and os.path.exists(was):
            path, found = was, look(was)
    found = found or look(path)
    long = float(found["format"].get("duration") or 0)
    kind, v, a = plan(found)
    if not kind:
        path, kind = repack(m, path, v, a, long), "video/mp4"
    file = f"{id}.{end[kind]}"
    os.replace(path, f"{FILMS}/{file}") if path != f"{FILMS}/{file}" else None
    if os.path.exists(f"{PARTS}/{id}"):
        os.remove(f"{PARTS}/{id}")
    try:
        take_picture(id, f"{FILMS}/{file}", long)
    except (OSError, subprocess.SubprocessError) as e:   # the film matters more
        print("picture:", id, e, flush=True)
    change(id, state="ready", why=None, file=file, kind=kind, video=v["codec_name"], height=v.get("height"), long=long, size=m["size"])


def wipe(id):
    """Removes a film for good."""
    need_drive()
    for path in (f"{PARTS}/{id}", f"{PARTS}/{id}.mp4", f"{FILMS}/{id}.mp4", f"{FILMS}/{id}.webm", f"{PICTURES}/{id}.jpg"):
        if os.path.exists(path):
            os.remove(path)
    with LOCK:
        DB.execute("DELETE FROM movie WHERE id = ?", (id,))


def tidy():
    now = time.time()
    for m in rows("SELECT id FROM movie WHERE gone < ? OR state = 'coming' AND touched < ?", now - BIN_DAYS * 86400, now - PART_DAYS * 86400):
        if m["id"] not in BUSY and m["id"] not in NOW:
            wipe(m["id"])


def work():
    """One film after the other. One that stopped us three times, such as by using all the memory, isn't tried again by itself."""
    with LOCK:
        DB.execute("UPDATE movie SET state = 'waiting' WHERE state = 'working'")
    while True:
        WAKE.clear()
        try:
            if drive():
                tidy()
                while found := rows("SELECT * FROM movie WHERE state = 'waiting' AND gone IS NULL ORDER BY added LIMIT 1"):
                    m = found[0]
                    if m["tries"] >= 3:
                        change(m["id"], state="failed", why="Getting it ready was cut short three times")
                        continue
                    NOW[m["id"]] = 0
                    change(m["id"], state="working", tries=m["tries"] + 1)
                    try:
                        make_ready(m)
                    except Unplayable as e:
                        change(m["id"], state="failed", why=str(e), tries=0)
                    except (Sorry, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:   # most likely the drive: a while later may be better
                        print("getting ready:", m["id"], repr(e), flush=True)
                        change(m["id"], state="waiting")
                        break
                    finally:
                        NOW.pop(m["id"], None)
                        left = f"{PARTS}/{m['id']}.mp4"
                        if drive() and os.path.exists(left):
                            os.remove(left)
        except (Sorry, OSError, sqlite3.Error) as e:
            print("work:", repr(e), flush=True)
        WAKE.wait(60)


# --- What the page shows --------------------------------------------------------------------------------------------------

def gb(n):
    return f"{n / 1e9:.1f} GB" if n < 1e10 else f"{n / 1e9:,.0f} GB"


def state(all_of_them):
    """What is working, waiting or failing, in words."""
    now, parts = time.time(), []
    say = lambda name, state, text: parts.append({"name": name, "state": state, "text": text})
    share = lambda m: f"{m['title']}, {math.floor(100 * m['got'] / m['size'])}%"
    connected = drive()
    coming = [m for m in all_of_them if m["state"] == "coming"]
    going = [m for m in coming if m["id"] in BUSY or now - m["touched"] < 90]
    stopped = [m for m in coming if m not in going]
    if stopped:
        say("Uploads", "bad", f"{share(stopped[0])}{f' and {len(stopped) - 1} more' if stopped[1:] else ''}, stopped. Choose the same file again to carry on")
    else:
        say("Uploads", "busy" if going else "ok", f"{share(going[0])}{f' and {len(going) - 1} more' if going[1:] else ''}" if going else "Nothing on its way")
    waits = [m for m in all_of_them if m["state"] in ("waiting", "working")]
    failed = [m for m in all_of_them if m["state"] == "failed"]
    if failed:
        say("Getting ready", "bad", f"{failed[0]['title']}{f' and {len(failed) - 1} more' if failed[1:] else ''} can't be played")
    elif waits:
        m = max(waits, key=lambda m: m["state"] == "working")
        again = m["state"] == "waiting" and m["tries"]
        say("Getting ready", "bad" if again else "busy", f"{m['title']}, " + ("was cut short and will be tried again" if again else f"{math.floor(100 * NOW.get(m['id'], 0))}%") + (f", and {len(waits) - 1} waiting" if waits[1:] else ""))
    else:
        say("Getting ready", "ok", "Every movie here can be played")
    if connected:
        left = max(free() - SPARE, 0)
        say("Storage", "bad" if left < 2e10 else "ok", f"{gb(left)} free for movies" + (". Nearly full" if left < 2e10 else ""))
    else:
        say("Storage", "bad", "The movie drive isn't connected. It usually comes back by itself")
    if PUBLIC:
        try:
            old = now - os.stat(STATUS + "/last-backup").st_mtime
            when = "in the last day" if old < 90000 else f"{math.floor(old / 86400)} days ago"
        except OSError:
            old, when = 0, None
        say("Backup", "bad" if old > 172800 else "ok", (f"Titles and places were backed up {when}. " if when else "Titles and places will be backed up tonight. ") + "The movies themselves aren't, so keep your own copies")
    return parts


def overview():
    found = rows("SELECT * FROM movie ORDER BY added DESC")
    here = [m for m in found if not m["gone"]]
    show = lambda m: {k: m[k] for k in ("id", "name", "title", "state", "why", "size", "got", "long", "height", "video", "place", "watched", "added", "gone")} | {
        "picture": os.path.exists(f"{PICTURES}/{m['id']}.jpg"), "done": NOW.get(m["id"], 0), "going": m["id"] in BUSY or time.time() - m["touched"] < 90}
    return {"movies": [show(m) for m in here], "gone": [show(m) for m in found if m["gone"]], "parts": state(here), "days": BIN_DAYS}


def folded(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def find(q):
    words = folded(q[:200]).split()
    hits = [m for m in rows("SELECT * FROM movie WHERE state = 'ready' AND gone IS NULL ORDER BY added DESC") if words and all(w in folded(m["title"]) for w in words)]
    return [{"title": m["title"], "from": "", "kind": "Movie", "at": m["added"], "picture": f"picture/{m['id']}" if os.path.exists(f"{PICTURES}/{m['id']}.jpg") else None,
             "open": f"#play/{m['id']}"} for m in sorted(hits, key=lambda m: not folded(m["title"]).startswith(words[0]))[:8]]


# --- The web side ---------------------------------------------------------------------------------------------------------

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), encoding="utf-8") as page:
    PAGE = page.read()
OURS = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in re.findall(r"<script>(.*?)</script>", PAGE, re.S))
if BASE:
    PAGE, OURS = PAGE.replace("<!-- tabs -->", '<script src="/tabs.js"></script>'), f"{OURS} {PUBLIC or 'localhost:*'}/tabs.js"
CLOSED = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
RULES = CLOSED + f"script-src {OURS}; style-src 'unsafe-inline'; img-src 'self'; media-src 'self'; connect-src 'self'"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 600   # a player that stays paused asks again when it goes on

    def parse_request(self):
        """On a site shared with other apps, our own path comes first in every address."""
        if not super().parse_request():
            return False
        if BASE and self.path.split("?")[0] == BASE:
            self.head(308, "text/plain", 0, Location=BASE + "/")
            return False
        if BASE and self.path.startswith(BASE + "/"):
            self.path = self.path[len(BASE):]
        return True

    def head(self, code, kind, size, keep="no-store", rules=CLOSED + "sandbox", **more):
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": str(size), "Cache-Control": keep, "Content-Security-Policy": rules,
                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **more}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()

    def reply(self, code, body, kind="application/json", **more):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.head(code, kind, len(data), **more)
        self.wfile.write(data)

    def file(self, m, save):
        """Sends a film from any point, so seeking works."""
        need_drive()
        path = f"{FILMS}/{m['file']}" if m["state"] == "ready" else f"{PARTS}/{m['id']}"
        if m["state"] not in ("ready", "failed") or not os.path.isfile(path):
            raise Sorry(404, "That movie's file is missing")
        kind = m["kind"] or "application/octet-stream"
        name = (m["title"] + os.path.splitext(m["file"])[1]) if m["state"] == "ready" else m["name"]
        more = {"Accept_Ranges": "bytes"} | ({"Content_Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")} if save else {})
        with open(path, "rb") as f:
            whole = os.fstat(f.fileno()).st_size
            start, end, r = 0, whole - 1, re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if r and (r[1] or r[2]):
                start = int(r[1]) if r[1] else max(whole - int(r[2]), 0)
                end = min(int(r[2]), whole - 1) if r[1] and r[2] else whole - 1
                if start > end:
                    return self.head(416, kind, 0, Content_Range=f"bytes */{whole}")
                self.head(206, kind, end - start + 1, Content_Range=f"bytes {start}-{end}/{whole}", **more)
            else:
                self.head(200, kind, whole, **more)
            f.seek(start)
            left = end - start + 1
            while left:
                try:
                    block = f.read(min(left, 2**18))
                except OSError:   # the drive dropped off part-way: too late to say so, so just hang up
                    block = b""
                if not block:
                    raise ConnectionResetError
                self.wfile.write(block)
                left -= len(block)

    def picture(self, id):
        try:
            with open(f"{PICTURES}/{id}.jpg", "rb") as f:
                self.reply(200, f.read(), "image/jpeg", keep="private, max-age=86400")
        except FileNotFoundError:
            raise Sorry(404, "No picture")

    def small(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= 2**16:
            raise Sorry(413, "Too big")
        b = json.loads(self.rfile.read(size) or b"{}")
        if not isinstance(b, dict):
            raise ValueError
        return b

    def act(self, path, q):
        if path == "/api/begin":
            b = self.small()
            return begin(b["name"], b["size"], b["modified"])
        m = re.fullmatch(rf"/api/(piece|place|title|delete|restore|wipe|retry)/({ID})", path)
        if not m:
            raise Sorry(404, "Not found")
        what, id = m.groups()
        if what == "piece":
            return receive(id, int(q["from"][0]), int(self.headers.get("Content-Length") or 0), self.rfile.read)
        b, m = self.small(), movie(id)
        if what == "place":
            at = float(b["at"])
            if not (math.isfinite(at) and 0 <= at <= (m["long"] or 0) + 5):
                raise ValueError
            near = at > (m["long"] or 0) * .97 - 5   # the closing titles count as the end
            change(id, place=0 if near else at, watched=time.time() if near else m["watched"])
        elif what == "title":
            title = " ".join(str(b["title"]).split())[:200]
            if not title:
                raise Sorry(400, "A movie needs a title")
            change(id, title=title)
        elif what == "delete":
            if m["state"] == "coming":   # nothing whole to bring back
                if id in BUSY:
                    raise Sorry(409, "A piece is still arriving. Try again in a moment")
                wipe(id)
            else:
                change(id, gone=time.time())
        elif what == "restore":
            change(id, gone=None)
            WAKE.set()
        elif what == "wipe":
            if not m["gone"] or id in NOW:
                raise Sorry(409, "That can't be deleted right now")
            wipe(id)
        elif what == "retry":
            with LOCK:
                if movie(id)["state"] == "failed":
                    change(id, state="waiting", why=None, tries=0)
            WAKE.set()
        return {"ok": True}

    def handled(self, work):
        """Runs one request. Anything refused closes the connection, as part of the request may still be unread."""
        more = {}
        try:
            return work()
        except Sorry as e:
            code, why, more = e.code, e.why, e.more
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
            return
        except OSError as e:
            print("files:", e, flush=True)
            code, why = 503, "The movie drive didn't answer. Try again in a moment"
        except (ValueError, KeyError, TypeError, IndexError):
            code, why = 400, "Bad request"
        self.close_connection = True
        try:
            self.reply(code, {"error": why, **more}, Connection="close")
        except OSError:
            pass

    def allowed(self):
        ok = self.headers.get("Host", "").rsplit(":", 1)[0] in HOSTS and (self.command == "GET" or self.headers.get("X-HomeOS") == "1")
        if not ok:
            self.close_connection = True
            self.reply(403, {"error": "Not available at this address"})
        return ok

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/health":   # says only yes, so the health check may use any host name
            return self.reply(200, {"ok": True})
        if not self.allowed():
            return
        m, q = re.fullmatch(rf"/(film|picture)/({ID})", url.path), parse_qs(url.query)
        if url.path == "/":
            self.reply(200, PAGE.encode(), "text/html; charset=utf-8", rules=RULES)
        elif url.path == "/api/movies":
            self.handled(lambda: self.reply(200, overview()))
        elif url.path == "/api/find":
            self.handled(lambda: self.reply(200, find(q.get("q", [""])[0])))
        elif m:
            self.handled(lambda: self.file(movie(m[2]), "save" in q) if m[1] == "film" else self.picture(m[2]))
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if self.allowed():
            url = urlparse(self.path)
            self.handled(lambda: self.reply(200, self.act(url.path, parse_qs(url.query))))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if not rows("SELECT 1 FROM kept WHERE name = 'marked'"):   # the first start. A missing drive's folder is locked, so this fails there
        open(MARK, "a").close()
        with LOCK:
            DB.execute("INSERT INTO kept VALUES ('marked', '1')")
    if drive():
        for folder in (FILMS, PARTS):
            os.makedirs(folder, exist_ok=True)
    threading.Thread(target=work, daemon=True).start()
    print("HomeOS Movies:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
    ThreadingHTTPServer(("", int(os.environ.get("LISTEN", 3700))), Handler).serve_forever()
