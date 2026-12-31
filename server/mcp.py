"""What an app lets an assistant do, over the Model Context Protocol (2026-07-28, without sessions or streams). Every app has its own copy of this file:
change server/mcp.py, then run server/mcp.sh. An app calls answer() for POST /mcp, after its own checks of the address and the X-HomeOS header.

A tool that changes something returns a Change: a sentence for the person, and what to do. The first call only asks. It is done when the same call comes
back with a yes to that same sentence, within ten minutes, once."""
import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit

VERSION, META = "2026-07-28", "io.modelcontextprotocol/"
SECRET, USED, LOCK = os.urandom(32), {}, threading.Lock()
UNSEEN = re.compile("[\u034f\u115f\u1160\u2800\u3164\ufe00-\ufe0d\uffa0\U000e0100-\U000e01ef\x7f-\x9f]")
JOINS = re.compile("[\u200c\u200d](?<=[\u0600-\u1fff\u20e3\u2190-\U0010ffff].)(?=[\u0600-\u1fff\u2190-\ufdff\ufe10-\U0010ffff])|[\ufe0e\ufe0f](?<=[\xa9\xae\u2010-\u2060\u2100-\ufdff\ufe10-\U0010ffff].)|\ufe0f(?=\u20e3)")   # where emoji and some scripts need them
KINDS = {"string": str, "integer": int, "boolean": bool, "array": list}


class Wrong(Exception):
    """The assistant gets this sentence, and can try something else."""


class Change:
    def __init__(self, says, do):
        self.says, self.do = plain(says), do


class Broken(Exception):
    """A status code, the protocol's own code, a sentence, and more about it."""


def text(about, **more):
    return {"type": "string", "description": about, "maxLength": 300, **more}


def number(about, **more):
    return {"type": "integer", "description": about, **more}


def flag(about):
    return {"type": "boolean", "description": about}


def texts(about, most=50):
    return {"type": "array", "description": about, "items": {"type": "string", "maxLength": 300}, "maxItems": most}


def tool(name, title, about, run, needs=None, takes=None, changes=False):
    """needs and takes are the fields it must and may get. run gets them by name."""
    needs, takes = needs or {}, takes or {}
    return {"run": run, "changes": changes, "shown": {"name": name, "title": title, "description": about, "annotations": {"readOnlyHint": not changes, "destructiveHint": False, "openWorldHint": False},
                                "inputSchema": {"type": "object", "additionalProperties": False, "properties": {**needs, **takes}, "required": list(needs)}}}


def linked(base, found):
    """What GET api/find or api/new gives, as an assistant needs it: with whole addresses, days in words, and no pictures."""
    return [{"title": i["title"], "kind": i.get("kind", ""), "from": i["from"], **({"when": time.strftime("%Y-%m-%d", time.localtime(i["at"]))} if i.get("at") else {}), "open": f"{base}/{i['open']}"} for i in found]


def checked(shape, given):
    if type(given) is not dict:
        raise Wrong("The arguments must be an object.")
    if missing := [k for k in shape["required"] if k not in given]:
        raise Wrong(f"Missing: {', '.join(missing)}.")
    for name, value in given.items():
        if not (of := shape["properties"].get(name)):
            raise Wrong(f"There is no {name[:40]!r} here.")
        if type(value) is not KINDS[of["type"]]:
            raise Wrong(f"{name} must be of type {of['type']}.")
        for v in value if type(value) is list else [value]:
            if type(value) is list and type(v) is not str:
                raise Wrong(f"{name} must hold only strings.")
            if type(v) is str and (len(v) > of.get("items", of).get("maxLength", 300) or plain(v) != v or any(0xD800 <= ord(c) < 0xE000 or c < " " and c not in "\n\t" for c in v)):
                raise Wrong(f"{name} is too long, or has characters that can't be used.")
        if type(value) is list and not 0 < len(value) <= of["maxItems"]:
            raise Wrong(f"{name} must have 1 to {of['maxItems']} entries.")
        if "enum" in of and value not in of["enum"]:
            raise Wrong(f"{name} must be one of: {', '.join(of['enum'])}.")
        if type(value) is int and not of.get("minimum", -10**9) <= value <= of.get("maximum", 10**9):
            raise Wrong(f"{name} is out of range.")
    return given


def plain(says):
    """Without what can't be seen or turns the reading direction: the sentence must show what will really happen. It leaves what joins emoji."""
    says = "".join(c for c in says if not UNSEEN.match(c) and (unicodedata.category(c) != "Cf" or c in "\u200c\u200d"))
    good = {m.start() for m in JOINS.finditer(says)}
    return "".join(c for n, c in enumerate(says) if c not in "\u200c\u200d\ufe0e\ufe0f" or n in good)


def signed(what, until, once):
    return hmac.new(SECRET, json.dumps([what, until, once]).encode(), hashlib.sha256).hexdigest()


def asking(what, says):
    until, once = int(time.time()) + 600, os.urandom(9).hex()
    return {"resultType": "input_required", "requestState": f"{until}.{once}.{signed(what, until, once)}",
            "inputRequests": {"yes": {"method": "elicitation/create", "params": {"mode": "form", "message": says, "requestedSchema": {"type": "object", "properties": {}}}}}}


def agreed(what, params):
    """Whether this is a yes to exactly this, given now, and not used before."""
    try:
        until, once, seal = params["requestState"].split(".")
        good = params["inputResponses"]["yes"]["action"] == "accept" and int(until) > time.time() and hmac.compare_digest(seal, signed(what, int(until), once))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    with LOCK:
        for old in [k for k, t in USED.items() if t < time.time()]:
            del USED[old]
        if not good or once in USED:
            return False
        USED[once] = int(until)
    return True


def call(tools, params, able, wrong):
    t = next((t for t in tools if t["shown"]["name"] == params.get("name")), None)
    if not t:
        raise Broken(400, -32602, "There is no such tool")
    try:
        given = checked(t["shown"]["inputSchema"], params.get("arguments", {}))
        got = t["run"](**given)
        if t["changes"] != isinstance(got, Change):
            raise RuntimeError(f"{t['shown']['name']} doesn't do what it says")
        if t["changes"]:
            if "elicitation" not in able:
                raise Broken(400, -32021, "This changes something, so it needs a client that can ask the person first", {"requiredCapabilities": {"elicitation": {}}})
            what = [t["shown"]["name"], given, got.says]
            if not agreed(what, params):
                return asking(what, got.says)
            got = got.do()
    except (Wrong, *wrong) as e:
        return {"resultType": "complete", "isError": True, "content": [{"type": "text", "text": str(e.args[-1])}]}
    out = got if type(got) is str else json.dumps(got, ensure_ascii=False)
    return {"resultType": "complete", "isError": False, "content": [{"type": "text", "text": out if len(out) <= 24000 else out[:24000] + "\n(This was cut off here, because it is too long.)"}]}


def parsed(raw):
    """JSON from a request. Too many brackets inside each other would crash the whole app: a request's own thread has little room for them."""
    raw, depth = raw if type(raw) is str else bytes(raw).decode(), 0
    for bracket in re.findall(r"[\[\]{}]", re.sub(r'"(?:[^"\\]|\\.)*+\\?(?:"|\Z)', "", raw, flags=re.S)):
        depth += 1 if bracket in "[{" else -1
        if depth > 50:
            raise ValueError("nested too deeply")
    return json.loads(raw)


def header(headers, name):
    v = headers.get(name)
    if v and v.startswith("=?base64?") and v.endswith("?="):
        try:
            return base64.b64decode(v[9:-2], validate=True).decode()
        except ValueError:
            return None
    return v


def answer(app, tools, headers, raw, wrong=()):
    """The status and the body of the reply, which may be None. wrong are the app's own exceptions whose last argument is a sentence for people."""
    id_ = None
    try:
        if (origin := headers.get("Origin")) and urlsplit(origin).netloc.lower() != headers.get("Host", "").lower():
            raise Broken(403, -32600, "Not from this address")
        try:
            q = parsed(raw)
        except (ValueError, RecursionError):
            raise Broken(400, -32700, "That isn't JSON") from None
        if type(q) is not dict or q.get("jsonrpc") != "2.0" or type(q.get("method")) is not str or type(q.get("params", {})) is not dict:
            raise Broken(400, -32600, "That isn't a request")
        if "id" not in q:
            return 202, None
        if type(q["id"]) not in (str, int):
            raise Broken(400, -32600, "That isn't a request")
        id_, method, params = q["id"], q["method"], q.get("params", {})
        meta = params.get("_meta")
        version, able = (meta.get(META + "protocolVersion"), meta.get(META + "clientCapabilities")) if type(meta) is dict else (None, None)
        if type(version) is not str or type(able) is not dict:
            raise Broken(400, -32602, "The version or the client's capabilities are missing")
        if header(headers, "MCP-Protocol-Version") != version or header(headers, "Mcp-Method") != method or method == "tools/call" and header(headers, "Mcp-Name") != params.get("name"):
            raise Broken(400, -32020, "The headers don't match the request")
        if version != VERSION:
            raise Broken(400, -32022, "Unsupported protocol version", {"supported": [VERSION], "requested": version})
        if method == "server/discover":
            got = {"resultType": "complete", "supportedVersions": [VERSION], "capabilities": {"tools": {}}, "ttlMs": 300000, "cacheScope": "private"}
        elif method == "tools/list":
            got = {"resultType": "complete", "tools": [t["shown"] for t in tools], "ttlMs": 300000, "cacheScope": "private"}
        elif method == "tools/call":
            got = call(tools, params, able, wrong)
        else:
            raise Broken(404, -32601, "Method not found")
        got["_meta"] = {META + "serverInfo": {"name": f"homeos-{app}", "version": "1"}}
        return 200, {"jsonrpc": "2.0", "id": id_, "result": got}
    except Broken as e:
        code, number_, says, *more = e.args
        return code, {"jsonrpc": "2.0", "id": id_, "error": {"code": number_, "message": says, **({"data": more[0]} if more else {})}}
