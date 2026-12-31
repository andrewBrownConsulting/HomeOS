# HomeOS Movies

Your own movies: upload them in the browser, and watch them there. It carries on where you stopped, on any device.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `python3 test.py`, and with `BASE_PATH=/movies`. It needs ffmpeg, and node with Playwright for the page
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## How it works

- **Uploads** go in pieces of 16 MB, since Cloudflare refuses requests over 100 MB, straight to the big drive and never to the server's
  small disk. The server knows how far each one is. After a lost connection the page goes on by itself. After a closed page, choose the
  same file again and it goes on from there. One that nobody goes on with is removed after 14 days.
- **Getting ready**: browsers play H.264, HEVC (not all), VP9 and AV1 in an MP4 or WebM. A movie in anything else around those, such as
  most MKV files, is put in an MP4. Its picture is copied untouched and only sound like Dolby or DTS is converted, so this takes minutes. The original
  is removed only when the new file is as long as it was. While it runs, the movie takes its space twice.
- **What isn't converted**: older pictures such as DivX, MPEG-2 or 10-bit H.264. That takes hours of the whole small server for one movie,
  so the page says why, and to convert it on a computer first. Subtitles inside a file are left out, and only its main sound is kept.
- **The status line** always shows what is uploading, being made ready or wrong. Click it for uploads, getting ready, storage and backup.
- **Deleted movies** can be put back for 7 days.
- **The backup** has the titles, places and pictures, but not the movies: they would fill the same Storage Box twice.
- 20 GB of the drive is always left free, for the photos and backups on it.
- **Search on every page** asks `GET api/find?q=`, and `#play/ID` opens a movie.
- Files that point at other files, such as playlists, are refused, so an upload can't read anything else on the server.
