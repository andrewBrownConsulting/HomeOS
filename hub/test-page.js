// Uses the front page and the search box in a real browser, wide and as a phone, with made-up apps. Run by test.sh, or: node test-page.js [folder for screenshots]
const { chromium } = require(process.env.PLAYWRIGHT || "playwright"), fs = require("fs"), http = require("http"), shots = process.argv[2]
let bad = 0
const ok = (name, got, want) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS ${name}` : `FAIL ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1 }
const read = f => fs.readFileSync(__dirname + "/" + f, "utf8"), TABS = [["Home", "/"], ["Books", "/shelf/#books"], ["News", "/paper/"], ["Calendar", "/agenda/#calendar"], ["Contacts", "/agenda/#contacts"]], FINDS = ["/shelf/", "/paper/", "/agenda/"]
const say = {}, asked = []; let ASKS = "", TOOLS = []
const server = http.createServer(async (q, r) => {
  let body = ""; for await (const b of q) body += b
  const path = q.url.split("?")[0], json = (v, code = 200) => { r.writeHead(code, { "Content-Type": "application/json" }); r.end(JSON.stringify(v)) }
  asked.push([q.method, q.url, body])
  if (path === "/tabs.js") return r.writeHead(200, { "Content-Type": "text/javascript" }), r.end(read("tabs.js").replace("/* tabs */ []", JSON.stringify(TABS)).replace("/* finds */ []", JSON.stringify(FINDS)).replace('/* asks */ ""', JSON.stringify(ASKS)).replace("/* tools */ []", JSON.stringify(TOOLS)))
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

  // The assistant. Claude and the apps are made up, the way they talk is real
  ASKS = "/paper/"; TOOLS = [["/agenda/", "Calendar and Contacts"], ["/shelf/", "Books and Podcasts"]]; const calls = [], turns = []; let replies = [], slow = 0, done = 0
  const schema = { type: "object", properties: {} }, tool = (name, readOnlyHint) => ({ name, title: name, description: name + ".", inputSchema: schema, annotations: { readOnlyHint } })
  const rpc = tools => (_, body) => { const q = JSON.parse(body), result = r => [{ jsonrpc: "2.0", id: q.id, result: { resultType: "complete", ...r } }]; calls.push([q.method, q.params.name, q.params])
    if (q.method === "tools/list") return result({ tools })
    if (q.params.name === "find") return result({ isError: false, content: [{ type: "text", text: '[{"title": "Dentist", "open": "/agenda/#calendar/1"}]' }] })
    if (q.params.inputResponses?.yes?.action === "accept" && q.params.requestState === "s1") { done++; return result({ isError: false, content: [{ type: "text", text: "added" }] }) }
    return result({ resultType: "input_required", requestState: "s1", inputRequests: { yes: { method: "elicitation/create", params: { mode: "form", message: q.params.arguments.long ? "Make a new note called “Long”?\n\n" + Array.from({ length: 80 }, (_, i) => "line " + i).join("\n") : "Add “Tea <b>” on Friday 20 March at 15:00?", requestedSchema: schema } } } }) }
  say["/agenda/mcp"] = rpc([tool("find", true), tool("add", false)]); say["/shelf/mcp"] = rpc([tool("find", true)])
  say["/paper/api/ask"] = (_, body) => { turns.push(JSON.parse(body)); return [replies.shift() || { error: "busy" }, slow] }
  say["/shelf/api/find"] = say["/paper/api/find"] = s => [s.get("q") === "bridge" ? [hit("Bridge")] : []]
  const wants = (...uses) => ({ more: true, content: [{ type: "thinking", thinking: "", signature: "x" }, ...uses.map(([id, name, input = {}]) => ({ type: "tool_use", id, name, input }))] }), text = t => ({ more: false, content: [{ type: "text", text: t }] })
  const log = page => page.locator("#talk > *:not(button):not([hidden])").allInnerTexts(), waits = (page, t) => page.waitForFunction(t => document.getElementById("talk").innerText.includes(t), t)
  const ask = async (page, t) => { await page.locator("#finder input").fill(t); await page.keyboard.press("Enter") }
  const q = await visit(1100, 850); day([event("Dentist", "09:00", "09:30")]); await q.goto(url); await q.keyboard.press("Control+k")
  replies = [wants(["a", "agenda__find", { words: "dentist" }], ["b", "shelf__find"]), text("Your [Dentist](/agenda/#calendar/1) is at **09:00** <i>.\n\n- one\n- [two](https://evil.example/x) [three](/nowhere/) [four](javascript:alert(1))")]
  await ask(q, "when is the dentist?"); await waits(q, "one")
  ok("an answer with what it looked in", await log(q), ["when is the dentist?", "Looked in Calendar and Contacts", "Looked in Books and Podcasts", "Your Dentist is at 09:00 <i>.\n\none\ntwo three four)"])
  ok("links only to this site's apps", await q.locator("#talk a").evaluateAll(l => l.map(a => a.getAttribute("href"))), [url + "agenda/#calendar/1"]); await shot(q, "talk")
  ok("Claude gets the tools, the time and the page", [turns[0].tools.map(t => t.name), turns[0].messages[0].content[0].text], [["agenda__find", "agenda__add", "shelf__find"], "(Wednesday, 18 March 2026 at 21:30, Europe/London. The page: HomeOS, /)\n\nwhen is the dentist?"])
  ok("the results go back in order", turns[1].messages[2].content.map(b => [b.tool_use_id, b.type, !!b.is_error]), [["a", "tool_result", false], ["b", "tool_result", false]])
  replies = [wants(["c", "agenda__add", { title: "Tea" }]), text("It's in.")]; await ask(q, "add tea"); await q.waitForSelector("#talk .check")
  ok("it asks first, in the app's words", [await q.locator("#talk .check p").innerText(), done, await q.evaluate(() => document.activeElement.textContent)], ["Add “Tea <b>” on Friday 20 March at 15:00?", 0, "No"]); await shot(q, "consent")
  await q.getByRole("button", { name: "Yes, do it" }).click(); await waits(q, "It's in."); ok("after a yes it is done once", [done, turns.at(-1).messages.at(-1).content[0].content[0].text, (await log(q)).slice(-3)], [1, "added", ["add tea", "Calendar and Contacts: done", "It's in."]])
  const before = JSON.stringify(turns.at(-1).messages); replies = [wants(["d", "agenda__add"]), text("Left as it was.")]; await ask(q, "add more tea"); await q.getByRole("button", { name: "No", exact: true }).click(); await waits(q, "Left as")
  ok("after a no nothing is done", [done, turns.at(-1).messages.at(-1).content[0].is_error, (await log(q)).at(-2)], [1, true, "You said no. Nothing was changed."]); ok("what was said before stays as it was", JSON.stringify(turns.at(-1).messages).startsWith(before.slice(0, -1)), true)
  replies = [wants(["e", "agenda__add"])]; await ask(q, "and again"); await q.waitForSelector("#talk .check"); await q.reload(); await q.keyboard.press("Control+k"); ok("the chat is still there on the next page, but not the question", [(await log(q)).length > 5, await q.locator("#talk .check").count()], [true, 0])
  replies = [text("Fine.")]; await ask(q, "never mind"); await waits(q, "Fine."); ok("what was left open counts as not done", [done, turns.at(-1).messages.at(-1).content.map(b => [b.type, !!b.is_error])], [1, [["tool_result", true], ["text", false]]])
  replies = []; await ask(q, "hello"); await waits(q, "Claude is busy"); replies = [text("Hello again.")]; await q.getByRole("button", { name: "Try again" }).click(); await waits(q, "Hello again."); ok("trying again sends it once", turns.at(-1).messages.at(-1).content.length, 1)
  replies = [text("**[Bridge](/agenda/#x)** and [Building [4K] \\[Live\\]](/shelf/#y) and **so**")]; await ask(q, "links"); await waits(q, "Building"); ok("bold links, and brackets in a title", [(await log(q)).at(-1), await q.locator("#talk .says").last().locator("a").evaluateAll(l => l.map(a => a.getAttribute("href")))], ["Bridge and Building [4K] [Live] and so", [url + "agenda/#x", url + "shelf/#y"]])
  replies = [wants(["g1", "agenda__add", { n: 1 }], ["g2", "agenda__add", { n: 2 }]), text("One of them.")]; done = 0; await ask(q, "add two"); const yes = q.getByRole("button", { name: "Yes, do it" }); await yes.click(); await q.waitForFunction(() => document.querySelector("#talk .check .blue")?.disabled)
  const spot = await yes.boundingBox(); await q.mouse.click(spot.x + 9, spot.y + 9); await q.waitForTimeout(900); ok("a second tap is not a yes to the next question", [done, await q.locator("#talk .check").count()], [1, 1]); await q.getByRole("button", { name: "No", exact: true }).click(); await waits(q, "One of them.")
  replies = [text("Late.")]; slow = 3000; await ask(q, "leaving"); await q.waitForTimeout(200); await q.reload(); slow = 0; replies = [text("Here it is.")]; await q.keyboard.press("Control+k"); await waits(q, "There is no answer yet."); await q.getByRole("button", { name: "Try again" }).click(); await waits(q, "Here it is."); ok("one that was left can be asked again", turns.at(-1).messages.at(-1).content.length, 1)
  replies = [{ error: "refused" }]; await ask(q, "old rules"); await waits(q, "Start a new one."); ok("a chat that can't go on says so", await q.getByRole("button", { name: "Try again" }).count(), 0); replies = [text("Fine again.")]; await ask(q, "go on"); await waits(q, "Fine again.")
  slow = 5000; await ask(q, "slow"); await q.getByRole("button", { name: "Stop" }).click(); await waits(q, "Stopped."); slow = 0; await q.getByRole("button", { name: "New chat" }).click()
  await ask(q, "bridge"); await q.waitForFunction(() => !document.querySelector("#finder[open]")); ok("Enter still opens the best hit", new URL(q.url()).hash, "#x")
  say["/shelf/api/find"] = s => [s.get("q") === "bridge" ? [hit("Bridge")] : s.get("q") === "dentist" ? [hit("Dentist", { open: "#d" })] : [], 100]; say["/paper/api/find"] = () => [[]]
  await q.keyboard.press("Control+k"); await q.locator("#finder input").fill("bridge"); await q.waitForFunction(() => /Bridge/.test(document.querySelector("#finder li")?.textContent)); await ask(q, "dentist"); await q.waitForFunction(() => !document.querySelector("#finder[open]")); ok("Enter right after typing opens what was typed, not the old hit", new URL(q.url()).hash, "#d")

  await small.reload(); replies = [wants(["f", "agenda__add"])]; await small.getByRole("button", { name: "Search or ask" }).tap(); await small.locator("#finder input").fill("add tea please"); await small.getByRole("button", { name: "Ask", exact: true }).tap(); await small.waitForSelector("#talk .check"); await shot(small, "phone-talk")
  ok("the chat fits a phone", await small.evaluate(() => [document.documentElement.scrollWidth, document.getElementById("finder").scrollWidth <= innerWidth, document.querySelector("#finder input").offsetWidth > 120]), [390, true, true])
  await small.getByRole("button", { name: "No", exact: true }).tap(); replies = [wants(["h", "agenda__add", { long: true }]), text("Saved.")]; await small.waitForFunction(() => document.querySelector("#finder .blue").textContent === "Send"); await small.locator("#finder input").fill("a long note"); await small.getByRole("button", { name: "Send", exact: true }).tap(); await small.waitForSelector("#talk .check"); await small.waitForTimeout(900); await shot(small, "phone-long")
  const inView = () => small.evaluate(() => { const t = document.getElementById("talk").getBoundingClientRect(), all = [...document.querySelectorAll("#talk .check > small:first-child, #talk .check p, #talk .check button")]; return [all.every(e => { const r = e.getBoundingClientRect(); return r.top >= t.top - 1 && r.bottom <= Math.min(t.bottom, innerHeight) + 1 }), document.querySelector("#talk .check p + p").scrollTop, document.querySelector("#talk .check .blue").disabled] })
  ok("a long text is shown from its start, with the question and the buttons, and no yes yet", await inView(), [true, 0, true]); await small.evaluate(() => { const p = document.querySelector("#talk .check p + p"); p.scrollTop = p.scrollHeight }); await small.waitForFunction(() => !document.querySelector("#talk .check .blue").disabled); await small.getByRole("button", { name: "Yes, do it" }).tap(); await waits(small, "Saved."); ok("after reading it to its end he can say yes", turns.at(-1).messages.at(-1).content[0].is_error || false, false)
  {   // Settings, for Claude
  const c = await browser.newPage({ viewport: { width: 390, height: 844 } }); c.on("pageerror", e => said.push(e.message)); c.on("dialog", d => d.accept())
  const app = (name, more = {}) => ({ name, spent: 0, monthly: 5, working: false, at: null, trouble: "", ...more }), sent = []; let away = false
  let has = { set: false, apps: [app("paper", { monthly: 10 }), app("watch"), app("cards")] }
  await c.route("**/api/hub", r => r.fulfill({ json: { apps: [{ name: "claude", at: "/claude/", backup: null }], memory: { used: 1, total: 4 }, disk: { used: 1, total: 4 }, box: null } }))
  await c.route("**/claude/api/key", r => {
    if (away) return r.fulfill({ status: 502, body: "x" })
    if (r.request().method() === "GET") return r.fulfill({ json: has })
    const { key } = r.request().postDataJSON(); sent.push([key, r.request().headers()["x-homeos"]])
    if (key === "bad") return r.fulfill({ status: 422, json: { error: "Claude doesn't know this key." } })
    has = { ...has, set: !!key }; r.fulfill({ json: has })
  })
  const uses = () => c.locator("#uses > *").allInnerTexts().then(l => l.map(t => t.replace(/\s+/g, " ").trim())), told = t => c.waitForFunction(t => document.getElementById("told").textContent.startsWith(t), t)
  const again = async () => { await c.goto("about:blank"); await c.goto(url + "#settings"); await c.locator("#uses > *").first().waitFor() }
  await again(); ok("without a key every app is off, and there's none to remove", [(await uses()).slice(0, 3), await c.locator("#drop").isVisible()], [["News, the assistant and Tomorrow Off", "Videos Off", "Flash Cards Off"], false])
  await c.locator("#key").fill("bad"); await c.locator("#keep").click(); await told("Claude doesn't know this key."); ok("a wrong key is refused", (await uses())[0], "News, the assistant and Tomorrow Off")
  await c.locator("#key").fill("sk-ant-x"); await c.locator("#keep").click(); await told("Saved."); ok("one key for all, sent once and gone from the page", [sent.at(-1), await c.locator("#key").inputValue(), (await uses())[1]], [["sk-ant-x", "1"], "", "Videos Ready · $0.00 of $5.00 used this month"])
  has.apps = [app("paper", { monthly: 10, spent: 1.5, working: true, at: Date.now() / 1000 }), app("watch", { spent: 5, trouble: "money", at: Date.now() / 1000 - 7200 }), app("cards")]; await again()
  const l = await uses(); ok("what each app does, spends and runs into", [l[0], l[1].startsWith("Videos Last used "), l[1].includes("$5.00 of $5.00 used this month"), l[1].includes("This month's money is used up"), l[2]], ["News, the assistant and Tomorrow Working now · $1.50 of $10.00 used this month", true, true, true, "Flash Cards Ready · $0.00 of $5.00 used this month"])
  ok("and all of them together", /^All together .*\$6\.50 of \$20\.00/.test(l[3]), true); ok("Claude's Settings fit a phone", await c.evaluate(() => document.documentElement.scrollWidth), 390); await shot(c, "settings-claude")
  await c.locator("#drop").click(); await told("Removed"); ok("removed for all", [sent.at(-1)[0], (await uses())[2]], ["", "Flash Cards Off"])
  away = true; await again(); ok("the service being away is said", (await uses())[0].startsWith("Claude service Can't be reached right now"), true); await shot(c, "settings-claude-away")
  }

  {   // Settings, for Mail
  const m = await browser.newPage({ viewport: { width: 390, height: 844 } }); m.on("pageerror", e => said.push(e.message)); m.on("dialog", d => d.accept())
  let has = { set: false, own: false, user: "", error: null, busy: false }; const sent = []
  await m.route("**/api/hub", r => r.fulfill({ json: { apps: [{ name: "mail", at: "/mail/", backup: null }], memory: { used: 1, total: 4 }, disk: { used: 1, total: 4 }, box: null } }))
  await m.route("**/mail/api/account", r => {
    if (r.request().method() === "GET") return r.fulfill({ json: has })
    const b = r.request().postDataJSON(); sent.push([b, r.request().headers()["x-homeos"]])
    if (b.password === "bad") return r.fulfill({ status: 422, json: { error: "It was refused." } })
    has = b.user ? { set: true, own: true, user: b.user, error: null, busy: true } : { set: false, own: false, user: "", error: null, busy: false }; r.fulfill({ json: has })
  })
  const told = t => m.waitForFunction(t => document.getElementById("mailtold").textContent.startsWith(t), t), is = () => m.locator("#mailis").innerText()
  await m.goto(url + "#settings"); await m.waitForFunction(() => /Connect your/.test(document.getElementById("mailis").textContent)); ok("no account to remove yet", await m.locator("#leave").isVisible(), false)
  await m.locator("#address").fill(" me@x.example "); await m.locator("#join").click(); ok("no password, nothing sent", [sent.length, await m.evaluate(() => document.activeElement.id)], [0, "pass"])
  await m.locator("#pass").fill("bad"); await m.locator("#join").click(); await told("It was refused."); ok("after a refusal the address is still there", await m.locator("#address").inputValue(), " me@x.example ")
  await m.locator("#pass").fill("abcd efgh"); await m.locator("#join").click(); await told("Connected."); ok("connected", [sent.at(-1), await is(), await m.locator("#pass").inputValue()], [[{ user: "me@x.example", password: "abcd efgh", imap: "", smtp: "" }, "1"], "me@x.example is connected. Taking in your mail…", ""])
  ok("Settings fits a phone", await m.evaluate(() => document.documentElement.scrollWidth), 390); await shot(m, "settings-mail")
  await m.locator("#leave").click(); await told("Removed"); ok("removed", [sent.at(-1)[0], await is()], [{ user: "" }, "Connect your email to read, search and answer it here."])
  }

  ok("no errors on the page", said, []); await browser.close(); server.close(); process.exit(bad)
})().catch(e => { console.log("FAIL", e.message.slice(0, 1200)); process.exit(1) })
