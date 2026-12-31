# Roadmap

## Now: HomeOS on its own server

One small cloud server, a login in front, and big files on a Storage Box. Each app is a folder of its own with its own
tests, uses proven software as its engine, and must fit on a 4 GB server beside the others.

**Photos** (`photos/`): live

- [x] Upload, view, delete and undo; iCloud import; login; nightly backups, tested by restoring
- [x] Originals on the Storage Box, previews on the server
- [ ] Bring in the whole iCloud library
- [ ] A second copy away from the Storage Box, on a home server later. Until then, everything stays in iCloud too

**Live since 29 December 2026**, from branch `homeos-live`: the shared server, Photos (moved onto it), Notes and Files (`keep/`), Books and podcasts (`shelf/`), and Music, each behind the email login and in the nightly backup. Still to try for real: an iPhone, and the phone with its key

- [x] **Shared server** (`server/`): one tunnel, login check, backup and setup script for every app, taken from `photos/server/`. Branch `homeos-shared-server-fixes`
- [x] **Music** (in its own private repo): the Home Music app, starting empty and filled by uploading songs and folders on the page. Its downloaders stay off. Live, branch `homeos-site` there
- [x] **Videos** (`watch/`): your YouTube channels, a bio and a taste test become a list of videos picked for you. Live, branch `homeos-live`
- [x] **Movies** (`movies/`): upload your own movies on the page, in pieces that go on after a lost connection, and watch them there. Live
  - [ ] Subtitles, and converting older formats such as DivX, which is too heavy for this server
- [x] **Flash Cards** (`cards/`): make decks and learn them as in Anki, with FSRS deciding when each card comes back. Live
  - [ ] Studying without a connection, which the phone will want
- [x] **Podcasts page**: listening now, then new episodes, with your shows on their own page, and chapters. Live
- [x] **Videos, more**: full screen, sponsored parts skipped, your own pace with the transcript, up to 4× with a small Chrome extension, search with channels to follow, comments, and a pile of videos to carry on with. Live
- [x] **Front page**: how full the Storage Box is, and What's new on its own page, across news, videos and podcasts. Live
- [x] **Keyboard shortcuts** in every app, with `?` for the list. Live
- [x] **Settings**: a Claude key saved on the site, checked, and never shown again. Live
- [x] **One Claude service** (`claude/`): the only place with the key. Every app asks through it with its own money for the month, all shown in Settings
- [x] **Music's look**: the same as the other apps, laid out as before. Live
- [x] **Claude in Videos**: better picks, and what each video is, from its transcript. Live, with a real key since 29 December 2026
- [x] **Paper** (`paper/`): a daily newspaper from five papers' feeds. Written by Claude and laid out like a printed one, with a free edition when Claude can't. Live
- [ ] **Mail** (`mail/`): read, search and answer email here. On the site; waits for Andy to enter his app password in Settings
- [ ] **Messenger** (`chat/`): Facebook Messenger in the phone's Texts. Built and tested with a made-up friend (PhoneOS branch `messenger`); waits for the phone's key, and for Andy to sign in
- [ ] **WhatsApp**: read and answer chats here, linked as a device. On hold: Andy doesn't need it for now
- [x] **Books and podcasts** (`shelf/`): our own page in front, with Audiobookshelf as the hidden engine. Branch `homeos-shelf-fixes`
  - Books: upload an EPUB, read it on the page, and carry on where you stopped on any device
  - Podcasts: search, follow, and the latest episodes download to the server by themselves; old ones are cleared to save space
  - Starts from the old podcast subscriptions
- [ ] **Audiobooks** in Books: upload MP3 or M4B, listen with the podcast player, chapters and your place kept. The engine already knows them; our page and upload only take EPUB so far

**Then: support PhoneOS better** (why, app by app: [docs/phoneos-support.md](docs/phoneos-support.md))

1. Way in
   - [ ] **The phone's own key**: a Cloudflare Access service token, checked by every app. Everything below needs it. Waits for Andy: it changes the login rules
2. Photos
   - [ ] **Camera**: every photo and video is sent by itself, and the phone says when it is safely stored. Built and tested (PhoneOS branch `photo-sender`); works on a pretend phone; waits for the key, then a test on the real one
   - [ ] **Gallery**: shows the new photo library next to the home one. Built and tested the same way, same branch; waits for the key
3. Nothing lost with the phone
   - [ ] **Notes**: sync both ways, with old versions kept. Built (`keep/`, PhoneOS branch `photo-sender`) and works on a pretend phone; waits for the key
   - [ ] **Clock alarms and Maps places**: a copy, so a lost phone gets them back. Built and tested with Notes
   - [ ] **Authenticator**: a copy the phone encrypts first, so the server can't read the codes. Opened by a recovery code Andy writes on paper. Built (same branch): a wiped pretend phone got its codes back; waits for the key
   - [ ] **Files**: chosen folders back up by themselves; restore a whole phone. Built (`keep/` on branch `keep-files`, PhoneOS branch `photo-sender`); a new pretend phone got everything back; waits for the key
4. Reading and listening
   - [ ] **Podcasts and Reading**: use `shelf/`, with the same place in a book or episode on phone and web. Built and tested (PhoneOS branch `homeos-phone`, which has all the phone work together); waits for the key
   - [ ] **Music**: use the new server when away or when home is down. Built, same branch; waits for the key. It plays only what has been uploaded there
5. Keeping in touch
   - [x] **Calendar and Contacts**: live, on the web, with import. HomeOS is the account they sync with; the phone's part is on `homeos-phone` and waits for the phone's key
   - [ ] **Mail**: HomeOS watches the inbox and tells the phone, instead of a check every 5 minutes
   - [ ] **Texts and calls**: search all history; keep working when home is down
6. Getting around
   - [ ] **Maps**: our own maps, search and routes. Needs a lot of disk, so it waits for the home server

Staying at home: Videos and Alfred's AI, which are too heavy for the small server.

**After that**

- [x] One site for everything: a front page (`hub/`) and the same tabs on top of every app, each app under its own path, one login. Live, branch `homeos-live`
- [x] Files on the web: the Files tab, in `keep/`. Live
- [x] **No song twice**: uploading leaves out songs that are there already, going by their sound, and Music lists the ones you have twice. Live
- [x] **Songs at the end of a playlist**: ones you have that go with it, from the same and similar artists. Live
- [x] **Haiku describes the videos**, Opus still picks them. Live
- [x] Measure memory with everything running: 1.9 of 3.8 GB used on 29 December 2026, with a backup and a music check going on. Calendar and Contacts use about 30 MB. Mail should fit; measure again after it

**Next: apps that work together**

Most systems keep every app shut in on itself. Here they are all Andy's, so they can share. Each app answers the same small questions about
what it holds, and the page asks them all and mixes the answers, as What's new does already. The apps still can't reach each other.

- [x] **One search box** on top of every page: photos, notes, files, books, podcasts, songs, videos, news, events and contacts at once. First, as the other two build on it
- [x] **Tomorrow on Home**: a short agenda that Claude writes from the calendar, with the exact events below it
- [x] **Assistant**: ask in the same box as the search. Every app lists what it can do in one standard form (MCP). Looking things up happens at once, and a change waits for Andy's yes. Nothing that deletes or sends yet
- [ ] **Timeline**: a day on one page, with its photos, events, notes, and what was played, watched and read. Apps that don't note when something was played need to start doing so
- [ ] **People**: a contact also shows their events, the notes that name them, and their photos. Photos knows faces now, and they can be named there (`/api/people`)

An app is done when it opens only after login, survives a server restart, is in the nightly backup, and has been restored
from that backup once.

## Later: one system, phone + home

Goal: HomeOS and PhoneOS become one repo organised by app. Each app has a phone half, a server half (if it needs one) and a contract between them. Deploying an app ships both halves.

```
apps/<name>/
  phone/        PhoneOS app (Python/GTK4)
  server/       Docker service on ubuntu-server
  CONTRACT.md   endpoint, sign-in, offline behaviour
os/             PhoneOS core: pad, statusbar, session, device profiles
infra/          tunnel, landing page, deploy, backups
```

### Phase 0 — Foundations

- [x] Landing page (`landing/`): every app pair and its live status, at :3500 on ubuntu-server.
- [ ] Publish the landing page as homeos.andrewb.site, behind Cloudflare Access.
- [ ] One way for the phone to reach the server, at home and away: Cloudflare Access service tokens on the tunnel hostnames, or Tailscale. Replaces the LAN IPs (`192.168.1.158:8092`, `:2283`, `:8090`) hard-coded in the phone apps.
- [ ] `CONTRACT.md` template, and one deploy script per app (`apps/<name>/deploy.sh`) that ships both halves.
- [ ] Decide how the repos merge: PhoneOS-v2 history into HomeOS (`git subtree`), and whether home-music, home-assistant and tv-ready stay submodules or become folders.

### Phase 1 — Pilot: Videos ↔ mediaOS

Both halves exist and aren't linked, so this proves the layout.

- [ ] Move mediaOS into `apps/videos/server/`, PhoneOS `videos.py` into `apps/videos/phone/`.
- [ ] Move mediaOS settings and history from browser localStorage to the server, so the phone and the web share one mix.
- [ ] Videos on the phone reads the daily mix from mediaOS's API; "Worth it?" answers go back to it.
- [ ] Write the contract.

### Phase 2 — Move the already-paired apps

Same layout, no new features. One at a time, each deployable on its own.

- [ ] Gallery ↔ Immich (server half is upstream Immich: compose file + config only)
- [ ] Camera ↔ photo-enhancer (contract: frame naming, EXIF, stacks — already written down in its README)
- [ ] Music ↔ Home Music
- [ ] Alfred ↔ alfred-brain + voice-tune + Ollama
- [ ] Device-only apps (Clock, Settings, Wi-Fi, Sound, Headphones, Buttons, USB stick, Authenticator) → `apps/<name>/phone/` only

### Phase 3 — Link the half-paired apps

- [ ] Home ↔ Home Assistant: phone app talks to HA's API through the contract, not the LAN.
- [ ] Mail ↔ mail server: IMAP/SMTP through the one way in; Roundcube stays as the web view.
- [ ] Texts + Contacts: move mautrix-whatsapp and its homeserver off the phone to ubuntu-server; the phone becomes a Matrix client.

### Phase 4 — Fill the gaps

Each needs a server half picked (prefer an off-the-shelf package):

- [ ] Agenda + Contacts: CalDAV/CardDAV (Radicale is the smallest fit)
- [ ] Podcasts: feed fetching + downloads on the server, the OPML in `backups/` as the start
- [ ] Notes, Files: sync server (check what sync.andrewb.site already is first)
- [ ] Maps: last; self-hosted tiles and routing need a lot of disk

### Constraints to keep in mind

- Storage: 1 TB Seagate USB drive at `/mnt/storage` (805 GB free) for bulk data (Immich library already there); the 238 GB NVMe (74 GB free) for system, databases and models. Put new media and app data on `/mnt/storage`.
- The USB drive can drop off (it did on 4 Dec 22:21 and the mount was lost until remounted by hand). Since then `infra/storage/` remounts it and restarts Immich automatically, and the landing page shows its status.
- PhoneOS stays a general OS: device specifics live in `os/devices/`, never in apps.
- Home Music stays installable on its own (no HA ties).
- The phone does no heavy processing; it hands off to the server.
