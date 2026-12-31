# Home Music on HomeOS

The same app as at home ([`home-music/`](../home-music), its own repo, with the downloads and the Home Assistant packaging), running on a small cloud server with `DOWNLOADS=off`: it plays the library it is given, or one you fill by uploading (`UPLOADS=on`). Without that it never writes to the music folder. slskd isn't started and every download control is hidden.

`compose.yaml` runs it and `homeos.json` describes it to the shared HomeOS server, which also backs it up. There:

- In `settings.json`, `"memory": "768M"`
- On a site shared with other apps, also `"path": "/music"`
- In `server/private/music.env`, either `USERNAME=` and `PASSWORD=`, or, to add music on the page with no second sign-in, just these. None of them is a secret:

  ```
  UPLOADS=on
  MUSIC_READ_ONLY=false
  APP_USER=0:0
  LOGIN=site
  ```

- `PUBLIC_HOST`, `BASE_PATH` and `FILES_DIR` come from the server's own tool
- Where the steps below say `docker compose`, write `server/homeos compose music`

## Settings

| Setting | |
| --- | --- |
| `PUBLIC_HOST` | The only hostname the app answers to, without `https://` |
| `BASE_PATH` | Optional: `/music` when the app shares `PUBLIC_HOST` with other apps and lives at `https://<PUBLIC_HOST>/music/`. The tunnel passes `/music` and everything under it on unchanged, and the site itself serves `/tabs.js`, the bar with a tab for each app |
| `UPLOADS` | Optional: `on` to add and remove music on the page. Needs the next two on a Storage Box |
| `MUSIC_READ_ONLY` | `false` lets the app write to the music folder. Otherwise it's mounted read-only |
| `APP_USER` | The user the app runs as, `1000:1000` by default. It has to be able to write to the music folder with `UPLOADS=on`; on a Storage Box only `0:0` can |
| `LOGIN` | Optional: `site` for no sign-in of its own. See below |
| `USERNAME`, `PASSWORD` | Not needed with `LOGIN=site`, except for a library copied from home. The same ones as at home. They are stored in the database you copy, so changing them here later does nothing |
| `FILES_DIR` | The music folder on the server, `/srv/music` by default |
| `LISTENBRAINZ_USER`, `LISTENBRAINZ_TOKEN` | Optional, as at home |

No ports are published: the tunnel reaches the app at `music:8090` on the Docker network, and has to pass on `PUBLIC_HOST` as the Host header. `/api/health` answers without signing in and on any hostname, and says nothing but whether the app works. The app's own sign-in stays, after the Cloudflare one, unless `LOGIN=site`.

## No second sign-in

With `LOGIN=site` everyone who reaches the app is signed in. **Only use it behind a tunnel that checks who visits**, with no ports published. The app won't start with it unless `PUBLIC_HOST` is set, and still answers only to that hostname. Changes that a browser says come from another site's page (`Sec-Fetch-Site`, `Origin`) are refused, and other sites can't show the app in a frame. At its first start the app makes the engine's account with a random password, kept in its data volume and readable only by the app. `/api/login` still answers, for the phone app.

## Shortcuts

| Key | |
| --- | --- |
| Space or K | Play or pause. Space only when no button or link has the focus |
| J, L | Back or forward 10 seconds |
| N, P | Next or previous song |
| M, S, R, H | Sound off or on, shuffle, repeat, favourite the song that's playing |
| F, Q, Y | Big player, queue, lyrics. The same key again closes it |
| Arrows in the big player | Left and right move 5 seconds. Up and down change the volume, or scroll the lyrics |
| Enter on a song | Play it |
| / | Search. Down or Enter goes to the first result, Esc leaves the box |
| Esc | Close what is open |

On a shared site the bar with the tabs adds the arrows to move around every page and the queue, 1 to 9 for the tabs and `?` for the list of keys (`window.keys`). Without that bar the keys above work by themselves, and Tab moves around.

## The search box of the whole site

`GET api/find?q=` gives it the best 8 songs, albums, artists and playlists for a few words, with where each opens. A song opens its album at that song: `#/album/<id>?song=<id>`.

The site's assistant uses `POST mcp` (`app/mcp.py`, the file all HomeOS apps share): it can look in the library and the playlists, and make a playlist or add songs to one after you say yes.

## Adding music

With `UPLOADS=on`, **Add music** takes songs and whole folders, also dropped on the page: mp3, m4a, aac, flac, ogg, opus, wav and aiff, up to 2 GB each.

- Files arrive in pieces on the server's own disk, and go on from there after a dropped connection. Then they are copied to the music folder under a hidden name and renamed, so half a song never shows. Uploads are refused when the server has less than 2 GB free (`UPLOAD_SPARE_MB`).
- They are filed as `Artist/Album/NN Title` by their tags. Missing tags are filled in from the folder and file names, also from `CD1` and `CD2` folders. The same file sent twice is stored once, and nothing is ever replaced: a second song with the same name gets a number behind it.
- A song that's there already as another file is left out: another format, quality, name or album. The page says where the one you have is, which album goes without it, and whether the new file is better (lossless instead of lossy), and **Add anyway** adds it after all.
  - Songs with the same name and about the same length are compared by their sound, with Chromaprint (`fpcalc`). Without a name in the tags or file name, up to five songs of the same length are. Live takes, demos, covers and cut versions sound different, so they're added. So is anything that can't be compared, or is shorter than about 13 seconds.
  - A remaster, mix, demo, live, instrumental, radio edit or clean version can sound nearly the same. When only one of the two is called that, in its title, its album's name or its "clean" tag, both are kept. The other way round, a remaster that doesn't say so is left out.
  - Only songs that are compared are read from the drive, once: what they sound like is kept in `sounds.db` in the app's data, about 6 KB a minute, until the file changes or goes. A file that couldn't be read is tried again the next time.
- **Songs you have twice**, under Account, looks for the same recordings in the whole library when you ask. It only lists them, with a button to delete each one the usual way, and says when some couldn't be compared.
- When songs from one folder have the same album name but different artists and no album artist, they are one album: they move to the artist most of them are by, or to `Various Artists`, and get that as their album artist.
- `cover`, `folder` or `front` pictures are kept beside the songs of their folder, so send them together.
- The library is looked through once when everything has arrived.
- Removed songs and albums are kept for 30 days, and can be put back under Account. If another song has the old place by then, both are kept.
- `.home-music` in the music folder holds removed music and proves that the folder is the real one. Leave it there. It's made at the first start, so **mount the drive before that**. While it's missing, the app adds, removes and scans nothing, says that the drive isn't connected, and keeps what has arrived until it's back (a day at most).

## The music drive

Mount it before the app starts, with something like this for sshfs (user id 1000 has to be able to read it, and Docker needs `allow_other`):

```
allow_other,reconnect,ServerAliveInterval=15,ServerAliveCountMax=3
```

If the drive comes back after a dropped connection, the app notices by itself, and restarts itself if it had started without the music.

- The app looks for new music when it starts and every 6 hours. That lists the folders and only opens files that are new or changed.
- Before each scan it checks that songs it knows are really there. If the folder is missing or empty it doesn't scan, logs `keeping the library as it is`, and keeps looking until it's back. Songs, playlists and plays stay; songs just don't play until the drive is back.
- If the drive drops out in the middle of a scan, songs can disappear from the page until the next scan with the drive connected. Nothing is deleted, so they come back with their plays and playlists.
- To see new music straight away, restart the app.
- If you move or rename everything at once, none of the known songs are found and the app won't scan. Check the folder is right, then scan by hand:

```sh
docker compose exec music navidrome scan --datafolder /data/navidrome --musicfolder /music
```

## Move the library from home

The database, playlists, plays and favourites are in one Navidrome database, and it finds songs by their path inside the music folder. So copy the music folder with the same layout and keep the file times (`-t`); otherwise every file is read again.

Where things are at home:

| | Docker | Home Assistant |
| --- | --- | --- |
| Music | `./music` | `/media/Music` |
| Data | `./data` | `/addon_configs/<slug>_home_music` |

**1. Copy the music.** Home keeps running. The slash at the end of both paths matters. Run it again to continue or catch up.

```sh
rsync -rt --partial --info=progress2 ./music/ <user>@<storage-box>:music/
```

For a Hetzner Storage Box add `-e 'ssh -p 23'`. The folder on the other side has to be the one the server mounts at `FILES_DIR`.

**2. Stop Home Music at home**, so the database is complete and no new plays are left behind, then run step 1 once more.

```sh
docker compose stop
```

On Home Assistant, stop the app from its page.

**3. Pack the data**, from the data folder. `navidrome` is the database with its playlists and plays, `app` is the app's own data (recommendations, dismissed songs). Sign-ins stay behind, so everyone signs in once on the server. The slskd folder and `secrets.env` aren't needed.

```sh
tar --exclude=app/sessions.json -czf ~/home-music-data.tgz app navidrome
```

This file holds passwords: copy it over SSH only, and delete it on both sides at the end.

**4. Write down what home has**, still in the data folder. This needs only Python, so on Home Assistant you can unpack the archive on any computer and run it there.

```sh
python3 <this repo>/music/test/counts.py navidrome/navidrome.db
```

**5. Unpack it on the server**, in the `music` folder, before the app's first start. If it has already run there, stop it and clear what it made:

```sh
docker compose stop
docker compose run --rm music sh -c 'rm -rf /data/app /data/navidrome'
```

Then:

```sh
docker compose run --rm -T music sh -c 'tar -xzf - -C /data' < ~/home-music-data.tgz
docker compose up -d
```

**6. Start home again** if you want to keep using it. From here on the two are separate: plays and playlists made on one don't reach the other.

## Check the copy is complete

The music, from home. `-n` only looks; no lines after it means both sides have the same files, sizes and times:

```sh
rsync -rtni --delete ./music/ <user>@<storage-box>:music/
```

To compare the contents as well, add `-c`. That reads everything on both sides and takes hours.

The data, on the server, once the log says `Finished scanning all libraries`:

```sh
docker compose exec -T music python3 - /data/navidrome/navidrome.db < test/counts.py
```

Every number should be the same as in step 4 (plays go up as you listen), with `damage: ok`. `songs whose file is missing` should be what it was at home. If it's higher, those files didn't arrive or have another path.

Then open the app, sign in, and check a playlist, Library → Favourites, and that a song plays and can be skipped to the middle. Keep the home copy until you're sure.

## Memory

The limit is 768 MB. Measured with 6,000 made-up songs in 500 albums: about 90 MB idle and 115 MB after browsing; 110 MB while reading the whole library for the first time; the highest peak, with file cache, was 172 MB. The app keeps the song list in memory, so a larger library needs more.

## Test

```sh
python3 music/test/test.py
```

The test talks to the containers' own addresses, which only works on Linux. On a Mac, run it inside Docker:

```sh
mkdir -p ~/.cache/homeos-test && docker run --rm --network host -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD:$PWD:ro" -v ~/.cache/homeos-test:$HOME/.cache/homeos-test -e TMPDIR=$HOME/.cache/homeos-test -w "$PWD" docker:cli sh -c 'apk add -q python3 ffmpeg && python3 music/test/test.py'
```

Runs every mode in Docker with generated music, all at the same time: streaming, refused downloads, an emptied music folder, living under `/music`, adding and removing music, the same recording as another file (made up by `test/tunes.py`), `LOGIN=site`, and the normal mode with slskd. Add `server`, `default`, `uploads`, `same`, `close`, `site`, `picks`, `find` or `tools` for one part. `NODE_PATH=…/node_modules node music/test/page.js` checks the Add music panel and a song's own address in Chromium with a made-up server, and only needs Playwright.
