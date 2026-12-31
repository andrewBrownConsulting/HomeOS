"""Home Music: a web music app on top of Navidrome (library + streaming), Deezer's public catalogue
(search, artwork, previews), ListenBrainz (taste + weekly playlists) and slskd (downloads, running inside this add-on)."""
import array
import asyncio
import collections
import errno
import hashlib
import heapq
import json
import logging
import os
import random
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from datetime import datetime
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

import mcp

NAVIDROME_URL = os.environ.get("NAVIDROME_URL", "http://127.0.0.1:4533").rstrip("/")
NAVIDROME_USER = os.environ.get("NAVIDROME_USERNAME", "")
NAVIDROME_PASSWORD = os.environ.get("NAVIDROME_PASSWORD", "")
SLSKD_URL = os.environ.get("SLSKD_URL", "http://127.0.0.1:5030").rstrip("/")
SLSKD_API_KEY = os.environ.get("SLSKD_API_KEY", "")
SLSKD_DIR = Path(os.environ.get("SLSKD_DIR", "/media/Music/Soulseek"))
YT_DIR = Path(os.environ.get("YOUTUBE_DIR", "/media/Music/YouTube"))
MUSIC_ROOT = SLSKD_DIR.parent
DOWNLOADS = os.environ.get("DOWNLOADS", "on") != "off"  # off: only play the library, never write to the music folder
MUSIC_MISSING = "MUSIC_MISSING" in os.environ  # run.sh found an empty music folder, so Navidrome was started without it
PUBLIC_HOST = os.environ.get("PUBLIC_HOST", "").strip().lower()
# "/music" when the app shares a site with other apps and lives at https://site.example.com/music/
BASE_PATH = ("/" + os.environ.get("BASE_PATH", "").strip().strip("/")).rstrip("/")
UPLOADS = os.environ.get("UPLOADS", "off") == "on"  # adding and removing music from the page; needs a writable music folder
# "site": the tunnel in front already checks who visits, so nobody signs in again. Never without PUBLIC_HOST.
SITE_LOGIN = os.environ.get("LOGIN", "") == "site" and bool(PUBLIC_HOST)
UPLOAD_SPARE = int(os.environ.get("UPLOAD_SPARE_MB") or 2048) * 2**20  # stop taking music before the server's own disk is full
SCAN_EVERY_HOURS = 6  # with downloads off; otherwise Navidrome watches the folder itself
YOUTUBE_FALLBACK = os.environ.get("YOUTUBE_FALLBACK", "true") == "true"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3.6:35b-a3b-q4_K_M")
SUGGEST_COUNT = 12
SUGGEST_EVERY_DAYS = 7
LB_USER = os.environ.get("LISTENBRAINZ_USER", "")
LB_TOKEN = os.environ.get("LISTENBRAINZ_TOKEN", "")
LB_SCROBBLE = os.environ.get("LISTENBRAINZ_SCROBBLE", "true") == "true"
DATA = Path(os.environ.get("DATA_DIR", "/data"))
STATIC = Path(__file__).parent / "static"
DEEZER = "https://api.deezer.com"
LB = "https://api.listenbrainz.org/1"

log = logging.getLogger("home-music")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
logging.getLogger("httpx").setLevel(logging.WARNING)

http: httpx.AsyncClient = None  # type: ignore[assignment]
streamer: httpx.AsyncClient = None  # type: ignore[assignment]


# ---------------------------------------------------------------- text matching

def ascii_fold(text):
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().casefold()


PLAIN = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i",
                       "‘": "'", "’": "'", "“": '"', "”": '"', "\ufe0f": None})  # what isn't a letter with an accent on it


def fold(text):
    """Without accents and capitals, to search in. Unlike ascii_fold it keeps other alphabets, signs and emoji."""
    if not text.isascii():
        text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(text.casefold().translate(PLAIN).split())


def words(text):
    return re.sub(r"[^a-z0-9]+", " ", ascii_fold(text).replace("'", "").replace("&", " and ")).split()


VERSION_NOISE = r"remaster\w*|version|mono|stereo|deluxe|edition|expanded|anniversary|explicit|bonus|single|radio edit|album edit|feat\.?|ft\.?|with"


def clean_title(title):
    """'Song (feat. X) - 2011 Remaster' -> 'Song'."""
    t = re.sub(rf"\s*[\(\[][^\)\]]*\b({VERSION_NOISE})\b[^\)\]]*[\)\]]", "", title or "", flags=re.I)
    t = re.sub(rf"\s+-\s+[^-]*\b({VERSION_NOISE})\b.*$", "", t, flags=re.I)
    return t.strip() or (title or "")


def key(text):
    return " ".join(words(clean_title(text)))


def name_key(name):
    """A name to compare by. One without any Latin letters or digits, like Кино, stays as it is."""
    return " ".join(words(name)) or (name or "").casefold().strip()


def artist_keys(artist):
    parts = re.split(r"\s*(?:,|&|\band\b|\bfeat\.?|\bft\.?|\bx\b|\bwith\b|/|;|•)\s*", (artist or "").casefold())
    found = {" ".join(words(p)) for p in parts if words(p)} | ({" ".join(words(artist))} - {""})
    return found | {k[4:] for k in found if k.startswith("the ")}


def same_artist(a, b):
    return bool(artist_keys(a) & artist_keys(b))


# ---------------------------------------------------------------- Navidrome

def subsonic_auth(user, token, salt):
    return {"u": user, "t": token, "s": salt, "v": "1.16.1", "c": "home-music", "f": "json"}


def password_auth(user, password):
    salt = secrets.token_hex(6)
    return subsonic_auth(user, hashlib.md5((password + salt).encode()).hexdigest(), salt)


SERVICE_AUTH = password_auth(NAVIDROME_USER, NAVIDROME_PASSWORD) if NAVIDROME_USER else None


async def subsonic(auth, endpoint, params=()):
    pairs = list(auth.items()) + list(params.items() if isinstance(params, dict) else params)
    # repeated parameters (e.g. several songIdToAdd) must be sent as separate key=value pairs
    params = [(k, item) for k, v in pairs for item in (v if isinstance(v, (list, tuple)) else [v])]
    r = await http.get(f"{NAVIDROME_URL}/rest/{endpoint}.view", params=params)
    data = r.json()["subsonic-response"]
    if data.get("status") != "ok":
        err = data.get("error", {})
        raise HTTPException(401 if err.get("code") in (40, 41, 44) else 502, err.get("message", "Navidrome error"))
    return data


async def scan_library(timeout=180):
    await subsonic(SERVICE_AUTH, "startScan")
    deadline = time.time() + timeout
    await asyncio.sleep(1)
    while time.time() < deadline:
        if not (await subsonic(SERVICE_AUTH, "getScanStatus"))["scanStatus"].get("scanning"):
            break
        await asyncio.sleep(2)
    uploads.stale = True
    await library.refresh()


async def music_present():
    """Whether the music folder really holds the library. A network drive that isn't connected looks like an
    empty folder, and scanning that would mark every song as missing."""
    if UPLOADS:
        return await uploads.ready()
    known = await dedupe.native("/api/song", _start=0, _end=20, _sort="random")

    def look():
        try:
            return any((MUSIC_ROOT / s["path"]).is_file() for s in known) if known else any(MUSIC_ROOT.iterdir())
        except OSError:
            return False
    return await asyncio.to_thread(look)


async def scan_loop():
    """With downloads off: look for new music now and then, but only while the music folder is there."""
    last, warned = 0, False
    while True:
        try:
            if time.time() - last > SCAN_EVERY_HOURS * 3600:
                if not await music_present():
                    if not warned:
                        log.warning("The music folder is empty or not connected; keeping the library as it is")
                    warned = True
                elif MUSIC_MISSING:
                    log.warning("The music folder is back; restarting to use it")
                    return os.kill(os.getpid(), signal.SIGTERM)  # Docker starts it again
                else:
                    warned = False
                    await scan_library(timeout=SCAN_EVERY_HOURS * 3600)
                    if await music_present():  # it can also drop out halfway; then scan again as soon as it's back
                        last = time.time()
        except Exception:
            log.exception("Scanning the library failed")
        await asyncio.sleep(20 if MUSIC_MISSING else 300)


def searchable(title, *more):
    title = fold(title or "")
    return title, "\n".join([title, *(fold(str(m)) for m in more if m)])


class Library:
    """In-memory index of what's in Navidrome, used to mark catalogue results as already owned."""

    def __init__(self):
        self.by_title = {}
        self.by_album = {}
        self.artists = set()
        self.found = []  # what /api/find looks through: kind, title and all searchable words both folded, and the thing itself
        self.updated = 0
        self.lock = asyncio.Lock()

    async def refresh(self, again=True):
        if not SERVICE_AUTH:
            return
        async with self.lock:
            if self.updated and not again:
                return
            by_title, by_album, artists, found, people = {}, {}, set(), [], {}
            offset = 0
            while True:
                data = await subsonic(SERVICE_AUTH, "search3", {"query": "", "songCount": 500, "songOffset": offset,
                                                                "artistCount": 0, "albumCount": 0})
                songs = data.get("searchResult3", {}).get("song", [])
                for s in songs:
                    by_title.setdefault(key(s.get("title", "")), []).append(s)
                    found.append(("Song", *searchable(s.get("title"), s.get("displayArtist") or s.get("artist"), s.get("album")), s))
                    m = re.match(r"^[\d\s.\-_]*(.+?)\s+-\s+(.+)$", s.get("title", ""))
                    if m:  # untagged file: Navidrome used the file name as the title
                        by_title.setdefault(key(m.group(2)), []).append({**s, "artist": m.group(1), "guessed": True})
                offset += len(songs)
                if len(songs) < 500:
                    break
            offset = 0
            while True:
                data = await subsonic(SERVICE_AUTH, "getAlbumList2", {"type": "alphabeticalByName", "size": 500,
                                                                      "offset": offset})
                albums = data.get("albumList2", {}).get("album", [])
                for a in albums:
                    by_album.setdefault(key(a.get("name", "")), []).append(a)
                    artists |= artist_keys(a.get("artist", ""))
                    found.append(("Album", *searchable(a.get("name"), a.get("artist"), a.get("year")), a))
                    for p in a.get("artists") or [{"id": a.get("artistId"), "name": a.get("artist")}]:
                        if p.get("id") and p.get("name"):
                            people[p["id"]] = {**p, "coverArt": f"ar-{p['id']}"}
                offset += len(albums)
                if len(albums) < 500:
                    break
            found += [("Artist", *searchable(p["name"]), p) for p in people.values()]
            self.by_title, self.by_album, self.artists, self.found = by_title, by_album, artists, found
            self.updated = time.time()
            log.info("Library index: %d titles, %d albums", len(by_title), len(by_album))

    def song(self, artist, title):
        for s in self.by_title.get(key(title), []):
            if same_artist(s.get("artist", ""), artist) or same_artist(s.get("displayArtist", "") or "", artist):
                return s
        return None

    def album(self, artist, title):
        for a in self.by_album.get(key(title), []):
            if same_artist(a.get("artist", ""), artist):
                return a
        return None

    def has_artist(self, name):
        return bool(artist_keys(name) & self.artists)

    def mark(self, tracks=(), albums=()):
        for t in tracks:
            s = self.song(t["artist"], t["title"])
            t["song_id"] = s["id"] if s else None
            if s:
                t["album_id"] = s.get("albumId")
                t["cover_art"] = s.get("coverArt")
        for a in albums:
            found = self.album(a["artist"], a["title"])
            a["album_id"] = found["id"] if found else None


library = Library()


# ---------------------------------------------------------------- Deezer catalogue

deezer_slots = asyncio.Semaphore(4)
deezer_cache: dict = {}


async def deezer(path, ttl=3600, **params):
    url = f"{DEEZER}{path}"
    cache_key = url + "?" + urllib.parse.urlencode(sorted(params.items()))
    hit = deezer_cache.get(cache_key)
    if hit and hit[0] > time.time():
        return hit[1]
    for attempt in range(5):
        async with deezer_slots:
            r = await http.get(url, params=params)
        data = r.json()
        if isinstance(data, dict) and data.get("error"):
            if data["error"].get("code") == 4:  # quota: 50 requests / 5 s
                log.info("Deezer rate limit, waiting")
                await asyncio.sleep(2 * (attempt + 1))
                continue
            raise HTTPException(404 if data["error"].get("code") == 800 else 502, data["error"].get("message", "Deezer error"))
        if len(deezer_cache) > 3000:
            deezer_cache.clear()
        deezer_cache[cache_key] = (time.time() + ttl, data)
        return data
    raise HTTPException(503, "Deezer is busy, try again in a moment")


def dz_track(t, album=None):
    al = t.get("album") or album or {}
    ar = t.get("artist") or {}
    return {"title": t.get("title", ""), "artist": ar.get("name", ""), "album": al.get("title", ""),
            "duration": t.get("duration"), "cover": al.get("cover_medium") or al.get("cover_big"),
            "preview": t.get("preview") or None, "deezer_id": t.get("id"), "album_deezer_id": al.get("id"),
            "artist_deezer_id": ar.get("id"), "song_id": None}


def dz_album(a, artist=None):
    ar = a.get("artist") or artist or {}
    return {"title": a.get("title", ""), "artist": ar.get("name", ""), "artist_deezer_id": ar.get("id"),
            "cover": a.get("cover_medium") or a.get("cover_big"), "deezer_id": a.get("id"),
            "year": (a.get("release_date") or "")[:4], "release_date": a.get("release_date"),
            "type": a.get("record_type"), "tracks": a.get("nb_tracks"), "album_id": None}


def dz_artist(a):
    return {"name": a.get("name", ""), "deezer_id": a.get("id"), "picture": a.get("picture_medium"),
            "fans": a.get("nb_fan")}


covers: dict = {}


async def deezer_cover(artist, album, size):
    k = f"{key(artist)}|{key(album)}"
    if k in covers:
        found = covers[k]
    else:
        found = await find_deezer_cover(artist, album)
        if found is False:  # lookup failed (e.g. rate limit); try again next time
            return None
        covers[k] = found
        save_json("covers.json", covers)
    if not found:
        return None
    return found.replace("/250x250-", "/1000x1000-" if size > 500 else "/500x500-" if size > 250 else "/250x250-")


async def find_deezer_cover(artist, album):
    try:
        data = await deezer("/search/album", ttl=7 * 86400, q=f'artist:"{artist}" album:"{clean_title(album)}"', limit=5)
        hits = data.get("data", []) or (await deezer("/search/album", ttl=7 * 86400, q=f"{artist} {album}", limit=5)).get("data", [])
    except HTTPException:
        return False
    match = next((a for a in hits if key(a["title"]) == key(album) and same_artist(a["artist"]["name"], artist)), None)
    match = match or next((a for a in hits if same_artist(a["artist"]["name"], artist)), None)
    return match.get("cover_medium") if match else None


artist_ids: dict = {}


async def deezer_artist_id(name):
    k = name_key(name)
    if k in artist_ids:
        return artist_ids[k]
    data = await deezer("/search/artist", q=name, limit=5)
    hits = data.get("data", [])
    match = next((a for a in hits if name_key(a["name"]) == k), None)
    artist_ids[k] = match["id"] if match else None
    save_json("deezer_artists.json", artist_ids)
    return artist_ids[k]


# ---------------------------------------------------------------- persistence

def load_json(name, default):
    try:
        return json.loads((DATA / name).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(name, value):
    tmp = DATA / f".{name}.tmp"
    tmp.write_text(json.dumps(value))
    tmp.replace(DATA / name)


# ---------------------------------------------------------------- sessions

sessions: dict = {}
failed_logins: dict = {}
SESSION_COOKIE = "hm_session"
SESSION_DAYS = 90


def current(request: Request):
    if SITE_LOGIN:
        return {"user": NAVIDROME_USER, "token": SERVICE_AUTH["t"], "salt": SERVICE_AUTH["s"]}
    s = sessions.get(request.cookies.get(SESSION_COOKIE, ""))
    if not s or s["expires"] < time.time():
        raise HTTPException(401, "Sign in")
    return s


def can_upload(s=Depends(current)):
    if not UPLOADS:
        raise HTTPException(403, "Adding music is turned off on this server")
    return s


def can_download(s=Depends(current)):
    if not DOWNLOADS:
        raise HTTPException(403, DOWNLOADS_OFF)
    return s


def auth_of(s):
    return subsonic_auth(s["user"], s["token"], s["salt"])


# ---------------------------------------------------------------- slskd

AUDIO = {"flac": 3, "alac": 3, "wav": 2, "aiff": 2, "mp3": 1, "m4a": 1, "ogg": 1, "opus": 1, "aac": 1}
UNWANTED = ["live", "remix", "instrumental", "karaoke", "acapella", "a cappella", "demo", "cover", "vs", "mashup",
            "medley", "extended", "8d", "slowed", "sped up", "nightcore", "reverb", "tribute", "rehearsal"]
COMPILATION = re.compile(r"\b(now thats what i call|hits|various artists|va|compilation|yearbook|collection|"
                         r"greatest|best of|anthology|essentials|top 100|top 40|party)\b")


def split_path(remote):
    return [p for p in re.split(r"[\\/]+", remote) if p]


def extension(f):
    return (f.get("extension") or f.get("filename", "").rsplit(".", 1)[-1]).casefold().lstrip(".")


class Slskd:
    async def req(self, method, path, body=None):
        r = await http.request(method, f"{SLSKD_URL}/api/v0{path}", json=body,
                               headers={"X-API-Key": SLSKD_API_KEY})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        if not r.content:
            return None
        try:
            return r.json()
        except json.JSONDecodeError:
            # some peers share names that slskd serialises with invalid escapes
            return json.loads(re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", r.text))

    async def search(self, text, timeout=15):
        sid = str(uuid.uuid4())
        await self.req("POST", "/searches", {"id": sid, "searchText": text, "searchTimeout": timeout * 1000})
        deadline = time.time() + timeout + 15
        while time.time() < deadline:
            await asyncio.sleep(2)
            state = await self.req("GET", f"/searches/{sid}")
            if not state or state.get("isComplete"):
                break
        responses = await self.req("GET", f"/searches/{sid}/responses") or []
        try:
            await self.req("DELETE", f"/searches/{sid}")
        except httpx.HTTPError:
            pass
        return responses

    async def enqueue(self, username, files):
        await self.req("POST", f"/transfers/downloads/{urllib.parse.quote(username, safe='')}",
                       [{"filename": f["filename"], "size": f["size"]} for f in files])

    async def transfers(self, username):
        data = await self.req("GET", f"/transfers/downloads/{urllib.parse.quote(username, safe='')}") or {}
        return {f["filename"]: f for d in data.get("directories", []) for f in d.get("files", [])}

    async def cancel(self, username, transfer_id):
        try:
            await self.req("DELETE", f"/transfers/downloads/{urllib.parse.quote(username, safe='')}/{transfer_id}?remove=true")
        except httpx.HTTPError:
            pass


slskd = Slskd()


def masked(query):
    """The Soulseek server silently drops searches for some artists; masking the first letter gets past it."""
    parts = query.split()
    return " ".join(["*" + parts[0][1:]] + parts[1:]) if parts and len(parts[0]) > 1 else query


def peer_score(r):
    score = 60 if r.get("hasFreeUploadSlot") else -10 * min(r.get("queueLength") or 0, 10)
    return score + min((r.get("uploadSpeed") or 0) / 100_000, 40)


def rank_tracks(artist, title, duration, responses):
    title_words = set(words(clean_title(title)))
    artist_words = set(words(artist))
    wanted = title_words | artist_words
    unwanted = [w for w in UNWANTED if not set(w.split()) & set(words(title))]
    candidates = []
    for r in responses:
        for f in r.get("files", []):
            ext = extension(f)
            if ext not in AUDIO or f.get("isLocked"):
                continue
            parts = split_path(f["filename"])
            path_words = set(words(" ".join(parts[-4:])))
            file_words = words(parts[-1].rsplit(".", 1)[0])
            if not title_words <= set(file_words) or not artist_words <= path_words:
                continue
            if any(re.search(rf"\b{re.escape(w)}\b", " ".join(file_words)) for w in unwanted):
                continue
            if duration and f.get("length") and abs(f["length"] - duration) > 8:
                continue
            bitrate = f.get("bitRate") or 0
            if ext == "mp3" and bitrate and bitrate < 256:
                continue
            score = AUDIO[ext] * 100 + (min(bitrate, 320) / 10 if AUDIO[ext] < 3 else 32) + peer_score(r)
            score += 30 * len(wanted & set(file_words)) / max(len(wanted), 1)
            score -= len(" ".join(file_words)) / 20
            if COMPILATION.search(" ".join(words(" ".join(parts[-3:-1])))):
                score -= 15
            if duration and f.get("length"):
                score += 10
            candidates.append((score, r["username"], [f]))
    return best_per_user(candidates)


def rank_albums(artist, album_title, tracklist, responses):
    """Pick folders that contain (nearly) the whole album and not much else."""
    n = len(tracklist)
    title_sets = [set(words(clean_title(t["title"]))) for t in tracklist]
    artist_words = set(words(artist))
    unwanted = [w for w in UNWANTED if not set(w.split()) & set(words(album_title))]
    candidates = []
    for r in responses:
        folders = {}
        for f in r.get("files", []):
            folders.setdefault("\\".join(split_path(f["filename"])[:-1]), []).append(f)
        for folder, files in folders.items():
            audio = [f for f in files if extension(f) in AUDIO and not f.get("isLocked")]
            if not audio or not (n * 0.8 <= len(audio) <= n + 4):
                continue
            folder_words = set(words(" ".join(split_path(folder)[-3:])))
            if not artist_words <= folder_words | set(words(" ".join(f["filename"] for f in audio[:2]))):
                continue
            if any(w in folder_words for w in unwanted if " " not in w):
                continue
            names = [set(words(split_path(f["filename"])[-1].rsplit(".", 1)[0])) for f in audio]
            matched = sum(1 for ts in title_sets if ts and any(ts <= nm for nm in names))
            if matched < max(1, round(n * 0.8)):
                continue
            exts = {extension(f) for f in audio}
            if len(exts) > 1:
                continue
            ext = exts.pop()
            bitrates = [f.get("bitRate") or 0 for f in audio]
            if ext == "mp3" and min(bitrates) and min(bitrates) < 256:
                continue
            score = AUDIO[ext] * 100 + 100 * matched / n + peer_score(r)
            if COMPILATION.search(" ".join(folder_words)):
                score -= 30
            extras = [f for f in files if extension(f) in ("jpg", "jpeg", "png") and (f.get("size") or 0) < 8_000_000]
            candidates.append((score, r["username"], sorted(audio, key=lambda f: f["filename"]) + extras[:2]))
    return best_per_user(candidates)


def best_per_user(candidates):
    candidates.sort(key=lambda c: -c[0])
    seen, best = set(), []
    for c in candidates:
        if c[1] not in seen:
            seen.add(c[1])
            best.append(c)
    return best


# ---------------------------------------------------------------- downloads

DOWNLOADS_OFF = "Downloads are turned off on this server"
MAX_ATTEMPTS = 10
STALL_TIMEOUT = 180
DOWNLOAD_TIMEOUT = 45 * 60


class Downloads:
    def __init__(self):
        self.jobs = []
        self.queue = asyncio.Queue()

    def load(self):
        self.jobs = load_json("jobs.json", [])
        # pick up where we left off after a restart
        for j in sorted(self.jobs, key=lambda j: j["created"]):
            if j["status"] not in ("done", "failed"):
                j.update(status="queued", message="Waiting…", progress=0)
                self.queue.put_nowait(j)

    def save(self):
        save_json("jobs.json", self.jobs[-100:])

    def update(self, job, **changes):
        job.update(changes, updated=time.time())
        self.save()

    def add(self, item):
        if not DOWNLOADS:
            raise HTTPException(403, DOWNLOADS_OFF)
        for j in self.jobs:
            if j["status"] not in ("done", "failed") and j["kind"] == item["kind"] and \
                    key(j["title"]) == key(item["title"]) and same_artist(j["artist"], item["artist"]):
                extra = [p for p in item.get("playlists") or [] if p not in j.get("playlists", [])]
                if extra:
                    self.update(j, playlists=j.get("playlists", []) + extra)
                return j
        job = {"id": uuid.uuid4().hex[:10], "kind": item["kind"], "title": item["title"], "artist": item["artist"],
               "album": item.get("album") or "", "cover": item.get("cover"), "duration": item.get("duration"),
               "deezer_id": item.get("deezer_id"), "status": "queued", "message": "Waiting…", "progress": 0,
               "song_id": None, "album_id": None, "created": time.time(), "updated": time.time(),
               "source": item.get("source") if item.get("source") == "youtube" else "any",
               "auto": bool(item.get("auto")), "playlists": item.get("playlists") or [], "note": item.get("note") or ""}
        self.jobs.append(job)
        self.save()
        self.queue.put_nowait(job)
        return job

    async def worker(self):
        while True:
            job = await self.queue.get()
            if job.get("cancelled"):
                continue
            try:
                if job["kind"] == "album":
                    await self.get_album(job)
                else:
                    await self.get_track(job)
            except Exception as err:  # keep the worker alive whatever happens
                log.exception("Download failed")
                self.update(job, status="failed", message=f"Something went wrong: {err}")
            if job["status"] == "done":
                try:
                    await playlist_recs.job_done(job)
                except Exception:
                    log.exception("Adding a download to its playlist failed")

    async def search(self, job, query):
        self.update(job, status="searching", message="Searching Soulseek…")
        responses = await slskd.search(query)
        return responses

    async def get_track(self, job):
        if job.get("source") == "youtube":
            return await youtube_track(job)
        try:
            if await self.soulseek_track(job):
                return
        except httpx.HTTPError as err:
            log.warning("Soulseek search failed: %s", err)
        if YOUTUBE_FALLBACK:
            return await youtube_track(job)
        self.update(job, status="failed", message="Nobody on Soulseek has this right now")

    async def get_album(self, job):
        tracklist = []
        if job.get("deezer_id"):
            tracklist = (await deezer(f"/album/{job['deezer_id']}")).get("tracks", {}).get("data", [])
        if not tracklist:
            return self.update(job, status="failed", message="Couldn't get the album's track list")
        if job.get("source") == "youtube":
            return await youtube_album_job(job, tracklist)
        try:
            if await self.soulseek_album(job, tracklist):
                return
        except httpx.HTTPError as err:
            log.warning("Soulseek search failed: %s", err)
        if YOUTUBE_FALLBACK:
            return await youtube_album_job(job, tracklist)
        self.update(job, status="failed", message="Nobody on Soulseek has the complete album right now")

    async def soulseek_track(self, job):
        artist, title = job["artist"], job["title"]
        query = " ".join([*words(artist), *words(clean_title(title))])
        candidates = rank_tracks(artist, title, job.get("duration"), await self.search(job, query))
        if not candidates:
            candidates = rank_tracks(artist, title, job.get("duration"), await self.search(job, masked(query)))
        for attempt, (score, user, files) in enumerate(candidates[:MAX_ATTEMPTS], 1):
            log.info("%s – %s: attempt %d from %s: %s", artist, title, attempt, user, files[0]["filename"])
            fmt = extension(files[0]).upper()
            if await self.transfer(job, user, files, f"Downloading ({fmt})"):
                self.update(job, status="importing", message="Adding to your library…", progress=100)
                path = local_download(files[0]["filename"], files[0]["size"])
                meta, cover_url = await deezer_track_meta(job.get("deezer_id"), job)
                if path:
                    try:
                        await asyncio.to_thread(tag_file, path, meta, True, await fetch_cover(cover_url))
                    except Exception as err:
                        log.warning("Tagging %s failed: %s", path, err)
                await scan_library()
                song = library.song(meta["artist"], meta["title"]) or library.song(artist, title) or \
                    (path and path.exists() and await self.find_song(title, path.stat().st_size))
                self.update(job, status="done", message=f"Added ({fmt})", song_id=song and song["id"],
                            album_id=song and song.get("albumId"))
                return True
        return False

    async def soulseek_album(self, job, tracklist):
        artist, title = job["artist"], job["title"]
        query = " ".join([*words(artist), *words(clean_title(title))])
        candidates = rank_albums(artist, title, tracklist, await self.search(job, query))
        if not candidates:
            candidates = rank_albums(artist, title, tracklist, await self.search(job, masked(query)))
        for attempt, (score, user, files) in enumerate(candidates[:4], 1):
            log.info("Album %s – %s: attempt %d from %s: %s", artist, title, attempt, user,
                     "\\".join(split_path(files[0]["filename"])[:-1]))
            fmt = extension(files[0]).upper()
            songs = len([f for f in files if extension(f) in AUDIO])
            if await self.transfer(job, user, files, f"Downloading {songs} songs ({fmt})"):
                self.update(job, status="importing", message="Adding to your library…", progress=100)
                await self.tag_album(job, files, tracklist)
                await scan_library()
                found = library.album(artist, title)
                self.update(job, status="done", message=f"Added ({fmt})", album_id=found and found["id"])
                return True
        return False

    async def transfer(self, job, user, files, label):
        try:
            await slskd.enqueue(user, files)
        except httpx.HTTPError as err:
            log.info("Couldn't queue from %s: %s", user, err)
            return False
        total = sum(f["size"] for f in files) or 1
        wanted = {f["filename"] for f in files}
        started = last_move = time.time()
        last_done = -1
        state = {}
        while time.time() - started < DOWNLOAD_TIMEOUT:
            await asyncio.sleep(3)
            try:
                state = {k: v for k, v in (await slskd.transfers(user)).items() if k in wanted}
            except httpx.HTTPError:
                continue
            finished = [t for t in state.values() if t.get("state", "").startswith("Completed")]
            done = sum(t["size"] if t.get("state", "").startswith("Completed") else (t.get("bytesTransferred") or 0)
                       for t in state.values())
            if len(finished) == len(wanted):
                audio_ok = [t for t in finished if "Succeeded" in t["state"] and extension(t) in AUDIO]
                audio_total = len([f for f in files if extension(f) in AUDIO])
                if len(audio_ok) == audio_total:
                    return True
                log.info("%d of %d songs failed from %s", audio_total - len(audio_ok), audio_total, user)
                break
            if done != last_done:
                last_done, last_move = done, time.time()
                queued = all("Queued" in t.get("state", "") for t in state.values()) if state else True
                self.update(job, status="downloading", progress=round(100 * done / total),
                            message=f"Waiting in {user}'s queue…" if queued and done == 0 else f"{label}…")
            elif time.time() - last_move > STALL_TIMEOUT:
                log.info("Stalled from %s", user)
                break
        for t in state.values():
            if not t.get("state", "").startswith("Completed"):
                await slskd.cancel(user, t["id"])
            elif "Succeeded" in t.get("state", ""):
                remove_download(t["filename"])
        return False

    async def tag_album(self, job, files, tracklist):
        info = {}
        try:
            info = await deezer(f"/album/{job['deezer_id']}", ttl=86400)
        except HTTPException:
            pass
        cover = await fetch_cover(info.get("cover_xl"))
        for f in files:
            if extension(f) not in AUDIO:
                continue
            path = local_download(f["filename"], f["size"])
            n, t = match_tracklist(f["filename"], tracklist)
            if not path:
                continue
            meta = {"album": info.get("title") or job["title"], "albumartist": job["artist"],
                    "artist": ((t or {}).get("artist") or {}).get("name") or job["artist"],
                    "date": (info.get("release_date") or "")[:4], "title": (t or {}).get("title"),
                    "tracknumber": f"{n}/{len(tracklist)}" if n else ""}
            try:
                await asyncio.to_thread(tag_file, path, meta, False, cover)
            except Exception as err:
                log.warning("Tagging %s failed: %s", path, err)

    async def find_song(self, title, size):
        data = await subsonic(SERVICE_AUTH, "search3", {"query": clean_title(title), "songCount": 100,
                                                        "artistCount": 0, "albumCount": 0})
        return next((s for s in data.get("searchResult3", {}).get("song", []) if s.get("size") == size), None)


TAG_KEYS = ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber")


def tag_file(path, meta, overwrite=False, cover=None):
    """Write tags (and an embedded cover if there's none) so Navidrome files the song properly."""
    import mutagen
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4, MP4Cover
    f = mutagen.File(path, easy=True)
    if f is None:
        return False
    if f.tags is None:
        f.add_tags()
    changed = False
    for k in TAG_KEYS:
        v = meta.get(k)
        if v and (overwrite or not f.tags.get(k)):
            try:
                f.tags[k] = [str(v)]
                changed = True
            except (KeyError, ValueError):
                pass
    if changed:
        f.save()
    if cover:
        f = mutagen.File(path)
        if isinstance(f, FLAC) and not f.pictures:
            pic = Picture()
            pic.type, pic.mime, pic.data = 3, "image/jpeg", cover
            f.add_picture(pic)
            f.save()
        elif isinstance(f, MP3):
            if f.tags is None:
                f.add_tags()
            if not any(k.startswith("APIC") for k in f.tags.keys()):
                f.tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover))
                f.save()
        elif isinstance(f, MP4) and not (f.tags or {}).get("covr"):
            f.tags["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
            f.save()
    return True


def read_tags(path):
    import mutagen
    try:
        f = mutagen.File(path, easy=True)
        return {k: (f.tags.get(k) or [""])[0] for k in ("artist", "title")} if f and f.tags else {}
    except Exception:
        return {}


def local_download(remote, size=None):
    """Where slskd saved a download: <downloads>/<remote folder>/<file>, possibly renamed if it already existed."""
    parts = split_path(remote)
    path = SLSKD_DIR.joinpath(*parts[-2:])
    if path.exists():
        return path
    stem, folder = Path(parts[-1]).stem, SLSKD_DIR / parts[-2]
    for c in list(folder.glob("*")) if folder.exists() else []:
        if c.stem.startswith(stem) and (size is None or c.stat().st_size == size):
            return c
    return None


async def fetch_cover(url):
    if not url:
        return None
    try:
        r = await http.get(url)
        r.raise_for_status()
        return r.content
    except httpx.HTTPError:
        return None


async def deezer_track_meta(deezer_id, fallback):
    meta = {"title": fallback.get("title"), "artist": fallback.get("artist"), "album": fallback.get("album"),
            "albumartist": fallback.get("artist")}
    cover_url = None
    if deezer_id:
        try:
            t = await deezer(f"/track/{deezer_id}", ttl=86400)
            al = t.get("album") or {}
            meta.update(title=t.get("title") or meta["title"], artist=(t.get("artist") or {}).get("name") or meta["artist"],
                        album=al.get("title") or meta["album"], date=(t.get("release_date") or "")[:4],
                        tracknumber=t.get("track_position") or "")
            meta["albumartist"] = meta["artist"]
            cover_url = al.get("cover_xl") or al.get("cover_big")
        except HTTPException:
            pass
    return meta, cover_url


def match_tracklist(filename, tracklist):
    name = set(words(Path(filename).stem))
    best = None
    for i, t in enumerate(tracklist, 1):
        tw = set(words(clean_title(t["title"])))
        if tw and tw <= name and (not best or len(tw) > len(best[1])):
            best = (i, tw, t)
    return (best[0], best[2]) if best else (None, None)


JUNK_ARTISTS = {"", "unknown artist", "unknown", "va", "v a", "various artists", "various"}


def badly_tagged(tags, path):
    artist = " ".join(words(tags.get("artist", "")))
    title = tags.get("title", "")
    return artist in JUNK_ARTISTS or not title or bool(re.match(r"^\d+[\s.\-_]+.+\s-\s.+", title)) \
        or title == path.stem


async def retag_existing():
    """One-off: give old untagged Soulseek downloads proper tags, using the download they came from."""
    done = load_json("maintenance.json", {})
    if done.get("retagged_v1") or not SLSKD_DIR.exists():
        return
    jobs = [j for j in downloads.jobs if j["status"] == "done" and j["kind"] == "track" and "YouTube" not in j["message"]]
    fixed = 0
    for path in SLSKD_DIR.rglob("*"):
        if path.suffix.lstrip(".").casefold() not in AUDIO or not path.is_file():
            continue
        tags = await asyncio.to_thread(read_tags, path)
        if not badly_tagged(tags, path):
            continue
        name_words = set(words(path.stem))
        path_words = set(words(" ".join(path.relative_to(SLSKD_DIR).parts)))
        job = next((j for j in jobs if set(words(clean_title(j["title"]))) <= name_words
                    and set(words(j["artist"])) <= path_words), None)
        if not job:
            continue
        meta, cover_url = await deezer_track_meta(job.get("deezer_id"), job)
        try:
            await asyncio.to_thread(tag_file, path, meta, True, await fetch_cover(cover_url))
            fixed += 1
            log.info("Retagged %s as %s – %s", path.name, meta["artist"], meta["title"])
        except Exception as err:
            log.warning("Retagging %s failed: %s", path, err)
    if fixed:
        await scan_library()
    save_json("maintenance.json", {**done, "retagged_v1": True})


def remove_download(remote):
    """Delete a file from a failed album attempt, so half albums don't linger in the library."""
    parts = split_path(remote)
    path = SLSKD_DIR.joinpath(*parts[-2:])
    try:
        if path.resolve().is_relative_to(SLSKD_DIR.resolve()):
            path.unlink(missing_ok=True)
            if path.parent != SLSKD_DIR and not any(path.parent.iterdir()):
                path.parent.rmdir()
    except OSError as err:
        log.info("Couldn't remove %s: %s", path, err)


downloads = Downloads()


# ---------------------------------------------------------------- YouTube Music fallback

def safe_name(name):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name or "").strip(" .")[:120] or "Unknown"


def yt_artists(r):
    return ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name"))


def yt_match(artist, title, duration, r, strict_artist=True):
    if not r.get("videoId"):
        return None
    yt_title = r.get("title", "")
    if not set(words(clean_title(title))) <= set(words(yt_title)):
        return None
    if strict_artist and not same_artist(yt_artists(r), artist):
        return None
    unwanted = [w for w in UNWANTED if not set(w.split()) & set(words(title))]
    if any(re.search(rf"\b{re.escape(w)}\b", " ".join(words(yt_title))) for w in unwanted):
        return None
    length = r.get("duration_seconds")
    if duration and length and abs(length - duration) > 10:
        return None
    return (key(yt_title) == key(title)) * 20 - abs((length or duration or 0) - (duration or length or 0))


async def youtube_search_track(artist, title, duration):
    from ytmusicapi import YTMusic
    results = await asyncio.to_thread(lambda: YTMusic().search(f"{artist} {clean_title(title)}", filter="songs", limit=10))
    scored = [(s, r) for r in results if (s := yt_match(artist, title, duration, r)) is not None]
    return max(scored, key=lambda x: x[0])[1] if scored else None


async def youtube_album(artist, title, tracklist):
    """YouTube Music's own copy of the album, matched against Deezer's track list."""
    from ytmusicapi import YTMusic
    yt = YTMusic()
    found = await asyncio.to_thread(lambda: yt.search(f"{artist} {clean_title(title)}", filter="albums", limit=8))
    for a in found:
        if key(a.get("title", "")) != key(title) or not same_artist(yt_artists(a), artist) or not a.get("browseId"):
            continue
        album = await asyncio.to_thread(lambda: yt.get_album(a["browseId"]))
        tracks = album.get("tracks") or []
        if len(tracks) >= len(tracklist) * 0.8:
            return album
    return None


async def run(*cmd, on_line=None):
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    tail = []
    async for raw in proc.stdout:
        line = raw.decode(errors="replace").rstrip()
        tail = (tail + [line])[-15:]
        if on_line:
            on_line(line)
    if await proc.wait() != 0:
        raise RuntimeError(next((l for l in reversed(tail) if "ERROR" in l), tail[-1] if tail else "failed")[:200])


async def youtube_download(video_id, dest, tags, cover_url=None, on_progress=None):
    """Download a YouTube Music track's best audio (AAC when available, no re-encoding) and tag it."""
    tmp = DATA / "yt-tmp"
    tmp.mkdir(exist_ok=True)
    for old in tmp.glob(f"{video_id}.*"):
        old.unlink()

    def progress(line):
        m = re.search(r"\[download\]\s+([\d.]+)%", line)
        if m and on_progress:
            on_progress(float(m.group(1)))

    await run("yt-dlp", "-f", "bestaudio[ext=m4a]/bestaudio", "--no-playlist", "--newline", "--no-part",
              "--js-runtimes", "node", "-o", str(tmp / f"{video_id}.%(ext)s"),
              f"https://music.youtube.com/watch?v={video_id}", on_line=progress)
    source = next(tmp.glob(f"{video_id}.*"))
    ext = "m4a" if source.suffix == ".m4a" else "opus" if source.suffix in (".webm", ".opus") else source.suffix.lstrip(".")
    dest = dest.with_suffix(f".{ext}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(source)]
    cover = None
    if cover_url and ext == "m4a":
        cover = tmp / f"{video_id}.jpg"
        try:
            r = await http.get(cover_url)
            r.raise_for_status()
            cover.write_bytes(r.content)
            cmd += ["-i", str(cover), "-map", "0:a", "-map", "1:v", "-c", "copy", "-disposition:v:0", "attached_pic"]
        except httpx.HTTPError:
            cover = None
    if not cover:
        cmd += ["-map", "0:a", "-c", "copy"]
    for k, v in tags.items():
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    cmd.append(str(dest))
    try:
        await run(*cmd)
    finally:
        source.unlink(missing_ok=True)
        if cover:
            cover.unlink(missing_ok=True)
    return dest


async def youtube_track(job):
    artist, title = job["artist"], job["title"]
    downloads.update(job, status="searching", progress=0, message="Not on Soulseek, trying YouTube Music…")
    album, year, track_no, cover = job.get("album") or "", "", "", job.get("cover")
    if job.get("deezer_id"):
        try:
            t = await deezer(f"/track/{job['deezer_id']}", ttl=86400)
            album = t.get("album", {}).get("title") or album
            cover = t.get("album", {}).get("cover_xl") or cover
            year, track_no = (t.get("release_date") or "")[:4], t.get("track_position") or ""
        except HTTPException:
            pass
    found = await youtube_search_track(artist, title, job.get("duration"))
    if not found:
        return downloads.update(job, status="failed", message="Not on Soulseek or YouTube Music right now")
    log.info("%s – %s: YouTube Music %s (%s)", artist, title, found["videoId"], found.get("title"))
    downloads.update(job, status="downloading", message="Downloading from YouTube Music…")
    dest = YT_DIR / safe_name(artist) / safe_name(album or "Singles") / safe_name(title)
    path = await youtube_download(
        found["videoId"], dest, {"title": title, "artist": artist, "album_artist": artist, "album": album,
                                 "date": year, "track": track_no}, cover,
        lambda p: downloads.update(job, progress=round(p), message="Downloading from YouTube Music…"))
    downloads.update(job, status="importing", message="Adding to your library…", progress=100)
    await scan_library()
    song = library.song(artist, title)
    fmt = "AAC" if path.suffix == ".m4a" else path.suffix.lstrip(".").upper()
    downloads.update(job, status="done", message=f"Added from YouTube Music ({fmt})", song_id=song and song["id"],
                     album_id=song and song.get("albumId"))


async def youtube_album_job(job, tracklist):
    artist, title = job["artist"], job["title"]
    downloads.update(job, status="searching", progress=0, message="Not on Soulseek, trying YouTube Music…")
    info = await deezer(f"/album/{job['deezer_id']}", ttl=86400)
    year, cover = (info.get("release_date") or "")[:4], info.get("cover_xl") or job.get("cover")
    yt_album = await youtube_album(artist, title, tracklist)
    yt_tracks = (yt_album or {}).get("tracks") or []
    folder = YT_DIR / safe_name(artist) / safe_name(title)
    done, saved = 0, []
    for n, t in enumerate(tracklist, 1):
        track_artist = (t.get("artist") or {}).get("name") or artist
        match = None
        scored = [(s, y) for y in yt_tracks if (s := yt_match(track_artist, t["title"], t.get("duration"), y, strict_artist=False)) is not None]
        if scored:
            match = max(scored, key=lambda x: x[0])[1]
        if not match:
            match = await youtube_search_track(track_artist, t["title"], t.get("duration"))
        if not match:
            log.info("Album %s: no YouTube match for %s", title, t["title"])
            continue
        base = 100 * (n - 1) / len(tracklist)
        downloads.update(job, status="downloading", progress=round(base),
                         message=f"Downloading song {n} of {len(tracklist)} from YouTube Music…")
        try:
            saved.append(await youtube_download(
                match["videoId"], folder / f"{n:02d} - {safe_name(t['title'])}",
                {"title": t["title"], "artist": track_artist, "album_artist": artist, "album": title, "date": year,
                 "track": f"{n}/{len(tracklist)}"}, cover,
                lambda p, base=base: downloads.update(job, progress=round(base + p / len(tracklist)))))
            done += 1
        except Exception as err:
            log.info("Album %s: YouTube download of %s failed: %s", title, t["title"], err)
    if done < max(1, round(len(tracklist) * 0.8)):
        for p in saved:
            p.unlink(missing_ok=True)
        return downloads.update(job, status="failed", message=f"Only found {done} of {len(tracklist)} songs anywhere, try again later")
    downloads.update(job, status="importing", message="Adding to your library…", progress=100)
    await scan_library()
    found = library.album(artist, title)
    missing = len(tracklist) - done
    downloads.update(job, status="done", album_id=found and found["id"],
                     message="Added from YouTube Music" + (f" ({missing} songs weren't available)" if missing else ""))


# ---------------------------------------------------------------- AI auto playlists (Ollama)

SUGGEST_SYSTEM = """You are a music expert suggesting songs to add to a playlist.
Rules:
- Only suggest real, released studio recordings that exist on streaming services, with the exact artist and title.
- They must fit the playlist's sound and mood as well as the songs already in it.
- Mix well-known songs with a few less obvious ones. At most 2 songs by the same artist, and none already in the playlist.
- No live versions, remixes, covers or karaoke.
Reply with JSON only."""
SUGGEST_SCHEMA = {"type": "object", "required": ["songs"], "properties": {"songs": {"type": "array", "items": {
    "type": "object", "required": ["artist", "title"], "properties": {"artist": {"type": "string"}, "title": {"type": "string"}}}}}}
OLD_AUTO_COMMENT = "Auto playlist"


class PlaylistRecs:
    """Recommended songs under each playlist, picked by the AI model and checked against the catalogue."""

    def __init__(self):
        self.state = {"suggestions": {}, "removed": {}}
        self.ai = asyncio.Lock()
        self.suggesting = set()
        self.again = set()  # playlists that were asked for other songs than the ones showing
        self.seen = {}  # how many songs the page saw in a playlist, which can be fewer than the service account does
        self.errors = {}

    def load(self):
        saved = load_json("auto_playlists.json", {})
        self.state.update({k: saved[k] for k in ("suggestions", "removed") if k in saved})

    def save(self):
        save_json("auto_playlists.json", self.state)

    async def ollama(self, system, prompt, schema):
        body = {"model": OLLAMA_MODEL, "stream": False, "think": False, "format": schema,
                "options": {"temperature": 0.4, "num_ctx": 8192}, "keep_alive": "10m",
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        async with self.ai:
            r = await http.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=httpx.Timeout(30, read=900))
            if r.status_code == 400 and "think" in r.text:
                body.pop("think")
                r = await http.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=httpx.Timeout(30, read=900))
        r.raise_for_status()
        text = re.sub(r"<think>.*?</think>", "", r.json()["message"]["content"], flags=re.S).strip()
        return json.loads(text)

    async def available(self):
        if not OLLAMA_URL:
            return False
        try:
            return (await http.get(f"{OLLAMA_URL}/api/version", timeout=5)).status_code == 200
        except httpx.HTTPError:
            return False

    def removed(self, pid):
        """Songs you took out of a playlist or dismissed, so they aren't suggested again."""
        return {track_key({"title": t, "artist": a}) for t, a in self.state["removed"].get(pid, [])}

    def remember_removal(self, pid, title, artist):
        self.forget_removal(pid, title, artist)
        lst = self.state["removed"].setdefault(pid, [])
        lst.append([title, artist])
        del lst[:-200]

    def forget_removal(self, pid, title, artist):
        lst = self.state["removed"].get(pid, [])
        lst[:] = [x for x in lst if track_key({"title": x[0], "artist": x[1]}) != track_key({"title": title, "artist": artist}) and not (key(x[0]) == key(title) and same_artist(x[1], artist))]

    async def job_done(self, job):
        """Songs downloaded for a playlist go straight into it."""
        if not job.get("song_id"):
            return
        for pid in job.get("playlists", []):
            try:
                entries = (await subsonic(SERVICE_AUTH, "getPlaylist", {"id": pid}))["playlist"].get("entry", [])
                if job["song_id"] not in {e["id"] for e in entries}:
                    await subsonic(SERVICE_AUTH, "updatePlaylist", {"playlistId": pid, "songIdToAdd": job["song_id"]})
            except HTTPException as err:
                log.warning("Couldn't add %s to playlist %s: %s", job["title"], pid, err)

    def suggestions(self, pid):
        return self.state["suggestions"].get(pid)

    def stale(self, pid):
        s = self.suggestions(pid)
        made_here = bool(s) and "songs" in s  # by from_library: not what's wanted once there is an AI server, and the other way round
        return not s or made_here == bool(OLLAMA_URL) or time.time() - s["built"] > SUGGEST_EVERY_DAYS * 86400

    def outgrown(self, pid, entries):
        """The playlist has changed a lot since its songs were picked, or most of the picks are used up."""
        s = self.suggestions(pid)
        have = {track_key(e) for e in entries} | self.removed(pid)
        left = sum(track_key(t) not in have for t in s["items"])
        return abs(len(entries) - s.get("songs", 0)) >= max(3, s.get("songs", 0) // 4) or left < min(SUGGEST_COUNT, len(s["items"])) and time.time() - s["built"] > 60

    async def build(self, pid):
        if pid in self.suggesting:
            return
        self.suggesting.add(pid)
        try:
            if not OLLAMA_URL:
                return await self.from_library(pid)
            if not await self.available():
                raise RuntimeError("The AI server isn't reachable right now")
            if not library.updated:
                await library.refresh()
            p = (await subsonic(SERVICE_AUTH, "getPlaylist", {"id": pid}))["playlist"]
            entries = p.get("entry", [])
            description = re.sub(rf"^{OLD_AUTO_COMMENT}\s*·?\s*", "", p.get("comment") or "")
            current = [f"{e.get('artist')} - {e.get('title')}" for e in entries]
            prompt = (f"Playlist: {p['name']}\n" + (f"Description: {description}\n" if description else "")
                      + ("Songs already in it:\n" + "\n".join(current[:60]) if current else "It's empty so far; go by its name.")
                      + f"\n\nSuggest {SUGGEST_COUNT + 6} songs to add.")
            result = await self.ollama(SUGGEST_SYSTEM, prompt, SUGGEST_SCHEMA)
            have = {(key(e.get("title", "")), " ".join(words(e.get("artist", "")))) for e in entries} | self.removed(pid)
            items = []
            for sug in result.get("songs", []):
                if len(items) >= SUGGEST_COUNT:
                    break
                artist, title = sug.get("artist", "").strip(), sug.get("title", "").strip()
                if not artist or not title or (key(title), " ".join(words(artist))) in have:
                    continue
                track = await deezer_lookup(artist, title)
                if not track or (key(track["title"]), " ".join(words(track["artist"]))) in have:
                    continue
                have.add((key(track["title"]), " ".join(words(track["artist"]))))
                items.append(track)
            self.state["suggestions"][pid] = {"built": time.time(), "items": items}
            self.errors.pop(pid, None)
            log.info("Recommendations for %s: %d songs", p["name"], len(items))
        except Exception as err:
            log.warning("Recommendations for playlist %s failed: %s", pid, err)
            self.errors[pid] = {"at": time.time(), "message": str(err)[:200] or err.__class__.__name__}
        finally:
            self.suggesting.discard(pid)
            self.save()

    async def from_library(self, pid):
        """Without an AI server: songs you already have, by the same and similar artists, the best known first."""
        if not library.updated:
            await library.refresh()
        entries = (await subsonic(SERVICE_AUTH, "getPlaylist", {"id": pid}))["playlist"].get("entry", [])
        old = self.suggestions(pid) or {}
        have = {track_key(e) for e in entries} | self.removed(pid)
        shown = {track_key(t) for t in old.get("items", [])[:SUGGEST_COUNT]} if pid in self.again else set()
        self.again.discard(pid)
        items, whole = await library_picks(entries, have, shown) if entries else ([], True)
        built = time.time() - (0 if whole else SUGGEST_EVERY_DAYS * 86400 - 3600)  # picked without the catalogue: again in an hour
        self.state["suggestions"][pid] = {"built": built, "items": items, "empty": not entries, "songs": self.seen.pop(pid, len(entries))}
        self.errors.pop(pid, None)

    async def loop(self):
        """Keep every playlist's recommendations fresh, so they show up straight away."""
        await asyncio.sleep(60)
        while True:
            try:
                playlists = (await subsonic(SERVICE_AUTH, "getPlaylists")).get("playlists", {}).get("playlist", [])
                live = {p["id"] for p in playlists}
                for pid in [k for k in self.state["suggestions"] if k not in live]:
                    self.state["suggestions"].pop(pid)
                for p in playlists:
                    if self.stale(p["id"]):
                        await self.build(p["id"])
            except Exception:
                log.exception("Preparing playlist recommendations failed")
            await asyncio.sleep(900)


playlist_recs = PlaylistRecs()


def main_artist(s):
    """Who a song is filed under: 'Kanye West', not 'Kanye West feat. Rihanna'."""
    by = s.get("displayAlbumArtist") or ""
    return s.get("artist") or "" if name_key(by) in JUNK_ARTISTS else by


def best_copy(songs, length):
    """Of several versions of a song, the one the catalogue means: not the live one or the demo."""
    return min(songs, key=lambda s: (len(clean_title(s.get("title", ""))), abs((s.get("duration") or 0) - (length or 0)) > 8, abs((s.get("duration") or 0) - (length or 0))))


ODD_COPY = r"\b(live|demo|rehearsals?|remix|mix|session|instrumental|acoustic|take|outtake|commentary|interview|intro|skit|karaoke)\b"


async def library_picks(entries, have, shown=(), count=60):
    """Songs from the library that go with these ones, best first, and whether the catalogue answered everything.
    `have` never comes back; `shown` goes to the end."""
    until = time.monotonic() + 25  # with the catalogue away or slow, the library alone will do

    async def within(work, otherwise):
        try:
            return await asyncio.wait_for(work, max(.01, min(8, until - time.monotonic())))
        except (HTTPException, httpx.HTTPError, ValueError, TimeoutError) as err:
            if getattr(err, "status_code", 0) != 404:
                missed.append(err)
            return otherwise

    missed = []

    async def ask(path, limit):
        return (await within(deezer(path, ttl=7 * 86400, limit=limit), {})).get("data", [])

    async def find(name):
        return await within(deezer_artist_id(name), None)

    name_of, songs_by = {}, {}  # the library's artists
    for s in {s["id"]: s for found in library.by_title.values() for s in found if not s.get("guessed")}.values():
        k = name_key(main_artist(s))
        if k not in JUNK_ARTISTS:
            name_of.setdefault(k, main_artist(s))
            songs_by.setdefault(k, []).append(s)
    in_list = collections.Counter(k for e in entries if (k := name_key(main_artist(e))) not in JUNK_ARTISTS)
    seeds = dict(in_list.most_common(8))
    near = sorted(name_of, key=lambda k: -len(songs_by[k]))[:60]
    names = {**{name_key(main_artist(e)): main_artist(e) for e in entries}, **name_of}
    ids, like = {}, {}

    async def look_up(artists):
        ids.update(zip(artists, await asyncio.gather(*(find(names[k]) for k in artists))))
        for k, found in zip(artists, await asyncio.gather(*(ask(f"/artist/{ids[k]}/related", 50) if ids[k] else ask_nothing() for k in artists))):
            like[k] = {name_key(a["name"]): n for n, a in enumerate(found)}

    await look_up(list(seeds))
    # those named as similar first, however few songs of theirs there are, then the ones with the most songs
    asked = list(dict.fromkeys([*seeds, *sorted((k for k in name_of if any(k in like[x] for x in seeds)), key=lambda k: min(like[x].get(k, 99) for x in seeds)), *near]))[:80]
    await look_up([k for k in asked if k not in seeds])

    def alike(a, b):
        if a == b:
            return 1
        direct = max((.8 - .4 * like[x][y] / 50 for x, y in ((a, b), (b, a)) if y in like[x]), default=0)
        both = len(like[a].keys() & like[b].keys()) / (min(len(like[a]), len(like[b])) or 1)
        return max(direct, .7 * both)

    total = sum(seeds.values()) or 1
    score = {k: sum(n / total * alike(k, seed) for seed, n in seeds.items()) for k in asked if k in songs_by}
    artists = [k for k in sorted(score, key=lambda k: -score[k]) if score[k] >= .12][:12]
    tops = await asyncio.gather(*(ask(f"/artist/{ids[k]}/top", 50) if ids[k] else ask_nothing() for k in artists))
    picks, taken = [], set(have)
    for k, top in zip(artists, tops):
        titles = {}
        for s in songs_by[k]:
            titles.setdefault(title_key(s.get("title", "")), []).append(s)
        known = [(best_copy(titles[t], hit.get("duration")), n) for n, hit in enumerate(top) if (t := title_key(hit.get("title", ""))) and t in titles]
        if len(known) < 5:  # not in the catalogue, or only rarities: any of their songs
            rest = [found[0] for t, found in titles.items() if t and track_key(found[0]) not in taken and not re.search(ODD_COPY, found[0].get("title", ""), re.I)]
            known += [(s, 50) for s in random.sample(rest, min(10, len(rest)))]
        for s, n in known:
            # the title as it's written here, and as an artist's song: two artists can have a song of the same name
            mark = track_key(s)
            if mark in taken:
                continue
            taken.add(mark)
            picks.append([score[k] * (1 - n / 80) * random.uniform(.6, 1) * (.2 if mark in shown else 1), k, s])
    picks.sort(key=lambda p: -p[0])
    # not one artist's songs in a row: each further song by the same one counts for less
    out, used = [], collections.Counter()
    while picks and len(out) < count:
        best = max(picks, key=lambda p: p[0] * .75 ** used[p[1]])
        picks.remove(best)
        used[best[1]] += 1
        s = best[2]
        out.append({"title": s.get("title", ""), "artist": s.get("artist", ""), "album": s.get("album", ""), "duration": s.get("duration"),
                    "cover": None, "preview": None, "deezer_id": None, "song_id": s["id"], "album_id": s.get("albumId"), "cover_art": s.get("coverArt")})
    return out, not missed


async def ask_nothing():
    return []


# ---------------------------------------------------------------- recommendations

recs = {"sections": [], "built": 0, "building": False}


async def top_artists(limit=25):
    if LB_USER:
        try:
            r = await http.get(f"{LB}/stats/user/{LB_USER}/artists", params={"range": "all_time", "count": limit})
            if r.status_code == 200:
                names = [a["artist_name"] for a in r.json()["payload"]["artists"]]
                if names:
                    return names
            counts, max_ts = {}, None
            for _ in range(3):
                params = {"count": 1000, **({"max_ts": max_ts} if max_ts else {})}
                r = await http.get(f"{LB}/user/{LB_USER}/listens", params=params)
                listens = r.json().get("payload", {}).get("listens", [])
                for li in listens:
                    name = li["track_metadata"].get("artist_name", "")
                    main_artist = re.split(r"\s+(?:feat\.?|ft\.?|&|,|x)\s+", name, maxsplit=1, flags=re.I)[0]
                    counts[main_artist] = counts.get(main_artist, 0) + 1
                if len(listens) < 1000:
                    break
                max_ts = listens[-1]["listened_at"]
            if counts:
                return [a for a, _ in sorted(counts.items(), key=lambda c: -c[1])[:limit]]
        except (httpx.HTTPError, KeyError, ValueError) as err:
            log.warning("ListenBrainz top artists failed: %s", err)
    data = await subsonic(SERVICE_AUTH, "getArtists")
    artists = [a for idx in data.get("artists", {}).get("index", []) for a in idx.get("artist", [])]
    return [a["name"] for a in sorted(artists, key=lambda a: -(a.get("albumCount") or 0))[:limit]]


async def lb_weekly_playlists():
    if not LB_USER:
        return []
    sections = []
    try:
        r = await http.get(f"{LB}/user/{LB_USER}/playlists/createdfor", params={"count": 4})
        for p in r.json().get("playlists", [])[:2]:
            mbid = p["playlist"]["identifier"].rsplit("/", 1)[-1]
            full = (await http.get(f"{LB}/playlist/{mbid}")).json()["playlist"]
            tracks = []
            for t in full.get("track", [])[:30]:
                found = await deezer_lookup(t.get("creator", ""), t.get("title", ""))
                tracks.append(found or {"title": t.get("title", ""), "artist": t.get("creator", ""),
                                        "album": t.get("album", ""), "duration": (t.get("duration") or 0) // 1000 or None,
                                        "cover": None, "preview": None, "deezer_id": None, "song_id": None})
            sections.append({"kind": "tracks", "title": full.get("title", "From ListenBrainz"),
                             "subtitle": "Made for you by ListenBrainz", "items": tracks})
    except (httpx.HTTPError, KeyError, ValueError) as err:
        log.warning("ListenBrainz playlists failed: %s", err)
    return sections


def similar(a, b):
    import difflib
    a, b = key(a).replace(" ", ""), key(b).replace(" ", "")
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


async def deezer_lookup(artist, title, strict_errors=False):
    """The Deezer track for artist/title, or None if it doesn't seem to exist.
    With strict_errors, a Deezer failure raises instead of looking like "doesn't exist"."""
    for q in (f'artist:"{artist}" track:"{clean_title(title)}"', f"{artist} {clean_title(title)}"):
        try:
            data = await deezer("/search", ttl=86400, q=q, limit=10)
        except HTTPException:
            if strict_errors:
                raise
            return None
        hits = data.get("data", [])
        for t in hits:
            if similar(t["title"], title) and same_artist(t["artist"]["name"], artist):
                return dz_track(t)
        for t in [t for t in hits if key(t["title"]) == key(title)][:2]:  # artist may only be a contributor
            try:
                full = await deezer(f"/track/{t['id']}", ttl=86400)
            except HTTPException:
                continue
            if any(same_artist(c.get("name", ""), artist) for c in full.get("contributors", [])):
                return dz_track(t)
    return None


async def build_recommendations():
    if recs["building"] or not SERVICE_AUTH:
        return
    recs["building"] = True
    try:
        if not library.updated:
            await library.refresh()
        sections = []
        top = await top_artists()
        ids = {}
        for name in top[:25]:
            try:
                ids[name] = await deezer_artist_id(name)
            except HTTPException:
                pass
        ids = {n: i for n, i in ids.items() if i}
        rng = random.Random(time.strftime("%Y-%j"))  # new picks each day, stable within a day

        related_count, related_info = {}, {}
        for name in list(ids)[:12]:
            try:
                for a in (await deezer(f"/artist/{ids[name]}/related", ttl=86400, limit=15)).get("data", []):
                    if library.has_artist(a["name"]) or a["name"] in ids:
                        continue
                    related_count[a["id"]] = related_count.get(a["id"], 0) + 1
                    related_info[a["id"]] = dz_artist(a)
            except HTTPException:
                pass

        seeds = rng.sample(list(ids)[:10], min(3, len(ids)))
        for seed in seeds:
            try:
                related = (await deezer(f"/artist/{ids[seed]}/related", ttl=86400, limit=12)).get("data", [])
            except HTTPException:
                continue
            related = [a for a in related if not library.has_artist(a["name"])][:8]
            tracks = []
            for a in related:
                try:
                    top_tracks = (await deezer(f"/artist/{a['id']}/top", ttl=86400, limit=3)).get("data", [])
                except HTTPException:
                    continue
                tracks += [dz_track(t) for t in top_tracks[:2]]
            rng.shuffle(tracks)
            if tracks:
                sections.append({"kind": "tracks", "title": f"Because you like {seed}",
                                 "subtitle": "Popular songs from similar artists", "items": tracks[:14]})

        new = []
        cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - 120 * 86400))
        for name, artist_id in list(ids.items())[:25]:
            try:
                albums = (await deezer(f"/artist/{artist_id}/albums", ttl=43200, limit=8)).get("data", [])
            except HTTPException:
                continue
            new += [dz_album(a, {"name": name, "id": artist_id}) for a in albums if (a.get("release_date") or "") >= cutoff]
        new.sort(key=lambda a: a["release_date"] or "", reverse=True)
        if new:
            sections.append({"kind": "albums", "title": "New from artists you like",
                             "subtitle": "Released in the last few months", "items": new[:18]})

        artists = sorted(related_info.values(), key=lambda a: (-related_count[a["deezer_id"]], -(a.get("fans") or 0)))
        if artists:
            sections.append({"kind": "artists", "title": "Artists you might like",
                             "subtitle": "Similar to what you listen to", "items": artists[:16]})

        weekly = await lb_weekly_playlists()
        sections += weekly
        recs["for_you"] = await build_for_you(ids, rng, weekly)

        try:
            chart = (await deezer("/chart/0/tracks", ttl=21600, limit=20)).get("data", [])
            sections.append({"kind": "tracks", "title": "Popular right now", "subtitle": "Deezer chart",
                             "items": [dz_track(t) for t in chart]})
        except HTTPException:
            pass

        recs.update(sections=sections, built=time.time())
        save_json("recommendations.json", {"sections": sections, "built": recs["built"], "for_you": recs.get("for_you", [])})
        log.info("Recommendations built: %s", [s["title"] for s in sections])
    except Exception:
        log.exception("Building recommendations failed")
    finally:
        recs["building"] = False


FOR_YOU_COUNT = 60
for_you = {"added": []}  # songs you added from the Recommended page, newest last


def title_key(title):
    return key(title) or (title or "").casefold().strip()


def track_key(t):
    return title_key(t.get("title", "")), name_key(t.get("artist", ""))


async def build_for_you(ids, rng, weekly):
    """One long list of songs picked for you: similar artists, songs you're missing from artists
    you play a lot, and ListenBrainz's weekly picks, mixed together."""
    similar_tracks, missing, lb = [], [], []
    seeds = rng.sample(list(ids)[:15], min(8, len(ids)))
    for seed in seeds:
        try:
            related = (await deezer(f"/artist/{ids[seed]}/related", ttl=86400, limit=12)).get("data", [])
        except HTTPException:
            continue
        related = [a for a in related if not library.has_artist(a["name"])]
        for a in rng.sample(related, min(4, len(related))):
            try:
                top_tracks = (await deezer(f"/artist/{a['id']}/top", ttl=86400, limit=4)).get("data", [])
            except HTTPException:
                continue
            similar_tracks += [dz_track(t) for t in rng.sample(top_tracks, min(2, len(top_tracks)))]
    for name in list(ids)[:12]:
        try:
            top_tracks = (await deezer(f"/artist/{ids[name]}/top", ttl=86400, limit=15)).get("data", [])
        except HTTPException:
            continue
        missing += [dz_track(t) for t in top_tracks if not library.song(t["artist"]["name"], t["title"])][:2]
    for s in weekly:
        lb += [t for t in s["items"] if t.get("deezer_id")]
    for lst in (similar_tracks, missing, lb):
        rng.shuffle(lst)
    added = {track_key(a["track"]) for a in for_you["added"]} | {track_key({"title": t, "artist": a}) for t, a in for_you.get("dismissed", [])}
    out, seen = [], set()
    for group in zip_longest(similar_tracks, missing, lb):  # take turns so no one source fills the page
        for t in group:
            if not t or track_key(t) in seen or track_key(t) in added or library.song(t["artist"], t["title"]):
                continue
            seen.add(track_key(t))
            out.append(t)
    return out[:FOR_YOU_COUNT]


def for_you_status(a):
    """Where a song you added has got to: downloading, being sorted, or in which playlists."""
    t = dict(a["track"])
    sid = a.get("song_id") or (library.song(t["artist"], t["title"]) or {}).get("id")
    job = next((j for j in reversed(downloads.jobs) if j["kind"] == "track"
                and (j["created"] >= a["at"] - 5 or j["status"] not in ("done", "failed"))
                and key(j["title"]) == key(t["title"]) and same_artist(j["artist"], t["artist"])), None)
    if not sid and job and job["status"] == "done":
        sid = job.get("song_id")
    if sid and not a.get("song_id"):
        a["song_id"] = sid
        save_json("for_you.json", for_you)
    t.update(song_id=sid, playlists=[], added_at=a["at"])
    if sid:
        t["status"] = "added"
    elif job and job["status"] != "failed":
        t.update(status="downloading", job={k: job[k] for k in ("id", "status", "progress", "message")})
    else:
        t.update(status="failed", message=job["message"] if job else "The download was removed")
    return t


ALT_WORDS = r"live|demo|acoustic|unplugged|remix|re-?mix|mix|instrumental|karaoke|session|rehearsal|take \d+|edit|version|sped up|slowed|reprise|a cappella|acapella|nightcore"
VERSION_WORDS = rf"{ALT_WORDS}|{VERSION_NOISE}|remaster\w*|original|clean|soundtrack|bonus|mono|stereo"
COMPILATION_RE = re.compile(r"greatest hits|best of|very best|\bhits\b|collection|anthology|essentials|soundtrack|motion picture"
                            r"|compilation|\bnow that|\bnu rock\b|\bgold\b", re.I)
LOSSLESS = {"flac", "alac", "wav", "aiff", "ape", "wv"}
TRASH = MUSIC_ROOT.parent / ".home-music-trash"


def base_title(title):
    """'Song (Live at X, 1969)' / 'Song - 2011 Remaster' -> 'song'. Brackets that aren't about the version stay,
    and so do remixes: someone else's remix is its own song."""
    remix = re.findall(r"[\(\[]([^\)\]]*\b(?:re-?mix|rmx|bootleg)\b[^\)\]]*)[\)\]]|\s[-–]\s(.*\b(?:re-?mix|rmx|bootleg)\b.*)$", title or "", re.I)
    t = re.sub(rf"\s*[\(\[][^\)\]]*\b({VERSION_WORDS})\b[^\)\]]*[\)\]]", "", title or "", flags=re.I)
    t = re.sub(rf"\s+[-–]\s+[^-–]*\b({VERSION_WORDS})\b.*$", "", t, flags=re.I)
    t += " " + " ".join(a or b for a, b in remix)
    return " ".join(words(t)) or " ".join(words(title))


def version_rank(s):
    """Higher is better: a proper studio recording, remastered if there is one, from a real album, best quality."""
    title, album = s.get("title", ""), s.get("album", "")
    extra = " ".join(re.findall(r"[\(\[]([^\)\]]*)[\)\]]", title)) + " " + " ".join(re.findall(r"\s[-–]\s(.*)$", title))
    extra_wo_remaster = re.sub(r"remaster\w*|original (album )?(mix|version)|album version|explicit|\d{4}", "", extra, flags=re.I)
    alternate = bool(re.search(rf"\b({ALT_WORDS})\b", extra_wo_remaster, re.I)) or bool(re.search(r"\blive\b", album, re.I))
    remaster = bool(re.search(r"remaster", f"{title} {album}", re.I))
    compilation = bool(s.get("compilation")) or bool(COMPILATION_RE.search(album))
    return (not alternate, remaster, not compilation, (s.get("suffix") or "").lower() in LOSSLESS,
            not s.get("path", "").startswith("Explo/"),
            -(s.get("discNumber") or 1), -(s.get("trackNumber") or 99), s.get("bitRate") or 0)


class Dedupe:
    """Keeps one version of each song: the remaster if there is one, never live/demo/remix takes when
    the real recording is there. The others are moved to a trash folder (kept 14 days) outside the library."""

    def __init__(self):
        self.log = []
        self.running = False
        self.last_run = 0
        self.token = None

    def load(self):
        saved = load_json("dedupe.json", {})
        self.log, self.last_run = saved.get("log", []), saved.get("last_run", 0)

    def save(self):
        save_json("dedupe.json", {"log": self.log[-300:], "last_run": self.last_run})

    async def native(self, path, **params):
        """Navidrome's own API (it has the real file paths)."""
        for _ in range(2):
            if not self.token:
                r = await http.post(f"{NAVIDROME_URL}/auth/login", json={"username": NAVIDROME_USER, "password": NAVIDROME_PASSWORD})
                self.token = r.json()["token"]
            r = await http.get(f"{NAVIDROME_URL}{path}", params=params, headers={"x-nd-authorization": f"Bearer {self.token}"})
            if r.status_code != 401:
                r.raise_for_status()
                return r.json()
            self.token = None
        raise HTTPException(502, "Couldn't sign in to Navidrome")

    async def pages(self):
        start = 0
        while True:
            page = await self.native("/api/song", _start=start, _end=start + 500, _sort="id")
            yield page
            if len(page) < 500:
                return
            start += 500

    async def all_songs(self):
        return [s async for page in self.pages() for s in page]

    async def find(self):
        groups = {}
        for s in await self.all_songs():
            if s.get("missing"):
                continue
            artist = " ".join(words(s.get("albumArtist") or s.get("artist") or ""))
            artist = artist[4:] if artist.startswith("the ") else artist
            groups.setdefault((artist, base_title(s.get("title", ""))), []).append(s)
        plans = []
        for (_, title), versions in groups.items():
            if len(versions) < 2 or not title:
                continue
            versions.sort(key=version_rank, reverse=True)
            keep = versions[0]
            drop = [v for v in versions[1:] if v["path"] != keep["path"]]
            if drop:
                plans.append((keep, drop))
        return plans

    @staticmethod
    def describe(s):
        return {"id": s["id"], "title": s.get("title", ""), "artist": s.get("artist", ""), "album": s.get("album", ""),
                "format": (s.get("suffix") or "").upper(), "size": s.get("size") or 0, "path": s.get("path", "")}

    async def swap_in_playlists(self, replace):
        for p in (await subsonic(SERVICE_AUTH, "getPlaylists")).get("playlists", {}).get("playlist", []):
            entries = (await subsonic(SERVICE_AUTH, "getPlaylist", {"id": p["id"]}))["playlist"].get("entry", [])
            idx = [i for i, e in enumerate(entries) if e["id"] in replace]
            if not idx:
                continue
            have = {e["id"] for e in entries}
            add = list(dict.fromkeys(replace[entries[i]["id"]] for i in idx if replace[entries[i]["id"]] not in have))
            await subsonic(SERVICE_AUTH, "updatePlaylist", {"playlistId": p["id"], "songIndexToRemove": idx, "songIdToAdd": add})

    def trash(self, rel):
        src = MUSIC_ROOT / rel
        if not src.is_file():
            return False
        dst = TRASH / time.strftime("%Y-%m-%d") / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, dst)
        folder = src.parent
        while folder != MUSIC_ROOT and folder.is_dir() and not any(f.suffix.lower() in AUDIO_EXTS for f in folder.rglob("*")):
            for f in list(folder.rglob("*")):  # covers, .nfo etc. left behind with no music
                if f.is_file():
                    keep = TRASH / time.strftime("%Y-%m-%d") / f.relative_to(MUSIC_ROOT)
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(f, keep)
            shutil.rmtree(folder, ignore_errors=True)
            folder = folder.parent
        return True

    def empty_trash(self):
        if not TRASH.is_dir():
            return
        for day in TRASH.iterdir():
            try:
                if time.time() - time.mktime(time.strptime(day.name, "%Y-%m-%d")) > 14 * 86400:
                    shutil.rmtree(day, ignore_errors=True)
            except ValueError:
                pass

    async def run(self):
        if self.running or not SERVICE_AUTH:
            return 0
        self.running = True
        removed = 0
        try:
            plans = await self.find()
            replace = {d["id"]: keep["id"] for keep, drop in plans for d in drop}
            if not plans:
                return 0
            await self.swap_in_playlists(replace)
            starred = {s["id"] for s in (await subsonic(SERVICE_AUTH, "getStarred2")).get("starred2", {}).get("song", [])}
            for keep, drop in plans:
                gone = []
                for d in drop:
                    if await asyncio.to_thread(self.trash, d["path"]):
                        gone.append(self.describe(d))
                if not gone:
                    continue
                removed += len(gone)
                if any(g["id"] in starred for g in gone) and keep["id"] not in starred:
                    await subsonic(SERVICE_AUTH, "star", {"id": keep["id"]})
                self.log.append({"at": time.time(), "kept": self.describe(keep), "removed": gone})
                log.info("Duplicates: kept %s – %s (%s), removed %s", keep.get("artist"), keep.get("title"), keep.get("album"),
                         [f"{g['title']} ({g['album']}, {g['format']})" for g in gone])
            for j in downloads.jobs:  # downloads and Recommended picks now point at the version that was kept
                if j.get("song_id") in replace:
                    j["song_id"] = replace[j["song_id"]]
            for a in for_you["added"]:
                if a.get("song_id") in replace:
                    a["song_id"] = replace[a["song_id"]]
            downloads.save()
            save_json("for_you.json", for_you)
            if removed:
                await scan_library()
                storage_cache["at"] = 0
            return removed
        finally:
            self.last_run = time.time()
            self.save()
            self.running = False
            await asyncio.to_thread(self.empty_trash)


dedupe = Dedupe()


async def dedupe_loop():
    """Shortly after downloads finish (and once a day anyway), drop duplicate versions."""
    await asyncio.sleep(600)
    seen = None
    while True:
        done = sum(1 for j in downloads.jobs if j["status"] == "done")
        idle = not any(j["status"] not in ("done", "failed") for j in downloads.jobs)
        if idle and ((seen is not None and done != seen) or time.time() - dedupe.last_run > 86400):
            try:
                await dedupe.run()
                seen = done
            except Exception:
                log.exception("Removing duplicates failed")
        elif seen is None:
            seen = done
        await asyncio.sleep(300)


async def background():
    await asyncio.sleep(2)
    try:
        if DOWNLOADS:
            await retag_existing()
    except Exception:
        log.exception("Retagging old downloads failed")
    while True:
        try:
            await library.refresh()
            if time.time() - recs["built"] > 6 * 3600:
                await build_recommendations()
        except Exception:
            log.exception("Background refresh failed")
        await asyncio.sleep(600)


# ---------------------------------------------------------------- lyrics (LRCLIB)

LRCLIB = "https://lrclib.net/api"
LYRICS_RETRY_DAYS = 30


async def lrclib_find(artist, title, album="", duration=None):
    params = {"artist_name": artist, "track_name": clean_title(title)}
    if album and duration:
        r = await http.get(f"{LRCLIB}/get", params={**params, "album_name": album, "duration": round(duration)})
        if r.status_code == 200 and (r.json().get("syncedLyrics") or r.json().get("plainLyrics")):
            return r.json()
    r = await http.get(f"{LRCLIB}/search", params=params)
    if r.status_code != 200:
        return None
    hits = [h for h in r.json() if (h.get("syncedLyrics") or h.get("plainLyrics")) and not h.get("instrumental")]
    if duration:
        hits = [h for h in hits if abs((h.get("duration") or 0) - duration) <= 5]
    hits.sort(key=lambda h: (not h.get("syncedLyrics"), abs((h.get("duration") or 0) - (duration or 0))))
    return hits[0] if hits else None


def parse_lrc(text):
    lines = []
    for raw in text.splitlines():
        stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", raw)
        value = re.sub(r"\[[^\]]*\]", "", raw).strip()
        lines += [{"start": int((int(m) * 60 + float(sec)) * 1000), "value": value} for m, sec in stamps]
    return sorted(lines, key=lambda l: l["start"])


def audio_info(path):
    import mutagen
    try:
        f = mutagen.File(path, easy=True)
    except Exception:
        return None
    if not f or not f.tags:
        return None
    tag = lambda k: (f.tags.get(k) or [""])[0]
    return {"artist": tag("artist"), "title": tag("title"), "album": tag("album"),
            "duration": getattr(f.info, "length", None)}


def songs_without_lyrics(tried):
    cutoff = time.time() - LYRICS_RETRY_DAYS * 86400
    for path in MUSIC_ROOT.rglob("*"):
        if path.suffix.lstrip(".").casefold() not in AUDIO or not path.is_file():
            continue
        if path.with_suffix(".lrc").exists() or path.with_suffix(".txt").exists():
            continue
        if tried.get(str(path), 0) > cutoff:
            continue
        yield path


async def fetch_missing_lyrics():
    tried = load_json("lyrics_tried.json", {})
    found = 0
    for path in await asyncio.to_thread(lambda: list(songs_without_lyrics(tried))):
        info = await asyncio.to_thread(audio_info, path)
        if not info or not info["artist"] or not info["title"]:
            tried[str(path)] = time.time()
            continue
        try:
            hit = await lrclib_find(info["artist"], info["title"], info["album"], info["duration"])
        except httpx.HTTPError as err:
            log.info("LRCLIB lookup failed: %s", err)
            break
        if hit:
            text, ext = (hit["syncedLyrics"], ".lrc") if hit.get("syncedLyrics") else (hit["plainLyrics"], ".txt")
            await asyncio.to_thread(path.with_suffix(ext).write_text, text, "utf-8")
            found += 1
        else:
            tried[str(path)] = time.time()
        await asyncio.sleep(0.3)
    save_json("lyrics_tried.json", tried)
    if found:
        log.info("Saved lyrics for %d songs", found)
        await scan_library()


async def lyrics_loop():
    await asyncio.sleep(60)
    while True:
        try:
            await fetch_missing_lyrics()
        except Exception:
            log.exception("Fetching lyrics failed")
        await asyncio.sleep(600)


# ---------------------------------------------------------------- adding and removing music (UPLOADS=on)

PARTS = DATA / "uploads"  # files on their way in, on the server's own disk
# In the music folder. The engine ignores names that start with a dot. This one also proves that the folder is the
# real one: a network drive that has dropped off leaves an empty folder without it.
HIDDEN = MUSIC_ROOT / ".home-music"
COMING, REMOVED = HIDDEN / "coming", HIDDEN / "removed"
KEEP_REMOVED_DAYS = 30
MAX_SONG, MAX_PICTURE = 2 * 2**30, 20 * 2**20
DEMUXERS = {".mp3": "mp3", ".aac": "aac", ".flac": "flac", ".ogg": "ogg", ".opus": "ogg", ".wav": "wav", ".aiff": "aiff", ".m4a": "mov"}
VARIOUS = "Various Artists"
NO_DRIVE = "The music drive isn't connected right now"


class Skip(Exception):
    """This file can't be added, and trying again won't help."""


def tidy_name(name, fallback="Unknown"):
    """One safe part of a path, from a tag or a file name that may hold anything."""
    name = "".join("_" if c in '\\/:*?"<>|' else " " if unicodedata.category(c)[0] in "CZ" else c for c in unicodedata.normalize("NFC", name or ""))
    name = " ".join(name.split()).strip(" .").encode()[:150].decode("utf-8", "ignore").strip(" .")  # drives allow 255 bytes
    return name or fallback


def what_is(path):
    """The right ending for a music file or a picture, going by what is in it and not by its name."""
    from mutagen.mp3 import HeaderNotFoundError, MPEGInfo
    with open(path, "rb") as f:
        head, at = f.read(64), 0
        while head[:3] == b"ID3" and len(head) > 9:  # tags in front of the music
            at += 10 + sum((b & 127) << s for b, s in zip(head[6:10], (21, 14, 7, 0))) + (10 if head[5] & 16 else 0)
            f.seek(at)
            head = f.read(64)
        if head[:4] == b"fLaC":
            return ".flac"
        if head[:4] == b"OggS":
            return ".opus" if b"OpusHead" in head else ".ogg"
        if head[:4] == b"RIFF" and head[8:12] in (b"WAVE", b"WEBP"):
            return ".wav" if head[8:12] == b"WAVE" else ".webp"
        if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
            return ".aiff"
        if head[4:8] == b"ftyp":
            return ".m4a"
        if head[:3] == b"\xff\xd8\xff":
            return ".jpg"
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return ".png"
        if len(head) > 1 and head[0] == 0xFF and head[1] & 0xF6 == 0xF0:
            return ".aac"
        try:
            f.seek(at)
            if not MPEGInfo(f, at).sketchy:
                return ".mp3"
        except HeaderNotFoundError:
            pass
    raise Skip("It isn't a music file, whatever its name says")


def look_inside(path, ext):
    """The tags of a song, how long it is and its codec, or Skip if it can't be played."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", DEMUXERS[ext], "-of", "json", "-show_entries",
                            "format=duration:format_tags:stream=codec_type,codec_name,codec_tag_string:stream_disposition=attached_pic:stream_tags",
                            f"file:{path}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        found = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except (subprocess.TimeoutExpired, ValueError):
        found = {}
    streams = found.get("streams", [])
    if any(s.get("codec_tag_string") in ("drms", "drmi") for s in streams):
        raise Skip("It's protected by iTunes, so it only plays in Apple's own apps")
    sound = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic") for s in streams):
        raise Skip("It's a video")
    try:
        long = float(found["format"]["duration"])
    except (KeyError, ValueError):
        long = 0
    if not sound or sound.get("codec_name", "unknown") in ("unknown", "none") or long <= 0:
        raise Skip("It's damaged, or there's no music in it")
    return {k.lower().replace(" ", "").replace("_", ""): " ".join(v.split()) for k, v in
            {**sound.get("tags", {}), **found["format"].get("tags", {})}.items()}, long, sound["codec_name"]


def album_artist(tags, artist):
    return tags.get("albumartist") or (VARIOUS if tags.get("compilation", tags.get("tcmp")) == "1" else
                                       re.split(r"\s+(?:feat\.?|ft\.?|featuring)\s|\s*;", artist, flags=re.I)[0])


def place_for(tags, path, ext):
    """Artist/Album/NN Title.ext, and which tags were missing and came from the folder and file names instead."""
    *folders, name = [p for p in path.replace("\\", "/").split("/") if p.strip(" .")] or ["Unknown"]
    m = re.fullmatch(r"(?:cd|dis[ck])[\s._-]*0?(\d{1,2})(?:\D.*)?", folders[-1].strip(), re.I) if len(folders) > 1 else None
    disc = m[1] if m else ""  # Artist/Album/CD2/Song
    folders = folders[:-1] if m else folders
    title, number = os.path.splitext(name)[0].strip(), ""
    # "1-02 Song", "02. Song", "02 Song", but "7 Rings" and "50 Cent - Song" are names
    m = re.match(r"(?:\d-(?=\d))?(\d{1,3}(?=\s*[.\-_])|0\d(?=\s)|\d\d(?=\s)(?!.*\s-\s))[\s.\-_]+(\S.*)$", title)
    if m:
        number, title = m.groups()
    artist = folders[-2] if len(folders) > 1 else ""
    m = re.match(r"(.+?)\s+-\s+(.+)$", title)
    if m and (not artist or key(m[1]) == key(artist)):
        artist, title = m.groups()
    guess = {"title": title, "artist": artist, "album": folders[-1] if folders else "", "tracknumber": number.lstrip("0"), "discnumber": disc}
    have = {"title": tags.get("title"), "artist": tags.get("artist") or tags.get("albumartist"), "album": tags.get("album"),
            "tracknumber": tags.get("track") or tags.get("tracknumber"), "discnumber": tags.get("disc") or tags.get("discnumber")}
    use = {k: have[k] or guess[k] for k in guess}
    by = album_artist(tags, use["artist"])
    number, disc = (re.match(r"0*([1-9]\d{0,2})(?!\d)", v or "") for v in (use["tracknumber"], use["discnumber"]))
    front = (f"{disc[1]}-" if number and disc and int(disc[1]) > 1 else "") + (f"{int(number[1]):02d} " if number else "")
    return (Path(tidy_name(by, "Unknown Artist")) / tidy_name(use["album"], "Unknown Album"), front + tidy_name(use["title"]) + ext,
            {k: v for k, v in guess.items() if v and not have[k]}, use)


def add_tags(path, meta):
    """Writes the missing tags, because the engine goes by tags and not by folders."""
    import mutagen
    from mutagen import id3
    if path.suffix not in (".wav", ".aiff", ".aac"):
        return tag_file(path, meta)
    if path.suffix == ".aac":  # has no tags of its own, but players skip the ones an mp3 has in front
        try:
            tags = id3.ID3(path)
        except id3.ID3NoHeaderError:
            tags = id3.ID3()
    else:
        f = mutagen.File(path)
        if f.tags is None:
            f.add_tags()
        tags = f.tags
    for k, frame in (("title", id3.TIT2), ("artist", id3.TPE1), ("album", id3.TALB), ("albumartist", id3.TPE2), ("tracknumber", id3.TRCK), ("discnumber", id3.TPOS)):
        if meta.get(k):
            tags.add(frame(encoding=3, text=[meta[k]]))
    tags.save(path)


def fingerprint(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def free_name(src, path):
    """`path` in the music folder, with a number behind it if another file has that name, and whether this very file is
    there already."""
    first, n = path, 1
    while (MUSIC_ROOT / path).exists():
        old = MUSIC_ROOT / path
        if old.stat().st_size == src.stat().st_size and fingerprint(old) == fingerprint(src):
            return path, True
        n += 1
        path = first.with_name(f"{first.stem} ({n}){first.suffix}")
    return path, False


# The same recording can hide behind another file, bit rate, name or album. Names and lengths only say which songs are
# worth comparing; the sound decides. If that can't be told, both stay: having a song twice is better than losing one.
# These words mean another version, which can be too close to tell by the sound, so songs that differ in them both stay.
ALBUM_VERSIONS = (r"remaster|remix|mono|stereo|instrumental|karaoke|a ?cap+ell?a|edit|clean|explicit|censored|extended|dub|"
                  r"live|demo|acoustic|unplugged|session|alternat(?:iv)?e|alt|outtake|rehearsal|re-?record(?:ing)?")
VERSIONS = ALBUM_VERSIONS + r"|rmx|mix|backing|radio|single|take|(?<!album )(?<!original )version"
NO_NAME = r"(?:audio)?track\d*|untitled\d*|unknown(?:title|track)?\d*|"
SILENCE = 627964279  # what Chromaprint makes of it
EDGE = 24  # numbers in a fingerprint that still hear the music before a silence: 3 seconds
STEP = 1365  # samples between two of those numbers, at 11025 a second
STARTS = 3
MAX_SOUND = 200_000_000  # what a song may take on the server's disk while it's listened to: two and a half hours


class Song(NamedTuple):
    """A song in the library, as far as finding the same one again needs it."""
    path: str
    title: str
    artist: str
    by: str
    album: str
    length: float
    base: str  # its bare title
    versions: str
    loose: bool  # the artist isn't in the tags
    vague: bool  # there's no name to go by
    id: str = ""
    size: int = 0


def bare(text):
    """Only the letters and digits, of any alphabet."""
    return "".join(c for c in unicodedata.normalize("NFKD", (text or "").replace("&", " and ")).casefold() if c.isalnum())


def as_song(path, title, artist, by, album, length, tagged=True, clean=False, **more):
    unknown = bare(artist) in ("", "unknown", "unknownartist")
    short = re.sub(r"[(\[{][^)\]}]*[)\]}]", " ", title)
    short = re.sub(r"\s[-–—]\s.*$|\s(?:feat|ft|featuring)\b.*$", "", short, flags=re.I)
    short = re.sub(r"\b(?:pt|part)s?\b\.?\s*(?:\d+|[ivx]+)\b(?:\s*[&-]\s*(?:\d+|[ivx]+)\b)?", " ", short, flags=re.I)  # the sound tells parts apart
    base = bare(short) or bare(title)
    versions = ["clean"] * clean + [v for words, text in ((VERSIONS, title), (ALBUM_VERSIONS, album)) for v in re.findall(rf"\b({words})(?:e?d|e?s)?\b", text, re.I)]
    versions = {bare(v) for v in versions}
    versions -= {"version"} if len(versions) > 1 else set()  # "Live Version" is "Live"
    return Song(path, title, artist, by, album, length, base, " ".join(sorted(versions)), unknown or not tagged,
                bool(re.fullmatch(NO_NAME, base)) or not tagged and (unknown or base.isdigit()), **more)


def from_engine(s):
    path, title, artist, album = s["path"], s.get("title") or "", s.get("artist") or "", s.get("album") or ""
    tagged = bare(artist) not in ("", "unknownartist")
    if not tagged:  # the engine shows a file name as the title then
        use = place_for({"title": "" if title == Path(path).stem else title, "album": "" if album == "[Unknown Album]" else album}, path, "")[3]
        title, artist, album = use["title"], use["artist"], use["album"]
    return as_song(path, title, artist, s.get("albumArtist") or "", album, s.get("duration") or 0, tagged, s.get("explicitStatus") == "c", id=s["id"], size=s.get("size") or 0)


def singers(song):
    names = re.split(r"[,;/&•]|\b(?:and|feat|ft|featuring|with|x)\b", f"{song.artist};{song.by}", flags=re.I)
    return {bare(re.sub(r"^\s*the\s", "", n, flags=re.I)) for n in names} - {"", "variousartists"}


def listen(path):
    """The Chromaprint fingerprint of a whole song: eight 32-bit numbers a second, that hardly change with the kind of file.
    They do change when the song starts between two of them, so there are three, each starting a third of a step later.
    Empty if it can't be told."""
    try:
        with tempfile.TemporaryFile(dir=PARTS, buffering=0) as sound:
            r = subprocess.run(["nice", "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", DEMUXERS[what_is(path)], "-i", f"file:{path}",
                                "-map", "0:a:0", "-ac", "1", "-ar", "11025", "-f", "s16le", "-fs", str(MAX_SOUND), "-"],
                               stdout=sound, stderr=subprocess.PIPE, timeout=180)
            if r.returncode or b"demuxing" in r.stderr or sound.tell() >= MAX_SOUND:  # it goes on without an error when the drive drops off
                return b""
            prints = []
            for n in range(STARTS):
                sound.seek(2 * (n * STEP // STARTS))
                r = subprocess.run(["nice", "fpcalc", "-raw", "-plain", "-length", "0", "-format", "s16le", "-rate", "11025", "-channels", "1", "-"],
                                   stdin=sound, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=180, check=True)
                prints.append(array.array("I", map(int, r.stdout.split(b","))))
        long = min(map(len, prints))
        return b"".join(p[:long].tobytes() for p in prints)
    except (Skip, KeyError, ValueError, OverflowError, OSError, subprocess.SubprocessError):
        return b""


def same_sound(a, b):
    """Whether two fingerprints are of one recording. In the made-up music of test/tunes.py, files of the same one differ in
    0 to 2.5% of the bits, another take in 14% or more, and one with only the singing left out in 5% or more. Each second and
    a half has to match too, and little but silence may be left over at the ends."""
    def off(x, y):
        return (int.from_bytes(x, "little") ^ int.from_bytes(y, "little")).bit_count() / (len(x) * 8 or 1)
    long, b = len(a) // STARTS, b[:len(b) // STARTS]
    starts = [a[n * long:(n + 1) * long] for n in range(STARTS)]
    if any(len(set(memoryview(x).cast("I"))) < max(80, len(x) // 16) for x in (starts[0], b)):
        return False  # under 13 seconds, or a steady tone, which many songs could look like
    tries = []
    for n, a in enumerate(starts):
        for shift in range(-64, 65):
            i, j = 4 * max(0, shift), 4 * max(0, -shift)
            long = min(len(a) - i, len(b) - j)
            if long >= 320:
                tries.append((off(a[i:i + long], b[j:j + long]), n, i, j, long))
    if not tries:
        return False
    all_of_it, n, i, j, long = min(tries)
    a = starts[n]
    rest = (a[:i], b[:j], a[i + long:], b[j + long:])
    return (all_of_it <= .04 and all(off(a[i + k:i + k + 48], b[j + k:j + k + 48]) <= .08 for k in range(0, long - 47, 16))
            and all(sum(n != SILENCE for n in memoryview(x).cast("I")) <= EDGE for x in rest))


class Uploads:
    """Takes songs from the page in pieces, files them by their tags, and keeps removed ones for 30 days."""

    def __init__(self):
        self.sums = {}  # fingerprint of what was sent -> where it went
        self.removed = {}
        self.moves = {}  # where songs went that were filed as one album afterwards
        self.marked = False
        self.jobs, self.turn = {}, {}
        self.filing, self.scanning = asyncio.Lock(), asyncio.Lock()
        self.changed, self.touched, self.tidied = False, 0, 0
        self.known, self.names, self.vague, self.fresh = {}, {}, set(), {}  # the library, to find a song in it again
        self.stale, self.learning, self.listening = True, asyncio.Lock(), asyncio.Semaphore(2)
        self.doubles = {"running": False, "done": 0, "total": 0, "missed": 0, "at": 0, "groups": []}

    def load(self):
        PARTS.mkdir(parents=True, exist_ok=True)
        saved = load_json("uploads.json", {})
        with closing(self.prints()) as db:
            db.execute("create table if not exists sounds (path text primary key, size integer, changed integer, print blob)")
        self.sums, self.removed, self.marked = saved.get("sums", {}), saved.get("removed", {}), saved.get("marked", False)

    def save(self):
        save_json("uploads.json", {"sums": self.sums, "removed": self.removed, "marked": self.marked})

    async def ready(self):
        """Whether the music folder is really there. The first time it may well be empty: then it gets its mark."""
        def look(known):
            try:
                if HIDDEN.is_dir():
                    return True
                if known is None or (self.marked if not known else not any((MUSIC_ROOT / s["path"]).is_file() for s in known)):
                    return False
                HIDDEN.mkdir()
                return True
            except OSError as err:
                log.warning("The music folder can't be used: %s", err)
                return False
        if await asyncio.to_thread(look, None):
            return True
        if not await asyncio.to_thread(look, await dedupe.native("/api/song", _start=0, _end=20, _sort="random")):
            return False
        self.marked = True
        self.save()
        return True

    async def need_drive(self):
        if MUSIC_MISSING or not await self.ready():
            raise HTTPException(503, NO_DRIVE)

    def have(self, uid):
        part = PARTS / uid
        return part.stat().st_size if part.exists() else 0

    def need_room(self, size):
        if size > MAX_SONG:
            raise HTTPException(413, "It's too big: one song can be 2 GB at most")
        if shutil.disk_usage(PARTS).free - size < UPLOAD_SPARE:
            raise HTTPException(507, "The server is nearly full, so it isn't taking more music")

    def filed(self, uid):
        """Whether this file is complete and being put away, or was."""
        job = self.jobs.get(uid)
        return bool(job) and not (job.done() and job.exception())

    def state(self, uid, size):
        """How much of a file has arrived, so sending can go on from there."""
        self.touched = time.time()
        if self.filed(uid):
            return size
        self.need_room(size - self.have(uid))
        return min(self.have(uid), size)

    async def receive(self, uid, at, size, stream):
        """Adds one piece. After a dropped connection the same piece may come again while the first try still hangs:
        only the newest try may write."""
        have = self.have(uid)
        self.need_room(size - at)
        if self.filed(uid) or not 0 <= at <= have:  # a piece may come late, when its file is already being put away
            raise HTTPException(409, "Upload lost its place")
        turn = self.turn[uid] = object()
        try:
            with open(PARTS / uid, "r+b" if have else "wb", buffering=0) as f:
                f.truncate(at)
                f.seek(at)
                async for block in stream:
                    if self.turn.get(uid) is not turn or at + len(block) > size:
                        raise HTTPException(409, "Upload lost its place")
                    if f.write(block) != len(block):
                        raise HTTPException(507, "The server is nearly full, so it isn't taking more music")
                    at += len(block)
                    self.touched = time.time()
        except ClientDisconnect:
            raise HTTPException(400, "Connection lost")
        finally:
            if self.turn.get(uid) is turn:
                del self.turn[uid]
        return at

    async def finish(self, uid, size, path, folder, anyway=False):
        """Files a whole song or picture. Asking again gives the same answer, in case the first one got lost."""
        job = self.jobs.get(uid)
        if not self.filed(uid):
            self.turn.pop(uid, None)
            job = self.jobs[uid] = asyncio.create_task(self.store(uid, size, path, folder, anyway))
            for old in [u for u, j in self.jobs.items() if j.done()][:-500]:
                del self.jobs[old]
        return await asyncio.shield(job)

    async def store(self, uid, size, path, folder, anyway):
        part, song, tried = PARTS / uid, {}, set()
        if folder is None and not anyway:
            await self.learn()
        while True:
            async with self.filing:
                await self.need_drive()
                if self.have(uid) != size:
                    raise HTTPException(409, "Upload lost its place")
                try:
                    if folder is None:
                        result = await asyncio.to_thread(self.file_song, part, path, size, song, None if anyway else tried)
                    else:
                        result = await asyncio.to_thread(self.file_picture, part, path, folder, size)
                except Skip as err:
                    result = {"status": "skipped", "why": str(err)}
                except OSError as err:  # the piece stays here, so nothing has to be sent again
                    log.warning("Couldn't write to the music folder: %s", err)
                    if err.errno in (errno.ENOSPC, errno.EDQUOT):
                        raise HTTPException(507, "The music drive is full")
                    raise HTTPException(503, NO_DRIVE)
            if isinstance(result, list):  # compared without the lock, so others can go on. Then it looks again for songs that came in meanwhile
                async with self.listening:
                    found = await asyncio.to_thread(self.find_same, part, song, result)
                tried |= {s.path for s in result}
                if not found:
                    continue
                result = self.left_out(song, *found)
            part.unlink(missing_ok=True)
            if result["status"] == "added":
                self.changed = True
            self.touched = time.time()
            return result

    async def learn(self):
        """Which songs there are, asked again after every scan. Songs filed since then are added to it as they come."""
        async with self.learning:
            if not self.stale:
                return
            self.stale, known = False, {}
            try:
                async for page in dedupe.pages():
                    known.update((s["path"], from_engine(s)) for s in page if not s.get("missing"))
            except Exception as err:
                self.stale = True
                return log.warning("Couldn't get the list of songs to compare with: %s", err)
            async with self.filing:
                self.fresh = {p: s for p, s in self.fresh.items() if p not in known}
                self.known, self.names, self.vague = {}, {}, set()
                for song in (*known.values(), *self.fresh.values()):
                    self.note(song)

    def note(self, song):
        self.known[song.path] = song
        self.names.setdefault(song.base, set()).add(song.path)
        if song.vague:
            self.vague.add(song.path)

    def candidates(self, song, tried=()):
        """Songs that might be the same recording: the same name and about as long, or no name and just as long."""
        if song.length < 12:
            return []
        who = singers(song)

        def within(s):  # some files only tell roughly how long they are, so with the same name and artist that counts for little
            if who & singers(s):
                return max(7, max(song.length, s.length) / 2)
            return 7 if song.loose or s.loose else 1

        def closest(paths, within, most):
            near = [(far, s) for p in list(paths) if (s := self.known.get(p)) and s.versions == song.versions and (far := abs(s.length - song.length)) <= within(s)]
            return sorted(near, key=lambda x: x[0])[:most]
        found = closest(self.names.get(song.base, ()), within, 10) \
            + closest(self.known if song.vague else self.vague, lambda s: .5, 5)
        return [s for s in dict.fromkeys(s for _, s in found) if s.path != song.path and s.path not in tried]

    def prints(self):
        return sqlite3.connect(DATA / "sounds.db", timeout=30)

    def remember(self, path, was, sound):
        with suppress(sqlite3.Error), closing(self.prints()) as db, db:  # it's only quicker with them
            db.execute("replace into sounds values (?, ?, ?, ?)", (path, was.st_size, int(was.st_mtime), sound))

    def heard(self, path):
        """The fingerprint of a song in the music folder, read once for as long as the file stays the same. What didn't work
        isn't remembered: the drive may just have dropped off."""
        was = (MUSIC_ROOT / path).stat()
        with closing(self.prints()) as db:
            row = db.execute("select print from sounds where path = ? and size = ? and changed = ?", (path, was.st_size, int(was.st_mtime))).fetchone()
        if row:
            return row[0]
        sound = listen(MUSIC_ROOT / path)
        (MUSIC_ROOT / path).stat()
        if sound:
            self.remember(path, was, sound)
        return sound

    def find_same(self, part, song, others):
        """The first of these that is the same recording as what was sent, and its codec. One on the same album comes first."""
        song["sound"] = song.get("sound") or listen(part)
        for other in sorted(others, key=lambda s: bare(s.album) != bare(song["song"].album)) if song["sound"] else ():
            try:
                if same_sound(song["sound"], self.heard(other.path)):
                    return other, look_inside(MUSIC_ROOT / other.path, what_is(MUSIC_ROOT / other.path))[2]
            except (OSError, Skip, sqlite3.Error) as err:
                log.info("Couldn't compare with %s: %s", other.path, err)
        return None

    @staticmethod
    def left_out(song, there, codec):
        def whole(c):
            return c.startswith("pcm_") or c in LOSSLESS
        new = song["song"]
        return {"status": "have", "title": new.title, "artist": new.artist, "without": "" if bare(new.album) == bare(there.album) else new.album,
                "there": {"title": there.title, "artist": there.artist, "album": there.album},
                "better": whole(song["codec"]) and not whole(codec)}

    def deliver(self, src, to, part=None, size=0):
        """Copies a file to the music folder: under a hidden name first, then all at once under its own."""
        COMING.mkdir(exist_ok=True)
        coming, whole = COMING / src.name, src.stat().st_size
        if shutil.disk_usage(COMING).free < whole + 50 * 2**20:
            raise OSError(errno.ENOSPC, "the music drive is full")
        with open(src, "rb") as a, open(coming, "wb") as b:
            shutil.copyfileobj(a, b, 2**20)
            b.flush()
            os.fsync(b.fileno())
        if coming.stat().st_size != whole:
            raise OSError("the copy isn't complete")
        if part and part.stat().st_size != size:
            raise HTTPException(409, "Upload lost its place")
        self.move(coming, MUSIC_ROOT / to)
        self.sums = {d: p for d, p in self.sums.items() if p != str(to)}  # whatever was there before is gone

    def file_song(self, part, path, size, song, tried):
        """Puts a song in its place, unless there are songs it has to be compared with first: then it returns those.
        `tried` are the ones that it isn't, or None to add it whatever there is."""
        if not song:
            ext = what_is(part)
            if ext not in DEMUXERS:
                raise Skip("It's a picture, not music")
            tags, long, codec = look_inside(part, ext)
            folder, name, missing, use = place_for(tags, path, ext)
            song.update(ext=ext, codec=codec, folder=folder, name=name, missing=missing, digest=fingerprint(part), song=as_song(
                "", use["title"], use["artist"], tags.get("albumartist", ""), use["album"], long, not {"title", "artist"} & set(missing),
                tags.get("itunesadvisory") == "2" or ext == ".m4a" and tags.get("rating") == "2"))
        folder, missing, digest, new = song["folder"], song["missing"], song["digest"], song["song"]
        shown = {"title": new.title, "artist": new.artist}
        there = self.sums.get(digest)
        if there and (MUSIC_ROOT / there).is_file():
            if bare(Path(there).parent.name) == bare(folder.name):
                return {"status": "same", "folder": str(Path(there).parent), "file": there, **shown}
            if tried is not None:  # the very same file, but now for another album, which may have the song as another file
                if others := [s for s in self.candidates(new, tried) if bare(s.album) == bare(new.album)]:
                    return others
                return self.left_out(song, self.known.get(there) or as_song(there, new.title, *Path(there).parts[:1] * 2, Path(there).parent.name, 0), song["codec"])
        src, tagged = part, part.with_name(part.name + song["ext"])
        try:
            if missing:
                try:
                    shutil.copyfile(part, tagged)
                    add_tags(tagged, missing)
                    src = tagged
                except Exception as err:  # it plays without them too
                    log.info("Couldn't add tags to %s: %s", path, err)
            to, same = free_name(src, folder / song["name"])
            if not same:
                if tried is not None and (others := self.candidates(new, tried)):
                    return others
                self.deliver(src, to, part, size)
                new = new._replace(path=str(to), size=src.stat().st_size)
                self.fresh[new.path] = new
                self.note(new)
                if song.get("sound"):
                    with suppress(OSError):
                        self.remember(new.path, (MUSIC_ROOT / to).stat(), song["sound"])
        finally:
            tagged.unlink(missing_ok=True)
        self.sums[digest] = str(to)
        return {"status": "same" if same else "added", "folder": str(folder), "file": str(to), **shown}

    def gather(self, files):
        """Songs of one album by several artists, without an album artist, would show as an album for each artist. They
        get the one most of them are by, or Various Artists, and move together. Returns where each song is now."""
        now, songs = {}, []
        for file in files:
            path = Path(file if (MUSIC_ROOT / file).is_file() else self.moves.get(file, file))
            if len(path.parts) != 3 or path.is_absolute() or any(p.startswith(".") for p in path.parts) or path.suffix not in DEMUXERS:
                continue
            if (MUSIC_ROOT / path).is_file():
                now[file] = str(path)
                try:
                    tags = look_inside(MUSIC_ROOT / path, path.suffix)[0]
                except Skip:
                    continue
                if tags.get("albumartist", VARIOUS) == VARIOUS:
                    songs.append((path, album_artist(tags, tags.get("artist", ""))))
        artists = collections.Counter(a for _, a in songs)
        numbers = [m[0] for path, _ in songs if (m := re.match(r"(?:\d+-)?\d+ ", path.name))]
        if len({p.parts[0] for p, _ in songs}) < 2 or len({key(p.parts[1]) for p, _ in songs}) > 1 or len(set(numbers)) < len(numbers):
            return now  # one album already, or different ones: two songs can't both be the first
        most, count = artists.most_common(1)[0]
        by = most if count * 2 > len(songs) and VARIOUS not in artists else VARIOUS
        folder = Path(tidy_name(by, "Unknown Artist")) / songs[0][0].parts[1]
        for path, _ in songs:
            if path.parts[0] == folder.parts[0]:
                continue
            old, copy = MUSIC_ROOT / path, PARTS / (secrets.token_hex(16) + path.suffix)
            self.need_room(old.stat().st_size)
            try:
                shutil.copyfile(old, copy)
                add_tags(copy, {"albumartist": by})
                to, same = free_name(copy, folder / path.name)
                if not same:
                    self.deliver(copy, to)
            except (OSError, HTTPException):
                raise
            except Exception as err:  # it stays where it is then
                log.info("Couldn't add an album artist to %s: %s", path, err)
                continue
            finally:
                copy.unlink(missing_ok=True)
            old.unlink()
            if str(path) in self.known:
                self.fresh[str(to)] = self.known[str(path)]._replace(path=str(to), by=by)
                self.note(self.fresh[str(to)])
            self.changed = True
            self.sums = {d: str(to) if p == str(path) else p for d, p in self.sums.items()}
            self.moves = {**{k: str(to) if v == str(path) else v for k, v in self.moves.items()}, str(path): str(to)}
            now = {k: str(to) if v == str(path) else v for k, v in now.items()}
            left = [f for f in old.parent.iterdir() if f.is_file()]
            if not any(f.suffix.lower() in AUDIO_EXTS for f in left):  # a cover goes along
                for f in left:
                    place, same = free_name(f, folder / f.name)
                    f.unlink() if same else self.move(f, MUSIC_ROOT / place)
                self.drop_empty([old], MUSIC_ROOT)
        return now

    async def together(self, files):
        async with self.filing:
            await self.need_drive()
            self.touched = time.time()
            try:
                return await asyncio.to_thread(self.gather, files)
            except OSError as err:
                log.warning("Couldn't move files in the music folder: %s", err)
                raise HTTPException(503, NO_DRIVE)

    def file_picture(self, part, path, folder, size):
        """An album's cover, for a folder that this page has just put songs in."""
        ext, stem = what_is(part), tidy_name(Path(path).stem).lower()
        if ext not in (".jpg", ".png", ".webp") or stem not in ("cover", "folder", "front") or part.stat().st_size > MAX_PICTURE:
            raise Skip("It isn't a cover picture")
        if len(Path(folder).parts) != 2 or any(p != tidy_name(p) for p in Path(folder).parts) or not (MUSIC_ROOT / folder).is_dir():
            raise Skip("There are no songs beside it")
        if any((MUSIC_ROOT / folder / (stem + e)).exists() for e in (".jpg", ".jpeg", ".png", ".webp")):
            return {"status": "same", "folder": folder}
        self.deliver(part, Path(folder) / (stem + ext), part, size)
        return {"status": "added", "folder": folder}

    async def scan(self):
        """One look at the folder for everything that changed since the last one."""
        async with self.scanning:
            if not self.changed:
                return
            await self.need_drive()
            while (await subsonic(SERVICE_AUTH, "getScanStatus"))["scanStatus"].get("scanning"):
                await asyncio.sleep(1)
            self.changed = False
            try:
                self.save()
                await scan_library(timeout=3600)
                await self.need_drive()  # it may have dropped off halfway; then look again when it's back
            except BaseException:
                self.changed = True
                raise
            storage_cache["at"] = 0

    async def scan_soon(self, seconds):
        """Whether the page can show the changes by now. It asks again if not."""
        job = asyncio.create_task(self.scan())
        try:
            await asyncio.wait_for(asyncio.shield(job), seconds)
        except asyncio.TimeoutError:
            job.add_done_callback(lambda j: j.cancelled() or j.exception())
            return False
        return True

    def move(self, src, dst):
        src.stat()  # so no folders are made where the drive should be
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)

    def take_out(self, token, paths, tried):
        REMOVED.mkdir(exist_ok=True)
        for path in paths:
            if (MUSIC_ROOT / path).is_file():
                tried.append(path)  # before it moves: a drive that drops off now may still have done it
                self.move(MUSIC_ROOT / path, REMOVED / token / path)
        for folder in {MUSIC_ROOT / p for p in paths for p in Path(p).parents} - {MUSIC_ROOT}:
            left = [f for f in folder.rglob("*") if f.is_file()]
            if not any(f.suffix.lower() in AUDIO_EXTS for f in left):  # a cover with no songs goes along
                for f in left:
                    self.move(f, REMOVED / token / f.relative_to(MUSIC_ROOT))
        self.drop_empty({MUSIC_ROOT / p for p in paths}, MUSIC_ROOT)

    def drop_empty(self, files, top):
        for folder in sorted({p for f in files for p in f.parents if p.is_relative_to(top) and p != top}, key=lambda p: -len(p.parts)):
            try:
                folder.rmdir()
            except OSError:  # there's still something in it
                pass

    def put_back(self, token):
        """Everything returns to where it was, or beside it when another file has its place now. Returns whether there
        was anything, and fails unless all of it has left the trash."""
        away = REMOVED / token
        if not away.is_dir():
            HIDDEN.stat()  # fails when the drive is gone
            return False
        for f in [f for f in away.rglob("*") if f.is_file()]:
            to, same = free_name(f, f.relative_to(away))
            f.unlink() if same else self.move(f, MUSIC_ROOT / to)
        self.drop_empty([d / "x" for d in (away, *away.rglob("*"))], REMOVED)
        HIDDEN.stat()
        if away.exists():
            raise OSError("something is still in the trash")
        return True

    async def remove(self, body):
        await self.need_drive()
        which = {"album_id": str(body["album_id"])} if body.get("album_id") else {"id": str(body.get("song_id") or "-")}
        songs = [s for s in await dedupe.native("/api/song", _start=0, _end=5000, **which) if not s.get("missing")]
        if not songs:
            raise HTTPException(404, "That isn't in your library any more")
        first, token = songs[0], f"{time.strftime('%Y-%m-%d')} {secrets.token_hex(4)}"
        entry = {"title": first.get("album") if "album_id" in which else first.get("title"), "songs": len(songs), "at": time.time(),
                 "artist": first.get("albumArtist" if "album_id" in which else "artist") or ""}
        paths, tried = [s["path"] for s in songs], []
        async with self.filing:
            await self.need_drive()  # it may have dropped off while this waited
            self.removed[token] = entry  # noted first, so whatever has moved can be put back if this stops halfway
            self.sums = {d: p for d, p in self.sums.items() if p not in paths}
            self.save()
            try:
                await self.moved(self.take_out, token, paths, tried)
            finally:
                if not tried:  # nothing has moved
                    del self.removed[token]
                    self.save()
        if not tried:
            raise HTTPException(404, "That isn't in your library any more")
        await self.scan_soon(20)
        return {"token": token, "ids": [s["id"] for s in songs], **entry}

    async def undo(self, token):
        async with self.filing:
            await self.need_drive()
            if token not in self.removed:
                raise HTTPException(404, "That is gone for good")
            found = await self.moved(self.put_back, token)
            entry = self.removed.pop(token)
            self.save()
        if not found:
            raise HTTPException(404, "There's nothing left to put back")
        await self.scan_soon(20)
        return entry

    async def delete_now(self, token):
        async with self.filing:
            await self.need_drive()
            if token not in self.removed:  # only names made here, so never another folder
                raise HTTPException(404, "That is gone already")
            await self.moved(lambda: (REMOVED / token).is_dir() and shutil.rmtree(REMOVED / token))
            del self.removed[token]
            self.save()

    async def moved(self, work, *args):
        self.changed, self.touched = True, time.time()
        try:
            return await asyncio.to_thread(work, *args)
        except OSError as err:
            log.warning("Couldn't move files in the music folder: %s", err)
            raise HTTPException(503, NO_DRIVE)

    def tidy(self):
        """Forgets uploads nobody finished, and removed music after 30 days."""
        for folder in (PARTS, COMING):
            for f in folder.iterdir() if folder.is_dir() else ():
                if f.stat().st_mtime < time.time() - 86400:
                    f.unlink()
        for day in REMOVED.iterdir() if REMOVED.is_dir() else ():
            try:
                gone = time.time() - time.mktime(time.strptime(day.name[:10], "%Y-%m-%d")) > (KEEP_REMOVED_DAYS + 1) * 86400
            except ValueError:
                continue
            if gone:
                shutil.rmtree(day)
        REMOVED.mkdir(exist_ok=True)
        there = {d.name for d in REMOVED.iterdir()}
        self.removed = {t: e for t, e in self.removed.items() if t in there}
        if self.known and not self.stale:
            with closing(self.prints()) as db, db:
                db.executemany("delete from sounds where path = ?", [(p,) for p, in db.execute("select path from sounds").fetchall() if p not in self.known])

    async def look_for_doubles(self):
        """Songs that are in the library more than once, by the same rule as for new ones. It only looks."""
        state = self.doubles = {"running": True, "done": 0, "total": 0, "missed": 0, "at": 0, "groups": []}
        try:
            await self.need_drive()
            await self.learn()
            if self.stale:
                raise HTTPException(503, "Couldn't get the list of songs")
            songs = list(self.known.values())
            pairs = list(await asyncio.to_thread(lambda: {tuple(sorted((s.path, o.path))) for s in songs for o in self.candidates(s)}))
            state["total"] = len(pairs)
            groups = {}
            for a, b in sorted(pairs):
                async with self.listening:
                    alike = await asyncio.to_thread(self.alike, a, b)
                    state["missed"] += alike is None
                    if alike:
                        both = groups.get(a, {a}) | groups.get(b, {b})
                        groups.update(dict.fromkeys(both, both))
                state["done"] += 1
            state["groups"] = sorted({tuple(sorted(g)) for g in groups.values()})
            state["at"] = time.time()
        except HTTPException as err:
            state["error"] = err.detail
        finally:
            state["running"] = False

    def alike(self, a, b):
        """None if that can't be told."""
        try:
            a, b = self.heard(a), self.heard(b)
            return same_sound(a, b) if a and b else None
        except (OSError, sqlite3.Error):
            return None

    def doubles_now(self):
        """What was found, without songs that have gone since."""
        songs = [s for g in self.doubles["groups"] for p in g if (s := self.known.get(p))]
        with ThreadPoolExecutor(32) as many:  # one after another takes half a minute when the drive is far away
            there = {s.path for s, is_there in zip(songs, many.map(lambda s: (MUSIC_ROOT / s.path).is_file(), songs)) if is_there}
        groups = [[self.known[p] for p in g if p in there and p in self.known] for g in self.doubles["groups"]]
        return {**self.doubles, "groups": [[{"id": s.id, "title": s.title, "artist": s.artist, "album": s.album, "size": s.size,
                                             "format": Path(s.path).suffix[1:].upper()} for s in g] for g in groups if len(g) > 1]}

    async def loop(self):
        while True:
            await asyncio.sleep(5)
            try:
                if self.changed and time.time() - self.touched > 20 and not MUSIC_MISSING and await self.ready():
                    await self.scan()  # the page closed before it could ask, or the drive was away
                if time.time() - self.tidied > SCAN_EVERY_HOURS * 3600 and await self.ready():
                    self.tidied = time.time()
                    await self.learn()
                    async with self.filing:
                        await asyncio.to_thread(self.tidy)
                        self.save()
            except Exception:
                log.exception("Looking after the uploads failed")


uploads = Uploads()


# ---------------------------------------------------------------- app

HEALTH = "/api/health"


class OnlyPublicHost(TrustedHostMiddleware):
    async def __call__(self, scope, receive, send):
        if scope.get("path") == HEALTH:  # checked from inside the server, by container name
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


class OnlyOwnPages:
    """With LOGIN=site every visitor counts as signed in, so a page of another site must not be able to change anything
    through his browser, nor show this one inside itself. Browsers always say which site a change comes from; the phone
    app isn't a browser and says nothing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        head = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        origin = head.get("origin")
        ours = head.get("sec-fetch-site", "same-origin") in ("same-origin", "none") \
            and (origin is None or urllib.parse.urlsplit(origin).hostname == PUBLIC_HOST)
        if scope["method"] not in ("GET", "HEAD") and not ours:
            return await JSONResponse({"detail": "Not from another site"}, status_code=403)(scope, receive, send)

        async def reply(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Content-Security-Policy"] = "frame-ancestors 'self'"
            await send(message)
        await self.app(scope, receive, reply)


class UnderBasePath:
    """Takes BASE_PATH off the address, so the routes don't need to know about it. Addresses without it work too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if path == BASE_PATH:
            query = scope["query_string"].decode("latin-1")
            return await RedirectResponse(f"{BASE_PATH}/" + (f"?{query}" if query else ""))(scope, receive, send)
        if path.startswith(f"{BASE_PATH}/"):
            scope = {**scope, "path": path[len(BASE_PATH):]}
        await self.app(scope, receive, send)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
if BASE_PATH:
    app.add_middleware(UnderBasePath)
if SITE_LOGIN:
    app.add_middleware(OnlyOwnPages)
if PUBLIC_HOST:
    app.add_middleware(OnlyPublicHost, allowed_hosts=[PUBLIC_HOST], www_redirect=False)


@app.on_event("startup")
async def startup():
    global http, streamer, sessions, artist_ids
    DATA.mkdir(parents=True, exist_ok=True)
    # IPv4 only: slskd's API key is limited to the add-on network's IPv4 range
    http = httpx.AsyncClient(timeout=httpx.Timeout(30), follow_redirects=True, headers={"User-Agent": "HomeMusic/1.0"},
                             transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=1))
    streamer = httpx.AsyncClient(timeout=httpx.Timeout(30, read=None),
                                 transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"))
    sessions = {k: v for k, v in load_json("sessions.json", {}).items() if v["expires"] > time.time()}
    artist_ids = load_json("deezer_artists.json", {})
    covers.update(load_json("covers.json", {}))
    saved = load_json("recommendations.json", {})
    recs.update(sections=saved.get("sections", []), built=saved.get("built", 0), for_you=saved.get("for_you", []))
    for_you.update(load_json("for_you.json", {}))
    downloads.load()
    playlist_recs.load()
    dedupe.load()
    if DOWNLOADS:  # these write to the music folder
        asyncio.create_task(downloads.worker())
        asyncio.create_task(dedupe_loop())
        asyncio.create_task(lyrics_loop())
    else:
        asyncio.create_task(scan_loop())
    if UPLOADS:
        uploads.load()
        asyncio.create_task(uploads.loop())
    if OLLAMA_URL:
        asyncio.create_task(playlist_recs.loop())
    asyncio.create_task(background())


@app.get(HEALTH)
async def health():
    r = await http.get(f"{NAVIDROME_URL}/ping", timeout=5)
    return JSONResponse({"ok": r.is_success}, status_code=200 if r.is_success else 503)


@app.post("/api/login")
async def login(request: Request, response: Response):
    if SITE_LOGIN:  # already signed in; the phone app still asks
        return {"user": NAVIDROME_USER}
    body = await request.json()
    user, password = (body.get("username") or "").strip(), body.get("password") or ""
    if not user or not password:
        raise HTTPException(400, "Enter your username and password")
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")
    recent = [t for t in failed_logins.get(ip, []) if t > time.time() - 900]
    if len(recent) >= 8:
        raise HTTPException(429, "Too many attempts, try again in 15 minutes")
    salt = secrets.token_hex(8)
    token = hashlib.md5((password + salt).encode()).hexdigest()
    try:
        await subsonic(subsonic_auth(user, token, salt), "ping")
    except HTTPException as err:
        if err.status_code == 401:
            failed_logins[ip] = recent + [time.time()]
            log.warning("Failed sign-in for %r from %s", user, ip)
            raise HTTPException(401, "Wrong username or password")
        raise
    failed_logins.pop(ip, None)
    sid = secrets.token_urlsafe(32)
    sessions[sid] = {"user": user, "token": token, "salt": salt, "expires": time.time() + SESSION_DAYS * 86400}
    save_json("sessions.json", sessions)
    secure = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    response.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=secure,
                        path=BASE_PATH or "/")
    return {"user": user}


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    save_json("sessions.json", sessions)
    response.delete_cookie(SESSION_COOKIE, path=BASE_PATH or "/")
    return {}


@app.get("/api/me")
async def me(s=Depends(current)):
    return {"user": s["user"], "listenbrainz": bool(LB_USER and LB_TOKEN and LB_SCROBBLE), "downloads": DOWNLOADS,
            "uploads": UPLOADS, "site_login": SITE_LOGIN}


READ = {"getAlbumList2", "getAlbum", "getArtists", "getArtist", "getPlaylists", "getPlaylist", "search3",
        "getStarred2", "getLyricsBySongId", "getLyrics", "getRandomSongs", "getSimilarSongs2", "getTopSongs",
        "getSong", "getArtistInfo2", "getAlbumInfo2"}
WRITE = {"star", "unstar", "createPlaylist", "updatePlaylist", "deletePlaylist"}


@app.api_route("/api/sub/{endpoint}", methods=["GET", "POST"])
async def subsonic_proxy(endpoint: str, request: Request, s=Depends(current)):
    if endpoint not in READ | WRITE:
        raise HTTPException(404)
    if endpoint in WRITE and request.method != "POST":
        raise HTTPException(405)
    return await subsonic(auth_of(s), endpoint, list(request.query_params.multi_items()))


async def relay(url, params, request, cache=None):
    headers = {k: request.headers[k] for k in ("range", "if-none-match", "if-modified-since") if k in request.headers}
    r = await streamer.send(streamer.build_request("GET", url, params=params, headers=headers), stream=True)
    out = {k: v for k, v in r.headers.items()
           if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified")}
    if cache:
        out["Cache-Control"] = cache
    return StreamingResponse(r.aiter_raw(), status_code=r.status_code, headers=out, background=BackgroundTask(r.aclose))


@app.get("/api/stream/{song_id}")
async def stream(song_id: str, request: Request, s=Depends(current)):
    return await relay(f"{NAVIDROME_URL}/rest/stream.view", {**auth_of(s), "id": song_id}, request)


@app.get("/api/preview/{deezer_id}")
async def preview(deezer_id: int, s=Depends(current)):
    """Deezer's preview links expire after a few minutes, so saved ones go stale; look up a fresh one."""
    try:
        url = (await deezer(f"/track/{deezer_id}", ttl=300)).get("preview")
    except HTTPException:
        url = None
    if not url:
        raise HTTPException(404, "No preview for this song")
    return RedirectResponse(url, headers={"Cache-Control": "no-store"})


@app.get("/api/cover/{cover_id}")
async def cover(cover_id: str, request: Request, size: int = 300, artist: str = "", album: str = "",
                s=Depends(current)):
    if artist and album:
        # Navidrome has no artwork for this album; borrow Deezer's
        url = await deezer_cover(artist, album, size)
        if url:
            return RedirectResponse(url, headers={"Cache-Control": "private, max-age=604800"})
        cached = f"{key(artist)}|{key(album)}" in covers
        return await relay(f"{NAVIDROME_URL}/rest/getCoverArt.view", {**auth_of(s), "id": cover_id, "size": size},
                           request, cache="private, max-age=604800" if cached else "no-store")
    return await relay(f"{NAVIDROME_URL}/rest/getCoverArt.view", {**auth_of(s), "id": cover_id, "size": size},
                       request, cache="private, max-age=604800")


@app.post("/api/scrobble")
async def scrobble(request: Request, s=Depends(current)):
    body = await request.json()
    song_id, submission = body["id"], bool(body.get("submission"))
    started = int(body.get("started") or time.time())
    await subsonic(auth_of(s), "scrobble", {"id": song_id, "submission": str(submission).lower(),
                                            "time": started * 1000})
    if LB_USER and LB_TOKEN and LB_SCROBBLE:
        song = (await subsonic(auth_of(s), "getSong", {"id": song_id}))["song"]
        meta = {"artist_name": song.get("artist", ""), "track_name": song.get("title", ""),
                "release_name": song.get("album", ""),
                "additional_info": {"duration_ms": (song.get("duration") or 0) * 1000,
                                    "media_player": "Home Music", "submission_client": "Home Music"}}
        listen = {"track_metadata": meta}
        if submission:
            listen["listened_at"] = started
        payload = {"listen_type": "single" if submission else "playing_now", "payload": [listen]}
        try:
            r = await http.post(f"{LB}/submit-listens", json=payload, headers={"Authorization": f"Token {LB_TOKEN}"})
            if r.status_code != 200:
                log.warning("ListenBrainz scrobble failed: %s %s", r.status_code, r.text[:200])
        except httpx.HTTPError as err:
            log.warning("ListenBrainz scrobble failed: %s", err)
    return {}


@app.get("/api/find")
async def find(q: str = "", s=Depends(current)):
    return [found_thing(*b) for b in await best_found(q, s)]


async def best_found(q, s):
    """What the library has for the search box of the whole site: the two best of each kind, and then the best of the rest."""
    q = fold(q.strip()[:100])
    if not q:
        return []
    asked, kinds = q.split(), {"Artist": [], "Album": [], "Song": [], "Playlist": []}
    if not library.updated:  # just started; a later refresh isn't waited for
        await library.refresh(again=False)
    playlists = (await subsonic(auth_of(s), "getPlaylists")).get("playlists", {}).get("playlist", [])
    for kind, title, text, x in [*library.found, *(("Playlist", *searchable(p.get("name")), p) for p in playlists)]:
        if all(w in text for w in asked):
            rank = 0 if title == q else 1 if title.startswith(q) else 2 if f" {q}" in title else 3 if all(w in title for w in asked) else 4
            kinds[kind].append((rank, -(x.get("playCount") or 0), title, x))
    sure, more = [], []
    for n, (kind, hits) in enumerate(kinds.items()):
        for place, hit in enumerate(heapq.nsmallest(8, hits, key=lambda h: h[:3])):
            (sure if place < 2 else more).append((hit[0], place, n, kind, hit[3]))
    return [b[3:] for b in sorted(sure + sorted(more, key=lambda b: b[:3])[:8 - len(sure)], key=lambda b: b[:3])]


def found_thing(kind, x):
    part = lambda i: urllib.parse.quote(str(i), safe="")
    song, artist = kind == "Song", x.get("displayArtist") or x.get("artist") or ""
    return {"title": x.get("title" if song else "name") or "",
            "from": " · ".join(t for t in (artist, x.get("album")) if t) if song else artist if kind == "Album"
            else f"{x.get('songCount', 0)} song{'' if x.get('songCount') == 1 else 's'}" if kind == "Playlist" else "",
            "kind": kind, "at": int(datetime.fromisoformat(x["created"]).timestamp()) if x.get("created") else None,
            "picture": f"api/cover/{part(x['coverArt'])}?size=300" if x.get("coverArt") else None,
            "open": f"#/album/{part(x['albumId'])}?song={part(x['id'])}" if song else f"#/{kind.lower()}/{part(x['id'])}"}


# ---------------------------------------------------------------- the assistant of the whole site

def address(kind, x):
    return f"{BASE_PATH}/{found_thing(kind, x)['open']}"


def by_line(x):
    """On one line, so that no title can look like another line of a question."""
    return " ".join(f"{x.get('title') or 'No title'} by {x.get('displayArtist') or x.get('artist') or 'an unknown artist'}".split())


def fitting(rows, *spare):
    """What fits in an answer of about 8 KB: without the spare fields if need be, and only then without the last rows. And what to say about it."""
    def fit():
        room = 7500
        for n, r in enumerate(rows):
            room -= len(json.dumps(r, ensure_ascii=False).encode()) + 2
            if room < 0:
                return n
        return len(rows)
    out = []
    for f in spare:
        if fit() < len(rows):
            rows = [{k: v for k, v in r.items() if k != f} for r in rows]
            out.append(f"the {f} of each")
    if (n := fit()) < len(rows):
        out.append(f"the last {len(rows) - n}")
    return rows[:n], {"left_out": " and ".join(out)} if out else {}


async def tell_find(s, words):
    best = await best_found(words, s)
    return [{**t, **({"id": x["id"]} if kind != "Artist" or x.get("id") else {})}
            for t, (kind, x) in zip(mcp.linked(BASE_PATH, [found_thing(*b) for b in best]), best)]


async def tell_playlists(s):
    all_ = (await subsonic(auth_of(s), "getPlaylists")).get("playlists", {}).get("playlist", [])
    rows, more = fitting([{"id": p["id"], "name": p["name"], "songs": p.get("songCount", 0), "open": address("Playlist", p)}
                          for p in all_], "open")
    return {"playlists": rows, **more}


async def known(s, endpoint, what, id_):
    try:
        return (await subsonic(auth_of(s), endpoint, {"id": id_}))[what]
    except HTTPException as err:
        if err.status_code == 401:
            raise
        raise mcp.Wrong(f"There is no {what} with the id {id_[:60]!r}.") from None


async def tell_playlist(s, id):
    p = await known(s, "getPlaylist", "playlist", id)
    songs = p.get("entry", [])
    rows, more = fitting([{"id": x["id"], "title": x.get("title", ""), "artist": x.get("displayArtist") or x.get("artist") or "",
                           "open": address("Song", x)} for x in songs], "open", "id")
    return {"name": p["name"], "count": len(songs), "open": address("Playlist", p), "songs": rows, **more}


async def tell_album(s, id):
    a = await known(s, "getAlbum", "album", id)
    rows, more = fitting([{"id": x["id"], "title": x.get("title", ""), "artist": x.get("displayArtist") or x.get("artist") or "", "open": address("Song", x)} for x in a.get("song", [])], "open", "artist")
    return {"name": a["name"], "artist": a.get("artist", ""), "open": address("Album", a), "songs": rows, **more}


async def tell_artist(s, id):
    a = await known(s, "getArtist", "artist", id)
    rows, more = fitting([{"id": x["id"], "name": x["name"], "year": x.get("year"), "songs": x.get("songCount", 0), "open": address("Album", x)} for x in a.get("album", [])], "open")
    return {"name": a["name"], "open": address("Artist", a), "albums": rows, **more}


async def listed(s, ids, there=()):
    """The songs for a question, one on a line."""
    once = list(dict.fromkeys(ids))
    found = dict(zip(once, await asyncio.gather(*(known(s, "getSong", "song", i) for i in once))))
    return f"{len(ids)} song{'' if len(ids) == 1 else 's'}", "\n".join(
        f"{n}. {by_line(found[i])}{' (already in it)' if i in there else ''}" for n, i in enumerate(ids, 1))


# The question is made anew when the yes comes, so everything is checked again right before do(), and any difference is asked again.
async def ask_make_playlist(s, name, songs):
    name = " ".join(name.split())
    if not name:
        raise mcp.Wrong("The playlist needs a name.")
    many, lines = await listed(s, songs)
    twin = any(p["name"] == name for p in (await subsonic(auth_of(s), "getPlaylists")).get("playlists", {}).get("playlist", []))

    async def do():
        p = (await subsonic(auth_of(s), "createPlaylist", {"name": name, "songId": songs}))["playlist"]
        return {"id": p["id"], "name": p["name"], "songs": p.get("songCount", 0), "open": address("Playlist", p)}
    return mcp.Change(f"Make a new playlist called “{name}” with {many}, in this order?"
                      f"{' There is already a playlist with that name, and it stays as it is.' if twin else ''}\n\n{lines}", do)


async def ask_add_to_playlist(s, id, songs):
    p = await known(s, "getPlaylist", "playlist", id)
    name = " ".join(p["name"].split())
    if p.get("readonly"):
        raise mcp.Wrong(f"Songs can't be added to “{name}”: it fills itself by its own rules, or it's someone else's.")
    many, lines = await listed(s, songs, {e["id"] for e in p.get("entry", [])})

    async def do():
        await subsonic(auth_of(s), "updatePlaylist", {"playlistId": id, "songIdToAdd": songs})
        now = await known(s, "getPlaylist", "playlist", id)
        return {"name": now["name"], "songs": now.get("songCount", 0), "open": address("Playlist", now)}
    had = p.get("songCount", 0)
    return mcp.Change(f"Add {many} at the end of the playlist “{name}”, which has {had} now?\n\n{lines}", do)


def tools(s, run):
    """What the assistant can use, for who is signed in. mcp.answer isn't async, so run does the work in the app's own loop."""
    def use(fn):
        def go(**given):
            got = run(fn(s, **given))
            return mcp.Change(got.says, lambda: run(got.do())) if isinstance(got, mcp.Change) else got
        return go
    songs = mcp.texts("Song ids from find, album or playlist, in order")
    return [mcp.tool("find", "Look in the music", "Finds songs, albums, artists and playlists in the person's own music library: the best 8. "
                     "All the words must be in the title, artist or album. when is the day it was added.", use(tell_find), {"words": mcp.text("A few words", maxLength=100)}),
            mcp.tool("playlists", "List the playlists", "All playlists, with how many songs each has.", use(tell_playlists)),
            mcp.tool("playlist", "Look in a playlist", "The songs of one playlist, in order.", use(tell_playlist), {"id": mcp.text("From find or playlists")}),
            mcp.tool("album", "Look at an album", "The songs of one album, in order.", use(tell_album), {"id": mcp.text("From find or artist")}),
            mcp.tool("artist", "Look at an artist", "An artist's albums in the library.", use(tell_artist), {"id": mcp.text("From find")}),
            mcp.tool("make_playlist", "Make a playlist", "Makes a new playlist with these songs. The person is asked first.", use(ask_make_playlist),
                     {"name": mcp.text("Its name", maxLength=100), "songs": songs}, changes=True),
            mcp.tool("add_to_playlist", "Add songs to a playlist", "Adds songs at the end of a playlist. The person is asked first.", use(ask_add_to_playlist),
                     {"id": mcp.text("The playlist's id, from find or playlists"), "songs": songs}, changes=True)]


@app.post("/mcp")
async def assistant(request: Request, s=Depends(current)):
    if "x-homeos" not in request.headers:  # a page of another site can't send it
        raise HTTPException(403, "Not from this site")
    raw = b""
    async for piece in request.stream():
        raw += piece
        if len(raw) > 2**16:
            raise HTTPException(413, "Too big")
    loop = asyncio.get_running_loop()
    run = lambda work: asyncio.run_coroutine_threadsafe(work, loop).result()
    code, body = await asyncio.to_thread(mcp.answer, "music", tools(s, run), request.headers, raw, (HTTPException,))
    return Response(None if body is None else json.dumps(body), code, media_type=None if body is None else "application/json")


@app.get("/api/catalog/search")
async def catalog_search(q: str, s=Depends(current)):
    q = q.strip()
    if not q:
        return {"tracks": [], "albums": [], "artists": []}
    tracks, albums, artists = await asyncio.gather(deezer("/search", q=q, limit=25), deezer("/search/album", q=q, limit=12),
                                                   deezer("/search/artist", q=q, limit=8))
    result = {"tracks": [dz_track(t) for t in tracks.get("data", [])],
              "albums": [dz_album(a) for a in albums.get("data", [])],
              "artists": [dz_artist(a) for a in artists.get("data", [])]}
    library.mark(result["tracks"], result["albums"])
    return result


async def full_album(album_id):
    a = await deezer(f"/album/{album_id}")
    album = dz_album(a)
    album.update(label=a.get("label"), duration=a.get("duration"))
    album["items"] = [dz_track(t, a) for t in a.get("tracks", {}).get("data", [])]
    library.mark(album["items"], [album])
    return album


@app.get("/api/catalog/album/{album_id}")
async def catalog_album(album_id: int, s=Depends(current)):
    return await full_album(album_id)


@app.get("/api/catalog/album-match")
async def catalog_album_match(artist: str, title: str, s=Depends(current)):
    hits = (await deezer("/search/album", q=f"{artist} {title}", limit=10)).get("data", [])
    matches = [a for a in hits if key(a.get("title", "")) == key(title) and same_artist(a.get("artist", {}).get("name", ""), artist)]
    if not matches:
        return {"album": None}
    best = min(matches, key=lambda a: (a["title"].casefold() != title.casefold(), a.get("nb_tracks") or 0))
    return {"album": await full_album(best["id"])}


@app.post("/api/catalog/album/{album_id}/get-missing")
async def get_missing_songs(album_id: int, s=Depends(can_download)):
    album = await full_album(album_id)
    missing = [t for t in album["items"] if not t["song_id"]]
    for t in missing:
        downloads.add({"kind": "track", **{f: v for f, v in t.items() if f in
                       ("title", "artist", "album", "duration", "deezer_id", "cover")}, "note": f"Rest of {album['title']}"})
    return {"songs": len(missing)}


@app.get("/api/catalog/artist/{artist_id}")
async def catalog_artist(artist_id: int, s=Depends(current)):
    artist, top, albums, related = await asyncio.gather(
        deezer(f"/artist/{artist_id}"), deezer(f"/artist/{artist_id}/top", limit=10),
        deezer(f"/artist/{artist_id}/albums", limit=100), deezer(f"/artist/{artist_id}/related", limit=12))
    result = {**dz_artist(artist), "picture": artist.get("picture_big") or artist.get("picture_medium"),
              "top": [dz_track(t) for t in top.get("data", [])],
              "albums": [dz_album(a, artist) for a in albums.get("data", [])],
              "related": [dz_artist(a) for a in related.get("data", [])]}
    result["albums"].sort(key=lambda a: a.get("release_date") or "", reverse=True)
    library.mark(result["top"], result["albums"])
    return result


@app.post("/api/catalog/artist/{artist_id}/get-all")
async def get_whole_artist(artist_id: int, s=Depends(can_download)):
    """Queue everything by an artist you don't have: each album once (the fullest edition),
    plus songs from singles and EPs that aren't on any album. Compilations are skipped."""
    artist = await deezer(f"/artist/{artist_id}")
    releases = [dz_album(a, artist) for a in (await deezer(f"/artist/{artist_id}/albums", limit=100)).get("data", [])]
    releases = [a for a in releases if same_artist(a["artist"], artist.get("name", ""))]
    library.mark(albums=releases)
    best, owned = {}, set()
    for a in (a for a in releases if a["type"] == "album"):
        k = key(a["title"])
        if a["album_id"]:
            owned.add(k)
        if k not in best or (a["tracks"] or 0) > (best[k]["tracks"] or 0):
            best[k] = a
    covered, queued_albums, queued_songs = set(), 0, 0
    note = f"Everything by {artist.get('name', '')}"
    for k, a in best.items():
        try:
            tracks = (await deezer(f"/album/{a['deezer_id']}", ttl=86400)).get("tracks", {}).get("data", [])
        except HTTPException:
            continue
        covered |= {key(t["title"]) for t in tracks}
        if tracks and all(library.song(t.get("artist", {}).get("name", a["artist"]), t["title"]) for t in tracks):
            continue  # e.g. a greatest hits of songs you already have
        if k not in owned:
            downloads.add({"kind": "album", "title": a["title"], "artist": a["artist"], "deezer_id": a["deezer_id"],
                           "cover": a["cover"], "note": note})
            queued_albums += 1
    for a in (a for a in releases if a["type"] in ("single", "ep")):
        try:
            full = await deezer(f"/album/{a['deezer_id']}", ttl=86400)
        except HTTPException:
            continue
        for t in full.get("tracks", {}).get("data", []):
            k = key(t["title"])
            if k in covered or library.song(t.get("artist", {}).get("name", a["artist"]), t["title"]):
                continue
            covered.add(k)
            downloads.add({"kind": "track", **{f: v for f, v in dz_track(t, full).items() if f in
                           ("title", "artist", "album", "duration", "deezer_id", "cover")}, "note": note})
            queued_songs += 1
    return {"albums": queued_albums, "songs": queued_songs, "owned_albums": len(owned)}


AUDIO_EXTS = {".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".aiff", ".alac", ".wma", ".webm"}
storage_cache = {"at": 0, "data": None}


def walk_storage():
    for dirpath, _, names in os.walk(MUSIC_ROOT):
        top = Path(dirpath).relative_to(MUSIC_ROOT).parts
        for n in names:
            try:
                yield top[0] if top else "", n, os.path.getsize(os.path.join(dirpath, n))
            except OSError:
                continue


def scan_storage(found):
    sources, formats, files, other = {}, {}, 0, 0
    for folder, n, size in found:
        source = folder if folder in ("Soulseek", "YouTube", "Explo") else "Added by hand"
        ext = os.path.splitext(n)[1].lower()
        if ext in AUDIO_EXTS:
            files += 1
            formats[ext[1:].upper()] = formats.get(ext[1:].upper(), 0) + size
        else:
            other += size
        sources[source] = sources.get(source, 0) + size
    disk = shutil.disk_usage(MUSIC_ROOT)
    return {"total": sum(sources.values()), "files": files, "other": other,
            "sources": sorted(sources.items(), key=lambda x: -x[1]), "formats": sorted(formats.items(), key=lambda x: -x[1]),
            "disk": {"total": disk.total, "used": disk.used, "free": disk.free}}


@app.get("/api/storage")
async def storage(fresh: bool = False, s=Depends(current)):
    if fresh or not storage_cache["data"] or time.time() - storage_cache["at"] > 300:
        if DOWNLOADS:
            found = walk_storage()
        else:  # a network drive: take the sizes from Navidrome instead of asking for every file
            found = [(s["path"].split("/")[0], s["path"], s.get("size") or 0) for s in await dedupe.all_songs() if not s.get("missing")]
        try:
            data = await asyncio.to_thread(scan_storage, found)
        except OSError:
            raise HTTPException(503, "The music folder isn't connected right now")
        if not library.updated:
            await library.refresh()
        artists, seen = {}, set()
        for lst in library.by_title.values():
            for song in lst:
                if song["id"] in seen:
                    continue
                seen.add(song["id"])
                name = song.get("albumArtist") or song.get("artist") or "Unknown"
                a = artists.setdefault(name, {"name": name, "size": 0, "songs": 0, "artist_id": song.get("artistId")})
                a["size"] += song.get("size") or 0
                a["songs"] += 1
        data["artists"] = sorted(artists.values(), key=lambda a: -a["size"])[:15]
        data["songs"] = len(seen)
        storage_cache.update(at=time.time(), data=data)
    return {**storage_cache["data"], "checked": storage_cache["at"]}


@app.get("/api/duplicates")
async def duplicates(s=Depends(current)):
    """What the next clean-up would do, and what earlier ones did."""
    plans = await dedupe.find()
    return {"pending": [{"kept": dedupe.describe(k), "removed": [dedupe.describe(d) for d in drop]} for k, drop in plans],
            "log": list(reversed(dedupe.log[-100:])), "running": dedupe.running, "last_run": dedupe.last_run}


@app.post("/api/duplicates/remove")
async def remove_duplicates(s=Depends(can_download)):
    if dedupe.running:
        raise HTTPException(409, "Already removing duplicates")
    return {"removed": await dedupe.run()}


@app.get("/api/catalog/artist-id")
async def catalog_artist_id(name: str, s=Depends(current)):
    return {"deezer_id": await deezer_artist_id(name)}


@app.get("/api/recommendations")
async def recommendations(s=Depends(current)):
    if not recs["built"] and not recs["building"]:
        asyncio.create_task(build_recommendations())
    sections = json.loads(json.dumps(recs["sections"]))
    for section in sections:
        if section["kind"] == "tracks":
            library.mark(section["items"])
        elif section["kind"] == "albums":
            library.mark(albums=section["items"])
    return {"sections": sections, "building": recs["building"], "built": recs["built"]}


@app.post("/api/recommendations/refresh")
async def refresh_recommendations(s=Depends(current)):
    deezer_cache.clear()
    asyncio.create_task(build_recommendations())
    return {"building": True}


@app.get("/api/for-you")
async def for_you_list(s=Depends(current)):
    if not recs.get("for_you") and not recs["building"] and time.time() - recs.get("for_you_tried", 0) > 600:
        recs["for_you_tried"] = time.time()
        asyncio.create_task(build_recommendations())
    added = [for_you_status(a) for a in reversed(for_you["added"][-30:])]
    if not DOWNLOADS:
        added = [t for t in added if t["status"] == "added"]
    return {"items": for_you_items(), "added": added, "building": recs["building"], "built": recs["built"]}


def for_you_items():
    """Picks not yet added or dismissed."""
    hidden = {track_key(a["track"]) for a in for_you["added"]} | {track_key({"title": t, "artist": a}) for t, a in for_you.get("dismissed", [])}
    items = [dict(t) for t in recs.get("for_you", []) if track_key(t) not in hidden]
    library.mark(items)
    return items


def add_for_you(t):
    track = {k: t.get(k) for k in ("title", "artist", "album", "duration", "deezer_id", "cover", "preview")}
    entry = {"track": track, "at": time.time()}
    owned = library.song(t["artist"], t["title"])
    if owned:
        entry["song_id"] = owned["id"]
    else:
        downloads.add({"kind": "track", **track, "note": "Recommended for you"})
    for_you["added"] = [a for a in for_you["added"] if track_key(a["track"]) != track_key(track)][-99:] + [entry]
    return entry


@app.post("/api/for-you/add")
async def for_you_add(request: Request, s=Depends(current)):
    t = await request.json()
    if not t.get("title") or not t.get("artist"):
        raise HTTPException(400, "Need title and artist")
    entry = add_for_you(t)
    save_json("for_you.json", for_you)
    return for_you_status(entry)


@app.post("/api/for-you/add-all")
async def for_you_add_all(s=Depends(can_download)):
    items = for_you_items()
    for t in items:
        add_for_you(t)
    save_json("for_you.json", for_you)
    return {"added": len(items)}


@app.post("/api/for-you/dismiss")
async def for_you_dismiss(request: Request, s=Depends(current)):
    t = await request.json()
    lst = for_you.setdefault("dismissed", [])
    lst.append([t.get("title", ""), t.get("artist", "")])
    del lst[:-500]
    save_json("for_you.json", for_you)
    return {}


@app.get("/api/playlist-suggestions/{pid}")
async def playlist_suggestions(pid: str, s=Depends(current)):
    entries = (await subsonic(auth_of(s), "getPlaylist", {"id": pid}))["playlist"].get("entry", [])
    failed = playlist_recs.errors.get(pid)
    old = playlist_recs.stale(pid) or not OLLAMA_URL and playlist_recs.outgrown(pid, entries)
    started = old and pid not in playlist_recs.suggesting and (not failed or time.time() - failed["at"] > 600)
    if started:
        playlist_recs.seen[pid] = len(entries)
        asyncio.create_task(playlist_recs.build(pid))
    cached = playlist_recs.suggestions(pid) or {"built": 0, "items": []}
    have = {track_key(e) for e in entries} | playlist_recs.removed(pid)
    items = [dict(t) for t in cached["items"] if track_key(t) not in have]
    if OLLAMA_URL:
        library.mark(items)
    else:  # exactly these copies, as long as they're there
        here = {x["id"] for found in library.by_title.values() for x in found}
        items = [t for t in items if t["song_id"] and (t["song_id"] in here or not library.updated)][:SUGGEST_COUNT]
    return {"enabled": True, "ai": bool(OLLAMA_URL), "items": items, "built": cached["built"], "empty": bool(cached.get("empty")),
            "building": started or pid in playlist_recs.suggesting, "error": (playlist_recs.errors.get(pid) or {}).get("message", "")}


@app.post("/api/playlist-suggestions/{pid}/refresh")
async def refresh_playlist_suggestions(pid: str, s=Depends(current)):
    playlist_recs.errors.pop(pid, None)
    playlist_recs.again.add(pid)
    asyncio.create_task(playlist_recs.build(pid))
    await asyncio.sleep(0)  # let it mark itself as building before the page asks
    return {"building": True}


@app.post("/api/playlist-suggestions/{pid}/add")
async def add_playlist_suggestion(pid: str, request: Request, s=Depends(current)):
    t = await request.json()
    if not t.get("title") or not t.get("artist"):
        raise HTTPException(400, "Need title and artist")
    p = (await subsonic(auth_of(s), "getPlaylist", {"id": pid}))["playlist"]
    playlist_recs.forget_removal(pid, t["title"], t["artist"])
    cached = playlist_recs.suggestions(pid)
    if cached:
        cached["items"] = [x for x in cached["items"] if track_key(x) != track_key(t) and not (key(x["title"]) == key(t["title"]) and same_artist(x["artist"], t["artist"]))]
    playlist_recs.save()
    owned = next((x for x in library.by_title.get(key(t["title"]), []) if x["id"] == t.get("song_id")), None) or library.song(t["artist"], t["title"])
    if not owned:  # downloaded recently, before the library index caught up
        owned = next(({"id": j["song_id"]} for j in reversed(downloads.jobs) if j["status"] == "done" and j.get("song_id")
                      and key(j["title"]) == key(t["title"]) and same_artist(j["artist"], t["artist"])), None)
    if owned:
        if owned["id"] not in {e["id"] for e in p.get("entry", [])}:
            await subsonic(auth_of(s), "updatePlaylist", {"playlistId": pid, "songIdToAdd": owned["id"]})
        return {"added": True, "song_id": owned["id"]}
    job = downloads.add({"kind": "track", **{k: t.get(k) for k in ("title", "artist", "album", "duration", "deezer_id", "cover")},
                         "playlists": [pid], "note": f"For {p['name']}"})
    return {"added": False, "job": job}


@app.post("/api/playlist-suggestions/{pid}/dismiss")
async def dismiss_playlist_suggestion(pid: str, request: Request, s=Depends(current)):
    t = await request.json()
    playlist_recs.remember_removal(pid, t.get("title", ""), t.get("artist", ""))
    cached = playlist_recs.suggestions(pid)
    if cached:
        cached["items"] = [x for x in cached["items"] if track_key(x) != track_key(t)]
    playlist_recs.save()
    return {}


@app.post("/api/playlists/{pid}/remove")
async def remove_from_playlist(pid: str, request: Request, s=Depends(current)):
    body = await request.json()
    if body.get("job_id"):  # still downloading: just don't add it here when it's done
        job = next((j for j in downloads.jobs if j["id"] == body["job_id"]), None)
        if not job:
            raise HTTPException(404, "That download is gone")
        left = [p for p in job.get("playlists", []) if p != pid]
        if not left and job["status"] == "queued":  # nobody wants it any more
            job["cancelled"] = True
            downloads.jobs.remove(job)
            downloads.save()
        else:
            downloads.update(job, playlists=left)
        playlist_recs.remember_removal(pid, job["title"], job["artist"])
        playlist_recs.save()
        return {"removed": True, "title": job["title"]}
    entries = (await subsonic(auth_of(s), "getPlaylist", {"id": pid}))["playlist"].get("entry", [])
    index, song_id = body.get("index"), body.get("song_id")
    if not isinstance(index, int) or not 0 <= index < len(entries) or (song_id and entries[index]["id"] != song_id):
        index = next((i for i, e in enumerate(entries) if e["id"] == song_id), None)
    if index is None:
        raise HTTPException(404, "That song isn't in this playlist any more")
    e = entries[index]
    await subsonic(auth_of(s), "updatePlaylist", {"playlistId": pid, "songIndexToRemove": index})
    playlist_recs.remember_removal(pid, e.get("title", ""), e.get("artist", ""))
    playlist_recs.save()
    return {"removed": True, "title": e.get("title", "")}


@app.get("/api/lyrics")
async def lyrics(artist: str, title: str, album: str = "", duration: float = 0, s=Depends(current)):
    try:
        hit = await lrclib_find(artist, title, album, duration or None)
    except httpx.HTTPError:
        hit = None
    if not hit:
        return {"synced": [], "plain": ""}
    return {"synced": parse_lrc(hit.get("syncedLyrics") or ""), "plain": hit.get("plainLyrics") or ""}


@app.get("/api/downloads")
async def list_downloads(s=Depends(current)):
    return {"jobs": list(reversed(downloads.jobs[-60:])) if DOWNLOADS else []}


@app.post("/api/downloads")
async def add_download(request: Request, s=Depends(can_download)):
    body = await request.json()
    if body.get("kind") not in ("track", "album") or not body.get("title") or not body.get("artist"):
        raise HTTPException(400, "Need kind, title and artist")
    if body["kind"] == "album" and not body.get("deezer_id"):
        raise HTTPException(400, "Albums need a catalogue id")
    return downloads.add(body)


@app.delete("/api/downloads/{job_id}")
async def remove_job(job_id: str, s=Depends(can_download)):
    for j in downloads.jobs:
        if j["id"] == job_id and j["status"] == "queued":
            j["cancelled"] = True
    downloads.jobs = [j for j in downloads.jobs if j["id"] != job_id or j["status"] not in ("done", "failed", "queued")]
    downloads.save()
    return {}


@app.post("/api/downloads/clear")
async def clear_jobs(s=Depends(can_download)):
    downloads.jobs = [j for j in downloads.jobs if j["status"] not in ("done", "failed")]
    downloads.save()
    return {}


@app.get("/api/upload/{uid}")
async def upload_state(uid: uuid.UUID, size: int, s=Depends(can_upload)):
    return {"have": uploads.state(str(uid), size)}


@app.post("/api/upload/{uid}")
async def upload_piece(uid: uuid.UUID, start: int, size: int, request: Request, s=Depends(can_upload)):
    return {"have": await uploads.receive(str(uid), start, size, request.stream())}


@app.delete("/api/upload/{uid}")
async def cancel_upload(uid: uuid.UUID, s=Depends(can_upload)):
    uploads.turn.pop(str(uid), None)
    if not uploads.filed(str(uid)):
        (PARTS / str(uid)).unlink(missing_ok=True)
    return {}


@app.post("/api/upload/{uid}/finish")
async def finish_upload(uid: uuid.UUID, request: Request, s=Depends(can_upload)):
    """`folder` is only for a cover picture: where the songs beside it went. `anyway` adds a song that's there already."""
    body = await request.json()
    folder, size = body.get("folder"), body.get("size")
    if type(size) is not int or size < 1:
        raise HTTPException(400, "It's empty")
    return await uploads.finish(str(uid), size, str(body.get("path") or "")[:2000], None if folder is None else str(folder), body.get("anyway") is True)


@app.post("/api/uploads/together")
async def one_album(request: Request, s=Depends(can_upload)):
    """The page asks this when songs of one album from one folder went to several artists."""
    files = [str(f) for f in (await request.json()).get("files") or []][:1000]
    return {"files": await asyncio.shield(asyncio.create_task(uploads.together(files)))}


@app.post("/api/uploads/show")
async def show_uploads(s=Depends(can_upload)):
    """The page asks this once, after its last file."""
    return {"done": await uploads.scan_soon(25)}


@app.get("/api/doubles")
async def doubles(s=Depends(can_upload)):
    return await asyncio.to_thread(uploads.doubles_now)


@app.post("/api/doubles")
async def look_for_doubles(s=Depends(can_upload)):
    if not uploads.doubles["running"]:
        await uploads.need_drive()
        uploads.doubles["running"] = True
        uploads.looking = asyncio.create_task(uploads.look_for_doubles())
    return {}


@app.get("/api/removed")
async def removed_music(s=Depends(can_upload)):
    return {"items": [{"token": t, **e, "until": e["at"] + KEEP_REMOVED_DAYS * 86400} for t, e in sorted(uploads.removed.items(), key=lambda x: -x[1]["at"])]}


@app.post("/api/removed")
async def remove_music(request: Request, s=Depends(can_upload)):
    return await uploads.remove(await request.json())


@app.delete("/api/removed/{token}")
async def delete_music_now(token: str, s=Depends(can_upload)):
    await uploads.delete_now(token)
    return {"ok": True}


@app.post("/api/removed/{token}/undo")
async def put_music_back(token: str, s=Depends(can_upload)):
    return await uploads.undo(token)


@app.exception_handler(httpx.HTTPError)
async def upstream_error(request, err):
    log.warning("Upstream error: %s", err)
    return JSONResponse({"detail": "A service behind Home Music didn't respond"}, status_code=502)


@app.get("/")
async def index():
    if BASE_PATH:  # the site's own bar with a tab for each app
        page = (STATIC / "index.html").read_text().replace("<body>", '<body>\n  <script src="/tabs.js"></script>', 1)
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=STATIC), name="static")
