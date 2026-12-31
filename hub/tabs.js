// The bar on top of every page of this site. Each app's page loads this first, so nothing jumps.
(() => {
  const TABS = /* tabs */ [], FINDS = /* finds */ [], root = document.documentElement, bar = document.createElement("nav"), style = document.createElement("style")
  root.classList.add("tabs"); root.style.setProperty("--tabs", "52px")
  style.textContent = `
    #tabs { position: sticky; top: 0; z-index: 10; display: flex; gap: 4px; height: 52px; box-sizing: border-box; margin: 0; padding: 0 max(10px, env(safe-area-inset-left)); overflow-x: auto; scrollbar-width: none; scroll-padding-right: 96px; background: #16161d; border-bottom: 1px solid #2a2a36; font: 600 16px/1 system-ui, -apple-system, Roboto, sans-serif; }
    #tabs::-webkit-scrollbar { display: none; }
    #tabs a { flex: none; display: flex; align-items: center; height: 51px; min-height: 0; padding: 0 12px; color: #b4b4c0; text-decoration: none; font: inherit; border-radius: 0; background: none; }
    #tabs a:hover { color: #fff; }
    #tabs a[aria-current] { color: #fff; box-shadow: inset 0 -3px #3b82f6; }
    #tabs :focus-visible { outline: 3px solid #93c5fd; outline-offset: -4px; } #tabs :focus { scroll-margin: 0; }
    #tabs span { position: sticky; right: 0; flex: none; display: flex; margin: 0 0 0 auto; background: #16161d; }
    #tabs button { display: grid; place-items: center; width: 44px; height: 51px; min-height: 0; margin: 0; padding: 0; border: 0; border-radius: 0; background: #16161d; color: #b4b4c0; font: inherit; cursor: pointer; }
    #tabs button:hover { color: #fff; } #tabs svg { width: 21px; height: 21px; margin: 0; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; } @media not (any-pointer: fine) { #tabs .keys { display: none; } }
    :where(:focus-visible) { outline: 3px solid #93c5fd; outline-offset: 2px; } :where(:focus) { scroll-margin: 8px; }
    #shortcuts { width: min(460px, calc(100vw - 32px)); min-width: 0; max-width: none; height: max-content; max-height: calc(100dvh - 32px); box-sizing: border-box; margin: auto; padding: 20px; overflow: auto; border: 0; border-radius: 20px; background: #1c1c26; color: #fff; font: 16px/1.4 system-ui, -apple-system, Roboto, sans-serif; }
    #shortcuts[open] { display: block; } #shortcuts:focus { outline: none; } #shortcuts::backdrop { background: #000b; }
    #shortcuts h2 { margin: 0 0 12px; font-size: 20px; color: #fff; } #shortcuts dl { margin: 0 0 16px; } #shortcuts dl div { display: flex; align-items: center; gap: 14px; padding: 7px 0; border-top: 1px solid #2a2a36; }
    #shortcuts dt { flex: 0 0 132px; display: flex; flex-wrap: wrap; gap: 4px; } #shortcuts dd { margin: 0; }
    #shortcuts kbd { min-width: 28px; padding: 2px 7px; box-sizing: border-box; border-radius: 7px; background: #2a2a36; font: 600 14px/1.6 system-ui, sans-serif; text-align: center; }
    #finder { width: min(640px, calc(100vw - 24px)); min-width: 0; max-width: none; height: max-content; max-height: min(720px, calc(100dvh - 24px)); box-sizing: border-box; margin: max(12px, 8vh) auto auto; padding: 0; overflow: hidden; border: 0; border-radius: 20px; background: #1c1c26; color: #fff; font: 16px/1.35 system-ui, -apple-system, Roboto, sans-serif; }
    #finder[open] { display: flex; flex-direction: column; } #finder::backdrop { background: #000b; } #finder header { display: flex; flex: none; gap: 8px; padding: 12px; }
    #finder input { flex: 1; min-width: 0; min-height: 48px; margin: 0; padding: 0 14px; box-sizing: border-box; border: 1px solid #6b6b7b; border-radius: 12px; background: #16161d; color: #fff; font: inherit; } #finder button { min-height: 48px; margin: 0; padding: 0 16px; border: 0; border-radius: 12px; background: #2a2a36; color: #fff; font: inherit; font-weight: 600; cursor: pointer; }
    #finder section { min-height: 0; overflow-y: auto; padding: 0 12px 12px; } #finder p { margin: 0 20px 10px; color: #b4b4c0; font-size: 14px; } #finder p:empty { display: none; }
    #finder ul { margin: 0; padding: 0; list-style: none; } #finder ul + ul { margin-top: 8px; padding-top: 8px; border-top: 1px solid #2a2a36; } #finder li { margin: 0; padding: 0; }
    #finder a { display: flex; align-items: center; gap: 12px; min-height: 56px; box-sizing: border-box; padding: 6px 8px; border-radius: 12px; color: #fff; text-decoration: none; font: inherit; } #finder a:hover, #finder a:focus { background: #2a2a36; } #finder :focus-visible { outline: 3px solid #93c5fd; outline-offset: -2px; }
    #finder i { flex: none; display: grid; place-items: center; width: 64px; height: 44px; border-radius: 8px; background: #2a2a36; color: #b4b4c0; font: 12px/1 system-ui, sans-serif; overflow: hidden; } #finder a:hover i, #finder a:focus i { background: #343442; } #finder i > * { grid-area: 1 / 1; } #finder img { width: 64px; height: 44px; object-fit: cover; }
    #finder a > span { min-width: 0; } #finder b, #finder small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } #finder b { font-size: 16px; font-weight: 600; } #finder small { color: #b4b4c0; font-size: 14px; }
    #shortcuts button { display: block; min-height: 44px; margin: 0 0 0 auto; padding: 0 18px; border: 0; border-radius: 12px; background: #2a2a36; color: #fff; font: inherit; font-weight: 600; cursor: pointer; }`
  document.head.append(style)
  bar.id = "tabs"; bar.ariaLabel = "HomeOS"
  const links = TABS.map(([name, at]) => { const a = document.createElement("a"); a.textContent = name; a.href = at; bar.append(a); return a })
  function mark() {   // of an app's tabs, the one whose part is open, or else its first
    const here = links.filter(a => a.pathname === location.pathname), part = a => a.hash.replace(/\/$/, "")
    const now = here.find(a => part(a).length > 1 && location.hash.startsWith(part(a))) || here[0]
    links.forEach(a => a === now ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"))
    if (now) bar.scrollLeft = now.offsetLeft - (bar.clientWidth - now.offsetWidth) / 2
  }
  document.body.prepend(bar); mark(); addEventListener("hashchange", () => setTimeout(mark))   // after the app, which may stay where it was

  // ---- Shortcuts. An app adds its own with window.keys?.([{key, does, run, when}]). Of those that apply now, the app's go first
  const added = [], CAN = "a[href], button, input, select, textarea, summary, [tabindex], [contenteditable]", make = (tag, text = "", ...inside) => { const e = document.createElement(tag); e.append(text, ...inside); return e }
  const at = e => e.getBoundingClientRect(), css = e => getComputedStyle(e), shown = e => e.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) && at(e).width > 0
  const writes = e => e.isContentEditable || e.matches("textarea, select, input:not([type=range], [type=checkbox], [type=radio], [type=button], [type=submit], [type=reset], [type=file], [type=color], [type=image])")
  const steers = e => e.matches("input[type=range], input[type=radio], audio, video, [role=slider]")   // these use the arrows themselves
  // What the arrows can go to. Not what needs them itself, or he would be stuck in it: Tab goes there
  const things = where => [...where.querySelectorAll(CAN)].filter(e => e !== ask && e !== glass && !e.getAttribute("tabindex")?.startsWith("-") && !e.matches(":disabled") && !writes(e) && !steers(e) && shown(e))
  const floats = e => { while (e && !/fixed|sticky/.test(css(e).position)) e = e.parentElement; return e }
  const scrolls = e => /auto|scroll/.test(css(e).overflowY) && e.scrollHeight > e.clientHeight + 1

  function over() {   // the open dialog, or an app's own menu or layer over the whole page
    const real = [...document.querySelectorAll("dialog:modal")]
    if (real.length) return real.find(d => d.contains(document.activeElement)) || real.at(-1)
    return [...document.querySelectorAll("body > *, [role=menu], [role=dialog]")].filter(e => { const r = at(e)
      return e !== bar && shown(e) && (e.matches(".menu, [role=menu], [role=dialog]") || css(e).position === "fixed" && r.width > innerWidth * .9 && r.height > innerHeight * .8) && things(e).length
    }).sort((a, b) => (+css(a).zIndex || 0) - (+css(b).zIndex || 0)).at(-1)
  }
  const search = () => !over() && [...document.querySelectorAll("input[type=search]")].find(shown)

  let last = null   // where the focus was, in case the page draws itself again and loses it
  const part = (e, known) => {   // the part of the page it is in. Moving stays in there while it can
    if (!e || e === document.body) return null
    if (!known.has(e)) known.set(e, e.tagName === "MAIN" || /fixed|sticky/.test(css(e).position) || scrolls(e) ? e : part(e.parentElement, known))
    return known.get(e)
  }
  const note = e => { last = {e, r: at(e), part: part(e.parentElement, new Map()), over: over()} }
  function first(all) {   // the first of the content, rather than of what is around it, and of what is on screen if he scrolled
    const top = at(bar).bottom, seen = e => at(e).top >= top && at(e).bottom <= innerHeight
    for (const fits of [e => e.closest("main, dialog") && !e.closest("header, nav, form, [role=group]"), e => !bar.contains(e) && !e.closest("header"), () => true]) {
      const some = all.filter(fits); if (some.length) return some.find(seen) || some[0]
    }
  }
  function reveal(e) {   // on screen, and not under a bar or a player
    e.scrollIntoView({block: "nearest", inline: "nearest", behavior: "instant"})
    const mine = floats(e); if (mine && mine !== over()) return   // it is in a bar itself
    let box = e.parentElement; while (box && !scrolls(box)) box = box.parentElement
    for (let i = 0; i < 6; i++) {
      const r = at(e), c = floats(document.elementFromPoint(r.left + r.width / 2, i % 2 ? r.top - 6 : r.bottom + 6)), q = c && at(c)
      if (c && !c.contains(e)) (box || document.scrollingElement).scrollBy({top: q.top + q.bottom < innerHeight ? r.top - 8 - q.bottom : r.bottom + 8 - q.top, behavior: "instant"})
    }
  }
  function move(key) {
    const top = over(), all = things(top || document), now = document.activeElement, on = now !== document.body && now !== top && (!top || top.contains(now)) && shown(now) ? now : null
    const lost = !on && last && !last.e.isConnected && last.over === top ? last : null, known = new Map()
    if (on && scrolls(on) && (key === "ArrowUp" ? on.scrollTop > 0 : key === "ArrowDown" && on.scrollTop + on.clientHeight < on.scrollHeight - 1)) return false   // a long text he is reading
    let best = null
    if (on || lost) {
      const r = on ? at(on) : lost.r, home = on ? part(on.parentElement, known) : lost.part, back = /Left|Up/.test(key), side = /Left|Right/.test(key), [a, b, c, d] = side ? ["left", "right", "top", "bottom"] : ["top", "bottom", "left", "right"]
      let least = Infinity
      for (const e of all) if (e !== on) {
        const q = at(e), off = Math.max(0, q[c] - r[d] + 1, r[c] - q[d] + 1)   // off: how far it is out of line
        let far = key === "ArrowRight" && on?.contains(e) ? (q.left - r.left) / 1000 : key === "ArrowLeft" && e.contains(on) ? r.left - q.left : back ? r[a] - q[b] : q[a] - r[b]
        if (far < -3 || side && off) continue
        const its = part(e.parentElement, known)
        if (its && its !== home) { const i = at(its); if (q.bottom <= i.top || q.top >= i.bottom) continue; far = Math.max(far, back ? r[a] - i[b] : i[a] - r[b]) }   // not what is scrolled out of sight in there
        const score = far + (off && 240 + off / 10) + Math.abs(q[c] - r[c]) / 50 + (its === home ? 0 : 1e5)
        if (score < least) { least = score; best = e }
      }
    }
    if (!on) best ||= first(all)
    if (!best) return false   // then the page scrolls as usual
    best.focus({preventScroll: true, focusVisible: true}); reveal(best); note(best)
  }

  // ---- One search over every app. Each answers GET api/find with its best few. What they say was partly written by strangers, so it only goes in as text
  const finder = make("dialog"), what = make("input"), close = make("button", "Close"), told = make("p"), hits = make("section"), glass = make("button")
  let stop = null, wait = 0
  const words = s => s.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().split(/\s+/).filter(Boolean)
  const fits = (hit, q) => { const t = words(hit.title).join(" ") + " "; return t === q.join(" ") + " " ? 0 : t.startsWith(q.join(" ")) ? 1 : q.every(w => t.includes(w)) ? 2 : 3 }
  function row(base, h) {
    const a = make("a"), pic = make("i", "", make("span", h.kind)); a.href = base + h.open
    if (h.picture) { const img = make("img"); img.alt = ""; img.onerror = () => img.remove(); img.src = base + h.picture; pic.append(img) }
    a.append(pic, make("span", "", make("b", h.title || "No title"), make("small", [h.kind, h.from].filter(Boolean).join(" · ")))); a.onclick = e => { if (!e.ctrlKey && !e.metaKey && !e.shiftKey) finder.close() }
    return make("li", "", a)
  }
  async function find() {
    stop?.abort(); const mine = stop = new AbortController(), text = what.value.trim().slice(0, 100), q = words(text)
    if (text.length < 2) { hits.replaceChildren(); told.textContent = ""; return }
    const ready = [], silent = []; let drawn = false, left = FINDS.length, count = 0
    const put = some => { for (const [base, list] of some) { hits.append(make("ul", "", ...list.map(h => row(base, h)))); count += list.length } }
    const draw = () => {   // the best first. What comes in later goes below, so nothing moves away from under his finger
      if (mine.signal.aborted) return
      if (!drawn) { drawn = true; hits.replaceChildren(); hits.scrollTop = 0 }
      put(ready.splice(0).sort((a, b) => fits(a[1][0], q) - fits(b[1][0], q) || FINDS.indexOf(a[0]) - FINDS.indexOf(b[0])))
      const away = silent.length && `${new Intl.ListFormat("en").format(silent.map(at => (TABS.find(t => t[1].startsWith(at)) || [at])[0]))} can't be reached right now. If you were logged out, reload the page.`
      told.textContent = [left ? count ? "" : "Searching…" : !count && !away && `Nothing found for “${text}”.`, !left && away].filter(Boolean).join(" ")
    }
    const soon = setTimeout(draw, 500)
    await Promise.all(FINDS.map(async at => {
      try {
        const r = await fetch(at + "api/find?q=" + encodeURIComponent(text), {signal: AbortSignal.any([mine.signal, AbortSignal.timeout(10000)])})
        if (r.redirected || !r.ok) throw 0
        const list = await r.json(); if (list.length) ready.push([at, list])
      } catch { silent.push(at) }
      left--; if (drawn || !left) draw()
    })); clearTimeout(soon)
  }
  function seek() { if (finder.open) return what.select(); document.body.append(finder); finder.showModal(); what.focus(); what.select(); if (what.value) find() }
  finder.id = "finder"; finder.ariaLabel = "Search everything"; what.type = "text"; what.enterKeyHint = "search"; what.autocomplete = "off"; what.spellcheck = false; what.maxLength = 100; what.placeholder = "Search everything"; what.ariaLabel = "Search everything"; told.setAttribute("role", "status")
  what.setAttribute("autocapitalize", "off"); close.type = glass.type = "button"; close.onclick = () => finder.close(); finder.append(make("header", "", what, close), told, hits)
  what.oninput = () => { clearTimeout(wait); wait = setTimeout(find, 200) }; finder.onclose = () => { stop?.abort(); clearTimeout(wait) }
  finder.onclick = e => { const r = at(finder); if (e.target === finder && (e.clientY > r.bottom || e.clientY < r.top || e.clientX < r.left || e.clientX > r.right)) finder.close() }
  finder.onkeydown = e => {   // the app must not act on keys meant for this
    e.stopPropagation(); if (e.isComposing) return
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); return what.focus(), what.select() }
    const all = [...hits.querySelectorAll("a")], n = all.indexOf(document.activeElement)
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); const to = n + (e.key === "ArrowDown" ? 1 : -1); (to < 0 ? n < 0 ? null : what : all[to])?.focus() }
    if (e.key === "Enter" && e.target === what) { e.preventDefault(); all[0]?.click() }
  }
  glass.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.500" cy="10.500" r="6.500"/><path d="m15.500 15.500 5 5"/></svg>'; glass.ariaLabel = glass.title = "Search everything"; glass.onclick = seek

  const NAMES = {" ": "Space", ArrowLeft: "←", ArrowRight: "→", ArrowUp: "↑", ArrowDown: "↓", Escape: "Esc"}, help = make("dialog"), list = make("dl"), shut = make("button", "Close"), ask = make("button", "?")
  const shared = [
    {key: ["ArrowLeft", "ArrowUp", "ArrowDown", "ArrowRight"], does: "Move around the page", run: e => move(e.key)},
    {key: "Enter", does: "Open or press it"},
    {key: "Tab", does: "The next thing, also text boxes, lists and sliders"},
    ...FINDS.length ? [{key: "Mod+K", name: /Mac|iP/.test(navigator.platform) ? "⌘ K" : "Ctrl K", does: "Search everything"}] : [],
    {key: "/", does: "Search this page", run() { const s = search(); s.focus(); s.select(); reveal(s) }, when: search},
    {key: links.slice(0, 9).map((_, i) => `${i + 1}`), name: `1 to ${Math.min(9, links.length)}`, does: "Open a tab at the top", run: e => links[e.key - 1].click(), when: () => links.length && !over()},
    {key: "Escape", does: "Close what is open", when: over},   // the browser or the app does it
    {key: "?", does: "Show these shortcuts", run: show}]
  const every = () => [...added, ...shared], keysOf = k => [k.key].flat().map(x => x.length === 1 ? x.toLowerCase() : x), applies = k => !k.when || k.when()
  window.keys = more => { added.push(...more) }
  function show() {
    const taken = new Set()
    list.replaceChildren(...every().filter(applies).flatMap(k => {
      const free = keysOf(k).filter(x => !taken.has(x)); free.forEach(x => taken.add(x))
      return free.length ? [make("div", make("dt", ...(k.name ? [k.name] : free.map(x => NAMES[x] || (x.length === 1 ? x.toUpperCase() : x))).map(x => make("kbd", x))), make("dd", k.does))] : [] }))
    document.body.append(help); help.showModal(); help.scrollTop = 0
  }
  help.id = "shortcuts"; help.tabIndex = -1; help.ariaLabel = "Shortcuts"; help.append(make("h2", "Shortcuts"), list, shut)
  shut.type = ask.type = "button"; shut.onclick = () => help.close()
  help.onkeydown = e => { e.stopPropagation(); if (e.key === "?") { e.preventDefault(); help.close() } }   // the app must not act on keys meant for this
  ask.ariaLabel = ask.title = "Keyboard shortcuts"; ask.className = "keys"; ask.onclick = show; bar.append(make("span", "", ...FINDS.length ? [glass] : [], ask))

  addEventListener("focusin", e => help.contains(e.target) || finder.contains(e.target) || note(e.target))
  addEventListener("hashchange", () => { last = null })
  addEventListener("keydown", e => {
    if (FINDS.length && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key?.toLowerCase() === "k" && !e.defaultPrevented) { e.preventDefault(); if (help.open) help.close(); return seek() }
    if (!e.key || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || help.open) return
    const on = e.target, key = e.key.length === 1 ? e.key.toLowerCase() : e.key, arrow = key.startsWith("Arrow")
    if (writes(on) || arrow && steers(on)) return
    if (e.shiftKey && (arrow || key === " " || key === "Enter")) return
    if ((key === " " || key === "Enter") && on.closest("a[href], button, input:not([type=range]), summary, [role=button]")) return
    const k = every().find(k => k.run && keysOf(k).includes(key) && applies(k))
    if (!k) return
    if (e.repeat && !arrow && key !== "j" && key !== "l") return e.preventDefault()   // only moving and seeking go on while held
    if (k.run(e) !== false) e.preventDefault()
  })
})()
