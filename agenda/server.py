"""HomeOS Agenda: the calendar and the contacts, on one page and for every phone that syncs. Radicale keeps the files and speaks to the
phones. It runs inside this program and has no address of its own, so everything goes through here, and here every old version is kept."""
import errno
import io
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import events
import mcp
import people
import radicale.item
from lines import one, plain, simple
from radicale import config
from radicale.app import Application
from radicale.pathutils import sanitize_path
from radicale.storage.multifilesystem import Collection

DATA, HERE = os.environ.get("DATA", "/data"), os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("BASE_PATH", "")   # such as "/agenda", when it shares its site with other apps
TABS = b'<script src="/tabs.js"></script>' if BASE else b""   # the site's own bar, from its front page
PUBLIC = os.environ.get("PUBLIC_HOST")   # set only on the server, where the tunnel refuses anyone without a Cloudflare login
HOSTS = (PUBLIC,) if PUBLIC else ("localhost", "127.0.0.1")
KEEP = 30 * 86400
BIGGEST, IMPORT = 4 * 2**20, 30 * 2**20
COLOURS = ("#60a5fa", "#4ade80", "#fb923c", "#c084fc", "#2dd4bf", "#facc15", "#f472b6", "#94a3b8")
READS, CHANGES = ("GET", "HEAD", "OPTIONS", "PROPFIND", "REPORT"), ("PUT", "DELETE", "MKCOL", "MKCALENDAR", "MOVE", "PROPPATCH")


class Refused(Exception):
    """A status code, why, and more for the reply."""


# Radicale writes every file anew in its own way, which spoils a few things: a ";" in a web address or in a line it doesn't know, and
# photos in the newest cards. So the text is stored as it was sent, unless Radicale had to mend it.
def _read(text, real=radicale.item.read_components):
    found = real(text)
    if len(found) == 1:
        found[0].__dict__["sent"] = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return found


def _written(item, real=radicale.item.Item.serialize):
    if item._text is None:
        made, sent = real(item), item.vobject_item.__dict__.get("sent")
        if sent and radicale.item.vobject.readOne(sent, allowQP=True).serialize() == made:
            item._text = re.sub(r"\r?\n", "\r\n", sent.strip()) + "\r\n"
    return real(item)


radicale.item.read_components, radicale.item.Item.serialize = _read, _written


# For every new file Radicale reads all the others, to see if its UID is there already. A phone's first 5000 events would take hours.
def _has_uid(col, uid, real=Collection.has_uid):
    known = UIDS.get(col.path.split("/")[-1])
    return real(col, uid) if known is None else uid in known.values()


Collection.has_uid = _has_uid


def start_engine():
    c = config.load()
    c.update({"auth": {"type": "remote_user", "delay": "0"}, "rights": {"type": "owner_only", "permit_overwrite_collection": "False"}, "web": {"type": "none"},
              "server": {"max_content_length": str(2 * BIGGEST), "max_resource_size": str(BIGGEST), "delay_on_error": "0"},
              "storage": {"filesystem_folder": DATA + "/engine", "strict_preconditions": "True"}}, "HomeOS", privileged=True)
    logging.getLogger("radicale").setLevel(logging.ERROR)   # its warnings hold what is in the files
    return Application(c)


def ask(method, path, body=b"", **headers):
    """Radicale's answer: status, headers, body. The path is below /dav, such as /me/calendar/x.ics."""
    got = []
    env = {"REQUEST_METHOD": method, "SCRIPT_NAME": BASE + "/dav", "PATH_INFO": path, "QUERY_STRING": "", "REMOTE_USER": "me", "SERVER_NAME": "localhost", "SERVER_PORT": "80", "SERVER_PROTOCOL": "HTTP/1.1",
           "wsgi.url_scheme": "http", "wsgi.input": io.BytesIO(body), "wsgi.errors": sys.stderr, "CONTENT_LENGTH": str(len(body)), "CONTENT_TYPE": headers.pop("Content_Type", ""),
           **{"HTTP_" + k.upper(): v for k, v in headers.items() if v is not None}}
    out = b"".join(ENGINE(env, lambda status, head: got.extend((int(status.split()[0]), dict(head)))))
    return got[0], got[1], out


@contextmanager
def opened(name, mode="r"):
    """A calendar or an address book, straight from Radicale's store."""
    with ENGINE._storage.acquire_lock(mode, "me"):
        yield next((c for c in ENGINE._storage.discover(f"/me/{name}/", "0") if c.tag in ("VCALENDAR", "VADDRESSBOOK")), None)


# What the page needs of every file, in memory: {name of the calendar or book: {"kind", "title", "colour", "items": {file: ...}}}
UIDS = {}   # {name of the calendar or book: {file: UID}}
ALL, GATE = {}, threading.RLock()   # every change, whoever makes it, goes through this gate one by one


def note(col, item):
    if col.tag == "VCALENDAR":
        start, end = item.time_range
        if item.component_name != "VEVENT":
            return None
        try:
            words, repeats = events.words(item.serialize())
        except ValueError as e:
            print("can't search an event:", e, flush=True)
            words, repeats = [], False
        return {"etag": item.etag, "from": start, "to": end, "words": words, "repeats": repeats}
    try:
        brief = people.brief(item.serialize())
    except ValueError as e:
        print("can't show a contact:", e, flush=True)
        brief = {"title": "A contact that can't be shown", "sort": "", "company": "", "phones": [], "emails": [], "photo": False, "birthday": None}
    return {"etag": item.etag, **brief, "words": simple(brief["title"], brief["company"], *brief["emails"], *brief["phones"])} if brief else None


def look(name, file=None):
    """Reads one file, or a whole calendar or book, again after a change."""
    with GATE, opened(name) as col:
        if not col:
            ALL.pop(name, None), UIDS.pop(name, None)
        elif file and name in ALL:
            item = next(iter(col.get_multi([file])))[1]
            seen = item and note(col, item)
            items = dict(ALL[name]["items"])   # replaced and never changed, as others may be reading it
            items.pop(file, None), UIDS[name].pop(file, None)
            if item:
                UIDS[name][file] = item.uid
            ALL[name] = {**ALL[name], "items": {**items, file: seen} if seen else items}
        else:
            UIDS[name] = {i.href: i.uid for i in col.get_all()}
            colour = re.match("#[0-9a-fA-F]{6}", col.get_meta("ICAL:calendar-color") or "")
            ALL[name] = {"kind": "calendar" if col.tag == "VCALENDAR" else "book", "title": col.get_meta("D:displayname") or name, "colour": colour[0] if colour else COLOURS[0],
                         "items": {i.href: n for i in col.get_all() if (n := note(col, i))}}


def text_of(name, file):
    """The file and its ETag, or (None, None)."""
    with opened(name) as col:
        item = col and next(iter(col.get_multi([file])))[1]
        return (item.serialize(), item.etag) if item else (None, None)


# One line of 8 letters for every change. A phone keeps the last one it saw, and asks for it before it syncs: if it isn't here, this is a
# new store or an older copy that was put back, and what is missing from it was not deleted. A backup reads this file before the folder
# "engine", as it goes by name, so it never tells of a change that isn't in the backup.
HISTORY = DATA + "/changes"


def history_start():
    with open(HISTORY, "ab") as f:
        f.truncate(f.tell() // 9 * 9)   # half a line, if the power went
    if not os.path.getsize(HISTORY):
        history_add()


def history_add():
    try:
        with open(HISTORY, "a") as f:
            f.write(secrets.token_hex(4) + "\n")
    except OSError as e:   # the change itself is stored, and a missing line does no harm
        print("can't note a change:", e, flush=True)


def history(seen):
    with open(HISTORY, "rb") as f:
        n = f.seek(0, 2) // 9
        line = lambda i: (f.seek(i * 9), f.read(8).decode())[1]
        m = re.fullmatch(r"(\d{1,12})-([0-9a-f]{8})", seen)
        return {"known": bool(m) and 0 < int(m[1]) <= n and line(int(m[1]) - 1) == m[2], "at": f"{n}-{line(n - 1)}"}


# The bin: what was deleted or replaced, one file for each, for 30 days
BIN = {}


def bin_add(name, file, deleted, by, moved=None):
    """Keeps what is there now. Returns its ID, or None if there is nothing. If it only moved, that says to which calendar."""
    if file:
        text, _ = text_of(name, file)
        if text is None:
            return None
        entry = {"text": text, "title": title(text)}
    else:
        with opened(name) as col:
            if not col:
                return None
            entry = {"props": dict(col.get_meta()), "files": {i.href: i.serialize() for i in col.get_all()}, "title": col.get_meta("D:displayname") or name}
    entry |= {"name": name, "file": file, "deleted": deleted, "by": by, "at": time.time(), "moved": moved}
    id_ = f"{int(entry['at'] * 1000)}-{secrets.token_hex(4)}"
    with open(f"{DATA}/bin/{id_}.part", "x", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f"{DATA}/bin/{id_}.part", f"{DATA}/bin/{id_}.json")
    BIN[id_] = outline(entry)
    return id_


def outline(entry):
    return {k: entry[k] for k in ("title", "name", "file", "deleted", "by", "at")} | {"moved": entry.get("moved"), "kind": "all" if not entry["file"] else "card" if entry["text"].lstrip().upper().startswith("BEGIN:VCARD") else "event",
                                                                                       "count": len(entry.get("files", ()))}


def bin_open(id_):
    if id_ not in BIN:
        raise Refused(404, "That is no longer in the list of deleted things.")
    with open(f"{DATA}/bin/{id_}.json", encoding="utf-8") as f:
        return json.load(f)


def bin_drop(id_):
    if BIN.pop(id_, None):
        os.remove(f"{DATA}/bin/{id_}.json")


def bin_load():
    for name in sorted(os.listdir(DATA + "/bin")):
        try:
            if name.endswith(".json"):
                with open(f"{DATA}/bin/{name}", encoding="utf-8") as f:
                    BIN[name[:-5]] = outline(json.load(f))
            else:
                os.remove(f"{DATA}/bin/{name}")
        except (OSError, ValueError, KeyError) as e:
            print("can't read an old version:", name, repr(e), flush=True)


def bin_empty():
    while True:
        with GATE:
            for id_ in [i for i, e in BIN.items() if e["at"] < time.time() - KEEP]:
                try:
                    bin_drop(id_)
                except OSError as e:
                    print("can't clear an old version:", e, flush=True)
        time.sleep(3600)


def title(text):
    try:
        return people.brief(text)["title"] if text.lstrip().upper().startswith("BEGIN:VCARD") else events.Event(text).read()["title"]
    except (ValueError, TypeError, KeyError, AttributeError):
        found = re.search(r"^(?:SUMMARY|FN)(?:;[^:\r\n]*)?:([^\r\n]*)", text, re.M | re.I)
        return plain(found[1]) if found else ""


def change(method, path, body=b"", by="web", moved=None, **headers):
    """The only way anything changes. What was there goes into the bin first, and comes out again if the change was refused."""
    parts = path.strip("/").split("/")
    if len(parts) not in (2, 3) or parts[0] != "me" or method == "PUT" and len(parts) == 2:
        return 403, {}, b"", None
    name, file = parts[1], parts[2] if len(parts) == 3 else None
    if method == "DELETE" and file and "If_Match" not in headers:   # who deletes must say what it saw last
        return 412, {}, b"", None
    with GATE:
        old = bin_add(name, file, method == "DELETE", by, moved) if method in ("PUT", "DELETE") else None
        status, head, out = ask(method, path, body, **headers)
        same = status < 300 and method == "PUT" and head.get("ETag") == ALL.get(name, {}).get("items", {}).get(file, {}).get("etag")
        if old and (status >= 300 or same):
            bin_drop(old)
            old = None
        if status < 300:
            history_add()
            look(name, file)
            if method == "MOVE":
                look(*unquote(headers["Destination"][len(BASE + "/dav/me/"):]).split("/"))
        return status, head, out, old


def must(answer, name=None, file=None):
    """For our own page: a refusal in words."""
    status, head, out, old = answer
    if status < 300:
        return {"ok": True, "etag": head.get("ETag"), "undo": old, "calendar": name, "name": file}
    if status == 412:
        etag = text_of(name, file)[1] if file else None
        raise Refused(409, "This also changed on another device. Save again to add your changes to the newer version, or cancel to leave it." if etag
                      else "This was deleted on another device. You can bring it back from the list of deleted things.", {"etag": etag})
    if b"no-uid-conflict" in out:
        raise Refused(409, "This is already there, under another name.")
    raise Refused({507: 507, 404: 404}.get(status, 422), {507: "Not enough space left.", 404: "That is no longer there."}.get(status, "The calendar didn't accept that. Check the times and the repeats."))


KIND = {"calendar": ("text/calendar; charset=utf-8", ".ics"), "book": ("text/vcard; charset=utf-8", ".vcf")}
KIND_OF = {end: kind for kind, (_, end) in KIND.items()}


def put(name, file, text, etag=None, by="web"):
    if name not in ALL:
        raise Refused(404, "That calendar is no longer there.")
    return must(change("PUT", f"/me/{name}/{file}", text.encode(), by, Content_Type=KIND[ALL[name]["kind"]][0], **({"If_Match": etag} if etag else {"If_None_Match": "*"})), name, file)


def known(name, kind):
    if ALL.get(name, {}).get("kind") != kind:
        raise Refused(404, "That is no longer there.")
    return name


def got(name, file, kind):
    text, etag = text_of(known(name, kind), file)
    if text is None:
        raise Refused(404, "That is no longer there. It may have been deleted on another device.")
    return text, etag


# The page's own calls

def overview():
    return {"calendars": [{"id": n, "title": c["title"], "colour": c["colour"], "count": len(c["items"])} for n, c in list(ALL.items()) if c["kind"] == "calendar"],
            "books": [{"id": n, "title": c["title"], "count": len(c["items"])} for n, c in list(ALL.items()) if c["kind"] == "book"], "colours": COLOURS}


def month(q):
    first, last, zone = date.fromisoformat(q["from"]), date.fromisoformat(q["to"]), ZoneInfo(q.get("zone") or "UTC")
    if not 0 < (last - first).days <= 400:
        raise ValueError("bad range")
    low, high = ((d - date(1970, 1, 1)).days * 86400 for d in (first - timedelta(2), last + timedelta(2)))
    found, broken = [], []
    for name, col in list(ALL.items()):
        if col["kind"] == "book":
            for file, card in col["items"].items():
                if card["birthday"]:
                    found += birthdays(name, file, card, first, last)
            continue
        with opened(name) as c:
            for file, item in c.get_multi([f for f, i in col["items"].items() if i["from"] < high and i["to"] >= low]) if c else ():
                if not item:
                    continue
                try:
                    found += [{"calendar": name, "name": file, "etag": item.etag, **e} for e in events.between(item.serialize(), first, last, zone)]
                except Exception as e:   # one bad file must not hide all the others
                    print("can't show an event:", repr(e), flush=True)
                    broken.append({"calendar": name, "name": file, "title": title(item.serialize())})
    return {**overview(), "events": sorted(found, key=lambda e: (e["start"], e["title"])), "broken": broken}


def birthdays(name, file, card, first, last):
    born, m, d = card["birthday"]
    for year in range(first.year, last.year + 1):
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        day = date(year, m, 28 if (m, d) == (2, 29) and not leap else d)
        if first <= day < last and (not born or year >= born):
            age = f" turns {year - born}" if born and year > born else "’s birthday" if born is None else " is born"
            yield {"calendar": None, "book": name, "name": file, "title": card["title"] + age, "place": "", "allday": True, "start": day.isoformat(), "end": (day + timedelta(1)).isoformat(), "at": None, "off": False}


def persons():
    return {**overview(), "people": [{"book": n, "name": f, **{k: v for k, v in c.items() if k != "words"}} for n, col in list(ALL.items()) if col["kind"] == "book" for f, c in col["items"].items()]}


# The search over all apps. It looks only at what is in memory, and reads the files of the few events it may show, for their dates.
NEAREST = {}   # {(calendar, file, ETag, the versions that match): when that is next}


def find(text, zone="Europe/London"):
    try:
        zone = ZoneInfo(zone)
    except (ValueError, KeyError, OSError):   # a browser may not say, or make one up
        zone = ZoneInfo("Europe/London")

    def hit(e, name, file):
        over, day = e["end"] < now, datetime.fromtimestamp(e["start"], zone).date() if e["zoned"] else e["day"]   # the day as the page shows it here
        return ((not simple(e["title"]).startswith(q), over, 1, -e["start"] if over else e["start"]),
                {"title": e["title"] or "No title", "from": f"{day:%A} {day.day} {day:%B} {day.year}" + (", " + " ".join(e["place"].split())[:100] if e["place"].strip() else ""),
                 "kind": "Event", "at": int(e["start"]), "picture": None, "open": "/".join(["#calendar", quote(name, safe=""), quote(file, safe="")] + ([e["at"]] if e["at"] else []))})
    q = simple(text.strip()[:100])
    parts, now, found, once, series, best = q.split(), time.time(), [], [], [], lambda hit: hit[0]
    if not parts:
        return []
    fits = lambda words: all(p in words for p in parts)
    for name, col in list(ALL.items()):
        for file, i in col["items"].items():
            if col["kind"] == "book":
                if fits(i["words"]) or any(people.called(p, text) for p in i["phones"]):
                    of = i["company"] if i["company"] != i["title"] else ""
                    found.append(((not i["words"].startswith(q), False, 0, i["words"]), {"title": i["title"], "from": of or next(iter(i["phones"] + i["emails"]), ""), "kind": "Contact", "at": None,
                                 "picture": f"photo?book={quote(name, safe='')}&name={quote(file, safe='')}&v={quote(i['etag'], safe='')}" if i["photo"] else None, "open": f"#contacts/{quote(name, safe='')}/{quote(file, safe='')}"}))
            elif which := tuple(n for n, w in enumerate(i["words"] if i["repeats"] else i["words"][:1]) if fits(w)):
                over = i["to"] < now
                (series if i["repeats"] else once).append(((not i["words"][which[0]].startswith(q), over, 1, -i["to"] if over else max(i["from"], now) if i["repeats"] else i["from"]), name, file, i, which))
    left = 8
    for _, name, file, i, which in sorted(once, key=best):   # these are ranked by when they really are, so 8 are enough
        if left and (e := nearest(name, file, i, which, now)):
            left -= 1
            found.append(hit(e, name, file))
    fresh = []
    for s in series:   # those dated before cost nothing, so they are never left out
        _, name, file, i, which = s
        if dated(name, file, i, which, now):
            found += [hit(e, name, file)] if (e := nearest(name, file, i, which, now)) else []
        else:
            fresh.append(s)
    for rank, name, file, i, which in sorted(fresh, key=best):   # each by the best it can be, so the rest needn't be read once 8 are better
        found = sorted(found, key=best)[:8]
        if len(found) == 8 and (found[7][0] <= rank or time.time() > now + 0.3):   # or it takes too long. The next letter finds these remembered
            break
        if e := nearest(name, file, i, which, now):
            found.append(hit(e, name, file))
    return [h for _, h in sorted(found, key=best)[:8]]


def dated(name, file, i, which, now):
    e = NEAREST.get((name, file, i["etag"], which), 0)
    return e != 0 and not (e and e["end"] < now <= i["to"])


def nearest(name, file, i, which, now):
    id_ = (name, file, i["etag"], which)
    if not dated(name, file, i, which, now):
        try:
            text = text_of(name, file)[0]
            got = text and events.nearest(text, which, now, i["to"])
        except Exception as e:   # one bad file must not hide all the others
            print("can't date an event:", repr(e), flush=True)
            got = None
        if len(NEAREST) > 5000:
            NEAREST.clear()
        NEAREST[id_] = got
    return NEAREST[id_]


def save_event(q):
    name, file, to, new = known(q["calendar"], "calendar"), q.get("name"), q.get("to"), q["changes"]
    if to and to != name:
        known(to, "calendar")
    if not file:
        return put_new(name, *events.new(new, new_id(q)), ".ics")
    text, etag = got(name, file, "calendar")
    if etag != q["etag"]:
        raise Refused(409, "This also changed on another device. Save again to add your changes to the newer version, or cancel to leave it.", {"etag": etag})
    ev = events.Event(text)
    ev.change(new, q.get("at"))
    if not to or to == name:
        return put(name, file, str(ev), etag)
    with GATE:   # into the new calendar first, so that nothing can get lost on the way
        if text_of(name, file)[1] != etag:
            raise Refused(409, "This changed on another device just now. Save again.", {"etag": text_of(name, file)[1]})
        done = put(to, file, str(ev) if new else text)
        return {**done, "undo": must(change("DELETE", f"/me/{name}/{file}", moved=to, If_Match=etag), name, file)["undo"]}


def new_id(q):
    """The name the page's form chose for something new, so that saving it again after a lost answer doesn't add it twice."""
    if q.get("id") and not re.fullmatch("[0-9a-f]{32}", q["id"]):
        raise ValueError("bad id")
    return q.get("id")


def put_new(name, uid, text, end):
    with GATE:
        return put(name, uid + end, text, text_of(known(name, KIND_OF[end]), uid + end)[1])


def delete(q, kind):
    name, file = q["calendar" if kind == "calendar" else "book"], q["name"]
    text, etag = got(name, file, kind)
    if etag != q["etag"]:
        raise Refused(409, "This changed on another device just now. Look at it again before you delete it.", {"etag": etag})
    if q.get("at"):
        ev = events.Event(text)
        if ev.remove(q["at"]):
            return put(name, file, str(ev), etag)
    return must(change("DELETE", f"/me/{name}/{file}", If_Match=etag), name, file)


def save_person(q):
    if not q.get("name"):
        return put_new(q["book"], *people.new(q["changes"], new_id(q)), ".vcf")
    text, etag = got(q["book"], q["name"], "book")
    if etag != q["etag"]:
        raise Refused(409, "This also changed on another device. Save again to add your changes to the newer version, or cancel to leave it.", {"etag": etag})
    return put(q["book"], q["name"], people.change(text, q["changes"]), etag)


def props(values, new=None):
    """The request that makes a calendar or book, or changes its name and colour."""
    spaces = 'xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:CR="urn:ietf:params:xml:ns:carddav" xmlns:ICAL="http://apple.com/ns/ical/"'
    set_ = "".join(f"<{k}>{escape(v)}</{k}>" for k, v in values.items() if re.fullmatch(r"(D|C|CR|ICAL):[\w-]+", k))
    kind = f"<D:resourcetype><D:collection/><{new}/></D:resourcetype>" if new else ""
    top = "D:mkcol" if new else "D:propertyupdate"
    return f"<?xml version='1.0' encoding='utf-8'?><{top} {spaces}><D:set><D:prop>{kind}{set_}</D:prop></D:set></{top}>".encode()


def make(name, tag, values):
    must(change("MKCOL", f"/me/{name}", props(values, {"VCALENDAR": "C:calendar", "VADDRESSBOOK": "CR:addressbook"}[tag])))
    return name


def save_calendar(q):
    label, colour = str(q["title"]).strip()[:100], str(q["colour"])
    if not label or not re.fullmatch("#[0-9a-f]{6}", colour):
        raise Refused(422, "Give it a name.")
    values = {"D:displayname": label, "ICAL:calendar-color": colour}
    if q.get("id"):
        must(change("PROPPATCH", f"/me/{known(q['id'], 'calendar')}/", props(values)))
        return {"ok": True, "id": q["id"]}
    return {"ok": True, "id": make("c-" + secrets.token_hex(4), "VCALENDAR", values)}


def restore(q):
    """Brings back what is in the bin. What is there now goes into the bin in its place."""
    with GATE:
        old = bin_open(q["id"])
        name, file = old["name"], old["file"]
        if file:
            if name not in ALL:
                raise Refused(409, "Its calendar was deleted too. Bring that back first.")
            etag, moved = text_of(name, file)[1], old.get("moved")
            there = text_of(moved, file)[1] if moved and etag is None else None   # where it is now
            if "etag" in q and q["etag"] != (there or etag):
                raise Refused(409, "It changed on another device since. Nothing was undone.")
            done = put(name, file, old["text"], etag)
            if there:
                must(change("DELETE", f"/me/{moved}/{file}", moved=name, If_Match=there), moved, file)
        else:
            if name not in ALL:
                make(name, old["props"]["tag"], {k: v for k, v in old["props"].items() if isinstance(v, str)})
            for f, text in old["files"].items():   # if it stopped halfway the last time, this adds the rest
                if f not in ALL[name]["items"]:
                    put(name, f, text)
            done = {"ok": True}
        bin_drop(q["id"])
        return done


def import_(to, data):
    """Adds what isn't there yet. What is there already stays as it is."""
    for code in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252", "latin-1"):
        try:
            text = data.decode(code)
            break
        except UnicodeDecodeError:
            continue
    kind = ALL[to]["kind"] if to in ALL else None
    m = re.search(r"^\s*BEGIN:(VCALENDAR|VCARD)", text, re.I | re.M)
    if not m or not kind or (m[1].upper() == "VCALENDAR") != (kind == "calendar"):
        raise Refused(422, "That isn't a calendar file (.ics)." if kind == "calendar" else "That isn't a contacts file (.vcf).")
    try:
        found = list((events if kind == "calendar" else people).split(text))
    except ValueError as e:
        raise Refused(422, f"That file is damaged: {e}.") from None
    counts = {"added": 0, "there": 0, "bad": 0, "names": []}
    with GATE:
        try:
            with opened(to, "w") as col:   # straight into the store, as asking for each would look through all the others every time
                there = {i.uid for i in col.get_all()}
                for uid, text, whole in found:
                    if uid in there:
                        counts["there"] += 1
                        continue
                    try:
                        if not whole:
                            raise ValueError("a line that is none")
                        parts = radicale.item.read_components(text)
                        radicale.item.check_and_sanitize_items(parts, max_vevent_rrule_occurrence=10000, tag=col.tag)
                        item = radicale.item.Item(collection_path=col.path, vobject_item=parts[0])
                        item.prepare()
                        if len(item.serialize()) > BIGGEST:
                            raise ValueError("too big")
                    except Exception as e:   # whatever is wrong with it, the others go on
                        print("can't import one:", repr(e), flush=True)
                        counts["bad"] += 1
                        counts["names"] += [title(text) or "one without a name"] if len(counts["names"]) < 20 else []
                        continue
                    col.upload(secrets.token_hex(16) + KIND[kind][1], item)
                    there.add(uid)
                    counts["added"] += 1
        finally:
            history_add()
            look(to)
    return counts


# For the assistant. What it wants to add is asked in one sentence: the days and times come first, as the texts after them can say anything.

ROOM = 7500   # bytes of events in one answer


def address(*parts):
    return f"{BASE}/#" + "/".join(quote(p, safe="") for p in parts if p)


def cut(text, most=200):
    return text if len(text) <= most else text[:most - 1] + "…"


def clean(text, lines=False):
    """A text as it is asked and then saved: without characters that can't be seen or turn others round, and without gaps that push the rest out of sight."""
    text = "".join(c for c in text or "" if c in "\n\t\u200c\u200d" or unicodedata.category(c) not in ("Cc", "Cf"))
    return re.sub(r" ?\n ?(\n ?)*", lambda m: "\n" * min(m[0].count("\n"), 2), re.sub(r"[^\S\n]+", " ", text)).strip() if lines else " ".join(text.split())


def a_day(text):
    try:
        if re.fullmatch("(1[89]|2[01])[0-9]{2}-[0-9]{2}-[0-9]{2}", text):
            return date.fromisoformat(text)
    except ValueError:
        pass
    raise mcp.Wrong(f"There is no day {text!r}. Write it as YYYY-MM-DD, from 1800 to 2199.")


def a_zone(name):
    if name not in events.ZONES:
        raise mcp.Wrong("Give the time zone by its IANA name, such as Europe/London.")
    return name


def in_words(day):
    return f"{day:%A} {day.day} {day:%B} {day.year}"


def tool_find(words):
    hits = [{**i, "title": cut(i["title"]), "from": cut(i["from"]), "at": None} for i in find(words)]   # "from" has an event's day
    return [{**shown, **({"id": i["open"].removeprefix("#contacts/")} if i["kind"] == "Contact" else {})} for i, shown in zip(hits, mcp.linked(BASE, hits))]


def tool_events(**q):
    first, last = a_day(q["from"]), a_day(q["to"])
    if not 0 <= (last - first).days < 62:
        raise mcp.Wrong("Ask for 1 to 62 days, with the first day in from and the last in to.")
    got = month({"from": q["from"], "to": (last + timedelta(1)).isoformat(), "zone": a_zone(q["zone"])})
    names, found, said = {c["id"]: cut(c["title"], 100) for c in got["calendars"]}, [], []
    for e in got["events"]:
        end = (date.fromisoformat(e["end"]) - timedelta(1)).isoformat() if e["allday"] else e["end"]
        found.append({"title": cut(e["title"]) or "No title", "calendar": names.get(e["calendar"], "Birthdays"), "all_day": e["allday"], "start": e["start"], "end": max(end, e["start"]), **({"place": cut(clean(e["place"]), 100)} if e["place"].strip() else {}),
                      **({"cancelled": True} if e["off"] else {}), "open": address("calendar", e["calendar"], e["name"], e["at"]) if e["calendar"] else address("contacts", e["book"], e["name"])})
    size = lambda e: len(json.dumps(e, ensure_ascii=False).encode()) + 2
    if sum(map(size, found)) > ROOM:
        if any([e.pop("place", None) for e in found]):
            said.append("The places are left out, to save room.")
        room = ROOM
        for n, e in enumerate(found):
            room -= size(e)
            if room < 0:
                said.append(f"{len(found) - n} more events are left out, the first of them on {e['start'][:10]}. Ask for fewer days.")
                del found[n:]
                break
    if got["broken"]:
        said.append(f"{len(got['broken'])} events can't be read.")
    return {"events": found, **({"left_out": " ".join(said)} if said else {})}


def tool_contact(id):
    book, _, file = id.partition("/")
    book, file = unquote(book), unquote(file)
    if file not in ALL.get(known(book, "book"), {}).get("items", {}):
        raise mcp.Wrong("There is no such contact. Take the id from find.")
    p, most = people.full(got(book, file, "book")[0]), 8
    rows = lambda k, name: [{**({"kind": cut(r["label"], 60)} if r["label"] else {}), name: cut(", ".join(clean(v) for v in r["value"].values() if v.strip()) if k == "addresses" else r["value"])} for r in p[k][:most]]
    out = {"name": cut(p["title"]), "company": cut(p["company"]), "job": cut(p["job"]), "phones": rows("phones", "number"), "emails": rows("emails", "email"), "addresses": rows("addresses", "address"),
           "birthday": p["birthday"] and "-".join(f"{n:02}" for n in p["birthday"] if n), "left_out": f"Only the first {most} of each are here." if any(len(p[k]) > most for k in people.ROWS) else ""}
    return {**{k: v for k, v in out.items() if v}, "open": address("contacts", book, file)}


def the_calendar(name):
    every = [(n, c["title"]) for n, c in list(ALL.items()) if c["kind"] == "calendar"]
    fits = [c for c in every if simple(c[1]) == simple(name)] if name else every[:1]
    if not every:
        raise mcp.Wrong("There is no calendar. The person can make one on the page.")
    if len(fits) != 1:
        raise mcp.Wrong(f"There {'are ' + str(len(fits)) + ' calendars' if fits else 'is no calendar'} with that name. There is: " + cut(", ".join(t for _, t in every), 1000))
    return fits[0]


def tool_add_event(title, day, start="", end="", zone="", last_day="", place="", notes="", calendar=""):
    title, place, notes, first, last = clean(title), clean(place), clean(notes, True), a_day(day), a_day(last_day or day)
    if not title:
        raise mcp.Wrong("Give it a title.")
    if start or end:
        if not all(re.fullmatch("([01][0-9]|2[0-3]):[0-5][0-9]", t) for t in (start, end)):
            raise mcp.Wrong("Give both start and end as HH:MM, or neither for all day.")
        a_zone(zone)
    if (last, end) < (first, start):
        raise mcp.Wrong("It ends before it starts.")
    id_, home = the_calendar(clean(calendar))
    if start:
        when = f"{in_words(first)}, {start} to {end}" if first == last else f"from {in_words(first)}, {start}, to {in_words(last)}, {end}"
        when += f" ({zone.replace('_', ' ')} time)"
    else:
        when = f"{in_words(first)}, all day" if first == last else f"all day from {in_words(first)} to {in_words(last)}"
    time_ = {"allday": not start, "start": f"{first}T{start}" if start else str(first), "end": f"{last}T{end}" if start else str(last), "zone": zone if start else ""}

    def do():
        made = save_event({"calendar": id_, "changes": {"title": title, "place": place, "notes": notes, "time": time_}})
        return {"added": title, "when": when, "calendar": home, "open": address("calendar", id_, made["name"])}
    return mcp.Change(f"Add to the calendar “{home}”, {when}: “{title}”." + (f" Place: “{place}”." if place else "") + (f" Notes: “{notes}”" if notes else ""), do)


def tool_add_contact(name, phone="", email="", company="", birthday="", notes=""):
    name, phone, email, company, notes = clean(name), clean(phone), clean(email), clean(company), clean(notes, True)
    book, home = next(((n, c["title"]) for n, c in list(ALL.items()) if c["kind"] == "book"), (None, None))
    if not book:
        raise mcp.Wrong("There is no address book. The person can bring one back on the page.")
    if not name:
        raise mcp.Wrong("Give a name.")
    if phone and len(re.findall("[0-9]", phone)) < 3:
        raise mcp.Wrong("That is not a phone number.")
    if email and not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
        raise mcp.Wrong("That is not an email address.")
    born = a_day(birthday if len(birthday) != 5 else "2000-" + birthday) if birthday else None   # 2000 had a 29 February
    first, _, last = name.rpartition(" ")
    names = {} if name == company else {"first": first, "last": last} if first else {"first": name}
    new = {**names, **{k: v for k, v in (("company", company), ("notes", notes)) if v}, **({"phones": [{"label": "", "value": phone}]} if phone else {}), **({"emails": [{"label": "", "value": email}]} if email else {}),
           **({"birthday": [born.year if len(birthday) != 5 else None, born.month, born.day]} if born else {})}
    there = any(simple(c["title"]) == simple(name) for col in list(ALL.values()) if col["kind"] == "book" for c in col["items"].values())
    parts = [f"{label} “{v}”" for label, v in (("first name", names.get("first")), ("last name", names.get("last")), ("company", company), ("phone", phone), ("email", email)) if v]
    parts += [f"birthday {born.day} {born:%B}" + (f" {born.year}" if len(birthday) != 5 else "")] if born else []

    def do():
        made = save_person({"book": book, "changes": new})
        return {"added": name, "id": f"{quote(book, safe='')}/{made['name']}", "open": address("contacts", book, made["name"])}
    return mcp.Change(f"Add a new contact to “{home}”" + (f", where there is already one called “{name}”" if there else "") + f": {', '.join(parts)}." + (f" Notes: “{notes}”" if notes else ""), do)


DAY_TEXT, ZONE_TEXT = mcp.text("YYYY-MM-DD", maxLength=10), mcp.text("IANA name, such as Europe/London", maxLength=60)
TOOLS = [mcp.tool("find", "Look in the calendar and contacts", "Finds at most 8 events and contacts. All the words must be in an event's title, place or notes, or in a person's name, company, email or phone. An event's day is in from (of a repeating one the next), "
                  "its times are in events. A contact's id is for contact.", tool_find, {"words": mcp.text("A few words, or a phone number", maxLength=100)}),
         mcp.tool("events", "Look at some days", "All events and birthdays from one day to another, both included, at most 62 days. start and end are in the given zone, as YYYY-MM-DDTHH:MM, or as YYYY-MM-DD if all day, with end the last day.",
                  tool_events, {"from": DAY_TEXT, "to": DAY_TEXT, "zone": ZONE_TEXT}),
         mcp.tool("contact", "Look at a contact", "One person's company, job, phones, emails, addresses and birthday (YYYY-MM-DD, or MM-DD if the year isn't known).", tool_contact, {"id": mcp.text("The id that find gives", maxLength=1000)}),
         mcp.tool("add_event", "Add an event", "Adds one event that doesn't repeat, without a reminder. Give start, end and zone, or none of them for all day.", tool_add_event, {"title": mcp.text("Title", maxLength=200), "day": DAY_TEXT},
                  {"start": mcp.text("HH:MM", maxLength=5), "end": mcp.text("HH:MM", maxLength=5), "zone": ZONE_TEXT, "last_day": mcp.text("YYYY-MM-DD, if it ends on another day", maxLength=10), "place": mcp.text("Place"), "notes": mcp.text("Notes", maxLength=2000),
                   "calendar": mcp.text("A calendar's name, or the first one is used", maxLength=100)}, True),
         mcp.tool("add_contact", "Add a contact", "Adds one person. For a business, give the same as name and company.", tool_add_contact, {"name": mcp.text("First and last name", maxLength=200)},
                  {"phone": mcp.text("Phone number", maxLength=60), "email": mcp.text("Email address", maxLength=200), "company": mcp.text("Company", maxLength=200), "birthday": mcp.text("YYYY-MM-DD, or MM-DD without the year", maxLength=10),
                   "notes": mcp.text("Notes", maxLength=2000)}, True)]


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

    def reply(self, code, body, kind="application/json", **headers):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(data), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                     "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox", **headers}.items():
            self.send_header(k, str(v))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def body(self, most):
        """All of what is sent, also from a phone that doesn't say beforehand how much it is."""
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            data = b""
            while size := int(self.rfile.readline(100).split(b";")[0], 16):
                if size < 0 or len(data) + size > most:
                    self.close_connection = True
                    raise Refused(413, "Too big")
                data += self.rfile.read(size)
                self.rfile.readline(10)
            while self.rfile.readline(1000).strip():
                pass
            return data
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= most:
            self.close_connection = True
            for _ in range(min(size, 100 * 2**20) // 2**16 + 1):   # someone still sending wouldn't see the answer
                if not self.rfile.read1(2**16):
                    break
            raise Refused(413, "Too big")
        data = self.rfile.read(size)
        if len(data) < size:
            raise ConnectionResetError
        return data

    def handled(self, work):
        try:
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in HOSTS:
                self.close_connection = True
                return self.reply(403, {"error": "Not available at this address"})
            work()
        except Refused as e:
            self.reply(e.args[0], {"error": e.args[1], **(e.args[2] if len(e.args) > 2 else {})})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            self.close_connection = True
            words = str(e) if type(e) is ValueError and str(e).endswith(".") else "Bad request"
            self.reply(400, {"error": words})
        except Exception as e:
            print("failed:", repr(e), flush=True)
            self.close_connection = True
            full = isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)
            self.reply(507 if full else 503, {"error": "Not enough space left" if full else "The storage isn't working right now"})

    def do_GET(self):
        self.handled(self.dav if self.path.startswith("/dav/") else self.get)

    def do_POST(self):
        self.handled(self.post)

    def do_other(self):
        self.handled(self.dav)

    do_HEAD = do_OPTIONS = do_PROPFIND = do_REPORT = do_PUT = do_DELETE = do_MKCOL = do_MKCALENDAR = do_MOVE = do_PROPPATCH = do_other

    def dav(self):
        """CalDAV and CardDAV for phones. They can't send our own header, but no strange page can make a browser do this either: these
        methods need a permission first that we never give, and whatever a page asks for with Origin is refused."""
        body = self.body(BIGGEST)
        if not self.path.startswith("/dav/") or self.headers.get("Origin"):
            return self.reply(403 if self.headers.get("Origin") else 404, {"error": "Not found"})
        path = sanitize_path(unquote(urlsplit(self.path).path[4:]))
        send = {k.replace("-", "_"): self.headers[k] for k in ("Depth", "If-Match", "If-None-Match", "Overwrite", "User-Agent", "Content-Type", "Prefer") if self.headers[k]}
        if self.command == "MOVE":
            to = urlsplit(self.headers.get("Destination", ""))
            where = sanitize_path(unquote(to.path))
            if to.netloc and to.netloc != self.headers["Host"] or not re.fullmatch(re.escape(BASE) + "/dav/me/[^/]+/[^/]+", where) or path.strip("/").count("/") != 2:
                return self.reply(403, {"error": "Only an event or a contact can be moved, and only within here"})
            send |= {"Destination": quote(where), "Overwrite": "F"}   # what is there already is never replaced by a move
        status, head, out = ask(self.command, path, body, **send) if self.command in READS else change(self.command, path, body, "phone", **send)[:3]
        self.reply(status, out, head.pop("Content-Type", "text/plain"), **{k: v for k, v in head.items() if k != "Content-Length"})

    def get(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/":
            with open(HERE + "/index.html", "rb") as f:
                return self.reply(200, f.read().replace(b"<!-- tabs -->", TABS), "text/html; charset=utf-8", **{"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                    f"script-src 'unsafe-inline' {self.headers['Host'] + '/tabs.js' if BASE else ''}; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        if url.path == "/api/health":
            os.stat(DATA + "/engine")
            return self.reply(200, {"ok": True})
        if url.path == "/api/history":
            return self.reply(200, history(q.get("seen", "")))
        if url.path == "/api/events":
            return self.reply(200, month(q))
        if url.path == "/api/find":
            return self.reply(200, find(q.get("q", ""), q.get("zone") or "Europe/London"))
        if url.path == "/api/event":
            text, etag = got(q["calendar"], q["name"], "calendar")
            return self.reply(200, {"etag": etag, **events.Event(text).read(q.get("at"))})
        if url.path == "/api/people":
            return self.reply(200, persons())
        if url.path == "/api/person":
            text, etag = got(q["book"], q["name"], "book")
            return self.reply(200, {"etag": etag, **people.full(text)})
        if url.path == "/photo":
            found = people.picture(one(got(q["book"], q["name"], "book")[0], "VCARD"))
            if not found:
                raise Refused(404, "No photo")
            return self.reply(200, *found, **{"Cache-Control": "private, max-age=604800"})   # its address has the ETag in it
        if url.path == "/api/bin":
            with GATE:
                return self.reply(200, {"bin": [{"id": i, **e, "home": ALL.get(e["name"], {}).get("title")} for i, e in sorted(BIN.items(), reverse=True)]})
        if url.path == "/export" and q.get("of") in ALL:
            col, texts = ALL[q["of"]], []
            with opened(q["of"]) as c:
                texts = [i.serialize() for i in c.get_all()] if c else []
            kind, end = KIND[col["kind"]]
            return self.reply(200, (events.join(texts, col["title"]) if end == ".ics" else "".join(texts)).encode(), kind, **{"Content-Disposition": "attachment; filename*=UTF-8''" + quote(re.sub(r"[/\\\x00-\x1f]", "-", col["title"]) + end, safe="")})
        self.reply(404, {"error": "Not found"})

    def post(self):
        url = urlsplit(self.path)
        if self.headers.get("X-HomeOS") != "1":
            self.close_connection = True
            return self.reply(403, {"error": "Not available at this address"})
        if url.path == "/mcp":
            code, body = mcp.answer("calendar", TOOLS, self.headers, self.body(2**16), (Refused,))
            return self.reply(code, b"" if body is None else body)
        if url.path == "/api/import":
            data = self.body(IMPORT)
            return self.reply(200, import_(parse_qs(url.query)["to"][0], data))
        work = {"/api/event": save_event, "/api/event/delete": lambda q: delete(q, "calendar"), "/api/person": save_person, "/api/person/delete": lambda q: delete(q, "book"),
                "/api/calendar": save_calendar, "/api/calendar/delete": lambda q: must(change("DELETE", f"/me/{known(q['id'], 'calendar')}/")), "/api/restore": restore}.get(url.path)
        q = json.loads(self.body(2**20) or b"{}")
        if not work:
            return self.reply(404, {"error": "Not found"})
        self.reply(200, work(q))

    def log_message(self, *args):
        pass


os.umask(0o077)
os.makedirs(DATA + "/bin", exist_ok=True)
ENGINE = start_engine()
history_start()
if __name__ == "__main__":
    ask("PROPFIND", "/me/", Depth="0")   # makes the account's own folder, once
    with ENGINE._storage.acquire_lock("r", "me"):
        names = [c.path.split("/")[1] for c in ENGINE._storage.discover("/me/", "1") if c.path.count("/") == 1]
    for n in names:
        look(n)
    bin_load()
    if not ALL and not BIN:   # the very first start
        make("calendar", "VCALENDAR", {"D:displayname": "Calendar", "ICAL:calendar-color": COLOURS[0]})
        make("contacts", "VADDRESSBOOK", {"D:displayname": "Contacts"})
    threading.Thread(target=bin_empty, daemon=True).start()
    print("HomeOS Agenda:", f"https://{PUBLIC}" if PUBLIC else "http://localhost:3700", flush=True)
    ThreadingHTTPServer.request_queue_size = 64
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 3700))), Handler).serve_forever()
