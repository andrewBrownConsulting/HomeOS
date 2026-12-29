# HomeOS Watch

YouTube videos picked for you: from the channels you follow, what you write about yourself, and a quick taste test. No account, no key, no AI service.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `python3 test.py`, and with `BASE_PATH=/videos`. It uses a stand-in YouTube, so it needs no internet
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## How it works

- **Videos** come from YouTube's public channel feeds, which hold about the newest 15 of each channel. Followed channels are read about
  hourly and the starter ones twice a day, one at a time, and ever slower while YouTube refuses. The newest 40 of each are kept.
- **Starter channels** are in `starters.json`: 46 well-known ones over many subjects, for the taste test and for "New to you". Each was
  checked against its live feed. `about` is what a channel is about; `also` holds other everyday words that should find it.
- **Picking** is `rank()` in `server.py`, one function with plain rules: words in common with your interests, bio, likes and refusals, the
  channel, how new it is, and variety. `candidates()`, just below it, is where other sources of videos would go.
- **About me** saves only what changed, so two open devices don't undo each other. If the bio changed on both, it asks which one to keep.
- **Pictures** come through this server, only from YouTube's picture hosts, and the newest few hundred stay in memory.
- **Nothing from Google loads until you play something.** Then YouTube's own player opens. YouTube refuses to play without knowing which site
  asks, so that one frame sends the site's address, without the page. A minute of real playing, or reaching the end, counts as watched.
- **Sponsored parts are skipped**, with a way back, where viewers have marked them. Uses SponsorBlock data from https://sponsor.ajay.app/
  (CC BY-NC-SA 4.0). It is sent 4 letters of a scrambled video ID, which many videos share. Only `sponsor` parts, not a channel's own adverts.
- **Your pace**: videos speed up and slow down so that you hear a set number of words a minute, up to YouTube's limit of 2×. It counts syllables in
  the transcript, which the server asks YouTube for as its "Show transcript" button does, and which can also be read and clicked under the video.
- **Search** at the top looks through all of YouTube, when you ask and not before.
- **Everything kept** is in one SQLite file in the volume.

## When YouTube says no

YouTube sometimes shows servers a cookie page or a refusal instead of a channel's page. The app then says so, and takes the channel's ID
instead: on YouTube open the channel, tap its description, then Share channel, then Copy channel ID. Feeds are less often refused. If they
are, what is already here still works, and it keeps trying.
