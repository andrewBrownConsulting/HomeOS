"""Reads decks made elsewhere: Anki's .apkg and .colpkg, old and new, and plain lists (.txt, .csv, .tsv). Nothing in such a file is trusted:
a card keeps only simple HTML, and scripts, styles and links are dropped."""
import csv
import html
import io
import json
import os
import re
import sqlite3
import unicodedata
import zipfile
from html.parser import HTMLParser
from urllib.parse import unquote

KEEP = {"b", "i", "u", "s", "em", "strong", "small", "mark", "br", "div", "p", "span", "ul", "ol", "li", "sub", "sup", "table", "tbody", "thead", "tr", "td", "th",
        "ruby", "rt", "rp", "code", "pre", "blockquote", "hr", "h1", "h2", "h3", "h4", "details", "summary"}
ALONE = {"br", "hr", "img"}   # tags without an end
DROP = {"script", "style", "title", "template", "iframe", "object", "svg", "math", "select", "textarea", "noscript"}
BREAKS = {"br", "div", "p", "li", "tr", "td", "th", "hr", "h1", "h2", "h3", "h4", "rt", "summary"}
KINDS = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp", "avif": "image/avif", "svg": "image/svg+xml",
         "mp3": "audio/mpeg", "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "wav": "audio/wav", "m4a": "audio/mp4", "aac": "audio/aac", "flac": "audio/flac"}
DATABASE, ONE = 2**30, 100 * 2**20   # the most that one file inside may unpack to


class Unreadable(Exception):
    """Why a file can't be imported, for the person."""


class Clean(HTMLParser):
    """Writes HTML again with only what is in KEEP, without any attribute. `media` turns the address of a picture or sound into ours, or None."""
    def __init__(self, media):
        super().__init__(convert_charrefs=True)
        self.media, self.out, self.text, self.open, self.dropped = media, [], [], [], []

    def handle_starttag(self, tag, attrs):
        if tag in DROP:
            self.dropped.append(tag)
        if self.dropped:
            return
        if tag in ("img", "audio"):
            at = self.media(dict(attrs).get("src") or "")
            if at:
                self.out.append(f'<img src="{html.escape(at)}" alt="">' if tag == "img" else f'<audio controls src="{html.escape(at)}"></audio>')
        elif tag in KEEP:
            self.out.append(f"<{tag}>")
            if tag not in ALONE:
                self.open.append(tag)
        if tag in BREAKS:
            self.text.append(" ")

    def handle_startendtag(self, tag, attrs):
        if tag not in DROP:
            self.handle_starttag(tag, attrs)
            if tag in KEEP - ALONE:
                self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.dropped:
            if tag == self.dropped[-1]:
                self.dropped.pop()
        elif tag in self.open:
            while True:
                last = self.open.pop()
                self.out.append(f"</{last}>")
                if last == tag:
                    break
        if tag in BREAKS:
            self.text.append(" ")

    def handle_data(self, data):
        if not self.dropped:
            self.out.append(html.escape(data, quote=False))
            self.text.append(data)


def clean(source, media):
    """The safe HTML, and its plain text."""
    c = Clean(media)
    c.feed(source)
    c.close()
    c.out += [f"</{t}>" for t in reversed(c.open)]
    return re.sub(r"^(?:\s|<br>)+|(?:\s|<br>)+$", "", "".join(c.out)), " ".join("".join(c.text).split())


# --- Anki's templates -----------------------------------------------------------------------------------------------------

CLOZE = re.compile(r"\{\{c([\d,]+)::((?:(?!\{\{c[\d,]+::|\}\}).)*)\}\}", re.S)   # an innermost one
SOUND = re.compile(r"\[sound:(.*?)\]")


def cloze(text, number, answer):
    def one(m):
        inside, _, hint = m[2].partition("::")
        if str(number) not in m[1].split(","):
            return inside
        return f"<mark>{inside}</mark>" if answer else f"<mark>[{hint or '…'}]</mark>"
    before = None
    while before != text:
        before, text = text, CLOZE.sub(one, text)
    return text


def ruby(text, what):
    text = text.replace("&nbsp;", " ")
    return re.sub(r" ?([^ >]+?)\[(?!sound:)(.+?)\]", {"furigana": r"<ruby>\1<rt>\2</rt></ruby>", "kanji": r"\1", "kana": r"\2"}[what], text)


def filled(template, fields, number, answer):
    """One side of a card. Without what it shares with the front: that is shown above the answer anyway."""
    bare = lambda v: re.sub(r"<(?!img|audio)[^>]*>|&nbsp;|\s", "", v)
    before = None
    while before != template:
        before = template
        template = re.sub(r"\{\{([#^])\s*([^{}]+?)\s*\}\}((?:(?!\{\{[#^]).)*?)\{\{/\s*\2\s*\}\}", lambda m: m[3] if bool(bare(fields.get(m[2], ""))) == (m[1] == "#") else "", template, flags=re.S)

    def field(m):
        *filters, name = [p.strip() for p in m[1].split(":")]
        value = fields.get(name, "")
        if any(f.startswith("tts") for f in filters) or "type" in filters and not answer:
            return ""
        for f in reversed(filters):
            if f == "cloze":
                value = cloze(value, number, answer)
            elif f in ("furigana", "kanji", "kana"):
                value = ruby(value, f)
            elif f == "text":
                value = re.sub(r"<[^>]*>", "", value)
            elif f == "hint" and value:
                value = f"<details><summary>{html.escape(name)}</summary>{value}</details>"
        return value
    return SOUND.sub(lambda s: f'<audio src="{html.escape(html.unescape(s[1]))}"></audio>', re.sub(r"\{\{([^{}]+)\}\}", field, template))


def sides(kind, front, back, fields, ord_):
    """Both sides, and whether the back replaces the front instead of coming under it."""
    number = ord_ + 1
    fields = {**fields, f"c{number}": "1"} if kind == 1 else fields
    under = re.search(r"\{\{\s*FrontSide\s*\}\}", back)
    if under:
        back = re.sub(r"<hr[^>]*id\s*=\s*[\"']?answer[^>]*>", "", re.sub(r"\{\{\s*FrontSide\s*\}\}", "", back), count=1)
    return filled(front, fields, number, False), filled(back, fields, number, True), not under


# --- Anki's files ---------------------------------------------------------------------------------------------------------

def parts(data):
    """The fields of a protobuf message: number and value."""
    at = 0

    def number():
        nonlocal at
        n = shift = 0
        while True:
            byte = data[at]
            at += 1
            n |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return n
    while at < len(data):
        key = number()
        if key & 7 == 0:
            yield key >> 3, number()
        elif key & 7 == 2:
            size = number()
            yield key >> 3, data[at:at + size]
            at += size
        elif key & 7 in (1, 5):
            at += 8 if key & 7 == 1 else 4
        else:
            raise ValueError("bad protobuf")


def unpacked(z, name, packed, most):
    """Opens a file in the package for reading, up to a size."""
    source = z.open(name)
    if packed:
        from compression import zstd
        source = zstd.ZstdFile(source)
    return Capped(source, most)


class Capped(io.RawIOBase):
    def __init__(self, source, most):
        self.source, self.left = source, most

    def read(self, n=-1):
        data = self.source.read(min(n, self.left + 1) if n >= 0 else self.left + 1)
        self.left -= len(data)
        if self.left < 0:
            raise Unreadable("Something in this file is too big")
        return data

    def close(self):
        self.source.close()


def named(name):
    return unicodedata.normalize("NFC", name)


class Package:
    """An open Anki file. `cards` gives every card; `file` opens a picture or sound by its name."""
    def __init__(self, path, room):
        try:
            self.z = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            raise Unreadable("This isn't an Anki file, or it was cut short") from None
        names, self.copy = set(self.z.namelist()), path + ".db"
        inside = next((n for n in ("collection.anki21b", "collection.anki21", "collection.anki2") if n in names), None)
        if not inside:
            raise Unreadable("There is no Anki deck in this file")
        self.new = inside.endswith("b")
        with unpacked(self.z, inside, self.new, DATABASE) as source, open(self.copy, "wb") as f:
            while block := source.read(2**18):
                f.write(block)
                room()
        self.media = {}
        if "media" in names:
            with unpacked(self.z, "media", self.new, 64 * 2**20) as f:
                data = f.read()
            if self.new:
                for i, entry in enumerate(v for n, v in parts(data) if n == 1):
                    e = dict(parts(entry))
                    self.media[named(e.get(1, b"").decode())] = str(e.get(255, i))
            else:
                self.media = {named(v): k for k, v in json.loads(data or b"{}").items()}
        self.db = sqlite3.connect(f"file:{self.copy}?mode=ro&immutable=1", uri=True)
        self.db.execute("PRAGMA trusted_schema = OFF")
        self.db.text_factory = lambda b: b.decode("utf-8", "replace")
        fold = lambda a, b: (a.casefold() > b.casefold()) - (a.casefold() < b.casefold())
        self.db.create_collation("unicase", fold)
        self.crt = self.db.execute("SELECT crt FROM col").fetchone()[0]
        self.read_types()
        self.total = self.db.execute("SELECT count(*) FROM cards").fetchone()[0]

    def read_types(self):
        self.types, self.decks = {}, {}   # id: (kind, field names, [(front, back)])
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'notetypes'").fetchone():
            for id, config in self.db.execute("SELECT id, config FROM notetypes"):
                self.types[id] = (dict(parts(config)).get(1, 0), [], [])
            for id, name in self.db.execute("SELECT ntid, name FROM fields WHERE ntid IN (SELECT id FROM notetypes) ORDER BY ntid, ord"):
                self.types[id][1].append(name)
            for id, config in self.db.execute("SELECT ntid, config FROM templates WHERE ntid IN (SELECT id FROM notetypes) ORDER BY ntid, ord"):
                c = dict(parts(config))
                self.types[id][2].append((c.get(1, b"").decode(), c.get(2, b"").decode()))
            self.decks = {id: name.split("\x1f") for id, name in self.db.execute("SELECT id, name FROM decks")}
        else:
            models, decks = self.db.execute("SELECT models, decks FROM col").fetchone()
            for id, m in json.loads(models).items():
                self.types[int(id)] = (m.get("type", 0), [f["name"] for f in sorted(m["flds"], key=lambda f: f["ord"])], [(t["qfmt"], t["afmt"]) for t in sorted(m["tmpls"], key=lambda t: t["ord"])])
            self.decks = {int(id): d["name"].split("::") for id, d in json.loads(decks).items()}

    def cards(self):
        """One by one, new ones in the order they should be learned. None for a card that can't be shown here."""
        for did, odid, ord_, type_, queue, due, odue, ivl, factor, reps, lapses, data, mid, flds, guid, tags in self.db.execute(
                "SELECT c.did, c.odid, c.ord, c.type, c.queue, c.due, c.odue, c.ivl, c.factor, c.reps, c.lapses, c.data, n.mid, n.flds, n.guid, n.tags "
                "FROM cards c JOIN notes n ON n.id = c.nid ORDER BY c.type, c.due, c.ord"):
            kind, names, looks = self.types.get(mid, (0, [], []))
            look = looks[0 if kind == 1 else ord_] if looks and (kind == 1 or ord_ < len(looks)) else None
            if not look or "image-occlusion:" in flds:
                yield None
                continue
            deck = self.decks.get(odid or did, ["Default"])
            fields = {**dict(zip(names, flds.split("\x1f"))), "Tags": html.escape(tags.strip()), "Deck": html.escape("::".join(deck)), "Subdeck": html.escape(deck[-1])}
            front, back, alone = sides(kind, *look, fields, ord_)
            yield {"deck": " / ".join(deck), "front": front, "back": back, "alone": alone, "origin": f"{guid}:{ord_}", "off": queue == -1,
                   "learned": self.learned(type_, odue if odid and odue else due, ivl, factor, reps, lapses, data)}

    def learned(self, type_, due, ivl, factor, reps, lapses, data):
        """What Anki knew about it, for FSRS. A card still in its first steps starts again as a new one."""
        if type_ not in (2, 3) or ivl < 1:
            return None
        try:
            known = json.loads(data or "{}")
        except ValueError:
            known = {}
        last = None
        if type_ == 2:
            due = self.crt + due * 86400
            last = due - ivl * 86400
        else:   # it was forgotten just now, so it comes first
            due = 0
        return {"due": due, "last": last, "s": max(float(known.get("s") or ivl), .01), "d": min(max(float(known.get("d") or 5 + (2500 - (factor or 2500)) / 240), 1), 10), "reps": reps, "lapses": lapses}

    def file(self, name):
        """A picture or sound, open for reading, and its kind; or nothing."""
        for n in (named(name), named(unquote(name))):
            entry, end = self.media.get(n), n.rsplit(".", 1)[-1].lower()
            if entry is not None and end in KINDS and entry in self.z.NameToInfo:
                return unpacked(self.z, entry, self.new, ONE), end
        return None

    def close(self):
        self.z.close()
        if hasattr(self, "db"):
            self.db.close()
        if os.path.exists(self.copy):
            os.remove(self.copy)


class List:
    """A plain list: the front, the back, and nothing else."""
    def __init__(self, path, room):
        with open(path, "rb") as f:
            data = f.read(50 * 2**20 + 1)
        if len(data) > 50 * 2**20:
            raise Unreadable("A list can be 50 MB at most")
        try:
            text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
        except UnicodeDecodeError:
            raise Unreadable("This list isn't saved as UTF-8 text") from None
        lines, says = text.splitlines(keepends=True), {}
        while lines and (m := re.match(r"#([a-z ]+):(.*)", lines[0])):   # Anki's own notes about the list
            says[m[1]] = m[2].strip()
            lines.pop(0)
        first = next((l for l in lines if l.strip()), "")
        named_ = {"tab": "\t", "comma": ",", "semicolon": ";", "pipe": "|", "colon": ":", "space": " "}
        mark = named_.get(says.get("separator", "").lower()) or says.get("separator") or next((c for c in "\t;," if c in first), "\t")
        skip = {int(v) - 1 for k, v in says.items() if k.endswith(" column") and v.isdigit()}
        self.html = says.get("html") == "true"
        csv.field_size_limit(2**20)
        try:
            rows = [[c for i, c in enumerate(r) if i not in skip] for r in csv.reader(lines, delimiter=mark[0]) if any(c.strip() for c in r)]
        except csv.Error:
            raise Unreadable("This list can't be read. Each line needs a front, a tab, and a back") from None
        self.rows = rows
        self.total = len(rows)
        if not any(len(r) > 1 and r[1].strip() for r in rows):
            raise Unreadable("Each line of a list needs a front and a back, with a tab, comma or semicolon in between")

    def cards(self):
        plain = (lambda t: t) if self.html else lambda t: html.escape(t.strip(), quote=False).replace("\n", "<br>")
        for r in self.rows:
            yield {"deck": "Default", "front": plain(r[0]), "back": plain(r[1]), "alone": False, "origin": None, "off": False, "learned": None} if len(r) > 1 and r[0].strip() else None

    def file(self, name):
        return None

    def close(self):
        pass


def opened(path, name, room):
    return (Package if name.lower().endswith((".apkg", ".colpkg")) else List)(path, room)
