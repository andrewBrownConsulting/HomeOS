#!/usr/bin/env python3
"""Runs the image in every mode with made-up music and checks them. Needs Docker, ffmpeg and Python 3 on Linux.

    python3 music/test/test.py            # builds the image, then runs all parts at the same time
    IMAGE=some-image python3 music/test/test.py uploads    # one part: server, default, uploads, same, close, site, picks, find or tools
"""
import http.client
import json
import multiprocessing
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from tunes import save, tune

HERE = Path(__file__).resolve().parent
IMAGE = os.environ.get("IMAGE", "home-music-test")
HOST = "music.example.com"
LOGIN = {"USERNAME": "tester", "PASSWORD": "test-password"}
failed = []


def sh(*cmd, check=True, **kw):
    r = subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)
    if check and r.returncode:
        raise SystemExit(f"{' '.join(map(str, cmd))}\n{r.stdout}")
    return r.stdout.strip()


def check(what, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok else f"  {detail}"), flush=True)
    if not ok:
        failed.append(what)


def wait(what, fn, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            found = fn()
        except OSError:
            found = None
        if found:
            return found
        time.sleep(1)
    check(what, False, f"nothing after {seconds} seconds")
    raise SystemExit(1)


class App:
    """A running container, reached at its own address because no ports are published."""

    def __init__(self, container, host=None, base=""):
        self.id, self.host, self.base, self.cookie, self.set_cookie = container, host, base, "", ""
        self.connect()

    def connect(self):
        self.ip = sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self.id)
        wait("the app starts", lambda: self.get("/api/health", base="")[0] == 200)

    def get(self, path, method=None, body=None, headers=None, host=None, base=None, data=None):
        h = {"Cookie": self.cookie, **(headers or {})}
        if host or self.host:
            h["Host"] = host or self.host
        if body is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://{self.ip}:8090{self.base if base is None else base}{path}", method=method, headers=h,
                                     data=data if body is None else json.dumps(body).encode())
        try:
            r = urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as err:
            r = err
        data = r.read()
        if "json" in r.headers.get("content-type", "") and "/stream/" not in path:
            data = json.loads(data)
        if r.headers.get("set-cookie"):
            self.set_cookie = r.headers["set-cookie"]
            self.cookie = self.set_cookie.split(";")[0]
        return r.status, data, r.headers

    def redirect(self, path, host=None):
        """Status and Location, without following it."""
        c = http.client.HTTPConnection(self.ip, 8090, timeout=60)
        c.request("GET", path, headers={"Host": host or self.host})
        r = c.getresponse()
        c.close()
        return r.status, r.getheader("location")

    def post(self, path, body=None):
        return self.get(path, "POST", body)

    def login(self):
        return self.post("/api/login", {"username": LOGIN["USERNAME"], "password": LOGIN["PASSWORD"]})[0]

    def sub(self, endpoint, query="", method="GET"):
        return self.get(f"/api/sub/{endpoint}?{query}", method)[1]

    def songs(self):
        return self.sub("search3", "query=&songCount=100").get("searchResult3", {}).get("song", [])

    def playlist(self, pid):
        return [e["title"] for e in self.sub("getPlaylist", f"id={pid}")["playlist"].get("entry", [])]

    def processes(self):
        return sh("docker", "exec", self.id, "ps", "-o", "args")

    def logs(self):
        return sh("docker", "logs", self.id)

    def scans(self):
        return self.logs().count("Finished scanning all libraries")

    def imported(self):
        """How many files Navidrome has read tags from."""
        return sum(map(int, re.findall(r"tracksImported=(\d+)", self.logs())))


def make_song(path, title, seconds=60):
    path.parent.mkdir(parents=True, exist_ok=True)
    sh("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={300 + len(title) * 20}:duration={seconds}",
       "-metadata", f"title={title}", "-metadata", "artist=Test Tones", "-metadata", "album=Sine Waves", path)


def unchanged_page(app):
    page = (HERE.parent / "app/static/index.html").read_bytes()
    check("without BASE_PATH: the page as it is, and a cookie for the whole site",
          app.get("/")[1] == page and "; Path=/;" in app.set_cookie, app.set_cookie)


def under_path(app, song, original, pid):
    """The same library with BASE_PATH=/music: the tunnel leaves /music on every address."""
    print("\nUnder a path (BASE_PATH=/music)")
    check("health answers without the prefix, on any hostname", app.get("/api/health", host="music:8090", base="")[0] == 200)
    check("/music goes to /music/", app.redirect("/music") == (307, "/music/") and app.redirect("/music?a=b") == (307, "/music/?a=b"), app.redirect("/music"))
    check("still refuses any other hostname", app.get("/", host="other.example.com")[0] == 400 and app.redirect("/music", "other.example.com")[0] == 400)
    check("only the exact path counts", app.get("x/api/health")[0] == 404)
    check("the app still needs its own sign-in", app.get("/api/me")[0] == 401)
    check("sign-in works", app.login() == 200 and app.get("/api/me")[0] == 200)
    check("the cookie is only for /music", "; Path=/music;" in app.set_cookie, app.set_cookie)
    status, page, _ = app.get("/")
    page = page.decode()
    check("the page starts with the site's tabs", status == 200 and re.search(r"<body>\s*<script src=\"/tabs.js\"></script>", page) and page.count("tabs.js") == 1)
    links = re.findall(r'(?:src|href)="([^"#]+)"', page.replace("/tabs.js", "#"))
    links += [i["src"] for i in app.get("/manifest.json")[1]["icons"]] + ["sw.js"]
    check("everything the page loads is under /music", len(links) > 8 and all(not x.startswith("/") and app.get(f"/{x}")[0] == 200 for x in links), links)
    script = app.get("/app.js")[1].decode()
    check("the script has no addresses from the top of the site", not re.search(r"""["'`]/(?:api/|sw\.js)""", script))
    status, data, h = app.get(f"/api/stream/{song['id']}", headers={"Range": "bytes=5000-5999"})
    check("a song streams from the middle", status == 206 and data == original[5000:6000] and h["content-range"] == f"bytes 5000-5999/{len(original)}", status)
    status, data, h = app.get(f"/api/cover/al-{song['albumId']}?size=300")
    check("a cover loads", status == 200 and h["content-type"].startswith("image/") and len(data) > 100, (status, h["content-type"]))
    before = app.playlist(pid)
    app.sub("updatePlaylist", f"playlistId={pid}&songIdToAdd={song['id']}", "POST")
    check("a playlist can be changed", app.playlist(pid) == [*before, song["title"]], app.playlist(pid))
    check("the same without the prefix", app.get("/api/me", base="")[0] == 200 and "tabs.js" in app.get("/", base="")[1].decode())
    app.post("/api/logout")
    check("signing out clears that cookie", "Path=/music;" in app.set_cookie and "Max-Age=0" in app.set_cookie, app.set_cookie)


def project(tmp, part, **more):
    """The compose command for compose.yaml with the image that's being tested."""
    (tmp / "image.yaml").write_text(json.dumps({"services": {"music": {"image": IMAGE, "pull_policy": "never", **more}}}))
    return ["docker", "compose", "-p", f"{IMAGE.replace(':', '-')}-{part}", "-f", HERE.parent / "compose.yaml", "-f", tmp / "image.yaml"]


def server_mode(tmp):
    print("\nServer mode (compose.yaml, DOWNLOADS=off)")
    music = tmp / "server"
    for t in ("First", "Second", "Third"):
        make_song(music / "Test Tones" / "Sine Waves" / f"{t}.mp3", t)
    env = {**os.environ, **LOGIN, "PUBLIC_HOST": HOST, "FILES_DIR": str(music)}
    compose = project(tmp, "server")
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        cid = sh(*compose, "ps", "-q", "music", env=env)
        contract = json.loads((HERE.parent / "homeos.json").read_text())
        app = App(cid, HOST)
        check("starts without Soulseek settings", True)
        check("the health route needs no sign-in", app.get(contract["health"], host="music:8090")[0] == 200)
        check("slskd isn't running", "slskd" not in app.processes(), app.processes())
        check("no ports are published", not sh("docker", "port", cid))
        check("answers to PUBLIC_HOST", app.get("/")[0] == 200)
        check("refuses any other hostname", app.get("/", host="other.example.com")[0] == 400 and app.get("/api/me", host=app.ip)[0] == 400)
        check("the app still needs its own sign-in", app.get("/api/me")[0] == 401 and app.get("/api/downloads", "POST", {})[0] == 401)
        check("wrong password is refused", app.post("/api/login", {"username": "tester", "password": "no"})[0] == 401)
        check("the username and password work", app.login() == 200)
        unchanged_page(app)
        check("the page is told downloads are off", app.get("/api/me")[1]["downloads"] is False)
        check("adding and removing music is off", app.get("/api/me")[1]["uploads"] is False and app.post("/api/removed", {"song_id": "x"})[0] == 403
              and app.get(f"/api/upload/{uuid.uuid4()}?start=0&size=1", "POST", data=b"x")[0] == 403 and not (music / ".home-music").exists())

        wait("the first scan finishes", lambda: "Library index: 3 titles" in app.logs())
        songs = app.songs()
        check("songs are listed", len(songs) == 3)
        check("search finds a song", [s["title"] for s in app.sub("search3", "query=second")["searchResult3"]["song"]] == ["Second"])
        song = next(s for s in songs if s["title"] == "First")
        original = (music / "Test Tones/Sine Waves/First.mp3").read_bytes()
        status, data, _ = app.get(f"/api/stream/{song['id']}")
        check("a song streams, byte for byte", status == 200 and data == original, status)
        middle = len(original) // 2
        status, data, h = app.get(f"/api/stream/{song['id']}", headers={"Range": f"bytes={middle}-{middle + 999}"})
        check("a song streams from the middle", status == 206 and data == original[middle:middle + 1000]
              and h["content-range"] == f"bytes {middle}-{middle + 999}/{len(original)}", (status, h.get("content-range")))

        wanted = {"title": "Not Here", "artist": "Nobody"}
        ids = "&".join(f"songId={s['id']}" for s in songs)
        pid = app.sub("createPlaylist", f"name=Keep+me&{ids}", "POST")["playlist"]["id"]
        for name, path, body in (
                ("download a song", "/api/downloads", {"kind": "track", **wanted}),
                ("download an album", "/api/downloads", {"kind": "album", "deezer_id": 1, **wanted}),
                ("download from YouTube", "/api/downloads", {"kind": "track", "source": "youtube", **wanted}),
                ("rest of an album", "/api/catalog/album/1/get-missing", None),
                ("everything by an artist", "/api/catalog/artist/1/get-all", None),
                ("add a recommendation", "/api/for-you/add", wanted),
                ("add all recommendations", "/api/for-you/add-all", None),
                ("a missing song for a playlist", f"/api/playlist-suggestions/{pid}/add", wanted),
                ("remove duplicate files", "/api/duplicates/remove", None)):
            status, data, _ = app.post(path, body)
            check(f"refused: {name}", status == 403 and data["detail"] == "Downloads are turned off on this server", (status, data))
        check("a song you have can still be added to a playlist",
              app.post(f"/api/playlist-suggestions/{pid}/add", {"title": "First", "artist": "Test Tones"})[1].get("added") is True)

        few = app.sub("createPlaylist", f"name=Few&songId={song['id']}", "POST")["playlist"]["id"]
        ideas = lambda: app.get(f"/api/playlist-suggestions/{few}")[1]
        at_first = ideas()
        got = wait("songs are picked for the playlist", lambda: (d := ideas())["items"] and not d["building"] and d)
        check("a playlist gets songs from the library, without an AI server", at_first["building"] and not got["ai"] and {t["title"] for t in got["items"]} == {"Second", "Third"} and all(t["song_id"] for t in got["items"]), got)
        check("one of them is added", app.post(f"/api/playlist-suggestions/{few}/add", got["items"][0])[1].get("added") is True and app.playlist(few) == ["First", got["items"][0]["title"]])
        check("and isn't offered any more", got["items"][0]["title"] not in {t["title"] for t in ideas()["items"]})
        check("other songs can be asked for", app.post(f"/api/playlist-suggestions/{few}/refresh")[1] == {"building": True})
        wait("they are picked", lambda: not ideas()["building"])
        app.sub("deletePlaylist", f"id={few}", "POST")

        started = int(time.time())
        app.post("/api/scrobble", {"id": song["id"], "submission": True, "started": started})
        check("plays are counted", app.sub("getSong", f"id={song['id']}")["song"].get("playCount") == 1)
        check("favourites work", app.sub("star", f"id={song['id']}", "POST").get("status") == "ok")
        status, data, _ = app.get("/api/storage")
        check("the storage page works", status == 200 and data["files"] == 3 and data["total"] == sum(f.stat().st_size for f in music.rglob("*.mp3")), data)
        check("recommendations answer", app.get("/api/recommendations")[0] == 200 and app.get("/api/for-you")[0] == 200)
        check("the music folder is read-only", "Read-only" in sh("docker", "exec", cid, "touch", "/music/x", check=False))
        check("nothing was written to the music folder", len([f for f in music.rglob("*") if f.is_file()]) == 3)

        def intact():
            s = app.sub("getSong", f"id={song['id']}")["song"]
            now = len(app.songs()), sorted(app.playlist(pid)), s.get("playCount"), "starred" in s
            return now == (3, ["First", "Second", "Third"], 1, True) or print("     ", now)

        def restart():
            sh(*compose, "restart", env=env)
            app.connect()

        # an emptied folder, then one where only the folders are left, then the music comes back
        shutil.move(music / "Test Tones", tmp / "away")
        scans, read = app.scans(), app.imported()
        restart()
        wait("the empty folder is noticed", lambda: app.logs().count("keeping the library as it is") == 1)
        check("empty music folder: no scan, and songs, playlist, plays and favourites are kept", app.scans() == scans and intact())
        status, data, _ = app.get(f"/api/stream/{song['id']}")
        check("empty music folder: playing a song fails without losing it", data != original and intact())
        (music / "Test Tones" / "Sine Waves").mkdir(parents=True)
        restart()
        wait("the folder without songs is noticed", lambda: app.logs().count("keeping the library as it is") == 2)
        check("folders but no songs: still kept", app.scans() == scans and intact())
        shutil.rmtree(music / "Test Tones")
        restart()
        wait("the empty folder is noticed again", lambda: app.logs().count("keeping the library as it is") == 3)
        shutil.move(tmp / "away", music / "Test Tones")  # nobody restarts it now
        wait("the app restarts by itself", lambda: "restarting to use it" in app.logs())
        time.sleep(5)
        app.connect()
        wait("scanning starts again", lambda: app.scans() > scans)
        check("music back: everything is there and plays", intact() and app.get(f"/api/stream/{song['id']}")[1] == original)
        check("no file was read again for it", app.imported() == read, (read, app.imported()))
        make_song(music / "Test Tones" / "Sine Waves" / "Fourth.mp3", "Fourth")
        restart()
        check("new music is picked up", bool(wait("new music is picked up", lambda: len(app.songs()) == 4)))

        env["BASE_PATH"] = "/music"
        sh(*compose, "up", "-d", "--no-build", env=env)
        under_path(App(sh(*compose, "ps", "-q", "music", env=env), HOST, "/music"), song, original, pid)
    finally:
        sh(*compose, "down", "-v", env=env, check=False)


def default_mode(tmp):
    print("\nDefault mode (as in docker-compose.yml)")
    music, data = tmp / "music", tmp / "data"
    make_song(music / "Test Tones" / "Sine Waves" / "First.mp3", "First")
    data.mkdir()
    run = ["docker", "run", "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/data", "-v", f"{music}:/music", "-v", f"{data}:/data"]
    login = [x for k, v in LOGIN.items() for x in ("-e", f"{k}={v}")]
    out = sh(*run, "--rm", *login, IMAGE, check=False)
    check("still asks for the Soulseek settings", "Set SOULSEEK_USERNAME, then start Home Music again." in out, out[-300:])
    cid = sh(*run, "-d", *login, "-e", "SOULSEEK_USERNAME=home-music-test", "-e", "SOULSEEK_PASSWORD=x",
             "-e", "SLSKD_NO_CONNECT=true", "-e", "YOUTUBE_FALLBACK=false",  # stay off the real networks
             "-e", "SLSKD_HTTP_IP_ADDRESS=0.0.0.0", "-e", "SLSKD_SLSK_LISTEN_IP_ADDRESS=0.0.0.0", IMAGE)  # works without IPv6 too
    try:
        app = App(cid)
        check("starts, on any hostname", app.get("/", host="whatever.example.com")[0] == 200)
        wait("slskd answers", lambda: sh("docker", "exec", cid, "curl", "-s", "http://127.0.0.1:5030/health", check=False))
        check("slskd is running", "./slskd" in app.processes(), app.processes())
        check("the download folders are made", (music / "Soulseek").is_dir() and (music / "YouTube").is_dir())
        check("sign-in works", app.login() == 200)
        unchanged_page(app)
        check("the page shows downloads", app.get("/api/me")[1]["downloads"] is True)
        song = wait("songs are listed", app.songs)[0]
        original = (music / "Test Tones/Sine Waves/First.mp3").read_bytes()
        check("a song streams from the middle", app.get(f"/api/stream/{song['id']}", headers={"Range": "bytes=5000-5999"})[1] == original[5000:6000])
        status, job, _ = app.post("/api/downloads", {"kind": "track", "title": "Not Here", "artist": "Nobody"})
        check("a download is accepted", status == 200 and job.get("status") in ("queued", "searching"), (status, job))
        check("and shows up under Downloads", [j["title"] for j in app.get("/api/downloads")[1]["jobs"]] == ["Not Here"])
        wait("the download is worked on", lambda: app.get("/api/downloads")[1]["jobs"][0]["status"] != "queued")
        check("duplicates can be cleaned up", app.post("/api/duplicates/remove")[0] == 200)
        status, d, _ = app.get("/api/storage")
        check("the storage page works", status == 200 and d["files"] == 1 and d["total"] == len(original), d)
    finally:
        sh("docker", "rm", "-f", "-v", cid)


def tone(path, hz, *tags, seconds=2, codec=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    sh("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={seconds}",
       *codec, *[x for t in tags for x in ("-metadata", t)], path)
    return path.read_bytes()


def half(app, uid, data, size):
    """Starts sending all of `data` but hangs up in the middle."""
    s = socket.create_connection((app.ip, 8090))
    s.sendall((f"POST {app.base}/api/upload/{uid}?start=0&size={size} HTTP/1.1\r\nHost: {app.host}\r\nCookie: {app.cookie}\r\n"
               f"Content-Length: {len(data)}\r\n\r\n").encode() + data[:len(data) // 2])
    time.sleep(1)
    s.close()
    time.sleep(1)


def add(app, data, path, piece=100000, uid=None, folder=None):
    """Sends a file the way the page does."""
    uid = uid or str(uuid.uuid4())
    status, r, _ = app.get(f"/api/upload/{uid}?size={len(data)}")
    while status == 200 and r["have"] < len(data):
        status, r, _ = app.get(f"/api/upload/{uid}?start={r['have']}&size={len(data)}", "POST", data=data[r["have"]:r["have"] + piece],
                               headers={"Content-Type": "application/octet-stream"})
    if status == 200:
        status, r, _ = app.post(f"/api/upload/{uid}/finish", {"size": len(data), "path": path, "folder": folder})
    return status, r


def meanwhile(fn, *args):
    """Runs something in the background; call what this returns to wait for its answer."""
    got = []
    t = threading.Thread(target=lambda: got.append(fn(*args)))
    t.start()
    return lambda: t.join() or got[0]


def files(music):
    return sorted(str(f.relative_to(music)) for f in music.rglob("*") if f.is_file() and ".home-music" not in f.parts)


def uploads_mode(tmp):
    print("\nAdding music (UPLOADS=on, DOWNLOADS=off)")
    music, made = tmp / "uploads", tmp / "made"
    music.mkdir()
    env = {**os.environ, **LOGIN, "PUBLIC_HOST": HOST, "FILES_DIR": str(music), "UPLOADS": "on", "MUSIC_READ_ONLY": "false", "APP_USER": "0:0"}
    compose = project(tmp, "uploads", environment={"UPLOAD_SPARE_MB": "${SPARE:-100}"})
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        cid = sh(*compose, "ps", "-q", "music", env=env)
        app = App(cid, HOST)
        check("adding needs a sign-in", add(app, b"x", "x.mp3")[0] == 401 and app.get("/api/removed")[0] == 401)
        app.login()
        check("starts with an empty folder, and the page is told", app.get("/api/me")[1]["uploads"] is True and app.songs() == [])
        wait("the folder gets its mark", lambda: (music / ".home-music").is_dir())

        def show():
            return app.post("/api/uploads/show")[1].get("done") is True

        def titles():
            return sorted(s["title"] for s in app.songs())

        one = tone(made / "one.mp3", 300, "title=One", "artist=Test Tones", "album=Sine Waves", "track=1/9", seconds=30)
        scans = app.scans()
        uid = str(uuid.uuid4())
        app.get(f"/api/upload/{uid}?size={len(one)}")
        half(app, uid, one, len(one))
        have = app.get(f"/api/upload/{uid}?size={len(one)}")[1]["have"]
        check("a dropped connection keeps what had arrived", 0 < have < len(one), (have, len(one)))
        check("a piece from the wrong place is refused", app.get(f"/api/upload/{uid}?start={have + 5}&size={len(one)}", "POST", data=b"x")[0] == 409)
        check("half a song can't be finished", app.post(f"/api/upload/{uid}/finish", {"size": len(one), "path": "one.mp3"})[0] == 409 and files(music) == [])
        status, r = add(app, one, "one.mp3", uid=uid)
        check("sending goes on from there, in pieces", status == 200 and r["status"] == "added", (status, r))
        check("filed as Artist/Album/NN Title, byte for byte", files(music) == ["Test Tones/Sine Waves/01 One.mp3"]
              and (music / "Test Tones/Sine Waves/01 One.mp3").read_bytes() == one, files(music))
        check("finishing twice gives the same answer", app.post(f"/api/upload/{uid}/finish", {"size": len(one), "path": "one.mp3"})[1] == r)
        started = time.time()
        check("the first song of an empty library shows within seconds", show() and titles() == ["One"] and time.time() - started < 15, (titles(), time.time() - started))

        check("the same song again is stored once", add(app, one, "copy/other name.mp3")[1]["status"] == "same" and len(files(music)) == 1, files(music))
        other = tone(made / "other.mp3", 500, "title=One", "artist=Test Tones", "album=Sine Waves", "track=1/9")
        check("another song with the same name doesn't replace it", add(app, other, "one.mp3")[1]["status"] == "added"
              and (music / "Test Tones/Sine Waves/01 One.mp3").read_bytes() == one and (music / "Test Tones/Sine Waves/01 One (2).mp3").read_bytes() == other, files(music))

        for ext, codec in (("m4a", ("-c:a", "aac")), ("aac", ("-c:a", "aac")), ("flac", ()), ("ogg", ("-c:a", "flac")), ("opus", ("-c:a", "libopus")), ("wav", ()), ("aiff", ())):
            if ext == "opus" and "libopus" not in sh("ffmpeg", "-hide_banner", "-encoders"):
                continue
            data = tone(made / f"kind.{ext}", 600, codec=codec)
            status, r = add(app, data, f"Kinds/All Of Them/07 - {ext} song.{ext}")
            check(f"{ext}: taken, and named after its folders without tags", r.get("status") == "added" and (music / f"Kinds/All Of Them/07 {ext} song.{ext}").is_file(), (status, r))
        video = made / "video.mp4"
        sh("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=5", "-pix_fmt", "yuv420p", video)
        m4a = (made / "kind.m4a").read_bytes()
        jpg = made / "cover.jpg"
        sh("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=orange:size=300x300", "-frames:v", "1", "-update", "1", jpg)
        before = files(music)
        for what, data, why in (("text called .mp3", b"hello " * 5000, "isn't a music file"), ("noise called .mp3", os.urandom(300000), "music"),
                                ("a protected iTunes song", m4a.replace(b"mp4a", b"drms", 1), "protected by iTunes"), ("a video called .m4a", video.read_bytes(), "video"),
                                ("a picture called .mp3", jpg.read_bytes(), "picture"), ("the front of a song only", b"ID3\x04\0\0\0\0\0\0", "isn't a music file"),
                                ("a web page that wants other files", b"#EXTM3U\nfile:///data/app/engine-password\n", "isn't a music file")):
            status, r = add(app, data, f"Bad/Bad/{what}.mp3")
            check(f"skipped, saying why: {what}", r.get("status") == "skipped" and why in r["why"], (status, r))
        check("a wrong name doesn't matter if it's music", add(app, tone(made / "x.flac", 700, "title=Flac", "artist=A", "album=B"), "x.mp3")[1]["status"] == "added"
              and (music / "A/B/Flac.flac").is_file())
        check("too big is refused before anything is sent", app.get(f"/api/upload/{uuid.uuid4()}?size={3 * 2**30}")[0] == 413)
        check("nothing else was written", files(music) == sorted([*before, "A/B/Flac.flac"]), files(music))

        nasty = tone(made / "nasty.mp3", 800, "title=../../..", "artist=/etc/passwd", "album=.hidden\u202e" + "é" * 300, "track=99999")
        r = add(app, nasty, "../../../../etc/cron.d/x\x00\n.mp3")[1]
        path = Path(r.get("folder", ""))
        check("nasty tags stay inside the music folder", r["status"] == "added" and path.parts[0] == "_etc_passwd" and path.parts[1].startswith("hidden é")
              and len(path.parts[1].encode()) <= 150 and (music / path / ".._...mp3").exists() or [f for f in files(music) if f.startswith("_etc_passwd/hidden")], r)
        r = add(app, tone(made / "plain.mp3", 810), "../../..\\..\\up/..hidden/<b>x|?*.mp3")[1]
        check("nasty file names do too", r["status"] == "added" and r["folder"] == "up/hidden" and (music / "up/hidden/_b_x___.mp3").is_file(), (r, files(music)))
        check("nothing landed outside", not any((tmp / x).exists() for x in ("etc", "up")) and sh("docker", "exec", cid, "sh", "-c", "ls /etc/cron.d 2>/dev/null | wc -l") == "0")
        names = {"03. Band - Song.mp3": ("Band", "Unknown Album", "03 Song.mp3"), "Duo/Twins/CD1/01 Gamma.mp3": ("Duo", "Twins", "01 Gamma.mp3"), "Duo/Twins/Disc 02 - Live/01 Delta.mp3": ("Duo", "Twins", "2-01 Delta.mp3"),
                 "Twins/CD2/01 Delta.mp3": ("Unknown Artist", "Twins", "2-01 Delta.mp3"), "CD1/Song.mp3": ("Unknown Artist", "CD1", "Song.mp3"), "7 Rings.mp3": ("Unknown Artist", "Unknown Album", "7 Rings.mp3"),
                 "50 Cent - Song.mp3": ("50 Cent", "Unknown Album", "Song.mp3"), "1-02 Song.mp3": ("Unknown Artist", "Unknown Album", "02 Song.mp3"),
                 "Band/Record/12 Song.mp3": ("Band", "Record", "12 Song.mp3"), "Record/Song.mp3": ("Unknown Artist", "Record", "Song.mp3"), "1999.mp3": ("Unknown Artist", "Unknown Album", "1999.mp3")}
        got = json.loads(sh("docker", "exec", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "SLSKD_DIR=/music/Soulseek", cid, "python3", "-c", "import sys, json; sys.path.insert(0, '/app'); import server\n"
                            f"print(json.dumps({{n: [*server.place_for({{}}, n, '.mp3')[0].parts, server.place_for({{}}, n, '.mp3')[1]] for n in {list(names)!r}}}))"))
        check("names without tags are read sensibly", got == {k: list(v) for k, v in names.items()}, got)

        cover = jpg.read_bytes()
        check("a cover is kept beside its songs", add(app, cover, "Any/Folder.jpg", folder="Test Tones/Sine Waves")[1]["status"] == "added"
              and (music / "Test Tones/Sine Waves/folder.jpg").read_bytes() == cover)
        for what, folder, path in (("outside the music", "../made", "cover.jpg"), ("in the hidden folder", ".home-music/coming", "cover.jpg"), ("under another name", "Test Tones/Sine Waves", "me.jpg")):
            check(f"no picture {what}", add(app, cover, path, folder=folder)[1]["status"] == "skipped")
        sh("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:size=300x300", "-frames:v", "1", "-update", "1", made / "blue.jpg")
        check("a cover that's there isn't replaced", add(app, (made / "blue.jpg").read_bytes(), "folder.jpg", folder="Test Tones/Sine Waves")[1]["status"] == "same"
              and (music / "Test Tones/Sine Waves/folder.jpg").read_bytes() == cover)

        def mixed(name, *singers):
            return [add(app, tone(made / f"{name}{i}.mp3", 400 + 7 * i + len(name), f"title={who} Song", f"artist={who}", f"album={name}", f"track={i}"), f"mix/{name}/{i}.mp3")[1]["file"]
                    for i, who in enumerate(singers, 1)]

        def together(sent):
            return app.post("/api/uploads/together", {"files": sent})[1]["files"]

        sent = mixed("Party Hits", "Ann", "Bob", "Cat")
        now = together(sent)
        check("a mixed album goes under Various Artists", sent[0] == "Ann/Party Hits/01 Ann Song.mp3" and list(now) == sent
              and sorted(now.values()) == [f"Various Artists/Party Hits/0{i} {w} Song.mp3" for i, w in ((1, "Ann"), (2, "Bob"), (3, "Cat"))]
              and all((music / f).is_file() for f in now.values()) and not any((music / f).parent.parent.exists() for f in sent), now)
        check("asking again gives the same answer", together(sent) == now)
        check("a song of it that's sent again is known", add(app, (made / "Party Hits1.mp3").read_bytes(), "x.mp3")[1] == {
            "status": "same", "folder": "Various Artists/Party Hits", "file": now[sent[0]], "title": "Ann Song", "artist": "Ann"})
        check("one with a guest goes under its main artist", set(together(mixed("Mostly Dee", "Dee", "Dee", "Eve")).values()) == {f"Dee/Mostly Dee/0{i} {w} Song.mp3" for i, w in ((1, "Dee"), (2, "Dee"), (3, "Eve"))})
        two = [add(app, tone(made / f"best{i}.mp3", 950 + i, "title=Hit", f"artist={w}", "album=Best Of", "track=1"), f"mix/{w}.mp3")[1]["file"] for i, w in enumerate(("Fay", "Gus"))]
        check("two albums with the same name stay apart", list(together(two).values()) == two and all((music / f).is_file() for f in two))
        check("nothing outside the music is touched", together(["/etc/a/passwd.mp3", "../made/one.mp3", ".home-music/coming/x.mp3", "x"]) == {})
        for i, name in ((1, "Gamma"), (2, "Delta")):
            add(app, tone(made / f"cd{i}.mp3", 960 + i), f"Duo/Twins/CD{i}/01 {name}.mp3")

        scans = app.scans()
        check("one look at the folder for the whole batch", show() and app.scans() == scans + 1, app.scans() - scans)
        found = {s["title"]: s for s in app.songs()}
        check("every song shows, with its folder names as tags", {"wav song", "aiff song", "m4a song", "flac song", "aac song", "ogg song"} <= set(found)
              and all(found[f"{e} song"]["artist"] == "Kinds" and found[f"{e} song"]["album"] == "All Of Them" for e in ("wav", "aiff", "m4a", "flac", "aac", "ogg")), sorted(found))
        raw = app.get(f"/api/stream/{found['aac song']['id']}")[1]
        check("a plain .aac keeps its music behind the tags", raw.startswith(b"ID3") and raw.endswith((made / "kind.aac").read_bytes()))
        albums = {a["name"]: (a["artist"], a["songCount"]) for a in app.sub("getAlbumList2", "type=newest&size=100")["albumList2"]["album"]}
        check("mixed albums and sets of discs show as one album", [albums.get(a) for a in ("Party Hits", "Mostly Dee", "Twins")] == [("Various Artists", 3), ("Dee", 3), ("Duo", 2)]
              and [(found[t]["track"], found[t].get("discNumber")) for t in ("Gamma", "Delta")] == [(1, 1), (1, 2)], albums)
        first = next(s for s in app.songs() if s["title"] == "One" and s["duration"] > 20)
        check("a song plays", app.get(f"/api/stream/{first['id']}")[1] == one)
        check("nothing is left behind", sh("docker", "exec", cid, "sh", "-c", "ls /data/app/uploads /music/.home-music/coming | grep -v :") == "")
        check("cancelling removes what was sent", app.get(f"/api/upload/{uid[:-4]}0000?start=0&size=50", "POST", data=b"x" * 20)[1] == {"have": 20}
              and app.get(f"/api/upload/{uid[:-4]}0000", "DELETE")[0] == 200 and app.get(f"/api/upload/{uid[:-4]}0000?size=50")[1] == {"have": 0})

        # removing, and getting it back
        app.post("/api/scrobble", {"id": first["id"], "submission": True, "started": int(time.time())})
        pid = app.sub("createPlaylist", f"name=Keep&songId={first['id']}", "POST")["playlist"]["id"]
        everything = files(music)
        status, gone, _ = app.post("/api/removed", {"song_id": first["id"]})
        check("a song can be removed", status == 200 and "Test Tones/Sine Waves/01 One.mp3" not in files(music) and first["id"] not in [s["id"] for s in app.songs()], gone)
        check("undo brings it back, with its plays and playlist", app.post(f"/api/removed/{urllib.parse.quote(gone['token'])}/undo")[0] == 200 and files(music) == everything
              and app.sub("getSong", f"id={first['id']}")["song"].get("playCount") == 1 and app.playlist(pid) == ["One"], files(music))
        status, gone, _ = app.post("/api/removed", {"album_id": first["albumId"]})
        check("an album can be removed, with its cover and folder", status == 200 and gone["songs"] == 2 and not (music / "Test Tones").exists(), (gone, files(music)))
        check("it's listed for 30 days", [(r["title"], r["songs"], round((r["until"] - r["at"]) / 86400)) for r in app.get("/api/removed")[1]["items"]] == [("Sine Waves", 2, 30)])
        check("undo brings the album back", app.post(f"/api/removed/{urllib.parse.quote(gone['token'])}/undo")[0] == 200 and files(music) == everything, files(music))
        status, gone, _ = app.post("/api/removed", {"song_id": app.songs()[0]["id"]})
        forever = f"/api/removed/{urllib.parse.quote(gone['token'])}"
        check("deleting for good is refused for made-up names", app.get("/api/removed/x", "DELETE")[0] == 404 and app.get("/api/removed/..%2f..%2fArt", "DELETE")[0] >= 400)
        app.post(forever + "/undo")
        check("what was put back can't be deleted for good by its old name", app.get(forever, "DELETE")[0] == 404 and files(music) == everything, files(music))
        spare = tone(made / "spare.mp3", 987, "title=Spare", "artist=Spare", "album=Spare")
        add(app, spare, "spare.mp3")
        show()
        gone = app.post("/api/removed", {"song_id": next(s["id"] for s in app.songs() if s["title"] == "Spare")})[1]
        forever = f"/api/removed/{urllib.parse.quote(gone['token'])}"
        check("a song can be deleted for good, and only that one", app.get(forever, "DELETE")[0] == 200 and not (music / ".home-music/removed" / gone["token"]).exists()
              and app.get("/api/removed")[1]["items"] == [] and app.post(forever + "/undo")[0] == 404 and files(music) == everything, files(music))
        check("a made-up undo is refused", app.post("/api/removed/..%2f..%2fA/undo")[0] >= 400 and app.post("/api/removed/x/undo")[0] == 404)
        def undo(token):
            return app.post(f"/api/removed/{urllib.parse.quote(token)}/undo")[0]

        def remove(title, artist="Art"):
            return app.post("/api/removed", {"song_id": next(s["id"] for s in app.songs() if s["title"] == title and s["artist"] == artist)})

        def waiting():
            return [x["token"] for x in app.get("/api/removed")[1]["items"]]

        poor, good = (tone(made / f"{n}.mp3", hz, "title=Song", "artist=Art", "album=Alb") for n, hz in (("poor", 310), ("good", 320)))
        add(app, poor, "poor.mp3")
        show()
        gone = remove("Song")[1]
        check("a better copy takes the place of a removed one", add(app, good, "good.mp3")[1]["file"] == "Art/Alb/Song.mp3")
        check("undo then keeps both", undo(gone["token"]) == 200 and (music / "Art/Alb/Song.mp3").read_bytes() == good and (music / "Art/Alb/Song (2).mp3").read_bytes() == poor
              and not (music / ".home-music/removed" / gone["token"]).exists() and waiting() == [], files(music))
        for _ in range(2):
            remove("Song")
        r = [add(app, d, "x.mp3")[1] for d in (good, poor)]
        check("a removed song can be sent again, and isn't taken for the one in its place", [x["status"] for x in r] == ["added", "added"], r)
        check("undo when it's there already changes nothing", [undo(t) for t in waiting()] == [200, 200] and [f for f in files(music) if f.startswith("Art/")] == ["Art/Alb/Song (2).mp3", "Art/Alb/Song.mp3"], files(music))
        gone = remove("Song")[1]
        shutil.rmtree(music / ".home-music/removed" / gone["token"])
        check("undo says so when nothing is left to put back", undo(gone["token"]) == 404 and waiting() == [])
        show()

        b = next(s for s in app.songs() if s["title"] == "Flac")
        app.post("/api/removed", {"song_id": b["id"]})
        away = music / ".home-music/removed"
        old = next(away.iterdir())
        for days in (29, 32):
            shutil.copytree(old, away / (time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400)) + " test"))

        # the drive goes away
        hidden = tmp / "gone"

        def vanish():
            hidden.mkdir()
            for f in list(music.iterdir()):
                shutil.move(f, hidden / f.name)

        def come_back():
            for f in list(hidden.iterdir()):
                shutil.move(f, music / f.name)
            hidden.rmdir()

        # while something else is being put away slowly
        sh("docker", "exec", cid, "sh", "-c", "mv /usr/bin/ffprobe /usr/bin/ffprobe-real; printf '#!/bin/sh\\n[ -e /tmp/slow ] && sleep 6\\nexec ffprobe-real \"$@\"\\n' > /usr/bin/ffprobe; chmod +x /usr/bin/ffprobe; touch /tmp/slow")
        big, uid = tone(made / "big.wav", 330, "title=Big", "artist=Art", "album=Large", seconds=20), str(uuid.uuid4())
        app.get(f"/api/upload/{uid}?start=0&size={len(big)}", "POST", data=big)
        ending = meanwhile(app.post, f"/api/upload/{uid}/finish", {"size": len(big), "path": "big.wav"})
        time.sleep(2)
        status = app.get(f"/api/upload/{uid}?start=1000&size={len(big)}", "POST", data=b"x" * 1000)[0]
        check("a late piece can't damage a song that's being put away", status == 409 and ending()[1]["status"] == "added" and (music / "Art/Large/Big.wav").read_bytes() == big, status)
        sh("docker", "exec", cid, "rm", "/tmp/slow")
        show()
        gone, before = remove("Big")[1]["token"], waiting()
        sh("docker", "exec", cid, "touch", "/tmp/slow")
        for what, ask in (("undo", lambda: undo(gone)), ("removing", lambda: app.post("/api/removed", {"song_id": first["id"]})[0])):
            ending = meanwhile(add, app, tone(made / f"wait-{what}.mp3", 340, f"title={what}", "artist=Art", "album=Wait"), "x.mp3")
            time.sleep(2)
            asked = meanwhile(ask)
            time.sleep(1)
            vanish()
            answers = asked(), ending()[0]
            check(f"drive lost while {what} waits: says so, and the list stays right", answers == (503, 503) and waiting() == before, (answers, waiting(), before))
            come_back()
        sh("docker", "exec", cid, "rm", "/tmp/slow")
        check("drive back: undo still works", undo(gone) == 200 and (music / "Art/Large/Big.wav").read_bytes() == big and (music / "Test Tones/Sine Waves/01 One.mp3").is_file() and gone not in waiting())
        show()

        library, scans = titles(), app.scans()
        vanish()
        late, uid = tone(made / "late.mp3", 900, "title=Late", "artist=A", "album=B"), str(uuid.uuid4())
        status, r = add(app, late, "late.mp3", uid=uid)
        check("drive missing: says so and writes nothing", status == 503 and "isn't connected" in r["detail"] and list(music.iterdir()) == [], (status, r))
        check("drive missing: the song waits here", app.get(f"/api/upload/{uid}?size={len(late)}")[1]["have"] == len(late))
        check("drive missing: removing is refused too", app.post("/api/removed", {"song_id": first["id"]})[0] == 503)
        sh(*compose, "restart", env=env)
        app.connect()
        wait("the missing folder is noticed", lambda: "keeping the library as it is" in app.logs())
        check("drive missing at the start: the library is kept", titles() == library and app.scans() == scans and list(music.iterdir()) == [])
        check("drive missing at the start: songs still wait", add(app, late, "late.mp3", uid=uid)[0] == 503)
        come_back()
        wait("the app restarts by itself", lambda: "restarting to use it" in app.logs())
        time.sleep(5)
        app.connect()
        check("drive back: the waiting song is added without sending it again", add(app, late, "late.mp3", uid=uid, piece=0)[1].get("status") == "added")
        check("drive back: everything shows", bool(wait("it shows", lambda: show() and titles() == sorted([*library, "Late"]))), titles())
        kept = [d.name for d in away.iterdir()]
        wait("removed music is tidied up", lambda: len(list(away.iterdir())) == 2)
        check("removed music goes after 30 days and not before", old.is_dir() and sorted(d.name.split()[1] for d in away.iterdir()) == sorted([old.name.split()[1], "test"]), kept)

        # nothing left, and starting over
        for album in {s["albumId"] for s in app.songs()}:
            app.post("/api/removed", {"album_id": album})
        check("the last album can be removed", files(music) == [] and wait("it's empty", lambda: show() and not app.songs(), 30), titles())
        sh(*compose, "restart", env=env)
        app.connect()
        check("and music can be added again", add(app, one, "one.mp3")[1]["status"] == "added" and show() and titles() == ["One"], titles())

        env["SPARE"] = "999999999"
        sh(*compose, "up", "-d", "--no-build", env=env)
        app = App(sh(*compose, "ps", "-q", "music", env=env), HOST)
        app.login()
        status, r = add(app, late, "late.mp3")
        check("refused when the server is nearly full", status == 507 and "nearly full" in r["detail"], (status, r))
        check("no errors in the log", "Traceback" not in app.logs(), app.logs()[-1500:])
    finally:
        sh(*compose, "down", "-v", env=env, check=False)


RIDE = ("title=Hitchin' A Ride", "artist=Green Dye", "album=Nimrod")
TUNES = {"ride": (1,), "ride at the bbc": (1, 41, 1), "ride faster": (1, 40, 2, True, .003), "ride instrumental": (1, 40, 0, False), "ride by others": (1, 40, 3),
         "poor": (2,), "fresh": (3,), "fresh 2": (4,), "fresh 3": (5,), "blood": (6,), "blood 2": (7,), "loose": (8, 47), "gone": (9,), "short": (10, 6)}


def studio(made, tunes):
    """The sounds of these songs, and what makes files of them."""
    with ProcessPoolExecutor(2, multiprocessing.get_context("fork")) as pool:
        sounds = dict(zip(tunes, pool.map(tune, *zip(*[(*a, *(40, 0, True, 0.0)[len(a) - 1:]) for a in tunes.values()]))))

    def song(name, file, *tags, options=(), folder=made):
        return save(sounds[name], folder / file, "-ar", "48000" if file.endswith("opus") else "44100", "-ac", "2", *options, *[x for t in tags for x in ("-metadata", t)])
    return sounds, song


def listener(cid, app):
    """Counts what is listened to, and can make it slow or broken, or like a drive that drops off halfway."""
    script = """#!/bin/sh
case "$*" in *s16le*)
  echo "$*" >> /tmp/heard
  [ -e /tmp/broken ] && exit 1
  [ -e /tmp/slow ] && sleep 6
  case "$*" in *file:/music/*) [ -e /tmp/dropped ] && echo "Error during demuxing: I/O error" >&2;; esac;;
esac
exec ffmpeg-real "$@"
"""
    sh("docker", "exec", cid, "sh", "-c", 'mv /usr/bin/ffmpeg /usr/bin/ffmpeg-real; printf %s "$1" > /usr/bin/ffmpeg; chmod +x /usr/bin/ffmpeg; touch /tmp/heard', "-", script)

    def heard():
        """The songs in the music folder that were read since the last time, and how many of the new ones."""
        lines = sh("docker", "exec", cid, "sh", "-c", "cat /tmp/heard; : > /tmp/heard").splitlines()
        return sorted(x.split("file:/music/")[1].split(" -map ")[0] for x in lines if "file:/music/" in x), sum("file:/music/" not in x for x in lines)

    def send(path, name=None, **more):
        uid, data = str(uuid.uuid4()), path.read_bytes()
        app.get(f"/api/upload/{uid}?start=0&size={len(data)}", "POST", data=data)
        return app.post(f"/api/upload/{uid}/finish", {"size": len(data), "path": name or path.name, **more})[1]
    return heard, send


def have(r, title, album, better=False):
    return r.get("status") == "have" and (r["there"]["title"], r["there"]["album"], r["better"]) == (title, album, better)


def same_mode(tmp):
    print("\nThe same recording twice (UPLOADS=on)")
    music, made = tmp / "same", tmp / "made"
    _, song = studio(made, TUNES)

    song("ride", "Green Dye/Nimrod/01 Hitchin' A Ride.flac", *RIDE, folder=music)
    song("poor", "Pär & Co/First/Älskling.mp3", "title=Älskling", "artist=Pär & Co", "album=First", options=("-b:a", "128k"), folder=music)
    song("blood", "Кино/Группа крови/Группа крови.mp3", "title=Группа крови", "artist=Кино", "album=Группа крови", folder=music)
    song("loose", "Old Stuff/Mixed/Track 07.mp3", folder=music)
    (music / "Green Dye/Bad").mkdir()
    (music / "Green Dye/Bad/Broken.mp3").write_bytes(song("fresh", "whole.mp3", "title=Broken", "artist=Green Dye", "album=Bad").read_bytes()[:200000])
    env = {**os.environ, **LOGIN, "PUBLIC_HOST": HOST, "FILES_DIR": str(music), "UPLOADS": "on", "MUSIC_READ_ONLY": "false", "APP_USER": "0:0"}
    compose = project(tmp, "same", environment={"UPLOAD_SPARE_MB": "100"})
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        cid = sh(*compose, "ps", "-q", "music", env=env)
        app = App(cid, HOST)
        app.login()
        wait("the library is read", lambda: len(app.songs()) == 5)
        heard, send = listener(cid, app)
        there = files(music)
        r = send(song("ride", "hits.mp3", "title=HITCHIN A RIDE (feat. Nobody)", "artist=Green Dye feat. Nobody", "album=Greatest Hits", "track=9", options=("-b:a", "128k")))
        check("an MP3 of a FLAC, on another album, is left out, saying where the other is", have(r, "Hitchin' A Ride", "Nimrod") and r["without"] == "Greatest Hits" and "file" not in r and files(music) == there, r)
        check("only the one song with that name was read", heard() == (["Green Dye/Nimrod/01 Hitchin' A Ride.flac"], 1))
        kinds = [("m4a", ("-c:a", "aac", "-b:a", "96k")), ("ogg", ("-c:a", "flac")), ("opus", ("-c:a", "libopus", "-b:a", "64k")), ("wav", ()), ("mp3", ("-b:a", "64k", "-af", "volume=0.5"))]
        r = [send(song("ride", f"kind.{ext}", *RIDE, options=o)) for ext, o in kinds]
        check("so are m4a, ogg, opus, wav and a quieter low-quality MP3", all(have(x, "Hitchin' A Ride", "Nimrod") for x in r), r)
        check("one with silence in front and more behind too", have(r := send(song("ride", "later.mp3", *RIDE, options=("-af", "adelay=1700:all=1,apad=pad_dur=4"))), "Hitchin' A Ride", "Nimrod"), r)
        check("the one in the library isn't read again", heard() == ([], 6))
        r = send(song("poor", "good.flac", "title=Alskling", "artist=PAR AND CO", "album=First"))
        check("accents and case don't matter, and a better file is mentioned", have(r, "Älskling", "First", True), r)
        check("names in other alphabets", have(r := send(song("blood", "blood.m4a", "title=ГРУППА КРОВИ", "artist=Кино", "album=Best")), "Группа крови", "Группа крови"), r)
        r = [send(song("ride", "bare.mp3"), n) for n in ("Track 01.mp3", "Green Dye - Hitchin' A Ride.mp3", "Hitchin' A Ride.mp3")]
        check("without tags: by its file name, or else its length", all(have(x, "Hitchin' A Ride", "Nimrod") for x in r), r)
        r = send(song("loose", "loose.mp3", "title=Known Now", "artist=Somebody", "album=Real"))
        check("one that has no name in the library", r.get("status") == "have" and r["there"]["album"] == "Mixed", r)

        others = {"another take with the same name, a second longer": ("ride at the bbc", *RIDE[:2], "album=On Air"), "a live take, just as long": ("ride faster", RIDE[0], RIDE[1], "album=Elsewhere"),
                  "the same without the singing": ("ride instrumental", *RIDE[:2], "album=Extras"), "a cover": ("ride by others", RIDE[0], "artist=Red Day", "album=Covers"),
                  "a remaster": ("ride", "title=Hitchin' A Ride (2012 Remaster)", *RIDE[1:]), "a remix that sounds the same": ("ride", "title=Hitchin' A Ride - Club Mix", *RIDE[1:]),
                  "other names in another alphabet": ("blood 2", "title=Звезда", "artist=Кино", "album=Best")}
        for what, (name, *tags) in others.items():
            r = send(song(name, "other.flac", *tags))
            check(f"added: {what}", r.get("status") == "added", r)
        r = send(song("ride", "edit.mp3", *RIDE[:2], "album=Radio", options=("-af", "aselect='not(between(t,20,23))',asetpts=N/SR/TB")))
        check("added: three seconds cut from the middle", r.get("status") == "added", r)
        r = send(song("ride", "beep.mp3", *RIDE[:2], "album=Television", options=("-af", "volume=0:enable='between(t,20,21.5)'")))
        check("added: a word silenced", r.get("status") == "added", r)
        r = send(made / "whole.mp3")
        check("added: the whole of a song that's broken off in the library", r.get("status") == "added", r)
        r = [send(song("short", f"short.{e}", "title=Skit", "artist=Green Dye", f"album={e}")) for e in ("mp3", "flac")]
        check("added: a few seconds are too little to tell", [x["status"] for x in r] == ["added"] * 2, r)

        # before the engine has seen them
        heard()
        r = send(song("fresh 2", "a.mp3", "title=New", "artist=New Band", "album=New One"))
        check("a new song isn't listened to at all", r.get("status") == "added" and heard() == ([], 0), r)
        r = send(song("fresh 2", "b.flac", "title=New", "artist=New Band", "album=New Hits"))
        check("the same song later in a batch is left out", have(r, "New", "New One", True), r)
        twins = [song("fresh 3", f"twin.{e}", "title=Twin", "artist=New Band", f"album=Twin {e}") for e in ("mp3", "flac", "m4a", "wav")]
        with ThreadPoolExecutor(4) as pool:
            r = list(pool.map(send, twins))
        check("four of them at the same moment: one is added", sorted(x["status"] for x in r) == ["added"] + ["have"] * 3, r)

        # add anyway, and asking again
        uid, data = str(uuid.uuid4()), (made / "b.flac").read_bytes()
        answers = [add(app, data, "b.flac", uid=uid)[1] for _ in range(2)]
        check("asking again gives the same answer", answers[0] == answers[1] and have(answers[0], "New", "New One", True), answers)
        r = send(made / "b.flac", anyway=True)
        check("add anyway adds it", r["status"] == "added" and (music / "New Band/New Hits/New.flac").read_bytes() == data, r)
        check("and that very file is then already there", send(made / "b.flac")["status"] == "same" and send(made / "b.flac", anyway=True)["status"] == "same")
        plain = song("gone", "plain.mp3")
        r = [send(plain, "Duo/Record/03 Tune.mp3"), send(plain, "Duo/Record/03 Tune.mp3"), send(plain, "Duo/Best Of/01 Tune.mp3")]
        check("the very same file for another album is named too", [x["status"] for x in r] == ["added", "same", "have"] and have(r[2], "Tune", "Record") and r[2]["without"] == "Best Of", r)
        check("and can be added anyway", send(plain, "Duo/Best Of/01 Tune.mp3", anyway=True)["status"] == "added" and (music / "Duo/Best Of/01 Tune.mp3").is_file())

        # one that is being compared doesn't hold up the others
        sh("docker", "exec", cid, "touch", "/tmp/slow")
        slow = meanwhile(send, song("ride", "slow.mp3", *RIDE, options=("-b:a", "160k")))
        time.sleep(1)
        started = time.time()
        r = send(song("gone", "quick.mp3", "title=Quick", "artist=Quick", "album=Quick"))
        took = time.time() - started
        check("others are added while one is compared", r["status"] == "added" and took < 4 and have(slow(), "Hitchin' A Ride", "Nimrod"), (r, took))
        sh("docker", "exec", cid, "sh", "-c", "rm /tmp/slow; touch /tmp/broken")
        r = send(song("ride", "cant.mp3", *RIDE[:2], "album=Can't Tell", options=("-b:a", "192k")))
        check("when it can't be compared, it's added", r["status"] == "added", r)
        sh("docker", "exec", cid, "rm", "/tmp/broken")

        # removed ones, and what is twice in the library
        app.post("/api/uploads/show")
        poor = next(s for s in app.songs() if s["title"] == "Älskling")
        gone = app.post("/api/removed", {"song_id": poor["id"]})[1]
        check("a song he removed isn't taken for one he has", send(made / "good.flac")["status"] == "added")
        check("undo then keeps both", app.post(f"/api/removed/{urllib.parse.quote(gone['token'])}/undo")[0] == 200 and (music / "Pär & Co/First/Älskling.mp3").is_file() and (music / "PAR AND CO/First/Alskling.flac").is_file())
        app.post("/api/uploads/show")
        check("looking for doubles starts empty", app.get("/api/doubles")[1]["groups"] == [])
        there = files(music)
        app.post("/api/doubles")
        r = wait("it looks", lambda: (d := app.get("/api/doubles")[1])["at"] and d)
        got = sorted(sorted(s["album"] for s in g) for g in r["groups"])
        check("songs that are there twice are listed, and nothing else", got == sorted([["Can't Tell", "Nimrod"], ["New Hits", "New One"], ["Best Of", "Record"], ["First", "First"]]), got)
        check("looking changes nothing", files(music) == there)
        twice = next(g for g in r["groups"] if {s["album"] for s in g} == {"New Hits", "New One"})
        app.post("/api/removed", {"song_id": next(s["id"] for s in twice if s["format"] == "MP3")})
        d = app.get("/api/doubles")[1]["groups"]
        check("one that's removed goes from that list, to the removed ones", len(d) == 3 and "New" in [x["title"] for x in app.get("/api/removed")[1]["items"]], d)

        rows = "import sqlite3; print(*[p for p, in sqlite3.connect('/data/app/sounds.db').execute('select path from sounds')], sep=chr(10))"
        check("what a song sounds like is remembered", "New Band/New One/New.mp3" in sh("docker", "exec", cid, "python3", "-c", rows))
        sh(*compose, "restart", env=env)
        app.connect()
        heard()
        wait("the library is read again", lambda: "Library index" in app.logs().rsplit("Uvicorn running", 1)[-1])
        check("after a restart it's still known, without reading it again", have(send(made / "blood.m4a"), "Группа крови", "Группа крови") and heard() == ([], 1))
        check("and forgotten when the song is gone", bool(wait("it's forgotten", lambda: "New Band/New One/New.mp3" not in sh("docker", "exec", cid, "python3", "-c", rows), 30)))
        check("no errors in the log", "Traceback" not in app.logs(), app.logs()[-1500:])
    finally:
        sh(*compose, "down", "-v", env=env, check=False)


CLOSE = {"song": (21,), "backing": (21, 40, 0, False), "spare": (22,), "once": (23,), "wall": (24,), "wall 1": (25,), "short": (26, 14), "clean": (27,)}


def close_mode(tmp):
    print("\nNearly the same, and a drive that drops off (UPLOADS=on)")
    music, made = tmp / "close", tmp / "made"
    sounds, song = studio(made, CLOSE)
    by = "artist=The Band"
    song("song", "The Band/First/Song.flac", "title=Song", by, "album=First", folder=music)
    song("once", "The Band/First/Once.flac", "title=Once", by, "album=First", folder=music)
    song("clean", "The Band/First/Words.flac", "title=Words", by, "album=First", "ITUNESADVISORY=2", folder=music)
    env = {**os.environ, **LOGIN, "PUBLIC_HOST": HOST, "FILES_DIR": str(music), "UPLOADS": "on", "MUSIC_READ_ONLY": "false", "APP_USER": "0:0"}
    compose = project(tmp, "close", environment={"UPLOAD_SPARE_MB": "100"})
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        cid = sh(*compose, "ps", "-q", "music", env=env)
        app = App(cid, HOST)
        app.login()
        wait("the library is read", lambda: len(app.songs()) == 3)
        heard, send = listener(cid, app)

        def drive(how, *what):
            sh("docker", "exec", cid, how, *what)

        def look():
            app.post("/api/doubles")
            return wait("it looks", lambda: not (d := app.get("/api/doubles")[1])["running"] and d)

        r = {ms: send(song("song", f"late{ms}.mp3", "title=Song", by, "album=Hits", options=("-b:a", "128k", "-af", f"adelay={ms}:all=1"))) for ms in (20, 31, 46, 62, 77, 93, 562, 1300)}
        check("left out, however much later the song starts", all(have(x, "Song", "First") for x in r.values()), r)
        r = [send(song("song", "raw.aac"), "The Band - Song.aac"), send(song("song", "vbr.mp3", "title=Song", by, "album=Hits", options=("-write_xing", "0", "-q:a", "4")))]
        check("so are files that don't say how long they are", all(have(x, "Song", "First") for x in r), r)
        r = send(song("song", "version.mp3", "title=Song (Album Version)", by, "album=Hits"))
        check("and what is only called the album version", have(r, "Song", "First"), r)

        for title in ("Song (Demo)", "Song (Live)", "Song - Acoustic", "Song (Alternate Version)", "Song [Take 2]"):
            r = send(song("song", "label.mp3", f"title={title}", by, "album=Extras"))
            check(f"added, though it sounds the same: {title}", r.get("status") == "added", r)
        r = [send(song("song", "label.flac", f"title={title}", by, "album=More")) for title in ("Song (Live Version)", "Song (Demo)")]
        check("but not twice", [x["status"] for x in r] == ["have"] * 2, r)
        silenced = sounds["song"][:]
        for at in (12, 17, 22.5, 28, 33):
            silenced[int(at * 16000):int(at * 16000) + 4800] = sounds["backing"][int(at * 16000):int(at * 16000) + 4800]
        sounds["silenced"] = silenced
        r = [send(song(name, f"{n}.mp3", "title=Song", by, f"album={album}")) for n, (name, album) in enumerate((("song", "The Record (Explicit)"), ("silenced", "The Record (Clean)"), ("silenced", "The Record (Edited)")))]
        check("added: clean and explicit albums", [x["status"] for x in r] == ["added"] * 3, r)
        r = send(song("silenced", "flag.mp3", "title=Song", by, "album=Shop", "ITUNESADVISORY=2"))
        check("one that's only called clean in its advisory tag is like the clean one, not like the others", have(r, "Song", "The Record (Clean)"), r)
        r = send(song("clean", "words.mp3", "title=Words", by, "album=Hits"))
        check("also when that's the one in the library", r["status"] == "added", r)

        r = [send(song(name, f"wall{n}.mp3", f"title={title}", by, f"album={n}")) for n, (name, title) in enumerate((("wall", "Wall, Pt. 2"), ("wall", "Wall (Part 2)"), ("wall", "Wall Part II"), ("wall 1", "Wall, Pt. 1")))]
        check("parts, however they're written, and another part is added", [x["status"] for x in r] == ["added", "have", "have", "added"], r)
        r = [send(song("short", f"short.{e}", "title=Skit", by, f"album={e}")) for e in ("flac", "mp3")]
        check("fourteen seconds are enough to tell", [x["status"] for x in r] == ["added", "have"], r)

        # which album goes without it
        r = [send(song("spare", "one.flac", "title=Both", by, "album=Nimrod")), send(song("spare", "two.mp3", "title=Both", by, "album=Greatest Hits"), anyway=True)]
        check("a song on two albums", [x["status"] for x in r] == ["added"] * 2, r)
        r = [send(song("spare", f"again{n}.m4a", "title=Both", by, f"album={a}")) for n, a in enumerate(("Greatest Hits", "Nimrod", "N\u00edmrod.", "Third"))]
        check("the copy on the same album is named, and no album goes without it", [(x["there"]["album"], x["without"]) for x in r[:3]] == [("Greatest Hits", ""), ("Nimrod", ""), ("Nimrod", "")], r)
        check("unless it's on neither", r[3]["without"] == "Third", r[3])
        r = [send(made / "two.mp3", anyway=True), send(made / "one.flac")]
        check("the very same files are just there", [x["status"] for x in r] == ["same"] * 2, r)

        # a drive that drops off while a song is read
        heard()
        drive("touch", "/tmp/dropped")
        r = send(song("once", "once.mp3", "title=Once", by, "album=Hits"))
        check("when the drive drops off while comparing, the song is added", r["status"] == "added" and heard()[0] == ["The Band/First/Once.flac"], r)
        app.post("/api/uploads/show")
        d = look()
        check("and looking for doubles says what couldn't be compared", d["at"] and d["missed"] > 0 and not any("Once" in x["title"] for g in d["groups"] for x in g), d)
        drive("rm", "/tmp/dropped")
        r = send(song("once", "once.m4a", "title=Once", by, "album=Best"))
        check("that isn't remembered: the next one is left out", r["status"] == "have" and "The Band/First/Once.flac" in heard()[0], r)
        d = look()
        check("and looking again finds them", d["at"] and not d["missed"] and any({x["title"] for x in g} == {"Once"} for g in d["groups"]), d)
        shutil.move(music / "The Band", tmp / "away")
        shutil.move(music / ".home-music", tmp / "hidden")
        check("without the drive it doesn't start", app.post("/api/doubles")[0] == 503)
        shutil.move(tmp / "hidden", music / ".home-music")
        shutil.move(tmp / "away", music / "The Band")
        check("no errors in the log", "Traceback" not in app.logs(), app.logs()[-1500:])
    finally:
        sh(*compose, "down", "-v", env=env, check=False)


def site_mode(tmp):
    print("\nOn the shared site (LOGIN=site, UPLOADS=on, BASE_PATH=/music)")
    music = tmp / "site"
    song = tone(music / "Test Tones/Sine Waves/01 One.mp3", 300, "title=One", "artist=Test Tones", "album=Sine Waves")
    refused = sh("docker", "run", "--rm", "-e", "DOWNLOADS=off", "-e", "LOGIN=site", IMAGE, check=False)
    check("refused without PUBLIC_HOST", "LOGIN=site needs PUBLIC_HOST" in refused, refused[-300:])
    env = {**{k: v for k, v in os.environ.items() if k not in LOGIN}, "PUBLIC_HOST": HOST, "BASE_PATH": "/music", "FILES_DIR": str(music),
           "UPLOADS": "on", "MUSIC_READ_ONLY": "false", "APP_USER": "0:0", "LOGIN": "site"}
    compose = project(tmp, "site", environment={"UPLOAD_SPARE_MB": "100"})
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        cid = sh(*compose, "ps", "-q", "music", env=env)
        app = App(cid, HOST, "/music")
        status, me, _ = app.get("/api/me")
        check("visitors are signed in by themselves", status == 200 and me["site_login"] is True and not app.cookie, me)
        check("still refuses any other hostname", app.get("/api/me", host="other.example.com")[0] == 400 and app.get("/", host=app.ip)[0] == 400)
        password = "/data/app/engine-password"
        check("the engine's password is only for the app", sh("docker", "exec", cid, "stat", "-c", "%a", password) == "600")
        secret = sh("docker", "exec", cid, "cat", password)
        check("it's long, and never shown", len(secret) > 24 and secret not in app.logs() + json.dumps(me) + json.dumps(app.post("/api/login", {})[1]))
        check("the engine can't be reached from outside", subprocess.run(["curl", "-s", "-m", "3", f"http://{app.ip}:4533/ping"], stdout=subprocess.DEVNULL).returncode != 0
              if shutil.which("curl") else "4533" not in sh("docker", "exec", cid, "sh", "-c", "netstat -ltn | grep -v 127.0.0.1", check=False))
        check("the phone app's sign-in keeps answering", app.post("/api/login", {"username": "any", "password": "thing"})[0] == 200)
        wait("the music that was there shows", lambda: [s["title"] for s in app.songs()] == ["One"])
        sid = app.songs()[0]["id"]
        check("a song plays", app.get(f"/api/stream/{sid}")[1] == song)
        for what, h in (("another site", {"Origin": "https://evil.example.net", "Sec-Fetch-Site": "cross-site"}), ("a neighbour's address", {"Origin": f"https://x.{HOST}", "Sec-Fetch-Site": "same-site"}),
                        ("only its Origin", {"Origin": "https://evil.example.net"}), ("a hidden Origin", {"Origin": "null"}), ("only Sec-Fetch-Site", {"Sec-Fetch-Site": "cross-site"})):
            check(f"changes from other sites are refused: {what}", app.get("/api/removed", "POST", {"song_id": sid}, h)[0] == 403
                  and app.get(f"/api/sub/star?id={sid}", "POST", headers=h)[0] == 403 and app.get(f"/api/upload/{uuid.uuid4()}?start=0&size=1", "POST", data=b"x", headers=h)[0] == 403)
        ours = {"Origin": f"https://{HOST}", "Sec-Fetch-Site": "same-origin"}
        check("changes from its own page work", app.get(f"/api/sub/star?id={sid}", "POST", headers=ours)[1].get("status") == "ok")
        check("another site can't show it in a frame", app.get("/")[2]["content-security-policy"] == "frame-ancestors 'self'")
        check("a song can be added", add(app, tone(tmp / "two.mp3", 400, "title=Two", "artist=Test Tones", "album=Sine Waves"), "two.mp3")[1]["status"] == "added"
              and app.post("/api/uploads/show")[1]["done"] and len(app.songs()) == 2)
        sh(*compose, "up", "-d", "--no-build", "--force-recreate", env=env)
        app = App(sh(*compose, "ps", "-q", "music", env=env), HOST, "/music")
        check("the account and its favourites are still there after an update", wait("they show", lambda: len(app.songs()) == 2)
              and [s["title"] for s in app.sub("getStarred2")["starred2"]["song"]] == ["One"])
        check("no errors in the log", "Traceback" not in app.logs(), app.logs()[-1500:])
        env.update(LOGIN="")
        out = sh(*compose, "run", "--rm", "-T", "music", env=env, check=False)
        check("without LOGIN=site a username is needed again", "Set USERNAME" in out, out[-300:])
    finally:
        sh(*compose, "down", "-v", env=env, check=False)


PICKS = r"""
import asyncio, sys
sys.path.insert(0, "/app")
import server as m

LIKE = {"Alpha": ["Beta", "Gone", "Small"], "Small": [], "Beta": ["Alpha"], "Gamma": ["Delta"], "Delta": ["Gamma"], "Odd": []}
NAMES, KNOWN = list(LIKE), {"Alpha", "Beta", "Gamma", "Delta", "Small"}
songs = [dict(id=f"{a}{n}", title=f"{a} song {n}", artist=a, displayAlbumArtist=a, album="Hits", albumId=a, coverArt=a, duration=200) for a in NAMES for n in range(3 if a == "Small" else 20)]
songs += [dict(songs[0], id="live", title="Alpha song 0 (Live Version)", duration=300), dict(next(s for s in songs if s["id"] == "Beta1"), id="feat", artist="Beta feat. Alpha")]
songs += [dict(songs[0], id=f"rare{n}", title=f"Rarity {n} (Demo)", artist="Odd", displayAlbumArtist="Odd") for n in range(9)]
songs += [dict(songs[0], id=f"kino{n}", title=t, artist="Кино", displayAlbumArtist="Кино") for n, t in enumerate(("Группа крови", "Пачка сигарет", "Кукушка"))]
songs += [dict(songs[0], id=f"many{a}-{n}", title=f"Many {n}", artist=f"Filler {a}", displayAlbumArtist=f"Filler {a}") for a in range(70) for n in range(21)]
songs[3]["title"] += " - Remastered 2011"   # the index also lists it as a song by "Alpha song 3"


async def subsonic(auth, what, q=None):
    return {"searchResult3": {"song": songs[q["songOffset"]:][:500]}} if what == "search3" else {}

m.subsonic, m.SERVICE_AUTH = subsonic, {"u": "x"}
asked, down = [], []


async def deezer(path, ttl=0, **q):
    asked.append(path)
    if down == ["slow"]:
        await asyncio.sleep(99)
    if down:
        raise m.HTTPException(503, "away")
    if path == "/search/artist":
        return {"data": [{"id": NAMES.index(q["q"]) + 1, "name": q["q"]}] if q["q"] in KNOWN else []}
    name = NAMES[int(path.split("/")[2]) - 1]
    if path.endswith("/related"):
        return {"data": [{"name": n} for n in LIKE[name]]}
    return {"data": [{"title": f"{name} song {n}", "duration": 200, "artist": {"id": 1, "name": name}} for n in range(12)] + [{"title": "Not here", "duration": 1}]}

m.deezer, m.save_json = deezer, lambda *a: None


async def go():
    await m.library.refresh()
    mine = [songs[3], songs[4]]
    have = {m.track_key(s) for s in mine}
    got, whole = await m.library_picks(mine, have)
    ids = [t["song_id"] for t in got]
    by = lambda *names: {t["song_id"].rstrip("0123456789") for t in got} <= set(names)
    print("similar artists only", int(whole and by("Alpha", "Beta", "feat", "Small") and len(got) >= 20 and any(i.startswith("Beta") for i in ids[:6])), ids)
    print("also one with few songs here", int("Small0" in ids), ids)
    kino = [t["song_id"] for t in (await m.library_picks([next(s for s in songs if s["id"] == "kino0")], {m.track_key({"title": "Группа крови", "artist": "Кино"})}))[0]]
    print("names and titles in other letters", int(sorted(kino) == ["kino1", "kino2"]), kino)
    print("nothing it has, nothing twice", int(not {"Alpha3", "Alpha4"} & set(ids) and len(set(ids)) == len(ids)), ids)
    print("the known version, not the live one", int("Alpha0" in ids and "live" not in ids), ids)
    print("only popular ones", int(not any(i in ids for i in ("Alpha15", "Beta19"))), ids)
    first = {m.track_key(t) for t in got[:6]}
    again, _ = await m.library_picks(mine, have, first)
    print("other ones when asked again", int(not first & {m.track_key(t) for t in again[:6]}), [t["title"] for t in again[:6]])
    odd = next(s for s in songs if s["id"] == "Odd1")
    got, whole = await m.library_picks([odd], {m.track_key(odd)})
    print("an artist the catalogue doesn't know: their own songs, no demos", int(whole and len(got) == 10 and all(t["title"].startswith("Odd song") for t in got)), [t["title"] for t in got])
    m.artist_ids.clear()
    down.append("off")
    got, whole = await m.library_picks(mine, have)
    print("the catalogue is away: the same artist, to be tried again", int(not whole and len(got) == 10 and all(t["artist"] == "Alpha" for t in got)), whole, got)
    print("no songs at all", int((await m.library_picks([dict(id="x", title="X", artist="Nobody")], set()))[0] == []))
    m.artist_ids.clear()
    down[:] = ["slow"]
    at = asyncio.get_running_loop().time()
    got, whole = await m.library_picks(mine, have)
    print("a slow catalogue isn't waited for", int(not whole and len(got) == 10 and asyncio.get_running_loop().time() - at < 27), len(got))

asyncio.run(go())
"""


def picks_mode(tmp):
    print("\nSongs for the end of a playlist")
    out = subprocess.run(["docker", "run", "--rm", "-i", "--network", "none", "-e", "DATA_DIR=/tmp", "--entrypoint", "python3", IMAGE, "-"], input=PICKS, capture_output=True, text=True)
    lines = re.findall(r"^(.*?) ([01])(?: (.*))?$", out.stdout, re.M)
    for what, ok, more in lines:
        check(what, ok == "1", more)
    check("all of it ran", len(lines) == 11, out.stdout + out.stderr)


BIG = r"""
import asyncio, sys, time
sys.path.insert(0, "/app")
import server as m

async def go():
    m.SERVICE_AUTH = m.password_auth("a", "b")
    songs = [dict(id=f"s{i}", title=f"Sóng {i} of the night", artist=f"Artist {i % 900}", album=f"Album {i % 2000}", albumId=f"l{i % 2000}", playCount=i % 7) for i in range(20000)]
    albums = [dict(id=f"l{i}", name=f"Album {i}", artist=f"Artist {i % 900}", artistId=f"a{i % 900}") for i in range(2000)]
    async def engine(auth, endpoint, params=()):
        if endpoint == "getPlaylists":
            return {"playlists": {"playlist": [dict(id=f"p{i}", name=f"Night {i}", songCount=i) for i in range(200)]}}
        at = params.get("songOffset", params.get("offset"))
        return {"searchResult3": {"song": songs[at:at + 500]}} if endpoint == "search3" else {"albumList2": {"album": albums[at:at + 500]}}
    m.subsonic = engine
    me = dict(user="a", token="t", salt="s")
    await m.library.refresh()
    slowest = 0
    for q in ("a", "night", "song 19999", "artist 7 album", "zzz", "a " * 50):
        at = time.time()
        got = await m.find(q, me)
        slowest = max(slowest, time.time() - at)
        assert len(got) <= 8 and (q == "zzz") == (not got), (q, got)
    print("twenty thousand songs", int(slowest < .5), round(slowest, 3))

asyncio.run(go())
"""


def find_mode(tmp):
    print("\nThe search box of the whole site (api/find)")
    music = tmp / "find"
    for i, (title, artist, album) in enumerate((
            ("Déjà Vu", "Beyoncé", "B'Day"), ("Halo", "Beyoncé", "I Am"), ("100% Pure_Love", "Crystal Waters", 'The "Best" Of'), ("Back\\slash *", "AC/DC", "Odd"),
            ("Кино", "Виктор Цой", "Группа"), ("Party \N{PARTY POPPER}", "Røyksopp", "Melody A.M."), *((f"River {n}", "Nobody", "Water") for n in range(9)),
            ("Cry Me a River", "Julie London", "Her Name"), ("Old Man", "River Band", "River Songs"))):
        tone(music / f"{i}.mp3", 300 + i * 10, f"title={title}", f"artist={artist}", f"album={album}", seconds=1)
    env = {**os.environ, **LOGIN, "PUBLIC_HOST": HOST, "FILES_DIR": str(music)}
    compose = project(tmp, "find")
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        app = App(sh(*compose, "ps", "-q", "music", env=env), HOST)
        ask = lambda q: app.get(f"/api/find?q={urllib.parse.quote(q)}")[1]
        names = lambda q, kind="Song": [x["title"] for x in ask(q) if x["kind"] == kind]
        check("it needs a sign-in, and the right hostname", app.get("/api/find?q=halo")[0] == 401 and app.login() == 200 and app.get("/api/find?q=halo", host="other.example.com")[0] == 400)
        wait("the library is there", lambda: len(app.songs()) == 17 and "Library index: 17 titles" in app.logs())
        halo = next(s for s in app.songs() if s["title"] == "Halo")
        pid = app.sub("createPlaylist", f"name=River+trip&songId={halo['id']}", "POST")["playlist"]["id"]

        got = ask("halo")
        check("a song, with all there is to say about it", len(got) == 1 and list(got[0]) == ["title", "from", "kind", "at", "picture", "open"] and got[0]["from"] == "Beyoncé · I Am"
              and got[0]["kind"] == "Song" and abs(got[0]["at"] - time.time()) < 3600 and got[0]["open"] == f"#/album/{halo['albumId']}?song={halo['id']}", got)
        check("accents and capitals don't matter, either way", names("deja vu") == names("DÉJÀ VU") == ["Déjà Vu"] and names("royksopp") == names("Røyksopp") == ["Party \N{PARTY POPPER}"] and names("кИнО") == ["Кино"], ask("deja vu"))
        check("every word has to be found, in the title, artist or album", names("beyonce halo") == names("am hal") == ["Halo"] and ask("beyonce nothing") == [], ask("beyonce halo"))
        for q, title in (("%", "100% Pure_Love"), ("_", "100% Pure_Love"), ('"best"', "100% Pure_Love"), ("b'day", "Déjà Vu"), ("b’day", "Déjà Vu"), ("*", "Back\\slash *"), ("\\", "Back\\slash *"), ("\N{PARTY POPPER}", "Party \N{PARTY POPPER}")):
            check(f"only itself: {q}", names(q) == [title], ask(q))
        check("nothing for nothing", ask("") == ask("  ") == ask("\u0301") == ask("' or 1=1 --") == ask("\0") == [] and app.get("/api/find")[1] == [])
        check("the text is cut to 100 characters", names("  " + "halo " * 20 + "nothing") == ["Halo"] and ask("halo" + " " * 60 + "nothing") == [])
        got = ask("river")
        kinds = [x["kind"] for x in got]
        starts = [x["title"].lower().startswith("river") for x in got]
        check("at most 8, some of each kind", len(got) == 8 and set(kinds) == {"Song", "Album", "Artist", "Playlist"}, got)
        check("what starts with it comes first", starts == sorted(starts, reverse=True) and names("cry me") == ["Cry Me a River"], got)
        check("a playlist says how long it is", next(x for x in got if x["kind"] == "Playlist")["from"] == "1 song", got)

        def opens(x):
            kind, rest = re.fullmatch(r"#/(album|artist|playlist)/(.+)", x["open"]).groups()
            at, _, song = rest.partition("?song=")
            there = app.sub(f"get{kind.title()}", f"id={at}")[kind]
            return x["title"] in ([s["title"] for s in there["song"] if s["id"] == song] if song else [there["name"]])
        check("everything opens as what it says", all(map(opens, got)) and got[kinds.index("Playlist")]["open"] == f"#/playlist/{pid}", got)
        check("pictures are addresses inside the app", all(x["picture"] is None or x["picture"].startswith("api/cover/") and app.get("/" + x["picture"])[0] == 200 for x in ask("halo")), ask("halo"))
        app.sub("deletePlaylist", f"id={pid}", "POST")
        check("a playlist that's gone isn't found", not names("trip", "Playlist"))
        env["BASE_PATH"] = "/music"
        sh(*compose, "up", "-d", "--no-build", env=env)
        app = App(sh(*compose, "ps", "-q", "music", env=env), HOST, "/music")
        check("under a path: the same checks", app.get("/api/find?q=halo")[0] == 401 and app.get("/api/find?q=halo", host="other.example.com")[0] == 400 and app.login() == 200)
        check("and it answers right after starting", names("halo") == ["Halo"] and not re.search(r'": "/', json.dumps(ask("river"))), ask("halo"))
        check("no errors in the log", "Traceback" not in app.logs(), app.logs()[-1500:])
    finally:
        sh(*compose, "down", "-v", env=env, check=False)
    out = subprocess.run(["docker", "run", "--rm", "-i", "--network", "none", "-e", "DATA_DIR=/tmp", "--entrypoint", "python3", IMAGE, "-"], input=BIG, capture_output=True, text=True)
    check("quick with twenty thousand songs", "twenty thousand songs 1" in out.stdout, out.stdout + out.stderr)
    print("     ", out.stdout.strip())


def tools_mode(tmp):
    print("\nThe tools of the assistant (/mcp)")
    music, meta = tmp / "tools", "io.modelcontextprotocol/"
    for i, (title, artist) in enumerate((("Halo", "Beyoncé"), ("Кино", "Виктор Цой"), ("Two\nLines", "Sly"), *((f"River {n}", "Nobody") for n in range(3)))):
        tone(music / f"{i}.mp3", 300 + i * 10, f"title={title}", f"artist={artist}", "album=Water", seconds=1)
    (music / "smart.nsp").write_text(json.dumps({"name": "By rules", "all": [{"contains": {"title": "River"}}], "limit": 9}))
    env = {**os.environ, **LOGIN, "PUBLIC_HOST": HOST, "FILES_DIR": str(music)}
    compose = project(tmp, "tools")

    def rpc(method, headers=None, able=("elicitation",), **params):
        params["_meta"] = {meta + "protocolVersion": "2026-07-28", meta + "clientCapabilities": {a: {} for a in able}}
        h = {"X-HomeOS": "1", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method, **({"Mcp-Name": params["name"]} if "name" in params else {}), **(headers or {})}
        return app.get("/mcp", "POST", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, {k: v for k, v in h.items() if v})[:2]

    def use(tool, /, **given):
        """What it says, or the sentence of what went wrong."""
        r = rpc("tools/call", name=tool, arguments=given)[1]["result"]
        return r["content"][0]["text"] if r["isError"] else json.loads(r["content"][0]["text"])

    def ask(tool, /, **given):
        r = rpc("tools/call", name=tool, arguments=given)[1]["result"]
        return r["inputRequests"]["yes"]["params"]["message"], lambda action="accept", **other: rpc(
            "tools/call", name=tool, arguments={**given, **other}, requestState=r["requestState"], inputResponses={"yes": {"action": action}})[1]["result"]
    lists = lambda: [(p["name"], p["songCount"]) for p in app.sub("getPlaylists")["playlists"]["playlist"] if p["name"] != "By rules"]
    try:
        sh(*compose, "up", "-d", "--no-build", env=env)
        app = App(sh(*compose, "ps", "-q", "music", env=env), HOST)
        check("it needs a sign-in, the right hostname and the header", rpc("tools/list")[0] == 401 and app.login() == 200 and rpc("tools/list", {"X-HomeOS": None})[0] == 403
              and app.get("/mcp", "POST", {}, {"X-HomeOS": "1"}, host="other.example.com")[0] == 400 and rpc("tools/list", {"Origin": "https://evil.example.net"})[0] == 403)
        shown = rpc("tools/list")[1]["result"]["tools"]
        check("the list, and which ones change something", [(t["name"], t["annotations"]["readOnlyHint"]) for t in shown]
              == [("find", True), ("playlists", True), ("playlist", True), ("album", True), ("artist", True), ("make_playlist", False), ("add_to_playlist", False)], shown)
        check("a notice gets nothing back", app.get("/mcp", "POST", {"jsonrpc": "2.0", "method": "notifications/x"}, {"X-HomeOS": "1"})[:2] == (202, b""))
        check("not too big, and only JSON", app.get("/mcp", "POST", headers={"X-HomeOS": "1"}, data=b" " * 65537)[0] == 413 and app.get("/mcp", "POST", headers={"X-HomeOS": "1"}, data=b"{")[0] == 400)
        wait("the library is there", lambda: len(app.songs()) == 6 and "Library index: 6 titles" in app.logs())
        ids = {s["title"]: s["id"] for s in app.songs()}
        halo, kino, river = ids["Halo"], ids["Кино"], ids["River 1"]
        lines = ids[next(t for t in ids if t.startswith("Two"))]
        got = use("find", words="halo")
        album = app.sub("getSong", f"id={halo}")["song"]["albumId"]
        check("find: a song, with its id and whole address", len(got) == 1 and {**got[0], "when": 0} == {"title": "Halo", "kind": "Song", "from": "Beyoncé · Water", "when": 0, "open": f"/#/album/{album}?song={halo}", "id": halo}, got)
        check("find: ids only where they're of use", {x["kind"]: "id" in x for x in use("find", words="nobody")} == {"Song": True, "Album": True, "Artist": True} and use("find", words="zzz") == [], use("find", words="nobody"))
        got = use("album", id=album)
        check("the songs of an album", (got["name"], got["open"], len(got["songs"])) == ("Water", f"/#/album/{album}", 6 if len({s["albumId"] for s in app.songs()}) == 1 else 1) and {"id": halo, "title": "Halo", "artist": "Beyoncé", "open": f"/#/album/{album}?song={halo}"} in got["songs"], got)
        nobody = next(x["id"] for x in use("find", words="nobody") if x["kind"] == "Artist")
        got = use("artist", id=nobody)
        check("the albums of an artist", got["name"] == "Nobody" and [(a["name"], a["songs"]) for a in got["albums"]] == [("Water", 3)] and len(use("album", id=got["albums"][0]["id"])["songs"]) == 3, got)
        check("no album or artist by that id", use("album", id="x") == "There is no album with the id 'x'." and use("artist", id="x") == "There is no artist with the id 'x'.")
        check("wrong input is said", "Missing" in use("find") and "no 'q'" in use("find", words="a", q="b") and "too long" in use("find", words="a" * 101) and "string" in use("playlist", id=5))
        check("no playlist by that id", use("playlist", id="../x&id=1") == "There is no playlist with the id '../x&id=1'.")

        sentence, yes = ask("make_playlist", name="  Night \n drive ", songs=[kino, halo, lines])
        check("a new playlist is asked first, with every song", sentence == "Make a new playlist called “Night drive” with 3 songs, in this order?\n\n1. Кино by Виктор Цой\n2. Halo by Beyoncé\n3. Two Lines by Sly", sentence)
        check("nothing without a yes to just this", lists() == [] and all("inputRequests" in r for r in (yes("decline"), yes("cancel"), yes(name="Other"), yes(songs=[halo]))) and lists() == [], lists())
        check("nor for one that can't ask", rpc("tools/call", able=(), name="make_playlist", arguments={"name": "A", "songs": [halo]})[0] == 400 and lists() == [])
        made = json.loads(yes()["content"][0]["text"])
        check("made after a yes", made == {"id": made["id"], "name": "Night drive", "songs": 3, "open": f"/#/playlist/{made['id']}"} and [e["id"] for e in app.sub("getPlaylist", f"id={made['id']}")["playlist"]["entry"]] == [kino, halo, lines], made)
        check("only once", "inputRequests" in yes() and lists() == [("Night drive", 3)], lists())
        check("a name that's there already is said", "There is already a playlist with that name" in ask("make_playlist", name="Night drive", songs=[halo])[0])
        check("what can't be made", use("make_playlist", name=" ", songs=[halo]) == "The playlist needs a name." and use("make_playlist", name="A", songs=[halo, "nope"]) == "There is no song with the id 'nope'."
              and "1 to 50" in use("make_playlist", name="A", songs=[]) and "1 to 50" in use("make_playlist", name="A", songs=[halo] * 51) and len(lists()) == 1)

        sentence, yes = ask("add_to_playlist", id=made["id"], songs=[river, halo])
        check("adding is asked first, with every song", sentence == "Add 2 songs at the end of the playlist “Night drive”, which has 3 now?\n\n1. River 1 by Nobody\n2. Halo by Beyoncé (already in it)", sentence)
        check("no is no", "inputRequests" in yes("decline") and lists() == [("Night drive", 3)])
        app.sub("updatePlaylist", f"playlistId={made['id']}&name=Renamed", "POST")
        check("a yes to what has changed meanwhile is asked again", "“Renamed”" in yes()["inputRequests"]["yes"]["params"]["message"] and lists() == [("Renamed", 3)])
        _, yes = ask("add_to_playlist", id=made["id"], songs=[river, halo])
        added = json.loads(yes()["content"][0]["text"])
        check("added after a yes, once", added == {"name": "Renamed", "songs": 5, "open": made["open"]} and "inputRequests" in yes()
              and [e["id"] for e in app.sub("getPlaylist", f"id={made['id']}")["playlist"]["entry"]] == [kino, halo, lines, river, halo], added)
        all_ = use("playlists")["playlists"]
        rules = next(p for p in all_ if p["name"] == "By rules")
        check("a list that fills itself can't be added to", "fills itself" in use("add_to_playlist", id=rules["id"], songs=[halo]), rules)
        check("the playlists", next(p for p in all_ if p["name"] == "Renamed") == {"id": made["id"], "name": "Renamed", "songs": 5, "open": made["open"]}, all_)
        got = use("playlist", id=made["id"])
        check("the songs of a playlist", (got["name"], got["count"], got["open"], got["songs"][1]) == ("Renamed", 5, made["open"], {"id": halo, "title": "Halo", "artist": "Beyoncé", "open": f"/#/album/{album}?song={halo}"}) and len(got["songs"]) == 5, got)
        app.sub("updatePlaylist", f"playlistId={made['id']}" + f"&songIdToAdd={halo}" * 55, "POST")
        got = use("playlist", id=made["id"])
        check("a longer one leaves out fields first", got["left_out"] == "the open of each" and got["count"] == len(got["songs"]) == 60 and set(got["songs"][0]) == {"id", "title", "artist"}, got)
        app.sub("updatePlaylist", f"playlistId={made['id']}" + f"&songIdToAdd={halo}" * 200, "POST")
        got = use("playlist", id=made["id"])
        check("and then says how many songs it left out", got["left_out"] == f"the open of each and the id of each and the last {260 - len(got['songs'])}" and got["count"] == 260 and 100 < len(got["songs"]) < 260 and len(json.dumps(got, ensure_ascii=False).encode()) < 8000, got)
        app.sub("deletePlaylist", f"id={made['id']}", "POST")
        check("a playlist that's gone", "There is no playlist" in use("add_to_playlist", id=made["id"], songs=[halo]) and "There is no playlist" in use("playlist", id=made["id"]))

        env.update(BASE_PATH="/music", LOGIN="site")
        sh(*compose, "up", "-d", "--no-build", env=env)
        app = App(sh(*compose, "ps", "-q", "music", env=env), HOST, "/music")
        check("on the shared site: no sign-in, but still the header", rpc("tools/list")[0] == 200 and rpc("tools/list", {"X-HomeOS": None})[0] == 403 and rpc("tools/list", {"Sec-Fetch-Site": "cross-site"})[0] == 403)
        check("addresses under its path", use("find", words="halo")[0]["open"] == f"/music/#/album/{album}?song={halo}")
        made = json.loads(ask("make_playlist", name="One", songs=[halo])[1]()["content"][0]["text"])
        check("and a playlist", made["open"] == f"/music/#/playlist/{made['id']}" and lists() == [("One", 1)], made)
        check("no errors in the log", "Traceback" not in app.logs(), app.logs()[-1500:])
    finally:
        sh(*compose, "down", "-v", env=env, check=False)


PARTS = {"picks": picks_mode, "find": find_mode, "tools": tools_mode, "server": server_mode, "default": default_mode, "uploads": uploads_mode, "same": same_mode, "close": close_mode, "site": site_mode}
if len(sys.argv) > 1:
    with tempfile.TemporaryDirectory() as d:
        os.chmod(d, 0o755)
        PARTS[sys.argv[1]](Path(d))
    print(f"\n{len(failed)} failed" if failed else "")
    raise SystemExit(bool(failed))
if not os.environ.get("IMAGE"):
    print("Building the image…", flush=True)
    sh("docker", "build", "-t", IMAGE, HERE.parent)
running = [subprocess.Popen([sys.executable, __file__, part], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, "IMAGE": IMAGE}) for part in PARTS]
bad = 0
for r in running:
    print(r.communicate()[0], flush=True)
    bad += bool(r.returncode)
print(f"{bad} of {len(PARTS)} parts failed" if bad else "All good")
raise SystemExit(bool(bad))
