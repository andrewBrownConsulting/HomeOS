"""Calendar (.ics) and contact (.vcf) files as the lines they are made of. We change only the lines we mean to, and never touch the
others, so nothing that another app wrote is lost."""
import re
import unicodedata

LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ı": "i", "ß": "ss", "æ": "ae", "œ": "oe", "ς": "σ"})
LINE = re.compile(r'(?:([\w-]+)\.)?([\w-]+)((?:;(?:"[^"]*"|[^":])*)?):(.*)', re.S)
PARAM = re.compile(r';([^=;:"]+)(?:=((?:"[^"]*"|[^;"])*))?')


class Line:
    def __init__(self, raw):
        m = LINE.fullmatch(raw)
        if not m:
            raise ValueError("not a line of a calendar or contact file")
        self.raw, self.group, self.name, self.params, self.value = raw, (m[1] or "").upper(), m[2].upper(), m[3], m[4]

    def param(self, name):
        """All values of a parameter, without quotes, such as ["CELL", "VOICE"]."""
        found = [v for k, v in PARAM.findall(self.params) if k.upper() == name]
        return [p.strip('"') for v in found for p in re.findall(r'"[^"]*"|[^,]+', v)]

    def with_(self, value, params=None):
        """The same line, group and all, with another value."""
        head = self.raw[:len(self.raw) - len(self.value) - 1]
        return Line((head if params is None else head[:len(head) - len(self.params)] + params) + ":" + value)

    @property
    def text(self):
        return plain(self.value)


class Part:
    """What is between BEGIN and END: lines, and further parts, in their order."""
    def __init__(self, name, inside=()):
        self.name, self.inside, self.odd = name.upper(), list(inside), False

    def lines(self, *names):
        return [i for i in self.inside if isinstance(i, Line) and (not names or i.name in names)]

    def line(self, name):
        return next(iter(self.lines(name)), None)

    def parts(self, *names):
        return [i for i in self.inside if isinstance(i, Part) and i.name in names]

    def drop(self, *names):
        self.inside = [i for i in self.inside if i.name not in names]

    def put(self, *lines):
        """Each takes the place of the first line of its name, or goes after the last line."""
        for new in lines:
            old = self.line(new.name)
            if old:
                self.inside[self.inside.index(old)] = new
            else:
                self.add(new)

    def add(self, new):
        at = next((n for n, i in enumerate(self.inside) if isinstance(i, Part)), len(self.inside)) if isinstance(new, Line) else len(self.inside)
        self.inside.insert(at, new)

    def __str__(self):
        return f"BEGIN:{self.name}\r\n" + "".join(str(i) if isinstance(i, Part) else fold(i.raw) for i in self.inside) + f"END:{self.name}\r\n"


def read(text, strict=True):
    """Every whole part in a file. If not strict, a line that is none is left out, and the parts it was in are marked as odd."""
    found, open_ = [], []
    for raw in re.sub(r"\r?\n[ \t]", "", text.replace("\r\n", "\n").replace("\r", "\n")).split("\n"):
        if not raw.strip():
            continue
        try:
            line = Line(raw)
        except ValueError:
            if strict:
                raise
            for part in open_:
                part.odd = True
            continue
        if line.name == "BEGIN":
            open_.append(Part(line.value.strip()))
        elif line.name == "END":
            if not open_ or open_[-1].name != line.value.strip().upper():
                raise ValueError("BEGIN and END don't match")
            done = open_.pop()
            (open_[-1].inside if open_ else found).append(done)
        elif open_:
            open_[-1].inside.append(line)
        elif strict:
            raise ValueError("a line outside BEGIN and END")
    if open_:
        raise ValueError("cut short")
    return found


def one(text, name):
    found = read(text)
    if len(found) != 1 or found[0].name != name:
        raise ValueError("not one " + name)
    return found[0]


def fold(raw):
    """Lines are at most 75 bytes, and never cut inside a letter."""
    out, now = [], b""
    for c in raw:
        c = c.encode()
        if len(now) + len(c) > 74:
            out.append(now)
            now = b""
        now += c
    return b"\r\n ".join([*out, now]).decode() + "\r\n"


def plain(value):
    return re.sub(r"\\(.)", lambda m: "\n" if m[1] in "nN" else m[1], value, flags=re.S)


def simple(*texts):
    """Texts as the search compares them, each on its own line: Zoë is found with zoe. The page does the same in its plain()."""
    text = "\n".join(" ".join(t.split()) for t in texts)
    if text.isascii():
        return text.lower()
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c)[0] != "M").lower().translate(LETTERS)


def safe(text):
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(text).replace("\r\n", "\n"))
    return re.sub(r"([\\,;])", r"\\\1", text).replace("\n", "\\n")


def pieces(value, by=";"):
    """The fields of a value such as N or ADR, still written as they were."""
    return re.findall(rf"(?:^|{by})((?:\\.|[^\\{by}])*)", value, re.S)


def quoted(param):
    param = re.sub(r'["\x00-\x1f\x7f]', "", param)
    return f'"{param}"' if re.search("[:;,]", param) else param
