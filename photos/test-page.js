// Opens photos by their address in a real browser. Run by test.sh: node test-page.js ADDRESS PHOTO PHOTO VIDEO LIVEPHOTO
const { chromium } = require(process.env.PLAYWRIGHT || "playwright"), [url, a, b, film, live] = process.argv.slice(2)
let bad = 0
const ok = (name, got, want) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS page: ${name}` : `FAIL page: ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1 }
;(async () => {
  const browser = await chromium.launch(), page = await browser.newPage({ viewport: { width: 1100, height: 800 } }), said = []
  page.on("pageerror", e => said.push(String(e)))
  const open = id => page.waitForFunction(id => document.querySelector("#box").open && document.querySelector("#save").href.endsWith(id), id, { timeout: 15000 })
  const shut = () => page.waitForFunction(() => !document.querySelector("#box").open && !document.querySelector("#stage").firstChild, null, { timeout: 15000 })
  const go = id => page.evaluate(id => { const a = document.createElement("a"); a.href = "#" + id; document.body.append(a); a.click(); a.remove() }, id)
  const name = () => page.textContent("#name"), hash = () => page.evaluate(() => location.hash)

  await page.goto(url + "#" + a); await open(a)
  ok("a fresh page opens the photo", [await name(), await page.locator("#stage img").count()], ["IMG_7*c.jpg", 1])
  await page.waitForFunction(() => items.length && !document.querySelector("#next").disabled)
  await page.click("#next"); ok("on to the next, and the address goes with it", [await name(), await hash() !== "#" + a, (await hash()).length], ["many8.png", true, 37])
  await page.reload(); await page.waitForFunction(() => document.querySelector("#name").textContent === "many8.png"); await page.click("#close"); await shut()
  ok("closed, the address is the grid's again", await page.evaluate(() => location.href), url)

  await go(a); await open(a); await go(b); await open(b)
  ok("another one, with the first still open", await name(), "Holiday café.png")
  await page.goBack(); await open(a); await page.goBack(); await shut()
  ok("Back goes back through them", await hash(), "")
  await go(film); await open(film); ok("a video plays", await page.locator("#stage video").count(), 1)
  await page.keyboard.press("Escape"); await shut(); await go(film); await open(film)
  ok("the same link works twice", await name(), "clip.mp4"); await page.click("#close"); await shut()

  await page.evaluate(() => { window.moves = []; addEventListener("playing", e => moves.push(e.target.className + (e.target.muted ? " muted" : " aloud")), true) })
  const still = () => page.waitForFunction(() => document.querySelector("#stage .clip").hidden && document.querySelector("#stage .live").textContent === "◉ Live", null, { timeout: 15000 })
  await go(live); await open(live); await page.waitForFunction(() => moves.length === 1, null, { timeout: 15000 })
  const at = s => page.evaluate(s => { const r = document.querySelector("#stage " + s).getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(Math.round) }, s)
  ok("a live photo moves, exactly over the still one", await at(".clip"), await at("img"))
  await still(); ok("then it is still again", await page.locator("#stage img").isVisible(), true)
  await page.click("#stage .live"); await page.waitForFunction(() => moves.length === 2); await still()
  ok("without sound by itself, with sound when asked", await page.evaluate(() => moves), ["clip muted", "clip aloud"])
  await page.route("**/video/*", r => r.abort()); await page.click("#close"); await shut(); await go(live); await open(live)
  await page.waitForFunction(() => document.querySelector("#stage .live")?.disabled); ok("a moving half that can't play says so", await page.textContent("#stage .live"), "Can't play the live part")
  await page.unroute("**/video/*"); await page.click("#close"); await shut()

  // One the grid hasn't got to: only the first photos are in the list
  await page.route("**/api/photos?page=1", async r => { const got = await (await r.fetch()).json(); await r.fulfill({ json: { ...got, items: got.items.slice(0, 2), next: null } }) })
  await page.goto("about:blank"); await page.goto(url); await page.waitForFunction(() => items.length === 2); await go(a); await open(a); await page.keyboard.press("ArrowRight")
  ok("one that isn't in the list yet", [await name(), await page.isDisabled("#prev"), await page.isDisabled("#next")], ["IMG_7*c.jpg", true, true])
  await page.click("#bin"); await shut(); await page.click("#note button"); await page.waitForFunction(() => /restored/.test(document.querySelector("#note").textContent))
  ok("deleting it deletes that one, and Undo works", await page.evaluate(a => fetch("api/photo/" + a).then(r => r.status), a), 200)
  await page.unroute("**/api/photos?page=1")

  await go("11111111-2222-4333-8444-555555555555"); await page.waitForFunction(() => /isn't here any more/.test(document.querySelector("#note").textContent))
  ok("one that is gone says so", [await hash(), await page.evaluate(() => document.querySelector("#box").open)], ["", false])
  await go("nonsense"); await page.waitForTimeout(200); ok("other addresses open nothing", await page.evaluate(() => document.querySelector("#box").open), false)
  await page.goto("about:blank"); await page.goto(url); await page.locator(".tile").nth(1).click(); await page.waitForTimeout(200)
  ok("a photo opened from the grid keeps the plain address", await page.evaluate(() => [location.href, document.querySelector("#box").open]), [url, true])
  ok("no errors", said, []); await browser.close(); process.exit(bad)
})().catch(e => { console.log("FAIL page:", e.message); process.exit(1) })
