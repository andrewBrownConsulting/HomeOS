# HomeOS shared server

Runs several HomeOS apps on one small server. Nothing is open to the internet except SSH with a key. Every app is reached
through one Cloudflare Tunnel, which refuses any request without a valid login for that exact app. Big files live on a
Storage Box, and every app is in one encrypted nightly backup.

`setup.sh` prepares the server, `homeos` does the rest there, and `test.sh` proves it on a throwaway server in Docker.

## What an app must provide

A folder with a `compose.yaml` that also works on its own computer, and a `homeos.json`:

```json
{"name": "shelf", "service": "shelf", "port": 3700, "health": "/api/health", "database": null, "volumes": ["shelf-state"], "files": "shelf"}
```

- `service` and `port`: the web service the tunnel sends requests to. `health` must answer 200 within five minutes of starting.
- `volumes`: the named volumes to back up. Setup prints any volume that isn't listed.
- `files`: the app's folder for big files, or `null`. It is `/srv/<files>` on the server.
- `database`: `null`, or for Postgres `{"service": "db", "user": "postgres", "name": "shelf"}`. Don't list its volume: it is dumped instead.
- `exclude` (optional): patterns inside `files` that can be remade, such as `["thumbs/*", "!thumbs/.keep"]`.

Any other key is refused, because a misspelt one could mean something is silently not backed up.

What an app gets, and has to live with:

- `PUBLIC_HOST` in its web service. It must answer only to that Host: setup asks for `/` with another one, and stops an app that answers.
- `BASE_PATH` in its web service, such as `/notes`, when it shares a site with other apps, or else empty. Requests arrive with it in
  front of their path, so the app takes it off, its page uses addresses that don't start with `/`, and its cookies are for that path only.
  Its page then starts with `<script src="/tabs.js"></script>`, which puts the site's tabs on top.
- `window.keys` in that same script, for its shortcuts. Call it as `window.keys?.([...])`, so the page still works alone:

  ```js
  window.keys?.([{key: ["k", " "], does: "Play or pause", run: () => toggle(), when: () => playing}])
  ```

  `does` is what `?` shows, and without `when` it always applies. The first that applies wins, and the app's go before the shared ones:
  arrows move around (past text boxes, lists and sliders, which need the arrows themselves: Tab goes there), Enter selects, `/` goes to the page's `<input type="search">`, 1 to 9 open the tabs, and Escape closes a `<dialog>`.
  The app closes its own menus and layers itself; give them `role="menu"` or `role="dialog"`, so the arrows stay inside. Nothing runs while
  he types. Space and Enter are left to a button or link that has the focus, and only arrows, J and L repeat while held. `run` may return
  `false` to leave the key to the browser. The same everywhere: Space or K play and pause, J back, L forward, F full screen, M mute, N next,
  P previous. Left and right seek only while a video is what he looks at. Nothing that deletes, sends or buys gets a key of its own.
- `FILES_DIR` for its compose file, for example `volumes: ["${FILES_DIR:-./files}:/files"]`.
- Its published ports are removed, and apps can't reach each other, except as under `asks` below. A compose file that asks for more than an ordinary app needs is
  refused: `privileged`, `cap_add`, `devices`, the server's own network, folders, secrets or configs outside its own, or volumes and
  networks from elsewhere.
- `/status/last-backup` in its web service: a file whose date is the app's last good backup. It isn't there before the first one.
- An app called `hub` is the front page, and serves `/tabs.js`. Its `/status` holds `apps.json` (each app's address) every app's `NAME/last-backup`, and `box.json` (how full the Storage Box is, noted every five minutes).
- An app with new things to show answers `GET api/new` with a list of `title`, `from` (who made it), `at` (seconds), `picture` and `open` (both
  addresses inside the app, `picture` may be null), newest first. The front page asks the apps it knows and mixes them into one feed, on its What's new page.
- An app with things to find answers `GET api/find?q=WORDS` with at most 8, best first: `title`, `from`, `kind` (such as `Book`), `at` (seconds or null), `picture` and `open`
  as above. All the words must be in it, whatever their case or accents. It only reads, and asks nothing of the internet. The search box on every page asks the apps in `FINDS` in `hub/server.py`.
- An app that the assistant can use answers `POST /mcp` with its own copy of `server/mcp.py` (run `server/mcp.sh` after a change there) and is in `TOOLS` in `hub/server.py`. It is the
  Model Context Protocol, version 2026-07-28, without streams. A tool that changes something returns `mcp.Change(sentence, do)`: the person sees that sentence, and only their yes does it.
  Nothing there deletes, overwrites or sends. News asks Claude (`POST api/ask`), since it has the prompts, and leaves $2 of the month's money for the paper. Read JSON from a request with `mcp.parsed`: deep nesting would crash the app.
- An app that uses Claude has `"claude": true` in its `homeos.json`. If the app called `claude` is here, it gets that one's address and a pass of its own as `ANTHROPIC_BASE_URL` and
  `ANTHROPIC_API_KEY`, never the key. See `claude/README.md`. The passes are in `private/made/claude-passes.json`.
- An app that brings things to another one has `"asks": ["shelf"]` in its `homeos.json`. It joins that app's network and gets `SHELF_URL` and `SHELF_HOST`, the name to send as `Host`. It uses the same door as the site, so the other app decides what it takes.
  Nothing stops the other app from trying our door in return, which answers only to our host name. News does this for its podcast. Keep it rare: every other pair of apps can't reach each other.
- Files on the Storage Box always belong to root and can't change owner, so whatever writes them must run as root (reading them works for anyone). Databases,
  SQLite included, belong in a volume and never in `files`.
- SQLite files in volumes are found and copied safely while in use. Any other kind of database must be made safe by the app.
- A file `.homeos` in the files folder must stay there. It proves that the folder is really the app's.
- The files folder may give errors for a while when the box is away. If its connection has to be rebuilt, any container that can't
  see the files again is restarted.
- Memory is limited for the app as a whole, all its containers together. It may use 512 MB of
  swap on top. Whatever goes over is stopped and restarted by itself.
- What git ignores in the app's folder is not copied to the server.

## Setting up

1. Order the server with your SSH key added (Hetzner CX23, Ubuntu 26.04). Check you can log in: `ssh root@SERVER`.
2. Cloudflare, for each app: a self-hosted Access application for its hostname with the email-only policy **first**, then the
   DNS record to the tunnel. All apps share one tunnel, but each needs its own Access application, with its own tag (AUD).
   If the phone's own apps use it too, add a second policy with the action **Service Auth** that includes only the phone's service
   token. The email policy alone refuses the phone.
3. Fill in `server/private/`, which is kept out of git:
   - `settings.json` from `settings.example.json`. `folder` is only for an app outside this repo, and counts from the repo's
     top folder. Without a Storage Box, use `"box": null`. Apps on one site have the same `host` and `access_tag`, and each a `path`
     such as `"/notes"`; `hub` has none. They then share one login, and one page's fault could reach the others.
   - `credentials.json`: the tunnel's credentials
   - `backup.env` from `backup.example.env`. Save `RESTIC_PASSWORD` in a password manager: without it the backups can't be read.
   - `NAME.env`, only for an app that needs passwords or settings of its own: `KEY=value` lines, without quotes. They fill in
     `${KEY}` in the app's `compose.yaml`.
4. `server/setup.sh root@SERVER`. With a new server it stops once, to show the key to add to the Storage Box
   (which needs SSH support switched on). Add it, compare the fingerprint, and run it again.

Run it again after any change to an app or to the settings. Unchanged apps keep running. An app without an Access tag stops
everything before the server is even touched. An app with a mistake in its compose file is left as it was, and the others go on.

Memory: 4 GB is shared, so let the limits add up to about 3.5 GB. Photos needs `2800M` for its largest videos. They
are limits and not reservations, so a little over is fine, with 2 GB of swap as a cushion.

Before anything private goes into a new app:

- Opening its address without logging in shows the Cloudflare login, on `/` and on its health address.
- With its Access application switched off for a minute, the tunnel still refuses. This proves it checks for itself.
- If the phone uses it: a request with the phone's service token gets an answer, and one with a wrong token doesn't.
- `homeos/server/homeos restic snapshots` on the server shows a backup of it.

To remove an app, take it out of `settings.json`, run setup, and then on the server `docker compose -p homeos-NAME down`. That
keeps its volumes, its files and its old backups.

## Backups

Every night at 03:30 UTC, one app after the other: its database first, then its volumes and files. 7 daily, 5 weekly and 12
monthly copies are kept. If an app's files folder is missing, that app is not backed up, so an empty folder never counts as
"no files". The others still are, but the whole run counts as failed and is tried again every hour.

On the server:

```bash
homeos/server/homeos backup                  # now
homeos/server/homeos restic snapshots        # what there is
journalctl -u homeos-backup                  # what went wrong
```

**If the backups are on the same Storage Box as the files**, they cover deleted or damaged files and a lost server, but not the
loss of the box or the Hetzner account. A copy somewhere else is needed for that.

### Restoring one app

It only restores into an empty app, and never touches the others. Files that are still in the files folder may stay: unchanged
ones are kept, changed ones go back to the backup, and newer ones are left alone.

```bash
homeos/server/homeos compose NAME down -v    # DELETES the app's volumes and database: only when they are lost or useless
homeos/server/homeos restore NAME            # the newest backup, or add a snapshot's ID for an older one
```

Onto a **blank server**: `server/setup.sh root@SERVER prepare`, which starts no apps, then on the server
`homeos/server/homeos restore NAME` for each app, and then `server/setup.sh root@SERVER`.

An app that ran before but whose volumes are gone is not started, and neither is one whose restore was cut short. Otherwise the next
backup would save it empty, or half full, as the newest good copy. On a new server, setup looks in the backups to see whether an app
ran before, so a new app only starts if they can be read. After a cut-short restore, run both commands above again. If the missing
volume is only new in this version of the app, or you want to start over without the old data: `homeos/server/homeos blank NAME`.
Volumes that are still there keep their data. Until you do, that app isn't backed up.

**Photos on a blank server:** the grid stays without thumbnails, because the backup leaves out thumbnails and converted videos. The photos
themselves are fine. Have Immich make them all again, which can take hours and goes on by itself:

```bash
homeos/server/homeos compose photos exec -T app python - <<'P'
import json, urllib.request
def ask(method, path, body, **headers):
    r = urllib.request.Request("http://immich:2283/api" + path, json.dumps(body).encode(), {"Content-Type": "application/json", **headers}, method=method)
    return json.load(urllib.request.urlopen(r))
me = json.load(open("/state/engine.json"))
token = ask("POST", "/auth/login", {"email": me["email"], "password": me["password"]})["accessToken"]
for job in ("thumbnailGeneration", "videoConversion"):
    ask("PUT", "/jobs/" + job, {"command": "start", "force": True}, Authorization="Bearer " + token)
print("started")
P
```

If a whole folder has vanished from the Storage Box, run `systemctl restart homeos-box` before restoring.

## The Storage Box

`homeos-box` keeps one mount of the box at `/mnt/homeos-box`, and shows each app its own folder as `/srv/<files>`. The empty
folders underneath are locked, so nothing can land on the small server disk while the box is away. It reconnects by itself:
`journalctl -u homeos-box`.

## Moving the live photo app here

Nothing is copied or uploaded. The photos stay in the box's `originals` folder, the previews in `/srv/photos`, and the database
in the volume `homeos-photos_db`; only what runs around them changes. Rehearsed on a throwaway server with the real Immich,
there and back, but not on the live one. Expect a few minutes offline.

Never run `down -v` or `restore` for photos during this. Don't delete anything from iCloud until the end.

Move photos **before** starting other apps here: going back stops this tunnel, and with it every other app. If another app
has to come first, give this server a different tunnel until photos moves. One tunnel must never run in both places, because
Cloudflare would send half of the visits to each. Both setups refuse that.

**1. Prepare the photo app, on your computer, on a branch.** The live app isn't affected. Add `photos/homeos.json`:

```json
{
  "name": "photos", "service": "app", "port": 3600, "health": "/api/photos",
  "database": {"service": "db", "user": "postgres", "name": "immich"},
  "volumes": ["state"], "files": "photos",
  "exclude": ["thumbs/*", "!thumbs/.immich", "encoded-video/*", "!encoded-video/.immich", "backups/*", "!backups/.immich"]
}
```

In `photos/compose.yaml`, let the library be a folder. Without `FILES_DIR` it is still the same volume as before:

- in `app`: `"library:/library:ro"` becomes `"${FILES_DIR:-library}:/library:ro"`
- in `immich`: `- library:/data` becomes `- ${FILES_DIR:-library}:/data`

Then run `photos/test.sh`. Keep `photos/server/` and its private files: they are the way back.

**2. Fill in `server/private/`** from the private files in `photos/server/`:

- `settings.json`: the same tunnel ID, team, box, hostname and Access tag as now. The originals were there first, so photos
  needs one more setting:

  ```json
  "photos": { "host": "...", "access_tag": "...", "memory": "2800M", "box": { "folder": "originals", "at": "upload" } }
  ```

- `credentials.json`: a copy of `photos/server/tunnel/credentials.json`
- `backup.env`: a copy of `photos/server/backup.env`, unchanged. Backups continue in the same repository `photos`, so the
  originals are not stored a second time. The old backups stay, under the name `photos`; new ones are called `homeos-photos`.

Check it with `python3 server/homeos check`, which prints nothing when all is well.

**3. Make a last backup and write down what is there.** On the server:

```bash
cd ~/photos
```

```bash
docker compose --env-file server/server.env -f compose.yaml -f server/compose.yaml exec backup backup now
```

```bash
find /srv/photos/upload -type f | wc -l; docker exec homeos-photos-db-1 psql -U postgres -Atc 'SELECT count(*) FROM asset' immich
```

Go on only if the first ended with "backup finished". Note both numbers.

**4. Stop the old way.** Photos goes offline here. On the server, still in `~/photos`:

```bash
docker compose --env-file server/server.env -f compose.yaml -f server/compose.yaml stop
```

```bash
systemctl disable --now homeos-originals
```

```bash
mountpoint /srv/photos/upload; ls -A /srv/photos/upload
```

The last one must say "is not a mountpoint" and list nothing. If it lists files, stop and go back: they are on the server's
own disk and not on the box.

**5. Start the new way.** On your computer: `server/setup.sh root@SERVER`

**6. Check.**

- Count again as in step 3. The database number is the same, and there is one file more: the marker `.homeos`.
- The page opens after login, and not without it. Open an old original and an old video, upload a new photo and delete it.
- `homeos/server/homeos restic snapshots` shows the old `photos` backups and, once the first run is done, a `homeos-photos` one.
  The first run reads every original again, so it can take hours, but stores almost nothing new. "Not backed up yet" stays until then.
- Restart the server once, and look again.

**7. Tidy up**, after a few good weeks: delete `~/photos` and the volumes `homeos-photos_status` and `homeos-photos_restic-cache`
on the server. The old backups no longer expire by themselves.

### Going back

Possible at any time before step 7. Photos added in the meantime stay, because both ways use the same places. On the server:

```bash
docker stop homeos-server-tunnel-1; homeos/server/homeos compose photos stop
```

```bash
systemctl disable --now homeos-backup.timer homeos-box; systemctl stop homeos-backup
```

```bash
umount -l /srv/photos/upload; mountpoint /srv/photos/upload; ls -A /srv/photos/upload
```

It must again say "is not a mountpoint" and list nothing. Then on your computer: `photos/server/setup.sh root@SERVER`. The page
says "Not backed up yet" or shows an old date until the old backup has run.
