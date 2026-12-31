// Runs only inside YouTube's embedded player. The page around it may ask for a speed from 1 to 4, and nothing else.
const MOST = 4
let want = 0   // 0 until the page asks, so on any other site nothing changes
const video = () => document.querySelector("video"), advert = () => !!document.querySelector(".ad-showing")
const answer = () => parent.postMessage({homeos: "faster", most: MOST, rate: video()?.playbackRate || 1}, "*")
function apply() { const v = video(); if (want && v && !advert() && Math.abs(v.playbackRate - want) > .01) v.playbackRate = want }
addEventListener("message", e => {
  if (parent === window || e.source !== parent) return
  let said; try { said = JSON.parse(e.data) } catch { return }
  if (said?.homeos === "hello") answer()
  if (said?.homeos === "rate" && said.rate >= 1) { want = Math.min(MOST, Number(said.rate)); apply() }
})
document.addEventListener("ratechange", () => { if (want) { apply(); answer() } }, true)   // YouTube may set its own again
document.addEventListener("playing", apply, true)
