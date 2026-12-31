// Opens the shelf in a real browser: reading, the hostile book, and playing. Run by test.sh.
const { chromium } = require("playwright");
const [url, plain, hostile, shots] = process.argv.slice(2);
const fs = require("fs"), hub = __dirname + "/../hub/tabs.js";
let bad = 0;
const strays = [];   // anything a page asks for outside its own path, which a shared site would send to another app
const ok = (name, got, want) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS ${name}` : `FAIL ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1; };
const phone = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2 }, desk = { viewport: { width: 1280, height: 800 } };

(async () => {
  const browser = await chromium.launch({ args: ["--autoplay-policy=no-user-gesture-required"] });
  const visit = async (options, slow = 0, bar = "") => {
    const context = await browser.newContext(options), page = await context.newPage();
    await context.route("**/tabs.js", r => r.fulfill({ contentType: "text/javascript", body: bar }));   // on a shared site the front page has it
    await context.addCookies([{ name: "login", value: "yes", url, sameSite: "Strict", httpOnly: true }]);   // stands in for Cloudflare's
    await context.addInitScript(slow => { const real = Date.now; Date.now = () => real() - slow; }, slow);
    page.said = []; page.asked = [];
    page.on("console", m => m.type() === "error" && page.said.push(m.text())); page.on("pageerror", e => page.said.push(String(e)));
    page.on("request", r => { if (r.frame() === page.mainFrame() && /^http/.test(r.url()) && !(r.url() + "/").startsWith(url + "/") && !r.url().endsWith("/tabs.js")) strays.push(r.url()); if (r.url().endsWith("/reader")) r.allHeaders().then(h => page.login = h.cookie); page.asked.push([r.frame() === page.mainFrame() ? "page" : "reader", r.url().replace(url, "")]); });
    await page.goto(url); await page.waitForSelector(".book");
    return page;
  };
  const shot = (page, name) => shots && page.screenshot({ path: `${shots}/${name}.png` });
  const openBook = async (page, title) => {
    await page.click(`.book[title="${title}"]`);
    await page.waitForFunction(() => document.getElementById("done").textContent);
    await page.waitForTimeout(300);
    return page.frames().find(f => f.url().endsWith("/reader"));
  };
  // The number of the first sentence that starts on the page now showing
  const sentence = frame => frame.evaluate(() => {
    const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), r = document.createRange();
    for (let n; (n = w.nextNode());) for (const m of n.data.matchAll(/sentence (\d+)/g)) { r.setStart(n, m.index); r.setEnd(n, m.index + 1); const b = r.getBoundingClientRect(); if (b.left >= 0 && b.left < innerWidth) return +m[1]; }
  });

  const small = await visit(phone), wide = await visit(desk, 300000);   // the desktop's clock is five minutes slow
  await small.waitForFunction(() => [...document.querySelectorAll("#books img")].filter(i => i.naturalWidth).length === 3); await shot(small, "phone-books"); await shot(wide, "desktop-books");
  let frame = await openBook(small, "A Plain Book");
  const first = await sentence(frame);
  ok("a book opens where it was left, in chapter 2", first > 1000 && first < 1100, true);
  await small.click("#next"); await small.click("#next"); await small.waitForTimeout(200);
  const phoneAt = await sentence(frame);
  ok("the reader page gets the login cookie, so the tunnel lets it in", small.login, "login=yes");
  ok("pages turn", phoneAt > first, true);
  await shot(small, "phone-reading");
  ok("every button fits on a phone", await small.evaluate(() => [...document.querySelectorAll("#box button")].filter(b => b.getBoundingClientRect().right > innerWidth).length), 0);
  const placeBefore = await small.evaluate(() => open.place);
  await small.click("#more"); await small.waitForTimeout(400);
  ok("bigger text keeps the place", [await frame.evaluate(() => pageOfLetter(letter) === page && pages), await small.evaluate(() => open.place)], [await frame.evaluate(() => pages), placeBefore]);
  await small.click("#close"); await small.waitForTimeout(500);
  frame = await openBook(wide, "A Plain Book");
  const seen = await frame.evaluate(n => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), r = document.createRange(); for (let t; (t = w.nextNode());) { const i = t.data.indexOf("sentence " + n); if (i >= 0) { r.setStart(t, i); r.setEnd(t, i + 1); const b = r.getBoundingClientRect(); return b.left >= 0 && b.left < innerWidth; } } }, phoneAt);
  ok("another device carries on from the same sentence", seen, true);
  await shot(wide, "desktop-reading");
  await wide.selectOption("#contents", { label: "Chapter 3" }); await wide.waitForTimeout(400);
  ok("contents jump to a chapter", await frame.evaluate(() => document.querySelector("h1").textContent), "Chapter 3");
  await frame.focus("body"); await wide.keyboard.press("ArrowLeft"); await wide.waitForTimeout(400);
  ok("arrow keys turn back to the last page of the one before", await frame.evaluate(() => document.querySelector("h1").textContent + " " + document.querySelector("img").naturalWidth), "Chapter 2 300");
  await wide.click("#close");

  // The hostile book. The first checks open it as a reader would.
  small.asked.length = small.said.length = 0;
  await small.evaluate(() => { window.told = []; addEventListener("message", e => told.push(!!e.data.pwned)); });
  frame = await openBook(small, "A Hostile Book");
  ok("the hostile book still shows its words", (await frame.textContent("#hello")).trim(), "Hostile text");
  for (const id of ["script", "app", "away"]) { await frame.evaluate(id => document.getElementById(id).click(), id); await small.waitForTimeout(150); }
  await small.waitForTimeout(1000);
  ok("none of its scripts ran", [await frame.evaluate(() => window.pwned || 0), await small.evaluate(() => told.includes(true))], [0, false]);
  ok("it asked for nothing", small.asked.filter(([who, what]) => what.includes("canary") || (who === "reader" && what !== "/reader" && !what.startsWith("blob:"))), []);
  ok("the page is still ours", [small.url().replace(url, "").replace(/#.*/, ""), frame.url().replace(url, "")], ["/", "/reader"]);
  await shot(small, "phone-hostile");
  // Then suppose our own cleaning missed something: put the attacks straight in, and even run code inside the frame.
  ok("uncleaned scripts are stopped by the browser", await frame.evaluate(async () => {
    const box = document.createElement("div");
    box.innerHTML = `<img src=x onerror="window.pwned=1"><svg onload="window.pwned=1"></svg><iframe srcdoc="<script>parent.pwned=1</scr` + `ipt>"></iframe><a id=j href="javascript:window.pwned=1">x</a>`;
    document.body.append(box);
    const s = document.createElement("script"); s.textContent = "window.pwned=1"; document.body.append(s);
    const f = document.createElement("script"); f.src = "/api/shelf"; document.body.append(f);
    location.href = "javascript:window.pwned=1";
    await new Promise(r => setTimeout(r, 500));
    return window.pwned || 0;
  }), 0);
  const tries = await frame.evaluate(async () => {
    const out = {}, attempt = async (name, f) => { try { await f(); out[name] = "WORKED"; } catch { out[name] = "stopped"; } };
    await attempt("read the shelf", async () => { await fetch("/api/shelf"); });
    await attempt("change something", async () => { await fetch("/api/keep", { method: "POST", mode: "no-cors", body: '{"keep":1}' }); });
    await attempt("read our page", async () => parent.document.body);
    await attempt("cookies", async () => document.cookie);
    await attempt("storage", async () => localStorage.length);
    await attempt("load a picture", () => new Promise((y, n) => { const i = new Image(); i.onload = y; i.onerror = n; i.src = "/cover/x?" + Math.random(); }));
    await attempt("open a window", async () => { if (!window.open("/")) throw 0; });
    await attempt("move the whole page", async () => { top.location.href = "/?canary"; });
    return Object.entries(out).filter(([, v]) => v !== "stopped").map(([k]) => k);
  });
  await small.waitForTimeout(300);
  ok("even code running in the frame can't reach the app", [tries, small.url().includes("canary")], [[], false]);
  await small.click("#close");

  // Playing
  await small.click("#tabpodcasts"); await wide.click("#tabpodcasts");
  const lists = page => page.evaluate(() => { const part = shelf.shows.flatMap(s => s.episodes.filter(e => e.at && !e.done)), fresh = shelf.shows.flatMap(s => s.episodes.filter(e => !e.at && !e.done)), when = [...fresh].map(e => e.when || 0).sort((a, b) => b - a).slice(0, 15);
    const rows = id => [...document.querySelectorAll(`#${id} .episode b`)].map(b => b.textContent), times = rows("fresh").map(t => Math.max(...fresh.filter(e => e.title === t).map(e => e.when || 0)));
    return [document.querySelector("#carry h3").textContent, rows("carry").length === part.length && part.length > 0, document.querySelector("#fresh h3").textContent, rows("fresh").length === Math.min(15, fresh.length) && fresh.length > 0, !rows("fresh").some(t => !fresh.some(e => e.title === t)), times[0] === when[0], $("shows").checkVisibility(), $("latest").scrollWidth <= innerWidth]; });
  ok("podcasts open on what is being listened to, then new episodes, newest first", await lists(small), ["Listening now", true, "New episodes", true, true, true, false, true]);
  await shot(small, "phone-podcasts"); await shot(wide, "desktop-podcasts");
  await small.click("#viewshows"); await wide.click("#viewshows");
  ok("the shows have their own page, with its own address", [await small.evaluate(() => [location.hash, $("latest").checkVisibility(), $("viewshows").getAttribute("aria-current")])], [["#podcasts/shows", false, "page"]]);
  await small.click("summary:has-text('The Test Garden')"); await wide.click("summary:has-text('The Test Garden')");
  await shot(small, "phone-shows"); await small.click("#viewlatest");
  await small.click("#carry button:has-text('Carry on')");
  await small.waitForFunction(() => document.getElementById("audio").currentTime > 30.6);
  ok("an episode carries on where it was left", await small.evaluate(() => { const a = document.getElementById("audio"); return a.currentTime < 40 && !a.paused; }), true);
  await small.selectOption("#speed", "2"); await small.click("#back"); await small.waitForTimeout(300);
  ok("speed and skip", await small.evaluate(() => { const a = document.getElementById("audio"); return [a.playbackRate, a.currentTime < 25]; }), [2, true]);
  ok("the lock screen knows what's playing", await small.evaluate(() => navigator.mediaSession.metadata.artist), "The Test Garden");
  await small.click("#on"); await small.waitForTimeout(300); await small.click("#play"); await small.waitForTimeout(800);
  await shot(small, "phone-playing");
  const at = await small.evaluate(() => document.getElementById("audio").currentTime);
  await wide.click("#viewlatest"); await wide.reload(); await wide.waitForSelector("#carry button:has-text('Carry on')"); await wide.click("#carry button:has-text('Carry on')");
  await wide.waitForFunction(() => playing.ready && playing.checked && audio.currentTime > 1);
  ok("another device carries on from there", Math.abs(await wide.evaluate(() => document.getElementById("audio").currentTime) - at) < 2, true);
  await wide.click("#viewshows"); await wide.click("summary:has-text('The Test Garden')");
  await shot(wide, "desktop-shows");
  // Both pages stay open and in view from here, so neither is told what the other does.
  await wide.evaluate(() => { document.getElementById("audio").currentTime = 20; }); await wide.waitForTimeout(500); await wide.click("#play"); await wide.waitForTimeout(500);
  await small.click("#play"); await small.waitForFunction(() => playing.checked); await small.waitForTimeout(300);
  ok("Play on a page left open goes on from the other device's place", await small.evaluate(() => { const t = document.getElementById("audio").currentTime; return t >= 20 && t < 25; }), true);
  await small.click("#play"); await small.waitForTimeout(500);
  await small.evaluate(() => jump(audio.currentTime + 5)); await small.waitForTimeout(1200);   // a small move while paused
  await wide.click("#play"); await wide.waitForTimeout(500);
  await wide.evaluate(() => { document.getElementById("audio").currentTime = 59; });
  await wide.waitForFunction(() => document.getElementById("audio").ended); await wide.waitForTimeout(800);
  ok("it stops at the end, and doesn't start another", await wide.evaluate(() => { const a = document.getElementById("audio"); return a.paused && a.ended; }), true);
  await small.click("#stop"); await small.waitForTimeout(500);
  ok("closing a page left open doesn't put back its old place", await small.evaluate(async () => { const e = (await (await fetch("api/shelf")).json()).shows.find(s => s.title === "The Test Garden").episodes[2]; return [e.done, e.at > 58]; }), [true, true]);

  // From the front page
  const list = await wide.evaluate(async () => (await fetch("api/new")).json());
  ok("the front page is told of episodes not started, newest first", [list.length > 0, list.every((e, i) => !i || e.at <= list[i - 1].at), await wide.evaluate(async list => { await load(); const fresh = shelf.shows.flatMap(s => s.episodes.filter(e => !e.at && !e.done && e.when).map(e => `#podcasts/play/${s.id}/${e.id}`)); return list.every(e => fresh.includes(e.open)); }, list)], [true, true, true]);
  const direct = await wide.context().newPage(); await direct.goto(url + "/" + list[0].open); await direct.waitForFunction(() => playing && playing.ready);
  ok("and can open one of them, once", await direct.evaluate(() => [document.getElementById("title").textContent, location.hash, document.getElementById("player").checkVisibility()]), [list[0].title, "#podcasts", true]);
  await direct.evaluate(() => stop()); await direct.close();

  // From a search: each kind of thing, at its own address, first on a new page and then on one already open
  const things = await wide.evaluate(async () => Promise.all(["a plain book", "a hostile book", "the test garden", "episode"].map(async q => (await (await fetch("api/find?q=" + encodeURIComponent(q))).json())[0])));
  const [plainBook, hostileBook, garden, episode] = things, context = wide.context();
  const seesBook = page => page.waitForFunction(() => $("done").textContent && open?.frame).then(() => page.evaluate(() => [open.id, $("box").open, location.hash]));
  const seesShow = page => page.waitForFunction(() => document.activeElement.matches("#shows summary")).then(() => page.evaluate(() => { const e = document.activeElement, b = e.getBoundingClientRect(); return [e.querySelector("b").textContent, e.parentNode.open, b.top > 0 && b.bottom < innerHeight, $("box").open, location.hash]; }));
  const seesEpisode = page => page.waitForFunction(() => playing?.ready && !audio.paused).then(() => page.evaluate(() => [playing.id, $("title").textContent, $("box").open, location.hash]));
  const wants = [[plain, true, "#books"], ["The Test Garden", true, true, false, "#podcasts/shows"], [episode.open.split("/").pop(), episode.title, false, "#podcasts"]];
  const fresh = []; for (const [thing, sees] of [[plainBook, seesBook], [garden, seesShow], [episode, seesEpisode]]) { const page = await context.newPage(); page.on("pageerror", e => wide.said.push(String(e))); await page.goto(url + "/" + thing.open); fresh.push(await sees(page)); await page.close(); }
  ok("what a search finds opens on a new page", fresh, wants);
  const there = await context.newPage(), follow = thing => there.evaluate(to => { const a = el("a", { href: to }); document.body.append(a); a.click(); a.remove(); }, thing.open);   // a click, whatever is on top
  there.on("pageerror", e => wide.said.push(String(e))); await there.goto(url + "/#podcasts"); await there.waitForSelector("#fresh .episode"); await there.evaluate(() => { $("words").value = "half a na"; });
  await follow(hostileBook); const other = await seesBook(there); await follow(plainBook); await there.waitForFunction(id => open?.id === id, plain); const opened = [await seesBook(there)];
  await there.waitForTimeout(500); ok("one book takes another's place", [other[0], await there.evaluate(() => [open?.id, document.querySelectorAll("#stage iframe").length])], [hostile, [plain, 1]]);
  await follow(garden); opened.push(await seesShow(there)); await follow(episode); opened.push(await seesEpisode(there));
  ok("and on a page already open", opened, wants);
  await follow(episode); await there.waitForTimeout(500); ok("asking again for what is playing doesn't stop it", await there.evaluate(() => [audio.paused, $("words").value]), [false, "half a na"]);
  await follow(garden); await seesShow(there); await there.goBack(); await there.waitForFunction(() => location.hash === "#podcasts" && $("latest").checkVisibility()); ok("Back goes back, and the sound goes on", await there.evaluate(() => audio.paused), false);
  await follow({ open: "#books/read/" + "0".repeat(8) + "-0000-4000-8000-" + "0".repeat(12) }); await there.waitForFunction(() => !$("note").hidden); ok("something since deleted says so", await there.evaluate(() => $("note").textContent), "That isn't here any more");
  await there.evaluate(() => stop()); await there.close();

  // Chapters. Each episode is played by the button beside its title.
  const pick = async (page, n) => { await page.click(`.episode:has(b:text-is("Episode ${n}")) button[aria-label="Play Episode ${n}"]:visible`); await page.waitForFunction(() => playing.ready && playing.chapters && playing.checked); };
  const now = page => page.evaluate(() => [Math.round(audio.currentTime), document.getElementById("chapter").textContent.slice(0, 18), chapter]);
  for (const page of [small, wide]) { await page.click("#viewshows"); await page.reload(); await page.waitForSelector("#shows summary"); await page.click("summary:has-text('Chapter Show')"); }
  await pick(small, 3); await small.click("#play");
  ok("before the first chapter it only says there are some", await small.evaluate(() => { audio.currentTime = 0; return new Promise(r => setTimeout(() => r([document.getElementById("chapter").textContent, chapter]), 500)); }), ["Chapters", -1]);
  await small.click("#later"); await small.waitForTimeout(300); await small.click("#later"); await small.waitForTimeout(300);
  ok("next chapter", await now(small), [21, "<b>The middle</b> ", 1]);
  await shot(small, "phone-chapter");
  ok("the player fits on a phone", await small.evaluate(() => [document.documentElement.scrollWidth, ...[...document.querySelectorAll("#player button:not([hidden]), #player select")].map(b => b.getBoundingClientRect()).filter(b => b.left < 0 || b.right > innerWidth || b.height < 44)]), [390]);
  await small.click("#chapter"); await shot(small, "phone-chapters");
  ok("the list has every chapter and its time, with this one marked", await small.evaluate(() => [...document.querySelectorAll("#chapters li button")].map(b => [b.firstChild.textContent, b.lastChild.textContent.slice(0, 18), b.getAttribute("aria-current")])), [["0:02", "The start", null], ["0:21", "<b>The middle</b> ", "true"], ["0:45", "The end", null]]);
  ok("and names are only ever text", await small.evaluate(() => document.querySelectorAll("#chapters li b, #chapters li img, #player b b").length + (window.pwned || 0)), 0);
  await small.click("#chapters li:last-child button"); await small.waitForTimeout(300);
  ok("tapping one goes there", [await now(small), await small.evaluate(() => [document.getElementById("chapters").open, document.getElementById("later").ariaDisabled])], [[45, "The end", 2], [false, "true"]]);
  await small.click("#earlier"); await small.waitForTimeout(300); ok("previous chapter", await now(small), [21, "<b>The middle</b> ", 1]);
  await small.evaluate(() => jump(30)); await small.waitForTimeout(300); await small.click("#earlier"); await small.waitForTimeout(300);
  ok("or back to the start of this one, once into it", await now(small), [21, "<b>The middle</b> ", 1]);
  await pick(wide, 2); await wide.click("#play"); await wide.focus("#chapter"); await wide.keyboard.press("Enter"); await wide.waitForTimeout(200);
  ok("by keyboard, the list opens at this chapter", await wide.evaluate(() => document.activeElement.textContent), "0:00Intro");
  await wide.keyboard.press("Tab"); await wide.keyboard.press("Enter"); await wide.waitForTimeout(300);
  ok("and goes to another, then back to the player", [await now(wide), await wide.evaluate(() => [document.activeElement.id, document.activeElement.ariaLabel])], [[20, "Guest & friend, at", 1], ["chapter", "Chapter: Guest & friend, at 10:30. Show all chapters"]]);
  await wide.keyboard.press("Enter"); await wide.waitForTimeout(200); await shot(wide, "desktop-chapters"); await wide.keyboard.press("Escape");
  await pick(wide, 1);
  ok("an episode without chapters shows nothing about them", await wide.evaluate(() => [document.getElementById("chapter").checkVisibility(), document.body.className]), [false, "playing"]);
  await small.click("#stop"); await wide.click("#stop");
  await small.click("#add"); await small.fill("#words", "garden"); await small.click("#ask button"); await small.waitForSelector("#found .episode");
  await shot(small, "phone-search");
  await small.click("#findclose"); await small.click("#tabbooks");
  // Shortcuts, with the shared site's own script
  if (!new URL(url).pathname.slice(1) || !fs.existsSync(hub)) console.log("NOT RUN  shortcuts: they need BASE_PATH and ../hub/tabs.js");
  else {
    const page = await visit(desk, 0, fs.readFileSync(hub, "utf8").replace("/* finds */ []", '["/shelf/"]')), key = async (...all) => { for (const k of all) { await page.keyboard.press(k); await page.waitForTimeout(300); } };
    const sound = () => page.evaluate(() => [audio.paused, audio.muted, audio.playbackRate, Math.round(audio.currentTime)]), box = () => page.evaluate(() => [$("box").open, size, document.activeElement.name || document.activeElement.tagName]);
    frame = await openBook(page, "A Plain Book"); await page.evaluate(() => { window.told = []; addEventListener("message", e => told.push(...Object.keys(e.data))); });
    const turned = async (...all) => { const was = await frame.evaluate(() => page); await key(...all); return await frame.evaluate(() => page) - was; };
    await frame.evaluate(() => turnTo(1));
    ok("each key turns one page", [await turned("ArrowRight"), await turned(" "), await turned("PageDown"), await turned("ArrowLeft", "PageUp"), await turned("ArrowDown"), await turned("ArrowUp"), await turned("Home", "End")], [1, 1, 1, -2, 1, -1, 0]);
    await page.focus("#more"); ok("and on our own buttons too", [await turned("ArrowRight"), await turned("ArrowLeft")], [1, -1]); await page.focus("#stage iframe");
    await key("+", "+", "-"); ok("text size", await box(), [true, 110, "IFRAME"]); await key("-");
    await page.evaluate(() => { told.length = 0; }); await key("a", "k", "m", "c", "1", "/", "[", "Delete", "Enter", "Control+a", "Alt+j"); ok("the sealed frame passes on no other key", await page.evaluate(() => told), []);
    await key("?"); ok("? lists the shortcuts from inside a book", await page.evaluate(() => document.querySelector("#shortcuts[open] dd").textContent), "Previous page"); await key("Escape");
    const id = await page.evaluate(() => open.id); ok("Esc closes only the list", await box(), [true, 100, "IFRAME"]); await key("Escape"); ok("then the book, back to its cover", await box(), [false, 100, id]);
    await page.evaluate(() => go("podcasts/shows")); await page.click("summary:has-text('Chapter Show')"); await pick(page, 2); await key("k"); ok("K pauses", (await sound())[0], true);
    await page.evaluate(() => jump(0)); await key("l"); const l = (await sound())[3]; await key("j"); const j = (await sound())[3]; await key("]", "]"); const next = (await sound())[3]; await key("["); ok("J, L and chapters", [l, j, next, (await sound())[3]], [30, 15, 40, 20]);
    await key("m", ">"); ok("mute and speed", [await sound(), await page.evaluate(() => $("unmute").checkVisibility())], [[true, true, 1.2, 20], true]); await key("m", "<");
    await key("c"); ok("chapters", await page.evaluate(() => [$("chapters").open, document.activeElement.lastChild.textContent]), [true, "Guest & friend, at 10:30"]); await key("c");
    await key("/"); await page.keyboard.type("jklm"); await page.waitForTimeout(200); ok("/ adds a podcast, and typing is only typing", [await page.evaluate(() => [$("words").value, $("find").open]), await sound()], [["jklm", true], [true, false, 1, 20]]);
    await page.click("#findclose"); wide.said.push(...page.said); await page.context().close();
  }
  // Places that can't be sent, then the page goes: the next visit sends them.
  await small.evaluate(() => { const real = fetch; window.fetch = (to, ...rest) => to.includes("api/place/") ? Promise.reject(new TypeError("offline")) : real(to, ...rest); });
  await openBook(small, "A Plain Book"); await small.click("#next"); await small.click("#next"); await small.waitForTimeout(300);
  const unsentPlace = await small.evaluate(() => open.place);
  await small.reload(); await small.waitForSelector(".book"); await small.waitForTimeout(500);
  ok("places wait for a connection, even if the page is closed", await small.evaluate(async () => [(await (await fetch("api/shelf")).json()).books.find(b => b.title === "A Plain Book").place, Object.keys(localStorage).filter(k => k.startsWith("place:")).length]), [unsentPlace, 0]);
  await shot(small, "phone-deleted");
  const books = await small.locator(".book").count();
  await small.click("#booksgone button"); await small.waitForFunction(n => document.querySelectorAll(".book").length === n, books + 1);
  ok("a deleted book can be put back from the list", await small.locator("#booksgone button").count(), 0);
  ok("no errors on either page", [...wide.said, ...small.said].filter(t => !/sandbox|Content Security Policy|canary|ERR_|Unsafe attempt|Blocked/i.test(t)), []);
  ok("the page asks for nothing outside its own path", strays, []);
  await browser.close();
  process.exit(bad);
})().catch(e => { console.log("FAIL browser tests stopped:", e.message); process.exit(1); });
