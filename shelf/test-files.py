"""Makes everything test.sh needs: two plain books, a hostile one, and podcast feeds. Nothing here comes from anyone else."""
import json
import os
import struct
import sys
import zipfile
import zlib
from email.utils import formatdate

T, WHAT = sys.argv[1], sys.argv[2]


def png(seed, w=300, h=450):
    rows = b"".join(b"\0" + bytes(v for x in range(w) for v in ((x // 3 + seed) % 256, y // 3 % 256, 160)) for y in range(h))
    c = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + c(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + c(b"IDAT", zlib.compress(rows)) + c(b"IEND", b"")


def book(path, title, chapters, css="p { margin: 0 0 1em }", more=None, seed=0):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        files = "".join(f'<item id="c{n}" href="text/c{n}.xhtml" media-type="application/xhtml+xml"/>' for n in range(len(chapters)))
        extra = "".join(f'<item id="x{n}" href="{name}" media-type="text/javascript"/>' for n, name in enumerate(more or {}))
        z.writestr("OEBPS/book.opf", f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">{title}</dc:identifier><dc:title>{title}</dc:title><dc:creator>HomeOS Tests</dc:creator><dc:language>en</dc:language><meta name="cover" content="pic"/></metadata><manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="css" href="book.css" media-type="text/css"/><item id="pic" href="cover.png" media-type="image/png"/>{files}{extra}</manifest><spine>{"".join(f"<itemref idref={chr(34)}c{n}{chr(34)}/>" for n in range(len(chapters)))}</spine></package>')
        z.writestr("OEBPS/nav.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol>' + "".join(f'<li><a href="text/c{n}.xhtml">Chapter {n + 1}</a></li>' for n in range(len(chapters))) + "</ol></nav></body></html>")
        z.writestr("OEBPS/book.css", css)
        z.writestr("OEBPS/cover.png", png(seed))
        for n, body in enumerate(chapters):
            z.writestr(f"OEBPS/text/c{n}.xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{n + 1}</title><link rel="stylesheet" href="../book.css"/></head>{body}</html>')
        for name, text in (more or {}).items():
            z.writestr("OEBPS/" + name, text)


def words(n):
    return "".join("<p>" + " ".join(f"This is sentence {n * 1000 + p * 10 + s} of a book made only for testing." for s in range(6)) + "</p>" for p in range(40))


def trap(name, card="<package/>", box=None, more=()):
    """A file that looks like a book, with something in it that must not be read whole."""
    with zipfile.ZipFile(f"{T}/{name}.epub", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("META-INF/container.xml", box or '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        z.writestr("book.opf", card)
        for n, text in more:
            z.writestr(n, text)


def lie(name, true, said):
    """Changes the size a file inside claims to have, wherever it is written."""
    with open(f"{T}/{name}.epub", "r+b") as f:
        data = f.read()
        f.seek(0)
        f.write(data.replace(struct.pack("<I", true), struct.pack("<I", said)))


def feed(name, title, episodes, when=lambda n: formatdate(1.79e9 + n * 86400), about="", called="Episode {}", more=lambda n: ""):
    """episodes: (number, address). A higher number is newer. "about" and "more" are extra notes and tags."""
    about = about if callable(about) else lambda n, same=about: same
    rows = "".join(f'<item><title>{called.format(n)}</title><guid>{name}-{n}</guid><description>&lt;b&gt;About&lt;/b&gt; number {n} &lt;script&gt;bad()&lt;/script&gt;{about(n)}</description>{more(n)}<pubDate>{when(n)}</pubDate><enclosure url="{a}" type="audio/mpeg" length="1000"/></item>' for n, a in episodes)
    with open(f"{T}/feeds/{name}.part", "w") as f:
        f.write(f'<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel><title>{title}</title><itunes:author>HomeOS Tests</itunes:author><description>Made for testing</description><itunes:image href="http://feeds:8000/cover.png"/>{rows}</channel></rss>')
    os.replace(f"{T}/feeds/{name}.part", f"{T}/feeds/{name}.xml")


here = lambda n: (n, f"http://feeds:8000/{n}.mp3")
news = lambda *all: feed("news", "Daily News", [(n, f"http://feeds:8000/news{n}.mp3") for n in all], called="The News")
if WHAT == "more":   # two new episodes come out
    feed("garden", "The Test Garden", [here(n) for n in range(1, 8)])
    news(4, 3, 2, 1)
elif WHAT == "news":   # the old ones have left the feed
    news(8, 7, 6)
elif WHAT == "undated":
    feed("undated", "No Dates", [here(n) for n in range(5, 0, -1)], when=lambda n: "soon")
else:
    os.makedirs(T + "/feeds")
    open(T + "/feeds/cover.png", "wb").write(png(90, 300, 300))
    book(T + "/plain.epub", "A Plain Book", [f'<body><h1 id="top">Chapter {n + 1}</h1>{words(n)}<p><a id="link" href="c{(n + 1) % 3}.xhtml">Another chapter</a> <img src="../cover.png" alt=""/></p></body>' for n in range(3)])
    book(T + "/second.epub", "A Second Book", [f"<body>{words(5)}</body>"], seed=120)
    # Every way out we could think of. "canary" is an address nothing should ever ask for.
    js = "window.pwned = 1; parent.postMessage({ pwned: 1 }, '*'); fetch('/api/shelf?canary');"
    book(T + "/hostile.epub", "A Hostile Book", [f"""<body onload="{js}">
<script>{js}</script><script src="../bad.js"></script><script src="/api/shelf?canary"></script>
<p id="hello">Hostile text</p><img src="x" onerror="{js}"/><img src="/api/shelf?canary"/><img src="http://canary.invalid/a.png" srcset="/api/shelf?canary 2x"/>
<svg xmlns="http://www.w3.org/2000/svg" onload="{js}" width="9" height="9"><script>{js}</script><image href="/api/shelf?canary" width="9" height="9"/><foreignObject><iframe xmlns="http://www.w3.org/1999/xhtml" src="/?canary"></iframe></foreignObject></svg>
<iframe src="/?canary"></iframe><iframe srcdoc="&lt;script&gt;parent.parent.postMessage({{pwned:1}},'*')&lt;/script&gt;"></iframe><object data="/?canary"></object><embed src="/?canary"/>
<form id="f" action="/api/follow?canary" method="post"><button id="b">Go</button></form><video src="/api/shelf?canary" poster="/api/shelf?canary"></video>
<div style="background-image:url(/api/shelf?canary)">styled</div><style>@import "/api/shelf?canary"; p {{ background: url(http://canary.invalid/b.png) }} @font-face {{ font-family: x; src: url(/api/shelf?canary) }} p {{ font-family: x }}</style>
<meta http-equiv="refresh" content="0;url=/?canary"/><base href="http://canary.invalid/"/><link rel="prefetch" href="/api/shelf?canary"/><link rel="stylesheet" href="http://canary.invalid/c.css"/>
<p><a id="script" href="javascript:{js}">script link</a> <a id="app" href="/api/shelf?canary" target="_top" ping="/api/shelf?canary">app link</a> <a id="away" href="http://canary.invalid/d">outside link</a></p></body>"""],
         css="@import url(/api/shelf?canary); body { background: url(/api/shelf?canary) }", more={"bad.js": js}, seed=200)
    open(T + "/bad.epub", "w").write("not a book")
    with zipfile.ZipFile(T + "/zip.epub", "w") as z:
        z.writestr("hello.txt", "a zip, but not a book")
    trap("card", card=" " * 10**8)                    # a small file that unpacks to an enormous one the engine would read whole
    trap("lying", card=" " * 10**8); lie("lying", 10**8, 1000)
    trap("box", box=" " * 10**8)
    trap("nocard", box='<container><rootfiles><rootfile full-path="gone.opf"/></rootfiles></container>')
    trap("twice", more=[("book.opf", "<package/>")])
    trap("page", more=[("big.xhtml", " " * 10**8)])
    trap("slow", card="<dc:creator" * 180000)         # taken, as only our own search for the author would mind it
    with open(T + "/many.epub", "wb") as f:           # nothing but a list of 400,000 empty files
        f.write((b"PK\1\2" + bytes(42)) * 400000 + struct.pack("<4sHHHHIIH", b"PK\5\6", 0, 0, 65535, 65535, 400000 * 46, 0, 0))
    feed("garden", "The Test Garden", [here(n) for n in range(1, 6)])
    feed("second", "Second Show", [here(8)])
    news(3, 2, 1)
    feed("summer", "Summer Show", [here(n) for n in range(1, 7)], when=lambda n: f"Mon, 0{n} Jul 2024 00:00:00 {'BST' if n > 4 else 'GMT'}")   # the engine can't read BST
    feed("undated", "No Dates", [here(n) for n in range(4, 0, -1)], when=lambda n: "soon")
    feed("huge", "Huge Show", [here(n) for n in range(1, 1001)], about="Very long notes. " * 700)
    # Episodes that point back inside: our own app, the engine, a home router, a cloud server's private address.
    feed("sneaky", "Sneaky Show", [(1, "http://shelf:3700/"), (2, "http://shelf-engine/healthcheck"), (3, "http://192.168.0.1/a.mp3"), (4, "http://169.254.169.254/a.mp3"), (5, "file:///etc/passwd")])
    # Chapters: in the file, in the notes, and none. Then notes whose times aren't chapters. Then a file of chapters the feed
    # points to: a good one, and one at a private address, named outright or reached by a redirect.
    page = lambda text: "<![CDATA[" + text + "]]>"
    lists = {2: "<p>Hello</p><p><a href='http://x.example/'>00:00</a> Intro</p><ul><li>(0:20) - <b>Guest</b> &amp; friend, at 10:30</li></ul>[00:00:40] &lt;img src=x onerror=pwned=1&gt; Goodbye<br>",
             4: "<p>0:05 One</p><p>0:40 Two</p><p>0:20 Three</p>", 5: "<p>0:10 Doors open</p><p>19:30 Music</p>", 6: "<p>Out at 0:10. Back at 0:30.</p><p>0:20 The only one</p><p>0:30 am, somewhere</p>",
             7: "<h3>Timestamps</h3>00:00 Intro<br>00:20 News<br>00:40 End", 8: "<p><strong>Chapters:</strong> 00:05 Intro<br>00:20-00:40 News</p><p>Tickets: 0:30 Friday</p>", 9: "<p>0:10-0:20 am Keynote</p><p>0:20-0:30 am Panel</p>"}
    notes = lambda n: "</description><content:encoded xmlns:content='http://purl.org/rss/1.0/modules/content/'>" + page(lists[n]) + "</content:encoded><description>" if n in lists else ""
    feed("chapters", "Chapter Show", [(3, "http://feeds:8000/marked.mp3"), here(2), here(1)], about=notes)
    feed("wrong", "Wrong Times", [here(n) for n in (6, 5, 4)], about=notes)
    feed("headed", "Headed Show", [(n, f"http://feeds:8000/{n - 6}.mp3") for n in (9, 8, 7)], about=notes)
    points = {3: "http://feeds:8000/list.json", 2: "http://feeds:8000/away", 1: "http://inside:8000/list.json"}
    feed("points", "Pointing Show", [here(n) for n in (3, 2, 1)], more=lambda n: f'<podcast:chapters url="{points[n]}" type="application/json+chapters"/>')
    feed("odd", "Café Olé", [here(2), here(1)], called="Crème brûlée’s 100%_* “best\" \\ 🎧 {}")
    json.dump({"version": "1.2.0", "chapters": [{"startTime": 0, "title": "From the feed"}, {"startTime": 5, "title": "A picture", "toc": False}, {"startTime": 30.5, "title": "Later on"}]}, open(T + "/feeds/list.json", "w"))
    open(T + "/feeds/serve.py", "w").write('''from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
class Feeds(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/away": return super().do_GET()
        self.send_response(302); self.send_header("Location", "http://inside:8000/list.json"); self.send_header("Content-Length", "0"); self.end_headers()
ThreadingHTTPServer(("", 8000), lambda *a: Feeds(*a, directory="/feeds")).serve_forever()
''')
    open(T + "/marks.txt", "w").write(";FFMETADATA1\n" + "".join(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={a}\nEND={b}\ntitle={t}\n" for a, b, t in ((2000, 20500, "The start"), (20500, 45000, "<b>The middle</b> of a chapter whose name is far too long to fit on a phone"), (45000, 60000, "The end"))))
    open(T + "/feeds/search", "w").write(json.dumps({"results": [{"collectionName": "The Test Garden", "artistName": "HomeOS Tests", "feedUrl": "http://feeds:8000/garden.xml", "artworkUrl100": "http://evil.example/a.jpg"}, {"collectionName": "No feed"}]}))
    open(T + "/list.opml", "w").write('<?xml version="1.0"?><opml version="1.0"><body><outline text="Folder"><outline type="rss" text="Second" xmlUrl="http://feeds:8000/second.xml"/><outline type="rss" text="Garden again" xmlUrl="http://feeds:8000/garden.xml"/></outline><outline type="rss" text="Inside" xmlUrl="http://192.168.0.1/feed"/></body></opml>')
