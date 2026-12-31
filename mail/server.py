"""HomeOS Mail: one person's mail over IMAP and SMTP. The newest mail is kept here for a fast list and search; all of it stays with the mail provider."""
import base64
import binascii
import codecs
import hashlib
import http.client
import imaplib
import ipaddress
import json
import os
import quopri
import random
import re
import secrets
import select
import smtplib
import socket
import sqlite3
import ssl
import threading
import time
import unicodedata
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, getaddresses, make_msgid
from html import escape
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import takewhile
from urllib.parse import parse_qs, quote, unquote_to_bytes, urljoin, urlsplit, urlunsplit

DATA = os.environ.get("DATA", "/data")
BASE = os.environ.get("BASE_PATH", "")   # such as "/mail", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
HERE = os.path.dirname(os.path.abspath(__file__))
DAYS, MOST = int(os.environ.get("KEEP_DAYS") or 90), int(os.environ.get("KEEP_MOST") or 5000)   # how much is kept here, for each account
PACE = float(os.environ.get("PACE", 1))   # test.py only: makes every wait shorter
TEST_PICTURES = os.environ.get("TEST_PICTURES")   # test.py only: "127.0.0.1:port" that plays every web server with pictures
TLS = ssl.create_default_context(cafile=os.environ.get("TEST_CA"))   # TEST_CA, for test.py only: the certificate of its stand-in. It is checked like any other
WEB = ssl.create_default_context()
KB, MB, DAY = 2**10, 2**20, 86400
AWAY = "The mail server can't be reached right now. It keeps trying."
SHUT = "The mail server refused the password. Make a new app password, and save it in Settings."
BUSY = "The mail server doesn't let this app in right now. It tries again later."
FALSE = "The mail server couldn't prove who it is, so the password wasn't sent to it."
FULL = "The mailbox is full. Delete something first, then empty the bin."
GONE = "That message isn't there any more."


class Refused(Exception):
    """A status code, and why."""


class Trouble(Exception):
    """An account can't be used now. Has the reason in words for him, and whether to wait long before the next try."""


# ---- What is kept

os.umask(0o077)
os.makedirs(DATA, exist_ok=True)
DB, LOCK = sqlite3.connect(DATA + "/mail.db", check_same_thread=False, isolation_level=None), threading.RLock()
DB.row_factory = sqlite3.Row
# "place" is what a message is to this page: inbox, sent, archive, bin, or old for one that a search on the server found.
# "folder" and "uid" are where the server has it, and only mean anything together with "validity".
DB.executescript("""
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS mail (id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, folder TEXT, validity INT, uid INT, place TEXT, home TEXT, msgid TEXT, refs TEXT, thread TEXT,
  at REAL, name TEXT, addr TEXT, people TEXT, subject TEXT, seen INT, snip TEXT, parts TEXT, size INT, cut INT, kept REAL, UNIQUE (account, folder, validity, uid));
CREATE INDEX IF NOT EXISTS by_thread ON mail (thread);
CREATE INDEX IF NOT EXISTS by_place ON mail (place, thread, at, seen);
CREATE INDEX IF NOT EXISTS by_msgid ON mail (msgid);
CREATE TABLE IF NOT EXISTS links (account TEXT, msgid TEXT, thread TEXT, PRIMARY KEY (account, msgid)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS link_threads ON links (thread);
CREATE TABLE IF NOT EXISTS sends (request TEXT PRIMARY KEY, state TEXT, why TEXT, msgid TEXT, at REAL, what TEXT);
CREATE TABLE IF NOT EXISTS tries (account TEXT, folder TEXT, validity INT, uid INT, n INT, at REAL, PRIMARY KEY (account, folder, validity, uid)) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5 (subject, people, text, tokenize = "unicode61 remove_diacritics 2");
UPDATE sends SET state = 'unknown' WHERE state = 'sending';""")   # it was stopped in the middle of sending


def db(sql, *args):
    with LOCK:
        return [dict(r) for r in DB.execute(sql, args)]


@contextmanager
def together():
    """Everything inside is saved, or nothing."""
    with LOCK:
        DB.execute("BEGIN")
        try:
            yield
            DB.execute("COMMIT")
        except BaseException:
            DB.execute("ROLLBACK")
            raise


def marks(items):
    return ",".join("?" * len(items))


def forget(ids):
    ids = list(ids)
    for i in range(0, len(ids), 500):
        some = ids[i:i + 500]
        db(f"DELETE FROM mail WHERE id IN ({marks(some)})", *some)
        db(f"DELETE FROM words WHERE rowid IN ({marks(some)})", *some)


# ---- Reading what strangers wrote. Nothing here may fail, stall or trust anything

def plain(text):
    """One line without control characters, or marks that turn text around ("gpj.exe" for "exe.jpg")."""
    return " ".join("".join(" " if c in "\t\r\n" else c for c in text if c in "\t\r\n" or c == "\u200d" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co")).split())


def lettered(data, charset="utf-8"):
    """Bytes to text, whatever they claim to be. Only real charsets: Python also has "codecs" that aren't, and slow ones."""
    charset = (charset or "utf-8").strip().strip("\"'").lower()
    if charset in ("utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "latin1") or not re.fullmatch(r"(iso|windows|cp|gb|big5|euc|shift|ks_?c|koi8|mac|tis|x-mac|x-sjis|sjis|hz)[\w.:-]{0,30}", charset):
        try:
            return codecs.getincrementaldecoder("utf-8")().decode(data, charset.startswith(("iso", "latin")))   # a letter cut in half at the end is no error
        except UnicodeDecodeError:
            charset = "utf-8" if charset in ("utf-8", "utf8") else "windows-1252"
    try:
        return data.decode({"iso-8859-1": "windows-1252", "ks_c_5601-1987": "cp949"}.get(charset, charset), "replace")
    except (LookupError, UnicodeError, ValueError):
        return data.decode("windows-1252", "replace")


def unpacked(data, way):
    way = (way or "").strip().lower()
    if way == "base64":
        data = re.sub(rb"[^A-Za-z0-9+/]", b"", data)
        data = data[:len(data) - (len(data) % 4 == 1)]
        return binascii.a2b_base64(data + b"=" * (-len(data) % 4))
    return quopri.decodestring(data) if way == "quoted-printable" else data


def worded(value):
    """A header with its =?charset?B?...?= words decoded. Neighbours are joined first, as some cut a letter in half."""
    out = []   # [charset or None, bytes or text]
    for m in re.finditer(r"=\?([^?\s]{1,60})\?([bBqQ])\?([^?]{0,2000})\?=(?:\s+(?==\?))?|=|[^=]+", value[:8 * KB]):
        if not m[1]:
            out.append([None, m[0]])
            continue
        data, charset = m[3].encode("utf-8", "replace"), m[1].split("*")[0].lower()
        data = unpacked(data, "base64") if m[2] in "bB" else quopri.decodestring(data, header=True)
        if out and out[-1][0] == charset:
            out[-1][1] += data
        else:
            out.append([charset, data])
    return plain("".join(lettered(x, charset) if charset else x for charset, x in out))


def headers(raw):
    found = {}
    for line in re.split(rb"\r?\n(?![ \t])", raw):
        name, colon, value = line.partition(b":")
        if colon and len(name) < 60:
            found.setdefault(name.strip().lower().decode("latin-1"), re.sub(r"\r?\n[ \t]*", " ", lettered(value)).strip())
    return found


def people(value):
    """[name, address] of everyone in a header. A name that is itself another address is not believed."""
    out = []
    for name, addr in getaddresses([value[:32 * KB]], strict=False)[:100]:
        addr = plain(addr)[:254]
        if "@" in addr:
            name = worded(name)[:100]
            out.append(["" if "@" in name and addr.lower() not in name.lower() else name, addr])
    return out


def shown(parts, view):
    """The parts that make up the message's words: as "text", or as "html" where it has that."""
    return [p for p in parts if view in p.get("in", ())]


html_in = lambda parts: any(p["type"] == "text/html" for p in parts)


def named(params):
    """A file name from a part's settings, also in the numbered and coded forms, or an empty one."""
    for key in ("filename", "name"):
        if key in params:
            return worded(params[key])
        pieces = sorted((int(m[1] or 0), k, bool(m[2])) for k in params if (m := re.fullmatch(re.escape(key) + r"(?:\*(\d{1,3}))?(\*?)", k)))
        if pieces:
            charset, data = "utf-8", b""
            for n, k, coded in pieces:
                value = params[k]
                if coded and not n and value.count("'") >= 2:
                    charset, _, value = value.split("'", 2)
                data += unquote_to_bytes(value) if coded else value.encode("utf-8", "replace")
            return plain(lettered(data, charset))
    return ""


def safe_name(name):
    name = re.sub(r'[/\\:*?"<>|%\x00-\x1f]', "_", plain(name)).strip(" .")
    base, dot, end = name.rpartition(".")
    if not dot or len(end) > 10:
        base, end = name, ""
    base = base[:100].rstrip(" .") or "attachment"
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", base):
        base = "_" + base
    return base + ("." + end if end else "")


word = lambda x: lettered(bytes(x)) if isinstance(x, (bytes, bytearray)) else ""


def structure(node):
    """The parts of a message, from what the server says about its build. At most 300, and 20 deep."""
    out = []

    def look(node, at, depth):
        """Adds a part and what is in it. Returns which of them to show as text, and which as HTML."""
        if not isinstance(node, list) or not node or depth > 20 or len(out) >= 300:
            return [], []
        if isinstance(node[0], list):
            kids = [look(kid, f"{at}.{n}" if at else str(n), depth + 1) for n, kid in enumerate(takewhile(lambda x: isinstance(x, list), node), 1)]
            if word(next((x for x in node if not isinstance(x, list)), None)).lower() != "alternative":   # one after the other, also with an attachment in between
                return [p for k in kids for p in k[0]], [p for k in kids for p in k[1]]
            texts, htmls = [k[0] for k in kids if k[0]], [k[1] for k in kids if k[1]]   # the same thing several times over
            return next((k for k in texts if not html_in(k)), (texts or [[]])[0]), next((k for k in reversed(htmls) if html_in(k)), (htmls or [[]])[0])
        settings = lambda x: {word(k).lower(): word(v)[:1000] for k, v in zip(x[::2], x[1::2])} if isinstance(x, list) else {}
        node = node + [None] * 7
        kind, params = f"{word(node[0])}/{word(node[1])}".lower()[:100], settings(node[2])
        placed = next((x for x in node[7:] if isinstance(x, list) and x and word(x[0]).lower() in ("attachment", "inline")), [None])
        name = named({**params, **settings(placed[1] if len(placed) > 1 else None)})
        p = {"at": at or "1", "type": kind, "way": word(node[5]).lower()[:20], "size": int(node[6]) if word(node[6]).isdigit() else 0}
        cid, apart = word(node[3]).strip("<> ")[:200], word(placed[0]).lower() == "attachment"
        out.append(p)
        if kind in ("text/plain", "text/html") and not name and not apart:
            p["charset"] = params.get("charset", "")[:40]
            return [p], [p]
        p["file"] = safe_name(name or {"message/rfc822": "message.eml", "text/calendar": "invitation.ics"}.get(kind, "attachment"))
        if cid and not apart and kind.startswith("image/"):
            p["cid"] = cid
        return [], []

    for view, parts in zip(("text", "html"), look(node, "", 0)):
        for p in parts:
            p.setdefault("in", []).append(view)
    return out


TOKEN = re.compile(rb'\s*(?:([()])|"([^"\\]*(?:\\.[^"\\]*)*)"|((?:[^\s()"\[]|\[[^\]]*\])+)|(\S))', re.S)


def parsed(data):
    """The server's answers as nested lists: one for each message or folder. Of a list inside one, such as a message with
    thousands of parts, only the first 8000 pieces are kept, as each takes much more memory here than in the answer."""
    out, stack, room, deep = [], [[]], 8000, 0   # deep: how many lists it is inside of that aren't kept
    for item in data:
        text = item[0][:item[0].rfind(b"{")] if isinstance(item, tuple) else item or b""
        for m in TOKEN.finditer(text):
            if deep:
                deep += (m[1] == b"(") - (m[1] == b")")
                continue
            if len(stack) > 2:
                room -= 1
                if room < 0 and m[1] != b")":
                    deep = int(m[1] == b"(")
                    continue
            if m[1] == b"(":
                stack.append([])
            elif m[1]:
                if len(stack) > 1:
                    done = stack.pop()
                    stack[-1].append(done)
            elif m[2] is not None:
                stack[-1].append(re.sub(rb"\\(.)", rb"\1", m[2]))
            elif m[3]:
                stack[-1].append(None if m[3].upper() == b"NIL" else m[3])
        if isinstance(item, tuple):
            if not deep and (len(stack) < 3 or room > 0):
                stack[-1].append(item[1])
        elif len(stack) == 1:
            out.append(stack[0]) if stack[0] else None
            stack, room, deep = [[]], 8000, 0
    return out


def fetched(data):
    """{uid: {what: value}} from a FETCH."""
    found = {}
    for line in parsed(data):
        if len(line) > 1 and isinstance(line[1], list):
            got = {("BODY[" if word(k).upper().startswith("BODY[") else word(k).upper()): v for k, v in zip(line[1][::2], line[1][1::2])}
            if word(got.get("UID")).isdigit():
                found.setdefault(int(got["UID"]), {}).update(got)
    return found


class Words(HTMLParser):
    """Only the text of an HTML message, for the list and for searching."""
    SKIP = ("script", "style", "title", "template")

    def __init__(self, html):
        super().__init__()
        self.out, self.skip = [], None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.skip = tag if tag in self.SKIP else self.skip
        if tag in ("p", "div", "br", "tr", "li", "table", "blockquote", "h1", "h2", "h3", "h4"):
            self.out.append("\n")
        elif tag in ("td", "img"):
            self.out.append(" ")

    def handle_endtag(self, tag):
        self.skip = None if tag == self.skip else self.skip

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def text_of(html):
    return re.sub(r" ?\n[ \n]*", "\n", re.sub(r"[^\S\n]+", " ", "".join(Words(html).out))).strip()


def tidy(text):
    return re.sub(r"\n{3,}", "\n\n", "".join(c for c in text.replace("\r\n", "\n").replace("\r", "\n") if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))).strip()


def snippet(text):
    lines = [l for l in text[:4000].split("\n") if not l.startswith(">")]
    return re.sub(r"[\u034f\u2800\u3164]|[-_=*]{4,}", "", plain(re.sub(r"<?https?://\S+", "", " ".join(lines))))[:200].strip()


# ---- Showing HTML mail: only what is on these lists gets through, written anew. The frame it is shown in allows no scripts either

TAGS = set("a abbr b big blockquote br caption center cite code col colgroup dd del div dl dt em font h1 h2 h3 h4 h5 h6 hr i img ins li ol p pre q s small span strike strong sub sup table tbody td tfoot th thead tr tt u ul wbr".split())
VOID = {"br", "hr", "img", "wbr", "col"}
DROP = {"script", "style", "title", "template", "svg", "math", "textarea", "select", "iframe", "noframes", "noembed", "xmp", "object", "audio", "video", "canvas"}   # with all that is in them
LOOKS = set("align valign width height bgcolor color face size dir lang colspan rowspan cellpadding cellspacing border start type".split())
STYLES = re.compile(r"(background|background-color|border(-(top|right|bottom|left))?(-(color|style|width))?|border-(collapse|spacing|radius)|clear|color|direction|display|float|font(-(family|size|style|weight|variant))?|height|letter-spacing|line-height|list-style(-type)?"
                    r"|margin(-(top|right|bottom|left))?|(max|min)-(width|height)|padding(-(top|right|bottom|left))?|table-layout|text-(align|decoration|indent|transform)|vertical-align|white-space|width|word-(break|spacing|wrap)|overflow-wrap)")
FILES_END = "js|py|md|txt|pdf|doc|docx|xls|xlsx|csv|zip|html|htm|css|png|jpg|jpeg|gif|json|php|sh"


def styles(text):
    keep = []
    for rule in text[:4000].split(";"):
        name, _, value = rule.partition(":")
        name, value = name.strip().lower(), value.strip()
        if (STYLES.fullmatch(name) and re.fullmatch(r"[\w\s#%.,()'\"!+-]{1,200}", value) and not re.search(r"(?i)url|image|expression|var\(|attr|env\(|\d[sdl]?v([hwib]|min|max)", value)
                and not ("-" in value and re.search("margin|indent|spacing", name))):
            keep.append(f"{name}:{value}")
    return ";".join(keep)


def web_address(raw):
    """(the address, its host) exactly as a browser will take it, or None. Browsers read "\\" as "/" and skip line ends; a name before "@" only misleads."""
    raw = re.sub(r"[\t\r\n]", "", (raw or "").strip("".join(map(chr, range(33))) + "\x7f")).replace("\\", "/")[:4000]
    try:
        u = urlsplit(raw)
        if u.scheme.lower() not in ("http", "https") or not raw[len(u.scheme):].startswith("://"):
            return None
        host = (u.hostname or "").encode("idna").decode().lower().rstrip(".")
        if not re.fullmatch(r"([a-z0-9_]([a-z0-9_-]{0,62})\.)*[a-z0-9]([a-z0-9-]{0,62})", host):
            return None
        return urlunsplit((u.scheme.lower(), host + (f":{u.port}" if u.port else ""), quote(u.path, safe="/%:@!$&'()*+,;=~-._"), quote(u.query, safe="/%:@!$&'()*+,;=~-._?"), quote(u.fragment, safe="/%:@!$&'()*+,;=~-._?"))), host
    except (ValueError, UnicodeError):
        return None


def claimed(text):
    """The hosts that a link's visible words seem to promise."""
    found, odd = [], 0
    for m in re.finditer(r"(?i)(https?://)?([\w.-]{4,})(@?)", unicodedata.normalize("NFKC", text[:2000]).replace("\u3002", ".")[:4000]):
        for run in re.split(r"\.{2,}", m[2]) if not m[3] else []:
            labels = run.split(".")
            while labels and not re.fullmatch(r"[^\W\d_]{2,24}", labels[-1]):
                labels.pop()
            start = next((n + 1 for n in range(len(labels) - 2, -1, -1) if not re.fullmatch(r"[^\W_][\w-]{0,62}", labels[n])), 0)
            labels = labels[start:]
            if len(labels) < 2 or not (m[1] or labels[0].lower() == "www") and (re.fullmatch(FILES_END, labels[-1].lower()) or re.fullmatch("[A-Z][a-z]+", labels[-1])):   # a file, or "the end.Next"
                continue
            host = ".".join(labels).lower()
            if not host.isascii() and (odd := odd + 1) < 10:   # this takes long, and what is left as it is differs from every real host
                try:
                    host = host.encode("idna").decode().lower()
                except UnicodeError:
                    pass
            found.append(host.removeprefix("www."))
    return list(dict.fromkeys(found))


HIDDEN = re.compile(r"display:\s*none|font(-size)?:\s*(0+(\.0*)?(?![\d.])|[0-3](\.\d*)?(px|pt)|0?\.[0-2])")
SIZE = 2 * MB   # of a cleaned message. A small one can grow a lot, as each "&" is written as "&amp;"


class Clean(HTMLParser):
    """HTML written anew, as bytes, with a note of where the pictures from the web go. "pieces": several make one message."""
    def __init__(self, pieces, cids):
        super().__init__()
        self.cids, self.out, self.holes, self.extra, self.body, self.cut = cids, bytearray(), [], 0, "", False
        self.open, self.remote, self.warnings, self.drop, self.link, self.hidden = [], [], [], None, None, 0
        for piece in [pieces] if isinstance(pieces, str) else pieces:
            self.feed(piece)
            self.close()
            self.end_link()
            for tag in reversed(self.open):
                self.put(f"</{tag}>")
            self.reset()
            self.open, self.hidden, self.drop = [], 0, self.drop if self.cut else None

    def put(self, text):
        self.out += text.encode("utf-8", "replace")

    def full(self):
        if len(self.out) + self.extra > SIZE and not self.cut:
            self.end_link()
            self.cut, self.drop = True, ["", 1]   # nothing ends this, so all the rest is left out
        return self.cut

    def say(self, text):
        if text not in self.warnings and len(self.warnings) < 5:
            self.warnings.append(text)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_starttag(self, tag, attrs):
        if self.drop:
            self.drop[1] += tag == self.drop[0]
            return
        self.unseen()
        if tag in DROP:
            self.drop = [tag, 1]
            return
        if self.full() or tag not in TAGS and tag not in ("html", "body") or len(self.open) > 200:
            return
        attrs = {k: v or "" for k, v in reversed(attrs)}   # of two with one name, a browser takes the first
        if tag not in TAGS:   # its colours go on our own page, or light text would stand on white
            look = [f"{to}:{attrs[k]}" for k, to in (("bgcolor", "background-color"), ("text", "color")) if re.fullmatch(r"#?\w{1,30}", attrs.get(k, ""))]
            look += [x for x in styles(attrs.get("style", "")).split(";") if re.match("background|color|font|direction|line-height|text-align", x)]
            self.body = ";".join([self.body, *look])[:2000].strip(";")
            return
        put = "".join(f' {k}="{escape(attrs[k])}"' for k in attrs if k in LOOKS and re.fullmatch(r"[\w#%.,\- ]{1,60}", attrs[k]))
        if "style" in attrs and (style := styles(attrs["style"])):
            put += f' style="{escape(style)}"'
        else:
            style = ""
        if self.link and (put or tag not in ("b", "strong", "i", "em", "u", "wbr")):
            self.link["plain"] = False
        if tag == "img":
            return self.picture(attrs, put)
        if tag == "a":
            self.end_link()
            put += self.start_link(attrs.get("href", ""))
        self.put(f"<{tag}{put}>")
        if tag not in VOID:
            self.open.append(tag)
            if HIDDEN.search(style) and not self.unseen():
                self.hidden = len(self.open)

    def unseen(self):
        """Whether this is inside something that can't be seen."""
        self.hidden = self.hidden if len(self.open) >= self.hidden else 0
        return bool(self.hidden)

    def words(self, text):
        """Notes what a link says: all of it, and what of that can be seen."""
        if self.link:
            self.link["text"] = (self.link["text"] + text[:2000])[:2000]
            if not self.unseen():
                self.link["seen"] = (self.link["seen"] + text[:2000])[:2000]

    def picture(self, attrs, put):
        alt, src = plain(attrs.get("alt", ""))[:200], attrs.get("src", "").strip()
        self.words(f" {alt} ")
        if src.lower().startswith("cid:"):
            if (n := self.cids.get(unquote_to_bytes(src[4:]).decode("utf-8", "replace"))) is not None:
                self.put(f'<img src="../picture/{n}" alt="{escape(alt)}"{put}>')
            return
        tiny = any(re.fullmatch(r"\s*[0-2](\.\d+)?(px)?\s*", attrs.get(k, "")) for k in ("width", "height"))   # only there to tell the sender that it was opened
        if (to := web_address("https:" + src if src.startswith("//") else src)) and not tiny and (to[0] in self.remote or len(self.remote) < 200):
            if to[0] not in self.remote:
                self.remote.append(to[0])
            self.holes.append((len(self.out), self.remote.index(to[0]), alt, put))
            self.extra += len(alt) * 6 + len(put) + 200

    def start_link(self, href):
        if href.strip().lower().startswith("mailto:"):
            to = plain(unquote_to_bytes(href.strip()[7:].split("?")[0]).decode("utf-8", "replace"))[:254]
            if re.fullmatch(r"[^\s@<>\"]+@[\w.-]+", to):
                self.link = {"to": "mailto:" + quote(to, safe="@+"), "host": to.rpartition("@")[2].lower(), "mail": to}
        elif found := web_address(href):
            self.link = {"to": found[0], "host": found[1], "mail": None}
        if not self.link:
            return ""
        self.link.update(text="", seen="", plain=True)
        return f' href="{escape(self.link["to"])}" title="{escape(self.link["to"][:300])}" target="_blank" rel="noopener noreferrer"'

    def end_link(self):
        """After each link stands where it really goes, unless its words are nothing but that. Words that only look the same, or that were
        styled in any way, don't count, as part of them may be hidden."""
        if not (link := self.link):
            return
        self.link = None
        if "a" in self.open:
            while (tag := self.open.pop()) != "a":
                self.put(f"</{tag}>")
            self.put("</a>")
        host, wrong = link["host"].removeprefix("www."), []
        to = link["mail"] or host
        for text in dict.fromkeys((link["seen"], link["text"])):
            text = "".join(c for c in text if unicodedata.category(c) != "Cf")
            if link["mail"]:
                wrong += [w for w in re.findall(r"(?<![^\s<>()@])[^\s<>()@]{1,64}@[\w.-]*\w", text) if w.lower() != to.lower()]
            wrong += [w for w in claimed(text) if w != host and not host.endswith("." + w) and not w.endswith("." + host)]
        if wrong:
            self.say(f"A link here says {wrong[0][:300]}, but goes to {to}.")
            self.put(f'<span class="homeos wrong"> Really goes to {escape(to)} </span>')
        elif not link["plain"] or not re.fullmatch(re.escape(to) if link["mail"] else r"(https?://)?(www\.)?" + re.escape(to) + r"([/?#]\S*)?", link["text"].strip(), re.I | re.A):
            self.put(f'<span class="homeos"> {escape(to)} </span>')

    def handle_endtag(self, tag):
        if self.drop:
            self.drop[1] -= tag == self.drop[0]
            self.drop = self.drop if self.drop[1] else None
            return
        if tag == "a" and self.link:
            return self.end_link()
        if tag in self.open[-60:] and tag not in VOID:
            if self.link and "a" in self.open and tag not in self.open[len(self.open) - self.open[::-1].index("a"):]:
                self.end_link()   # what the link is in ends, so the link does too
                if tag not in self.open:
                    return
            while (last := self.open.pop()) != tag:
                self.put(f"</{last}>")
            self.put(f"</{tag}>")

    def handle_data(self, data):
        if not self.drop and not self.full():
            self.words(data)
            self.put(escape(data.replace("\0", "")[:SIZE - len(self.out)]))

    def page(self, id_, pictures):
        show = lambda k, alt, put: f'<img src="../remote/{id_}/{k}" alt="{escape(alt)}"{put}>' if pictures else f'<span class="homeos">{escape(alt)}</span>' if alt else ""
        out, done, all_ = [FRAME.encode(), f'<body style="{escape(self.body)}">'.encode()], 0, memoryview(self.out)
        for at, *hole in self.holes:
            out += all_[done:at], show(*hole).encode("utf-8", "replace")
            done = at
        return b"".join((*out, all_[done:], b"</body></html>"))


FRAME = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Message</title><style>
body { background: #fff; color: #1c1c26; font: 16px/1.5 system-ui, -apple-system, Roboto, sans-serif; margin: 0; padding: 16px; overflow-wrap: break-word; }
img { max-width: 100%; height: auto; } blockquote { margin: 8px 0; padding-left: 12px; border-left: 3px solid #d4d4dc; } pre { white-space: pre-wrap; } a { color: #1d4ed8; }
.homeos { all: initial !important; font: 12px/1.4 system-ui, sans-serif !important; color: #5b5b6b !important; background: #fff !important; overflow-wrap: anywhere !important; } .homeos.wrong { color: #b91c1c !important; font-weight: 700 !important; }
</style></head>"""


# ---- Talking to the mail server

class Imap(imaplib.IMAP4):
    """imaplib over TLS only, with a limit on how long and how large an answer may be, and with waiting for news (IDLE)."""
    def __init__(self, at):
        self.buf, self.end, self.room, self.pieces, self.caps = bytearray(), time.monotonic() + 30, 32 * MB, 3000, set()
        super().__init__(at[0], at[1], 15)

    def open(self, host="", port=993, timeout=None):
        self.host, self.port = host, port
        raw = socket.create_connection((host, port), timeout)
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        try:
            self.sock = TLS.wrap_socket(raw, server_hostname=host)
        except BaseException:
            raw.close()
            raise

    def more(self):
        left = self.end - time.monotonic()
        if left <= 0:
            raise self.abort("too slow")
        self.sock.settimeout(min(left, 45))
        data = self.sock.recv(64 * KB)
        self.room -= len(data)
        if not data or self.room < 0:
            raise self.abort("hung up, or too much")
        self.buf += data

    def read(self, size):
        self.pieces -= 1
        if size > 16 * MB or self.pieces < 0:
            raise self.abort("too much")
        return self.next(size)

    def next(self, size):
        while len(self.buf) < size:
            self.more()
        data = bytes(self.buf[:size])
        del self.buf[:size]
        return data

    def readline(self):
        looked = 0
        while (end := self.buf.find(b"\n", looked)) < 0:
            looked = len(self.buf)
            self.more()
        return self.next(end + 1)

    def send(self, data):
        self.sock.settimeout(45)
        self.sock.sendall(data)

    def shutdown(self):
        self.sock.close()

    def socket(self):
        return self.sock

    def do(self, name, *args, seconds=60, room=32 * MB):
        """One command, which must work."""
        self.end, self.room, self.pieces = time.monotonic() + seconds, room, 3000
        kind, data = self.uid(name[4:], *args) if name.startswith("UID ") else getattr(self, name)(*args)
        if kind != "OK":
            said = b" ".join(d for d in data if isinstance(d, bytes)).upper()
            raise Refused(507, FULL) if b"OVERQUOTA" in said else self.error("refused")
        return data

    def numbers(self, *what):
        return {int(n) for line in self.do("UID SEARCH", *what) for n in (line or b"").split() if n.isdigit()}

    def look(self, folder, change=False):
        """Opens a folder, by default so that nothing in it can be changed. Returns its validity."""
        self.do("select", quoted(folder), not change)
        return int((self.response("UIDVALIDITY")[1] or [b"0"])[0] or 0)

    def idle_for(self, seconds, bell):
        """Waits for news from the server, the bell or the time. False if the server can't do this after all."""
        until, told, news = time.monotonic() + seconds, False, False
        self.end, self.room, going = time.monotonic() + 60, 32 * MB, False
        self.send(b"HOME1 IDLE\r\n")
        while True:
            if going and not news and b"\n" not in self.buf and not self.sock.pending():
                left = until - time.monotonic()
                ready = select.select([self.sock, bell], [], [], max(left, 0))[0]
                if bell in ready or not ready:
                    news = True
            if going and news and not told:
                told, self.end = True, time.monotonic() + 30
                self.send(b"DONE\r\n")
            line = self.readline().strip().upper()
            if line.startswith(b"HOME1 "):
                return line.startswith(b"HOME1 OK")
            if line.startswith(b"* BYE"):
                raise self.abort("bye")
            if line.startswith(b"+"):
                going, self.end = True, until + 60
            news = news or bool(re.match(rb"\* (\d+ (EXISTS|EXPUNGE|FETCH)|VANISHED)", line))


def quoted(text):
    return '"' + re.sub(r"[\x00-\x1f\x7f]", "", text).replace("\\", "\\\\").replace('"', '\\"') + '"'


HEADS = "FROM TO CC REPLY-TO SUBJECT MESSAGE-ID IN-REPLY-TO REFERENCES"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PLACES = {"sent": (r"\sent", "sent", "sent mail", "sent items", "sent messages"), "bin": (r"\trash", "trash", "bin", "deleted items", "deleted messages"), "archive": (r"\archive", "archive", "archives"), "all": (r"\all",)}


def ids_in(value):
    return re.findall(r"<[^<>\s]{1,300}>", value)


class Account:
    def __init__(self, user, password, imap, smtp):
        self.user, self.imap, self.smtp = user, imap, smtp
        self.password = password.replace(" ", "") if re.fullmatch(r"([a-z]{4} ){3}[a-z]{4}", password) else password   # as Google shows its app passwords
        self.error, self.ready, self.hold, self.gmail, self.places, self.done = None, False, 0, False, {"inbox": "INBOX"}, 0
        self.version, self.lock, self.m, self.at, self.used = 0, threading.RLock(), None, None, 0   # version: how many changes he made here
        self.ear, self.bell = os.pipe()
        os.set_blocking(self.bell, False)
        self.sent_due, self.idles, self.moving = 0, True, 0
        self.gone, self.taking, self.thread = threading.Event(), None, None   # taking: the connection that takes in mail

    def start(self):
        self.gone.clear()
        self.error, self.ready, self.hold, self.sent_due = None, False, 0, 0
        self.thread = threading.Thread(target=self.keep_up, daemon=True)
        self.thread.start()

    def stop(self):
        """Takes in no more, and hangs up. Whatever it is waiting for ends at once."""
        self.gone.set()
        self.ring(True)
        try:
            if m := self.taking:
                m.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass   # it hung up by itself
        if self.thread:
            self.thread.join(30)
        with self.lock:
            self.close()

    def ring(self, sent=False):
        """Asks for a fresh look at the server."""
        self.sent_due = 0 if sent else self.sent_due
        try:
            os.write(self.bell, b"!")
        except BlockingIOError:
            pass

    def connect(self):
        """What goes wrong here is told in our own words, as Python's errors may quote what was sent."""
        try:
            m = Imap(self.imap)
        except ssl.SSLCertVerificationError:
            raise Trouble(FALSE, True) from None
        except (OSError, ValueError, imaplib.IMAP4.error):
            raise Trouble(AWAY, False) from None
        try:
            m.end = time.monotonic() + 45
            m.login(self.user, self.password)
            m.caps = set(word(m.do("capability")[-1]).upper().split())
            if not self.done:
                self.find_places(m)
            return m
        except (imaplib.IMAP4.abort, OSError):
            m.shutdown()
            raise Trouble(AWAY, False) from None
        except (imaplib.IMAP4.error, ValueError) as e:
            m.shutdown()
            raise Trouble(BUSY if re.search("(?i)unavailable|too many|inuse|limit|try again|temporar", str(e)) else SHUT, True) from None

    def find_places(self, m):
        self.gmail = "X-GM-EXT-1" in m.caps
        folders = [(word(f[2]), {word(x).lower() for x in f[0] or []}) for f in parsed(m.do("list", '""', "*")) if len(f) > 2 and isinstance(f[0], list)]
        for place, names in PLACES.items():
            fits = [f for f, flags in folders if names[0] in flags] or [f for f, flags in folders if r"\noselect" not in flags and re.split(r"[/.]", f)[-1].lower() in names[1:]]
            if fits:
                self.places[place] = min(fits, key=lambda f: len(re.split(r"[/.]", re.sub(r"(?i)^inbox[/.]", "", f))))   # "Archive", and not "Clients/Archive"
        if self.gmail and "all" in self.places:
            self.places["archive"] = self.places["all"]
        self.done = True

    # ---- Taking in new mail, on a connection of its own that never changes anything

    def keep_up(self):
        fails = 0
        while not self.gone.is_set():
            m, began = None, time.monotonic()
            try:
                m = self.taking = self.connect()
                self.error, self.hold = None, 0
                while not self.gone.is_set():
                    self.round(m)
                    self.ready, self.error = True, None
                    self.rest(m)
            except Trouble as e:
                why, slow = e.args
            except (OSError, imaplib.IMAP4.error, Refused):
                why, slow = AWAY, False
            except Exception as e:   # never what it says, which could be from a message
                print("failed:", type(e).__name__, e.__traceback__.tb_lineno, flush=True)
                why, slow = "Something went wrong with taking in mail. It keeps trying.", True
            else:
                return
            finally:
                self.taking = None
                if m:
                    m.shutdown()
            if self.gone.is_set():
                return
            fails = 1 if time.monotonic() - began > 120 * PACE else fails + 1
            if fails > 1 or slow:   # one short break is nobody's business
                self.error = why
            wait = min((300 if slow else 5) * 2 ** (fails - 1), 3600 if slow else 900) * random.uniform(.8, 1.2) * PACE
            self.hold = time.time() + wait if slow else 0
            self.gone.wait(wait)

    def round(self, m):
        self.sync(m, "inbox")
        if "sent" in self.places and time.monotonic() > self.sent_due:
            self.sent_due = time.monotonic() + 540
            self.sync(m, "sent")
            self.sync(m, "inbox")
        now = time.time()
        old = [r["id"] for r in db("SELECT id FROM mail WHERE account = ? AND place NOT IN ('inbox', 'sent') ORDER BY kept DESC", self.user)][300:]
        with together():
            forget(old + [r["id"] for r in db("SELECT id FROM mail WHERE place NOT IN ('inbox', 'sent') AND kept < ?", now - 7 * DAY)])
            db("DELETE FROM links WHERE account = ? AND thread NOT IN (SELECT thread FROM mail)", self.user)
            db("DELETE FROM sends WHERE at < ?", now - 30 * DAY)
            db("DELETE FROM tries WHERE at < ?", now - 7 * DAY)
        with self.lock:
            if self.m and time.monotonic() - self.used > 300:
                self.close()

    def rest(self, m):
        began = time.monotonic()
        if self.idles and "IDLE" in m.caps:
            self.idles = m.idle_for(540 * PACE, self.ear)
        else:
            select.select([self.ear], [], [], 120 * PACE)
        if select.select([self.ear], [], [], 0)[0]:
            os.read(self.ear, 4096)
        elif time.monotonic() - began < 2:   # a server with news all the time isn't asked all the time
            time.sleep(2 * PACE)

    def sync(self, m, place):
        folder = self.places[place]
        since = (datetime.now(timezone.utc) - timedelta(DAYS)).date()
        window = ("SINCE", f"{since.day}-{MONTHS[since.month - 1]}-{since.year}", "UNDELETED")
        before = None
        while True:
            while self.moving:
                time.sleep(.05)
            version = self.version
            validity = m.look(folder)
            there = set(sorted(m.numbers(*window))[-MOST:])
            unread = m.numbers("UNSEEN", *window)
            with together():
                if version != self.version or self.moving:   # he changed something in between, so this may be out of date
                    continue
                have = {r["uid"]: r for r in db("SELECT id, uid, seen FROM mail WHERE account = ? AND place = ? AND folder = ? AND validity = ?", self.user, place, folder, validity)}
                forget({r["id"] for r in db("SELECT id FROM mail WHERE account = ? AND place = ?", self.user, place)} - {have[u]["id"] for u in have.keys() & there})
                for u in have.keys() & there:
                    if have[u]["seen"] != (u not in unread):
                        db("UPDATE mail SET seen = ? WHERE id = ?", u not in unread, have[u]["id"])
            new = sorted(there - have.keys(), reverse=True)
            if not new or new == before:   # the second: it lists some that it then doesn't give
                return
            before = new
            for i in range(0, len(new), 20):
                self.take(m, folder, validity, place, new[i:i + 20])

    def take(self, m, folder, validity, place, uids):
        """Fetches messages without marking them read, and keeps them. Returns their IDs here. One that keeps failing, or even
        breaks the connection each time, is tried alone, and in the end kept as unreadable, so that it can't hold up the others.
        The tries are counted on disk before each one, in case it even brings this server down."""
        here = self.user, folder, validity
        tries, out = {r["uid"]: r["n"] for r in db("SELECT uid, n FROM tries WHERE account = ? AND folder = ? AND validity = ?", *here)}, []
        alone = [u for u in uids if tries.get(u, 0) > 1]
        for some in [[u for u in uids if u not in alone], *([u] for u in alone)]:
            if not some:
                continue
            with together():
                for u in some:
                    tries[u] = tries.get(u, 0) + 1
                    db("INSERT OR REPLACE INTO tries VALUES (?, ?, ?, ?, ?, ?)", *here, u, tries[u], time.time())
            try:
                found = self.fetch(m, some) if tries[some[0]] < 5 else {some[0]: None}
            except (imaplib.IMAP4.abort, OSError):
                raise
            except (imaplib.IMAP4.error, Refused):
                if len(some) > 1:   # one of them can't be fetched: find out which
                    out += [i for u in some for i in self.take(m, folder, validity, place, [u])]
                    continue
                found = {some[0]: None}
            for u, row in found.items():
                out.append(self.keep(folder, validity, place, u, row or {"at": time.time(), "subject": "(This message couldn't be read)", "seen": 1, "name": "", "addr": "", "people": {}, "msgid": f"<{secrets.token_hex(8)}@unreadable>",
                                                                         "refs": [], "gm": None, "parts": [], "size": 0, "cut": 1, "text": ""}))
            with together():
                for u in some:
                    db("DELETE FROM tries WHERE account = ? AND folder = ? AND validity = ? AND uid = ?", *here, u)
        return out

    def fetch(self, m, uids):
        list_ = ",".join(map(str, uids))
        gm = " X-GM-THRID" if self.gmail else ""
        got = fetched(m.do("UID FETCH", list_, f"(UID FLAGS INTERNALDATE RFC822.SIZE BODYSTRUCTURE{gm} BODY.PEEK[HEADER.FIELDS ({HEADS})]<0.{32 * KB}>)", room=8 * MB))
        rows, wanted, said = {}, {}, {}
        for u in uids:
            if u not in got:   # gone meanwhile
                continue
            try:
                rows[u] = row = self.read(got[u])
            except Exception:   # whatever a stranger thought of
                rows[u] = None
                continue
            words = shown(row["parts"], "text")
            row["cut"] = len(words) > 8
            for part in words[:8]:
                wanted.setdefault(part["at"], {})[u] = part
        for at, parts in wanted.items():
            limit = 96 * KB if any(p["type"] == "text/html" for p in parts.values()) else 48 * KB
            texts = fetched(m.do("UID FETCH", ",".join(map(str, parts)), f"(UID BODY.PEEK[{at}]<0.{limit}>)"))
            for u, part in parts.items():
                raw = texts.get(u, {}).get("BODY[") or b""
                text, cut = self.text(raw, part)
                said.setdefault(u, {})[at] = text
                rows[u]["cut"] |= cut or len(raw) >= limit
        for u, texts in said.items():   # in the order of the message
            text = "\n\n".join(t for p in shown(rows[u]["parts"], "text") if (t := texts.get(p["at"])))
            rows[u]["text"] = text[:20000]
            rows[u]["cut"] |= len(text) > 20000
        return rows

    @staticmethod
    def text(raw, part, most=20000):
        try:
            text = lettered(unpacked(raw, part["way"]), part.get("charset"))
            text = tidy(text_of(text) if part["type"] == "text/html" else text)
        except Exception:
            text = tidy(lettered(raw))
        return text[:most], len(text) > most

    @staticmethod
    def read(got):
        head = headers(got.get("BODY[") or b"")
        sender = people(head.get("from", "")) or [["", ""]]
        try:
            at = datetime.strptime(word(got.get("INTERNALDATE")).strip(), "%d-%b-%Y %H:%M:%S %z").timestamp()   # when it arrived. What the message itself says may be anything
        except (ValueError, OverflowError):
            at = time.time()
        parts = structure(got.get("BODYSTRUCTURE")) or [{"at": "TEXT", "type": "text/plain", "way": "", "size": 0, "charset": "", "in": ["text"]}]
        return {"at": max(0, min(at, time.time())), "subject": worded(head.get("subject", ""))[:500], "seen": any(word(f).lower() == r"\seen" for f in got.get("FLAGS") or []),
                "name": sender[0][0], "addr": sender[0][1], "people": {k: people(head.get(k, "")) for k in ("to", "cc", "reply-to")},
                "msgid": (ids_in(head.get("message-id", "")) or [f"<{secrets.token_hex(8)}@none>"])[0], "refs": (ids_in(head.get("references", ""))[-50:] + ids_in(head.get("in-reply-to", ""))[:5]),
                "gm": word(got.get("X-GM-THRID")) or None, "parts": parts, "size": int(got.get("RFC822.SIZE") or 0), "text": "", "cut": False}

    def keep(self, folder, validity, place, uid, r):
        with together():
            if had := db("SELECT id, place FROM mail WHERE account = ? AND folder = ? AND validity = ? AND uid = ?", self.user, folder, validity, uid):
                if place != "old" and had[0]["place"] != place:   # a search on the server found it first
                    db("UPDATE mail SET place = ?, seen = ? WHERE id = ?", place, int(r["seen"]), had[0]["id"])
                return had[0]["id"]
            if place == "old" and (had := db("SELECT id FROM mail WHERE account = ? AND msgid = ? AND addr = ? AND subject = ? AND snip = ? AND folder != ? AND place != 'bin'", self.user, r["msgid"], r["addr"], r["subject"], snippet(r["text"]), folder)):
                return had[0]["id"]
            known = [r["msgid"], *r["refs"]]
            if r["gm"]:
                thread = f"{self.user} {r['gm']}"
            else:   # everything that names one of these messages belongs together, so this may join two conversations
                same = [x["thread"] for x in db(f"SELECT DISTINCT thread FROM links WHERE account = ? AND msgid IN ({marks(known)})", self.user, *known)]
                thread = same[0] if same else f"{self.user} <{secrets.token_hex(8)}>"
                for other in same[1:]:
                    db("UPDATE mail SET thread = ? WHERE thread = ?", thread, other)
                    db("UPDATE links SET thread = ? WHERE thread = ?", thread, other)
                for k in known:
                    db("INSERT OR IGNORE INTO links VALUES (?, ?, ?)", self.user, k, thread)
            id_ = db("""INSERT INTO mail (account, folder, validity, uid, place, msgid, refs, thread, at, name, addr, people, subject, seen, snip, parts, size, cut, kept)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""", self.user, folder, validity, uid, place, r["msgid"], " ".join(r["refs"]), thread, r["at"], r["name"], r["addr"],
                json.dumps(r["people"], ensure_ascii=False), r["subject"], int(r["seen"]), snippet(r["text"]), json.dumps(r["parts"], ensure_ascii=False), r["size"], int(r["cut"]), time.time())[0]["id"]
            everyone = " ".join(f"{n} {a}" for n, a in [(r["name"], r["addr"]), *r["people"].get("to", []), *r["people"].get("cc", [])])
            db("INSERT INTO words (rowid, subject, people, text) VALUES (?, ?, ?, ?)", id_, r["subject"], everyone, r["text"])
            return id_

    def know(self):
        """Makes sure the names of the folders are known."""
        if not self.done:
            with self.work("INBOX"):
                pass

    # ---- What he asks for, on a second connection that is there while it is needed

    def close(self):
        if self.m:
            self.m.shutdown()
        self.m = self.at = None

    @contextmanager
    def work(self, folder, validity=None, change=False):
        with self.lock:
            if self.hold > time.time():   # after a refused password, don't knock again with every click
                raise Refused(503, self.error or AWAY)
            try:
                if self.m and (time.monotonic() - self.used > 1 or select.select([self.m.sock], [], [], 0)[0]):
                    try:
                        self.m.do("noop", seconds=15)   # is it still there? This also tells it about new mail
                    except (imaplib.IMAP4.error, OSError):
                        self.close()
                self.m = self.m or self.connect()
                if self.at != (folder, change):
                    self.at = None
                    self.now = self.m.look(folder, change)
                    self.at = folder, change
                if validity is not None and validity != self.now:   # the numbers now mean other messages
                    self.at = None
                    self.ring(True)
                    raise Refused(409, "The mailbox was rebuilt by its server. Wait a moment, then try again.")
                yield self.m
            except Trouble as e:
                if e.args[1]:
                    self.error, self.hold = e.args[0], time.time() + 60 * PACE
                raise Refused(503, e.args[0]) from None
            except (imaplib.IMAP4.abort, OSError):
                self.close()
                raise Refused(503, "The mail server can't be reached right now. Try again in a moment.") from None
            except imaplib.IMAP4.error:
                self.at = None
                raise Refused(502, "The mail server refused that.") from None
            finally:
                self.used = time.monotonic()


def settings():
    """The accounts, and what is missing."""
    accounts, missing = [], []
    for end in ("", *(f"_{n}" for n in range(2, 10))):
        get = lambda name, other="": os.environ.get(f"MAIL_{name}{end}", "").strip() or other
        user, password = get("USER"), get("PASSWORD")
        if not user and not password:
            continue
        at = {}
        for name, other in (("IMAP", "imap.gmail.com:993"), ("SMTP", "smtp.gmail.com:465")):
            host, colon, port = get(name, other).rpartition(":")
            if not colon or not port.isdigit() or not re.fullmatch(r"[\w.-]+", host):
                missing.append(f"MAIL_{name}{end} must look like {other}")
            at[name] = host, int(port) if port.isdigit() else 0
        missing += [f"MAIL_{name}{end} is missing" for name, value in (("USER", user), ("PASSWORD", password)) if not value]
        if user and not re.fullmatch(r"[^\s@<>\"(),:;\\]+@[\w.-]+", user):
            missing.append(f"MAIL_USER{end} must be an email address")
        if not any(m.split(" ")[0].endswith(end) if end else not re.search(r"_\d ", m) for m in missing):
            accounts.append(Account(user, password, at["IMAP"], at["SMTP"]))
    return accounts, missing


GIVEN, MISSING = settings()   # the accounts this was started with
os.environ.update({k: "" for k in os.environ if k.startswith("MAIL_PASSWORD")})
FILE, CHANGING = DATA + "/account.json", threading.Lock()   # the account he saved in Settings, with its password


def saved():
    try:
        with open(FILE) as f:
            a = json.load(f)
        return Account(a["user"], a["password"], tuple(a["imap"]), tuple(a["smtp"]))
    except FileNotFoundError:
        return None


def with_given(own):
    """The one he saved comes first, and instead of a given one with the same address."""
    return [*([own] if own else []), *(a for a in GIVEN if not own or a.user != own.user)]


SAVED = saved()
ACCOUNTS = with_given(SAVED)
OWNERS = {a.user: a for a in ACCOUNTS}


def tidy_owners():
    """What belongs to an account that was taken out goes too."""
    with together():
        forget(r["id"] for r in db(f"SELECT id FROM mail WHERE account NOT IN ({marks(OWNERS)})", *OWNERS))
        for table in ("links", "tries"):
            db(f"DELETE FROM {table} WHERE account NOT IN ({marks(OWNERS)})", *OWNERS)


def account():
    """All that ever leaves here about the saved account. Never the password."""
    a = SAVED or (GIVEN[0] if GIVEN else None)
    return {"set": bool(a), "own": bool(SAVED), "user": a.user if a else "", "error": a.error if a else None, "busy": bool(a) and not a.ready and not a.error}


def server_at(text, usual, port_):
    host, colon, port = (str(text or "").strip() or usual).partition(":")
    port = port if colon else str(port_)
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,250}", host) or not port.isdigit() or not 0 < int(port) < 65536:
        raise Refused(422, f"A mail server looks like {usual}")
    return host, int(port)


def set_account(q):
    """Keeps an account once its server has let us in, for reading and for sending. Without an address the saved one is taken away."""
    global SAVED, ACCOUNTS, OWNERS
    user, password, new = str(q.get("user") or "").strip(), str(q.get("password") or "").strip(), None
    if user:
        if not re.fullmatch(r"[^\s@<>\"(),:;\\]+@[\w.-]+", user) or len(user) > 250:
            raise Refused(422, "That isn't a whole email address.")
        if not password or len(password) > 500 or re.search(r"[\x00-\x1f\x7f]", password):
            raise Refused(422, "Fill in the app password.")
        new = Account(user, password, server_at(q.get("imap"), "imap.gmail.com:993", 993), server_at(q.get("smtp"), "smtp.gmail.com:465", 465))
        try:
            new.connect().shutdown()
        except Trouble as e:
            raise Refused(422 if e.args[0] == SHUT else 503, {SHUT: "The mail server refused that address and password. For Gmail it must be an app password, not your usual one.",
                AWAY: "The mail server can't be reached, so nothing was saved. Is its name right?"}.get(e.args[0], e.args[0] + " Nothing was saved.")) from None
        except (OSError, ValueError, imaplib.IMAP4.error):
            raise Refused(503, "The mail server gave an answer that this app doesn't understand, so nothing was saved.") from None
        try:
            mailer(new, 20).close()
        except smtplib.SMTPAuthenticationError:
            raise Refused(422, "Reading works, but the server for sending refused the password. Nothing was saved.") from None
        except ssl.SSLCertVerificationError:
            raise Refused(503, FALSE + " Nothing was saved.") from None
        except Exception:
            raise Refused(503, "Reading works, but the server for sending can't be reached. Nothing was saved.") from None
    with CHANGING:
        if new:
            with open(os.open(FILE + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump({"user": new.user, "password": new.password, "imap": new.imap, "smtp": new.smtp}, f)
            os.replace(FILE + ".part", FILE)
        elif os.path.exists(FILE):
            os.remove(FILE)
        before, after = ACCOUNTS, with_given(new)
        for a in before:
            if a not in after:
                a.stop()
        SAVED, ACCOUNTS, OWNERS = new, after, {a.user: a for a in after}
        tidy_owners()
        for a in after:
            if a not in before:
                a.start()


# ---- What the page asks

def rows(where, *args):
    return db(f"SELECT * FROM mail WHERE {where}", *args)


def one(id_):
    found = rows("id = ?", id_)
    if not found or found[0]["account"] not in OWNERS:
        raise Refused(404, GONE)
    return {**found[0], "parts": json.loads(found[0]["parts"]), "people": json.loads(found[0]["people"])}


def from_me(r):
    return r["addr"].lower() == r["account"].lower()


def mine(r):
    """Whether he sent it. Anyone can write his address as the sender, so only the folder for sent mail says so."""
    return from_me(r) and (r["place"] == "sent" or json.loads(r["home"] or "[0, 0]")[1] == "sent")


def within(thread, bin_=False):
    """The messages of a conversation, oldest first. One that is in two folders comes once, but two in the same folder both, and so do two
    that differ in any way, or a stranger could hide a message behind his own. The bin counts only when it was opened there."""
    found, had = [], {}
    for r in rows("thread = ? ORDER BY CASE place WHEN 'inbox' THEN 0 WHEN 'archive' THEN 1 WHEN 'old' THEN 2 ELSE 3 END, at DESC LIMIT 200", thread):
        if ((r["place"] == "bin") == bin_ or bin_ and r["place"] == "sent") and had.setdefault((r["msgid"], r["addr"], r["subject"], r["snip"]), r["folder"]) == r["folder"]:
            found.append(r)
    return sorted(found, key=lambda r: (r["at"], r["uid"]))


def conversation(thread, bin_=False):
    """One line of the list."""
    all_ = within(thread, bin_)
    if not all_:
        return None
    here = [r for r in all_ if r["place"] == "inbox"]
    last, names = (here or all_)[-1], []
    for r in reversed(all_):
        who = "Me" if mine(r) else r["name"] or r["addr"] or "Unknown sender"
        names += [who] if who not in names else []
    if names == ["Me"]:
        names = ["To " + ", ".join(n or a for n, a in json.loads(last["people"]).get("to", [])[:3])]
    elif len(names) > 1:   # first names are enough when there are several
        names = [n.split(" ")[0] if re.match(r"(?!The |Dr |Mr |Ms |Mrs )[^\s@.]{2,} [^@]*$", n) else n for n in names]
    return {"id": last["id"], "ids": [r["id"] for r in here], "subject": last["subject"], "who": ", ".join(reversed(names[:3])), "snip": last["snip"], "at": last["at"],
            "unread": any(not r["seen"] for r in here), "count": len(all_), "account": last["account"], "place": last["place"], "files": any(p.get("file") and not p.get("cid") for r in all_ for p in json.loads(r["parts"]))}


def inbox(count, more="", *args):
    found = db(f"SELECT thread FROM mail WHERE place = 'inbox' AND account IN ({marks(OWNERS)}) GROUP BY thread {more} ORDER BY max(at) DESC LIMIT ?", *OWNERS, *args, count)
    return [c for r in found if (c := conversation(r["thread"]))]


def state(count):
    with LOCK:
        found = inbox(count + 1)
        unread = db(f"SELECT count(DISTINCT thread) AS n FROM mail WHERE place = 'inbox' AND NOT seen AND account IN ({marks(OWNERS)})", *OWNERS)[0]["n"]
    return {"accounts": [{"name": a.user, "error": a.error, "busy": not a.ready and not a.error} for a in ACCOUNTS], "missing": MISSING, "days": DAYS, "unread": unread, "list": found[:count], "more": len(found) > count}


def new():
    """What the front page shows: unread conversations of the last week."""
    found = inbox(40, "HAVING min(seen) = 0 AND max(CASE WHEN seen THEN 0 ELSE at END) > ?", time.time() - 7 * DAY)
    out = []
    for c in found:
        last = rows(f"id IN ({marks(c['ids'])}) AND NOT seen ORDER BY at DESC LIMIT 1", *c["ids"])
        if last:
            out.append({"title": c["subject"] or "(No subject)", "from": last[0]["name"] or last[0]["addr"] or "Unknown sender", "at": last[0]["at"], "picture": None, "open": f"#open/{last[0]['id']}"})
    return sorted(out, key=lambda c: -c["at"])


def reply_to(r):
    """Who gets an answer, and who else would with "reply to all"."""
    p, me = r["people"], r["account"].lower()
    first = p.get("to", []) if from_me(r) else p.get("reply-to") or [[r["name"], r["addr"]]]
    seen, to, cc = {me}, [], []
    for list_, more in ((to, first), (cc, p.get("cc", []) if from_me(r) else p.get("to", []) + p.get("cc", []))):
        for name, addr in more:
            if addr.lower() not in seen:
                seen.add(addr.lower())
                list_.append([name, addr])
    return {"to": to or [x for x in first if x[1]][:1], "cc": cc}


def ids_for(r):
    """What an answer names, so that it lands in the same conversation. It is kept in the draft, as the message may be gone by then."""
    if r["msgid"].endswith(("@none>", "@unreadable>")):
        return []
    return [x for x in dict.fromkeys(r["refs"].split()) if x != r["msgid"]][-20:] + [r["msgid"]]


def opened(id_):
    r = one(id_)
    found = []
    for x in within(r["thread"], r["place"] == "bin")[-100:]:
        x = one(x["id"])
        files = [{"n": n, "name": p["file"], "size": p["size"] * 3 // 4 if p["way"] == "base64" else p["size"]} for n, p in enumerate(x["parts"]) if p.get("file") and not (p.get("cid") and html_in(shown(x["parts"], "html")))]
        text = db("SELECT text FROM words WHERE rowid = ?", x["id"])
        found.append({**{k: x[k] for k in ("id", "at", "name", "addr", "subject", "place", "seen", "size")}, "mine": mine(x), "cut": bool(x["cut"]), "text": text[0]["text"] if text else "", "snip": x["snip"], "to": x["people"].get("to", []), "cc": x["people"].get("cc", []),
                      "html": html_in(shown(x["parts"], "html")), "files": files[:100], "more": max(0, len(files) - 100), "reply": {**reply_to(x), "ids": ids_for(x)}})
    return {"id": id_, "account": r["account"], "subject": r["subject"], "messages": found}


BODIES, MAKING = OrderedDict(), threading.Lock()   # the last few HTML messages, cleaned


def piece(r, at, start, count):
    with OWNERS[r["account"]].work(r["folder"], r["validity"]) as m:
        got = fetched(m.do("UID FETCH", str(r["uid"]), f"(UID BODY.PEEK[{at}]<{start}.{count}>)", seconds=90))
    if r["uid"] not in got:
        OWNERS[r["account"]].ring(True)
        raise Refused(404, GONE)
    return got[r["uid"]].get("BODY[") or b""


def fetch_words(r, view):
    """The parts of a message that are its words, up to 1 MB, and whether something was left out."""
    out, room, parts = [], MB, shown(r["parts"], view)
    for p in parts[:30]:
        if room > 0:
            out.append((p, piece(r, p["at"], 0, room)))
            room -= len(out[-1][1])
    return out, room <= 0 or len(parts) > 30


def body(r):
    """The cleaned HTML of a message, or None if it has none."""
    if not html_in(shown(r["parts"], "html")):
        return None
    with MAKING:
        if r["id"] not in BODIES:
            found, cut = fetch_words(r, "html")
            texts = [(p["type"], lettered(unpacked(raw, p["way"]), p.get("charset"))) for p, raw in found]
            html = [t if kind == "text/html" else f'<div style="white-space:pre-wrap">{escape(t)}</div>' for kind, t in texts]
            made = Clean(html, {p["cid"]: f"{r['id']}/{n}" for n, p in enumerate(r["parts"]) if p.get("cid")})
            text = db("SELECT text FROM words WHERE rowid = ?", r["id"])[0]["text"]
            made.cut |= cut
            made.rich = html_in(shown(r["parts"], "text")) or any(re.search(r"(?i)<(img|table)\b", h) for h in html) or len(text) < 20000 and len(text) * 2 < sum(len(text_of(h)) for h in html)   # or its text is only an excuse for one
            BODIES[r["id"]] = made
            while len(BODIES) > 3:
                BODIES.popitem(last=False)
        BODIES.move_to_end(r["id"])
        return BODIES[r["id"]]


def about_body(r):
    """How a message is best shown: as text if that says the same, or else as HTML. A long text is fetched whole."""
    made = body(r)
    said = {"rich": bool(made and made.rich), "html": bool(made), "remote": len(made.remote) if made else 0, "warnings": made.warnings if made else [], "cut": bool(made and made.cut)}
    if r["cut"] and not said["rich"]:
        found, cut = fetch_words(r, "text")
        texts = [Account.text(raw, p, 500000) for p, raw in found]
        said["text"], said["cut"] = "\n\n".join(t for t, _ in texts if t)[:500000], cut or any(c for _, c in texts)
    return said


def picture_kind(data):
    for start, kind in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif")):
        if data.startswith(start):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise Refused(415, "That isn't a picture")


def outside(ip):
    """Whether an address is really out on the internet, and not this server, its neighbours or a way round to them."""
    ip = ipaddress.ip_address(ip)
    if ip.version == 6:
        ip = ip.ipv4_mapped or ip
    if ip.version == 6:
        return ip in ipaddress.ip_network("2000::/3") and ip.is_global and not ip.sixtofour and not ip.teredo
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


PICTURES = threading.Semaphore(3)


@contextmanager
def turn():
    """Only three pictures at once are fetched and handed over, as each is whole in the memory until it is with him."""
    if not PICTURES.acquire(timeout=60):
        raise Refused(503, "Too many pictures at once. Try again in a moment.")
    try:
        yield
    finally:
        PICTURES.release()


def remote(url):
    """A picture from the web, fetched by this server so that the sender doesn't learn where he is. It connects to the very address that was checked."""
    end = time.monotonic() + 20 * max(PACE, .1)
    for _ in range(4):
        to = web_address(url)
        u = urlsplit(to[0]) if to else None
        port = u and (u.port or (443 if u.scheme == "https" else 80))
        if not to or port not in (80, 443):
            raise Refused(403, "Not a picture's address")
        line = late = None
        try:
            stand_in = TEST_PICTURES and not re.fullmatch(r"[\d.]+", to[1])
            if not stand_in:
                ips = {i[4][0] for i in socket.getaddrinfo(to[1], port, type=socket.SOCK_STREAM)}
                if not ips or not all(outside(ip) for ip in ips):
                    raise Refused(403, "Not a picture's address")
            line = socket.create_connection(TEST_PICTURES.split(":") if stand_in else (sorted(ips, key=lambda ip: ":" in ip)[0], port), 6)
            if u.scheme == "https" and not stand_in:
                line = WEB.wrap_socket(line, server_hostname=to[1], do_handshake_on_connect=False)
            late = threading.Timer(max(0, end - time.monotonic()), hang_up, (line,))   # whatever it is waiting for then, as one byte now and then would keep it waiting for ever
            late.daemon = True
            late.start()
            if u.scheme == "https" and not stand_in:
                line.do_handshake()
            web = http.client.HTTPConnection(to[1], port, timeout=6)
            web.sock = line
            web.request("GET", ("/" + u.netloc if stand_in else "") + (u.path or "/") + ("?" + u.query if u.query else ""), headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*"})
            r = web.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urljoin(to[0], r.headers.get("Location", ""))
                continue
            data = bytearray()
            while r.status == 200 and (block := r.read1(64 * KB)):
                data += block
                if len(data) > 5 * MB:
                    raise Refused(413, "That picture is too big")
            if time.monotonic() >= end:
                break
            return bytes(data), picture_kind(data)
        except (OSError, http.client.HTTPException, ValueError):
            raise Refused(502, "That picture can't be reached") from None
        finally:
            if late:
                late.cancel()
            if line:
                hang_up(line)
                line.close()
    raise Refused(502, "That picture can't be reached")


def hang_up(line):
    try:
        socket.socket.shutdown(line, socket.SHUT_RDWR)   # not the one of an encrypted line, which first changes what the other thread is using
    except OSError:
        pass


# ---- Changing things

def together_in(ids):
    """The messages with these IDs. Only of one conversation: this page never changes many at once."""
    found = [one(int(i)) for i in ids[:200]]
    if not found or len({r["thread"] for r in found}) != 1:
        raise ValueError("not one conversation")
    return found


def by_folder(found):
    groups = {}
    for r in found:
        groups.setdefault((r["folder"], r["validity"]), []).append(r)
    return groups.items()


def mark(ids, seen):
    found = together_in(ids)
    a = OWNERS[found[0]["account"]]
    for (folder, validity), some in by_folder(found):
        with a.work(folder, validity, True) as m:
            a.version += 1
            m.do("UID STORE", ",".join(str(r["uid"]) for r in some), "+FLAGS.SILENT" if seen else "-FLAGS.SILENT", r"(\Seen)")
            with together():
                a.version += 1
                for r in some:
                    db("UPDATE mail SET seen = ? WHERE id = ?", int(seen), r["id"])


def spread(numbers):
    """"3:5,9" as [3, 4, 5, 9]."""
    out = []
    for part in numbers.split(","):
        a, _, b = part.partition(":")
        low, high = sorted((int(a), int(b or a)))
        out += range(low, min(high, low + 1000) + 1)
    return out


def move(ids, to):
    """To the archive, the bin, or "back" to where it was. Returns the IDs that can go back, and how many were already gone."""
    found, can, gone = together_in(ids), [], 0
    a = OWNERS[found[0]["account"]]
    if to == "back":
        homes = list(dict.fromkeys(r["home"] for r in found))
        if None in homes:
            raise Refused(409, "That can't be undone any more.")
        if len(homes) > 1:   # they came from several folders
            done = [move([r["id"] for r in found if r["home"] == h], to) for h in homes]
            return [i for some, _ in done for i in some], sum(n for _, n in done)
        dest, place = json.loads(homes[0])
    else:
        place = to
        a.know()
        if to == "archive" and to not in a.places and "all" not in a.places:
            with a.work("INBOX") as m:   # as other mail apps do
                m.do("create", quoted("Archive"))
            a.places["archive"] = "Archive"
        if to not in a.places:
            raise Refused(409, f"This mail server has no {'bin' if to == 'bin' else 'archive'}, so nothing was moved.")
        dest = a.places[to]
    a.moving += 1   # until it is done, what the server says isn't taken in
    try:
        for (folder, validity), some in by_folder(found):
            if folder == dest:
                continue
            where, now = {}, 0
            with a.work(folder, validity, True) as m:
                a.version += 1
                there = m.numbers("UID", ",".join(str(r["uid"]) for r in some))   # moving what isn't there is no error
                lost, some = [r["id"] for r in some if r["uid"] not in there], [r for r in some if r["uid"] in there]
                gone += len(lost)
                forget(lost)
                if not some:
                    continue
                uids = ",".join(str(r["uid"]) for r in some)
                m.untagged_responses.pop("COPYUID", None)
                if "MOVE" in m.caps:
                    m.do("UID MOVE", uids, quoted(dest))
                else:   # copied first, and only then taken away. Without UIDPLUS it stays marked as deleted, as clearing up would also clear what others marked
                    m.do("UID COPY", uids, quoted(dest))
                    m.do("UID STORE", uids, "+FLAGS.SILENT", r"(\Deleted)")
                    if "UIDPLUS" in m.caps:
                        m.do("UID EXPUNGE", uids)
                told = [t for t in m.untagged_responses.pop("COPYUID", []) if t]
                m.untagged_responses.pop("EXPUNGE", None)
            try:
                for t in told:
                    now, old, new_ = word(t).split()
                    now = int(now)
                    where.update(zip(spread(old), spread(new_)))
            except ValueError:
                where = {}
            if len(where) < len(some):   # a server that doesn't say where they went is asked
                try:
                    with a.work(dest) as m:
                        now = a.now
                        for r in some:
                            if r["uid"] not in where and (hits := m.numbers("HEADER", "Message-ID", quoted(r["msgid"])) - set(where.values())):
                                where[r["uid"]] = max(hits)
                except Refused:
                    pass   # it was moved all the same. It only can't be undone from here
            with together():
                a.version += 1
                for r in some:
                    if uid := where.get(r["uid"]):
                        forget(x["id"] for x in db("SELECT id FROM mail WHERE account = ? AND folder = ? AND validity = ? AND uid = ? AND id != ?", a.user, dest, now, uid, r["id"]))
                        db("UPDATE mail SET folder = ?, validity = ?, uid = ?, place = ?, home = ?, kept = ? WHERE id = ?", dest, now, uid, place, json.dumps([folder, r["place"]]), time.time(), r["id"])
                        can.append(r["id"])
                    else:
                        forget([r["id"]])
    finally:
        a.moving -= 1
    a.ring()
    return can, gone


# ---- Finding

def terms(words):
    return re.findall(r"\w+", plain(words)[:200])[:10]


def find(words):
    if not terms(words):
        return []
    hits = db(f"SELECT mail.thread, mail.place FROM words JOIN mail ON mail.id = words.rowid WHERE words MATCH ? AND mail.place != 'bin' AND mail.account IN ({marks(OWNERS)}) ORDER BY mail.at DESC LIMIT 400", " ".join(f'"{t}"*' for t in terms(words)), *OWNERS)
    return [c for t in list(dict.fromkeys(h["thread"] for h in hits))[:100] if (c := conversation(t))]


def find_there(words):
    """Asks the mail servers themselves, for older mail. What they find is kept here for a week, so that it can be opened."""
    words, ids, sorry = plain(words)[:200], [], []
    for a in ACCOUNTS if terms(words) else []:
        try:
            a.know()
            folders = [a.places["all"]] if "all" in a.places else list(dict.fromkeys(a.places[p] for p in ("inbox", "archive", "sent") if p in a.places))
            for folder in folders:
                with a.work(folder) as m:
                    if a.gmail:
                        m.literal = words.encode()
                        hits = m.numbers("CHARSET", "UTF-8", "X-GM-RAW")
                    else:
                        parts = words.split()[:10]
                        ask, other = [x for w in parts if w.isascii() for x in ("TEXT", quoted(w))], " ".join(w for w in parts if not w.isascii())
                        if other:
                            m.literal = other.encode()
                        hits = m.numbers(*(["CHARSET", "UTF-8"] if other else []), "UNDELETED", *ask, *(["TEXT"] if other else []))
                    some = sorted(hits, reverse=True)[:50]
                    for i in range(0, len(some), 20):
                        ids += a.take(m, folder, a.now, "old", some[i:i + 20])
        except Refused as e:
            sorry.append(f"{a.user}: {e.args[1]}")
    threads = {r["thread"]: 0 for i in range(0, len(ids), 500) for r in db(f"SELECT thread FROM mail WHERE id IN ({marks(ids[i:i + 500])}) ORDER BY at DESC", *ids[i:i + 500])}
    return {"list": sorted((c for t in threads if (c := conversation(t))), key=lambda c: -c["at"])[:50], "sorry": sorry}


# ---- Sending

def recipients(text):
    """What he typed into To or Cc, as addresses that can't be anything else."""
    out = []
    text = plain(text).replace(";", ",").strip(" ,")
    for name, addr in getaddresses([text], strict=True) if text else []:
        user, _, host = addr.rpartition("@")
        try:
            host = host.encode("idna").decode()
        except UnicodeError:
            host = ""
        if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}", user) or not re.fullmatch(r"([A-Za-z0-9-]{1,63}\.)+[A-Za-z0-9-]{2,63}", host):
            raise Refused(422, f"“{(addr or text)[:80]}” isn't an email address.")
        out.append(Address(plain(name)[:100], addr_spec=f"{user}@{host}"))
    if len(out) > 100:
        raise Refused(422, "That is more than 100 people.")
    return out


def sent_already(q):
    """How a message that he sent is doing. When that wasn't known, it is once the message turns up in Sent. "other": this number was used for
    a message with other words, from a second window with the same draft."""
    request = q["request"]
    if not isinstance(request, str) or not re.fullmatch(r"[\w-]{16,64}", request):
        raise ValueError("bad request id")
    found = db("SELECT * FROM sends WHERE request = ?", request)
    if not found:
        return {"state": "none"}
    if found[0]["state"] != "failed" and "text" in q and found[0]["what"] != content(q):
        return {"state": "other"}
    if found[0]["state"] == "unknown" and db("SELECT 1 FROM mail WHERE msgid = ? AND place = 'sent'", found[0]["msgid"]):
        db("UPDATE sends SET state = 'sent' WHERE request = ?", request)
        return {"state": "sent"}
    return {"state": found[0]["state"], "why": found[0]["why"]}


def content(q):
    return hashlib.sha256(json.dumps([str(q.get(k, "")) for k in ("account", "to", "cc", "subject", "text")]).encode()).hexdigest()


def send(q):
    request, _ = q["request"], q["text"]
    had = sent_already(q)
    if had["state"] not in ("none", "failed"):
        return had
    a = OWNERS.get(q["account"])
    if not a:
        raise Refused(409, "That account isn't set up here any more.")
    to, cc = recipients(str(q["to"])), recipients(str(q.get("cc", "")))
    if not to:
        raise Refused(422, "Who is it for? Fill in To.")
    msg, thread = EmailMessage(policy=SMTP.clone(cte_type="7bit")), b""
    known = db("SELECT name FROM mail WHERE account = ? AND place = 'sent' AND name != '' AND lower(addr) = ? ORDER BY at DESC LIMIT 1", a.user, a.user.lower())   # his own name, as he signs elsewhere
    msg["From"] = Address(known[0]["name"] if known else "", addr_spec=a.user)
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = plain(str(q["subject"]))[:500]
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    msg["Message-ID"] = make_msgid(domain=a.user.rpartition("@")[2])
    if ids := [x for x in (q.get("ids") or [])[-21:] if re.fullmatch(r"<[!-;=?-~]{1,300}>", x)]:   # what it answers. Written out here, as Python would code long ones, and nobody could read them
        thread = "".join((f"In-Reply-To: {ids[-1]}\r\n", "References: ", "\r\n ".join(ids), "\r\n")).encode()
    msg.set_content("".join(c for c in str(q["text"]).replace("\r\n", "\n") if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs")))
    data = thread + msg.as_bytes()
    with together():   # from here on, a second request with this ID only hears how the first is doing
        had = sent_already(q)
        if had["state"] not in ("none", "failed"):
            return had
        db("INSERT OR REPLACE INTO sends VALUES (?, 'sending', NULL, ?, ?, ?)", request, str(msg["Message-ID"]), time.time(), content(q))
    try:
        how, why = post(a, [x.addr_spec for x in to + cc], data)
    except BaseException:
        db("UPDATE sends SET state = 'unknown' WHERE request = ?", request)
        raise
    db("UPDATE sends SET state = ?, why = ? WHERE request = ?", how, why, request)
    if how == "sent" and not a.gmail:   # Gmail does this by itself
        why = keep_copy(a, str(msg["Message-ID"]), data)
    a.ring(True)
    return {"state": how, "why": why}


def mailer(a, seconds=60):
    """A connection for sending, logged in."""
    if a.smtp[1] == 587:   # starts open and must then change over, or else this fails
        s = smtplib.SMTP(*a.smtp, local_hostname="localhost", timeout=seconds)
    else:
        s = smtplib.SMTP_SSL(*a.smtp, local_hostname="localhost", timeout=seconds, context=TLS)
    try:
        if a.smtp[1] == 587:
            s.starttls(context=TLS)
        s.ehlo()
        s.login(a.user, a.password)
        return s
    except BaseException:
        s.close()
        raise


def post(a, to, data):
    """Hands a message to the mail server: "sent", "failed" when it surely wasn't, or "unknown" when the line broke while it was going."""
    s, going = None, False
    try:
        s = mailer(a)
        if s.mail(a.user)[0] != 250:
            return "failed", "Not sent: the mail server refused it."
        bad = [x for x in dict.fromkeys(to) if s.rcpt(x)[0] not in (250, 251)]
        if bad:
            return "failed", "Not sent to anyone, because the mail server refused " + ", ".join(bad[:5]) + "."
        if s.docmd("DATA")[0] != 354:
            return "failed", "Not sent: the mail server refused it."
        going = True
        s.send(re.sub(rb"(?m)^\.", b"..", data) + (b"" if data.endswith(b"\r\n") else b"\r\n") + b".\r\n")
        code = s.getreply()[0]
        return ("sent", None) if code == 250 else ("failed", "Not sent: the mail server refused it.")
    except smtplib.SMTPAuthenticationError:
        return "failed", "Not sent. " + SHUT
    except ssl.SSLCertVerificationError:
        return "failed", "Not sent. " + FALSE
    except Exception:   # not what it says, which may quote what was sent
        return ("unknown", None) if going else ("failed", "Not sent: the mail server can't be reached right now. Try again later.")
    finally:
        if s:
            s.close()


def keep_copy(a, msgid, data):
    try:
        a.know()
        if "sent" not in a.places:
            return "This mail server has no folder for sent mail, so no copy was kept."
        with a.work(a.places["sent"]) as m:
            if not a.gmail and not m.numbers("HEADER", "Message-ID", quoted(msgid)):
                m.do("append", quoted(a.places["sent"]), r"(\Seen)", imaplib.Time2Internaldate(time.time()), data)
    except Refused:
        return "It was sent, but no copy could be put with your sent mail."


# ---- The web server

CLOSED = "default-src 'none'; base-uri 'none'; form-action 'none'; "


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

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

    def head(self, code, kind, **more):
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Content-Security-Policy": CLOSED + "sandbox", **more}.items():
            self.send_header(k, str(v))
        self.end_headers()

    def reply(self, code, body, kind="application/json", **more):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.head(code, kind, **{"Content-Length": len(data), **more})
        self.wfile.write(data)

    def handled(self, work):
        self.begun = False   # whether part of a file is already on its way
        try:
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in HOSTS or self.command != "GET" and self.headers.get("X-HomeOS") != "1":
                self.close_connection = True
                return self.reply(403, {"error": "Not available at this address"})
            work()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            self.close_connection = True
            if self.begun:   # too late to say so. Without its last block the browser knows that the file is broken
                return
            code, why = e.args if isinstance(e, Refused) else (400, "Bad request") if isinstance(e, (ValueError, KeyError, TypeError, AttributeError)) else (503, "Something went wrong. Try again in a moment.")
            if not isinstance(e, Refused):
                print("failed:", type(e).__name__, self.command, flush=True)   # never what it says, which could be from a message
            self.reply(code, {"error": why})

    def do_GET(self):
        self.handled(self.get)

    def do_POST(self):
        self.handled(self.post)

    def get(self):
        url = urlsplit(self.path)
        path, q, at = url.path, parse_qs(url.query), self.headers["Host"] + BASE
        if path == "/":
            with open(HERE + "/index.html", "rb") as f:
                return self.reply(200, f.read().replace(b"<!-- tabs -->", TABS), "text/html; charset=utf-8", **{"Content-Security-Policy": CLOSED + "style-src 'unsafe-inline'; "
                    f"script-src 'unsafe-inline' {self.headers['Host'] + '/tabs.js' if BASE else ''}; connect-src 'self'; frame-src 'self'; frame-ancestors 'none'"})
        if path == "/api/health":
            db("SELECT 1")
            return self.reply(200, {"ok": True})
        if path == "/api/state":
            return self.reply(200, state(max(1, min(int(q.get("count", ["50"])[0]), 1000))))
        if path == "/api/account":
            return self.reply(200, account())
        if path == "/api/new":
            return self.reply(200, new())
        m = re.fullmatch(r"/(api/open|api/body|message|attachment|picture|remote)/(\d{1,12})(?:/(\d{1,3}|all))?", path)
        if not m:
            return self.reply(404, {"error": "Not found"})
        what, id_, n = m[1], int(m[2]), m[3]
        if what == "api/open":
            return self.reply(200, opened(id_))
        r = one(id_)
        if what == "api/body":
            return self.reply(200, about_body(r))
        if what == "message":
            made, pictures = body(r), "pictures" in q
            if not made:
                raise Refused(404, GONE)
            # Its own frame may load nothing but this message's pictures from here, and runs no scripts. "allow-same-origin" lets our page see how
            # tall it is, and its pictures pass the login. That is only safe as long as "allow-scripts" is never added.
            return self.reply(200, made.page(id_, pictures), "text/html; charset=utf-8", **{
                "Content-Security-Policy": CLOSED + f"style-src 'unsafe-inline'; img-src {at}/picture/{id_}/ {f'{at}/remote/{id_}/' if pictures else ''}; frame-ancestors 'self'; sandbox allow-same-origin allow-popups allow-popups-to-escape-sandbox"})
        if what == "remote":
            made = body(r)
            if not made or not (n or "").isdigit() or int(n) >= len(made.remote):
                raise Refused(404, "No picture")
            with turn():
                data, kind = remote(made.remote[int(n)])
                return self.reply(200, data, kind, **{"Cache-Control": "private, max-age=3600"})
        if what == "attachment" and n == "all":
            return self.file(r, {"at": "", "way": "", "size": r["size"], "file": safe_name((r["subject"] or "message") + ".eml")})
        if not (n or "").isdigit() or int(n) >= len(r["parts"]) or not r["parts"][int(n)].get("file"):
            raise Refused(404, "Not found")
        part = r["parts"][int(n)]
        if what == "picture":
            if part["size"] > 8 * MB:
                raise Refused(413, "That picture is too big")
            with turn():
                data = unpacked(piece(r, part["at"], 0, 8 * MB), part["way"])
                return self.reply(200, data, picture_kind(data), **{"Cache-Control": "private, max-age=3600"})
        self.file(r, part)

    def file(self, r, part):
        """An attachment, always as a download and in pieces, so that a big one doesn't fill the memory."""
        start, left, chunk = 0, b"", 512 * KB
        while start <= 200 * MB:
            raw = piece(r, part["at"], start, chunk)
            if not self.begun:
                self.head(200, "application/octet-stream", **{"Transfer-Encoding": "chunked", "Content-Disposition": f"attachment; filename*=UTF-8''{quote(part['file'], safe='')}"})
                self.begun = True
            start += len(raw)
            last, data = len(raw) < chunk, left + raw
            if part["way"] == "base64":
                data = re.sub(rb"[^A-Za-z0-9+/]", b"", data)
                keep = 0 if last else len(data) % 4
            elif part["way"] == "quoted-printable":
                keep = 0 if last else len(data) - (data.rfind(b"\n") + 1)
                keep = 0 if keep > chunk else keep
            else:
                keep = 0
            data, left = data[:len(data) - keep], data[len(data) - keep:]
            if data := unpacked(data, part["way"]):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            if last:
                return self.wfile.write(b"0\r\n\r\n")
        self.close_connection = True

    def post(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= 4 * MB:
            raise Refused(413, "That is too long to send from here.")
        path, q = urlsplit(self.path).path, json.loads(self.rfile.read(size) or b"{}")
        if path == "/api/account":
            set_account(q)
            return self.reply(200, account())
        if path == "/api/mark":
            mark(q["ids"], bool(q["seen"]))
            return self.reply(200, {"ok": True})
        if path == "/api/move":
            if q["to"] not in ("archive", "bin", "back"):
                raise ValueError("no such place")
            undo, gone = move(q["ids"], q["to"])
            return self.reply(200, {"undo": undo, "gone": gone})
        if path == "/api/search":   # not in the address, so that it stays out of any log
            return self.reply(200, find_there(str(q["words"])) if q.get("there") else {"list": find(str(q["words"])), "sorry": []})
        if path == "/api/send":
            return self.reply(200, send(q))
        if path == "/api/sent":
            return self.reply(200, sent_already(q))
        self.reply(404, {"error": "Not found"})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if ACCOUNTS and not MISSING:
        tidy_owners()
    for a in ACCOUNTS:
        a.start()
    print("HomeOS Mail:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3900", *MISSING, sep="\n", flush=True)
    ThreadingHTTPServer.request_queue_size = 64
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3900))), Handler).serve_forever()
