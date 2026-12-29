// The bar on top of every page of this site. Each app's page loads this first, so nothing jumps.
(() => {
  const TABS = /* tabs */ [], root = document.documentElement, bar = document.createElement("nav"), style = document.createElement("style")
  root.classList.add("tabs"); root.style.setProperty("--tabs", "52px")
  style.textContent = `
    #tabs { position: sticky; top: 0; z-index: 10; display: flex; gap: 4px; height: 52px; box-sizing: border-box; margin: 0; padding: 0 max(10px, env(safe-area-inset-left)); overflow-x: auto; scrollbar-width: none; background: #16161d; border-bottom: 1px solid #2a2a36; font: 600 16px/1 system-ui, -apple-system, Roboto, sans-serif; }
    #tabs::-webkit-scrollbar { display: none; }
    #tabs a { flex: none; display: flex; align-items: center; height: 51px; min-height: 0; padding: 0 12px; color: #b4b4c0; text-decoration: none; font: inherit; border-radius: 0; background: none; }
    #tabs a:hover { color: #fff; }
    #tabs a[aria-current] { color: #fff; box-shadow: inset 0 -3px #3b82f6; }
    #tabs a:focus-visible { outline: 3px solid #93c5fd; outline-offset: -4px; }`
  document.head.append(style)
  bar.id = "tabs"; bar.ariaLabel = "HomeOS"
  const links = TABS.map(([name, at]) => { const a = document.createElement("a"); a.textContent = name; a.href = at; bar.append(a); return a })
  function mark() {   // of an app's tabs, the one whose part is open, or else its first
    const here = links.filter(a => a.pathname === location.pathname), part = a => a.hash.replace(/\/$/, "")
    const now = here.find(a => part(a).length > 1 && location.hash.startsWith(part(a))) || here[0]
    links.forEach(a => a === now ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"))
    if (now) bar.scrollLeft = now.offsetLeft - (bar.clientWidth - now.offsetWidth) / 2
  }
  document.body.prepend(bar); mark(); addEventListener("hashchange", mark)
})()
