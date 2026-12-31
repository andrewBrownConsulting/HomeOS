// Uses the front page and the search box in a real browser, wide and as a phone, with made-up apps. Run by test.sh, or: node test-page.js [folder for screenshots]
const { chromium } = require(process.env.PLAYWRIGHT || "playwright"), fs = require("fs"), http = require("http"), shots = process.argv[2]
let bad = 0
const ok = (name, got, want) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS ${name}` : `FAIL ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1 }
const read = f => fs.readFileSync(__dirname + "/" + f, "utf8"), TABS = [["Home", "/"], ["Books", "/shelf/#books"], ["News", "/paper/"], ["Calendar", "/agenda/#calendar"], ["Contacts", "/agenda/#contacts"]], FINDS = ["/shelf/", "/paper/", "/agenda/"]
const say = {}, asked = []
const server = http.createServer(async (q, r) => {
  let body = ""; for await (const b of q) body += b
  const path = q.url.split("?")[0], json = (v, code = 200) => { r.writeHead(code, { "Content-Type": "application/json" }); r.end(JSON.stringify(v)) }
  asked.push([q.method, q.url, body])
  if (path === "/tabs.js") return r.writeHead(200, { "Content-Type": "text/javascript" }), r.end(read("tabs.js").replace("/* tabs */ []", JSON.stringify(TABS)).replace("/* finds */ []", JSON.stringify(FINDS)))
  if (path === "/api/hub") return json({ apps: ["agenda", "shelf", "paper"].map(name => ({ name, at: `/${name}/`, backup: Date.now() / 1000 })), memory: { used: 1e9, total: 4e9 }, disk: { used: 1e9, total: 4e9 }, box: null })
  if (say[path]) { const [v, wait = 0, code] = say[path](new URL(q.url, "http://x").searchParams, body); return setTimeout(() => json(v, code), wait) }
  if (path.includes("/api/")) return json([], path.endsWith("find") ? 200 : 404)
  r.writeHead(200, { "Content-Type": "text/html" }); r.end(read("index.html"))
})
const hit = (title, more) => ({ title, from: "", kind: "Book", at: null, picture: null, open: "#x", ...more })

;(async () => {
  await new Promise(done => server.listen(0, done)); const url = `http://localhost:${server.address().port}/`
  const browser = await chromium.launch(), said = []
  const visit = async (width, height, touch) => {
    const context = await browser.newContext({ viewport: { width, height }, hasTouch: !!touch, isMobile: !!touch, timezoneId: "Europe/London", locale: "en-GB" }), page = await context.newPage()
    page.on("pageerror", e => said.push(String(e))); await page.clock.setFixedTime(new Date("2026-03-18T21:30:00Z")); return page
  }
  const shot = (page, name) => shots && page.screenshot({ path: `${shots}/${name}.png` })
  const event = (title, a, b, more) => ({ title, place: "", allday: false, start: "2026-03-19T" + a, end: "2026-03-19T" + b, off: false, at: null, ...more })
  const day = (events, broken = []) => say["/agenda/api/events"] = () => [{ calendars: [{ count: events.length }], events, broken }]
  const card = page => page.evaluate(() => ["aheadhead", "aheadtext", "aheadnote", "aheadlink"].map(i => document.getElementById(i)).map(e => e.hidden ? null : e.textContent).concat([...document.querySelectorAll("#aheadlist > *")].map(e => e.textContent)))

  // Tomorrow
  const p = await visit(1100, 850)
  day([event("Lunch <b>", "12:30", "13:30", { place: "Café" }), event("Off", "08:00", "09:00", { off: true }), event("Fair", "", "", { allday: true, start: "2026-03-18", end: "2026-03-21" }), event("Party", "", "01:00", { start: "2026-03-18T20:00" }), event("Bus", "23:50", "", { end: "2026-03-20T06:00" })], [{}])
  say["/paper/api/ahead"] = () => [{ text: "You have the fair all day.\n\nLunch is at 12:30." }]
  await p.goto(url); await p.waitForFunction(() => document.getElementById("aheadtext").textContent.startsWith("You have"))
  const list = ["All day", "Fair", "Until 01:00", "Party", "12:30 – 13:30", "Lunch <b>, Café", "23:50", "Bus"]
  ok("tomorrow, written up, with the calendar's own list below", await card(p), ["Tomorrow, Thursday 19 March", "You have the fair all day.\n\nLunch is at 12:30.", "One event around then can't be read, so look in the calendar too.", "Open the calendar", ...list]); await shot(p, "home")
  const sent = asked.filter(a => a[1] === "/paper/api/ahead"); ok("only what is needed is sent", [sent.length, JSON.parse(sent[0][2]).day, Object.keys(JSON.parse(sent[0][2]).events[0])], [1, "2026-03-19", ["title", "place", "allday", "start", "end"]])
  await p.evaluate(() => show()); await p.waitForTimeout(200); ok("not asked again for the same day", asked.filter(a => a[1] === "/paper/api/ahead").length, 1)
  const asks = () => asked.filter(a => a[1] === "/paper/api/ahead").length, tile = page => page.evaluate(() => Math.round(document.querySelector("#apps").getBoundingClientRect().top))
  day([event("Ball", "20:00", "", { end: "2026-03-20T00:00" }), event("Shift", "00:00", "", { end: "2026-03-20T00:00" })]); await p.evaluate(() => show()); await p.waitForFunction(() => /Ball/.test(document.getElementById("aheadlist").textContent)); ok("until midnight", (await card(p)).slice(4).includes("20:00 – 00:00") && (await card(p)).slice(4).includes("All day"), true)
  say["/paper/api/ahead"] = () => [{}, 0, 503]; day([event("Dentist", "09:00", "09:30")]); await p.evaluate(() => show()); await p.waitForFunction(() => document.getElementById("aheadtext").hidden)
  ok("without Claude there is the list", (await card(p)).slice(1), [null, null, "Open the calendar", "09:00 – 09:30", "Dentist"])
  const n = asks(); say["/paper/api/ahead"] = () => [{ text: "The dentist is at 09:00, and the rest of the day is clear. ".repeat(3) }, 600]; await p.evaluate(() => show()); await p.waitForFunction(() => /Writing/.test(document.getElementById("aheadtext").textContent)); const was = await tile(p); await p.waitForFunction(() => /dentist/.test(document.getElementById("aheadtext").textContent)); ok("it asks again after a failure, and the apps stay where they were", [asks() - n, await tile(p) - was], [1, 0])
  say["/agenda/api/events"] = () => [{ calendars: [{ count: 3 }], events: [], broken: [] }]; await p.evaluate(() => show()); await p.waitForFunction(() => /Nothing/.test(document.getElementById("aheadtext").textContent)); ok("an empty day", (await card(p)).slice(1), ["Nothing in the calendar.", null, "Open the calendar"])
  day([]); await p.reload(); await p.waitForFunction(() => /empty/.test(document.getElementById("aheadtext").textContent)); ok("an empty calendar", (await card(p)).slice(1), ["Your calendar is still empty.", null, "Add something, or bring in your calendar"])
  say["/agenda/api/events"] = () => [{}, 0, 503]; await p.reload(); await p.waitForFunction(() => /reached/.test(document.getElementById("aheadtext").textContent)); ok("the calendar away", (await card(p)).length, 4)

  // The search box
  say["/shelf/api/find"] = s => [s.get("q") === "nothing" ? [] : [hit("Old bridges <i>", { from: "A. Author", picture: "none.jpg", open: "#books/1" })], s.get("q") === "br" ? 900 : 0]
  say["/paper/api/find"] = s => [s.get("q") === "nothing" ? [] : [hit("Bridge opens", { kind: "News", open: "#2026-03-18/1" })]]
  const rows = page => page.locator("#finder li b").allTextContents(), told = page => page.locator("#finder [role=status]").textContent(), type = async (page, t) => { await page.getByRole("textbox", { name: "Search everything" }).fill(t) }
  await p.keyboard.press("Control+k"); await p.waitForSelector("#finder[open]"); await p.keyboard.type("bridge"); await p.waitForFunction(() => document.querySelectorAll("#finder li").length === 2)
  ok("every app's, the best first, as plain text", [await rows(p), await told(p), await p.locator("#finder small").allTextContents()], [["Bridge opens", "Old bridges <i>"], "", ["News", "Book · A. Author"]]); await shot(p, "find")
  ok("a missing picture leaves its word", await p.locator("#finder img").count(), 0)
  await p.keyboard.press("ArrowDown"); await p.keyboard.press("ArrowDown"); const second = await p.evaluate(() => document.activeElement.getAttribute("href")); await p.keyboard.press("ArrowUp"); await p.keyboard.press("ArrowUp"); ok("arrows go down and back up", [second, await p.evaluate(() => document.activeElement.tagName)], ["/shelf/#books/1", "INPUT"])
  await type(p, "br"); await p.waitForFunction(() => document.querySelectorAll("#finder li").length === 1); await p.waitForFunction(() => document.querySelectorAll("#finder li").length === 2); ok("a slow one comes below", await rows(p), ["Bridge opens", "Old bridges <i>"])
  await type(p, "nothing"); await p.waitForFunction(() => /Nothing/.test(document.querySelector("#finder [role=status]").textContent)); ok("nothing found", [await rows(p), await told(p)], [[], "Nothing found for “nothing”."])
  say["/shelf/api/find"] = () => [{}, 0, 503]; await type(p, "bridges"); await p.waitForFunction(() => /reached/.test(document.querySelector("#finder [role=status]").textContent)); ok("one away, the others still there", [await rows(p), await told(p)], [["Bridge opens"], "Books can't be reached right now. If you were logged out, reload the page."])
  await p.keyboard.press("Escape"); ok("Escape closes it", await p.locator("#finder[open]").count(), 0); await p.keyboard.press("?"); ok("it is among the shortcuts", /K.*Search everything/.test(await p.locator("#shortcuts").textContent()), true); await p.keyboard.press("Escape")
  await p.getByRole("button", { name: "Search everything" }).click(); ok("what was typed is still there", await p.getByRole("textbox", { name: "Search everything" }).inputValue(), "bridges"); await p.waitForSelector("#finder li"); await p.getByRole("textbox", { name: "Search everything" }).press("Enter"); await p.waitForURL("**/paper/#2026-03-18/1"); ok("Enter opens the first", true, true)

  const small = await visit(390, 780, true); day([event("Dentist", "09:00", "09:30", { place: "A very long street name that goes on and on, Birmingham" })]); await small.goto(url); await small.waitForSelector("#aheadlist dd"); await shot(small, "phone")
  await small.getByRole("button", { name: "Search everything" }).tap(); await type(small, "bridge"); await small.waitForSelector("#finder li"); await shot(small, "phone-find")
  ok("nothing sticks out on a phone", await small.evaluate(() => [document.documentElement.scrollWidth, document.getElementById("finder").scrollWidth <= innerWidth, getComputedStyle(document.querySelector("#tabs .keys")).display]), [390, true, "none"])
  ok("no errors on the page", said, []); await browser.close(); server.close(); process.exit(bad)
})().catch(e => { console.log("FAIL", e.message.slice(0, 1200)); process.exit(1) })
