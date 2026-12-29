"""Reads and changes one calendar file: an event, with all its repeats and the ones that differ."""
import hashlib
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, available_timezones

import icalendar
import recurring_ical_events
from lines import Line, Part, fold, one, plain, quoted, read, safe

UTC, DAY = timezone.utc, timedelta(days=1)
DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
HEAD = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//HomeOS//Agenda//EN\r\n"
TEXTS = {"title": "SUMMARY", "place": "LOCATION", "notes": "DESCRIPTION"}
ZONES = available_timezones()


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
    cal = icalendar.Calendar.from_ical(text)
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
        if isinstance(until, datetime) and until.tzinfo and isinstance(start, datetime) and start.tzinfo:
            until = until.astimezone(start.tzinfo)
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
        self.times = icalendar.Calendar.from_ical(text).walk("VEVENT")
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
        for z in icalendar.Calendar.from_ical(str(self.cal)).walk("VTIMEZONE"):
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
        if "time" in new:
            fresh = self.times_from(new["time"])
            if self.repeats():
                self.move_series(start, fresh)
            self.set_time(main, *fresh)
        now = fresh[0] if "time" in new else start
        repeat = new.get("repeat", was["repeat"])
        if repeat is None:
            main.drop("RRULE", "RDATE", "EXDATE", "EXRULE")
            if "repeat" in new:
                self.cal.inside = [i for i in self.cal.inside if i is main or i.name != "VEVENT"]
        elif repeat != "other" and ("repeat" in new or "time" in new):
            if "repeat" not in new and repeat.get("days") == [DAYS[start.weekday()]]:   # every Tuesday, moved to a Wednesday
                repeat["days"] = [DAYS[now.weekday()]]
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

    def move_series(self, start, fresh):
        """When a series moves, the ones taken out of it and the ones that differ move along, or they would no longer be found."""
        first, end, zone = fresh
        by, long = wall(first) - wall(start), wall(end) - wall(first)
        tz = first.tzinfo if isinstance(first, datetime) else None

        def moved(t):
            t = wall(t.astimezone(start.tzinfo) if isinstance(t, datetime) and t.tzinfo and isinstance(start, datetime) and start.tzinfo else t) + by
            return t.replace(tzinfo=tz) if isinstance(first, datetime) else t.date()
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
                if key(t["DTSTART"].dt) == key(was):
                    self.set_time(ev, at, at + long, zone)
                ev.put(self.stamp(at, zone, "RECURRENCE-ID"))

    def happens(self, at):
        when = unkey(at)
        day = when.date() if isinstance(when, datetime) else when
        found = recurring_ical_events.of(icalendar.Calendar.from_ical(str(self.cal)), keep_recurrence_attributes=True).between(day - 2 * DAY, day + 3 * DAY)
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
        return next(iter(recurring_ical_events.of(icalendar.Calendar.from_ical(str(self.cal))).after(datetime(1, 1, 2, tzinfo=UTC))), None) is not None


def new(fields):
    uid = secrets.token_hex(16)
    ev = Event(f"{HEAD}BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20000101T000000Z\r\nDTSTART;VALUE=DATE:20000101\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    ev.change({k: v for k, v in fields.items() if v not in (None, "")} | {"time": fields["time"]})
    ev.events[0].drop("SEQUENCE")
    return uid, str(ev)


def split(text):
    """A calendar file as one file for each event, task or note: (its UID, the file)."""
    found, zones, order = {}, {}, []
    for cal in read(text):
        if cal.name != "VCALENDAR":
            continue
        zones.update({z.line("TZID").value: z for z in cal.parts("VTIMEZONE") if z.line("TZID")})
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
    for at in order:
        used = {z for p in found[at] for i in p.lines() for z in i.param("TZID")}
        yield at[1], HEAD + "".join(str(zones[z]) for z in sorted(used & set(zones))) + "".join(map(str, found[at])) + "END:VCALENDAR\r\n"


def join(texts, title):
    """Many of our files as one, to take elsewhere."""
    zones, rest = {}, []
    for text in texts:
        cal = one(text, "VCALENDAR")
        zones.update({z.line("TZID").value: str(z) for z in cal.parts("VTIMEZONE") if z.line("TZID")})
        rest += [str(p) for p in cal.inside if isinstance(p, Part) and p.name != "VTIMEZONE"]
    return HEAD + fold("X-WR-CALNAME:" + safe(title)) + "".join(zones.values()) + "".join(rest) + "END:VCALENDAR\r\n"
