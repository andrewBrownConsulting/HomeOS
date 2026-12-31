// The bar on top of every page of this site. Each app's page loads this first, so nothing jumps.
(() => {
  const TABS = /* tabs */ [], FINDS = /* finds */ [], ASKS = /* asks */ "", TOOLS = /* tools */ [], root = document.documentElement, bar = document.createElement("nav"), style = document.createElement("style")
  root.classList.add("tabs"); root.style.setProperty("--tabs", "52px")
  style.textContent = `
    #tabs { position: sticky; top: 0; z-index: 10; display: flex; gap: 4px; height: 52px; box-sizing: border-box; margin: 0; padding: 0 max(10px, env(safe-area-inset-left)); overflow-x: auto; scrollbar-width: none; scroll-padding-right: 96px; background: #16161d; border-bottom: 1px solid #2a2a36; font: 600 16px/1 system-ui, -apple-system, Roboto, sans-serif; }
    #tabs::-webkit-scrollbar { display: none; }
    #tabs a { flex: none; display: flex; align-items: center; height: 51px; min-height: 0; padding: 0 12px; color: #b4b4c0; text-decoration: none; font: inherit; border-radius: 0; background: none; }
    #tabs a:hover { color: #fff; }
    #tabs a[aria-current] { color: #fff; box-shadow: inset 0 -3px #3b82f6; }
    #tabs :focus-visible { outline: 3px solid #93c5fd; outline-offset: -4px; } #tabs :focus { scroll-margin: 0; }
    #tabs span { position: sticky; right: calc(-1 * max(10px, env(safe-area-inset-left))); padding-right: max(10px, env(safe-area-inset-left)); flex: none; display: flex; margin: 0 0 0 auto; background: #16161d; }
    #tabs button { display: grid; place-items: center; width: 44px; height: 51px; min-height: 0; margin: 0; padding: 0; border: 0; border-radius: 0; background: #16161d; color: #b4b4c0; font: inherit; cursor: pointer; }
    #tabs button:hover { color: #fff; } #tabs svg { width: 21px; height: 21px; margin: 0; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; } @media not (any-pointer: fine) { #tabs .keys { display: none; } }
    :where(:focus-visible) { outline: 3px solid #93c5fd; outline-offset: 2px; } :where(:focus) { scroll-margin: 8px; }
    #shortcuts { width: min(460px, calc(100vw - 32px)); min-width: 0; max-width: none; height: max-content; max-height: calc(100dvh - 32px); box-sizing: border-box; margin: auto; padding: 20px; overflow: auto; border: 0; border-radius: 20px; background: #1c1c26; color: #fff; font: 16px/1.4 system-ui, -apple-system, Roboto, sans-serif; }
    #shortcuts[open] { display: block; } #shortcuts:focus { outline: none; } #shortcuts::backdrop { background: #000b; }
    #shortcuts h2 { margin: 0 0 12px; font-size: 20px; color: #fff; } #shortcuts dl { margin: 0 0 16px; } #shortcuts dl div { display: flex; align-items: center; gap: 14px; padding: 7px 0; border-top: 1px solid #2a2a36; }
    #shortcuts dt { flex: 0 0 132px; display: flex; flex-wrap: wrap; gap: 4px; } #shortcuts dd { margin: 0; }
    #shortcuts kbd { min-width: 28px; padding: 2px 7px; box-sizing: border-box; border-radius: 7px; background: #2a2a36; font: 600 14px/1.6 system-ui, sans-serif; text-align: center; }
    #finder { width: min(640px, calc(100vw - 24px)); min-width: 0; max-width: none; height: max-content; max-height: min(720px, calc(100dvh - max(12px, 8vh) - 12px)); box-sizing: border-box; margin: max(12px, 8vh) auto auto; padding: 0; overflow: hidden; border: 0; border-radius: 20px; background: #1c1c26; color: #fff; font: 16px/1.35 system-ui, -apple-system, Roboto, sans-serif; }
    #finder[open] { display: flex; flex-direction: column; } #finder::backdrop { background: #000b; } #finder header { display: flex; flex: none; gap: 8px; padding: 12px; }
    #finder input { flex: 1; min-width: 0; min-height: 48px; margin: 0; padding: 0 14px; box-sizing: border-box; border: 1px solid #6b6b7b; border-radius: 12px; background: #16161d; color: #fff; font: inherit; } #finder button { min-height: 48px; margin: 0; padding: 0 16px; border: 0; border-radius: 12px; background: #2a2a36; color: #fff; font: inherit; font-weight: 600; cursor: pointer; }
    #finder section { min-height: 0; overflow-y: auto; padding: 0 12px 12px; } #finder p { margin: 0 20px 10px; color: #b4b4c0; font-size: 14px; } #finder p:empty { display: none; }
    #finder ul { margin: 0; padding: 0; list-style: none; } #finder ul + ul { margin-top: 8px; padding-top: 8px; border-top: 1px solid #2a2a36; } #finder li { margin: 0; padding: 0; }
    #finder a { display: flex; align-items: center; gap: 12px; min-height: 56px; box-sizing: border-box; padding: 6px 8px; border-radius: 12px; color: #fff; text-decoration: none; font: inherit; } #finder a:hover, #finder a:focus { background: #2a2a36; } #finder :focus-visible { outline: 3px solid #93c5fd; outline-offset: -2px; }
    #finder i { flex: none; display: grid; place-items: center; width: 64px; height: 44px; border-radius: 8px; background: #2a2a36; color: #b4b4c0; font: 12px/1 system-ui, sans-serif; overflow: hidden; } #finder a:hover i, #finder a:focus i { background: #343442; } #finder i > * { grid-area: 1 / 1; } #finder img { width: 64px; height: 44px; object-fit: cover; }
    #finder a > span { min-width: 0; } #finder b, #finder small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } #finder b { font-size: 16px; font-weight: 600; } #finder small { color: #b4b4c0; font-size: 14px; }
    #finder header button { flex: none; } #finder header button:disabled { opacity: .5; } #finder .blue { background: #2563eb; }
    #talk { min-height: 0; overflow-y: auto; padding: 0 16px 16px; overflow-wrap: anywhere; } #talk > * { margin: 0 0 12px; } #talk > :last-child { margin: 0; } #talk .you { width: fit-content; max-width: 85%; margin-left: auto; padding: 9px 14px; box-sizing: border-box; border-radius: 16px; background: #1e3a8a; white-space: pre-line; } #talk .soft { color: #b4b4c0; font-size: 14px; }
    #talk .says p, #talk .says ul { margin: 0 0 8px; padding: 0; color: #fff; font-size: 16px; line-height: 1.5; } #talk .says ul { padding-left: 20px; list-style: disc; } #talk .says ul + ul { border: 0; } #talk .says li { margin: 0 0 4px; } #talk .says b { display: inline; overflow: visible; white-space: normal; }
    #talk .says a { display: inline; min-height: 0; padding: 0; border-radius: 3px; color: #93c5fd; text-decoration: underline; } #talk .says a:hover, #talk .says a:focus { background: none; }
    #talk .check { padding: 14px; border-radius: 14px; background: #2a2a36; } #talk .check p { margin: 0 0 12px; max-height: 24dvh; overflow-y: auto; overscroll-behavior: contain; color: #fff; font-size: 16px; white-space: pre-wrap; } #talk .check p + p { padding: 10px; border-radius: 10px; background: #1a1a22; } #talk .check small + p { font-weight: 600; } #talk .check small + p.long { font-weight: 400; } #talk .check button:disabled { opacity: .5; } #talk .check div { display: flex; flex-wrap: wrap; gap: 8px; } #talk .check button { background: #3b3b4a; } #talk .check .blue { background: #2563eb; }
    #talk .check small { margin: 0 0 4px; } #talk [hidden] { display: none; }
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
  const finder = make("dialog"), what = make("input"), close = make("button", "Close"), told = make("p"), hits = make("section"), glass = make("button"), ask1 = make("button", "Ask"), talk = make("div"), again = make("button", "New chat")
  let stop = null, wait = 0, found = "", enter = false   // found: what the shown hits are for. enter: he pressed it before they came
  const words = s => s.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().split(/\s+/).filter(Boolean)
  const fits = (hit, q) => { const t = words(hit.title).join(" ") + " "; return t === q.join(" ") + " " ? 0 : t.startsWith(q.join(" ")) ? 1 : q.every(w => t.includes(w)) ? 2 : 3 }
  function row(base, h) {
    const a = make("a"), pic = make("i", "", make("span", h.kind)); a.href = base + h.open
    if (h.picture) { const img = make("img"); img.alt = ""; img.onerror = () => img.remove(); img.src = base + h.picture; pic.append(img) }
    a.append(pic, make("span", "", make("b", h.title || "No title"), make("small", [h.kind, h.from].filter(Boolean).join(" · ")))); a.onclick = e => { if (!e.ctrlKey && !e.metaKey && !e.shiftKey) finder.close() }
    return make("li", "", a)
  }
  async function find() {
    stop?.abort(); if (talking) return
    const mine = stop = new AbortController(), text = what.value.trim().slice(0, 100), q = words(text)
    if (text.length < 2) { enter = false; hits.replaceChildren(); told.textContent = ""; return }
    const ready = [], silent = []; let drawn = false, left = FINDS.length, count = 0
    const put = some => { for (const [base, list] of some) { hits.append(make("ul", "", ...list.map(h => row(base, h)))); count += list.length } }
    const draw = () => {   // the best first. What comes in later goes below, so nothing moves away from under his finger
      if (mine.signal.aborted) return
      if (!drawn) { drawn = true; hits.replaceChildren(); hits.scrollTop = 0; found = text }
      put(ready.splice(0).sort((a, b) => fits(a[1][0], q) - fits(b[1][0], q) || FINDS.indexOf(a[0]) - FINDS.indexOf(b[0])))
      const away = silent.length && `${new Intl.ListFormat("en").format(silent.map(at => (TABS.find(t => t[1].startsWith(at)) || [at])[0]))} can't be reached right now. If you were logged out, reload the page.`
      told.textContent = [left ? count ? "" : "Searching…" : !count && !away && `Nothing found for “${text}”.`, !left && away].filter(Boolean).join(" ")
      if (enter && (count || !left)) { enter = false; count ? hits.querySelector("a").click() : ASKS && question() }
    }
    const soon = setTimeout(draw, 500)
    await Promise.all(FINDS.map(async at => {
      try {
        const r = await fetch(at + "api/find?" + new URLSearchParams({q: text, zone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"}), {signal: AbortSignal.any([mine.signal, AbortSignal.timeout(10000)])})
        if (r.redirected || !r.ok) throw 0
        const list = await r.json(); if (list.length) ready.push([at, list])
      } catch { silent.push(at) }
      left--; if (drawn || !left) draw()
    })); clearTimeout(soon)
  }
  // ---- The assistant. Claude thinks, and News, which has the key, asks it. This page keeps the conversation and uses the apps' tools (MCP), since the apps
  // can't reach each other. An app never changes anything before he has said yes to its own sentence about it
  const VERSION = "2026-07-28", CHAT = "homeos-chat", app = at => at.replaceAll("/", ""), wire = b => ({type: "text", text: b})
  let chat = null, talking = false, busy = null, turn = 0   // chat: {tools, reads, messages, results, log}, exactly as Claude got it, for as long as this tab is open
  try { chat = JSON.parse(sessionStorage.getItem(CHAT)); talking = !!chat } catch {}
  const save = () => { try { chat ? sessionStorage.setItem(CHAT, JSON.stringify(chat)) : sessionStorage.removeItem(CHAT) } catch {} }
  async function rpc(at, method, params, signal) {
    const r = await fetch(at + "mcp", {method: "POST", signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]), headers: {"Content-Type": "application/json", Accept: "application/json, text/event-stream", "X-HomeOS": "1", "MCP-Protocol-Version": VERSION, "Mcp-Method": method, ...params.name && {"Mcp-Name": params.name}},
      body: JSON.stringify({jsonrpc: "2.0", id: ++turn, method, params: {...params, _meta: {"io.modelcontextprotocol/protocolVersion": VERSION, "io.modelcontextprotocol/clientInfo": {name: "HomeOS", version: "1"}, "io.modelcontextprotocol/clientCapabilities": {elicitation: {form: {}}}}}})})
    const got = await r.json(); if (got.error || !got.result) throw Error(got.error?.message || "It didn't answer"); return got.result
  }
  async function begin(signal) {   // what every app can do now. It stays the same for the whole conversation, as Claude needs it to
    const all = await Promise.all(TOOLS.map(async ([at]) => { try { return (await rpc(at, "tools/list", {}, signal)).tools.map(t => ({at, ...t})) } catch { signal.throwIfAborted(); return [] } })), tools = all.flat(), missing = TOOLS.filter((_, i) => !all[i].length).map(t => t[1])
    if (!tools.length) throw Error("away")
    chat = {tools: tools.map(t => ({name: app(t.at) + "__" + t.name, description: t.description, input_schema: t.inputSchema})), about: Object.fromEntries(tools.map(t => [app(t.at) + "__" + t.name, {at: t.at, name: t.name, title: t.title, reads: t.annotations?.readOnlyHint === true}])), missing, messages: [], results: {}, log: []}
  }
  const line = (kind, text) => { chat.log.push([kind, text]); draw() }
  function link(text, to) {   // only to an app of this site
    let u; try { u = new URL(to, location.origin) } catch { return text }
    if (u.origin !== location.origin || !TABS.some(t => u.pathname === new URL(t[1], location.origin).pathname)) return text
    const a = make("a", text); a.href = u.href; a.onclick = e => { if (!e.ctrlKey && !e.metaKey && !e.shiftKey) finder.close() }; return a
  }
  function rich(text) {   // the few marks Claude may use. Everything goes in as text
    const inline = s => s.split(/(\*\*(?:[^*\n]|\*(?!\*))+\*\*|\[(?:\\.|[^[\]\\\n]|\[[^[\]\n]*\])+\]\([^)\s]+\))/).map(p => { const l = p.match(/^\[(.+)\]\(([^)\s]+)\)$/); return l ? link(l[1].replace(/\\([[\]])/g, "$1").replaceAll("**", ""), l[2]) : /^\*\*.+\*\*$/.test(p) ? make("b", "", ...inline(p.slice(2, -2))) : p })
    const box = make("div"); let list = null
    for (const l of text.split("\n")) { if (/^\s*[-*] /.test(l)) { if (!list) box.append(list = make("ul")); list.append(make("li", "", ...inline(l.replace(/^\s*[-*] /, "")))) } else { list = null; if (l.trim()) box.append(make("p", "", ...inline(l))) } }
    return box
  }
  function draw(...more) {
    finder.classList.toggle("talks", talking); hits.hidden = talking; talk.hidden = !talking; ask1.textContent = busy ? "Stop" : talking ? "Send" : "Ask"; ask1.hidden = !ASKS; what.placeholder = talking ? "Reply" : ASKS ? "Search or ask" : "Search everything"
    if (!talking) return talk.replaceChildren()
    told.textContent = ""; again.hidden = !!busy
    const last = chat?.messages.at(-1); if (!busy && !more.length && last && (last.role === "user" || last.content.some(b => b.type === "tool_use"))) more = [Object.assign(make("div", "There is no answer yet."), {className: "soft"}), retry()]   // he left the page meanwhile
    talk.replaceChildren(...(chat?.log || []).map(([kind, text]) => { const e = kind === "says" ? rich(text) : make("div", text); e.className = {you: "you", says: "says"}[kind] || "soft"; return e }), ...more, again); talk.scrollTop = talk.scrollHeight
  }
  const retry = () => { const b = make("button", "Try again"); b.type = "button"; b.onclick = () => question(true); return b }
  const think = text => { const e = make("div", text); e.className = "soft"; e.setAttribute("role", "status"); draw(e) }
  function consent(where, says, signal) {
    return new Promise((yes, no) => {
      const cut = says.indexOf("\n"), parts = (cut < 0 ? [says] : [says.slice(0, cut), says.slice(cut).replace(/^\n+/, "")]).map(t => make("p", t)), shown = performance.now(), read = new Set
      const box = make("div"), hint = make("small", "Scroll to its end first."), doit = make("button", "Yes, do it"), not = make("button", "No"); box.className = "check"; doit.className = "blue"; doit.type = not.type = "button"; box.setAttribute("role", "group"); box.ariaLabel = "Shall this be done?"
      box.append(make("small", where), ...parts, hint, make("div", "", doit, not)); parts[0].classList.toggle("long", parts[0].textContent.length > 300)
      const look = () => { parts.forEach(p => { if (p.scrollHeight - p.clientHeight - p.scrollTop < 8) read.add(p); else p.tabIndex = 0 }); hint.hidden = read.size === parts.length; doit.disabled = !hint.hidden || performance.now() - shown < 700 }   // yes only to what he can have seen, and not by a second tap meant for the last question
      parts.forEach(p => { p.onscroll = look }); setTimeout(look, 710); doit.disabled = true; signal.addEventListener("abort", () => no(signal.reason), {once: true}); doit.onclick = e => { if (e.detail < 2) yes(true) }; not.onclick = () => yes(false); draw(box); look(); not.focus({preventScroll: true}); box.scrollIntoView({block: box.offsetHeight > talk.clientHeight ? "start" : "nearest"})
    })
  }
  async function use(b, signal) {
    const t = chat.about[b.name], done = (text, bad) => { chat.results[b.id] = {type: "tool_result", tool_use_id: b.id, content: [wire(text || "(nothing)")], ...bad && {is_error: true}}; save() }
    if (!t) return done("There is no such tool.", true)
    const where = (TOOLS.find(x => x[0] === t.at) || [0, "HomeOS"])[1], params = {name: t.name, arguments: b.input}; let sent = false
    try {
      let got = await rpc(t.at, "tools/call", params, signal)
      for (let n = 0; got.resultType === "input_required" && n < 3; n++) {
        const [key, q] = Object.entries(got.inputRequests || {})[0] || []; if (q?.method !== "elicitation/create") throw Error("It asked for something this page can't give.")
        if (!await consent(where, q.params.message, signal)) { chat.log.push(["did", "You said no. Nothing was changed."]); return done("The person said no. Nothing was changed.", true) }
        sent = true; done("The person said yes, but whether it was done isn't known. Look before trying again.", true); think("Doing it…")
        got = await rpc(t.at, "tools/call", {...params, inputResponses: {[key]: {action: "accept", content: {}}}, requestState: got.requestState}, signal)
        if (got.resultType === "input_required") sent = false
      }
      if (got.resultType === "input_required") throw Error("It kept asking.")
      chat.log.push(["did", got.isError ? `${where}: that didn't work` : sent ? `${where}: done` : `Looked in ${where}`]); done(got.content.filter(c => c.type === "text").map(c => c.text).join("\n"), got.isError)
    } catch (e) {
      if (signal.aborted) throw e
      chat.log.push(["did", sent ? `${where} didn't answer, so look there whether it was done` : `${where} didn't answer`]); if (!sent) done("The app didn't answer: " + e.message, true)
    }
  }
  function settle() {   // every tool Claude called needs a result, also when he stopped it or left the page
    const last = chat.messages.at(-1); if (last?.role !== "assistant") return
    const calls = last.content.filter(b => b.type === "tool_use"); if (calls.length) chat.messages.push({role: "user", content: calls.map(b => chat.results[b.id] || {type: "tool_result", tool_use_id: b.id, content: [wire("Not done: the person stopped it.")], is_error: true})})
    chat.results = {}
  }
  const WHY = {nokey: "There is no Claude key yet. Add it in Settings on Home.", key: "Claude didn't accept the key. Look at it in Settings on Home.", credit: "The Claude account has no credit left.", money: "What is left of this month's money for Claude is kept for your newspaper.", refused: "This chat can't go on, perhaps because HomeOS was updated meanwhile. Start a new one.", busy: "Claude is busy. Try again in a minute.", long: "This chat is full. Start a new one.", unfinished: "Claude couldn't finish that. Try asking in another way."}
  async function question(again_) {
    const text = again_ ? "" : what.value.trim(); if (busy || !text && !again_) return
    stop?.abort(); clearTimeout(wait); enter = false; talking = true; const mine = busy = new AbortController(), signal = mine.signal
    think("Thinking…")
    try {
      if (!chat) await begin(signal)
      settle()
      if (text) {
        const now = `(${new Date().toLocaleString("en-GB", {weekday: "long", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit"})}, ${Intl.DateTimeFormat().resolvedOptions().timeZone}. The page: ${document.title.slice(0, 100)}, ${location.pathname}${location.hash.slice(0, 200)}${chat.missing.length && !chat.messages.length ? `. Can't be reached now: ${chat.missing.join(", ")}` : ""})\n\n`
        const last = chat.messages.at(-1); last?.role === "user" ? last.content.push(wire(now + text)) : chat.messages.push({role: "user", content: [wire(now + text)]})
        chat.log.push(["you", text]); what.value = ""
      }
      for (let n = 0; ; n++) {
        save(); think("Thinking…")
        const body = JSON.stringify({tools: chat.tools, messages: chat.messages}); if (body.length > 450000 || new Blob([body]).size > 500000) throw Error("long")
        const r = await fetch(ASKS + "api/ask", {method: "POST", headers: {"X-HomeOS": "1", "Content-Type": "application/json"}, body, signal: AbortSignal.any([signal, AbortSignal.timeout(170000)])}); if (r.redirected || !r.ok) throw Error("away")
        const got = await r.json(); if (got.error) throw Error(got.error)
        signal.throwIfAborted(); chat.messages.push({role: "assistant", content: got.content}); chat.results = {}
        const says = got.content.filter(b => b.type === "text").map(b => b.text).join("\n\n").trim(); if (says) chat.log.push(["says", says])
        const calls = got.content.filter(b => b.type === "tool_use"); save(); if (!got.more || !calls.length) break
        if (n === 11) { settle(); chat.log.push(["did", "That took too many steps, so I stopped."]); break }
        const reads = calls.filter(b => chat.about[b.name]?.reads); think(reads.length ? `Looking in ${[...new Set(reads.map(b => (TOOLS.find(x => x[0] === chat.about[b.name].at) || [])[1]))].filter(Boolean).join(", ")}…` : "Thinking…")
        await Promise.all(reads.map(b => use(b, signal))); for (const b of calls) if (!reads.includes(b)) await use(b, signal)
        settle()
      }
      busy = null; save(); draw()
    } catch (e) {
      busy = null; const stopped = signal.aborted
      if (!chat) { talking = false; draw(); told.textContent = stopped ? "" : "The assistant can't be reached right now. If you were logged out, reload the page."; return }
      save(); const note = make("div", stopped ? "Stopped." : WHY[e.message] || "The assistant can't be reached right now. If you were logged out, reload the page."); note.className = "soft"; draw(note, ...stopped || ["nokey", "key", "credit", "money", "long", "refused"].includes(e.message) ? [] : [retry()])
    }
    if (finder.open && !talk.contains(document.activeElement)) what.focus()
  }
  again.type = ask1.type = "button"; ask1.className = "blue"; talk.id = "talk"; ask1.onclick = () => busy ? busy.abort() : question()
  again.onclick = () => { chat = null; talking = false; save(); what.value = ""; draw(); what.focus() }

  function seek() { if (finder.open) return what.select(); document.body.append(finder); finder.showModal(); if (!busy) draw(); what.focus(); what.select(); if (what.value) find() }
  finder.id = "finder"; finder.ariaLabel = "Search everything"; what.type = "text"; what.enterKeyHint = "search"; what.autocomplete = "off"; what.spellcheck = false; what.maxLength = ASKS ? 2000 : 100; what.ariaLabel = "Search everything"; told.setAttribute("role", "status")
  what.setAttribute("autocapitalize", "off"); close.type = glass.type = "button"; close.onclick = () => finder.close(); finder.append(make("header", "", what, ask1, close), told, hits, talk); draw()
  what.oninput = () => { enter = false; clearTimeout(wait); wait = setTimeout(find, 200) }; finder.onclose = () => { stop?.abort(); clearTimeout(wait); enter = false }
  finder.onclick = e => { const r = at(finder); if (e.target === finder && (e.clientY > r.bottom || e.clientY < r.top || e.clientX < r.left || e.clientX > r.right)) finder.close() }
  finder.onkeydown = e => {   // the app must not act on keys meant for this
    e.stopPropagation(); if (e.isComposing) return
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); return what.focus(), what.select() }
    const all = [...(talking ? [] : hits.querySelectorAll("a"))], n = all.indexOf(document.activeElement)
    if (!talking && (e.key === "ArrowDown" || e.key === "ArrowUp")) { e.preventDefault(); const to = n + (e.key === "ArrowDown" ? 1 : -1); (to < 0 ? n < 0 ? null : what : all[to])?.focus() }
    if (e.key === "Enter" && e.target === what) {   // the best hit, or else the assistant
      e.preventDefault(); if (e.repeat || busy) return
      if (talking) question(); else if (all.length && found === what.value.trim().slice(0, 100)) all[0].click(); else { clearTimeout(wait); enter = true; find() }
    }
  }
  glass.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.500" cy="10.500" r="6.500"/><path d="m15.500 15.500 5 5"/></svg>'; glass.ariaLabel = glass.title = ASKS ? "Search or ask" : "Search everything"; glass.onclick = seek

  const NAMES = {" ": "Space", ArrowLeft: "←", ArrowRight: "→", ArrowUp: "↑", ArrowDown: "↓", Escape: "Esc"}, help = make("dialog"), list = make("dl"), shut = make("button", "Close"), ask = make("button", "?")
  const shared = [
    {key: ["ArrowLeft", "ArrowUp", "ArrowDown", "ArrowRight"], does: "Move around the page", run: e => move(e.key)},
    {key: "Enter", does: "Open or press it"},
    {key: "Tab", does: "The next thing, also text boxes, lists and sliders"},
    ...FINDS.length ? [{key: "Mod+K", name: /Mac|iP/.test(navigator.platform) ? "⌘ K" : "Ctrl K", does: ASKS ? "Search everything, or ask the assistant" : "Search everything"}] : [],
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
