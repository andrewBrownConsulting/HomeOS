# HomeOS Photos on a server

Nothing is open to the internet except SSH with a key. The app is reached only through a Cloudflare Tunnel, which refuses
any request without a valid Cloudflare login. Backups run nightly, encrypted, to storage away from the server.

`GET /api/find?q=` is for the site's search: at most 8 photos and videos, by country, date, file name, description and camera (cities aren't known, as `compose.yaml` explains). `#ID` opens one.

**What is in a photo, and people.** The search box finds photos by what they show ("dog on a beach"), and faces seen in at least three
photos appear above the grid, where they can be named. The container `eyes` does this on the server itself; nothing goes elsewhere.
Photos wait in the engine's own queue and are done one at a time, with a cap on memory and the last place in line for the processor.
The app sends failed ones again after 1, 5 and 30 minutes, and then every six hours. To switch it off, set `machineLearning.enabled` to `false`
in `engine.json`: the queue stops, and what was found stays.

**Status.** A line at the top of the page always says what is being worked on or what is wrong, and opens the whole list. It comes from
`GET /api/status`: the engine's queues, and a count in its database of what is really done, because a failed photo leaves the queue like any other.

## Before the first start

1. Order the server with your SSH key added (Hetzner CX23, Ubuntu 26.04). Check you can log in: `ssh root@SERVER_IP`.
2. Cloudflare: a self-hosted Access application for the hostname with the email-only policy **first**, then the tunnel and its DNS record.
3. Fill in, all kept out of git:
   - `server/server.env`: `PUBLIC_HOST=the.hostname` and, to keep the originals on a Storage Box, `BOX=user@user.your-storagebox.de`
     (make a folder called `originals` on it, and give it the server's key from `/root/backup-ssh/key.pub`)
   - `server/tunnel/config.yml` from `tunnel.example.yml`, and the tunnel's `credentials.json` next to it
   - `server/backup.env` from `backup.example.env`. Save `RESTIC_PASSWORD` in a password manager: without it the backups can't be read.
4. `server/setup.sh root@SERVER_IP`

## Before real photos go on

- Opening the address without logging in shows the Cloudflare login, on `/`, `/api/photos` and `/original/...`.
- With the Access application switched off for a minute, the tunnel still refuses (this proves it checks for itself).
- The red "Not backed up yet" line has gone, which means the first backup finished.
- A restore from the real backup storage worked.

## Backups

7 daily, 5 weekly and 12 monthly copies. Thumbnails and converted videos are left out because Immich can remake them.
The page shows a red warning if the last good backup is over two days old.

`server/test-restore.sh` destroys and restores a throwaway library on your own computer.

On the server, `C="docker compose --env-file server/server.env -f compose.yaml -f server/compose.yaml"`:

- Back up now: `$C exec backup backup now`
- Restore onto a **blank** server: `$C create && $C up -d --wait db && $C run --rm --no-deps backup restore && $C up -d`,
  then remake thumbnails from Immich's job queue.

## When 40 GB runs out

The originals are on the Storage Box, so only the previews and the database grow on the server. The app refuses uploads when
under 3 GB is free there. Resizing the server keeps everything in place.

## When the Storage Box is unreachable

The photo grid keeps working from the server's own previews. Opening an original or uploading gives an error, nothing is
half-saved, and it reconnects by itself (`journalctl -u homeos-originals`). Backups refuse to run without the originals.

**The backups are on the same Storage Box as the originals.** They cover deleted or damaged photos and a lost server, but not
the loss of the box or the Hetzner account. A copy somewhere else is needed for that.

## Letting the phone in

The phone sends its photos by itself (`apps/sender.py` in PhoneOS). It can't use the login page, so it has its own key:

1. Cloudflare Zero Trust → Access → Service credentials → Service Tokens: create one called `phone`.
2. In this app's Access application, add a second policy: action **Service Auth**, include **Service Token** `phone`. Keep the email policy.
3. On the phone, put the address and the key in `~/.config/phoneos/homeos-server.json`, readable only by its user (`chmod 600`):
   `{"id": "<client id>", "secret": "<client secret>", "photos": "https://<address>"}`

The key opens the whole photo app, not just uploads. If the phone is lost, delete the token and it stops working at once.
