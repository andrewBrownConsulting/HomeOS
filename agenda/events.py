"""Reads and changes one calendar file: an event, with all its repeats and the ones that differ."""
import hashlib
import re
import secrets
import threading
from bisect import bisect
from datetime import date, datetime, timedelta, timezone
from itertools import islice, takewhile
from zoneinfo import ZoneInfo, available_timezones

import icalendar
import recurring_ical_events
from dateutil.rrule import rrulestr
from icalendar.timezone import tzp
from lines import Line, Part, fold, one, plain, quoted, read, safe, simple

UTC, DAY = timezone.utc, timedelta(days=1)
DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
HEAD = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//HomeOS//Agenda//EN\r\n"
TEXTS = {"title": "SUMMARY", "place": "LOCATION", "notes": "DESCRIPTION"}
ZONES = available_timezones()
READING = threading.RLock()


def parsed(text):
    """The file as icalendar reads it. That remembers a time zone by its name for all later files, but Outlook gives many the same name."""
    with READING:
        tzp.use_default()   # forgets them
        return icalendar.Calendar.from_ical(text)


def key(t):
    """One name for one moment, however it is written: which of a series is meant."""
    if not isinstance(t, datetime):
        return t.strftime("%Y%m%d")
    return t.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ") if t.tzinfo else t.strftime("%Y%m%dT%H%M%S")


def unkey(text):
    if not re.fullmatch(r"\d{8}(T\d{6}Z?)?", text):
        raise ValueError("bad moment")
    if len(text) == 8:
        return datetime.strptime(text, "%Y%m%d").date()
    t = datetime.strptime(text[:15], "%Y%m%dT%H%M%S")
    return t.replace(tzinfo=UTC) if text.endswith("Z") else t


def wall(t):
    """What the clock on the wall there shows. A whole day starts at midnight."""
    return t.replace(tzinfo=None) if isinstance(t, datetime) else datetime(t.year, t.month, t.day)


def iso(t, zone=None):
    if not isinstance(t, datetime):
        return t.isoformat()
    return (t.astimezone(zone) if zone and t.tzinfo else t).strftime("%Y-%m-%dT%H:%M")


def ends(ev):
    """When an event ends. Without an end, a day event lasts that day, and one with a time no time at all."""
    start = ev["DTSTART"].dt
    if "DTEND" in ev:
        end = ev["DTEND"].dt
        if isinstance(end, datetime) == isinstance(start, datetime):
            return end
    if "DURATION" in ev:
        return start + ev["DURATION"].dt
    return start if isinstance(start, datetime) else start + DAY


def between(text, first, last, zone):
    """Every time it happens from the first day up to the last, in the clock of that zone."""
    if re.search(r"^RRULE.*FREQ=(SECOND|MINUTE)LY", text, re.M | re.I):
        raise ValueError("repeats too often to show")
    cal = parsed(text)
    series = {str(e["UID"]) for e in cal.walk("VEVENT") if any(k in e for k in ("RRULE", "RDATE"))}
    found = []
    for ev in recurring_ical_events.of(cal).between(first - DAY, last + DAY):
        start, end = ev["DTSTART"].dt, ends(ev)
        a, b = (iso(t, zone) for t in (start, end))
        if a >= last.isoformat() or b < first.isoformat() or a < b and b in (first.isoformat(), first.isoformat() + "T00:00"):
            continue
        repeats = str(ev["UID"]) in series
        found.append({"title": str(ev.get("SUMMARY", "")), "place": str(ev.get("LOCATION", "")), "allday": not isinstance(start, datetime), "start": a, "end": max(a, b),
                      "at": key(ev["RECURRENCE-ID"].dt) if repeats and "RECURRENCE-ID" in ev else key(start) if repeats else None, "off": str(ev.get("STATUS", "")).upper() == "CANCELLED"})
    return found


# For the search. The event itself comes first, then the ones of its series that have a version of their own.

def words(text):
    """What it is found by, as one text for each version. Of very long notes only the start, as all of this stays in memory."""
    own = sorted(one(text, "VCALENDAR").parts("VEVENT"), key=lambda e: bool(e.line("RECURRENCE-ID")))
    return [simple(*(plain(e.line(n).value[:4000])[:2000] if e.line(n) else "" for n in TEXTS.values())) for e in own], bool(own[0].lines("RRULE", "RDATE"))


def nearest(text, versions, now, last):
    """When it is next, or was last, and what it is called then. Of a series only the times with one of those versions count, and it is
    over at the time last. None if it never happens."""
    if re.search(r"^RRULE.*FREQ=(SECOND|MINUTE)LY", text, re.M | re.I):
        return None
    cal = parsed(text)
    own = sorted(cal.walk("VEVENT"), key=lambda e: "RECURRENCE-ID" in e)
    series = any(k in own[0] for k in ("RRULE", "RDATE"))
    at = lambda e: key(e["RECURRENCE-ID" if "RECURRENCE-ID" in e else "DTSTART"].dt)
    differ, moment = {at(e) for e in own[1:]}, lambda t: (t if isinstance(t, datetime) and t.tzinfo else wall(t).replace(tzinfo=UTC)).timestamp()
    found = [own[n] for n in versions if n or not series]
    if series and 0 in versions:
        plain_ones, query = lambda some: [e for e in some if at(e) not in differ], recurring_ical_events.of(cal)
        ahead = plain_ones(islice(query.after(datetime.fromtimestamp(now, UTC)), 50))[:1] if last > now else []
        for days in () if ahead else (2, 40, 800, 8000):   # back from its end, which can have been deleted
            if ahead := plain_ones(query.between(*(datetime.fromtimestamp(min(last, now), UTC) + n * DAY for n in (-days, 1)))):
                break
        found += ahead
    found = [{"title": str(e.get("SUMMARY", "")), "place": str(e.get("LOCATION", "")), "at": at(e) if series else None, "day": wall(e["DTSTART"].dt).date(), "zoned": bool(getattr(e["DTSTART"].dt, "tzinfo", None)),
              "start": moment(e["DTSTART"].dt), "end": moment(ends(e))} for e in found]
    return min((e for e in found if e["end"] >= now), key=lambda e: e["start"], default=None) or max(found, key=lambda e: e["start"], default=None)


# Repeats. What the form can show: {"every": "day|week|month|year", "step": 1, "days": ["MO"], "by": "date|weekday|last", "count": 5, "until": "2026-05-01"}
def rule_read(value, start):
    """The rule in the form's words, or "other" for one it has no words for. That one is then left as it is."""
    try:
        return rule_words(value, start)
    except ValueError:
        return "other"


def rule_words(value, start):
    r = dict(p.upper().split("=", 1) for p in value.split(";") if "=" in p)
    every = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}.get(r.pop("FREQ", ""))
    out, days = {"every": every, "step": int(r.pop("INTERVAL", 1))}, r.pop("BYDAY", None)
    if "COUNT" in r:
        out["count"] = int(r.pop("COUNT"))
    if "UNTIL" in r:
        until = unkey(r.pop("UNTIL"))
        if isinstance(until, datetime) and isinstance(start, datetime):
            until = until.astimezone(start.tzinfo) if until.tzinfo and start.tzinfo else until
            until -= DAY if until.time() < start.time() else 0 * DAY   # it ends before that day's one
        out["until"] = until.isoformat()[:10]
    if r.pop("WKST", "MO") != "MO" and out["step"] > 1:
        return "other"
    if every == "week":
        out["days"] = days.split(",") if days else [DAYS[start.weekday()]]
        days = None
        if not set(out["days"]) <= set(DAYS):
            return "other"
    if every == "month":
        nth = (start.day - 1) // 7 + 1
        by = {None: "date", f"{nth}{DAYS[start.weekday()]}": "weekday", f"-1{DAYS[start.weekday()]}": "last"}.get(days)
        if not by or by == "last" and (start + 7 * DAY).month == start.month:
            return "other"
        out["by"], days = by, None
    if every in ("month", "year") and r.get("BYMONTHDAY") == str(start.day) and ("by" not in out or out["by"] == "date") and (every == "month" or "BYMONTH" in r):
        del r["BYMONTHDAY"]
    if every == "year" and r.get("BYMONTH") == str(start.month):
        del r["BYMONTH"]
    return "other" if r or days or not every else out


def rule_write(r, start):
    step, every = int(r.get("step") or 1), r["every"]
    if not 1 <= step <= 999:
        raise ValueError("bad step")
    out = ["FREQ=" + {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}[every]] + ([f"INTERVAL={step}"] if step > 1 else [])
    if every == "week":
        days = [d for d in DAYS if d in r.get("days", ())] or [DAYS[start.weekday()]]
        out.append("BYDAY=" + ",".join(days))
    if every == "month" and r.get("by") in ("weekday", "last"):
        out.append(f"BYDAY={-1 if r['by'] == 'last' else (start.day - 1) // 7 + 1}{DAYS[start.weekday()]}")
    if r.get("count"):
        out.append(f"COUNT={min(max(int(r['count']), 1), 5000)}")
    elif r.get("until"):
        last = date.fromisoformat(r["until"])
        if last < wall(start).date():
            raise ValueError("The repeats would end before the event starts.")
        if isinstance(start, datetime):   # up to the end of that day there
            until = datetime(last.year, last.month, last.day, 23, 59, 59, tzinfo=start.tzinfo)
            out.append("UNTIL=" + key(until))
        else:
            out.append("UNTIL=" + key(last))
    return ";".join(out)


# When the start of a series moves

def dates(rules, start, last):
    """The days a series falls on, up to a last one. Where it ends by itself doesn't count."""
    found = {start}
    for rule in rules:
        rule = rrulestr(re.sub(r"(?i)(^|;)(COUNT|UNTIL)=[^;]*", "", rule).strip(";"), dtstart=datetime(start.year, start.month, start.day), ignoretz=True)
        found.update(t.date() for t in islice(takewhile(lambda t: t.date() <= last, rule), 20000))
    return sorted(found)


def followed(old, start, new, first, last):
    """Where the days of a series go when its start and maybe its rule change: a function from a day to its new one. Every Tuesday moved to a
    Wednesday moves each by a day, but Monday, Wednesday and Friday from a week later on are still the same days."""
    by = (first - start).days
    if not old or not new or re.search("FREQ=(SECOND|MINUTE|HOUR)LY", ";".join(old + new), re.I):
        return lambda day: day + by * DAY
    last = max(last, start, first) + 5 * 366 * DAY
    was, now = dates(old, start, last), dates(new, first, last)
    near = lambda days, day: days[max(bisect(days, day) - 7, 0):bisect(days, day) + 7]
    tries = {0, by} | {(n - o).days for n in now[:12] for o in near(was, n)} | {(n - o).days for o in was[:12] for n in near(now, o)}
    there = set(was)

    def fits(move):
        """How many of the new days are an old one that moved by so many."""
        days = [d - move * DAY for d in now if was[0] <= d - move * DAY <= was[-1]][:60]
        return sum(d in there for d in days) / len(days) if days else 0
    best = {m: fits(m) for m in tries}
    best = [m for m in tries if best[m] > max(best.values()) - 0.1]   # the start itself can be on a day of its own
    same = (len(was) < 2 or first < was[1]) and (len(now) < 2 or start < now[1])   # the first one is still the first one
    move = by if same and by in best else min(best, key=lambda m: (abs(m), m))
    after = set(now)

    def to(day):
        new_day = day + move * DAY
        if same and day == start:
            return first
        if new_day not in after:   # such as the second Tuesday to the second Wednesday, which can also be six days earlier
            close = [d for d in near(now, new_day) if abs((d - new_day).days) <= 7 and d - move * DAY not in there]
            return min(close, key=lambda d: abs(d - new_day), default=new_day)
        return new_day
    return to


# Reminders: minutes before the start, None, or "other" for anything the form has no words for
def alarm_read(ev):
    alarms = ev.parts("VALARM")
    if not alarms:
        return None
    trigger = alarms[0].line("TRIGGER")
    m = trigger and re.fullmatch(r"(-?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:0+S)?)?", trigger.value)
    if len(alarms) > 1 or not m or trigger.param("RELATED") == ["END"]:
        return "other"
    w, d, h, mins = (int(n or 0) for n in m.groups()[1:])
    total = ((w * 7 + d) * 24 + h) * 60 + mins
    return total if m[1] or not total else "other"


def alarm_write(ev, minutes):
    ev.drop("VALARM")
    if minutes is not None:
        ev.add(Part("VALARM", [Line("ACTION:DISPLAY"), Line("DESCRIPTION:Reminder"), Line(f"TRIGGER:-PT{min(max(int(minutes), 0), 60 * 24 * 60)}M")]))


class Event:
    """One calendar file. The lines are for writing, and the same file read by icalendar gives the times."""
    def __init__(self, text):
        self.cal = one(text, "VCALENDAR")
        self.events = self.cal.parts("VEVENT")
        if not self.events:
            raise ValueError("not an event")
        self.times = parsed(text).walk("VEVENT")
        self.main = next((n for n, e in enumerate(self.events) if not e.line("RECURRENCE-ID")), 0)

    def __str__(self):
        return str(self.cal)

    def which(self, at):
        """The one of the series that has a version of its own, if it has."""
        return next((n for n, t in enumerate(self.times) if "RECURRENCE-ID" in t and key(t["RECURRENCE-ID"].dt) == at), None)

    def repeats(self):
        return bool(self.events[self.main].lines("RRULE", "RDATE"))

    def span(self, at=None):
        """Start, end, and the zone's name, of the event itself or of one in the series."""
        n = self.main if at is None or self.which(at) is None else self.which(at)
        t, line = self.times[n], self.events[n].line("DTSTART")
        start, end = t["DTSTART"].dt, ends(t)
        if at is not None and self.which(at) is None:
            when, long = unkey(at), wall(end) - wall(start)
            if isinstance(start, datetime) != isinstance(when, datetime):
                raise ValueError("no such moment")
            start = when.astimezone(start.tzinfo) if isinstance(start, datetime) and start.tzinfo else when
            end = start + long
        elif isinstance(start, datetime) and start.tzinfo and end.tzinfo:
            end = end.astimezone(start.tzinfo)
        return start, end, (line.param("TZID") or ["UTC" if line.value.endswith("Z") else ""])[0]

    def read(self, at=None):
        """What the page shows, and the form starts from."""
        own = self.which(at) if at else None
        ev = self.events[self.main if own is None else own]
        start, end, zone = self.span(at)
        allday, rules = not isinstance(start, datetime), self.events[self.main].lines("RRULE", "RDATE")
        repeat = None if at or not rules else rule_read(rules[0].value, start) if len(rules) == 1 and rules[0].name == "RRULE" else "other"
        return {**{k: plain(ev.line(n).value) if ev.line(n) else "" for k, n in TEXTS.items()}, "remind": alarm_read(ev), "repeat": repeat, "repeats": self.repeats(),
                "time": {"allday": allday, "start": iso(start), "end": iso(end - DAY if allday and end > start else end), "zone": zone}}

    # Changing

    def stamp(self, t, zone, name):
        """A line for a time, written the way this event writes them."""
        if not isinstance(t, datetime):
            return Line(f"{name};VALUE=DATE:{key(t)}")
        text = t.strftime("%Y%m%dT%H%M%S")
        return Line(f"{name}:{text}{'Z' if zone == 'UTC' else ''}" if zone in ("UTC", "") else f"{name};TZID={quoted(zone)}:{text}")

    def known(self, zone):
        """The zone to count with. Its rules go into the file, as other apps want them there."""
        if zone in ("", "UTC"):
            return UTC if zone else None
        with READING:
            for z in parsed(str(self.cal)).walk("VTIMEZONE"):
                if str(z.get("TZID")) == zone:
                    return z.to_tz()
        if zone not in ZONES:
            raise ValueError("Unknown time zone.")
        rules, = read(icalendar.Timezone.from_tzid(zone).to_ical().decode())
        self.cal.inside.insert(self.cal.inside.index(next(i for i in self.cal.inside if isinstance(i, Part))), rules)
        return ZoneInfo(zone)

    def times_from(self, t):
        """The form's time as (start, end, zone). A day event's last day is part of it."""
        zone = str(t.get("zone") or "")
        if t["allday"]:
            start, end = date.fromisoformat(t["start"][:10]), date.fromisoformat(t["end"][:10]) + DAY
        else:
            tz = self.known(zone)
            start, end = (datetime.strptime(t[k], "%Y-%m-%dT%H:%M").replace(tzinfo=tz) for k in ("start", "end"))
        if end < start or t["allday"] and end == start:
            raise ValueError("It ends before it starts.")
        return start, end, zone

    def set_time(self, ev, start, end, zone):
        ev.drop("DURATION")
        ev.put(self.stamp(start, zone, "DTSTART"), self.stamp(end, zone, "DTEND"))

    def set_rest(self, ev, new):
        for k, name in TEXTS.items():
            if k in new:
                line = ev.line(name)
                ev.put(line.with_(safe(new[k])) if line else Line(f"{name}:{safe(new[k])}")) if str(new[k]).strip() else ev.drop(name)
        if "remind" in new and new["remind"] != "other":
            alarm_write(ev, new["remind"])

    def touched(self, ev):
        now = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        seq = ev.line("SEQUENCE")
        ev.put(Line(f"SEQUENCE:{int(seq.value) + 1 if seq and seq.value.strip().isdigit() else 1}"), Line("DTSTAMP:" + now), Line("LAST-MODIFIED:" + now))

    def change(self, new, at=None):
        """Only what is in new changes. With at, only that one of the series does."""
        if at:
            ev = self.own(at)
            if "time" in new:
                self.set_time(ev, *self.times_from(new["time"]))
            self.set_rest(ev, new)
            return self.touched(ev)
        main, was = self.events[self.main], self.read()
        start, end, _ = self.span()
        fresh = self.times_from(new["time"]) if "time" in new else None
        now = fresh[0] if fresh else start
        repeat = new.get("repeat", was["repeat"])
        if repeat not in (None, "other") and "repeat" not in new and repeat.get("days") == [DAYS[start.weekday()]]:   # every Tuesday, moved to a Wednesday
            repeat["days"] = [DAYS[now.weekday()]]
        if fresh:
            if self.repeats():
                moved = self.move_series(start, fresh, [rule_write({**repeat, "until": None}, now)] if repeat not in (None, "other") else [i.value for i in main.lines("RRULE")])
                if repeat not in (None, "other") and "repeat" not in new and repeat.get("until"):
                    repeat["until"] = max(moved(date.fromisoformat(repeat["until"])), wall(now).date()).isoformat()
            self.set_time(main, *fresh)
        if repeat is None:
            main.drop("RRULE", "RDATE", "EXDATE", "EXRULE")
            if "repeat" in new:
                self.cal.inside = [i for i in self.cal.inside if i is main or i.name != "VEVENT"]
        elif repeat != "other" and ("repeat" in new or "time" in new):
            main.drop("RDATE")
            main.put(Line("RRULE:" + rule_write(repeat, now)))
        self.set_rest(main, new)
        for ev in self.cal.parts("VEVENT"):   # one that was changed by itself keeps its own words, but follows in the rest
            if ev is not main:
                same = {k: v for k, v in new.items() if k in TEXTS and (plain(ev.line(TEXTS[k]).value) if ev.line(TEXTS[k]) else "") == was[k]}
                if "remind" in new and alarm_read(ev) == was["remind"]:
                    same["remind"] = new["remind"]
                self.set_rest(ev, same)
                self.touched(ev)
        self.touched(main)

    def move_series(self, start, fresh, rules):
        """When a series moves, the ones taken out of it, the ones that differ and its end go along, or they would no longer be found.
        Returns where a day goes."""
        first, end, zone = fresh
        main, long = self.events[self.main], wall(end) - wall(first)
        lasts = lambda at=None: (lambda a, b, _: wall(b) - wall(a))(*self.span(at))
        tz, floor = first.tzinfo if isinstance(first, datetime) else None, datetime.min.time()
        own = any("BYHOUR" in r.upper() for r in rules)   # then the times are in the rule
        later = timedelta(0) if own else (wall(first) - datetime.combine(wall(first), floor)) - (wall(start) - datetime.combine(wall(start), floor))
        here = lambda t: wall(t.astimezone(start.tzinfo) if isinstance(t, datetime) and t.tzinfo and isinstance(start, datetime) and start.tzinfo else t)
        found = [here(d.dt) for t in self.times for name in ("EXDATE", "RDATE") for group in (t.get(name, []) if isinstance(t.get(name, []), list) else [t[name]]) for d in group.dts if not isinstance(d.dt, tuple)]
        found += [here(t["RECURRENCE-ID"].dt) for t in self.times if "RECURRENCE-ID" in t]
        to = followed([i.value for i in main.lines("RRULE")], wall(start).date(), rules, wall(first).date(), max(found, default=wall(start)).date())

        def moved(t):
            t = here(t)
            t = datetime.combine(to(t.date()), t.time()) + later
            return t.replace(tzinfo=tz) if isinstance(first, datetime) else t.date()
        for line in main.lines("RRULE"):
            if m := re.search(r"UNTIL=(\w+)", line.value, re.I):
                until = unkey(m[1].upper())
                if isinstance(start, datetime) and not isinstance(until, datetime):   # all of that day
                    until = wall(until) + timedelta(seconds=86399)
                main.inside[main.inside.index(line)] = line.with_(line.value[:m.start(1)] + key(moved(until)) + line.value[m.end(1):])
        for ev, t in zip(self.events, self.times):
            for name in ("EXDATE", "RDATE"):
                found = t.get(name, [])
                times = [d.dt for group in (found if isinstance(found, list) else [found]) for d in group.dts]
                if times and not any(isinstance(d, tuple) for d in times):
                    ev.drop(name)
                    for d in times:
                        ev.add(self.stamp(moved(d), zone, name))
            if "RECURRENCE-ID" in t:
                was, at = t["RECURRENCE-ID"].dt, moved(t["RECURRENCE-ID"].dt)
                if wall(at) < wall(first):   # the series now starts after it
                    self.cal.inside.remove(ev)
                    continue
                if key(t["DTSTART"].dt) == key(was):
                    mine = lasts(key(was))   # a length of its own stays, unless days become hours or the other way round
                    self.set_time(ev, at, at + (mine if mine != lasts() and isinstance(first, datetime) == isinstance(start, datetime) else long), zone)
                ev.put(self.stamp(at, zone, "RECURRENCE-ID"))
        return to

    def happens(self, at):
        when = unkey(at)
        day = when.date() if isinstance(when, datetime) else when
        found = recurring_ical_events.of(parsed(str(self.cal)), keep_recurrence_attributes=True).between(day - 2 * DAY, day + 3 * DAY)
        return any(key(e["RECURRENCE-ID"].dt if "RECURRENCE-ID" in e else e["DTSTART"].dt) == at for e in found)

    def own(self, at):
        """The version of its own that one of the series has. It gets one if it has none."""
        n = self.which(at)
        if n is not None:
            return self.events[n]
        if not self.happens(at):
            raise ValueError("no such moment")
        start, end, zone = self.span(at)
        ev = one(str(self.events[self.main]), "VEVENT")
        ev.drop("RRULE", "RDATE", "EXDATE", "EXRULE")
        self.set_time(ev, start, end, zone)
        ev.put(self.stamp(start, zone, "RECURRENCE-ID"))
        self.cal.add(ev)
        return ev

    def remove(self, at):
        """Takes one out of the series. Returns whether any are left."""
        n, main = self.which(at), self.events[self.main]
        if n is None and not self.happens(at):
            raise ValueError("no such moment")
        if n is not None:
            self.cal.inside.remove(self.events[n])
        start, _, zone = self.span()
        when = unkey(at)
        main.add(self.stamp(when.astimezone(start.tzinfo) if isinstance(when, datetime) and when.tzinfo and start.tzinfo else when, zone, "EXDATE"))
        self.touched(main)
        return next(iter(recurring_ical_events.of(parsed(str(self.cal))).after(datetime(1, 1, 2, tzinfo=UTC))), None) is not None


def new(fields, uid=None):
    uid = uid or secrets.token_hex(16)
    ev = Event(f"{HEAD}BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20000101T000000Z\r\nDTSTART;VALUE=DATE:20000101\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    ev.change({k: v for k, v in fields.items() if v not in (None, "")} | {"time": fields["time"]})
    ev.events[0].drop("SEQUENCE")
    return uid, str(ev)


def take_zones(zones, cal):
    """Adds the time zones of one more file. If another zone has that name already, it gets a new one, there too."""
    names, rules = {}, lambda z: "".join(map(str, z.parts("STANDARD", "DAYLIGHT")))
    for z in cal.parts("VTIMEZONE"):
        line = z.line("TZID")
        if not line:
            continue
        name = new_name = plain(line.value)
        while new_name in zones and name not in ZONES and rules(zones[new_name]) != rules(z):
            names[name] = new_name = f"{name} {int(new_name[len(name):] or 1) + 1}"
        if new_name != name:
            z.put(line.with_(safe(new_name)))
        zones.setdefault(new_name, z)
    for part in cal.inside if names else ():
        for i in part.lines() if isinstance(part, Part) and part.name != "VTIMEZONE" else ():
            if name := names.get("".join(i.param("TZID"))):
                part.inside[part.inside.index(i)] = i.with_(i.value, re.sub(r';TZID=("[^"]*"|[^;:]*)', lambda m: ";TZID=" + quoted(name), i.params, flags=re.I))


def split(text):
    """A calendar file as one file for each event, task or note: (its UID, the file, if all of it could be read)."""
    found, zones, order = {}, {}, []
    for cal in read(text, strict=False):
        if cal.name != "VCALENDAR":
            continue
        take_zones(zones, cal)
        for part in cal.parts("VEVENT", "VTODO", "VJOURNAL"):
            uid = part.line("UID")
            if not uid or not uid.value.strip():
                part.drop("UID")
                uid = Line("UID:" + hashlib.sha256(str(part).encode()).hexdigest()[:32])   # the same file twice is still the same event
                part.inside.insert(0, uid)
            at = (part.name, uid.value)
            if at not in found:
                order.append(at)
            found.setdefault(at, []).append(part)
    for at in list(order):   # some dates of another's series, without the series: Radicale takes only one in a file, so each becomes an event of its own
        if at[0] == "VEVENT" and len(found[at]) > 1 and all(p.line("RECURRENCE-ID") for p in found[at]):
            alone = []
            for part in found.pop(at):
                own = (at[0], f"{at[1]}-{re.sub('[^0-9TZ]', '', part.line('RECURRENCE-ID').value)}")
                part.put(part.line("UID").with_(own[1]))
                part.drop("RECURRENCE-ID")
                alone += [own] if own not in found else []
                found[own] = [part]
            order[order.index(at):order.index(at) + 1] = alone
    for at in order:
        used = {z for p in found[at] for i in p.lines() for z in i.param("TZID")}
        yield at[1], HEAD + "".join(str(zones[z]) for z in sorted(used & set(zones))) + "".join(map(str, found[at])) + "END:VCALENDAR\r\n", not any(p.odd for p in found[at])


def join(texts, title):
    """Many of our files as one, to take elsewhere."""
    zones, rest = {}, []
    for text in texts:
        cal = one(text, "VCALENDAR")
        take_zones(zones, cal)
        rest += [str(p) for p in cal.inside if isinstance(p, Part) and p.name != "VTIMEZONE"]
    return HEAD + fold("X-WR-CALNAME:" + safe(title)) + "".join(map(str, zones.values())) + "".join(rest) + "END:VCALENDAR\r\n"
