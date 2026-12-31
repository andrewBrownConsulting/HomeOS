# HomeOS Agenda

Calendar and contacts, on the web and in step with the phone. [Radicale](https://radicale.org) keeps the files and speaks CalDAV and
CardDAV, with our own page in front.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `./test.sh` (needs Docker, and node with Playwright to check the page too)
- Whatever is changed or deleted, here or on a phone, can be brought back for 30 days: Calendars, then "Deleted and older"
- Nothing is overwritten unseen. If the phone changed an event or a contact while it was open here, the page says so, and saving again keeps
  both changes. A phone number changed on both sides is then there twice
- An import adds what isn't there yet, by its UID, and leaves the rest as it is. What it can't read it leaves out, and says which
- `GET api/find?q=TEXT` is for the site's one search: at most 8 events (of a series its next date) and contacts, each with the address that opens it, such as `#calendar/CALENDAR/FILE/WHICH`
- `POST mcp` is for the site's assistant (`mcp.py`): it can look for events and contacts, and add one, which is asked in one full sentence first. It can't change or delete anything
- When a repeating event gets another start, dates that were deleted or changed by themselves stay so, on the same days if those are still in it
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## A phone

- The address is the app's own plus `dav/`, such as `https://HOSTNAME/agenda/dav/`. The page shows it. There is no `.well-known`
- Any username and password will do, as neither is looked at. **The site's login is the only lock**: every request needs the headers
  `CF-Access-Client-Id` and `CF-Access-Client-Secret` of the phone's service token, and that login needs a Service Auth policy for it
- vdirsyncer and most calendar apps can't send those headers. They need something small on the phone that adds them on the way, as
  PhoneOS has in `apps/agendaserver.py`
- `GET /api/history?seen=X` says whether this store has the change `X`, and which is its last one (`at`). A phone keeps `at` after a sync
  and asks before the next: if it isn't known, this is a new store or an older copy, and nothing missing from it may be taken for deleted
- Changing or deleting something needs its `If-Match`, or the answer is 412. With `conflict_resolution = "a wins"` vdirsyncer then
  replaces the server's version with the phone's. The replaced one can be brought back

## Good to know

- Radicale runs inside `server.py` and has no port, so nothing gets around the login, the checks or the old versions
- The page changes only the lines of a file that it means to, so what other apps wrote stays. For that, `server.py` also makes Radicale
  store the text as it was sent, and look up UIDs in memory. That uses Radicale's inner parts: run the test before moving to another version
- The volume has only plain files, each written whole and then put in place: `engine/` from Radicale, `bin/` with old versions and
  `changes` with one line for every change
- One event or contact can be 4 MB, an import 30 MB. 5000 events took 45 seconds
- About 50 MB of memory, for a while up to 170 MB with a very big import. Over 200 MB it is restarted
