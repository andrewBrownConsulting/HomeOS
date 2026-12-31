// The bar on top of every page of this site. Each app's page loads this first, so nothing jumps.
(() => {
  const TABS = /* tabs */ [], root = document.documentElement, bar = document.createElement("nav"), style = document.createElement("style")
  root.classList.add("tabs"); root.style.setProperty("--tabs", "52px")
  style.textContent = `
    #tabs { position: sticky; top: 0; z-index: 10; display: flex; gap: 4px; height: 52px; box-sizing: border-box; margin: 0; padding: 0 max(10px, env(safe-area-inset-left)); overflow-x: auto; scrollbar-width: none; scroll-padding-right: 52px; background: #16161d; border-bottom: 1px solid #2a2a36; font: 600 16px/1 system-ui, -apple-system, Roboto, sans-serif; }
    #tabs::-webkit-scrollbar { display: none; }
    #tabs a { flex: none; display: flex; align-items: center; height: 51px; min-height: 0; padding: 0 12px; color: #b4b4c0; text-decoration: none; font: inherit; border-radius: 0; background: none; }
    #tabs a:hover { color: #fff; }
    #tabs a[aria-current] { color: #fff; box-shadow: inset 0 -3px #3b82f6; }
    #tabs :focus-visible { outline: 3px solid #93c5fd; outline-offset: -4px; } #tabs :focus { scroll-margin: 0; }
    #tabs button { display: none; position: sticky; right: 0; flex: none; width: 44px; height: 51px; min-height: 0; margin: 0 0 0 auto; padding: 0; border: 0; border-radius: 0; background: #16161d; color: #b4b4c0; font: inherit; cursor: pointer; }
    #tabs button:hover { color: #fff; } @media (any-pointer: fine) { #tabs button { display: block; } }
    :where(:focus-visible) { outline: 3px solid #93c5fd; outline-offset: 2px; } :where(:focus) { scroll-margin: 8px; }
    #shortcuts { width: min(460px, calc(100vw - 32px)); min-width: 0; max-width: none; height: max-content; max-height: calc(100dvh - 32px); box-sizing: border-box; margin: auto; padding: 20px; overflow: auto; border: 0; border-radius: 20px; background: #1c1c26; color: #fff; font: 16px/1.4 system-ui, -apple-system, Roboto, sans-serif; }
    #shortcuts[open] { display: block; } #shortcuts:focus { outline: none; } #shortcuts::backdrop { background: #000b; }
    #shortcuts h2 { margin: 0 0 12px; font-size: 20px; color: #fff; } #shortcuts dl { margin: 0 0 16px; } #shortcuts dl div { display: flex; align-items: center; gap: 14px; padding: 7px 0; border-top: 1px solid #2a2a36; }
    #shortcuts dt { flex: 0 0 132px; display: flex; flex-wrap: wrap; gap: 4px; } #shortcuts dd { margin: 0; }
    #shortcuts kbd { min-width: 28px; padding: 2px 7px; box-sizing: border-box; border-radius: 7px; background: #2a2a36; font: 600 14px/1.6 system-ui, sans-serif; text-align: center; }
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
  const things = where => [...where.querySelectorAll(CAN)].filter(e => e !== ask && !e.getAttribute("tabindex")?.startsWith("-") && !e.matches(":disabled") && !writes(e) && !steers(e) && shown(e))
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

  const NAMES = {" ": "Space", ArrowLeft: "←", ArrowRight: "→", ArrowUp: "↑", ArrowDown: "↓", Escape: "Esc"}, help = make("dialog"), list = make("dl"), shut = make("button", "Close"), ask = make("button", "?")
  const shared = [
    {key: ["ArrowLeft", "ArrowUp", "ArrowDown", "ArrowRight"], does: "Move around the page", run: e => move(e.key)},
    {key: "Enter", does: "Open or press it"},
    {key: "Tab", does: "The next thing, also text boxes, lists and sliders"},
    {key: "/", does: "Search", run() { const s = search(); s.focus(); s.select(); reveal(s) }, when: search},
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
  ask.ariaLabel = ask.title = "Keyboard shortcuts"; ask.onclick = show; bar.append(ask)

  addEventListener("focusin", e => help.contains(e.target) || note(e.target))
  addEventListener("hashchange", () => { last = null })
  addEventListener("keydown", e => {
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
