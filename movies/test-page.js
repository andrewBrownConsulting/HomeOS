// The page in a real browser. Run by test.py: node test-page.js ADDRESS FOLDER-OF-FILMS
const { chromium } = require(process.env.PLAYWRIGHT || "playwright"), [url, films] = process.argv.slice(2), shots = process.env.SHOTS
const fs = require("fs"), path = require("path")
let bad = 0; const said = []
const ok = (name, got, want = true) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS page: ${name}` : `FAIL page: ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1 }
;(async () => {
  const browser = await chromium.launch({ channel: process.env.CHANNEL }), page = await browser.newPage({ viewport: { width: 1100, height: 800 }, deviceScaleFactor: 2 }); page.setDefaultTimeout(10000)
  page.on("pageerror", e => said.push(String(e))); page.on("console", m => /Content Security|Refused to/.test(m.text()) && said.push(m.text())); page.on("dialog", d => d.accept())
  await page.route("**/tabs.js", r => r.fulfill({ contentType: "text/javascript", body: "" }))   // the front page serves it
  const film = n => path.join(films, n), shot = async n => shots && page.screenshot({ path: path.join(shots, n + ".png") }), state = () => page.locator("#state [role=status]").innerText()
  const until = (f, a) => page.waitForFunction(f, a, { timeout: 20000 })
  // Bigger than two pieces, so that it can break in the middle: a free atom at the end is part of any MP4
  const big = film("Big Film (2020).mp4"), pad = Buffer.alloc(40e6); pad.writeUInt32BE(40e6, 0); pad.write("free", 4)
  fs.writeFileSync(big, Buffer.concat([fs.readFileSync(film("good.mp4")), pad]))

  await page.goto(url); await page.locator("#empty").waitFor(); ok("empty at first", await state(), "Everything is working"); await shot("empty")
  let pieces = 0, broken = true
  await page.route("**/api/piece/**", async r => { if (++pieces >= 2 && broken) return r.abort("connectionreset"); await r.continue() })
  await page.locator("#pick").setInputFiles([big, film("The.Long.Film.1999.1080p.x264.mkv"), film("old.avi")])
  await until(() => /Connection lost/.test(document.querySelector("#state").textContent)); ok("a lost connection is said, in the list and the status", [await page.locator("#state").getAttribute("class"), await page.locator("#way li").count(), /Trying again by itself/.test(await page.locator("#way li").first().innerText())], ["bad", 3, true]); await shot("lost")
  await page.reload(); await page.waitForFunction(() => document.querySelector("#way li")); const at = await page.evaluate(() => movies.find(m => m.state === "coming").got)
  ok("what arrived is kept over a reload", at, 16 * 2 ** 20)
  broken = false; pieces = 0
  await page.locator("#pick").setInputFiles([big, film("The.Long.Film.1999.1080p.x264.mkv"), film("old.avi")])
  await until(() => movies.length === 3 && movies.every(m => ["ready", "failed"].includes(m.state)))
  ok("it goes on from there", pieces, 4); await page.waitForFunction(() => document.querySelectorAll(".film").length === 2)
  ok("two can be watched, and one says why not", [await page.locator(".film b").allInnerTexts().then(t => t.sort()), /DivX/.test(await page.locator("#way li").innerText()), /^Getting ready: old can't be played/.test(await state())], [["Big Film (2020)", "The Long Film (1999)"], true, true]); await shot("films")
  await page.click("#state"); ok("the status lists every part", await page.locator("#parts b").allInnerTexts(), ["Uploads", "Getting ready", "Storage"]); await shot("status"); await page.click("#statesclose")
  await page.locator("#way button", { hasText: "Delete" }).click(); await page.locator("#coming").waitFor({ state: "hidden" }); ok("and then all is well", await state(), "Everything is working")

  await page.locator(".film", { hasText: "Long Film" }).click(); const can = await page.evaluate(() => !!document.createElement("video").canPlayType('video/mp4; codecs="avc1.42E01E, mp4a.40.2"'))
  if (can) {
    await until(() => document.querySelector("video")?.currentTime > .5); ok("it plays, with its picture", await page.evaluate(() => document.querySelector("video").videoWidth), 320)
    await page.evaluate(() => { document.querySelector("video").currentTime = 9 }); await until(() => document.querySelector("video").currentTime > 9.2); await shot("watching")
    await page.click("#close"); await page.locator(".film i").waitFor(); await page.locator(".film", { hasText: "Long Film" }).click()
    await until(() => document.querySelector("video")?.currentTime > 9); ok("and goes on where it stopped", true)
  } else console.log("Playing was NOT checked: this Chromium has no H.264 (CHANNEL=chrome has)")
  await page.click("#delete"); await until(() => document.querySelectorAll(".film").length === 1); ok("deleted, it is among the deleted", await page.locator("#bin li", { hasText: "Long Film" }).count(), 1)
  await page.click("summary"); await page.locator("#bin li", { hasText: "Long Film" }).locator("button", { hasText: "Put back" }).click(); await until(() => document.querySelectorAll(".film").length === 2)
  const id = await page.evaluate(() => movies[0].id); await page.goto("about:blank"); await page.goto(url + "#play/" + id); await until(() => document.querySelector("#box").open); ok("an address opens a film", true); await page.click("#close")
  await page.setViewportSize({ width: 390, height: 844 }); ok("it fits a phone", await page.evaluate(() => document.documentElement.scrollWidth), 390); await shot("phone")
  ok("no errors", said, []); await browser.close(); process.exit(bad)
})().catch(e => { console.log("FAIL page:", e.message, said.join("\n")); process.exit(1) })
