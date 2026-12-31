# HomeOS Paper

A daily newspaper for one reader. Claude picks the stories from the papers' public feeds and squeezes each one down to what it means for you.
Without a Claude key it's a plain paper: the papers' own headlines and first words, chosen by your interests.

- Start here: `docker compose up -d`, then http://localhost:3800
- Test: `python3 test.py`, and with `BASE_PATH=/paper`. It uses stand-in papers and a stand-in Claude, so it needs no internet and costs nothing
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## How it works

- **Feeds**: 45 sections of BBC News, The Guardian, the New York Times, The Independent and The Economist, listed at the top of `server.py`. Each is read
  about five times a day, one at a time, and ever less often while it fails. Papers and sections can be switched off under "About me".
- **Articles**: only The Independent's, whose robots.txt allows it: at most 10 a day, only for stories that were picked, never subscriber ones. The other papers
  don't want their articles given to AI, so only what they put in their feeds is used, and their article pages are never opened.
- **The paper** is made once a day, at 05:30 London time unless you change it, or when the server is back. A missed day isn't made up. The first one is made at once.
- **With a key** from the Claude Console, in the Claude service (`claude/`), in `claude.py`: Haiku 5.5 sifts the last day's items, up to 700, and groups them by event. Opus 5.6 writes
  the paper from what was picked, up to 25 events and 60 items. If the sift fails, `rank()` in `server.py` picks instead and Opus still writes.
- **What Claude is sent**: your "about me" and interests, and the items' headlines, papers, times and texts. Nothing else.
- **What is checked here**: links are made from the item numbers Claude names, never from its text. A story without a source, with a quote (in double or single marks) its sources don't have, with a
  long run of copied words or with a web address is dropped. Numbers and names can't be checked this way, so the page says it may be wrong.
- **The page** is laid out like a printed one: as many columns as fit, each story in the shortest, then text trimmed, pictures stretched and type enlarged until all columns end level (`fit()` in `index.html`). A story opens whole at `#day/number`.
- **Without Claude**, or when it fails or the month's money is used up, the plain paper is there, and the page says why.
  It goes by the words you share with a story, how many papers tell it, and which names are suddenly everywhere. One chance word never makes the lead.
- **Pictures** are the ones in the feeds, with their credit. They come through this server, only from the papers' four picture hosts, and stay as long as the paper they are in, 150 MB at most.
- **Tomorrow**: the front page reads tomorrow's events in the calendar and sends them to `POST api/ahead`, and Opus writes them up. It's here because the prompts are.
  Claude gets the events' names, places and times, not their notes. A text with a time that isn't in the calendar is thrown away, and the list below it always comes straight from the
  calendar. It's written once for each change, at most 20 times a day, for about a cent, from the same month's money.
- **Kept**: 60 days of papers, 3 days of news items, all in the volume.

- **The podcast**: once Claude's paper of the day is there, Opus rewrites it as a spoken script of about 700 words, `voice/` reads it aloud, and the episode goes to the Podcasts app as the
  show "Morning News", with chapters. It needs that app beside it (`SHELF_URL`, which `server/homeos` fills in, as `homeos.json` says `"asks": ["shelf"]`). How far it is, or why there is none, shows under
  "About me" and in Podcasts. The switch is there too; unfollowing the show turns it off. Its time is the paper's.
- **The voice** is Anna, from Kyutai's Pocket TTS 4.0.1 (MIT; the model and the voice are CC BY 4.0, so every episode's notes name them), on the server itself: no internet, no account. An episode takes one core about
  five minutes and 1 GB of memory. So it waits until 1.4 GB is free on the whole server, and doesn't start during the nightly backup. After three hours of waiting it gives up for the day. `paper` needs `1500M` in `settings.json`.
  A part read far too fast or too slowly, as when words go missing, is read again. What fails is tried three times, ten minutes apart, with the same script, so Claude is paid once.

## What it costs

The podcast's script is about 5 cents more, by estimate. It is only asked for if this month's other papers can still be paid for after it (`leave_for_papers()`).

About 15 cents a paper, by estimate and not yet by a real bill: under 1 cent for Haiku (some 30,000 tokens in), 5 for Opus to read (about 13,000) and 10 for it to write (about 5,000, thinking
included). "Write today's now" costs the same again, and works three times a day at most.

The Claude service keeps it to its month's money, `paper` in `CLAUDE_LIMITS`. With the usual 5 dollars, at 15 cents a day, the last days of a month can be plain ones. 8 leaves room.
