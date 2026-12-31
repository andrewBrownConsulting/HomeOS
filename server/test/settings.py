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
refused("two apps at one address", "share one hostname", alpha(host="beta.example.com", access_tag="b" * 64))
refused("one site with two logins", "same Access", alpha(host="beta.example.com", path="/alpha"))
for path in ("alpha", "/", "/a/b", "/a.*", "/api", None):
    refused(f"the path {path!r}", "path must", alpha(path=path))
site = result(alpha(host="beta.example.com", path="/alpha", access_tag="b" * 64))
ok("one site: the app with a path comes first, and both check the login", [(r.get("path"), r["service"], r["originRequest"]["access"]["required"]) for r in json.loads(homeos.tunnel_config(site))["ingress"][:-1]],
   [("^/alpha(/|$)", "http://homeos-alpha:8000", True), (None, "http://homeos-beta:8000", True)])
refused("a wildcard hostname", "hostname", alpha(host="*.example.com"))
refused("no memory limit", "memory", lambda s: s["apps"]["alpha"].pop("memory"))
refused("a misspelt setting", "unknown", alpha(acces_tag="a" * 64))
refused("no team", "team", lambda s: s.update(team=""))
refused("an app folder without homeos.json", "Missing", alpha(folder="server"))
homeos_json = json.load(open(here + "/alpha/homeos.json"))
for given, word in ((True, None), ("yes", "claude must be"), (1, "claude must be")):
    with tempfile.TemporaryDirectory(dir=here) as d:   # an app in this folder, but for its claude
        os.mkdir(d + "/alpha"), open(d + "/alpha/compose.yaml", "w").close()
        with open(d + "/alpha/homeos.json", "w") as f:
            json.dump({**homeos_json, "claude": given}, f)
        r = result(alpha(folder="server/test/" + os.path.basename(d) + "/alpha"))
        ok(f"claude: {given!r} in homeos.json", word in r if word else [a["claude"] for a in r["apps"]], True if word else [True, False])
refused("an app called server", "can't have this name", lambda s: s["apps"].update(server=s["apps"].pop("alpha")))
refused("files outside /srv", "plain names", alpha(box={"at": "../x"}))
refused("another tunnel's credentials", "different tunnel", lambda s: s.update(tunnel=ID.replace("1", "2")))
refused("a short backup password", "20+", backup="RESTIC_REPOSITORY=x\nRESTIC_PASSWORD=short")
refused("a quoted backup password", "without quotes", backup="RESTIC_REPOSITORY=x\nRESTIC_PASSWORD='" + "x" * 24 + "'")
refused("backups inside an app's files", "share the Storage Box", backup="RESTIC_REPOSITORY=sftp:b@b:alpha\nRESTIC_PASSWORD=" + "x" * 24)


def guarded(service={}, **more):
    try:
        return homeos.guard(s["apps"][0], {"services": {"web": service}, **more})
    except homeos.Refused as e:
        return str(e)


def bind(source):
    return {"volumes": [{"type": "bind", "source": source, "target": "/x"}]}


own = {"name": "homeos-alpha_state"}
ok("an ordinary compose file is accepted", guarded({"security_opt": ["no-new-privileges:true"], **bind("/srv/alpha/books")}, volumes={"state": own}, networks={"default": {"name": "homeos-alpha_default"}}), None)
ok("and so are files from its own folder", guarded(bind(s["apps"][0]["folder"] + "/app.py")), None)
ok("and a secret from there", guarded(secrets={"k": {"file": s["apps"][0]["folder"] + "/key"}}), None)
for what, r in [(k, guarded({k: v})) for k, v in (("privileged", True), ("cap_add", ["SYS_ADMIN"]), ("devices", ["/dev/sda"]), ("device_cgroup_rules", ["b *:* rwm"]), ("gpus", [{"count": -1}]), ("volumes_from", ["container:x"]), ("security_opt", ["seccomp:unconfined"]),
                                                  ("network_mode", "host"), ("network_mode", "container:x"), ("pid", "host"), ("ipc", "host"), ("userns_mode", "host"), ("cgroup", "host"))] \
        + [(f"a mount of {p}", guarded(bind(p))) for p in ("/", "/var/run/docker.sock", "/srv/alphabet", "/srv", "/srv/alpha/../beta")] \
        + [(f"{kind} from {p}", guarded(**{kind: {"k": {"file": p}}})) for kind in ("secrets", "configs") for p in ("/root/backup-ssh/key", "/srv/alpha/../beta/x")] \
        + [("another app's network", guarded(networks={"x": {"name": "homeos-beta_default"}})), ("an external volume", guarded(volumes={"state": {**own, "external": True}})),
           ("a volume that is really a folder", guarded(volumes={"state": {**own, "driver_opts": {"device": "/"}}}))]:
    ok("refused in a compose file: " + what, isinstance(r, str), True)
if len(sys.argv) > 1:   # for test.sh, which has the real cloudflared read it
    with open(sys.argv[1], "w") as f:
        f.write(homeos.tunnel_config(s))
sys.exit(bad)
