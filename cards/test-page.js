// The page in a real browser. Run by test.py: node test-page.js ADDRESS TEST-FILES
const { chromium } = require(process.env.PLAYWRIGHT || "playwright"), [url, files] = process.argv.slice(2), shots = process.env.SHOTS
const path = require("path"), fs = require("fs")
let bad = 0, last; const said = []
const ok = (name, got, want = true) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS page: ${name}` : `FAIL page: ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1 }
;(async () => {
  const browser = await chromium.launch({ channel: process.env.CHANNEL }), page = await browser.newPage({ viewport: { width: 1100, height: 800 }, deviceScaleFactor: 2 }); page.setDefaultTimeout(8000); last = page
  page.on("pageerror", e => said.push(String(e))); page.on("console", m => /Content Security|Refused to/.test(m.text()) && said.push(m.text())); page.on("dialog", d => d.accept())
  const tabs = fs.readFileSync(path.join(__dirname, "../hub/tabs.js"), "utf8").replace("/* tabs */ []", JSON.stringify([["Home", "/"], ["News", "/paper/"], ["Flash Cards", new URL(url).pathname]]))
  await page.route("**/tabs.js", r => r.fulfill({ contentType: "text/javascript", body: tabs }))   // the front page serves it
  const shot = async n => shots && page.screenshot({ path: path.join(shots, n + ".png") }), state = () => page.locator("#state [role=status]").innerText(), text = s => page.locator(s).innerText()
  const withTabs = new URL(url).pathname !== "/"

  await page.goto(url); await page.click("#first"); await page.locator("#edit").waitFor(); await shot("empty")
  await page.fill("#where", "Spanish"); await page.click("#ef"); await page.keyboard.type("hola"); await page.click("#eb"); await page.keyboard.type("hello"); await page.check("#both"); await shot("add"); await page.click("#save")
  await page.waitForFunction(() => /2 cards added/.test(document.querySelector("#edithead").textContent)); ok("the boxes are empty for the next one", [await text("#ef"), await page.evaluate(() => document.activeElement.id)], ["", "ef"])
  await page.uncheck("#both"); await page.click("#save"); await page.locator("#wrong").waitFor(); ok("an empty card is refused", await text("#wrong"), "A card needs a front and a back")
  await page.keyboard.press("Tab"); await page.click("#ef"); await page.keyboard.type("flag "); await page.setInputFiles("#media", { name: "a.png", mimeType: "image/png", buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64") }); await page.locator("#ef img").waitFor()
  await page.click("#eb"); await page.keyboard.type("Spain"); await page.keyboard.press("Control+Enter"); await page.waitForFunction(() => /3 cards added/.test(document.querySelector("#edithead").textContent)); await page.click("#cancel")
  await page.locator("#decks .row").waitFor(); ok("the deck is there, with what is left", [await text("#decks .open"), await state()], ["Spanish\n3 new · 3 cards", "3 cards left: 3 new"]); await shot("decks")

  await page.locator("#decks button", { hasText: /^Study$/ }).click(); await page.locator("#study").waitFor(); ok("only the front is shown", [await text("#front"), await page.locator("#answer").isVisible()], ["hola", false]); await shot("front")
  await page.keyboard.press("Space"); await page.locator("#answer").waitFor(); ok("Space shows the answer, and what each button does", [await text("#answer"), (await page.locator("#rate button").allInnerTexts()).slice(0, 3)], ["hello", ["Again\n1 min", "Hard\n6 min", "Good\n10 min"]]); await shot("answer")
  await page.waitForTimeout(250); await page.keyboard.press("Space"); await page.waitForFunction(() => document.querySelector("#front").textContent === "hello"); ok("Space again is Good", await text("#left"), "1 still learning\n2 new")
  await page.keyboard.press("Space"); await page.locator("#answer").waitFor(); await page.waitForTimeout(250)
  if (withTabs) await page.keyboard.press("4"); else await page.locator("#rate button").nth(3).click()
  await page.locator("#front img").waitFor(); ok("and Easy, on to the picture", await page.locator("#front img").evaluate(i => i.naturalWidth), 1)
  await page.click("#undo"); await page.waitForFunction(() => document.querySelector("#front").textContent === "hello"); ok("undo brings the last one back", true)
  await page.route("**/api/answer/**", r => r.abort()); await page.click("#show"); await page.waitForTimeout(250); await page.locator("#rate button").nth(3).click(); await page.locator("#note").waitFor()
  ok("a lost connection loses no answer", [/isn't saved yet/.test(await text("#note")), await text("#front")], [true, "hello"]); await page.unroute("**/api/answer/**"); await page.locator("#rate button").nth(3).click(); await page.locator("#front img").waitFor()
  await page.click("#fix"); await page.locator("#edit").waitFor(); await page.click("#eb"); await page.keyboard.press("End"); await page.keyboard.type("!"); await page.click("#save"); await page.locator("#edit").waitFor({ state: "hidden" })
  await page.click("#show"); await page.locator("#answer").waitFor(); ok("a card can be put right while studying", await text("#answer"), "Spain!")
  await page.waitForTimeout(250); await page.locator("#rate button").nth(3).click(); await page.waitForFunction(() => document.querySelector("#front").textContent === "hola"); await page.click("#show"); await page.waitForTimeout(250); await page.locator("#rate button").nth(2).click()
  await page.locator("#done").waitFor(); ok("done for today", await text("#donehead"), "Done for today"); await shot("done"); await page.waitForFunction(() => /All done\. The next card/.test(document.querySelector("#state").textContent)); ok("the status says when the next one is due", true); await page.click("#doneback")

  await page.setInputFiles("#pick", [{ name: "new.apkg", mimeType: "", buffer: fs.readFileSync(path.join(files, "new.apkg")) }, { name: "broken.apkg", mimeType: "", buffer: Buffer.from("no") }]); await page.waitForFunction(() => imports.length === 2 && imports.every(i => ["done", "failed"].includes(i.state)))
  await page.waitForFunction(() => document.querySelectorAll("#decks .row").length === 3); ok("an Anki deck comes in, and a broken one says why", [await page.locator("#way .row").allInnerTexts().then(t => t.map(x => x.split("\n")[1]).sort()), (await state()).startsWith("Imports: broken.apkg")], [["7 cards added", "This isn't an Anki file, or it was cut short"], true]); await shot("imported")
  await page.click("#state"); ok("the status lists every part", await page.locator("#parts b").allInnerTexts(), ["Today", "Imports", "Space"]); await shot("status"); await page.click("#statesclose")
  for (let n = 2; n--;) { await page.locator("#way button", { hasText: "Dismiss" }).first().click(); await page.waitForFunction(n => document.querySelectorAll("#way .row").length === n, n) }
  await page.locator("#decks .open", { hasText: "Verbs" }).click(); await page.locator("#cards .row").first().waitFor(); ok("a deck lists its cards", await page.locator("#cards b").allInnerTexts().then(t => t.sort()), ["paused", "to be"])
  await page.fill("#seek", "estar"); await page.waitForFunction(() => document.querySelectorAll("#cards .row").length === 1); await page.locator("#cards .open").click(); await page.click("#remove"); await page.locator("#edit").waitFor({ state: "hidden" }); await page.fill("#seek", ""); await page.locator("#lost").waitFor(); await page.click("#lost summary"); await page.locator("#lostlist button").click(); await page.waitForFunction(() => document.querySelectorAll("#cards .row").length === 2); await page.locator("#go").waitFor(); ok("a deleted card comes back, and can be studied", true); await shot("deck")
  await page.click("#settings"); await page.fill("#dname", "Verbs"); await page.click("#dsave"); await page.waitForFunction(() => document.querySelector("#title").textContent === "Verbs"); ok("a deck gets another name", true)
  await page.click("#settings"); await page.click("#dremove"); await page.locator("#gone").waitFor(); await page.click("#gone summary"); await page.locator("#bin button", { hasText: "Put back" }).click(); await page.waitForFunction(() => decks.length === 2); ok("and comes back after it was deleted", true)
  const id = await page.evaluate(async () => (await (await fetch("api/find?q=estar")).json())[0].open); await page.goto("about:blank"); await page.goto(url + id); await page.locator("#edit").waitFor(); ok("search opens a card", await text("#eb"), "ser & estar"); await page.click("#cancel")
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("about:blank"); await page.goto(url); await page.locator("#decks .row").first().waitFor(); ok("it fits a phone", await page.evaluate(() => document.documentElement.scrollWidth), 390); await shot("phone")
  await page.locator("#decks button", { hasText: /^Study$/ }).first().click(); await page.locator("#show").click(); await page.locator("#rate").waitFor(); ok("and so does studying", [await page.evaluate(() => document.documentElement.scrollWidth), await page.locator("#rate").evaluate(e => e.getBoundingClientRect().bottom <= innerHeight)], [390, true]); await shot("phone-study")
  ok("no errors", said, []); await browser.close(); process.exit(bad)
})().catch(async e => { console.log("FAIL page:", e.stack, said.join("\n"), last && await last.evaluate(() => location.href + "\n" + document.body.innerText).catch(() => "")); process.exit(1) })
