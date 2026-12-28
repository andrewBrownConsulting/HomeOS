#!/usr/bin/env python3
"""The rules for settings, checked without Docker: what must be refused, and what the tunnel is told."""
import copy
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("homeos", here + "/../homeos")
homeos = importlib.util.module_from_spec(importlib.util.spec_from_loader("homeos", loader))
loader.exec_module(homeos)
ID, bad = "11111111-2222-4333-8444-555555555555", 0
GOOD = {"tunnel": ID, "team": "team", "box": "box@box.invalid", "apps": {
    n: {"host": n + ".example.com", "access_tag": c * 64, "memory": "200M", "folder": "server/test/" + n} for n, c in (("alpha", "a"), ("beta", "b"))}}


def ok(what, got, want):
    global bad
    print("PASS" if got == want else "FAIL", what, "" if got == want else f": got {got!r}, want {want!r}")
    bad |= got != want


def result(change=lambda s: None, backup="RESTIC_REPOSITORY=sftp:box@box.invalid:backups\nRESTIC_PASSWORD=" + "x" * 24):
    s = copy.deepcopy(GOOD)
    change(s)
    with tempfile.TemporaryDirectory() as homeos.PRIVATE:
        for name, text in (("settings.json", json.dumps(s)), ("credentials.json", json.dumps({"TunnelID": ID})), ("backup.env", backup)):
            with open(f"{homeos.PRIVATE}/{name}", "w") as f:
                f.write(text)
        try:
            return homeos.check()
        except homeos.Refused as e:
            return str(e)


def refused(what, word, change=lambda s: None, **more):
    r = result(change, **more)
    ok("refused: " + what, r if not isinstance(r, str) or word not in r else word, word)


def alpha(**change):
    return lambda s: s["apps"]["alpha"].update(change)


s = result()
ok("good settings are accepted", isinstance(s, dict), True)
rules = json.loads(homeos.tunnel_config(s))["ingress"]
ok("every hostname checks the login, with its own tag", [(r["hostname"], r["originRequest"]["access"]) for r in rules[:-1]],
   [(f"{n}.example.com", {"required": True, "teamName": "team", "audTag": [c * 64]}) for n, c in (("alpha", "a"), ("beta", "b"))])
ok("anything else gets 404", rules[-1], {"service": "http_status:404"})
refused("an app with no login tag", "REFUSED", lambda s: s["apps"]["alpha"].pop("access_tag"))
for tag in ("", None, "ACCESS_APP_AUD", ["a" * 64], "a" * 63, "a" * 64 + "\n"):
    refused(f"the login tag {str(tag)[:20]!r}", "REFUSED", alpha(access_tag=tag))
refused("a login tag used twice", "share one Access", alpha(access_tag="b" * 64))
refused("a hostname used twice", "share one hostname", alpha(host="beta.example.com"))
refused("a wildcard hostname", "hostname", alpha(host="*.example.com"))
refused("no memory limit", "memory", lambda s: s["apps"]["alpha"].pop("memory"))
refused("a misspelt setting", "unknown", alpha(acces_tag="a" * 64))
refused("no team", "team", lambda s: s.update(team=""))
refused("an app folder without homeos.json", "Missing", alpha(folder="server"))
refused("files outside /srv", "plain names", alpha(box={"at": "../x"}))
refused("another tunnel's credentials", "different tunnel", lambda s: s.update(tunnel=ID.replace("1", "2")))
refused("a short backup password", "20+", backup="RESTIC_REPOSITORY=x\nRESTIC_PASSWORD=short")
refused("a quoted backup password", "without quotes", backup="RESTIC_REPOSITORY=x\nRESTIC_PASSWORD='" + "x" * 24 + "'")
refused("backups inside an app's files", "share the Storage Box", backup="RESTIC_REPOSITORY=sftp:b@b:alpha\nRESTIC_PASSWORD=" + "x" * 24)
if len(sys.argv) > 1:   # for test.sh, which has the real cloudflared read it
    with open(sys.argv[1], "w") as f:
        f.write(homeos.tunnel_config(s))
sys.exit(bad)
