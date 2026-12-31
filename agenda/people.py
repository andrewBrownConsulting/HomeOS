"""Reads and changes one contact card. A row the page shows, such as a phone number, is known by the very line it came from."""
import base64
import binascii
import hashlib
import quopri
import re
import secrets
from datetime import date

from lines import Line, Part, one, pieces, plain, quoted, read, safe

ROWS = {"phones": "TEL", "emails": "EMAIL", "addresses": "ADR"}
KINDS = {"CELL": "Mobile", "HOME": "Home", "WORK": "Work", "OTHER": "Other", "IPHONE": "Mobile", "MAIN": "Main", "FAX": "Fax", "PAGER": "Pager"}
STREET = {"box": 0, "more": 1, "street": 2, "town": 3, "county": 4, "postcode": 5, "country": 6}
PICTURES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PN": "image/png", b"GIF": "image/gif", b"RIF": "image/webp"}
OLD = "1604"   # the year Apple writes for a birthday without one


def fields(card, name, count):
    line = card.line(name)
    found = pieces(line.value) if line else []
    return (found + [""] * count)[:max(count, len(found))]


def label(card, line):
    own = next((i for i in card.lines("X-ABLABEL") if line.group and i.group == line.group), None)
    if own:
        return re.sub(r"^_\$!<(.*)>!\$_$", r"\1", own.text)
    types = [t.upper() for t in line.param("TYPE")] + [k.upper() for k in re.findall(r";([A-Za-z]+)(?=;|$)", line.params)]   # TEL;CELL is the old way
    return next((KINDS[t] for t in ("FAX", "PAGER", *types) if t in types and t in KINDS), "")


def row(card, line):
    if line.name == "ADR":
        got = (pieces(line.value) + [""] * 7)[:7]
        value = {k: plain(got[n]) for k, n in STREET.items()}
    else:
        value = line.text if line.param("VALUE") != ["uri"] else re.sub("^(tel|mailto):", "", line.value)
    return {"line": line.raw, "label": label(card, line), "value": value}


def birthday(card):
    """(year or None, month, day), or None."""
    line = card.line("BDAY")
    m = line and re.match(r"(?:(\d{4})-?|--)(\d\d)-?(\d\d)", line.value.strip())
    if not m:
        return None
    year = None if not m[1] or m[1] == OLD or m[1] in line.param("X-APPLE-OMIT-YEAR") else int(m[1])
    try:
        date(year or 2000, int(m[2]), int(m[3]))
    except ValueError:
        return None
    return year, int(m[2]), int(m[3])


def shown(card):
    """The name to list it by."""
    texts = [card.line(n).text.strip() for n in ("FN", "NICKNAME") if card.line(n)]
    last, first = (plain(f) for f in fields(card, "N", 5)[:2])
    company = plain(fields(card, "ORG", 1)[0])
    ways = [card.line(n).text for n in ("EMAIL", "TEL") if card.line(n)]
    return next((t for t in [*texts[:1], f"{first} {last}".strip(), company, *texts[1:], *ways] if t), "No name")


def brief(text):
    """What the list and the search need."""
    card = one(text, "VCARD")
    if any(i.value.lower() == "group" for i in card.lines("KIND", "X-ADDRESSBOOKSERVER-KIND")):
        return None   # a list of people, kept but not shown
    last = plain(fields(card, "N", 5)[0])
    return {"title": shown(card), "sort": last or shown(card), "company": plain(fields(card, "ORG", 1)[0]), "phones": [row(card, i)["value"] for i in card.lines("TEL")],
            "emails": [row(card, i)["value"] for i in card.lines("EMAIL")], "photo": bool(picture(card)), "birthday": birthday(card)}


def called(phone, q):
    """Whether what he looks for is this number, with or without the country, as in the page's own called()."""
    if not re.fullmatch(r"[0-9\s+().-]{3,}", q):
        return False
    a, b = re.sub("[^0-9]", "", phone), re.sub("^00", "", re.sub("[^0-9]", "", q))
    bare = re.sub("^0", "", b)
    return len(b) > 2 and (bare in a or bool(re.match(r"\s*(\+|00)", q)) and a[:1] == "0" and any(len(b) > n + 2 and a[1:].startswith(b[n:]) for n in (1, 2, 3)))


def full(text):
    card = one(text, "VCARD")
    last, first = (plain(f) for f in fields(card, "N", 5)[:2])
    if not first and not last and shown(card) != plain(fields(card, "ORG", 1)[0]):
        first = card.line("FN").text if card.line("FN") else ""
    text_ = lambda name: "\n\n".join(i.text for i in card.lines(name))
    return {"title": shown(card), "first": first, "last": last, "company": plain(fields(card, "ORG", 1)[0]), "job": text_("TITLE"), "notes": text_("NOTE"), "birthday": birthday(card),
            "photo": bool(picture(card)), **{k: [row(card, i) for i in card.lines(name)] for k, name in ROWS.items()}}


def picture(card):
    """The photo in the card and its kind, or None. One that is only an address is never fetched."""
    for line in card.lines("PHOTO"):
        data = re.sub(r"^data:[^,]*,", "", line.value.replace("\\", ""))
        if line.param("ENCODING") or line.value.startswith("data:") or re.search(";BASE64(;|$)", line.params, re.I):
            try:
                data = base64.b64decode(re.sub(r"\s", "", data), validate=True)
            except binascii.Error:
                continue
            if data[:3] in PICTURES:
                return data, PICTURES[data[:3]]
    return None


def free_group(card):
    taken = {i.group for i in card.lines()}
    return next(f"item{n}" for n in range(1, 10000) if f"ITEM{n}" not in taken)


def write_row(card, name, new, old):
    """A line for a row of the form. Of a row that was there, only what differs is changed."""
    was = row(card, old) if old else {"label": "", "value": {} if name == "ADR" else ""}
    line = old or Line(name + ":")
    if new["value"] != was["value"]:
        if name == "ADR":
            got = (pieces(line.value) + [""] * 7)[:7]
            for k, n in STREET.items():
                if k in new["value"] and new["value"][k] != was["value"].get(k):
                    got[n] = safe(new["value"][k])
            line = line.with_(";".join(got))
        else:
            line = line.with_(safe(new["value"]).replace("\\n", " "), re.sub(";VALUE=uri", "", line.params, flags=re.I))
    own = None
    if new.get("label", "") != was["label"]:
        words = str(new["label"]).strip()[:60]
        if old and old.group:
            card.inside = [i for i in card.inside if not (i.name == "X-ABLABEL" and i.group == old.group)]
        types = [t for t in line.param("TYPE") if t.upper() not in KINDS]
        params = re.sub(r';TYPE=(?:"[^"]*"|[^";:])*|;(?:' + "|".join(KINDS) + ")(?=;|$)", "", line.params, flags=re.I)
        code = next((k for k, v in KINDS.items() if v == words), None)
        types += [code] if code else []
        line = line.with_(line.value, params + (";TYPE=" + ",".join(map(quoted, types)) if types else ""))
        if words and not code:
            group = old.raw.split(".")[0] if old and old.group else free_group(card)
            line = line if line.group else Line(f"{group}.{line.raw}")
            own = Line(f"{group}.X-ABLabel:{safe(words)}")
    return [line, own] if own else [line]


def change(text, new):
    """Only what is in new changes. Of the rows it has only those that changed, are new, or are "gone". What isn't in the card any more,
    because another device changed it too, is added, so that neither side's is lost."""
    card = one(text, "VCARD")
    was = full(text)
    for k, name in ROWS.items():
        if k not in new:
            continue
        old = card.lines(name)
        for r in new[k]:
            line = next((i for i in old if i.raw == r.get("line")), None)
            if line:
                old.remove(line)
            if r.get("gone") or not (any(str(v).strip() for v in r["value"].values()) if name == "ADR" else r["value"].strip()):
                if line:   # with the label that belongs to it
                    card.inside = [i for i in card.inside if i is not line and not (line.group and isinstance(i, Line) and i.group == line.group and i.name.startswith("X-AB"))]
                continue
            if not line and any((i["label"], i["value"]) == (r.get("label", ""), {**i["value"], **r["value"]} if name == "ADR" else r["value"]) for i in (row(card, o) for o in card.lines(name))):
                continue   # there already, as after a lost answer
            made = write_row(card, name, r, line)
            if line:
                at = card.inside.index(line)
                card.inside[at:at + 1] = made
            else:
                for m in made:
                    card.add(m)
    if "first" in new or "last" in new:
        got = fields(card, "N", 5)
        old_name = [plain(got[n]) for n in (3, 1, 2, 0, 4)]
        got[1], got[0] = safe(new.get("first", was["first"])).replace("\\n", " "), safe(new.get("last", was["last"])).replace("\\n", " ")
        put_value(card, "N", ";".join(got))
        name = " ".join(p for p in (plain(got[n]) for n in (3, 1, 2, 0, 4)) if p)
        fn = card.line("FN")
        extra = fn.text.removeprefix(" ".join(p for p in old_name if p)) if fn and any(old_name) and fn.text.startswith(" ".join(p for p in old_name if p)) else ""
        put_value(card, "FN", safe(name + extra))
    if "company" in new:
        rest = pieces(card.line("ORG").value)[1:] if card.line("ORG") else []
        put_value(card, "ORG", ";".join([safe(new["company"]), *rest]) if new["company"].strip() or any(rest) else "")
    for k, name in (("job", "TITLE"), ("notes", "NOTE")):
        if k in new:
            for more in card.lines(name)[1:]:
                card.inside.remove(more)
            put_value(card, name, safe(new[k]) if new[k].strip() else "")
    if "birthday" in new:
        card.drop("BDAY")
        if new["birthday"]:
            y, m, d = new["birthday"]
            try:
                date(y or 2000, m, d)
            except ValueError:
                raise ValueError("There is no such day. Check the birthday.") from None
            if y and not 1000 <= y <= 9999:
                raise ValueError("Write the year of the birthday with four digits.")
            four = card.line("VERSION") and card.line("VERSION").value.startswith("4")
            card.add(Line(f"BDAY:{y:04}{m:02}{d:02}" if four and y else f"BDAY:--{m:02}{d:02}" if four else f"BDAY;VALUE=date:{y:04}-{m:02}-{d:02}" if y
                          else f"BDAY;VALUE=date;X-APPLE-OMIT-YEAR={OLD}:{OLD}-{m:02}-{d:02}"))
    if not card.line("FN") or not card.line("FN").value.strip() or "company" in new and card.line("FN").text == was["company"] != "":
        card.drop("FN")
        card.put(Line("FN:" + safe(shown(card))))
    return str(card)


def put_value(card, name, value):
    line = card.line(name)
    if value:
        card.put(line.with_(value) if line else Line(f"{name}:{value}"))
    else:
        card.drop(name)


def new(fields_, uid=None):
    uid = uid or secrets.token_hex(16)
    return uid, change(f"BEGIN:VCARD\r\nVERSION:3.0\r\nPRODID:-//HomeOS//Agenda//EN\r\nUID:{uid}\r\nN:;;;;\r\nFN:\r\nEND:VCARD\r\n", fields_)


def modern(card):
    """A version 2.1 card, as many phones export them, written as 3.0."""
    out = []
    for i in card.inside:
        if isinstance(i, Part):
            continue
        params, value = i.params, i.value
        if i.name == "VERSION":
            out.append(Line("VERSION:3.0"))
            continue
        if re.search("QUOTED-PRINTABLE", params, re.I):
            code = (i.param("CHARSET") or ["utf-8"])[0]
            try:
                value = quopri.decodestring(value.encode()).decode(code, "replace")
            except LookupError:
                value = quopri.decodestring(value.encode()).decode("utf-8", "replace")
        params = re.sub(r";(?:ENCODING=)?QUOTED-PRINTABLE|;CHARSET=[^;:]*|;ENCODING=(?:8BIT|7BIT)", "", params, flags=re.I)
        params = re.sub(r";(?:ENCODING=)?BASE64|;ENCODING=B(?=;|$)", ";ENCODING=b", params, flags=re.I)
        params = re.sub(r";([A-Za-z0-9-]+)(?=;|$)", r";TYPE=\1", params)
        if i.name in ("N", "ADR", "ORG", "FN", "NOTE", "TITLE", "LABEL"):
            value = re.sub(r"(?<!\\),", r"\\,", value)
            value = re.sub(r"(?<!\\);", r"\\;", value) if i.name in ("FN", "NOTE", "TITLE", "LABEL") else value
        out.append(Line(f"{i.raw.split('.')[0] + '.' if i.group else ''}{i.name}{params}:" + value.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "")))
    return Part("VCARD", out)


def split(text):
    """A file of cards as one for each: (its UID, the card, if all of it could be read)."""
    text = re.sub(r"(?im)^([^:\r\n]*QUOTED-PRINTABLE[^:\r\n]*:(?:[^\r\n]*=\r?\n)+)", lambda m: re.sub(r"=\r?\n", "", m[1]), text)
    for card in read(text, strict=False):
        if card.name != "VCARD":
            continue
        if card.line("VERSION") and card.line("VERSION").value.strip() == "2.1":
            odd, card = card.odd, modern(card)
            card.odd = odd
        uid = card.line("UID")
        if not uid or not uid.value.strip():
            card.drop("UID")
            uid = Line("UID:" + hashlib.sha256(str(card).encode()).hexdigest()[:32])   # the same file twice is still the same person
            card.add(uid)
        if not card.line("VERSION"):
            card.inside.insert(0, Line("VERSION:3.0"))
        if not card.line("FN") or not card.line("FN").value.strip():
            card.drop("FN")
            card.add(Line("FN:" + safe(shown(card))))
        if not card.line("N") and card.line("VERSION").value.startswith("3"):
            card.add(Line(f"N:;{safe(shown(card))};;;"))
        yield uid.value, str(card), not card.odd
