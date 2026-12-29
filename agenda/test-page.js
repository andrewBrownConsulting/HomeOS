// Uses the page in a real browser, wide and as a phone, against a throwaway server with made-up people. Run by test.sh.
const { chromium } = require(process.env.PLAYWRIGHT || "playwright")
const [url, shots] = process.argv.slice(2)
let bad = 0
const ok = (name, got, want) => { got = JSON.stringify(got); want = JSON.stringify(want); console.log(got === want ? `PASS ${name}` : `FAIL ${name}: got ${got}, want ${want}`); if (got !== want) bad = 1 }
const post = async (path, body) => (await fetch(url + "api/" + path, { method: "POST", headers: { "X-HomeOS": "1" }, body: JSON.stringify(body) })).json()
const get = async path => (await fetch(url + "api/" + path)).json()

;(async () => {
  const browser = await chromium.launch(), said = []
  const visit = async (width, height, touch) => {
    const context = await browser.newContext({ viewport: { width, height }, hasTouch: !!touch, timezoneId: "Europe/London", locale: "en-GB" }), page = await context.newPage()
    await context.route("**/tabs.js", r => r.fulfill({ contentType: "text/javascript", body: "" }))   // on a shared site the front page has it
    page.on("pageerror", e => said.push(String(e))); page.on("console", m => m.type() === "error" && !/409/.test(m.text()) && said.push(m.text()))
    await page.clock.setFixedTime(new Date("2026-03-18T09:30:00Z")); await page.goto(url); await page.waitForSelector(".day.today"); return page
  }
  const shot = (page, name) => shots && page.screenshot({ path: `${shots}/${name}.png` })
  const saved = async (page, text) => { await page.waitForFunction(t => document.getElementById("notetext").textContent === t, text); await page.evaluate(() => document.getElementById("notetext").textContent = "") }
  const press = (page, name) => page.locator("dialog").getByRole("button", { name, exact: true }).click()
  const chips = page => page.locator(".chip").allTextContents()
  const events = async (from, to) => (await get(`events?from=${from}&to=${to}&zone=Europe/London`)).events.map(e => [e.title, e.start])

  const page = await visit(1200, 820)
  ok("the month opens on today", [await page.textContent("#name"), await page.locator(".day.today").getAttribute("aria-label")], ["March 2026", "Wednesday 18 March, no events"])

  // By keyboard only: to the 24th, a new event, every week
  await page.locator(".day[tabindex='0']").focus(); for (const k of ["ArrowDown", "ArrowLeft"]) await page.keyboard.press(k)
  await page.keyboard.press("Enter"); await page.keyboard.press("Enter"); await page.waitForSelector("dialog[open]")
  await page.keyboard.type("<b>Climbing</b>"); await page.locator("dialog input[type=time]").first().fill("18:00")
  ok("the end follows the start", await page.locator("dialog input[type=time]").nth(1).inputValue(), "19:00")
  await page.getByLabel("Repeat", { exact: true }).selectOption("week"); ok("the day of the week is ticked", await page.locator(".days input:checked").evaluateAll(l => l.map(i => i.dataset.day)), ["TU"])
  await page.getByLabel("Title").focus(); await page.keyboard.press("Enter"); await saved(page, "Added.")
  ok("a repeating event is there, its name as plain text", await events("2026-03-24", "2026-04-08"), [["<b>Climbing</b>", "2026-03-24T18:00"], ["<b>Climbing</b>", "2026-03-31T18:00"], ["<b>Climbing</b>", "2026-04-07T18:00"]])
  ok("and in the month", (await chips(page)).slice(0, 2), ["18:00<b>Climbing</b>", "18:00<b>Climbing</b>"])

  await page.locator(".chip").nth(1).click(); await press(page, "Edit this one"); await page.getByLabel("Title").fill("Climbing outside"); await press(page, "Save"); await saved(page, "Saved.")
  await page.locator(".chip").first().click(); await page.waitForSelector("dialog[open]"); ok("it says how it repeats", (await page.locator("dialog p").allTextContents()).slice(0, 2), ["Tuesday 24 March\n18:00 to 19:00", "Every week on Tuesday"]); ok("and nothing it doesn't know", /null|undefined/.test(await page.textContent("dialog")), false)
  await press(page, "Edit all"); await page.getByLabel("Title").fill("Climbing"); await page.locator("dialog input[type=date]").first().fill("2026-03-25"); await page.locator("dialog input[type=date]").first().dispatchEvent("change")
  ok("the ticked day moves along", await page.locator(".days input:checked").evaluateAll(l => l.map(i => i.dataset.day)), ["WE"]); await press(page, "Save"); await saved(page, "Saved.")
  ok("all moved, and the one that differs too", await events("2026-03-24", "2026-04-09"), [["Climbing", "2026-03-25T18:00"], ["Climbing outside", "2026-04-01T18:00"], ["Climbing", "2026-04-08T18:00"]])
  await page.locator(".chip").first().click(); await press(page, "Delete this one"); await saved(page, "Deleted."); ok("one deleted", (await events("2026-03-24", "2026-04-09")).length, 2)
  await page.click("#undo"); await saved(page, "Undone."); ok("and brought back", (await events("2026-03-24", "2026-04-09")).length, 3)

  // The phone changes it while the form is open
  await page.locator(".chip").first().click(); await press(page, "Edit all"); await page.getByLabel("Place").fill("The wall")
  const e = (await get("events?from=2026-03-25&to=2026-03-26&zone=UTC")).events[0], file = `${url}dav/me/calendar/${e.name}`, body = await (await fetch(file)).text()
  await fetch(file, { method: "PUT", headers: { "If-Match": e.etag, "Content-Type": "text/calendar" }, body: body.replace("SUMMARY:Climbing\r\n", "SUMMARY:Bouldering\r\n") })
  await press(page, "Save"); await page.locator("dialog .error").waitFor(); ok("nothing is overwritten unasked", /another device/.test(await page.locator("dialog .error").textContent()), true)
  await press(page, "Save"); await saved(page, "Saved."); const both = (await get("events?from=2026-03-25&to=2026-03-26&zone=UTC")).events[0]; ok("saving again keeps both changes", [both.title, both.place], ["Bouldering", "The wall"])

  // Several calendars, several days
  await page.click("#calmore"); await press(page, "New calendar"); await page.getByLabel("Name", { exact: true }).fill("Work"); await page.locator(".swatch input").nth(2).check({ force: true }); await press(page, "Save"); await page.locator("dialog .line", { hasText: "Work" }).waitFor(); await press(page, "Close")
  await page.click("#new"); await page.getByLabel("Title").fill("Conference"); await page.getByLabel("All day").check(); await page.locator("dialog input[type=date]").nth(0).fill("2026-03-19"); await page.locator("dialog input[type=date]").nth(0).dispatchEvent("change"); await page.locator("dialog input[type=date]").nth(1).fill("2026-03-24"); await page.locator("dialog input[type=date]").nth(1).dispatchEvent("change")
  await page.getByLabel("Calendar", { exact: true }).selectOption({ label: "Work" }); await press(page, "Save"); await saved(page, "Added.")
  ok("over the weekend it goes on in the next week", await page.locator(".chip", { hasText: "Conference" }).evaluateAll(l => l.map(c => [c.style.gridColumn.replace(/\s/g, ""), getComputedStyle(c).backgroundColor])), [["4/8", "rgb(251, 146, 60)"], ["1/3", "rgb(251, 146, 60)"]])
  await page.click("#calmore"); await page.locator("dialog .line", { hasText: "Work" }).getByRole("checkbox").uncheck(); await press(page, "Close"); ok("a calendar can be hidden", await page.locator(".chip", { hasText: "Conference" }).count(), 0)
  await page.click("#calmore"); await page.locator("dialog .line", { hasText: "Work" }).getByRole("checkbox").check(); await page.locator("dialog .line", { hasText: "Work" }).getByRole("button", { name: "Change" }).click(); await press(page, "Delete"); await saved(page, "Work and its 1 event deleted."); await page.click("#undo"); await saved(page, "Undone."); ok("a deleted calendar comes back with all in it", await page.locator(".chip", { hasText: "Conference" }).count(), 2)
  for (let i = 0; i < 9; i++) await post("event", { calendar: "calendar", changes: { title: "Busy " + i, time: { allday: false, start: `2026-03-12T1${i}:00`, end: `2026-03-12T1${i}:30`, zone: "Europe/London" } } })
  await page.click("#today"); await page.locator(".more").waitFor(); const n = await page.locator(".chip", { hasText: "Busy" }).count(); ok("a full day says how many more", await page.locator(".more").textContent(), `${9 - n} more`)
  await page.click("#aslist"); await page.waitForSelector("#list h2"); ok("the list starts with the next day that has something", (await page.locator("#list h2").allTextContents())[0], "Thursday 19 March"); await shot(page, "list")

  // Contacts
  await page.goto(url + "#contacts"); await page.click("#add"); await page.keyboard.type("Zoë"); await page.getByLabel("Last name").fill("Ångström")
  const add = page.locator("dialog").getByRole("button", { name: "Add", exact: true }); await add.nth(0).click(); await page.keyboard.type("07700 900123"); await add.nth(0).click(); await page.keyboard.type("020 7946 0999"); await page.getByLabel("Kind of phone").nth(1).fill("Boat")
  await add.nth(1).click(); await page.keyboard.type("zoe@example.com"); await add.nth(2).click(); await page.keyboard.type("1 High Street"); await page.getByLabel("Town").fill("Ely"); await page.getByLabel("Day", { exact: true }).fill("30"); await page.getByLabel("Month", { exact: true }).selectOption("3"); await page.getByLabel("Year, if known").fill("1990")
  await press(page, "Save"); await saved(page, "Added.")
  await page.waitForSelector("#paper dt"); ok("the new contact is shown", await page.locator("#paper dt, #paper dd").allTextContents(), ["Mobile", "07700 900123", "Boat", "020 7946 0999", "Home", "zoe@example.com", "Home", "1 High Street\nEly", "Birthday", "30 March 1990"])
  await page.fill("#find", "7700900123"); ok("found by number", await page.locator("#people b").allTextContents(), ["Zoë Ångström"]); await page.fill("#find", "nobody"); ok("and not otherwise", await page.locator("#people b").count(), 0); await page.fill("#find", "")
  await page.locator("#paper").getByRole("button", { name: "Edit" }).click(); await page.getByRole("button", { name: "Remove" }).first().click(); await press(page, "Save"); await saved(page, "Saved."); ok("one number removed", (await page.locator("#paper dt").allTextContents())[0], "Boat")
  await page.click("#undo"); await saved(page, "Undone."); ok("and back", (await page.locator("#paper dt").allTextContents())[0], "Mobile")
  await page.locator("#paper").getByRole("button", { name: "Delete" }).click(); await saved(page, "Deleted."); ok("deleted", await page.locator("#people b").count(), 0); await page.click("#undo"); await saved(page, "Undone."); ok("and back again", await page.locator("#people b").count(), 1)
  await page.click("#conmore"); await page.setInputFiles("dialog input[type=file]", { name: "a.vcf", mimeType: "text/vcard", buffer: Buffer.from("BEGIN:VCARD\r\nVERSION:3.0\r\nN:Poe;Ed;;;\r\nFN:Ed Poe\r\nEND:VCARD\r\n") }); await press(page, "Import"); await page.locator("dialog [role=status]", { hasText: "1 added." }).waitFor(); await press(page, "Deleted and older"); await page.locator("dialog b").first().waitFor(); ok("older versions are listed", (await page.locator("dialog b").count()) > 3, true); await press(page, "Close")
  await page.goto(url + "#calendar"); await page.click("#asmonth"); await page.locator(".chip", { hasText: "Zoë Ångström turns 36" }).click(); await page.waitForSelector("#paper h1"); ok("a birthday in the calendar leads to its contact", await page.textContent("#paper h1"), "Zoë Ångström")

  const small = await visit(390, 780, true)
  await small.tap('[data-day="2026-03-25"]'); ok("a phone shows the day below the month", await small.locator("#panel b").allTextContents(), ["Bouldering"]); await shot(small, "phone")
  for (const [name, go] of [["month", () => {}], ["event", () => small.locator("#panel .row").tap()], ["form", () => press(small, "Edit all")], ["contacts", async () => { await press(small, "Cancel"); await small.goto(url + "#contacts"); await small.waitForSelector("#people .row") }], ["contact", () => small.locator("#people .row").first().tap()], ["contact form", () => small.locator("#paper").getByRole("button", { name: "Edit" }).tap()]]) {
    await go(); await small.waitForTimeout(300); const wide = await small.evaluate(() => [document.documentElement.scrollWidth, document.querySelector("dialog[open]")?.scrollWidth ?? 0, document.querySelector("dialog[open]")?.clientWidth ?? 0]); ok(`nothing sticks out on a phone: ${name}`, wide[0] === 390 && wide[1] <= wide[2], true); await shot(small, "phone-" + name.replace(" ", "-"))
  }
  ok("no errors on the page", said, [])
  await browser.close(); process.exit(bad)
})().catch(e => { console.log("FAIL", e.message.slice(0, 1500)); process.exit(1) })
