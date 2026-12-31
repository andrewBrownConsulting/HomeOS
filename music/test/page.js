/* Checks "Add music" in the page itself, in Chromium with a made-up server. Needs Playwright:
     NODE_PATH=…/node_modules node music/test/page.js */
const { chromium } = require("playwright");
const fs = require("fs"), http = require("http"), path = require("path");

const STATIC = path.join(__dirname, "../app/static");
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".json": "application/json" };
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
let failed = 0, wait = 0, slowShow = 0, doubles = {}, sent = [];
const check = (what, ok, detail) => { console.log(ok ? "ok   " : "FAIL ", what, ok ? "" : JSON.stringify(detail ?? "")); failed += !ok; };

/* The name of a file says what becomes of it: "have", "same", or added. */
function finish({ path: file, anyway }) {
  sent.push(file + (anyway ? " anyway" : ""));
  const title = path.parse(file).name, song = { title, artist: "Band" };
  if (/same/.test(file)) return { status: "same", folder: "Band/Nimrod", file: `Band/Nimrod/${title}.mp3`, ...song };
  if (/have/.test(file) && !anyway) return { status: "have", ...song, without: /both/.test(file) ? "" : "Hits", better: false, there: { ...song, album: "Nimrod" } };
  return { status: "added", folder: "Band/Hits", file: `Band/Hits/${title}.mp3`, ...song };
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://x"), chunks = [];
  for await (const c of req) chunks.push(c);
  const json = (data) => { res.setHeader("content-type", "application/json"); res.end(JSON.stringify(data)); };
  const file = path.join(STATIC, url.pathname === "/" ? "index.html" : url.pathname);
  if (!url.pathname.startsWith("/api/")) {
    if (!fs.existsSync(file)) return res.writeHead(404).end();
    res.setHeader("content-type", TYPES[path.extname(file)] || "image/png");
    return res.end(fs.readFileSync(file));
  }
  if (url.pathname === "/api/me") return json({ username: "me", downloads: false, uploads: true });
  if (url.pathname === "/api/doubles") return json(doubles);
  if (url.pathname === "/api/uploads/show") { await pause(slowShow); return json({ done: true }); }
  if (url.pathname === "/api/uploads/together") return json({ files: {} });
  if (url.pathname === "/api/sub/getAlbum") return json({ album: { id: "al1", name: "Long one", artist: "Band", artistId: "ar1", song: Array.from({ length: 60 }, (_, i) => ({ id: `s${i}`, title: `Song ${i}`, artist: "Band", albumId: "al1" })) } });
  if (url.pathname.endsWith("/finish")) { await pause(wait); return json(finish(JSON.parse(Buffer.concat(chunks)))); }
  if (url.pathname.startsWith("/api/upload/")) return json({ have: req.method === "POST" ? Number(url.searchParams.get("size")) : 0 });
  json({});
});

async function look(browser, width) {
  console.log(`\n${width} pixels wide`);
  const page = await browser.newPage({ viewport: { width, height: 800 } }), errors = [];
  page.setDefaultTimeout(15000);
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.waitForFunction(() => typeof S !== "undefined" && canAdd());
  const panel = page.locator("#adding"), text = () => panel.innerText();
  const add = (...names) => page.setInputFiles("#pick-songs", names.map((name) => ({ name, mimeType: "audio/mpeg", buffer: Buffer.from("x") })));
  const over = (n) => page.waitForFunction((n) => adding?.over && !adding.later.length && adding.items.length === n, n);

  await add("have 1.mp3", "both have.mp3", "same 1.mp3", "new.mp3");
  await over(4);
  let t = await text();
  check("says what was left out, where it is, and which album goes without it", /1 song added/.test(t) && /2 left out/.test(t) && /It's on Nimrod by Band\. Hits is without it now\./.test(t), t);
  check("no album goes without it when it has it", /both have\s+It's on Nimrod by Band\.\s/.test(t), t);
  check("the very same file is named too", /same 1\s+This very file is there already, on Nimrod by Band\./.test(t) && await panel.locator("li [data-add-anyway]").count() === 2, t);

  // cancelled ones stay cancelled
  wait = 600;
  sent = [];
  await add("have 2.mp3", ...Array.from({ length: 8 }, (_, i) => `later ${i}.mp3`));
  await page.waitForFunction(() => adding?.items.some((i) => i.result?.status === "have"));
  await panel.locator("[data-add-cancel]").click();
  await over(9);
  await pause(700);
  wait = 0;
  const before = sent.length;
  check("cancelling says how many weren't sent", /\d not sent/.test(await text()), await text());
  await panel.locator("li [data-add-anyway]").first().click();
  await page.waitForFunction(() => adding?.over && !adding.items.some((i) => i.result?.status === "have"));
  t = await text();
  check("add anyway only sends that one, not what was cancelled", sent.length === before + 1 && sent.at(-1) === "have 2.mp3 anyway" && /not sent/.test(t) && /Send the rest/.test(t), [sent, t]);
  await panel.locator("[data-add-again]").click();
  await page.waitForFunction(() => adding?.over && adding.items.every((i) => i.result));
  check("send the rest sends them", /9 songs added/.test(await text()), await text());

  // the next folder, chosen in the last moment
  slowShow = 800;
  await add("have 3.mp3", "one.mp3", "notes.txt");
  await page.waitForFunction(() => adding?.phase === "show");
  await add("two.mp3");
  await over(3);
  t = await text();
  check("what was left out before is still named after the next folder", /2 songs added/.test(t) && /have 3/.test(t) && /notes\.txt/.test(t) && /Add anyway/.test(t), t);
  slowShow = 0;

  await add("have 4.mp3", "cover.jpg");
  await page.waitForFunction(() => adding?.over && adding.covers.length === 1);
  check("a cover beside songs that were left out is mentioned", /cover\.jpg\s+The songs beside it were left out/.test(await text()), await text());

  // a long list
  await add(...Array.from({ length: 250 }, (_, i) => `have ${String(i).padStart(3, "0")}.mp3`));
  await over(250);
  check("all of a long list is named", await panel.locator("li [data-add-anyway]").count() === 250);
  await panel.locator("li [data-add-anyway]").nth(150).focus();
  const top = await page.evaluate(() => $("#adding .add-list").scrollTop);
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => adding?.over && $$("#adding li [data-add-anyway]").length === 249);
  const now = await page.evaluate(() => ({ top: $("#adding .add-list").scrollTop, name: document.activeElement.closest("li")?.querySelector("b").textContent }));
  check("add anyway keeps the place in the list, and goes to the next button", top > 1000 && Math.abs(now.top - top) < 80 && now.name === "have 151", [top, now]);
  await page.evaluate(() => { window.plays = 0; S.queue = [{ title: "Song" }]; S.index = 0; audio.play = () => { plays++; return Promise.resolve(); }; });
  sent = [];
  await page.keyboard.press("Space");
  await page.waitForFunction(() => adding?.over && $$("#adding li [data-add-anyway]").length === 248).catch(() => {});
  check("space presses the button that has the focus", sent.length === 1 && await page.evaluate(() => plays) === 0, sent);
  await panel.locator("li [data-add-anyway]").nth(150).click();
  await page.waitForFunction(() => adding?.over && $$("#adding li [data-add-anyway]").length === 247);
  await page.keyboard.press("Space");
  await pause(300);
  check("after a click with the mouse it still plays and pauses", sent.length === 2 && await page.evaluate(() => plays) === 1, sent);
  await panel.locator("[data-add-close]").click();

  // songs you have twice
  const twice = async (d) => {
    doubles = { running: false, done: 2, total: 2, missed: 0, at: 1, groups: [], ...d };
    return page.evaluate(async () => {
      const el = document.body.appendChild(document.createElement("div"));
      await loadDoubles(el);
      const text = el.innerText;
      el.remove();
      return text;
    });
  };
  t = await twice({});
  check("no doubles", /No song is in your library twice/.test(t), t);
  t = await twice({ missed: 2 });
  check("not when some couldn't be compared", /2 pairs of songs couldn't be compared/.test(t) && !/No song/.test(t), t);
  t = await twice({ at: 0, error: "The music drive isn't connected right now" });
  check("nor when it stopped", /drive isn't connected right now\. Look again later/.test(t) && !/No song/.test(t), t);
  // a song by its address, as the search box of the whole site opens it
  const there = (id) => page.waitForFunction((id) => {
    const el = $("#view .track.found"), at = el?.getBoundingClientRect();
    return at && el === document.activeElement && $$("#view .found").length === 1 && registry.get(el.dataset.list)[el.dataset.i].song_id === id && at.top > 0 && at.bottom < innerHeight;
  }, id).then(() => true, () => false);
  await page.evaluate(() => { openFullPlayer(); location.hash = "#/album/al1?song=s55"; });
  check("a song's address opens its album at that song, in front of the big player", await there("s55") && await page.evaluate(() => !playerOpen()));
  await page.evaluate(() => { location.hash = "#/album/al1?song=s3"; });
  check("another song of the same album", await there("s3"));
  await page.goBack();
  check("Back goes to the one before", await there("s55"));
  await page.reload();
  check("the same when the page is loaded there", await there("s55"));
  await page.evaluate(() => { location.hash = "#/album/al1"; });
  await page.waitForFunction(() => $$("#view .track").length === 60 && !$("#view .found"));
  check("an album's own address still starts at the top", await page.evaluate(() => $("#main").scrollTop === 0 && document.activeElement === document.body));
  await page.evaluate(() => { $("#view .track").classList.add("old"); location.hash = "#/album/al1?song=gone"; });
  await page.waitForFunction(() => $$("#view .track:not(.old)").length === 60);
  check("a song that's gone just shows the album", !await page.locator("#view .found").count());

  check("the page isn't wider than the screen, and has no errors", await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth) && !errors.length, errors);
  await page.close();
}

(async () => {
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const browser = await chromium.launch();
  try {
    for (const width of [1200, 390]) await look(browser, width);
  } finally {
    await browser.close();
    server.close();
  }
  console.log(failed ? `\n${failed} failed` : "\nAll good");
  process.exit(failed ? 1 : 0);
})();
