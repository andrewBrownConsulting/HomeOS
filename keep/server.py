"""HomeOS Keep: notes and files from the phone, with every old version kept. Nothing is ever overwritten."""
import errno
import hashlib
import heapq
import io
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

import mcp

DATA = os.environ.get("DATA", "/data")
BASE = os.environ.get("BASE_PATH", "")   # such as "/notes", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
LOG = f"{DATA}/log.jsonl"
FILES = os.environ.get("FILES", "/files")   # contents over SMALL. On the server this is a network drive, which can drop off
MARK = f"{FILES}/.homeos"   # tells the real folder from the empty one left when the drive isn't there
SMALL, PIECE, BODY, BIGGEST = 2**20, 20 * 2**20, 50 * 2**20, 10 * 2**30   # Cloudflare refuses over 100 MB, so big files come in pieces
SPARE = int(os.environ.get("SPARE", 2**30))
KEEP_PIECES = 7 * 86400
SEARCHED = 32 * 2**20   # the most memory for the notes' texts, as the app may use 200 MB
READ = 8000   # characters of a note that the assistant gets at once
SQLITE, HIDDEN = b"SQLite format 3\0", b"sQLite format 3\0"


class Clash(Exception):
    """The file changed since the sender last saw it."""


class Refused(Exception):
    """A status code, and why."""


class Cut(Exception):
    """The sender went away half-way."""


class Store:
    """An add-only list of changes plus one file per content, so a backup taken at any moment is good."""
    def __init__(self):
        os.makedirs(f"{DATA}/pieces", exist_ok=True)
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
        line = json.dumps(entry, ensure_ascii=False).encode() + b"\n"
        with open(LOG, "ab", buffering=0) as f:   # no buffer, as closing the file would write what is left in it
            end = f.tell()
            try:
                if f.write(line) < len(line):
                    raise OSError(errno.ENOSPC, "log.jsonl: no space for the whole line")
                os.fsync(f.fileno())
            except OSError:   # half a line would spoil the next one
                f.truncate(end)
                raise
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


TEXTS, SEARCHING = {}, threading.Lock()   # sum: a present note's text, folded. Kept, so that the next letter typed reads nothing


def fold(text):
    """For comparing: no capitals, no accents."""
    if text.isascii():
        return text.lower()
    return re.sub("[\u0300-\u036f]+", "", unicodedata.normalize("NFKD", text)).casefold()


def written(sum_, size):
    file = stored(sum_, size)
    if not file:
        return ""
    with open(file, "rb") as f:
        return swapped(f.read()).decode("utf-8-sig", "replace")


def heading(text):
    """A note's title, as the page has it, and the text after it."""
    line = re.search(r"\S[^\n]*", text)   # the first that isn't blank
    if not line:
        return "New note", ""
    title = line[0].lstrip("# \t\r\f\v\xa0")
    end = line.end() - len(title[200:])
    return title[:200].strip() or "New note", text[end:]


def around(text, words):
    """A short piece of the text, at the first of the words that is in it."""
    folded, i = fold(text), 0
    at = max(next((folded.find(w) for w in words if w in folded), 0), 0)
    for step in (4096, 64, 1):   # folding can change the length, so find the same place in the real text
        while i < len(text) and (n := len(fold(text[i:i + step]))) <= at:
            i, at = i + step, at - n
    start = max(i - 40, 0)
    start = start and text.find(" ", start, i) + 1 or start
    piece = " ".join(text[start:start + 160].split())
    return ("…" if text[:start].strip() and piece else "") + piece + ("…" if text[start + 160:].strip() else "")


def is_note(path):
    return path.startswith("Notes/") and path.endswith(".md")


def find(q):
    global TEXTS
    words = fold(q.strip()[:100]).split()
    if not words:
        return []
    asked, found = " ".join(words), []

    def hit(text, title, *thing):
        if all(w in text for w in words):
            title = fold(title(text))
            rank = 0 if title.startswith(asked) else 1 if asked in title else 2 if all(w in title for w in words) else 3
            found.append((rank, -thing[1]["at"], *thing))
    with STORE.lock:
        live = [(p, h[-1]) for p, h in STORE.history.items() if h[-1]["sum"]]
    notes = [n for n in live if is_note(n[0]) and n[1]["size"] <= SMALL]
    with SEARCHING:
        texts, used = {}, 0
        for path, e in sorted(notes, key=lambda n: -n[1]["at"]):
            if (text := texts.get(e["sum"])) is None:
                text = TEXTS.get(e["sum"])
                text = fold(written(e["sum"], e["size"])) if text is None else text
                used += sys.getsizeof(text)
                if used > SEARCHED:   # the oldest are left out
                    break
                texts[e["sum"]] = text
            hit(text, lambda text: heading(text)[0], path, e)
        TEXTS = texts
    for path, e in live:
        if path.startswith("Files/"):
            hit(fold(path[6:]), lambda text: text.rsplit("/", 1)[-1], path, e)
    return [thing(path, e, words) for _, _, path, e in heapq.nsmallest(8, found, key=lambda f: f[:3])]


def thing(path, e, words=()):
    if path.startswith("Files/"):
        title, about, kind = path.rsplit("/", 1)[1], " / ".join(path.split("/")[1:-1]), "File"
    else:
        title, rest = heading(written(e["sum"], e["size"]))
        about, kind = around(rest, [w for w in words if w not in fold(title)]), "Note"
    return {"title": title, "from": about, "kind": kind, "at": e["at"], "picture": None, "open": "#" + quote(path)}


def drive():
    try:
        os.stat(MARK)
    except OSError:
        raise Refused(503, "The folder for big files isn't connected") from None


def home(size):
    """Where contents of this size go, and their pieces until they are whole."""
    if size <= SMALL:
        return DATA
    drive()
    os.makedirs(f"{FILES}/pieces", exist_ok=True)
    return FILES


def swapped(data):
    """The shared server's backup takes any SQLite file in the volume for a live database: it saves a rewritten copy, or fails
    if it is damaged. So contents up to SMALL are written there with the two starts swapped, and swapped back when read."""
    return {SQLITE: HIDDEN, HIDDEN: SQLITE}.get(data[:16], data[:16]) + data[16:]


def length(file):
    """Its size, or None if it isn't there. A missing drive is never taken for a missing file."""
    try:
        return os.stat(file).st_size
    except FileNotFoundError:
        if file.startswith(FILES + "/"):
            drive()
        return None


def blob(home, sum_):
    return f"{home}/blobs/{sum_[:2]}/{sum_}"


def stored(sum_, size=None):
    """The file with this content, or None. The volume may have big ones too, from before there was a folder for them."""
    for where in (DATA, FILES):
        if where == FILES:
            if size is not None and size <= SMALL:
                break
            drive()
        file = blob(where, sum_)
        found = length(file)
        if found is not None and size in (None, found):
            return file
    return None


def room(home, need):
    if need and min(shutil.disk_usage(home).free - need, shutil.disk_usage(DATA).free) < SPARE:
        raise Refused(507, "Not enough space left")


def settle(whole, home, sum_, size):
    """Moves a complete file to its place. Only a rename, as a network drive can't be trusted with links."""
    file = blob(home, sum_)
    if length(file) == size:
        return os.remove(whole)
    os.makedirs(os.path.dirname(file), exist_ok=True)
    os.replace(whole, file)


LOCKS, GUARD = weakref.WeakValueDictionary(), threading.Lock()   # one lock for each content being worked on
HASHES = {}   # piece file: (hash so far, how many bytes it covers). Lost in a restart, then the file is read back instead


def lock(sum_):
    with GUARD:
        return LOCKS.setdefault(sum_, threading.Lock())


def add_piece(sum_, size, offset, piece):
    """Adds a received piece, and checks the whole once the last byte is there. Returns the status code and the reply."""
    with lock(sum_):
        if stored(sum_, size):
            return 200, {"offset": size, "done": True}
        where = home(size)
        file = f"{where}/pieces/{sum_}-{size}"
        have = length(file) or 0
        if offset != have:
            return 409, {"error": "Carry on from the offset", "offset": have}
        digest, covers = HASHES.pop(file, (hashlib.sha256(), 0))   # put back only once the piece is safely written
        with open(os.open(file, os.O_RDWR | os.O_CREAT, 0o600), "r+b") as f:
            if size <= SMALL:
                data = swapped(f.read()) + piece.read()
                f.seek(0)
                f.write(swapped(data))
                digest, covers, have = hashlib.sha256(data), len(data), len(data)
            else:
                f.seek(offset)
                while block := piece.read(2**18):
                    f.write(block)
                    have += len(block)
                    if covers == offset:
                        digest.update(block)
                if covers == offset:
                    covers = have
            f.flush()
            os.fsync(f.fileno())
            if have < size:
                HASHES[file] = digest, covers
                return 200, {"offset": have, "done": False}
            if covers < size:
                f.seek(0)
                digest = hashlib.file_digest(f, "sha256")
        if digest.hexdigest() != sum_:
            os.remove(file)
            return 422, {"error": "That arrived damaged. Send it again"}
        settle(file, where, sum_, size)
        return 200, {"offset": size, "done": True}


def whole(size, blocks):
    """Stores a content that comes in one go. Returns its sum and size."""
    digest = hashlib.sha256()
    if size > BODY:
        raise Refused(413, "Too big")
    where = home(size)
    room(where, size)
    file = f"{where}/pieces/{secrets.token_hex(16)}"
    try:
        with open(file, "xb") as f:
            for block in blocks:
                digest.update(block)
                f.write(swapped(block) if size <= SMALL and not f.tell() else block)
            f.flush()
            os.fsync(f.fileno())
        sum_ = digest.hexdigest()
        with lock(sum_):
            if not stored(sum_, size):
                settle(file, where, sum_, size)
    finally:
        if os.path.exists(file):
            os.remove(file)
    return sum_, size


def clear_pieces():
    """Forgets uploads that nobody has carried on with for a week."""
    while True:
        for where in (DATA, FILES):
            try:
                if where == FILES:
                    drive()
                for name in os.listdir(f"{where}/pieces"):
                    file = f"{where}/pieces/{name}"
                    with lock(name.split("-")[0]):
                        if os.stat(file).st_mtime < time.time() - KEEP_PIECES:
                            os.remove(file)
                            HASHES.pop(file, None)
            except (OSError, Refused):
                pass   # no drive now, or that one was just finished: next time
        time.sleep(3600)


def first_start():
    """Marks the folder for big files as the real one, once ever. The shared server does this itself."""
    marked = f"{DATA}/files-marked"
    if not PUBLIC and not os.path.exists(marked):
        try:
            open(MARK, "a").close()
            open(marked, "w").close()
        except OSError as e:
            print("no folder for big files:", e, flush=True)


def checked(sum_):
    if not re.fullmatch(r"[0-9a-f]{64}", sum_):
        raise ValueError("bad sum")
    return sum_


def content(q):
    sum_, size = checked(q["sum"]), int(q["size"])
    if size < 0:
        raise ValueError("bad size")
    if size > BIGGEST:
        raise Refused(413, "Too big")
    return sum_, size


def clean(path):
    if not path or len(path.encode()) > 500 or re.search(r"[\x00-\x1f\\]", path) or any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError("bad path")
    return path


def with_ids(things):
    """For the assistant: notes get the id that the other tools take."""
    return [{**l, **({"id": unquote(t["open"][1:])} if t["kind"] == "Note" else {})} for t, l in zip(things, mcp.linked(BASE, things))]


def recent():
    with STORE.lock:
        live = [(p, h[-1]) for p, h in STORE.history.items() if h[-1]["sum"]]
    last = lambda some: with_ids([thing(*n) for n in heapq.nlargest(8, some, key=lambda n: n[1]["at"])])
    return {"notes": last(n for n in live if is_note(n[0]) and n[1]["size"] <= SMALL), "files": last(n for n in live if n[0].startswith("Files/"))}


def one_note(id):
    """Its versions, newest first, and its content."""
    past = STORE.versions(id) if is_note(id) else []
    if not past or not past[0]["sum"]:
        raise mcp.Wrong("There is no such note. Take the id from find or recent.")
    if past[0]["size"] > SMALL:
        raise mcp.Wrong("That note is over 1 MB, too long for this.")
    file = stored(past[0]["sum"], past[0]["size"])
    if not file:
        raise mcp.Wrong("The text of that note is missing here.")
    with open(file, "rb") as f:
        return past, swapped(f.read())


def read_note(id, start=0):
    past, data = one_note(id)
    text = data.decode("utf-8-sig", "replace")
    left = len(text) - start - READ
    return {"title": heading(text)[0], "when": time.strftime("%Y-%m-%d", time.localtime(past[0]["at"])), "text": text[start:start + READ],
            **({"more": f"{left} more characters were left out. Go on with start {start + READ}."} if left > 0 else {}), "open": f"{BASE}/#{quote(id)}"}


def save_note(path, base, data):
    sum_, size = whole(len(data), [data])
    try:
        STORE.change(path, base, sum_, size, round(time.time(), 3), "web")   # as the page does
    except Clash:
        raise mcp.Wrong("The note was changed just now, so nothing was saved. Read it again first.") from None
    return {"saved": heading(data.decode("utf-8-sig", "replace"))[0], "id": path, "open": f"{BASE}/#{quote(path)}"}


def close(text):
    """Without big gaps, which could push the rest of a question out of sight."""
    return re.sub(r"\n(?:[^\S\n]*\n){2,}", "\n\n", text).strip("\n")


def add_note(title, text):
    title, text = " ".join(title.split()).lstrip("# "), close(text)
    if not title or not text.strip():
        raise mcp.Wrong("A note needs a title and a text.")
    twin = any(t["kind"] == "Note" and t["title"] == title for t in find(title))

    def do():
        path = name = time.strftime("Notes/%Y%m%d-%H%M%S")   # named by the time, as on the page
        n = 1
        while path + ".md" in STORE.history:   # nor the name of a deleted one
            n += 1
            path = f"{name} {n}"
        return save_note(path + ".md", None, f"{title}\n\n{text}".encode())
    return mcp.Change(f"Make a new note called “{title}”?{' There is already a note with that name, and it stays as it is.' if twin else ''} This is its text:\n\n{text}", do)


def add_to_note(id, text):
    """The number of the version is in the question, so a yes counts only for the note as it was then: after a change it is asked again."""
    past, data = one_note(id)
    text = close(text)
    if not text.strip():
        raise mcp.Wrong("There is no text to add.")
    new = data + (b"\n" if data and not data.endswith(b"\n") else b"") + text.encode()
    if len(new) > SMALL:
        raise mcp.Wrong("The note would be over 1 MB, too long for this.")
    folder, version = " / ".join(id.split("/")[1:-1]), sum(v["sum"] is not None for v in past)
    return mcp.Change(f"Add text at the end of the note “{heading(data.decode('utf-8-sig', 'replace'))[0]}”{f' in the folder “{folder}”' if folder else ''}, last changed on {time.strftime('%-d %B %Y', time.localtime(past[0]['at']))}? "
                      f"The note as it is now (version {version}) is kept under Old versions. This is added:\n\n{text}", lambda: save_note(id, past[0]["sum"], new))


ID, TEXT = mcp.text("The note's id, from find or recent", maxLength=500), mcp.text("Plain text", maxLength=20000)
TOOLS = [mcp.tool("find", "Look in notes and files", "Finds the person's notes (by title and text) and files (by name and folder only). All the words must match. Gives the 8 best at most.", lambda words: with_ids(find(words)), {"words": mcp.text("A few words", maxLength=100)}),
         mcp.tool("read_note", "Read a note", f"The text of one note, up to {READ} characters at a time.", read_note, {"id": ID}, {"start": mcp.number("Go on from this character", minimum=0)}),
         mcp.tool("recent", "Latest notes and files", "The 8 notes and the 8 files changed last, newest first.", recent),
         mcp.tool("add_note", "Make a note", "Makes a new note. The title becomes its first line, so leave it out of the text.", add_note, {"title": mcp.text("One line", maxLength=200), "text": TEXT}, changes=True),
         mcp.tool("add_to_note", "Add to a note", "Puts text on a new line at the end of a note.", add_to_note, {"id": ID, "text": TEXT}, changes=True)]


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
    timeout = 120   # a phone that lost its connection doesn't say so
    left = 0        # how much of the request's body hasn't been read yet

    def take(self):
        try:
            block = self.rfile.read(min(self.left, 2**18))
        except OSError:
            block = b""
        if not block:
            raise Cut
        self.left -= len(block)
        return block

    def reply(self, code, body, kind="application/json", **headers):
        while 0 < self.left <= 100 * 2**20:   # someone still sending wouldn't see the answer
            self.take()
        self.close_connection |= self.left > 0
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(data), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def answer(self, code, body):
        """A refusal. Hangs up after it, unless the sender is gone already."""
        self.close_connection = True
        try:
            self.reply(code, body)
        except (Cut, OSError):
            pass

    def handled(self, work):
        if self.headers.get("Host", "").rsplit(":", 1)[0] not in HOSTS or self.command != "GET" and self.headers.get("X-HomeOS") != "1":
            self.close_connection = True
            return self.reply(403, {"error": "Not available at this address"})
        try:
            url = urlparse(self.path)
            work(url.path, {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()})
        except Clash as e:
            self.answer(409, {"error": "Changed somewhere else", "sum": e.args[0]})
        except Refused as e:
            self.answer(e.args[0], {"error": e.args[1]})
        except (Cut, BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (ValueError, KeyError, TypeError):
            self.answer(400, {"error": "Bad request"})
        except OSError as e:
            print("failed:", e, flush=True)
            full = e.errno in (errno.ENOSPC, errno.EDQUOT)
            self.answer(507 if full else 503, {"error": "Not enough space left" if full else "The storage isn't working right now"})

    def do_GET(self):
        self.handled(self.get)

    def do_POST(self):
        self.handled(self.post)

    def get(self, path, q):
        if path == "/":
            with open(PAGE, "rb") as f:
                return self.reply(200, f.read().replace(b"<!-- tabs -->", TABS), "text/html; charset=utf-8", **{"Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline' {self.headers['Host'] + '/tabs.js' if BASE else ''}; connect-src 'self'; img-src 'self'; frame-ancestors 'none'"})
        if path == "/api/files":
            return self.reply(200, STORE.files(q.get("under", "")))
        if path == "/api/find":
            return self.reply(200, find(q.get("q", "")))
        if path == "/api/versions":
            return self.reply(200, {"versions": STORE.versions(clean(q["path"]))})
        if path == "/api/have":
            sum_, size = content(q)
            if stored(sum_, size):
                return self.reply(200, {"offset": size, "done": True})
            return self.reply(200, {"offset": length(f"{home(size)}/pieces/{sum_}-{size}") or 0, "done": False})
        if path.startswith("/blob/"):
            sum_ = checked(path[6:])
            file = stored(sum_)
            if not file:
                return self.reply(404, {"error": "Not found"})
            with open(file, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                return self.send(io.BytesIO(swapped(f.read())) if size <= SMALL else f, size, sum_, quote(os.path.basename(q.get("name", "file")), safe=""))
        self.reply(404, {"error": "Not found"})

    def send(self, f, size, sum_, name):
        """Block by block, and from any point, so that a broken download can carry on."""
        start, end, m = 0, size - 1, re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        part = bool(size and m and (m[1] or m[2]))
        if part:
            start, end = (int(m[1]), min(int(m[2] or end), end)) if m[1] else (max(size - int(m[2]), 0), end)
            if start > end:
                return self.reply(416, {"error": "Past the end"}, **{"Content-Range": f"bytes */{size}"})
        f.seek(start)
        left = end - start + 1
        self.send_response(206 if part else 200)
        for k, v in {"Content-Type": "application/octet-stream", "Content-Length": left, "Accept-Ranges": "bytes", "ETag": f'"{sum_}"', "Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff", "Content-Disposition": f"attachment; filename*=UTF-8''{name}", **({"Content-Range": f"bytes {start}-{end}/{size}"} if part else {})}.items():
            self.send_header(k, str(v))
        self.end_headers()
        try:
            while left:
                block = f.read(min(left, 2**18))
                if not block:
                    raise OSError("cut short")
                self.wfile.write(block)
                left -= len(block)
        except OSError:   # the drive or the reader dropped off: too late to say so, so just hang up
            self.close_connection = True

    def post(self, path, q):
        self.left = max(int(self.headers.get("Content-Length") or 0), 0)
        if path == "/api/piece":
            return self.piece(q)
        if path == "/mcp":
            if self.left > 2**16:
                raise Refused(413, "Too big")
            code, body = mcp.answer("notes", TOOLS, self.headers, b"".join(self.blocks()), (Refused,))
            return self.reply(code, b"" if body is None else body)
        if path not in ("/api/put", "/api/delete"):
            return self.answer(404, {"error": "Not found"})
        name, base, at, by = clean(q["path"]), q["base"] or None, round(float(q.get("at") or time.time()), 3), q.get("by", "")[:40]
        if path == "/api/delete":
            return self.reply(200, STORE.change(name, base, None, 0, at, by))
        if "sum" in q:
            sum_, size = content(q)
            if not stored(sum_, size):
                return self.reply(404, {"error": "Not stored yet"})
        else:
            sum_, size = whole(self.left, self.blocks())
        self.reply(200, STORE.change(name, base, sum_, size, at, by))

    def piece(self, q):
        (sum_, size), offset = content(q), int(q["offset"])
        if self.left > PIECE:
            raise Refused(413, "A piece can be 20 MB at most")
        if offset < 0 or offset + self.left > size:
            raise ValueError("doesn't fit")
        if not stored(sum_, size):
            room(home(size), size - offset)
        cut = False
        with tempfile.TemporaryFile(dir=DATA) as f:   # received first, so a slow sender never holds up another one
            try:
                while self.left:
                    f.write(self.take())
            except Cut:   # what did arrive still counts
                cut = True
            f.seek(0)
            answer = add_piece(sum_, size, offset, f)
        if cut:
            raise Cut
        self.reply(*answer)

    def blocks(self):
        while self.left:
            yield self.take()

    def log_message(self, *args):
        pass


os.umask(0o077)
STORE = Store()
if __name__ == "__main__":
    first_start()
    threading.Thread(target=clear_pieces, daemon=True).start()
    threading.Thread(target=find, args=("a",), daemon=True).start()   # reads the notes now, so that the first search is quick too
    print("HomeOS Keep:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
    ThreadingHTTPServer.request_queue_size = 64   # the usual 5 turns callers away when many arrive at once
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3700))), Handler).serve_forever()
