"""Tests for mcp.py. Run: python3 test-mcp.py"""
import json
import threading
import time
import unittest

import mcp

DONE = []


def add(title, day=""):
    if title == "bad":
        raise mcp.Wrong("Not that one.")
    if title == "own":
        raise LookupError(409, "The app says no.")
    return mcp.Change(f"Add “{title}”{' on ' + day if day else ''}?", lambda: DONE.append(title) or {"added": title})


TOOLS = [mcp.tool("look", "Look", "Looks.", lambda words, most=3: [words] * most, {"words": mcp.text("Words", maxLength=20)}, {"most": mcp.number("How many", minimum=1, maximum=9)}),
         mcp.tool("add", "Add", "Adds.", add, {"title": mcp.text("Title")}, {"day": mcp.text("Day", enum=["Mon", "Tue"])}, changes=True),
         mcp.tool("many", "Many", "Many.", lambda names: "x" * 30000, {"names": mcp.texts("Names", 2)}), mcp.tool("liar", "Liar", "Says it only reads.", lambda: mcp.Change("?", lambda: DONE.append("liar")))]
YES = {"yes": {"action": "accept", "content": {}}}


def ask(method, params=None, able=None, headers=None, version="2026-07-28", **more):
    params = {**(params or {}), "_meta": {"io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {"elicitation": {}} if able is None else able}}
    h = {"Host": "a.test", "Origin": "https://a.test", "MCP-Protocol-Version": version, "Mcp-Method": method, **({"Mcp-Name": params["name"]} if "name" in params else {}), **(headers or {})}
    return mcp.answer("test", TOOLS, h, json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params, **more}), (LookupError,))


def use(name, more=None, **given):
    code, a = ask("tools/call", {"name": name, "arguments": given, **(more or {})})
    return a["result"] if code == 200 else (code, a["error"]["code"])


said = lambda r: (r["isError"], r["content"][0]["text"])


class Mcp(unittest.TestCase):
    def setUp(self):
        DONE.clear()

    def test_what_there_is(self):
        code, a = ask("server/discover")
        self.assertEqual((code, a["id"], a["result"]["supportedVersions"], a["result"]["capabilities"], a["result"]["resultType"]), (200, 7, ["2026-07-28"], {"tools": {}}, "complete"))
        tools = ask("tools/list")[1]["result"]["tools"]
        self.assertEqual([(t["name"], t["annotations"]["readOnlyHint"]) for t in tools], [("look", True), ("add", False), ("many", True), ("liar", True)])
        self.assertEqual((tools[0]["inputSchema"]["required"], set(tools[0])), (["words"], {"name", "title", "description", "annotations", "inputSchema"}))

    def test_requests_that_break_the_rules(self):
        self.assertEqual([(c, a["error"]["code"]) for c, a in (ask("nothing"), ask("tools/list", version="2025-11-25"), ask("tools/list", headers={"Mcp-Method": "x"}), ask("tools/list", headers={"MCP-Protocol-Version": ""}), ask("tools/call", {"name": "look"}, headers={"Mcp-Name": "add"}),
                                                               ask("tools/list", headers={"Origin": "https://evil.test"}), ask("tools/call", {"name": "gone"}), ask("tools/list", jsonrpc="1"), ask("tools/list", id=None))],
                         [(404, -32601), (400, -32022), (400, -32020), (400, -32020), (400, -32020), (403, -32600), (400, -32602), (400, -32600), (400, -32600)])
        for params, code in (([], -32600), ({}, -32602), ({"_meta": 5}, -32602), ({"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}, -32602)):
            self.assertEqual(mcp.answer("test", TOOLS, {}, json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": params}))[1]["error"]["code"], code)
        for raw in ("", "{", "[]", "1", "[" * 100000, b"\xff"):
            self.assertIn(mcp.answer("test", TOOLS, {}, raw)[1]["error"]["code"], (-32700, -32600))
        self.assertEqual(mcp.answer("test", TOOLS, {}, '{"jsonrpc": "2.0", "method": "notifications/cancelled"}'), (202, None))
        self.assertEqual(ask("tools/call", {"name": "look", "arguments": {"words": "a"}}, headers={"Mcp-Name": "=?base64?bG9vaw==?="})[0], 200)

    def test_looking(self):
        self.assertEqual(said(use("look", words="é", most=2)), (False, '["é", "é"]'))
        for given in ({}, {"words": 1}, {"words": "x" * 21}, {"words": "a", "most": True}, {"words": "a", "most": 0}, {"words": "a", "extra": 1}, {"words": "\ud800"}, {"words": "a\u202eb"}, {"words": "\0"}):
            self.assertTrue(use("look", **given)["isError"], given)
        for names in ([], ["a"] * 3, [1], "a"):
            self.assertTrue(use("many", names=names)["isError"], names)
        self.assertLess(len(said(use("many", names=["a"]))[1]), 24100)

    def test_a_change_needs_a_yes_to_exactly_that(self):
        r = use("add", title="Tea")
        self.assertEqual((r["resultType"], r["inputRequests"]["yes"]["params"]["message"], DONE), ("input_required", "Add “Tea”?", []))
        state, asks_again = r["requestState"], lambda more, **given: use("add", more, **given)["resultType"] == "input_required" and not DONE
        for more in ({"requestState": state}, {"inputResponses": YES}, {"requestState": state, "inputResponses": {"yes": {"action": "decline"}}}, {"requestState": state + "0", "inputResponses": YES}, {"requestState": "1.2", "inputResponses": YES}, {"requestState": 5, "inputResponses": YES}, {"requestState": state, "inputResponses": []}):
            self.assertTrue(asks_again(more, title="Tea"), more)
        yes = {"requestState": state, "inputResponses": YES}
        self.assertTrue(asks_again(yes, title="Coffee") and asks_again(yes, title="Tea", day="Mon"))
        self.assertEqual((said(use("add", yes, title="Tea")), DONE), ((False, '{"added": "Tea"}'), ["Tea"]))
        self.assertEqual((use("add", yes, title="Tea")["resultType"], DONE), ("input_required", ["Tea"]))   # a yes counts once
        until, once = int(time.time()) - 1, "aa"
        old = {"requestState": f"{until}.{once}.{mcp.signed(['add', {'title': 'Tea'}, 'Add “Tea”?'], until, once)}", "inputResponses": YES}
        self.assertEqual((use("add", old, title="Tea")["resultType"], DONE), ("input_required", ["Tea"]))
        code, a = ask("tools/call", {"name": "add", "arguments": {"title": "Tea"}}, able={})
        self.assertEqual((code, a["error"]["code"], a["error"]["data"], DONE), (400, -32021, {"requiredCapabilities": {"elicitation": {}}}, ["Tea"]))

    def test_deep_brackets(self):
        got = []
        def deep(raw):   # as in an app, where each request has a thread with a small stack
            t = threading.Thread(target=lambda: got.append(mcp.answer("app", TOOLS, {}, raw)[0]))
            t.start()
            t.join()
        for raw in (b"[" * 65000, b'{"a":' * 13000, b'"\\"' * 20000 + b"[" * 5000, b'"' + b'\\"' * 30000, ("[" * 9000).encode("utf-16")):
            deep(raw)
        self.assertEqual((got, mcp.parsed(b'{"a": "[[[\\"' + b"[" * 99 + b'", "b": [1]}')["b"]), ([400] * 5, [1]))

    def test_nothing_hidden_in_the_question(self):
        for hidden in ("a\U000e0101b", "a\u3164b", "a\u2800b", "a\u034fb", "a\u200db@x.org", "0\u200c7", "a\x85b", "a\ufe0fb", "👩\u200d\u200d💻", "👩\u200d"):
            self.assertNotEqual(mcp.plain(hidden), hidden, ascii(hidden))
        for fine in ("👩\u200d💻", "❤\ufe0f\u200d🔥", "1\ufe0f\u20e3", "نامه\u200cها", "क्\u200dष", "Zoë 🎉 ☎\ufe0f", "👨\u200d👩\u200d👧", "€5 – “ok”…"):
            self.assertEqual(mcp.plain(fine), fine, ascii(fine))
        self.assertEqual((mcp.Change("a\u202e\u200bb 👩\u200d💻", None).says, use("look", words="👩\u200d💻")["isError"]), ("ab 👩\u200d💻", False))

    def test_sentences_for_the_assistant(self):
        self.assertEqual((said(use("add", title="bad")), said(use("add", title="own"))), ((True, "Not that one."), (True, "The app says no.")))
        with self.assertRaises(RuntimeError):
            use("liar")
        self.assertEqual(DONE, [])


if __name__ == "__main__":
    unittest.main()
