// Follows links to notes and files in a real browser, wide and as a phone. Run by test.py, which made what is opened here.
const { chromium } = require(process.env.PLAYWRIGHT || "playwright")
const [url, things] = [process.argv[2], JSON.parse(process.argv[3])]
let bad = 0
const ok = (name, got, want) => { got = JSON.stringify(got); want = JSON.stringify(want); if (got !== want) { bad = 1; console.log(`FAIL ${name}: got ${got}, want ${want}`) } }

;(async () => {
  const browser = await chromium.launch(), said = []
  for (const width of [1200, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 800 } })
    await context.route("**/tabs.js", r => r.fulfill({ contentType: "text/javascript", body: "" }))   // on a shared site the front page has it
    const fresh = async at => { const page = await context.newPage(); page.on("pageerror", e => said.push(String(e))); await page.goto(url + at); return page }
    const follow = (page, at) => page.evaluate(at => { const a = document.createElement("a"); a.href = at; document.body.append(a); a.click(); a.remove() }, at)
    const shows = async (page, { kind, name, text }) => {
      if (kind === "Note") await page.waitForFunction(t => document.getElementById("text").value === t && document.getElementById("text").offsetParent && !document.getElementById("box").open, text, { timeout: 5000 })
      else await page.waitForFunction(t => document.getElementById("box").open && document.getElementById("boxname").textContent === t && document.querySelectorAll("#olds button").length === 1, name, { timeout: 5000 })
    }
    const page = await fresh("")
    await page.waitForSelector("#list .row")
    for (const thing of [...things, things[0]]) {
      await shows(await fresh(thing.open), thing).catch(() => ok(`${width} fresh ${thing.open}`, "not opened", "opened"))
      for (const again of [1, 2]) {   // the second time from the same link, with the window closed or something else written
        await follow(page, thing.open); await shows(page, thing).catch(() => ok(`${width} followed ${again} ${thing.open}`, "not opened", "opened"))
        if (thing.kind === "File") await page.click("#shut")
        else if (width > 760) { await page.click("#new"); await page.waitForFunction(() => !document.getElementById("text").value) } else await page.click("#back")
      }
    }

    // Unsaved words are saved first, and if they can't be, they stay
    const [note, other] = things.filter(t => t.kind === "Note"), file = things.find(t => t.kind === "File")
    await follow(page, note.open); await shows(page, note)
    await page.fill("#text", note.text + "more"); await follow(page, other.open); await shows(page, other)
    await follow(page, note.open); await shows(page, { ...note, text: note.text + "more" })
    await page.route("**/api/put*", r => r.abort())
    await page.fill("#text", "can't be saved"); await follow(page, other.open); await page.waitForTimeout(700)
    ok("unsaved words stay", await page.inputValue("#text"), "can't be saved")
    await page.unroute("**/api/put*"); await page.fill("#text", note.text); await follow(page, other.open); await shows(page, other)

    // Back, and the addresses that were there before
    const crumbs = () => page.evaluate(() => [document.body.classList.contains("files"), document.getElementById("crumbs").innerText.replace(/\s+/g, " ").trim(), document.getElementById("box").open])
    await follow(page, "#Files/"); await page.waitForSelector(".files #list .side")
    const folder = file.open.replace(/[^/]+$/, "")
    await follow(page, folder); await page.waitForSelector("#crumbs:not([hidden])"); const inside = await crumbs()
    await page.goBack(); await page.waitForSelector("#crumbs", { state: "hidden" })
    await follow(page, folder.replace(/\/$/, "")); await page.waitForSelector("#crumbs:not([hidden])"); ok("a folder without its last /", await crumbs(), inside)
    await follow(page, other.open); await shows(page, other)
    await page.goBack(); await page.waitForSelector("#crumbs:not([hidden])"); ok("back to the folder", await crumbs(), inside)
    await follow(page, file.open); await shows(page, file); ok("a file opens over its folder", await crumbs(), [true, inside[1], true])
    await follow(page, "#"); await page.waitForSelector("body:not(.files)"); await page.waitForSelector("#list .row"); ok("no window left over", (await crumbs())[2], false)
    await follow(page, "#Notes/gone.md"); await page.waitForFunction(() => document.getElementById("note").textContent === "That note isn't here any more.", null, { timeout: 5000 }).catch(() => ok("a deleted note", "nothing said", "said")); ok("a deleted note is not made again", (await (await page.request.get(url + "api/files?under=Notes/gone")).json()).files, {})
    await context.close()
  }
  ok("errors on the page", said, [])
  await browser.close()
  process.exit(bad)
})().catch(e => { console.log("FAIL", e); process.exit(1) })
