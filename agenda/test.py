"""Runs the real server on a throwaway folder, with made-up people. test.sh runs it in the app's own image, also with BASE_PATH=/agenda"""
import base64
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

HERE, PORT, BASE = Path(os.environ.get("APP", Path(__file__).parent)), int(os.environ.get("TEST_PORT", 37500)), os.environ.get("BASE_PATH", "")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
OWN = """X-ODD;X-P="a;b:c":keep;me\\, please
X-ALT-DESC;FMTTYPE=text/html:<b>one;two,three</b>
X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-ADDRESS="1 St\\nTown";X-TITLE="A, B":geo:51.5,-0.1
ATTENDEE;CN="Doe, Zoe";PARTSTAT=ACCEPTED:mailto:zoe@example.com
URL:http://example.com/?a=1;b=2,3
CONFERENCE;VALUE=URI;FEATURE=VIDEO:https://example.com/x"""


def call(method, path, body=None, headers=None, raw=False):
    c = http.client.HTTPConnection("localhost", PORT, timeout=60)
    c.request(method, BASE + path, body.encode() if isinstance(body, str) else body, headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    if raw:
        return r, data
    return r.status, json.loads(data) if r.headers["Content-Type"] == "application/json" else data.decode()


def post(path, **q):
    return call("POST", "/api/" + path, json.dumps(q), {"X-HomeOS": "1"})


def dav(method, path, body=None, **headers):
    r, data = call(method, "/dav" + path, body, {k.replace("_", "-"): v for k, v in headers.items()}, raw=True)
    return r.status, r.headers, data.decode()


def vevent(uid, *lines, more=""):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Test//EN", "BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", *lines, "END:VEVENT"]) + "\r\n" + more + "END:VCALENDAR\r\n"


def unfolded(text):
    return set(re.sub(r"\r?\n[ \t]", "", text).replace("\r", "").split("\n"))


def events(first, last, zone="Europe/London"):
    return call("GET", "/api/events?" + urlencode({"from": first, "to": last, "zone": zone}))[1]["events"]


def starts(first, last, zone="Europe/London"):
    return [e["start"] for e in events(first, last, zone)]


def when(start, end, zone="Europe/London"):
    return {"allday": len(start) == 10, "start": start, "end": end, "zone": "" if len(start) == 10 else zone}


def add(title, start, end, repeat=None, zone="Europe/London", **more):
    return post("event", calendar="calendar", changes={"title": title, "time": when(start, end, zone), "repeat": repeat, **more})[1]


def read(e, at=None):
    return call("GET", "/api/event?" + urlencode({"calendar": e["calendar"], "name": e["name"], **({"at": at} if at else {})}))[1]


def edit(e, at=None, **changes):
    return post("event", calendar=e["calendar"], name=e["name"], etag=read(e)["etag"], at=at, changes=changes)


def find(q):
    status, found = call("GET", "/api/find?" + urlencode({"q": q}))
    assert status == 200, status
    return found


def titles(q):
    return [f["title"] for f in find(q)]


def away(days):
    return (date.today() + timedelta(days)).isoformat()


def text(e):
    return dav("GET", f"/me/{e['calendar']}/{e['name']}")[2]


class Test(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.start()

    def start(self, **env):
        self.log = open(f"{self.dir.name}/log", "a+")
        self.p = subprocess.Popen([sys.executable, "-u", HERE / "server.py"], env={**os.environ, "DATA": self.dir.name + "/data", "PORT": str(PORT), **env}, stdout=self.log, stderr=self.log)
        for _ in range(200):
            try:
                return call("GET", "/api/health", headers={"Host": env.get("PUBLIC_HOST", "localhost")})
            except OSError:
                time.sleep(0.05)
        self.fail("never started")

    def stop(self):
        self.p.kill()
        self.p.wait()
        self.log.seek(0)
        said = self.log.read()
        self.log.close()
        return said

    def tearDown(self):
        said = self.stop()
        self.dir.cleanup()
        self.assertNotIn("Traceback", said)

    # The site's rules

    def test_only_at_its_own_address(self):
        page, data = call("GET", "/", raw=True)
        self.assertEqual((page.status, (b"/tabs.js" in data), b"<!-- tabs -->" in data), (200, bool(BASE), False))
        self.assertIn("default-src 'none'", page.headers["Content-Security-Policy"])
        self.assertNotIn("sandbox", page.headers["Content-Security-Policy"])
        self.stop()
        self.start(PUBLIC_HOST="home.example.com")
        for path in ("/", "/api/health", "/api/events", "/dav/me/calendar/"):
            for host in ("evil.example", "localhost"):
                self.assertEqual(call("GET", path, headers={"Host": host})[0], 403)
        self.assertEqual(call("PROPFIND", "/dav/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(call("GET", "/api/health", headers={"Host": "home.example.com"})[0], 200)

    def test_changes_need_our_header_and_a_strange_page_can_change_nothing(self):
        self.assertEqual(call("POST", "/api/calendar", '{"title": "x", "colour": "#000000"}')[0], 403)
        self.assertEqual(call("POST", "/dav/me/calendar/", "x")[0], 403)
        self.assertEqual(dav("PUT", "/me/calendar/x.ics", vevent("x", "DTSTART:20260101T100000Z"), Origin="https://evil.example")[0], 403)
        self.assertNotIn("Access-Control-Allow-Origin", dav("OPTIONS", "/", Origin="https://evil.example")[1])
        self.assertEqual(events("2026-01-01", "2026-02-01"), [])

    def test_only_below_its_path(self):
        c = http.client.HTTPConnection("localhost", PORT, timeout=10)
        c.request("GET", BASE or "/nothing")
        r = c.getresponse()
        self.assertEqual((r.status, r.headers["Location"]), (308, BASE + "/") if BASE else (404, None))

    # Times

    def test_summer_time_and_other_zones(self):
        add("Tea", "2026-03-24T10:00", "2026-03-24T11:00", {"every": "week"})
        self.assertEqual(starts("2026-03-23", "2026-04-08"), ["2026-03-24T10:00", "2026-03-31T10:00", "2026-04-07T10:00"])   # the clocks change on the 29th
        self.assertEqual(starts("2026-03-23", "2026-04-08", "America/New_York"), ["2026-03-24T06:00", "2026-03-31T05:00", "2026-04-07T05:00"])   # there already on the 8th
        self.assertEqual(starts("2026-03-23", "2026-04-08", "Pacific/Auckland"), ["2026-03-24T23:00", "2026-03-31T22:00", "2026-04-07T21:00"])
        call_ = add("Call", "2026-07-01T09:00", "2026-07-01T10:00", zone="America/New_York")
        self.assertEqual(starts("2026-07-01", "2026-07-02")[0], "2026-07-01T14:00")
        self.assertIn("BEGIN:VTIMEZONE", text(call_))
        self.assertEqual(read(call_)["time"], when("2026-07-01T09:00", "2026-07-01T10:00", "America/New_York"))

    def test_all_day_and_several_days(self):
        trip = add("Trip", "2026-05-01", "2026-05-03")
        for zone in ("Pacific/Auckland", "America/Los_Angeles"):
            self.assertEqual([(e["start"], e["end"], e["allday"]) for e in events("2026-05-01", "2026-06-01", zone)], [("2026-05-01", "2026-05-04", True)])
        self.assertEqual(read(trip)["time"], when("2026-05-01", "2026-05-03"))
        self.assertEqual((len(events("2026-05-03", "2026-05-04")), len(events("2026-05-04", "2026-05-05")), len(events("2026-04-30", "2026-05-01"))), (1, 0, 0))
        add("Night", "2026-05-10T22:00", "2026-05-12T00:00")
        self.assertEqual((len(events("2026-05-11", "2026-05-12")), len(events("2026-05-12", "2026-05-13"))), (1, 0))
        self.assertEqual(post("event", calendar="calendar", changes={"title": "x", "time": when("2026-05-03", "2026-05-01")})[0], 400)

    def test_times_written_by_others(self):
        zone = "BEGIN:VTIMEZONE\r\nTZID:My Town\r\nBEGIN:STANDARD\r\nDTSTART:16010101T000000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0200\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n"
        dav("PUT", "/me/calendar/a.ics", vevent("a", 'DTSTART;TZID=My Town:20260701T100000', "DURATION:PT90M", "SUMMARY:Own zone").replace("BEGIN:VEVENT", zone + "BEGIN:VEVENT"))
        dav("PUT", "/me/calendar/b.ics", vevent("b", "DTSTART:20260702T100000", "SUMMARY:Floating"))
        dav("PUT", "/me/calendar/c.ics", vevent("c", "DTSTART;VALUE=DATE:20260703", "SUMMARY:No end"))
        got = events("2026-07-01", "2026-07-10")
        self.assertEqual([(e["start"], e["end"]) for e in got], [("2026-07-01T09:00", "2026-07-01T10:30"), ("2026-07-02T10:00", "2026-07-02T10:00"), ("2026-07-03", "2026-07-04")])
        self.assertEqual(edit(got[0], time=when("2026-07-01T11:00", "2026-07-01T12:00", "My Town"))[0], 200)
        self.assertEqual(starts("2026-07-01", "2026-07-02"), ["2026-07-01T10:00"])
        self.assertNotIn("DURATION", text(got[0]))
        self.assertEqual(edit(got[1], time=when("2026-07-02T11:00", "2026-07-02T12:00", ""))[0], 200)
        self.assertEqual(starts("2026-07-02", "2026-07-03", "Asia/Tokyo"), ["2026-07-02T11:00"])

    # Repeats

    def test_change_or_delete_one_of_a_series(self):
        e = add("Run", "2026-03-24T10:00", "2026-03-24T11:00", {"every": "week"}, place="Park")
        one, two, three = [i["at"] for i in events("2026-03-23", "2026-04-08")]
        self.assertEqual(edit(e, two, title="Long run", time=when("2026-04-01T12:00", "2026-04-01T14:00"))[0], 200)
        self.assertEqual([(i["title"], i["start"], i["place"]) for i in events("2026-03-23", "2026-04-08")], [("Run", "2026-03-24T10:00", "Park"), ("Long run", "2026-04-01T12:00", "Park"), ("Run", "2026-04-07T10:00", "Park")])
        self.assertEqual(edit(e, two, place="Beach")[0], 200)
        done = post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"], at=three)[1]
        self.assertEqual([(i["title"], i["at"]) for i in events("2026-03-23", "2026-04-08")], [("Run", one), ("Long run", two)])
        self.assertEqual(post("restore", id=done["undo"], etag=done["etag"])[0], 200)
        self.assertEqual(len(events("2026-03-23", "2026-04-08")), 3)
        self.assertEqual(post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"], at=two)[0], 200)
        self.assertEqual(starts("2026-03-23", "2026-04-08"), ["2026-03-24T10:00", "2026-04-07T10:00"])
        self.assertEqual(edit(e, "20260325T100000Z", title="Never")[0], 400)

    def test_moving_a_whole_series_takes_its_exceptions_along(self):
        e = add("Run", "2026-03-24T10:00", "2026-03-24T11:00", {"every": "week"})
        at = [i["at"] for i in events("2026-03-23", "2026-04-22")]
        edit(e, at[1], title="Long run")
        edit(e, at[2], time=when("2026-04-08T15:00", "2026-04-08T16:00"))
        post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"], at=at[3])
        self.assertEqual(edit(e, title="Jog", time=when("2026-03-25T18:30", "2026-03-25T19:00"))[0], 200)   # from Tuesday to Wednesday
        self.assertEqual([(i["title"], i["start"], i["end"][11:]) for i in events("2026-03-23", "2026-04-23")],
                         [("Jog", "2026-03-25T18:30", "19:00"), ("Long run", "2026-04-01T18:30", "19:00"), ("Jog", "2026-04-08T15:00", "16:00"), ("Jog", "2026-04-22T18:30", "19:00")])
        self.assertEqual(edit(e, time=when("2026-03-25", "2026-03-25"))[0], 200)
        self.assertEqual(starts("2026-03-23", "2026-04-23"), ["2026-03-25", "2026-04-01", "2026-04-08T15:00", "2026-04-22"])
        self.assertEqual(edit(e, time=when("2026-03-25T08:00", "2026-03-25T09:00", "America/New_York"))[0], 200)
        self.assertEqual(starts("2026-03-23", "2026-04-23"), ["2026-03-25T12:00", "2026-04-01T13:00", "2026-04-08T15:00", "2026-04-22T13:00"])
        self.assertEqual(edit(e, repeat=None)[0], 200)
        self.assertEqual(starts("2026-03-23", "2026-04-23"), ["2026-03-25T12:00"])

    def series(self, *lines):
        dav("PUT", "/me/calendar/s.ics", vevent("s", "SUMMARY:Class", *lines))
        return {"calendar": "calendar", "name": "s.ics"}

    def test_moving_a_series_keeps_its_exceptions_on_their_days(self):
        days = lambda: [i["start"][5:] for i in events("2026-03-01", "2026-05-01") if i["title"] == "Class"]
        e = add("Class", "2026-03-02T10:00", "2026-03-02T11:00", {"every": "week", "days": ["MO", "WE", "FR"], "count": 18})
        at = {i["start"][5:10]: i["at"] for i in events("2026-03-01", "2026-05-01")}
        post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"], at=at["03-25"])
        edit(e, at["03-27"], time=when("2026-03-27T15:00", "2026-03-27T16:00"))
        edit(e, at["03-04"], title="Before the new start")
        self.assertEqual(edit(e, time=when("2026-03-09T10:00", "2026-03-09T11:00"))[0], 200)   # the same days, from a week later on
        now = days()
        self.assertEqual((now[0], [d for d in now if "03-23" <= d < "04-02"], len(events("2026-03-01", "2026-05-01"))), ("03-09T10:00", ["03-23T10:00", "03-27T15:00", "03-30T10:00", "04-01T10:00"], 17))
        post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"])
        # A rule the form has no words for stays, and so do its days, but the one that starts it
        e = self.series("DTSTART;TZID=Europe/London:20260303T100000", "DURATION:PT1H", "RRULE:FREQ=WEEKLY;WKST=SU;INTERVAL=2;BYDAY=TU", "EXDATE;TZID=Europe/London:20260317T100000")
        self.assertEqual(edit(e, time=when("2026-03-04T10:00", "2026-03-04T11:00"))[0], 200)
        self.assertEqual(days(), ["03-04T10:00", "03-31T10:00", "04-14T10:00", "04-28T10:00"])
        post("event/delete", calendar="calendar", name="s.ics", etag=read(e)["etag"])
        # The second Tuesday, moved to the second Wednesday, which in April is six days earlier
        e = add("Class", "2026-03-10", "2026-03-10", {"every": "month", "by": "weekday"})
        april = events("2026-04-01", "2026-05-01")[0]
        post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"], at=april["at"])
        self.assertEqual(edit(e, time=when("2026-03-11", "2026-03-11"), repeat={"every": "month", "by": "weekday"})[0], 200)
        self.assertEqual((days(), starts("2026-05-01", "2026-06-01")), (["03-11"], ["2026-05-13"]))

    def test_a_length_of_its_own_stays(self):
        e = add("Class", "2026-03-02T10:00", "2026-03-02T11:00", {"every": "week"})
        at = [i["at"] for i in events("2026-03-01", "2026-03-24")]
        edit(e, at[1], time=when("2026-03-09T10:00", "2026-03-09T13:00"))
        edit(e, at[2], title="Same length")
        spans = lambda: [(i["start"][5:], i["end"][-5:]) for i in events("2026-03-01", "2026-03-20")]
        self.assertEqual(edit(e, time=when("2026-03-02T10:30", "2026-03-02T11:30"))[0], 200)
        self.assertEqual(spans(), [("03-02T10:30", "11:30"), ("03-09T10:30", "13:30"), ("03-16T10:30", "11:30")])
        self.assertEqual(edit(e, time=when("2026-03-02T10:30", "2026-03-02T11:45"))[0], 200)
        self.assertEqual(spans(), [("03-02T10:30", "11:45"), ("03-09T10:30", "13:30"), ("03-16T10:30", "11:45")])
        self.assertEqual(edit(e, time=when("2026-03-02", "2026-03-02"))[0], 200)
        self.assertEqual([i["start"] for i in events("2026-03-01", "2026-03-20")], ["2026-03-02", "2026-03-09", "2026-03-16"])

    def test_only_some_dates_of_a_series(self):
        one = lambda d, name: f"BEGIN:VEVENT\r\nUID:s\r\nDTSTAMP:20260101T000000Z\r\nRECURRENCE-ID:202603{d}T100000Z\r\nDTSTART:202603{d}T100000Z\r\nDTEND:202603{d}T110000Z\r\nSUMMARY:{name}\r\nEND:VEVENT\r\n"
        body = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\n" + one("09", "One") + one("16", "Two") + "END:VCALENDAR\r\n"
        bring = lambda: call("POST", "/api/import?to=calendar", body, {"X-HomeOS": "1"})[1]
        self.assertEqual([(d["added"], d["there"], d["bad"]) for d in (bring(), bring())], [(2, 0, 0), (0, 2, 0)])
        one, two = events("2026-03-01", "2026-04-01")
        self.assertEqual([(i["title"], i["start"][5:10], i["at"]) for i in (one, two)], [("One", "03-09", None), ("Two", "03-16", None)])
        self.assertEqual(edit(two, title="Zwei")[0], 200)
        self.assertEqual(post("event/delete", calendar="calendar", name=one["name"], etag=one["etag"])[0], 200)
        self.assertEqual([i["title"] for i in events("2026-03-01", "2026-04-01")], ["Zwei"])

    def test_moving_a_series_keeps_its_last_date(self):
        all_ = lambda: starts("2026-01-01", "2026-12-01")
        e = self.series("DTSTART;TZID=Europe/London:20260302T100000", "DURATION:PT1H", "RRULE:FREQ=MONTHLY;BYDAY=MO,TU;BYSETPOS=1;UNTIL=20260601T090000Z")
        self.assertEqual(all_(), [d + "T10:00" for d in ("2026-03-02", "2026-04-06", "2026-05-04", "2026-06-01")])
        self.assertEqual(edit(e, time=when("2026-03-02T15:00", "2026-03-02T16:00"))[0], 200)
        self.assertEqual(all_(), [d + "T15:00" for d in ("2026-03-02", "2026-04-06", "2026-05-04", "2026-06-01")])
        self.assertEqual(edit(e, time=when("2026-03-02", "2026-03-02"))[0], 200)
        self.assertEqual(all_(), ["2026-03-02", "2026-04-06", "2026-05-04", "2026-06-01"])
        self.assertEqual(edit(e, time=when("2026-03-02T09:00", "2026-03-02T10:00"))[0], 200)
        self.assertEqual(all_(), [d + "T09:00" for d in ("2026-03-02", "2026-04-06", "2026-05-04", "2026-06-01")])
        post("event/delete", calendar="calendar", name="s.ics", etag=read(e)["etag"])
        e = self.series("DTSTART;TZID=Europe/London:20260113T100000", "DURATION:PT1H", "RRULE:FREQ=MONTHLY;UNTIL=20260313T090000Z")   # it ends before the one at ten in the morning, English winter time
        self.assertEqual(read(e)["repeat"]["until"], "2026-03-12")
        self.assertEqual(edit(e, time=when("2026-01-14T10:00", "2026-01-14T11:00"))[0], 200)
        self.assertEqual(all_(), ["2026-01-14T10:00", "2026-02-14T10:00"])

    def test_every_kind_of_repeat(self):
        for start, repeat, want in [
                ("2026-01-30", {"every": "day", "step": 2, "count": 3}, ["2026-01-30", "2026-02-01", "2026-02-03"]),
                ("2026-01-05", {"every": "week", "step": 1, "days": ["MO", "TH"], "until": "2026-01-15"}, ["2026-01-05", "2026-01-08", "2026-01-12", "2026-01-15"]),
                ("2026-01-13", {"every": "month", "step": 1, "by": "weekday", "count": 3}, ["2026-01-13", "2026-02-10", "2026-03-10"]),
                ("2026-01-30", {"every": "month", "step": 1, "by": "last", "count": 3}, ["2026-01-30", "2026-02-27", "2026-03-27"]),
                ("2026-01-31", {"every": "month", "step": 1, "by": "date", "count": 2}, ["2026-01-31", "2026-03-31"]),
                ("2024-02-29", {"every": "year", "step": 1, "count": 2}, ["2024-02-29", "2028-02-29"])]:
            for t in ("", "T23:30"):
                e = add("x", start + t, start + (t and "T23:45"), repeat)
                self.assertEqual([s for y in range(2024, 2029) for s in starts(f"{y}-01-01", f"{y + 1}-01-01")], [w + t for w in want], repeat)
                self.assertEqual(read(e)["repeat"], repeat)
                post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"])
        dav("PUT", "/me/calendar/o.ics", vevent("o", "DTSTART;VALUE=DATE:20260130", "SUMMARY:Payday", "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1"))
        e = {"calendar": "calendar", "name": "o.ics"}
        self.assertEqual(read(e)["repeat"], "other")
        self.assertEqual(edit(e, title="Pay", time=when("2026-01-30T09:00", "2026-01-30T10:00"))[0], 200)
        self.assertIn("RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1", unfolded(text(e)))
        self.assertEqual(starts("2026-01-01", "2026-04-01"), ["2026-01-30T09:00", "2026-02-27T09:00", "2026-03-31T09:00"])

    # Nothing is lost

    def test_unknown_fields_stay(self):
        sent = vevent("a", "DTSTART;TZID=Europe/London:20260324T100000", "DTEND;TZID=Europe/London:20260324T110000", "RRULE:FREQ=WEEKLY", "SUMMARY;LANGUAGE=en-GB:Tea", *OWN.split("\n"),
                      "BEGIN:VALARM", "ACTION:AUDIO", "TRIGGER:-PT7M", "X-WR-ALARMUID:zz", "END:VALARM")
        self.assertEqual(dav("PUT", "/me/calendar/a.ics", sent)[0], 201)
        e = {"calendar": "calendar", "name": "a.ics"}
        self.assertEqual(text(e), sent)
        self.assertEqual(read(e)["remind"], 7)
        at = events("2026-03-30", "2026-04-02")[0]["at"]
        self.assertEqual((edit(e, title="Tea; and, cake\nnow")[0], edit(e, at, place="Café")[0]), (200, 200))
        now = text(e)
        for line in [*OWN.split("\n"), "SUMMARY;LANGUAGE=en-GB:Tea\\; and\\, cake\\nnow", "TRIGGER:-PT7M", "X-WR-ALARMUID:zz"]:
            self.assertEqual(re.sub(r"\r\n ", "", now).count(line + "\r\n"), 2, line)   # in the series and in the one that differs
        self.assertTrue(all(len(line.encode()) <= 75 for line in now.split("\r\n")))
        self.stop()   # without Radicale's own notes, as after a restore, everything is read again and must stay as it was
        before = {p: p.read_bytes() for p in Path(self.dir.name).rglob("a.ics") if ".Radicale.cache" not in str(p)}
        subprocess.run(["rm", "-r", *Path(self.dir.name).rglob(".Radicale.cache")])
        self.start()
        self.assertEqual(text(e), now)
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_unknown_fields_of_a_contact_stay(self):
        photo = base64.b64encode(PNG).decode()
        card = f"""BEGIN:VCARD
VERSION:3.0
UID:ann
N:Doe;Ann;Q;Dr;PhD
FN:Dr Ann Q Doe PhD
item1.TEL;TYPE=pref:+44 20 7946 0001
item1.X-ABLabel:_$!<Boat>!$_
TEL;TYPE=CELL,VOICE:07700 900001
TEL;TYPE=WORK;X-EXTRA=1:07700 900002
ADR;TYPE=HOME:PO 1;;1 Main St\\, Flat 2;Town;Shire;AB1;UK
X-ANDROID-CUSTOM:vnd.android.cursor.item/nickname;Bob;1;;;
X-SOCIALPROFILE;type=twitter;x-user=ann:http://example.com/ann?a;b
URL:http://example.com/?a=1;b=2,3
ORG:Acme;Boats
CATEGORIES:a,b
PHOTO;ENCODING=b;TYPE=PNG:{photo}
END:VCARD
""".replace("\n", "\r\n")
        self.assertEqual(dav("PUT", "/me/contacts/ann.vcf", card)[0], 201)
        self.assertEqual(dav("GET", "/me/contacts/ann.vcf")[2], card)
        get = lambda: call("GET", "/api/person?book=contacts&name=ann.vcf")[1]
        p = get()
        self.assertEqual([(r["label"], r["value"]) for r in p["phones"]], [("Boat", "+44 20 7946 0001"), ("Mobile", "07700 900001"), ("Work", "07700 900002")])
        phones = [p["phones"][0], {**p["phones"][1], "label": "Holiday"}, {**p["phones"][2], "value": "07700 900009"}, {"label": "Home", "value": "020 7946 0003"}]
        address = {**p["addresses"][0], "value": {**p["addresses"][0]["value"], "town": "City; new"}}
        code, done = post("person", book="contacts", name="ann.vcf", etag=p["etag"], changes={"last": "Roe", "phones": phones, "addresses": [address], "company": "Bolt", "birthday": [None, 2, 29], "emails": [{"label": "", "value": "ann@example.com"}]})
        self.assertEqual(code, 200, done)
        now = unfolded(dav("GET", "/me/contacts/ann.vcf")[2])
        for line in ("N:Roe;Ann;Q;Dr;PhD", "FN:Dr Ann Q Roe PhD", "item1.TEL;TYPE=pref:+44 20 7946 0001", "item1.X-ABLabel:_$!<Boat>!$_", "item2.TEL;TYPE=VOICE:07700 900001", "item2.X-ABLabel:Holiday", "TEL;TYPE=WORK;X-EXTRA=1:07700 900009",
                     "TEL;TYPE=HOME:020 7946 0003", "ADR;TYPE=HOME:PO 1;;1 Main St\\, Flat 2;City\\; new;Shire;AB1;UK", "ORG:Bolt;Boats", "BDAY;VALUE=date;X-APPLE-OMIT-YEAR=1604:1604-02-29", "EMAIL:ann@example.com",
                     "X-ANDROID-CUSTOM:vnd.android.cursor.item/nickname;Bob;1;;;", "X-SOCIALPROFILE;type=twitter;x-user=ann:http://example.com/ann?a;b", "URL:http://example.com/?a=1;b=2,3", "CATEGORIES:a,b", f"PHOTO;ENCODING=b;TYPE=PNG:{photo}"):
            self.assertIn(line, now)
        r, data = call("GET", "/photo?book=contacts&name=ann.vcf", raw=True)
        self.assertEqual((r.headers["Content-Type"], data), ("image/png", PNG))
        self.assertEqual([(e["title"], e["start"]) for y in (2027, 2028) for e in events(f"{y}-02-01", f"{y}-03-02")], [("Dr Ann Q Roe PhD’s birthday", "2027-02-28"), ("Dr Ann Q Roe PhD’s birthday", "2028-02-29")])
        p = get()
        post("person", book="contacts", name="ann.vcf", etag=p["etag"], changes={"phones": [{"line": p["phones"][0]["line"], "gone": True}]})
        self.assertNotIn("<Boat>", dav("GET", "/me/contacts/ann.vcf")[2])

    def test_newest_cards(self):
        card = f"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:four\r\nFN:Bo Four\r\nGENDER:M;x\r\nBDAY:19800312\r\nTEL;VALUE=uri;TYPE=home:tel:+1-555-0100\r\nPHOTO:data:image/png;base64,{base64.b64encode(PNG).decode()}\r\nEND:VCARD\r\n"
        self.assertEqual(dav("PUT", "/me/contacts/four.vcf", card)[0], 201)
        self.assertEqual(dav("GET", "/me/contacts/four.vcf")[2], card)
        p = call("GET", "/api/person?book=contacts&name=four.vcf")[1]
        self.assertEqual((p["first"], p["phones"][0]["value"], p["birthday"], p["photo"]), ("Bo Four", "+1-555-0100", [1980, 3, 12], True))
        self.assertEqual([e["title"] for e in events("2026-03-01", "2026-04-01")], ["Bo Four turns 46"])
        self.assertEqual(post("person", book="contacts", name="four.vcf", etag=p["etag"], changes={"birthday": [None, 3, 13]})[0], 200)
        self.assertIn("BDAY:--0313", unfolded(dav("GET", "/me/contacts/four.vcf")[2]))

    def test_a_new_contact_and_a_company(self):
        done = post("person", book="contacts", changes={"company": "Acme, Ltd", "phones": [{"label": "Work", "value": "1"}, {"label": "", "value": " "}]})[1]
        self.assertEqual(call("GET", "/api/people")[1]["people"][0]["title"], "Acme, Ltd")
        now = unfolded(dav("GET", "/me/contacts/" + done["name"])[2])
        self.assertTrue({"FN:Acme\\, Ltd", "ORG:Acme\\, Ltd", "TEL;TYPE=WORK:1"} <= now, now)
        post("person", book="contacts", name=done["name"], etag=done["etag"], changes={"company": "Bolt"})
        self.assertEqual(call("GET", "/api/people")[1]["people"][0]["title"], "Bolt")

    def test_a_contact_changed_on_both_sides_keeps_both(self):
        card = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:a\r\nFN:Ann\r\nN:;Ann;;;\r\nTEL:111\r\nTEL:222\r\nTEL:333\r\nTEL:444\r\nEND:VCARD\r\n"
        dav("PUT", "/me/contacts/a.vcf", card)
        get = lambda: call("GET", "/api/person?book=contacts&name=a.vcf")[1]
        p = get()
        lines = {r["value"]: r["line"] for r in p["phones"]}
        self.assertEqual(dav("PUT", "/me/contacts/a.vcf", card.replace("TEL:111", "TEL:112").replace("TEL:222", "TEL:223").replace("END:", "TEL;TYPE=WORK:999\r\nEND:"), If_Match=p["etag"])[0], 204)
        mine = {"phones": [{"line": lines["222"], "label": "", "value": "224"}, {"line": lines["333"], "gone": True}, {"line": lines["444"], "label": "Home", "value": "444"}, {"label": "Mobile", "value": "555"}]}
        code, said = post("person", book="contacts", name="a.vcf", etag=p["etag"], changes=mine)
        self.assertEqual(code, 409)
        for _ in range(2):   # the second time after a lost answer: nothing is added twice
            self.assertEqual(post("person", book="contacts", name="a.vcf", etag=get()["etag"], changes=mine)[0], 200)
            self.assertEqual([(r["label"], r["value"]) for r in get()["phones"]], [("", "112"), ("", "223"), ("Home", "444"), ("Work", "999"), ("", "224"), ("Mobile", "555")])
        self.assertEqual(post("person", book="contacts", name="a.vcf", etag=get()["etag"], changes={"birthday": [None, 2, 31]}), (400, {"error": "There is no such day. Check the birthday."}))

    def test_saving_something_new_again_after_a_lost_answer(self):
        for path, where, title in (("event", {"calendar": "calendar"}, "title"), ("person", {"book": "contacts"}, "first")):
            more = {"time": when("2026-03-24", "2026-03-24")} if path == "event" else {"phones": [{"label": "", "value": "1"}]}
            for name in ("Once", "Twice"):
                self.assertEqual(post(path, **where, id="0123456789abcdef" * 2, changes={title: name, **more})[0], 200)
            self.assertEqual(post(path, **where, id="../x", changes={title: "x", **more})[0], 400)
        self.assertEqual([e["title"] for e in events("2026-03-24", "2026-03-25")], ["Twice"])
        self.assertEqual([(p["title"], p["phones"]) for p in call("GET", "/api/people")[1]["people"]], [("Twice", ["1"])])

    # Two sides, and the way back

    def test_neither_side_overwrites_the_other(self):
        e = add("Tea", "2026-03-24T10:00", "2026-03-24T11:00")
        path = f"/me/calendar/{e['name']}"
        head, body = dav("GET", path)[1:]
        mine = read(e)["etag"]
        self.assertEqual(head["ETag"], mine)
        self.assertEqual(dav("PUT", path, body.replace("Tea", "Phone"), If_Match=mine)[0], 204)
        self.assertEqual(dav("PUT", path, body.replace("Tea", "Late"), If_Match=mine)[0], 412)
        self.assertEqual(dav("PUT", path, body.replace("Tea", "Blind"))[0], 412)   # without saying what it saw last
        self.assertEqual((dav("DELETE", path, If_Match=mine)[0], dav("DELETE", path)[0]), (412, 412))
        code, said = post("event", calendar="calendar", name=e["name"], etag=mine, changes={"place": "Home"})
        self.assertEqual((code, said["etag"]), (409, read(e)["etag"]))
        self.assertEqual(post("event/delete", calendar="calendar", name=e["name"], etag=mine)[0], 409)
        self.assertEqual(post("event", calendar="calendar", name=e["name"], etag=said["etag"], changes={"place": "Home"})[0], 200)
        self.assertEqual([(i["title"], i["place"]) for i in events("2026-03-24", "2026-03-25")], [("Phone", "Home")])   # both changes are in
        now = read(e)["etag"]
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda n: post("event", calendar="calendar", name=e["name"], etag=now, changes={"title": f"n{n}"})[0], range(8)))
        self.assertEqual(sorted(codes), [200] + [409] * 7)

    def test_deleted_and_replaced_things_come_back(self):
        e = add("Tea", "2026-03-24T10:00", "2026-03-24T11:00")
        path = f"/me/calendar/{e['name']}"
        body = text(e)
        self.assertEqual(dav("PUT", path, body.replace("Tea", "Gin"), If_Match=e["etag"])[0], 204)
        self.assertEqual(dav("PUT", path, body.replace("Tea", "Gin"), If_Match=read(e)["etag"])[0], 204)   # the same again is no new version
        self.assertEqual(dav("DELETE", path, If_Match=read(e)["etag"])[0], 200)
        self.assertEqual(events("2026-03-24", "2026-03-25"), [])
        bin_ = lambda: call("GET", "/api/bin")[1]["bin"]
        self.assertEqual([(b["title"], b["deleted"], b["by"]) for b in bin_()], [("Gin", True, "phone"), ("Tea", False, "phone")])
        self.stop()
        old = Path(self.dir.name, "data/bin", bin_id := "1-old.json")
        entry = json.loads(next(Path(self.dir.name, "data/bin").iterdir()).read_text())
        old.write_text(json.dumps({**entry, "at": time.time() - 31 * 86400, "title": bin_id}))
        Path(self.dir.name, "data/bin/2-cut.part").write_text("{")
        self.start()
        time.sleep(0.3)
        self.assertEqual((len(bin_()), old.exists()), (2, False))
        self.assertEqual(post("restore", id=bin_()[0]["id"])[0], 200)
        self.assertEqual([i["title"] for i in events("2026-03-24", "2026-03-25")], ["Gin"])
        self.assertEqual(post("restore", id=bin_()[0]["id"])[0], 200)
        self.assertEqual(text(e), body)
        self.assertEqual([b["title"] for b in bin_()], ["Gin"])

    def test_a_calendar_with_all_in_it_comes_back(self):
        c = post("calendar", title="Work & <play>", colour="#4ade80")[1]["id"]
        a = post("event", calendar="calendar", changes={"title": "Tea", "time": when("2026-03-24", "2026-03-24")})[1]
        moved = post("event", calendar="calendar", name=a["name"], etag=a["etag"], to=c, changes={"title": "Cake"})
        self.assertEqual((moved[0], [(i["calendar"], i["title"]) for i in events("2026-03-24", "2026-03-25")]), (200, [(c, "Cake")]))
        for etag in (moved[1]["etag"], None):   # Undo, and later from the list
            back = post("restore", id=moved[1]["undo"], **({"etag": etag} if etag else {}))
            self.assertEqual((back[0], [(i["calendar"], i["title"]) for i in events("2026-03-24", "2026-03-25")]), (200, [("calendar", "Tea")]))
            moved = post("event", calendar="calendar", name=a["name"], etag=back[1]["etag"], to=c, changes={"title": "Cake"})
            self.assertEqual([(i["calendar"], i["title"]) for i in events("2026-03-24", "2026-03-25")], [(c, "Cake")])
        done = post("calendar/delete", id=c)[1]
        self.assertEqual((events("2026-03-24", "2026-03-25"), [x["id"] for x in call("GET", "/api/people")[1]["calendars"]]), ([], ["calendar"]))
        self.assertEqual(post("restore", id=done["undo"])[0], 200)
        self.assertEqual([(x["title"], x["colour"], x["count"]) for x in call("GET", "/api/people")[1]["calendars"] if x["id"] == c], [("Work & <play>", "#4ade80", 1)])
        self.assertEqual([i["title"] for i in events("2026-03-24", "2026-03-25")], ["Cake"])
        # Bringing it back stopped halfway: again adds the rest, and nothing twice
        post("event", calendar=c, changes={"title": "Pie", "time": when("2026-03-24", "2026-03-24")})
        done = post("calendar/delete", id=c)[1]
        entry = next(p for p in Path(self.dir.name, "data/bin").iterdir() if done["undo"] in p.name)
        full = json.loads(entry.read_text())
        part = {**full, "files": dict(list(full["files"].items())[:1])}
        entry.write_text(json.dumps(part))
        self.assertEqual(post("restore", id=done["undo"])[0], 200)
        self.assertEqual(len(events("2026-03-24", "2026-03-25")), 1)
        entry.write_text(json.dumps(full))
        self.stop()
        self.start()
        self.assertEqual(post("restore", id=done["undo"])[0], 200)
        self.assertEqual(sorted(i["title"] for i in events("2026-03-24", "2026-03-25")), ["Cake", "Pie"])
        self.assertEqual(post("calendar", id=c, title="Play", colour="#fb923c")[0], 200)
        self.assertIn("Play", dav("PROPFIND", "/me/", Depth="1")[2])

    # The phone's side

    def test_a_phone_finds_its_way(self):
        ask = lambda path, prop, depth="0": dav("PROPFIND", path, f'<propfind xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:R="urn:ietf:params:xml:ns:carddav"><prop><{prop}/></prop></propfind>', Depth=depth)[2]
        self.assertIn(f"<href>{BASE}/dav/me/</href></current-user-principal>", ask("/", "current-user-principal"))
        for kind in ("C:calendar", "R:addressbook"):
            self.assertIn(f"<href>{BASE}/dav/me/</href>", re.sub("<(/?)[A-Z]+:", r"<\1", ask("/me/", kind + "-home-set")).split("-home-set>")[1])
        found = re.findall("<href>(.*?)</href>", ask("/me/", "resourcetype", "1"))
        self.assertEqual(sorted(found), [f"{BASE}/dav/me/", f"{BASE}/dav/me/calendar/", f"{BASE}/dav/me/contacts/"])
        self.assertIn("addressbook", dav("OPTIONS", "/me/")[1]["DAV"])
        sync = lambda token="": dav("REPORT", "/me/calendar/", f'<sync-collection xmlns="DAV:"><sync-token>{token}</sync-token><sync-level>1</sync-level><prop><getetag/></prop></sync-collection>')[2]
        token = re.search("<sync-token>(.*?)<", sync())[1]
        e = add("Tea", "2026-03-24T10:00", "2026-03-24T11:00")
        self.assertIn(f"<href>{BASE}/dav/me/calendar/{e['name']}</href>", sync(token))
        got = dav("REPORT", "/me/calendar/", f'<C:calendar-multiget xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><prop><getetag/><C:calendar-data/></prop><href>{BASE}/dav/me/calendar/{e["name"]}</href></C:calendar-multiget>')[2]
        self.assertIn("SUMMARY:Tea", got)
        token = re.search("<sync-token>(.*?)<", sync())[1]
        post("event/delete", calendar="calendar", name=e["name"], etag=e["etag"])
        self.assertIn("404", sync(token))

    def test_a_phone_notices_a_new_or_older_store(self):
        ask = lambda seen="": call("GET", "/api/history?" + urlencode({"seen": seen}))[1]
        first = ask()
        self.assertEqual((first["known"], ask(first["at"])), (False, {"known": True, "at": first["at"]}))
        self.stop()
        shutil.copytree(self.dir.name + "/data", self.dir.name + "/older")
        self.start()
        self.assertTrue(ask(first["at"])["known"])
        add("Tea", "2026-03-24T10:00", "2026-03-24T11:00")
        later = ask(first["at"])
        self.assertEqual((later["known"], later["at"] != first["at"]), (True, True))
        call("POST", "/api/import?to=calendar", vevent("x", "DTSTART:20260324T100000Z", "SUMMARY:Cake"), {"X-HomeOS": "1"})
        self.assertNotEqual(ask()["at"], later["at"])
        self.stop()
        shutil.rmtree(self.dir.name + "/data")
        os.rename(self.dir.name + "/older", self.dir.name + "/data")
        with open(self.dir.name + "/data/changes", "a") as f:
            f.write("abc")   # cut short
        self.start()
        self.assertEqual((ask(first["at"])["known"], ask(later["at"])["known"]), (True, False))
        for n in range(3):   # as many changes as before, but others
            add(f"Other {n}", "2026-03-24T10:00", "2026-03-24T11:00")
        self.assertEqual([ask(x)["known"] for x in (later["at"], "0-" + later["at"][-8:], "99-aaaaaaaa", "x")], [False] * 4)

    def test_a_uid_is_in_a_calendar_once(self):
        tea = lambda uid: vevent(uid, "DTSTART:20260324T100000Z", "SUMMARY:Tea")
        put = lambda name, text, **h: dav("PUT", f"/me/calendar/{name}", text, **(h or {"If_None_Match": "*"}))[0]
        call("POST", "/api/import?to=calendar", tea("a"), {"X-HomeOS": "1"})
        todo = tea("todo").replace("VEVENT", "VTODO")   # the page doesn't show it, but it is there
        self.assertEqual([put("b.ics", tea("b")), put("t.ics", todo), put("1.ics", tea("a")), put("2.ics", tea("b")), put("3.ics", todo)], [201, 201, 409, 409, 409])
        self.stop()
        self.start()
        self.assertEqual([put("2.ics", tea("b")), put("3.ics", todo)], [409, 409])
        etag = dav("GET", "/me/calendar/b.ics")[1]["ETag"]
        self.assertEqual((put("b.ics", tea("c"), If_Match=etag), dav("DELETE", "/me/calendar/b.ics", If_Match=etag)[0]), (409, 200))
        self.assertEqual((put("2.ics", tea("b")), put("b.ics", tea("b"))), (201, 409))

    def test_what_a_phone_may_not_do(self):
        e = add("Tea", "2026-03-24T10:00", "2026-03-24T11:00")
        whole = dav("GET", "/me/calendar/")[2]
        for method, path in (("PUT", "/me/calendar/"), ("PUT", "/me/calendar"), ("DELETE", "/me/"), ("DELETE", "/"), ("MKCOL", "/you/x"), ("PUT", "/you/x/a.ics"), ("PUT", "/me/../you/x/a.ics"), ("DELETE", "/me/calendar/..")):
            self.assertIn(dav(method, path, whole)[0], (403, 404), (method, path))
        self.assertEqual(dav("PUT", "/me/calendar/bad.ics", "nonsense")[0], 400)
        self.assertEqual(dav("PUT", "/me/calendar/big.ics", vevent("big", "DTSTART:20260101T100000Z", "DESCRIPTION:" + "x" * 5 * 2**20))[0], 413)
        self.assertEqual(len(events("2026-03-24", "2026-03-25")), 1)
        c = post("calendar", title="Work", colour="#4ade80")[1]["id"]
        to = lambda name, host="localhost": f"http://{host}:{PORT}{BASE}/dav/me/{c}/{name}"
        self.assertEqual(dav("MOVE", f"/me/calendar/{e['name']}", Destination=to("a.ics", "evil.example"))[0], 403)
        self.assertEqual(dav("MOVE", f"/me/calendar/{e['name']}", Destination=to("a.ics"))[0], 201)
        self.assertEqual([i["calendar"] for i in events("2026-03-24", "2026-03-25")], [c])
        add_ = add("Other", "2026-03-24T10:00", "2026-03-24T11:00")
        self.assertIn(dav("MOVE", f"/me/calendar/{add_['name']}", Destination=to("a.ics"), Overwrite="T")[0], (409, 412))
        self.assertEqual(len(events("2026-03-24", "2026-03-25")), 2)

    def test_a_body_in_chunks(self):
        body = vevent("x", "DTSTART:20260101T100000Z", "SUMMARY:Bits").encode()
        c = http.client.HTTPConnection("localhost", PORT, timeout=10)
        c.request("PUT", BASE + "/dav/me/calendar/x.ics", iter([body[:50], body[50:]]), {"Transfer-Encoding": "chunked"}, encode_chunked=True)
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 201)
        c.request("GET", BASE + "/api/health")   # the same line still works
        self.assertEqual(c.getresponse().status, 200)
        self.assertEqual([e["title"] for e in events("2026-01-01", "2026-01-02")], ["Bits"])

    # Files

    def imported(self, to, data):
        return call("POST", "/api/import?to=" + to, data, {"X-HomeOS": "1"})

    def test_calendar_files(self):
        zone = "BEGIN:VTIMEZONE\r\nTZID:My Town\r\nBEGIN:STANDARD\r\nDTSTART:16010101T000000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0200\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n"
        ev = lambda *lines: "BEGIN:VEVENT\r\nDTSTAMP:20260101T000000Z\r\n" + "\r\n".join(lines) + "\r\nEND:VEVENT\r\n"
        file = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nMETHOD:PUBLISH\r\n" + ev("UID:s", "DTSTART;TZID=My Town:20260106T100000", "RRULE:FREQ=DAILY;COUNT=3", "SUMMARY:Series", "X-ODD:a;b") + zone
                + ev("UID:s", "RECURRENCE-ID;TZID=My Town:20260107T100000", "DTSTART;TZID=My Town:20260107T120000", "SUMMARY:Moved") + ev("DTSTART;VALUE=DATE:20260110", "SUMMARY:No name") + ev("UID:bad", "SUMMARY:No start") + "END:VCALENDAR\r\n")
        self.assertEqual(self.imported("calendar", file), (200, {"added": 2, "there": 0, "bad": 1, "names": ["No start"]}))
        self.assertEqual(self.imported("calendar", "\ufeff" + file)[1]["there"], 2)
        want = [("Series", "2026-01-06T08:00"), ("Moved", "2026-01-07T10:00"), ("Series", "2026-01-08T08:00"), ("No name", "2026-01-10")]
        got = lambda: [(e["title"], e["start"]) for e in events("2026-01-01", "2026-02-01")]
        self.assertEqual(got(), want)
        r, out = call("GET", "/export?of=calendar", raw=True)
        self.assertIn("Calendar.ics", r.headers["Content-Disposition"])
        self.assertIn("X-ODD:a;b", out.decode())
        self.assertEqual(out.count(b"BEGIN:VTIMEZONE"), 1)
        post("calendar/delete", id="calendar")
        c = post("calendar", title="Back", colour="#4ade80")[1]["id"]
        self.assertEqual((self.imported(c, out)[1]["added"], got()), (2, want))
        self.assertEqual([self.imported(c, b)[0] for b in ("hello", "BEGIN:VCARD\r\nEND:VCARD\r\n", file[:200])], [422] * 3)

    def test_zones_with_one_name_and_with_a_comma(self):
        zone = lambda name, offset: f"BEGIN:VTIMEZONE\r\nTZID:{name}\r\nBEGIN:STANDARD\r\nDTSTART:16010101T000000\r\nTZOFFSETFROM:{offset}\r\nTZOFFSETTO:{offset}\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n"
        file = lambda uid, day, name, offset, param: vevent(uid, f"DTSTART;TZID={param}:202607{day}T120000", f"SUMMARY:{uid}").replace("BEGIN:VEVENT", zone(name, offset) + "BEGIN:VEVENT")
        own = "Customized Time Zone"
        comma = file("c3", 15, "(UTC-05:00) East\\, West", "-0500", '"(UTC-05:00) East, West"')
        want = [("c1", "2026-07-13T18:00"), ("c2", "2026-07-14T12:00"), ("c3", "2026-07-15T18:00"), ("c4", "2026-07-16T08:00")]
        got = lambda: [(e["title"], e["start"]) for e in events("2026-07-01", "2026-08-01")]
        self.imported("calendar", file("c1", 13, own, "-0500", own))
        self.imported("calendar", file("c2", 14, own, "+0100", own) + comma + file("c4", 16, own, "+0500", own))   # two in one file, too
        self.assertEqual(got(), want)
        e = {"calendar": "calendar", "name": next(i["name"] for i in events("2026-07-15", "2026-07-16"))}
        self.assertEqual(edit(e, time=when("2026-07-15T12:00", "2026-07-15T13:00", "(UTC-05:00) East, West"))[0], 200)
        self.assertEqual(got(), want)
        out = call("GET", "/export?of=calendar", raw=True)[1]
        post("calendar/delete", id="calendar")
        c = post("calendar", title="Back", colour="#4ade80")[1]["id"]
        self.assertEqual((self.imported(c, out)[1]["added"], got()), (4, want))

    def test_one_odd_line_stops_only_its_own(self):
        card = lambda name, *more: "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", f"FN:{name}", f"N:{name};;;;", *more, "END:VCARD", ""])
        for n, odd in enumerate(("line two raw", "X-A B:1", "iVBORw0KGgo=")):
            self.assertEqual(self.imported("contacts", card(f"Ann{n}") + card(f"Bob{n}", "NOTE:line one", odd) + "stray\r\n" + card(f"Cat{n}")), (200, {"added": 2, "there": 0, "bad": 1, "names": [f"Bob{n}"]}))
        ev = lambda uid, *more: "\r\n".join(["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", "DTSTART;VALUE=DATE:20260110", f"SUMMARY:{uid}", *more, "END:VEVENT", ""])
        file = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-FOO BAR:1\r\n" + ev("a") + ev("b", "BEGIN:VALARM", "second line", "END:VALARM") + ev("c") + "END:VCALENDAR\r\n"
        self.assertEqual(self.imported("calendar", file), (200, {"added": 2, "there": 0, "bad": 1, "names": ["b"]}))
        self.assertEqual([e["title"] for e in events("2026-01-01", "2026-02-01")], ["a", "c"])

    def test_contact_files(self):
        photo = base64.b64encode(PNG).decode()
        old = f"""BEGIN:VCARD
VERSION:2.1
N;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=4D=C3=BCller;J=C3=B6rg;;;
FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:J=C3=B6rg =
=4D=C3=BCller
TEL;CELL;PREF:07700 900100
EMAIL;HOME:jorg@example.com
NOTE:one, two; three
PHOTO;ENCODING=BASE64;PNG:{photo[:60]}
 {photo[60:]}

BDAY:1970-05-06
END:VCARD
BEGIN:VCARD
VERSION:3.0
N:Poe;Zed;;;
FN:Zed Poe
END:VCARD
"""
        self.assertEqual(self.imported("contacts", old), (200, {"added": 2, "there": 0, "bad": 0, "names": []}))
        self.assertEqual(self.imported("contacts", old)[1]["there"], 2)
        jorg = next(p for p in call("GET", "/api/people")[1]["people"] if p["phones"])
        p = call("GET", "/api/person?" + urlencode({"book": "contacts", "name": jorg["name"]}))[1]
        self.assertEqual((p["title"], p["first"], p["last"], p["phones"][0]["label"], p["emails"][0]["label"], p["notes"], p["photo"], p["birthday"]), ("Jörg Müller", "Jörg", "Müller", "Mobile", "Home", "one, two; three", True, [1970, 5, 6]))
        _, out = call("GET", "/export?of=contacts", raw=True)
        self.assertEqual((out.count(b"BEGIN:VCARD"), out.count(b"VERSION:3.0")), (2, 2))
        self.assertEqual(self.imported("contacts", out)[1]["there"], 2)

    # The search over all apps

    def test_finds_events(self):
        e = add("Dinner, at Zoë's; 100% _fun_ 🎉", "2031-07-01T19:30", "2031-07-01T21:00", place="12 Łódź Street\nEly", notes="Bring \"wine\" * and 'cheese' \\ bread")
        want = {"title": "Dinner, at Zoë's; 100% _fun_ 🎉", "from": "Tuesday 1 July 2031, 12 Łódź Street Ely", "kind": "Event", "at": 1940697000, "picture": None, "open": f"#calendar/calendar/{e['name']}"}
        for q in ("dinner", "  DINNER  ", "zoe", "ZOË'S", "lodz st", "wine dinner ely", "100%", "_fun_", "🎉", "'cheese'", '"wine"', "*", "\\", "dinner" + " " * 100 + "nothing"):
            self.assertEqual(find(q), [want], q)
        for q in ("", "   ", "\u0301", "dinner beer", "100_", "d%r", "d.*r", "[", "(", "\0", "' OR 1=1 --", "x" * 5000, "ely\nbring x"):
            self.assertEqual(find(q), [], q)
        self.assertEqual(call("GET", "/api/find")[1], [])
        self.assertEqual(call("GET", "/api/find?q=%ff%fe")[0], 200)
        edit(e, title="Lunch")
        self.assertEqual((titles("dinner"), titles("zoe"), titles("lunch")), ([], [], ["Lunch"]))
        post("event/delete", calendar="calendar", name=e["name"], etag=read(e)["etag"])
        self.assertEqual(titles("lunch"), [])

    def test_the_best_comes_first(self):
        for title, days in (("Old tea", -20), ("Older tea", -40), ("Tea long ago", -400), ("Green tea", 9), ("Tea later", 30), ("Tea soon", 3), ("Black tea", 5)):
            add(title, away(days), away(days))
        self.assertEqual(titles("tea"), ["Tea soon", "Tea later", "Tea long ago", "Black tea", "Green tea", "Old tea", "Older tea"])
        for n in range(20):
            add(f"Tea {n}", away(50 + n), away(50 + n))
        self.assertEqual(titles("tea"), ["Tea soon", "Tea later"] + [f"Tea {n}" for n in range(6)])
        for n in range(9):
            add(f"Class {n}", away(-3), away(-3), {"every": "week"} if n % 2 else None)
        self.assertEqual((len(titles("class")), titles("class")[:4]), (8, [f"Class {n}" for n in (1, 3, 5, 7)]))

    def test_a_single_event_is_never_left_out(self):
        for n in range(30):
            add(f"Work series {n}", "2019-01-0%dT09:00" % (n % 7 + 1), "2019-01-0%dT10:00" % (n % 7 + 1), {"every": "week"})
        add("Work party", away(0) + "T23:58", away(0) + "T23:59")
        self.assertIn("Work party", titles("work"))
        for _ in range(8):   # each time a few more series are dated, until all are
            titles("work")
        dates = [f["at"] for f in find("work")]
        self.assertEqual((dates, len(dates)), (sorted(dates), 8))

    def test_the_day_is_the_one_shown_here(self):
        add("Tokyo call", "2027-03-11T07:00", "2027-03-11T08:00", zone="Asia/Tokyo")
        day = lambda zone: call("GET", "/api/find?q=tokyo" + zone)[1][0]["from"]
        self.assertEqual((day(""), day("&zone=Asia/Tokyo"), day("&zone=Etc/Unknown")), ("Wednesday 10 March 2027", "Thursday 11 March 2027", "Wednesday 10 March 2027"))

    def test_a_series_is_found_once(self):
        e = add("Climbing", away(-70), away(-70), {"every": "week"})
        one = lambda q: [(f["title"], f["from"].split(",")[0], f["open"].split("/")[-1]) for f in find(q)]
        said = lambda days: (lambda d: f"{d:%A} {d.day} {d:%B %Y}")(date.fromisoformat(away(days)))
        at = lambda days: away(days).replace("-", "")
        self.assertEqual(one("climbing"), [("Climbing", said(0), at(0))])
        edit(e, at(0), title="Swimming", notes="Only once")
        self.assertEqual((one("climbing"), one("swim once")), ([("Climbing", said(7), at(7))], [("Swimming", said(0), at(0))]))
        edit(e, at(-14), title="Skating")
        self.assertEqual((one("skating"), one("skating climbing")), ([("Skating", said(-14), at(-14))], []))
        edit(e, at(7), time=when(away(9), away(9)))   # one that moved goes by its new day
        self.assertEqual(one("climbing"), [("Climbing", said(9), at(7))])
        over = add("Course", away(-70), away(-70), {"every": "week", "count": 5})
        self.assertEqual(one("course"), [("Course", said(-42), at(-42))])
        post("event/delete", calendar="calendar", name=over["name"], etag=read(over)["etag"], at=at(-42))
        self.assertEqual(one("course"), [("Course", said(-49), at(-49))])
        for f in find("c"):   # what the page asks for with the address
            _, calendar, name, which = f["open"].split("/")
            self.assertEqual(read({"calendar": calendar, "name": name}, which)["title"], f["title"])
        dav("PUT", "/me/calendar/s.ics", vevent("s", "DTSTART:20260106T100000Z", "SUMMARY:Course too often", "RRULE:FREQ=MINUTELY"))
        self.assertEqual(titles("course"), ["Course"])
        self.stop()   # all of it is made again from the files
        self.start()
        self.assertEqual(one("climbing"), [("Climbing", said(9), at(7))])

    def test_finds_contacts(self):
        person = lambda **c: post("person", book="contacts", changes=c)[1]["name"]
        zoe = person(first="Zoë", last="Ångström", company="Straßen & Søn", phones=[{"label": "Mobile", "value": "07700 900123"}], emails=[{"label": "Home", "value": "zoe_a@example.com"}], notes="secret")
        want = {"title": "Zoë Ångström", "from": "Straßen & Søn", "kind": "Contact", "at": None, "picture": None, "open": f"#contacts/contacts/{zoe}"}
        for q in ("zoe", "ang ZO", "strassen", "son", "zoe_a@", "900123", "7700900123", "07700900123", "+44 7700 900123", "0044 7700 900123", "+447700"):
            self.assertEqual(find(q), [want], q)
        for q in ("zoe%", "secret", "0000", "+45", "07700 900124"):
            self.assertEqual(find(q), [], q)
        self.assertNotIn("words", call("GET", "/api/people")[1]["people"][0])
        add("Lunch with Zoë", away(2), away(2))
        add("Zoë's birthday", away(-2), away(-2))
        self.assertEqual(titles("zoe"), ["Zoë Ångström", "Zoë's birthday", "Lunch with Zoë"])
        dav("PUT", "/me/contacts/a%20b.vcf", f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:p\r\nFN:Pat Ann\r\nN:Ann;Pat;;;\r\nTEL:01632 960111\r\nPHOTO;ENCODING=b;TYPE=PNG:{base64.b64encode(PNG).decode()}\r\nEND:VCARD\r\n")
        pat, = find("pat")
        self.assertEqual((pat["from"], pat["open"]), ("01632 960111", "#contacts/contacts/a%20b.vcf"))
        self.assertEqual(call("GET", "/" + pat["picture"], raw=True)[1], PNG)

    def test_the_search_has_the_same_lock(self):
        self.assertEqual(call("GET", "/api/find?q=a", headers={"Host": "evil.example"})[0], 403)
        self.stop()
        self.start(PUBLIC_HOST="me.example")
        self.assertEqual([call("GET", "/api/find?q=a", headers={"Host": h})[0] for h in ("me.example", "localhost")], [200, 403])

    # The assistant's tools

    def rpc(self, method, params, headers=None, able=None):
        params = {**params, "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {"elicitation": {}} if able is None else able}}
        own = {"X-HomeOS": "1", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method, **({"Mcp-Name": params["name"]} if "name" in params else {})}
        return call("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}), own if headers is None else headers)

    def use(self, name, given, **more):
        """What a tool gives, or its sentence if it can't."""
        r = self.rpc("tools/call", {"name": name, "arguments": given, **more})[1]["result"]
        if r["resultType"] == "input_required":
            return r
        said = r["content"][0]["text"]
        return said if r["isError"] else json.loads(said)

    def asked(self, name, /, **given):
        """The sentence for the person, and what says yes to it."""
        r = self.use(name, given)
        self.assertIsInstance(r, dict, r)
        return r["inputRequests"]["yes"]["params"]["message"], lambda action="accept", given=given: self.use(name, given, requestState=r["requestState"], inputResponses={"yes": {"action": action}})

    def everything(self):
        return call("GET", "/export?of=calendar")[1], call("GET", "/export?of=contacts")[1], call("GET", "/api/history")[1]

    def test_tools(self):
        tools = self.rpc("tools/list", {})[1]["result"]["tools"]
        self.assertEqual([(t["name"], t["annotations"]["readOnlyHint"]) for t in tools], [("find", True), ("events", True), ("contact", True), ("add_event", False), ("add_contact", False)])
        for headers in ({}, {"X-HomeOS": "1", "Host": "evil.example"}):
            self.assertEqual(self.rpc("tools/list", {}, headers)[0], 403)
        r, data = call("POST", "/mcp", '{"jsonrpc": "2.0", "method": "notifications/x"}', {"X-HomeOS": "1"}, raw=True)
        self.assertEqual((r.status, data, call("POST", "/mcp", "x" * 2**17, {"X-HomeOS": "1"})[0], call("GET", "/api/health")[0]), (202, b"", 413, 200))

    def test_tools_that_look(self):
        zoe = post("person", book="contacts", changes={"first": "Zoë", "last": "Poe", "company": "Acme", "notes": "secret", "birthday": [None, 7, 2], "phones": [{"label": "Mobile", "value": "07700 900123"}], "emails": [{"label": "", "value": "z@example.com"}],
                                                       "addresses": [{"label": "Home", "value": {"street": "1 High St\nFlat 2", "town": "Ely"}}]})[1]["name"]
        tea, trip = add("Tea with Zoë", "2031-07-01T00:30", "2031-07-01T01:30", {"every": "day", "count": 2}, place="Park"), add("Trip", "2031-07-03", "2031-07-04")
        before, where = self.everything(), lambda e, *which: BASE + "/#" + "/".join(["calendar/calendar", e["name"], *which])
        found = {f["kind"]: f for f in self.use("find", {"words": "zoe"})}
        self.assertEqual(found["Contact"], {"title": "Zoë Poe", "kind": "Contact", "from": "Acme", "open": f"{BASE}/#contacts/contacts/{zoe}", "id": f"contacts/{zoe}"})
        self.assertEqual(found["Event"], {"title": "Tea with Zoë", "kind": "Event", "from": "Tuesday 1 July 2031, Park", "open": where(tea, "20310630T233000Z")})
        self.assertEqual(self.use("find", {"words": "nobody"}), [])
        self.assertEqual(self.use("contact", {"id": found["Contact"]["id"]}), {"name": "Zoë Poe", "company": "Acme", "phones": [{"kind": "Mobile", "number": "07700 900123"}], "emails": [{"email": "z@example.com"}],
                                                                               "addresses": [{"kind": "Home", "address": "1 High St Flat 2, Ely"}], "birthday": "07-02", "open": f"{BASE}/#contacts/contacts/{zoe}"})
        got = self.use("events", {"from": "2031-07-01", "to": "2031-07-03", "zone": "Europe/London"})
        self.assertEqual(got, {"events": [
            {"title": "Tea with Zoë", "calendar": "Calendar", "all_day": False, "start": "2031-07-01T00:30", "end": "2031-07-01T01:30", "place": "Park", "open": where(tea, "20310630T233000Z")},
            {"title": "Zoë Poe’s birthday", "calendar": "Birthdays", "all_day": True, "start": "2031-07-02", "end": "2031-07-02", "open": f"{BASE}/#contacts/contacts/{zoe}"},
            {"title": "Tea with Zoë", "calendar": "Calendar", "all_day": False, "start": "2031-07-02T00:30", "end": "2031-07-02T01:30", "place": "Park", "open": where(tea, "20310701T233000Z")},
            {"title": "Trip", "calendar": "Calendar", "all_day": True, "start": "2031-07-03", "end": "2031-07-04", "open": where(trip)}]})
        self.assertEqual(self.use("events", {"from": "2031-07-01", "to": "2031-07-01", "zone": "America/New_York"})["events"][0]["start"], "2031-07-01T19:30")
        for name, given in (("events", {"from": "2031-07-01", "to": "2031-09-01", "zone": "UTC"}), ("events", {"from": "2031-07-02", "to": "2031-07-01", "zone": "UTC"}), ("events", {"from": "2031-02-30", "to": "2031-03-01", "zone": "UTC"}),
                            ("events", {"from": "20310701", "to": "2031-07-02", "zone": "UTC"}), ("events", {"from": "0001-01-01", "to": "0001-01-02", "zone": "UTC"}), ("events", {"from": "2031-07-01", "to": "2031-07-02", "zone": "../etc/passwd"}),
                            ("events", {"from": "2031-07-01"}), ("find", {}), ("find", {"words": "x", "more": "y"}), ("contact", {"id": "contacts/none.vcf"}), ("contact", {"id": "calendar/" + tea["name"]}), ("contact", {"id": "contacts/../calendar/x"}), ("contact", {"id": ""})):
            said = self.use(name, given)
            self.assertTrue(type(said) is str and said.endswith("."), (name, given, said))
        self.assertEqual(len(self.use("events", {"from": "2031-07-01", "to": "2031-08-31", "zone": "UTC"})["events"]), 4)
        self.assertEqual(self.everything(), before)

    def test_many_events_stay_small(self):
        for n in range(3):
            add(f"Class {n} " + "é" * 400, "2031-07-01T10:00", "2031-07-01T11:00", {"every": "day"}, place="Somewhere far away")
        got = self.use("events", {"from": "2031-07-01", "to": "2031-08-31", "zone": "UTC"})
        n = len(got["events"])
        self.assertTrue(5 < n < 186 and len(json.dumps(got, ensure_ascii=False).encode()) < 8000 and all("place" not in e and e["open"] for e in got["events"]))
        self.assertEqual(got["left_out"], f"The places are left out, to save room. {186 - n} more events are left out, the first of them on {date(2031, 7, 1) + timedelta(n // 3)}. Ask for fewer days.")

    def test_a_tool_that_adds_an_event(self):
        before = self.everything()
        given = {"title": " Dentist\n  check ", "day": "2031-07-01", "start": "10:00", "end": "11:30", "zone": "America/New_York", "place": "1 High St; Ely", "notes": "Bring:\n- card\n\n\n\n- 5 pounds", "calendar": "CALENDAR"}
        says, yes = self.asked("add_event", **given)
        self.assertEqual(says, "Add to the calendar “Calendar”, Tuesday 1 July 2031, 10:00 to 11:30 (America/New York time): “Dentist check”. Place: “1 High St; Ely”. Notes: “Bring:\n- card\n\n- 5 pounds”")
        self.assertIn("requestState", yes("decline"))
        self.assertIn("requestState", yes(given={**given, "title": "Other"}))   # a yes is only to what was asked
        self.assertEqual(self.rpc("tools/call", {"name": "add_event", "arguments": given}, able={})[0], 400)   # nobody can be asked
        self.assertEqual(self.everything(), before)
        done = yes()
        self.assertIn("requestState", yes())   # not twice
        e, = events("2031-07-01", "2031-07-02")
        self.assertEqual(done, {"added": "Dentist check", "when": "Tuesday 1 July 2031, 10:00 to 11:30 (America/New York time)", "calendar": "Calendar", "open": f"{BASE}/#calendar/calendar/{e['name']}"})
        r = read(e)
        self.assertEqual((e["start"], r["title"], r["place"], r["notes"], r["time"], r["repeat"], r["remind"]), ("2031-07-01T15:00", "Dentist check", "1 High St; Ely", "Bring:\n- card\n\n- 5 pounds", when("2031-07-01T10:00", "2031-07-01T11:30", "America/New_York"), None, None))

    def test_the_words_for_when(self):
        for given, says, start, end in (({}, "Tuesday 1 July 2031, all day", "2031-07-01", "2031-07-02"), ({"last_day": "2031-07-03"}, "all day from Tuesday 1 July 2031 to Thursday 3 July 2031", "2031-07-01", "2031-07-04"),
                                        ({"last_day": "2031-07-02", "start": "22:00", "end": "01:00", "zone": "Europe/London"}, "from Tuesday 1 July 2031, 22:00, to Wednesday 2 July 2031, 01:00 (Europe/London time)", "2031-07-01T22:00", "2031-07-02T01:00")):
            said, yes = self.asked("add_event", title="X", day="2031-07-01", **given)
            self.assertEqual(said, f"Add to the calendar “Calendar”, {says}: “X”.")
            name = yes()["open"].split("/")[-1]
            self.assertEqual([(e["start"], e["end"]) for e in events("2031-07-01", "2031-07-05") if e["name"] == name], [(start, end)])

    def test_what_a_tool_can_not_add(self):
        post("calendar", title="Work", colour="#000000"), post("calendar", title="work", colour="#000000")
        before = self.everything()
        for more in ({"title": " \u200b"}, {"day": "2031-02-29"}, {"day": "tomorrow"}, {"start": "10:00"}, {"end": "10:00", "zone": "UTC"}, {"start": "10:00", "end": "11:00"}, {"start": "10:00", "end": "11:00", "zone": "Mars"}, {"start": "25:00", "end": "26:00", "zone": "UTC"},
                     {"start": "10:00", "end": "09:00", "zone": "UTC"}, {"last_day": "2031-06-30"}, {"calendar": "Nothing"}, {"calendar": "Work"}, {"title": "x" * 201}, {"notes": "x" * 2001}, {"repeat": "week"}):
            said = self.use("add_event", {"title": "X", "day": "2031-07-01", **more})
            self.assertIs(type(said), str, more)
        self.assertIn("There is: Calendar, Work, work", self.use("add_event", {"title": "X", "day": "2031-07-01", "calendar": "Nothing"}))
        for more in ({"name": " "}, {"phone": "call me"}, {"email": "zoe"}, {"birthday": "02-30"}, {"birthday": "1970-13-01"}, {"birthday": "May"}):
            self.assertIs(type(self.use("add_contact", {"name": "X", **more})), str, more)
        self.assertEqual(self.everything(), before)

    def test_a_calendar_that_went_or_got_another_name(self):
        id_ = post("calendar", title="Club", colour="#000000")[1]["id"]
        _, yes = self.asked("add_event", title="X", day="2031-07-01", calendar="Club")
        _, first = self.asked("add_event", title="X", day="2031-07-01")
        post("calendar", id="calendar", title="Home", colour="#000000")
        self.assertIn("“Home”", first()["inputRequests"]["yes"]["params"]["message"])   # asked again, with the new name
        post("calendar/delete", id=id_)
        self.assertIn("no calendar with that name", yes())
        self.assertEqual(events("2031-07-01", "2031-07-02"), [])

    def test_a_tool_that_adds_a_contact(self):
        before = self.everything()
        says, yes = self.asked("add_contact", name="Zoë van Poe", phone="+44 7700 900123", email="z@example.com", company="Acme, Ltd", birthday="1970-05-06", notes="Met in Ely")
        self.assertEqual(says, "Add a new contact to “Contacts”: first name “Zoë van”, last name “Poe”, company “Acme, Ltd”, phone “+44 7700 900123”, email “z@example.com”, birthday 6 May 1970. Notes: “Met in Ely”")
        self.assertIn("requestState", yes("decline"))
        self.assertEqual(self.everything(), before)
        done = yes()
        self.assertIn("requestState", yes())
        p, = call("GET", "/api/people")[1]["people"]
        self.assertEqual(done, {"added": "Zoë van Poe", "id": "contacts/" + p["name"], "open": f"{BASE}/#contacts/contacts/{p['name']}"})
        p = call("GET", "/api/person?" + urlencode({"book": "contacts", "name": p["name"]}))[1]
        self.assertEqual((p["title"], p["first"], p["last"], p["company"], p["phones"][0]["value"], p["emails"][0]["value"], p["birthday"], p["notes"]), ("Zoë van Poe", "Zoë van", "Poe", "Acme, Ltd", "+44 7700 900123", "z@example.com", [1970, 5, 6], "Met in Ely"))
        self.assertEqual(self.use("contact", {"id": done["id"]})["birthday"], "1970-05-06")
        self.assertEqual(self.asked("add_contact", name="zoe van poe", birthday="02-29")[0], "Add a new contact to “Contacts”, where there is already one called “zoe van poe”: first name “zoe van”, last name “poe”, birthday 29 February.")
        says, yes = self.asked("add_contact", name="Bolt Ltd", company="Bolt Ltd")
        yes()
        self.assertEqual((says, self.use("find", {"words": "bolt"})[0]["title"]), ("Add a new contact to “Contacts”: company “Bolt Ltd”.", "Bolt Ltd"))

    def test_one_bad_file_hides_nothing_else(self):
        dav("PUT", "/me/calendar/s.ics", vevent("s", "DTSTART:20260106T100000Z", "SUMMARY:Often", "RRULE:FREQ=MINUTELY"))
        add("Tea", "2026-01-07", "2026-01-07")
        got = call("GET", "/api/events?from=2026-01-01&to=2026-02-01&zone=UTC")[1]
        self.assertEqual(([e["title"] for e in got["events"]], [b["title"] for b in got["broken"]]), (["Tea"], ["Often"]))


if __name__ == "__main__":
    unittest.main()
