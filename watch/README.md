# HomeOS Watch

YouTube videos picked for you: from the channels you follow, what you write about yourself, and a quick taste test. No account and no key needed. With a Claude key, Claude does the picking.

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
- **Claude** says what each video is, and picks the first 40, when it has a key from the Claude Console, in the Claude service (`claude/`, asked by `claude.py`). It is sent the bio, the interests, the titles
  liked, refused and watched, and up to 300 videos to choose from. It picks again once a day while the page is in use, and a few minutes after a
  change, at most 5 times a day. What a video is comes from parts of its transcript, or its description if it has none, is written once for the videos on the first pages, and
  is kept. The Claude service keeps it to its month's money, `watch` in `CLAUDE_LIMITS`. Whenever it can't be asked, `rank()` carries on alone.
- **Topics** are the buttons above For you and Newest. The list is `GROUPS` in `server.py`, and Claude gives each video one of them, from its title, channel and description: once, 100 at a time, while the
  page is in use. Both lists begin with four of every topic, under For you those that suit you best. A topic under For you shows all that is here about it, what suits you first. The page says how many are still to be sorted, and why if it stopped.
- **About me** saves only what changed, so two open devices don't undo each other. If the bio changed on both, it asks which one to keep.
- **Pictures** come through this server, only from YouTube's picture hosts, and the newest few hundred stay in memory.
- **Nothing from Google loads until you play something.** Then YouTube's own player opens. YouTube refuses to play without knowing which site
  asks, so that one frame sends the site's address, without the page. It is the normal player, so YouTube uses its
  cookies and knows what you watch: since December 2026 its cookie-free address goes black after about a minute. If YouTube stops sending a video, the page keeps your place and says so. Reaching the end counts as watched.
- **Carry on watching**: once 10 seconds in, a video waits in its own pile at the top, and opens where you stopped, on any device. It leaves
  the pile near its end, or with Watched or Not for me. The last 50 are shown.
- **Sponsored parts are skipped**, with a way back, where viewers have marked them. Uses SponsorBlock data from https://sponsor.ajay.app/
  (CC BY-NC-SA 4.0). It is sent 4 letters of a scrambled video ID, which many videos share. Only `sponsor` parts, not a channel's own adverts.
- **Your pace**: videos speed up and slow down so that you hear a set number of words per second, from 1 to 8, up to YouTube's limit of 2×. With the small Chrome extension in `faster/` it goes to 12, and 4×: open chrome://extensions, turn on Developer mode, press Load unpacked and choose that folder. Only computers can have it. It counts syllables in
  the transcript, which the server asks YouTube for as its "Show transcript" button does, and which can also be read and clicked under the video.
- **Comments** are under each video, fetched by the server when you scroll to them, the best first. A time in one, such as 3:21, goes there.
- **Search** at the top looks through all of YouTube, when you ask and not before. Channels that match come first, each with a Follow button.
- **The search on every page** asks `GET api/find?q=`: only videos and channels that are here already, by title, channel and Claude's words, never YouTube. `#play/ID` opens a video, `#channel/ID` a channel with its videos.
- **The assistant on every page** uses `POST mcp` (`mcp.py`, `TOOLS` in `server.py`): it finds what is here, says what there is to watch and which channels are followed, and can follow a channel that is already known, after a yes.
- **Shortcuts** go through the shared tab bar's `window.keys`, and `?` lists them; without the bar there are none. A click on the video gives the
  keyboard to YouTube's player, so the page takes it back, except from who went in with Tab. YouTube's own buttons, menus and bar still work.
- **Everything kept** is in one SQLite file in the volume.

## When YouTube says no

YouTube sometimes shows servers a cookie page or a refusal instead of a channel's page. The app then says so, and takes the channel's ID
instead: on YouTube open the channel, tap its description, then Share channel, then Copy channel ID. Feeds are less often refused. If they
are, what is already here still works, and it keeps trying.
