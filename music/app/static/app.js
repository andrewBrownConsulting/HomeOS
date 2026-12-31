"use strict";

/* ------------------------------------------------------------------ helpers */

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const icon = (name) => `<svg><use href="#i-${name}"/></svg>`;
const fmt = (sec) => {
  if (!sec && sec !== 0) return "";
  sec = Math.floor(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = String(sec % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
};
const totalTime = (sec) => {
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  return h ? `${h} hr ${m} min` : `${m} min`;
};
const norm = (s) => (s || "").toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
  .replace(/\(.*?\)|\[.*?\]/g, "").replace(/&/g, " and ").replace(/[^a-z0-9]+/g, " ").trim();
const coverUrl = (id, size = 300) => (id ? `api/cover/${encodeURIComponent(id)}?size=${size}` : null);
/* Albums without artwork in Navidrome get Deezer's artwork via the server. */
const albumArt = (o, size, albumId, album) => (o.coverArt ? coverUrl(o.coverArt, size) : albumId ?
  `api/cover/al-${encodeURIComponent(albumId)}?size=${size}&artist=${encodeURIComponent(o.artist || "")}&album=${encodeURIComponent(album || "")}` : null);
const bigDeezer = (url) => (url || "").replace(/\/\d+x\d+-/, "/500x500-");
/* Under a path the site's other apps share this storage, so names get a prefix there. */
const KEY = new URL(".", location.href).pathname === "/" ? "" : "home-music:";
/* False when the server runs with DOWNLOADS=off: it only plays what's in the library. */
const canGet = () => S.user?.downloads !== false;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

class SignIn extends Error {}

async function api(path, opts = {}) {
  const o = { method: opts.method || (opts.json !== undefined ? "POST" : "GET"), headers: {} };
  if (opts.json !== undefined) {
    o.body = JSON.stringify(opts.json);
    o.headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, o);
  if (r.status === 401 && path !== "api/login") {
    showLogin();
    throw new SignIn();
  }
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json() : null;
  if (!r.ok) throw new Error((data && data.detail) || `Error ${r.status}`);
  return data;
}

function sub(endpoint, params = {}, post = false) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    for (const x of Array.isArray(v) ? v : [v]) if (x !== undefined && x !== null) q.append(k, x);
  }
  return api(`api/sub/${endpoint}?${q}`, { method: post ? "POST" : "GET" });
}

let toastTimer;
function toast(text, action = null, ms = 3200) {
  const el = $("#toast");
  el.textContent = text;
  if (action) {
    const b = document.createElement("button");
    b.textContent = action.label;
    b.onclick = () => { el.classList.add("hidden"); action.run(); };
    el.append(b);
  }
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
}

/* Items rendered on the page are kept here so clicks can find the object they belong to. */
const registry = new Map();
let regN = 0;
function reg(obj) {
  const id = `r${++regN}`;
  registry.set(id, obj);
  return id;
}

function fromSong(s) {
  return {
    title: s.title, artist: s.artist || s.displayArtist || "", album: s.album, duration: s.duration,
    cover: albumArt(s, 300, s.albumId, s.album), song_id: s.id, album_id: s.albumId, artist_id: s.artistId, track: s.track,
  };
}

const playable = (t) => !!(t && (t.song_id || t.preview));
// Deezer preview links expire, so previews go through the server, which fetches a fresh one
const srcOf = (t) => (t.song_id ? `api/stream/${encodeURIComponent(t.song_id)}`
  : t.deezer_id ? `api/preview/${encodeURIComponent(t.deezer_id)}` : t.preview);
const sameTrack = (a, b) => !!(a && b) && (a.song_id ? a.song_id === b.song_id :
  (a.deezer_id ? a.deezer_id === b.deezer_id : norm(a.title) === norm(b.title) && norm(a.artist) === norm(b.artist)));

/* ------------------------------------------------------------------ state */

const S = {
  user: null, queue: [], unshuffled: null, index: -1, shuffle: false, repeat: "off",
  starred: new Set(), playlists: [], jobs: [], jobsByKey: new Map(), scrobbled: null,
};

/* ------------------------------------------------------------------ colours */

const tintCache = new Map();
function tint(url) {
  if (!url) return Promise.resolve(null);
  if (tintCache.has(url)) return Promise.resolve(tintCache.get(url));
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      try {
        const c = document.createElement("canvas");
        c.width = c.height = 12;
        const ctx = c.getContext("2d");
        ctx.drawImage(img, 0, 0, 12, 12);
        const d = ctx.getImageData(0, 0, 12, 12).data;
        let r = 0, g = 0, b = 0, n = 0;
        for (let i = 0; i < d.length; i += 4) {
          const max = Math.max(d[i], d[i + 1], d[i + 2]), min = Math.min(d[i], d[i + 1], d[i + 2]);
          const w = 1 + (max - min) / 32; // favour colourful pixels
          r += d[i] * w; g += d[i + 1] * w; b += d[i + 2] * w; n += w;
        }
        const k = Math.min(1, 150 / Math.max(r / n, g / n, b / n, 1));
        const col = `rgb(${Math.round((r / n) * k)}, ${Math.round((g / n) * k)}, ${Math.round((b / n) * k)})`;
        tintCache.set(url, col);
        resolve(col);
      } catch {
        resolve(null);
      }
    };
    img.onerror = () => resolve(null);
    img.src = url;
  });
}

/* ------------------------------------------------------------------ rendering bits */

function artistLink(t) {
  if (t.artist_id) return `<a href="#/artist/${esc(t.artist_id)}">${esc(t.artist)}</a>`;
  if (t.artist_deezer_id) return `<a href="#/catalog/artist/${t.artist_deezer_id}">${esc(t.artist)}</a>`;
  return esc(t.artist);
}

function albumLink(t) {
  if (t.album_id) return `<a href="#/album/${esc(t.album_id)}">${esc(t.album)}</a>`;
  if (t.album_deezer_id) return `<a href="#/catalog/album/${t.album_deezer_id}">${esc(t.album)}</a>`;
  return esc(t.album || "");
}

function itemKey(kind, t) {
  return `${kind}:${t.deezer_id ? `d${t.deezer_id}` : `${norm(t.artist)}|${norm(t.title)}`}`;
}

function getBtn(t, kind = "track") {
  if (!canGet()) return "";
  const k = itemKey(kind, t);
  return `<button class="get-btn ${getClass(S.jobsByKey.get(k))}" data-get="${kind}" data-key="${esc(k)}">${getLabel(S.jobsByKey.get(k), kind)}</button>`;
}

function getClass(j) {
  if (!j) return "";
  return j.status === "done" ? "done" : j.status === "failed" ? "failed" : "busy";
}

function getLabel(j, kind) {
  if (!j) return `${icon("download")}${kind === "album" ? "Get album" : "Get"}`;
  switch (j.status) {
    case "done": return `${icon("check")}Added`;
    case "failed": return `${icon("refresh")}Retry`;
    case "downloading": return `<span class="spinner"></span>${j.progress || 0}%`;
    case "importing": return `<span class="spinner"></span>Adding`;
    default: return `<span class="spinner"></span>${j.status === "queued" ? "Queued" : "Searching"}`;
  }
}

function starBtn(t) {
  const on = S.starred.has(t.song_id);
  return `<button class="icon-btn small ${on ? "starred" : ""}" data-star="${esc(t.song_id)}" title="Favourite">${icon("heart")}</button>`;
}

// Only songs added from the recommendations show download progress; past downloads don't matter here.
const recAdded = new Set();
const recJob = (k) => (recAdded.has(k) ? S.jobsByKey.get(k) : null);

function addBtn(t) {
  const k = itemKey("track", t), j = recJob(k);
  const label = j ? getLabel(j, "track") : `${icon("plus")}Add`;
  if (!canGet() && !t.song_id) return dismissBtn("data-rec-dismiss");
  return `<button class="get-btn ${getClass(j)}" data-rec-add data-key="${esc(k)}">${label}</button>${j ? "" : dismissBtn("data-rec-dismiss")}`;
}

const deleteBtn = (t) => (canAdd() ? `<button class="icon-btn small" data-delete-song="${esc(t.song_id)}" data-name="${esc(t.title)}" title="Delete from the server">${icon("trash")}</button>` : "");

function trackRow(t, i, lid, action) {
  const owned = !!t.song_id;
  const playing = sameTrack(current(), t);
  const tag = owned ? "" : `<span class="tag">${t.preview ? "Preview" : "Not in library"}</span> `;
  return `<div class="track ${playing ? "playing" : ""}" data-list="${lid}" data-i="${i}" tabindex="0" role="group" aria-label="${esc([t.title, t.artist].filter(Boolean).join(", "))}" draggable="${owned || canGet()}">
    <div class="num">${t.track || i + 1}</div>
    ${t.cover ? `<img class="cover" loading="lazy" src="${esc(t.cover)}" alt="">` : `<div class="cover"></div>`}
    <div style="min-width:0"><div class="tt">${esc(t.title)}</div><div class="ta">${tag}${artistLink(t)}</div></div>
    <div class="alb">${albumLink(t)}</div>
    <div class="act">${action ? action(t) : owned ? starBtn(t) + deleteBtn(t) : getBtn(t)}</div>
    <div class="dur">${fmt(t.duration)}</div>
    <button class="icon-btn small" data-more title="More">${icon("more")}</button>
  </div>`;
}

function trackList(tracks, { cls = "", limit = 0, context = null, action = null } = {}) {
  if (!tracks.length) return `<div class="empty">Nothing here yet.</div>`;
  const lid = reg(tracks);
  if (context) registry.set(`${lid}:ctx`, context);
  const rows = tracks.map((t, i) => trackRow(t, i, lid, action));
  if (limit && tracks.length > limit) {
    return `<div class="tracks ${cls}">${rows.slice(0, limit).join("")}<div class="more-rows hidden">${rows.slice(limit).join("")}</div>
      <button class="link-btn" data-show-more>Show all ${tracks.length}</button></div>`;
  }
  return `<div class="tracks ${cls}">${rows.join("")}</div>`;
}

function placeholder(name = "library") {
  return `<div class="placeholder">${icon(name)}</div>`;
}

function card({ href, img, title, sub, round = false, tag = "", play = "" }) {
  return `<a class="card ${round ? "round" : ""}" href="${href}">
    <div class="art">${img ? `<img loading="lazy" src="${esc(img)}" alt="">` : placeholder(round ? "home" : "library")}${tag}
    ${play ? `<button class="play-btn green hover-play" data-card-play="${play}" title="Play">${icon("play")}</button>` : ""}</div>
    <div class="t">${esc(title)}</div><div class="s">${sub}</div></a>`;
}

const albumCard = (a) => card({
  href: `#/album/${encodeURIComponent(a.id)}`, img: albumArt(a, 300, a.id, a.name), title: a.name,
  sub: esc([a.year, a.artist].filter(Boolean).join(" · ")), play: reg({ kind: "album", id: a.id }),
});
const catalogAlbumCard = (a, showArtist = true) => card({
  href: a.album_id ? `#/album/${encodeURIComponent(a.album_id)}` : `#/catalog/album/${a.deezer_id}`,
  img: a.cover, title: a.title,
  sub: esc([a.year, showArtist ? a.artist : (a.type && a.type !== "album" ? a.type[0].toUpperCase() + a.type.slice(1) : "Album")].filter(Boolean).join(" · ")),
  tag: a.album_id ? `<span class="tag own">In library</span>` : "",
  play: reg(a.album_id ? { kind: "album", id: a.album_id } : { kind: "calbum", id: a.deezer_id }),
});
const artistCard = (a) => card({
  href: `#/artist/${encodeURIComponent(a.id)}`, img: coverUrl(a.coverArt), title: a.name, round: true,
  sub: a.albumCount ? plural(a.albumCount, "album") : "Artist",
});
const catalogArtistCard = (a) => card({
  href: `#/catalog/artist/${a.deezer_id}`, img: a.picture, title: a.name, round: true, sub: "Artist",
});
const playlistDescription = (p) => (p.comment || "").replace(/^Auto playlist\s*·?\s*/, "");
const playlistCard = (p) => card({
  href: `#/playlist/${encodeURIComponent(p.id)}`, img: coverUrl(p.coverArt), title: p.name,
  sub: plural(p.songCount || 0, "song"), play: reg({ kind: "playlist", id: p.id }),
});

function ago(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} hr ago` : `${Math.round(m / 1440)} days ago`;
}

function section(title, body, { sub: subtitle = "", extra = "" } = {}) {
  return `<section class="section"><div class="section-head"><div><h2>${esc(title)}</h2>${subtitle ? `<div class="sub">${esc(subtitle)}</div>` : ""}</div>${extra}</div>${body}</section>`;
}

const row = (cards) => `<div class="row-scroll">${cards.join("")}</div>`;
const grid = (cards) => `<div class="grid">${cards.join("")}</div>`;
const spinner = () => `<div class="loading"><span class="spinner"></span></div>`;

function hero({ img, kind, title, meta, round = false, color }) {
  return `<header class="hero ${round ? "round" : ""}" style="--hero:${color || "#2a2a36"}">
    ${img ? `<img src="${esc(img)}" alt="">` : placeholder()}
    <div><div class="kind">${esc(kind)}</div><h1>${esc(title)}</h1><div class="meta">${meta}</div></div></header>`;
}

async function colourHero(img) {
  const col = await tint(img);
  const el = $(".hero");
  if (col && el) el.style.setProperty("--hero", col);
}

/* ------------------------------------------------------------------ router */

const view = $("#view");
let routeToken = 0;

const routes = [
  [/^#?\/?$/, homeView],
  [/^#\/search(?:\?q=(.*))?$/, searchView],
  [/^#\/library(?:\/(\w+))?$/, libraryView],
  [/^#\/album\/([^?]+)(?:\?song=(.+))?$/, albumView],
  [/^#\/artist\/(.+)$/, artistView],
  [/^#\/playlist\/(.+)$/, playlistView],
  [/^#\/catalog\/album\/(\d+)$/, catalogAlbumView],
  [/^#\/catalog\/artist\/(\d+)$/, catalogArtistView],
  [/^#\/downloads$/, downloadsView],
  [/^#\/recommended$/, recommendedView],
  [/^#\/account$/, accountView],
];

async function route() {
  const hash = location.hash || "#/";
  const token = ++routeToken;
  const area = hash.split(/[/?]/)[1] || "home";
  $$("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === area ||
    (["album", "artist", "playlist"].includes(area) && a.dataset.nav === "library") ||
    (area === "catalog" && a.dataset.nav === "search")));
  $$(".sidebar-playlists a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === hash));
  closeMenu();
  for (const [re, fn] of routes) {
    const m = hash.match(re);
    if (!m) continue;
    view.innerHTML = spinner();
    $("#main").scrollTop = 0;
    const render = (html) => {
      if (token !== routeToken) return false;
      view.innerHTML = html;
      return true;
    };
    try {
      await fn(render, ...m.slice(1).map((x) => (x === undefined ? undefined : decodeURIComponent(x))));
    } catch (err) {
      if (!(err instanceof SignIn)) render(`<div class="empty">Couldn't load this: ${esc(err.message)}</div>`);
    }
    return;
  }
  location.hash = "#/";
}

const stillOn = (hashPrefix) => (location.hash || "#/").startsWith(hashPrefix);

/* ------------------------------------------------------------------ views */

async function homeView(render) {
  const hour = new Date().getHours();
  const greeting = hour < 5 ? "Good night" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const [recs, newest, recent, playlists] = await Promise.all([
    api("api/recommendations").catch((e) => { if (e instanceof SignIn) throw e; return { sections: [] }; }),
    sub("getAlbumList2", { type: "newest", size: 20 }),
    sub("getAlbumList2", { type: "recent", size: 20 }),
    loadPlaylists(),
  ]);
  const empty = canAdd() && !(newest.albumList2.album || []).length;
  let html = `<header class="home-head"><h1>${greeting}</h1>${canAdd() ? `<div class="head-actions">${empty ? "" : addMusicBtn()}${avatar("home-avatar", true)}</div>` : avatar("home-avatar", true)}</header>`;
  if (empty) return render(html + emptyLibrary());
  const recentAlbums = recent.albumList2.album || [];
  if (recentAlbums.length) html += section("Jump back in", row(recentAlbums.map(albumCard)));
  html += section("Recently added", row((newest.albumList2.album || []).map(albumCard)));
  if (playlists.length) html += section("Your playlists", row(playlists.map(playlistCard)));

  const refresh = `<button class="icon-btn small" data-refresh-recs title="New recommendations">${icon("refresh")}</button>`;
  recs.sections.forEach((s, i) => {
    const opts = { sub: s.subtitle, extra: i === 0 ? refresh : "" };
    if (s.kind === "tracks") html += section(s.title, trackList(s.items, { limit: 5 }), opts);
    if (s.kind === "albums") html += section(s.title, row(s.items.map((a) => catalogAlbumCard(a))), opts);
    if (s.kind === "artists") html += section(s.title, row(s.items.map(catalogArtistCard)), opts);
  });
  if (!recs.sections.length) {
    html += section("Recommendations", `<div class="empty">${recs.building ? `<span class="spinner"></span> Finding music you'll like… this takes a minute the first time.` : "No recommendations yet."}</div>`, { extra: refresh });
  }
  render(html);
  if (recs.building) setTimeout(() => { if (stillOn("#/") && (location.hash || "#/").length <= 2) route(); }, 12000);
}

/* Recommended: songs picked for you. Adding one gets it into your library. */
async function recommendedView(render) {
  if (!render(`<h1>Recommended</h1>
    <p class="muted fy-intro">Songs picked for you from what you listen to.${canGet() ? " Add one to get it into your library." : ""}</p>
    <div id="fy-body">${spinner()}</div>`)) return;
  await loadRecommended();
}

const dismissBtn = (attr) => `<button class="icon-btn small" ${attr} title="Not interested">${icon("x")}</button>`;
const fyAddBtn = () => (canGet() ? `<button class="get-btn" data-fy-add>${icon("plus")}Add</button>` : "") + dismissBtn("data-fy-dismiss");

function fyStatus(t) {
  if (t.status === "downloading") {
    return `<span class="get-btn busy">${getLabel(t.job, "track")}</span>`;
  }
  if (t.status === "failed") return `<button class="get-btn failed" data-fy-add title="${esc(t.message || "")}">${icon("refresh")}Retry</button>`;
  return `<span class="get-btn done">${icon("check")}Added</span>`;
}

let fyTimer, fyShape = "";
async function loadRecommended() {
  clearTimeout(fyTimer);
  let d;
  try {
    d = await api("api/for-you");
  } catch (err) {
    if (!(err instanceof SignIn) && $("#fy-body")) $("#fy-body").innerHTML = `<div class="empty">Couldn't load recommendations: ${esc(err.message)}</div>`;
    return;
  }
  const el = $("#fy-body");
  if (!el || !stillOn("#/recommended")) return;
  const busy = d.building || d.added.some((t) => t.status === "downloading");
  if (busy) fyTimer = setTimeout(() => stillOn("#/recommended") && loadRecommended(), d.building ? 8000 : 4000);
  // same songs as last time: only refresh the status of the added ones, so the page doesn't jump
  const shape = JSON.stringify([d.building, d.added.map((t) => [t.title, t.artist]), d.items.map((t) => [t.title, t.artist])]);
  const rows = $$("#fy-body .fy-added .track");
  if (shape === fyShape && el.dataset.rendered && rows.length === d.added.length) {
    d.added.forEach((t, i) => {
      const act = rows[i].querySelector(".act"), html = fyStatus(t);
      if (act._html !== html) act.innerHTML = act._html = html;
      Object.assign(registry.get(rows[i].dataset.list)[i], t);
    });
    return;
  }
  fyShape = shape;
  el.dataset.rendered = "1";
  const refresh = `<span class="fy-actions">${canGet() && d.items.length > 1 && !d.building ? `<button class="link-btn" data-fy-add-all>Add all</button>` : ""}
    <button class="link-btn" data-fy-refresh ${d.building ? "disabled" : ""}>${d.building ? "Finding songs…" : "New picks"}</button></span>`;
  let html = "";
  if (d.added.length) {
    html += section("Added", trackList(d.added, { cls: "recs fy-added", action: fyStatus }), { sub: "Where your picks ended up" });
  }
  const body = d.items.length ? trackList(d.items, { cls: "recs", action: fyAddBtn })
    : `<div class="empty">${d.building ? `<span class="spinner"></span> Finding songs you'll like… this takes a minute.` : "No recommendations right now. Try <b>New picks</b>."}</div>`;
  html += section("For you", body, { sub: "Press a song to hear a preview", extra: refresh });
  const scroll = $("#main").scrollTop;
  el.innerHTML = html;
  $("#main").scrollTop = scroll;
}

let searchTimer;
async function searchView(render, q = "") {
  render(`<div class="searchbox">${icon("search")}<input id="q" type="search" placeholder="Songs, albums or artists" autocomplete="off" value="${esc(q)}"></div>
    <div id="results"></div>`);
  const input = $("#q");
  let found;
  const search = () => {
    clearTimeout(searchTimer);
    searchTimer = 0;
    if (!input.isConnected) return; // he has left the page
    const v = input.value.trim();
    history.replaceState(null, "", v ? `#/search?q=${encodeURIComponent(v)}` : "#/search");
    found = runSearch(v);
  };
  input.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(search, 350);
  });
  input.onkeydown = async (e) => { // down or Enter goes to the first result, Escape leaves the box
    if (e.isComposing || !["ArrowDown", "Enter", "Escape"].includes(e.key)) return;
    e.preventDefault();
    if (e.key === "Escape") return input.blur();
    if (searchTimer) search();
    const first = () => $("#results :is(.track, a, button)");
    if (!first()) await found;
    if (document.activeElement === input) first()?.focus();
  };
  if (!q && matchMedia("(min-width: 761px)").matches) input.focus();
  found = runSearch(q);
}

let searchToken = 0;
async function runSearch(q) {
  const box = $("#results");
  const token = ++searchToken;
  if (!q) {
    const recent = JSON.parse(localStorage.getItem(KEY + "recentSearches") || "[]");
    box.innerHTML = recent.length ? section("Recent searches", `<div class="chips">${recent.map((r) =>
      `<a class="chip" href="#/search?q=${encodeURIComponent(r)}">${esc(r)}</a>`).join("")}</div>`) :
      `<div class="empty">Search your library and every song on Deezer. Songs you don't have ${canGet() ? "yet can be previewed, then downloaded with <b>Get</b>" : "can be previewed"}.</div>`;
    return;
  }
  const recent = JSON.parse(localStorage.getItem(KEY + "recentSearches") || "[]").filter((r) => r.toLowerCase() !== q.toLowerCase());
  localStorage.setItem(KEY + "recentSearches", JSON.stringify([q, ...recent].slice(0, 10)));
  box.innerHTML = `<div id="lib-results"></div><div id="cat-results">${spinner()}</div>`;
  sub("search3", { query: q, songCount: 8, albumCount: 12, artistCount: 8 }).then((d) => {
    if (token !== searchToken) return;
    const r = d.searchResult3 || {};
    const songs = (r.song || []).map(fromSong), albums = r.album || [], artists = r.artist || [];
    if (!songs.length && !albums.length && !artists.length) return;
    let html = "";
    if (songs.length) html += section("In your library", trackList(songs, { limit: 4 }));
    if (artists.length) html += section(songs.length ? "Your artists" : "In your library", row(artists.map(artistCard)));
    if (albums.length) html += section("Your albums", row(albums.map(albumCard)));
    $("#lib-results").innerHTML = html;
  }).catch(() => {});
  try {
    const c = await api(`api/catalog/search?q=${encodeURIComponent(q)}`);
    if (token !== searchToken) return;
    let html = "";
    const artistFirst = c.artists.length && norm(c.artists[0].name) === norm(q);
    if (artistFirst) html += section("Artists", row(c.artists.map(catalogArtistCard)));
    if (c.tracks.length) html += section("Songs", trackList(c.tracks, { limit: artistFirst ? 5 : 10 }), { sub: "Play the ones you have, preview the rest" });
    if (c.artists.length && !artistFirst) html += section("Artists", row(c.artists.map(catalogArtistCard)));
    if (c.albums.length) html += section("Albums", row(c.albums.map((a) => catalogAlbumCard(a))));
    $("#cat-results").innerHTML = html || `<div class="empty">No results for “${esc(q)}”.</div>`;
  } catch (err) {
    if (token === searchToken && !(err instanceof SignIn)) $("#cat-results").innerHTML = `<div class="empty">Catalogue search failed: ${esc(err.message)}</div>`;
  }
}

const LIB_TABS = [["albums", "Albums"], ["artists", "Artists"], ["playlists", "Playlists"], ["favourites", "Favourites"]];

function bytes(n) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${units[i]}`;
}

const barRows = (rows, total) => `<div class="st-rows">${rows.map(([label, size, href]) => `<div class="st-row">
  <div class="st-label">${href ? `<a href="${esc(href)}">${esc(label)}</a>` : esc(label)}</div>
  <div class="st-bar"><span style="width:${total ? Math.max(1, (size / total) * 100) : 0}%"></span></div>
  <div class="st-size">${bytes(size)}</div></div>`).join("")}</div>`;

const avatar = (cls, link) => {
  const letter = esc(((S.user && S.user.user) || "?").slice(0, 1).toUpperCase());
  return link ? `<a class="avatar ${cls}" href="#/account" title="Account">${letter}</a>` : `<div class="avatar ${cls}">${letter}</div>`;
};

/* Account: who you're signed in as, how much space the music takes, and signing out. */
async function accountView(render) {
  const u = S.user || {};
  if (!render(`<div class="account-head">${u.site_login ? "" : avatar("big")}<div>
      ${u.site_login ? "<h1>Your music</h1>" : `<div class="muted small-caps">Signed in as</div><h1>${esc(u.user || "")}</h1>`}
      <div class="muted">${u.listenbrainz ? `${icon("check")} Your plays are sent to ListenBrainz` : "ListenBrainz isn't connected"}</div></div>
      ${u.site_login ? "" : `<button class="btn" data-logout>Sign out</button>`}</div>
    <h2 class="account-sub">Storage</h2><div id="storage-body">${spinner()}</div><div id="removed-body"></div>`)) return;
  if (canAdd()) loadRemoved();
  await loadStorage(false);
}

async function loadStorage(fresh) {
  let d;
  try {
    d = await api(`api/storage${fresh ? "?fresh=1" : ""}`);
  } catch (err) {
    if (!(err instanceof SignIn) && $("#storage-body")) $("#storage-body").innerHTML = `<div class="empty">Couldn't check storage: ${esc(err.message)}</div>`;
    return;
  }
  const el = $("#storage-body");
  if (!el) return;
  const musicPct = (d.total / d.disk.total) * 100, otherPct = ((d.disk.used - d.total) / d.disk.total) * 100;
  const top = d.artists[0]?.size || 0;
  el.innerHTML = `<div class="st-hero">
      <div class="st-big">${bytes(d.total)}</div>
      <div class="muted">${plural(d.songs, "song")} · ${plural(d.files, "audio file")} · ${bytes(d.disk.free)} free of ${bytes(d.disk.total)}</div>
      <div class="st-disk" title="Music ${bytes(d.total)}, everything else ${bytes(d.disk.used - d.total)}, free ${bytes(d.disk.free)}">
        <span class="music" style="width:${musicPct}%"></span><span class="other" style="width:${Math.max(0, otherPct)}%"></span></div>
      <div class="st-legend"><span><i class="music"></i>Music</span><span><i class="other"></i>Everything else</span><span><i></i>Free</span></div>
    </div>
    ${section("Where it came from", barRows(d.sources, d.total))}
    ${section("Formats", barRows(d.formats, d.total))}
    ${section("Biggest artists", barRows(d.artists.map((a) => [`${a.name} · ${plural(a.songs, "song")}`, a.size, a.artist_id ? `#/artist/${encodeURIComponent(a.artist_id)}` : ""]), top))}
    <div id="dupes"></div>
    <div class="actions"><span class="muted">Checked ${ago(d.checked)}</span><button class="link-btn" data-storage-refresh>Check again</button></div>`;
  loadDupes();
}

const dupeVersion = (v) => `<b>${esc(v.title)}</b> <span class="muted">· ${esc(v.album)} · ${esc(v.format)} · ${bytes(v.size)}</span>`;
const dupeRow = (x) => `<div class="dupe"><div>${icon("check")} ${dupeVersion(x.kept)}</div>
  ${x.removed.map((r) => `<div class="dupe-gone">${icon("x")} ${dupeVersion(r)}</div>`).join("")}</div>`;

async function loadDupes() {
  const el = $("#dupes");
  if (el && canAdd() && !canGet()) return loadDoubles(el);
  if (!el || !canGet()) return;
  let d;
  try {
    d = await api("api/duplicates");
  } catch (err) {
    if (!(err instanceof SignIn)) el.innerHTML = `<div class="empty">Couldn't check for duplicates: ${esc(err.message)}</div>`;
    return;
  }
  if (!$("#dupes")) return;
  const n = d.pending.reduce((sum, x) => sum + x.removed.length, 0);
  const saving = d.pending.reduce((sum, x) => sum + x.removed.reduce((a, r) => a + r.size, 0), 0);
  let html = section("Duplicates", d.pending.length
    ? `<p class="muted">${n === 1 ? "1 extra copy" : `${n} extra copies`} of ${plural(d.pending.length, "song")} (${bytes(saving)}). The remastered studio version is kept;
       live, demo and remix versions, greatest-hits copies and lower-quality files go. This happens on its own after downloads finish.</p>
       <div class="dupes">${d.pending.map(dupeRow).join("")}</div>`
    : `<p class="muted">No duplicates. When more than one version of a song comes in, the remastered studio version is kept and the rest are removed.</p>`,
    { extra: d.pending.length ? `<button class="btn" data-dupes-remove ${d.running ? "disabled" : ""}>${d.running ? "Removing…" : "Remove them now"}</button>` : "" });
  if (d.log.length) {
    html += section("Removed recently", `<div class="dupes">${d.log.slice(0, 30).map(dupeRow).join("")}</div>`,
      { sub: "Removed files are kept in a trash folder for 14 days" });
  }
  el.innerHTML = html;
}
const ALBUM_SORTS = [["newest", "Recently added"], ["alphabeticalByName", "A–Z"], ["alphabeticalByArtist", "Artist"], ["frequent", "Most played"], ["random", "Random"]];

async function libraryView(render, tab = "albums") {
  const tabs = `<div class="chips">${LIB_TABS.map(([k, label]) => `<a class="chip ${k === tab ? "active" : ""}" href="#/library/${k}">${label}</a>`).join("")}</div>`;
  if (tab === "albums") {
    const sort = sessionStorage.getItem(KEY + "albumSort") || "newest";
    const sorts = `<div class="chips">${ALBUM_SORTS.map(([k, label]) => `<button class="chip ${k === sort ? "active" : ""}" data-album-sort="${k}">${label}</button>`).join("")}</div>`;
    const d = await sub("getAlbumList2", { type: sort, size: 120 });
    const albums = d.albumList2.album || [];
    if (!albums.length && canAdd()) return render(`<h1>Library</h1>${tabs}${emptyLibrary()}`);
    render(`${canAdd() ? `<header class="home-head"><h1>Library</h1>${addMusicBtn()}</header>` : "<h1>Library</h1>"}${tabs}${sorts}<div id="album-grid">${grid(albums.map(albumCard))}</div>
      ${albums.length === 120 ? `<div class="actions"><button class="btn" data-more-albums="120">Load more</button></div>` : ""}`);
  } else if (tab === "artists") {
    const d = await sub("getArtists").catch((err) => {
      if (canAdd() && /empty/.test(err.message)) return { artists: {} }; // the engine calls an empty library an error
      throw err;
    });
    const artists = (d.artists.index || []).flatMap((i) => i.artist || []);
    if (!artists.length && canAdd()) return render(`<h1>Library</h1>${tabs}${emptyLibrary()}`);
    render(`<h1>Library</h1>${tabs}${grid(artists.map(artistCard))}`);
  } else if (tab === "storage") {
    location.replace("#/account");
  } else if (tab === "playlists") {
    const playlists = await loadPlaylists();
    render(`<h1>Library</h1>${tabs}
      ${section("Playlists", playlists.length ? grid(playlists.map(playlistCard)) : `<div class="empty">No playlists yet.</div>`,
        { extra: `<button class="btn" data-new-playlist>${icon("plus")}New playlist</button>` })}`);
  } else {
    const d = await sub("getStarred2");
    const st = d.starred2 || {};
    const songs = (st.song || []).map(fromSong);
    let html = `<h1>Library</h1>${tabs}`;
    if (songs.length) {
      html += `<div class="actions" style="padding-top:0"><button class="play-btn green" data-play-all title="Play">${icon("play")}</button></div>`;
      html += section("Favourite songs", trackList(songs));
    }
    if ((st.album || []).length) html += section("Favourite albums", grid(st.album.map(albumCard)));
    if ((st.artist || []).length) html += section("Favourite artists", grid(st.artist.map(artistCard)));
    if (!songs.length && !(st.album || []).length) html += `<div class="empty">Tap the ♥ on a song to add it here.</div>`;
    render(html);
  }
}

async function albumView(render, id, song) {
  const a = (await sub("getAlbum", { id })).album;
  const songs = (a.song || []).map(fromSong);
  const img = albumArt(a, 600, a.id, a.name);
  const meta = `<a href="#/artist/${esc(a.artistId)}">${esc(a.artist)}</a> · ${[a.year, plural(songs.length, "song"), totalTime(a.duration || 0)].filter(Boolean).join(" · ")}`;
  const ok = render(hero({ img, kind: "Album", title: a.name, meta }) +
    `<div class="actions"><button class="play-btn green" data-play-all title="Play">${icon("play")}</button>
     <button class="icon-btn" data-shuffle-all title="Shuffle">${icon("shuffle")}</button>
     ${canAdd() ? `<button class="btn" data-delete-album="${esc(id)}" data-name="${esc(a.name)}">${icon("trash")}Delete album</button>` : ""}</div>` +
    trackList(songs, { cls: "no-cover" }) + `<div id="album-missing"></div><div id="more-by"></div>`);
  if (!ok) return;
  const el = song && $$("#view .track")[songs.findIndex((t) => t.song_id === song)];
  if (el) { // he came for this song
    el.classList.add("found");
    el.scrollIntoView({ block: "center" });
    el.focus({ preventScroll: true });
  }
  colourHero(img);
  missingFromAlbum(a.artist, a.name);
  moreByArtist(a.artist, a.name);
}

const restBtn = (deezerId, n) => !canGet() ? "" :
  `<button class="btn" data-get-rest="${esc(deezerId)}">${icon("download")}Get the other ${plural(n, "song")}</button>`;

async function missingFromAlbum(artist, title) {
  try {
    const { album } = await api(`api/catalog/album-match?artist=${encodeURIComponent(artist)}&title=${encodeURIComponent(title)}`);
    const missing = (album?.items || []).filter((t) => !t.song_id);
    const el = $("#album-missing");
    if (!el || !missing.length) return;
    $("#view .actions")?.insertAdjacentHTML("beforeend", restBtn(album.deezer_id, missing.length));
    el.innerHTML = section("Missing from this album", trackList(missing, { cls: "no-cover" }),
      { sub: `You have ${album.items.length - missing.length} of ${plural(album.items.length, "song")}` });
  } catch { /* optional extra */ }
}

async function getRestOfAlbum(btn) {
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span>Queuing…`;
  try {
    const r = await api(`api/catalog/album/${btn.dataset.getRest}/get-missing`, { method: "POST" });
    toast(r.songs ? `Getting ${plural(r.songs, "song")}…` : "You already have every song");
    btn.innerHTML = `${icon("check")}Getting the rest`;
    await fetchJobs();
    pollJobs();
  } catch (err) {
    btn.disabled = false;
    btn.innerHTML = `${icon("download")}Get the rest`;
    if (!(err instanceof SignIn)) toast(err.message);
  }
}

async function moreByArtist(name, exceptTitle) {
  try {
    const { deezer_id } = await api(`api/catalog/artist-id?name=${encodeURIComponent(name)}`);
    if (!deezer_id) return;
    const c = await api(`api/catalog/artist/${deezer_id}`);
    const missing = c.albums.filter((x) => !x.album_id && norm(x.title) !== norm(exceptTitle) && x.type !== "single");
    const el = $("#more-by");
    if (el && missing.length) {
      el.innerHTML = section(`More by ${name}`, row(missing.slice(0, 20).map((x) => catalogAlbumCard(x, false))),
        { sub: "Not in your library yet", extra: `<a class="link-btn" href="#/catalog/artist/${deezer_id}">Discography</a>` });
    }
  } catch { /* optional extra */ }
}

const getAllBtn = (deezerId, name) => !canGet() ? "" :
  `<button class="btn" data-get-all="${esc(deezerId)}" data-name="${esc(name)}">${icon("download")}Add it all</button>`;

async function getWholeArtist(btn) {
  const name = btn.dataset.name;
  if (!confirm(`Get everything by ${name} that you don't have yet? It'll be sorted into your playlists as it arrives.`)) return;
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span>Finding everything…`;
  try {
    const r = await api(`api/catalog/artist/${btn.dataset.getAll}/get-all`, { method: "POST" });
    const parts = [r.albums && plural(r.albums, "album"), r.songs && plural(r.songs, "song")].filter(Boolean);
    toast(parts.length ? `Getting ${parts.join(" and ")} by ${name}` : `You already have everything by ${name}`);
    btn.innerHTML = `${icon("check")}${parts.length ? "Getting it all" : "All in your library"}`;
    pollJobs();
  } catch (err) {
    btn.disabled = false;
    btn.innerHTML = `${icon("download")}Add it all`;
    if (!(err instanceof SignIn)) toast(err.message);
  }
}

async function artistView(render, id) {
  const a = (await sub("getArtist", { id })).artist;
  const albums = a.album || [];
  const top = await sub("getTopSongs", { artist: a.name, count: 10 }).then((d) => (d.topSongs.song || []).map(fromSong)).catch(() => []);
  const img = coverUrl(a.coverArt, 600);
  const ok = render(hero({ img, kind: "Artist", title: a.name, meta: plural(albums.length, "album") + " in your library", round: true }) +
    `<div class="actions"><button class="play-btn green" data-play-artist="${esc(id)}" title="Play">${icon("play")}</button>
     <button class="icon-btn" data-play-artist="${esc(id)}" data-shuffle="1" title="Shuffle">${icon("shuffle")}</button></div>` +
    (top.length ? section("Popular", trackList(top, { limit: 5 })) : "") +
    section("Albums", grid(albums.map(albumCard))) + `<div id="artist-more">${spinner()}</div>`);
  if (!ok) return;
  colourHero(img);
  try {
    const { deezer_id } = await api(`api/catalog/artist-id?name=${encodeURIComponent(a.name)}`);
    const el = () => $("#artist-more");
    if (!deezer_id) return el() && (el().innerHTML = "");
    const c = await api(`api/catalog/artist/${deezer_id}`);
    if (!el()) return;
    $("#view .actions")?.insertAdjacentHTML("beforeend", getAllBtn(deezer_id, a.name));
    const missing = c.albums.filter((x) => !x.album_id);
    let html = "";
    const notOwnedTop = c.top.filter((t) => !t.song_id);
    if (notOwnedTop.length) html += section("Popular songs you don't have", trackList(notOwnedTop, { limit: 5 }));
    if (missing.length) html += section("Not in your library", row(missing.map((x) => catalogAlbumCard(x, false))),
      { extra: `<a class="link-btn" href="#/catalog/artist/${deezer_id}">Full discography</a>` });
    if (c.related.length) html += section("Fans also like", row(c.related.map(catalogArtistCard)));
    el().innerHTML = html;
  } catch {
    const el = $("#artist-more");
    if (el) el.innerHTML = "";
  }
}

async function playlistView(render, id) {
  const p = (await sub("getPlaylist", { id })).playlist;
  const songs = (p.entry || []).map(fromSong);
  const img = coverUrl(p.coverArt, 600);
  const meta = (playlistDescription(p) ? `${esc(playlistDescription(p))}<br>` : "") +
    [plural(songs.length, "song"), totalTime(p.duration || 0)].filter(Boolean).map(esc).join(" · ");
  const ok = render(hero({ img, kind: "Playlist", title: p.name, meta }) +
    `<div class="actions"><button class="play-btn green" data-play-all title="Play">${icon("play")}</button>
     <button class="icon-btn" data-shuffle-all title="Shuffle">${icon("shuffle")}</button>
     <button class="icon-btn" data-playlist-menu="${esc(id)}" data-name="${esc(p.name)}" title="More">${icon("more")}</button></div>` +
    `<div class="searchbox pl-search">${icon("search")}<input id="pl-q" type="search" placeholder="Add a song: type and press Enter" autocomplete="off"></div>
     <div id="pl-q-hint" class="muted"></div>` +
    (songs.length ? trackList(songs, { context: { playlist: id }, action: playlistActions }) : `<div class="empty" id="pl-empty">Nothing here yet.</div>`) +
    `<div class="tracks" id="pl-pending" data-pid="${esc(id)}"></div><div id="pl-recs" data-pid="${esc(id)}"></div>`);
  if (!ok) return;
  plShown = { pid: id, ids: new Set(songs.map((t) => t.song_id)) };
  playlistSearch(id);
  renderPending();
  colourHero(img);
  playlistRecs(id);
}

function playlistSearch(pid) {
  const input = $("#pl-q"), hint = $("#pl-q-hint");
  let top = null, asked = "", timer = null;
  const find = async (q) => {
    asked = q;
    const tracks = canGet() ? (await api(`api/catalog/search?q=${encodeURIComponent(q)}`)).tracks
      : ((await sub("search3", { query: q, songCount: 1, albumCount: 0, artistCount: 0 })).searchResult3.song || []).map(fromSong);
    if (asked !== q) return top;
    top = tracks[0] || null;
    hint.innerHTML = top ? `Enter adds <b>${esc(top.title)}</b> · ${esc(top.artist)}${top.song_id ? "" : " <span class=\"tag\">Download</span>"}` : "No match";
    return top;
  };
  input.oninput = () => {
    clearTimeout(timer);
    const q = input.value.trim();
    top = null;
    hint.textContent = "";
    if (q) timer = setTimeout(() => find(q).catch(() => {}), 300);
  };
  input.onkeydown = async (e) => {
    if (e.key !== "Enter") return;
    const q = input.value.trim();
    if (!q) return;
    clearTimeout(timer);
    try {
      const t = top && asked === q ? top : await find(q);
      if (!t) return toast(`Nothing found for “${q}”`);
      input.value = "";
      hint.textContent = "";
      top = null;
      const owned = !canGet() && t.song_id;  // it came from the library, so add exactly that song
      if (owned && !((await sub("getPlaylist", { id: pid })).playlist.entry || []).some((s) => s.id === owned)) {
        await sub("updatePlaylist", { playlistId: pid, songIdToAdd: [owned] }, true);
      }
      const r = owned ? { added: true } : await api(`api/playlist-suggestions/${encodeURIComponent(pid)}/add`, {
        json: { title: t.title, artist: t.artist, album: t.album, duration: t.duration, deezer_id: t.deezer_id, cover: t.cover } });
      if (r.added) {
        toast(`Added ${t.title}`);
        loadPlaylists();
        await refreshPlaylistPage(pid);
        $("#pl-q")?.focus();
      } else {
        S.jobs = [r.job, ...S.jobs.filter((j) => j.id !== r.job.id)];
        S.jobsByKey.set(itemKey("track", t), r.job);
        renderPending();
        pollJobs();
        toast(`Getting ${t.title}, it'll be added when it's ready`);
      }
    } catch (err) {
      if (!(err instanceof SignIn)) toast(err.message);
    }
  };
}

async function refreshPlaylistPage(pid) {
  if (!stillOn(`#/playlist/${encodeURIComponent(pid)}`)) return;
  const scroll = $("#main").scrollTop;
  await route();
  $("#main").scrollTop = scroll;
}

/* Songs on their way into the open playlist: still downloading, or done but not added yet. */
let plShown = null, pendingRefresh = null;
function pendingJobs(pid, have) {
  const now = Date.now() / 1000;
  return S.jobs.filter((j) => j.kind === "track" && (j.playlists || []).includes(pid) && !have.has(j.song_id) &&
    (j.status === "done" ? now - j.updated < 90 : j.status === "failed" ? !j.auto : true)).reverse();
}

function pendingRow(j) {
  const failed = j.status === "failed";
  const status = failed ? "Couldn't get it" : j.status === "downloading" ? `Downloading ${j.progress || 0}%`
    : ["importing", "done"].includes(j.status) ? "Adding" : j.status === "queued" ? "Queued" : "Searching";
  return `<div class="track pending ${failed ? "failed" : ""}">
    <div class="num"></div>
    <div class="cover pending-cover">${j.cover ? `<img src="${esc(j.cover)}" alt="">` : ""}${failed ? "" : `<span class="spinner"></span>`}</div>
    <div style="min-width:0"><div class="tt">${esc(j.title)}</div><div class="ta"><span class="tag">${status}</span> ${esc(j.artist)}</div></div>
    <div class="alb">${esc(j.album || "")}</div>
    <div class="act">${failed ? `<button class="icon-btn small" data-job-retry="${esc(j.id)}" title="Try again">${icon("refresh")}</button>` : ""}<button class="icon-btn small" data-pending-remove="${esc(j.id)}" title="Remove from playlist">${icon("minus")}</button></div>
    <div class="dur">${fmt(j.duration)}</div>
    <div></div>
  </div>`;
}

function renderPending() {
  const el = $("#pl-pending");
  if (!el || !plShown || el.dataset.pid !== plShown.pid) return;
  const jobs = pendingJobs(plShown.pid, plShown.ids);
  const html = jobs.map(pendingRow).join("");
  if (el._html !== html) el.innerHTML = el._html = html;
  $("#pl-empty")?.classList.toggle("hidden", jobs.length > 0);
  // a finished download lands in the playlist a moment later; reload once it has
  if (jobs.some((j) => j.status === "done") && !pendingRefresh) {
    const pid = plShown.pid;
    pendingRefresh = setTimeout(() => { pendingRefresh = null; refreshPlaylistPage(pid); }, 2500);
  }
}

async function removePending(btn) {
  const pid = $("#pl-pending").dataset.pid, id = btn.dataset.pendingRemove;
  btn.disabled = true;
  try {
    await api(`api/playlists/${encodeURIComponent(pid)}/remove`, { json: { job_id: id } });
    const j = S.jobs.find((x) => x.id === id);
    if (j) j.playlists = (j.playlists || []).filter((p) => p !== pid);
    renderPending();
    toast(j ? `Removed ${j.title}` : "Removed");
  } catch (err) {
    btn.disabled = false;
    if (!(err instanceof SignIn)) toast(err.message);
  }
}

const playlistActions = (t) => `${t.song_id ? starBtn(t) : ""}<button class="icon-btn small" data-pl-remove title="Remove from playlist">${icon("minus")}</button>`;

async function removeFromPlaylist(btn) {
  const rowEl = btn.closest("[data-list]");
  const pid = registry.get(`${rowEl.dataset.list}:ctx`).playlist;
  const t = registry.get(rowEl.dataset.list)[Number(rowEl.dataset.i)];
  btn.disabled = true;
  try {
    await api(`api/playlists/${encodeURIComponent(pid)}/remove`, { json: { index: Number(rowEl.dataset.i), song_id: t.song_id } });
    toast(`Removed ${t.title}`);
    loadPlaylists();
    await refreshPlaylistPage(pid);
  } catch (err) {
    btn.disabled = false;
    if (!(err instanceof SignIn)) toast(err.message);
  }
}

let recsTimer;
async function playlistRecs(id) {
  clearTimeout(recsTimer);
  const holder = () => { const el = $("#pl-recs"); return el && el.dataset.pid === id ? el : null; };
  let d;
  try {
    d = await api(`api/playlist-suggestions/${encodeURIComponent(id)}`);
  } catch (err) {
    if (!(err instanceof SignIn) && holder()) holder().innerHTML = "";
    return;
  }
  const el = holder();
  if (!el || !d.enabled) return;
  const refresh = `<button class="link-btn" data-recs-refresh="${esc(id)}" ${d.building ? "disabled" : ""}>${d.building ? "Finding songs…" : "New picks"}</button>`;
  let body;
  for (const t of d.items) if (!t.cover && t.song_id) t.cover = albumArt({ coverArt: t.cover_art, artist: t.artist }, 300, t.album_id, t.album);
  if (d.items.length) body = trackList(d.items, { cls: "recs", action: addBtn, context: { recsFor: id } });
  else if (d.building) body = `<div class="empty"><span class="spinner"></span> ${d.ai ? "The AI is picking songs for this playlist. This can take a minute…" : "Picking songs for this playlist…"}</div>`;
  else if (d.error) body = `<div class="empty">Couldn't get recommendations: ${esc(d.error)}</div>`;
  else if (d.empty) body = `<div class="empty">Add a few songs and recommendations will show up here.</div>`;
  else body = `<div class="empty">No recommendations right now. Try <b>New picks</b>.</div>`;
  el.innerHTML = section("Recommended", body, { sub: d.ai ? "Songs the AI thinks fit this playlist" : "Songs you have that go with these", extra: refresh });
  if (d.building) recsTimer = setTimeout(() => holder() && playlistRecs(id), d.ai ? 4000 : 1200);
}

async function catalogAlbumView(render, id) {
  const a = await api(`api/catalog/album/${id}`);
  const img = bigDeezer(a.cover);
  const meta = `<a href="#/catalog/artist/${a.artist_deezer_id}">${esc(a.artist)}</a> · ${[a.year, plural(a.items.length, "song"), totalTime(a.duration || 0)].filter(Boolean).join(" · ")}`;
  const owned = a.items.filter((t) => t.song_id).length;
  const actions = a.album_id
    ? `<a class="btn primary" href="#/album/${encodeURIComponent(a.album_id)}">${icon("library")}Open in your library</a>` +
      (owned < a.items.length ? restBtn(a.deezer_id, a.items.length - owned) : "")
    : (canGet() ? `<span data-list="${reg([a])}" data-i="0">${getBtn(a, "album").replace("get-btn", "get-btn big-get")}</span>` : "") +
      `<button class="btn" data-play-all>${icon("play")}${owned ? "Play" : "Play preview"}</button>`;
  const kind = a.type && a.type !== "album" ? a.type[0].toUpperCase() + a.type.slice(1) : "Album";
  const ok = render(hero({ img, kind, title: a.title, meta }) + `<div class="actions">${actions}</div>` +
    (owned && owned < a.items.length ? `<p class="muted">You have ${owned} of these songs.</p>` : "") +
    trackList(a.items, { cls: "no-cover" }) + (a.label ? `<p class="muted" style="margin-top:20px;font-size:12px">${esc(a.label)}</p>` : ""));
  if (ok) colourHero(img);
}

async function catalogArtistView(render, id) {
  const a = await api(`api/catalog/artist/${id}`);
  const albums = a.albums.filter((x) => x.type === "album"), singles = a.albums.filter((x) => x.type !== "album");
  const ok = render(hero({ img: a.picture, kind: "Artist", title: a.name, round: true,
    meta: a.fans ? `${a.fans.toLocaleString()} fans on Deezer` : "" }) +
    `<div class="actions"><button class="btn" data-play-all>${icon("play")}Play popular</button>${getAllBtn(id, a.name)}<span id="lib-link"></span></div>` +
    section("Popular", trackList(a.top, { limit: 5 })) +
    (albums.length ? section("Albums", grid(albums.map((x) => catalogAlbumCard(x, false)))) : "") +
    (singles.length ? section("Singles and EPs", row(singles.map((x) => catalogAlbumCard(x, false)))) : "") +
    (a.related.length ? section("Fans also like", row(a.related.map(catalogArtistCard))) : ""));
  if (!ok) return;
  colourHero(a.picture);
  const d = await sub("search3", { query: a.name, artistCount: 5, albumCount: 0, songCount: 0 }).catch(() => null);
  const mine = d && (d.searchResult3.artist || []).find((x) => norm(x.name) === norm(a.name));
  if (mine && $("#lib-link")) $("#lib-link").innerHTML = `<a class="btn" href="#/artist/${encodeURIComponent(mine.id)}">${icon("library")}In your library</a>`;
}

function jobRow(j) {
  const img = j.cover ? `<img src="${esc(j.cover)}" alt="">` : placeholder("download");
  let action = "";
  if (j.status === "done" && j.song_id) action = `<button class="btn" data-job-play="${esc(j.song_id)}">${icon("play")}Play</button>`;
  else if (j.status === "done" && j.album_id) action = `<a class="btn" href="#/album/${encodeURIComponent(j.album_id)}">Open</a>`;
  else if (j.status === "failed") action = `<button class="btn" data-job-retry="${esc(j.id)}">${icon("refresh")}Retry</button>`;
  const remove = ["done", "failed", "queued"].includes(j.status) ? `<button class="icon-btn small" data-job-remove="${esc(j.id)}" title="${j.status === "queued" ? "Cancel" : "Remove"}">${icon("x")}</button>` : "";
  const bar = ["downloading", "importing"].includes(j.status) ? `<div class="bar"><div style="width:${j.progress || 0}%"></div></div>` : "";
  return `<div class="job">${img}<div style="min-width:0"><div class="jt">${esc(j.title)} ${j.kind === "album" ? `<span class="tag">Album</span>` : ""}</div>
    <div class="js">${esc(j.artist)}${j.note ? ` · ${esc(j.note)}` : ""}</div><div class="js ${j.status}">${["done", "failed"].includes(j.status) ? "" : `<span class="spinner" style="width:11px;height:11px;vertical-align:-1px"></span> `}${esc(j.message)}</div>${bar}</div>
    <div style="display:flex;gap:6px;align-items:center">${action}${remove}</div></div>`;
}

function downloadsHtml() {
  const active = S.jobs.filter((j) => !["done", "failed"].includes(j.status));
  const finished = S.jobs.filter((j) => ["done", "failed"].includes(j.status));
  return `<h1>Downloads</h1>
    <p class="muted" style="margin-top:-8px">Songs and albums you get are downloaded from Soulseek into your library.</p>
    ${active.length ? section("In progress", active.map(jobRow).join("")) : ""}
    ${finished.length ? section("Finished", finished.map(jobRow).join(""), { extra: `<button class="link-btn" data-jobs-clear>Clear</button>` }) : ""}
    ${!S.jobs.length ? `<div class="empty">Nothing yet. Search for a song and press <b>Get</b>.</div>` : ""}`;
}

async function downloadsView(render) {
  if (!canGet()) return location.replace("#/");
  await fetchJobs();
  render(downloadsHtml());
}

/* ------------------------------------------------------------------ downloads */

let pollTimer, jobsSignature = "";
async function fetchJobs() {
  const before = new Map(S.jobs.map((j) => [j.id, j.status]));
  const { jobs } = await api("api/downloads");
  S.jobs = jobs;
  S.jobsByKey = new Map();
  for (const j of jobs) if (!S.jobsByKey.has(itemKey(j.kind, j))) S.jobsByKey.set(itemKey(j.kind, j), j);
  for (const j of jobs) {
    const was = before.get(j.id);
    if (!was || was === j.status) continue;
    if (j.status === "done") { markOwned(j); toast(`Added ${j.title} to your library`); }
    if (j.status === "failed") toast(`Couldn't get ${j.title}: ${j.message}`);
  }
  refreshGetButtons();
  renderPending();
  const active = jobs.filter((j) => !["done", "failed"].includes(j.status)).length;
  for (const b of [$("#dl-badge"), $("#dl-badge-m")]) {
    b.textContent = active;
    b.classList.toggle("hidden", !active);
  }
  const signature = JSON.stringify(jobs.map((j) => [j.id, j.status, j.progress, j.message]));
  const changed = signature !== jobsSignature;
  jobsSignature = signature;
  return { active, changed };
}

async function pollJobs() {
  clearTimeout(pollTimer);
  if (!canGet()) return;
  try {
    const { active, changed } = await fetchJobs();
    if (changed && location.hash === "#/downloads") {
      const scroll = $("#main").scrollTop;
      view.innerHTML = downloadsHtml();
      $("#main").scrollTop = scroll;
    }
    pollTimer = setTimeout(pollJobs, active || location.hash === "#/downloads" ? 2500 : 30000);
  } catch (err) {
    if (!(err instanceof SignIn)) pollTimer = setTimeout(pollJobs, 10000);
  }
}

function markOwned(job) {
  const k = itemKey(job.kind, job);
  for (const v of registry.values()) {
    for (const t of Array.isArray(v) ? v : [v]) {
      if (!t || typeof t !== "object" || !("title" in t)) continue;
      if (job.kind === "track" && itemKey("track", t) === k && job.song_id) Object.assign(t, { song_id: job.song_id, album_id: job.album_id || t.album_id });
      if (job.kind === "album" && itemKey("album", t) === k && job.album_id) t.album_id = job.album_id;
    }
  }
  for (const t of S.queue) {
    if (job.kind === "track" && itemKey("track", t) === k && job.song_id) t.song_id = job.song_id;
  }
}

function refreshGetButtons() {
  for (const b of $$("[data-get]")) {
    const j = S.jobsByKey.get(b.dataset.key);
    const cls = `get-btn ${getClass(j)}${b.classList.contains("big-get") ? " big-get" : ""}`;
    if (b.className !== cls) b.className = cls;
    const label = getLabel(j, b.dataset.get);
    if (b.innerHTML !== label) b.innerHTML = label;
  }
  for (const b of $$("[data-rec-add]")) {
    const j = recJob(b.dataset.key);
    if (!j) continue;
    const cls = `get-btn ${getClass(j)}`, label = getLabel(j, "track");
    if (b.className !== cls) b.className = cls;
    if (b.innerHTML !== label) b.innerHTML = label;
  }
  renderFullPlayerGet();
}

async function requestDownload(kind, item, source, extra = {}) {
  const body = kind === "album"
    ? { kind, title: item.title, artist: item.artist, deezer_id: item.deezer_id, cover: item.cover, ...extra }
    : { kind, title: item.title, artist: item.artist, album: item.album, duration: item.duration, deezer_id: item.deezer_id, cover: item.cover, ...extra };
  try {
    if (source) body.source = source;
    const job = await api("api/downloads", { json: body });
    S.jobs.unshift(job);
    S.jobsByKey.set(itemKey(kind, item), job);
    refreshGetButtons();
    toast(kind === "album" ? `Getting the album ${item.title}…` : `Getting ${item.title}…`);
    pollJobs();
  } catch (err) {
    if (!(err instanceof SignIn)) toast(err.message);
  }
}

/* ------------------------------------------------------------------ playlists & favourites */

async function loadPlaylists() {
  const d = await sub("getPlaylists");
  S.playlists = d.playlists.playlist || [];
  $("#sidebar-playlists").innerHTML = S.playlists.map((p) => `<a href="#/playlist/${encodeURIComponent(p.id)}">${esc(p.name)}</a>`).join("");
  return S.playlists;
}

async function loadStarred() {
  const d = await sub("getStarred2");
  S.starred = new Set(((d.starred2 || {}).song || []).map((s) => s.id));
}

async function toggleStar(id) {
  const on = !S.starred.has(id);
  on ? S.starred.add(id) : S.starred.delete(id);
  $$(`[data-star="${CSS.escape(id)}"]`).forEach((b) => b.classList.toggle("starred", on));
  updateStarButtons();
  try {
    await sub(on ? "star" : "unstar", { id }, true);
  } catch (err) {
    on ? S.starred.delete(id) : S.starred.add(id);
    $$(`[data-star="${CSS.escape(id)}"]`).forEach((b) => b.classList.toggle("starred", !on));
    updateStarButtons();
    if (!(err instanceof SignIn)) toast("Couldn't change favourite");
  }
}

let modalFrom = null, playerFrom = null; // where the focus was, to go back there
function modal(html) {
  if ($("#modal").classList.contains("hidden")) modalFrom = document.activeElement;
  $("#modal-card").innerHTML = html;
  $("#modal").classList.remove("hidden");
}
function closeModal() {
  if ($("#modal").classList.contains("hidden")) return;
  $("#modal").classList.add("hidden");
  modalFrom?.focus({ preventScroll: true });
}
$("#modal").onkeydown = (e) => { // also while typing in it
  if (e.key !== "Escape" || e.isComposing) return;
  e.preventDefault();
  closeModal();
};

function newPlaylistModal(songIds = []) {
  modal(`<h2>New playlist</h2><form id="np-form"><input name="name" placeholder="Playlist name" required autofocus>
    <div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Create</button></div></form>`);
  $("#np-form input").focus();
  $("#np-form").onsubmit = async (e) => {
    e.preventDefault();
    const name = e.target.name.value.trim();
    if (!name) return;
    try {
      const d = await sub("createPlaylist", { name, songId: songIds }, true);
      closeModal();
      await loadPlaylists();
      toast(songIds.length ? `Added to ${name}` : `Created ${name}`);
      if (!songIds.length && d.playlist) location.hash = `#/playlist/${encodeURIComponent(d.playlist.id)}`;
    } catch (err) {
      toast(err.message);
    }
  };
}

function addToPlaylistModal(songIds) {
  modal(`<h2>Add to playlist</h2><div class="modal-list">
    <button data-pl-new>${icon("plus")} New playlist</button>
    ${S.playlists.map((p) => `<button data-pl-add="${esc(p.id)}">${esc(p.name)}</button>`).join("")}
    </div><div class="row" style="margin-top:12px"><button class="btn" data-close>Cancel</button></div>`);
  $("#modal-card button").focus();
  $("#modal-card").onclick = async (e) => {
    const add = e.target.closest("[data-pl-add]");
    if (e.target.closest("[data-pl-new]")) return newPlaylistModal(songIds);
    if (!add) return;
    try {
      await sub("updatePlaylist", { playlistId: add.dataset.plAdd, songIdToAdd: songIds }, true);
      closeModal();
      loadPlaylists();
      toast(`Added to ${add.textContent}`);
    } catch (err) {
      toast(err.message);
    }
  };
}

/* ------------------------------------------------------------------ menus */

function openMenu(anchor, items) {
  const m = $("#menu");
  m.innerHTML = items.map((it) => (it === "-" ? "<hr>" : `<button data-mi="${items.indexOf(it)}">${esc(it.label)}</button>`)).join("");
  m.classList.remove("hidden");
  const r = anchor.getBoundingClientRect();
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = `${Math.max(8, Math.min(r.right - w, innerWidth - w - 8))}px`;
  m.style.top = `${r.bottom + h + 8 > innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4}px`;
  const byKey = anchor.matches(":focus-visible"); // opened with the keyboard
  m.onclick = (e) => {
    const b = e.target.closest("[data-mi]");
    if (!b) return;
    closeMenu();
    if (byKey) anchor.focus();
    items[Number(b.dataset.mi)].run();
  };
  m.onkeydown = null;
  if (byKey) {
    const all = $$("button", m);
    all[0].focus();
    m.onkeydown = (e) => {
      const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (step) all[(all.indexOf(document.activeElement) + step + all.length) % all.length].focus();
      else if (e.key === "Escape" || e.key === "Tab") { closeMenu(); anchor.focus(); }
      else return;
      e.preventDefault();
    };
  }
}
const closeMenu = () => $("#menu").classList.add("hidden");

async function playlistSongs(id) {
  return ((await sub("getPlaylist", { id })).playlist.entry || []).map(fromSong);
}

function playlistMenu(id, name) {
  const onPage = () => stillOn(`#/playlist/${encodeURIComponent(id)}`);
  return [
    { label: "Play", run: async () => playList(await playlistSongs(id)) },
    { label: "Shuffle", run: async () => playList(await playlistSongs(id), 0, { shuffle: true }) },
    { label: "Rename…", run: () => renamePlaylistModal(id, name) },
    "-",
    { label: "Delete playlist", run: async () => {
      try {
        await sub("deletePlaylist", { id }, true);
        toast(`Deleted ${name}`);
        await loadPlaylists();
        if (onPage()) location.hash = "#/library/playlists";
        else if (location.hash.startsWith("#/library")) route();
      } catch (err) {
        if (!(err instanceof SignIn)) toast(err.message);
      }
    } },
  ];
}

function renamePlaylistModal(id, name) {
  modal(`<h2>Rename playlist</h2><input id="pl-rename" class="input" value="${esc(name)}" autocomplete="off">
    <div class="row" style="margin-top:12px"><button class="btn" data-close>Cancel</button><button class="btn primary" id="pl-rename-save">Save</button></div>`);
  const input = $("#pl-rename");
  input.focus();
  input.select();
  const save = async () => {
    const next = input.value.trim();
    if (!next || next === name) return closeModal();
    try {
      await sub("updatePlaylist", { playlistId: id, name: next }, true);
      closeModal();
      toast(`Renamed to ${next}`);
      await loadPlaylists();
      if (stillOn(`#/playlist/${encodeURIComponent(id)}`) || location.hash.startsWith("#/library")) route();
    } catch (err) {
      if (!(err instanceof SignIn)) toast(err.message);
    }
  };
  $("#pl-rename-save").onclick = save;
  input.onkeydown = (e) => e.key === "Enter" && save();
}

document.addEventListener("dblclick", async (e) => {
  const link = e.target.closest(".sidebar-playlists a, a.card[href^='#/playlist/']");
  if (!link || e.target.closest("button")) return;
  e.preventDefault();
  getSelection()?.removeAllRanges();
  const id = decodeURIComponent(link.getAttribute("href").replace("#/playlist/", ""));
  try {
    playList(await playlistSongs(id), 0, { shuffle: true });
  } catch (err) {
    if (!(err instanceof SignIn)) toast(err.message);
  }
});

function moveMenuTo(e) {
  const m = $("#menu");
  m.style.left = `${Math.min(e.clientX, innerWidth - m.offsetWidth - 8)}px`;
  m.style.top = `${Math.min(e.clientY, innerHeight - m.offsetHeight - 8)}px`;
}

document.addEventListener("contextmenu", (e) => {
  const link = e.target.closest(".sidebar-playlists a, a.card[href^='#/playlist/']");
  const row = !link && e.target.closest(".track[data-list]");
  if (link) {
    e.preventDefault();
    const id = decodeURIComponent(link.getAttribute("href").replace("#/playlist/", ""));
    const p = S.playlists.find((x) => x.id === id);
    openMenu(link, playlistMenu(id, p ? p.name : link.textContent.trim()));
    moveMenuTo(e);
  } else if (row && registry.has(row.dataset.list)) {
    e.preventDefault();
    const t = registry.get(row.dataset.list)[Number(row.dataset.i)];
    if (!t) return;
    trackMenu(row, t, registry.get(`${row.dataset.list}:ctx`), Number(row.dataset.i));
    moveMenuTo(e);
  }
});

function trackMenu(anchor, t, ctx, index) {
  const items = [];
  if (playable(t)) {
    items.push({ label: "Play next", run: () => { addToQueue(t, true); toast("Playing next"); } });
    items.push({ label: "Add to queue", run: () => { addToQueue(t); toast("Added to queue"); } });
  }
  if (t.song_id) {
    items.push({ label: "Add to playlist…", run: () => addToPlaylistModal([t.song_id]) });
    items.push({ label: S.starred.has(t.song_id) ? "Remove from favourites" : "Add to favourites", run: () => toggleStar(t.song_id) });
  } else if (canGet()) {
    items.push({ label: "Get this song", run: () => requestDownload("track", t) });
    items.push({ label: "Get from YouTube", run: () => requestDownload("track", t, "youtube") });
  }
  if (ctx && ctx.playlist && t.song_id) {
    items.push({ label: "Remove from this playlist", run: async () => {
      await api(`api/playlists/${encodeURIComponent(ctx.playlist)}/remove`, { json: { index, song_id: t.song_id } });
      toast("Removed");
      loadPlaylists();
      route();
    } });
  }
  items.push("-");
  if (t.album_id) items.push({ label: "Go to album", run: () => (location.hash = `#/album/${encodeURIComponent(t.album_id)}`) });
  else if (t.album_deezer_id) items.push({ label: "Go to album", run: () => (location.hash = `#/catalog/album/${t.album_deezer_id}`) });
  if (t.artist_id) items.push({ label: "Go to artist", run: () => (location.hash = `#/artist/${encodeURIComponent(t.artist_id)}`) });
  else if (t.artist_deezer_id) items.push({ label: "Go to artist", run: () => (location.hash = `#/catalog/artist/${t.artist_deezer_id}`) });
  if (t.song_id && canAdd()) items.push("-", { label: "Delete from the server", run: () => removeMusic({ song_id: t.song_id }, t.title) });
  if (items[items.length - 1] === "-") items.pop();
  if (items[0] === "-") items.shift();
  if (!items.length) return;
  openMenu(anchor, items);
}

/* ------------------------------------------------------------------ playback */

const audio = $("#audio");
const current = () => S.queue[S.index];

function shuffleArray(a) {
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

let resumeAfterPreview = null;

function playPreview(t) {
  if (!resumeAfterPreview && S.queue.length && current()?.song_id) {
    resumeAfterPreview = { queue: S.queue, index: S.index, unshuffled: S.unshuffled, position: audio.currentTime || 0 };
  }
  S.queue = [{ ...t }];
  S.index = 0;
  S.unshuffled = null;
  load(true);
}

function endPreview() {
  const r = resumeAfterPreview;
  resumeAfterPreview = null;
  if (!r) return updatePlayButtons();
  Object.assign(S, { queue: r.queue, index: r.index, unshuffled: r.unshuffled });
  audio.addEventListener("loadedmetadata", () => { audio.currentTime = r.position; }, { once: true });
  load(true);
}

function playList(list, start = 0, { shuffle = false } = {}) {
  const items = list.filter((t) => t.song_id).map((t) => ({ ...t }));
  if (!items.length) {
    const preview = list.find(playable);
    return preview ? playPreview(preview) : toast(`None of these can be played${canGet() ? " yet. Use Get to download them" : ""}.`);
  }
  resumeAfterPreview = null;
  let idx = Math.max(0, items.findIndex((t) => sameTrack(t, list[start])));
  if (shuffle) S.shuffle = true;
  S.unshuffled = S.shuffle ? [...items] : null;
  if (S.shuffle) {
    const first = shuffle ? items[Math.floor(Math.random() * items.length)] : items[idx];
    const rest = shuffleArray(items.filter((t) => t !== first));
    items.splice(0, items.length, first, ...rest);
    idx = 0;
  }
  S.queue = items;
  S.index = idx;
  load(true);
  updateModeButtons();
}

function addToQueue(t, next = false) {
  if (!playable(t)) return;
  const copy = { ...t };
  if (resumeAfterPreview) {
    const r = resumeAfterPreview;
    r.queue.splice(next ? r.index + 1 : r.queue.length, 0, copy);
    if (r.unshuffled) r.unshuffled.push(copy);
    return saveQueue();
  }
  if (S.index < 0) {
    S.queue = [copy];
    S.index = 0;
    return load(true);
  }
  S.queue.splice(next ? S.index + 1 : S.queue.length, 0, copy);
  if (S.unshuffled) S.unshuffled.push(copy);
  saveQueue();
  renderQueue();
}

function load(autoplay) {
  const t = current();
  if (!t) return;
  audio.src = srcOf(t);
  S.scrobbled = { key: t.song_id || t.preview, now: false, done: false, started: Math.floor(Date.now() / 1000) };
  if (autoplay) audio.play().catch(() => {});
  updateNowPlaying();
  saveQueue();
}

function next(auto = false) {
  if (resumeAfterPreview || (auto && !current()?.song_id)) return endPreview();
  if (!S.queue.length) return;
  if (auto && S.repeat === "one") {
    audio.currentTime = 0;
    return audio.play();
  }
  if (S.index + 1 < S.queue.length) S.index++;
  else if (S.repeat === "all") S.index = 0;
  else if (auto) return updatePlayButtons();
  else return;
  load(true);
}

function prev() {
  if (audio.currentTime > 3 || S.index === 0) {
    audio.currentTime = 0;
    return;
  }
  S.index--;
  load(true);
}

function togglePlay() {
  if (!current()) return;
  audio.paused ? audio.play().catch(() => {}) : audio.pause();
}

function toggleShuffle() {
  S.shuffle = !S.shuffle;
  const cur = current();
  if (S.shuffle) {
    S.unshuffled = [...S.queue];
    const rest = shuffleArray(S.queue.filter((t, i) => i !== S.index));
    S.queue = cur ? [cur, ...rest] : rest;
    S.index = cur ? 0 : -1;
  } else if (S.unshuffled) {
    S.queue = S.unshuffled;
    S.index = Math.max(0, S.queue.indexOf(cur));
    S.unshuffled = null;
  }
  updateModeButtons();
  renderQueue();
  saveQueue();
}

function cycleRepeat() {
  S.repeat = { off: "all", all: "one", one: "off" }[S.repeat];
  updateModeButtons();
  saveQueue();
}

function updateModeButtons() {
  for (const id of ["#shuffle", "#fp-shuffle"]) $(id).classList.toggle("on", S.shuffle);
  for (const id of ["#repeat", "#fp-repeat"]) {
    $(id).classList.toggle("on", S.repeat !== "off");
    $(id).title = `${{ off: "Repeat", all: "Repeat all", one: "Repeat one" }[S.repeat]} (R)`;
    $(id).style.position = "relative";
    $(id).dataset.one = S.repeat === "one" ? "1" : "";
    $(id).innerHTML = icon("repeat") + (S.repeat === "one" ? `<span style="position:absolute;font-size:9px;font-weight:800;top:6px;right:6px">1</span>` : "");
  }
}

function updatePlayButtons() {
  const name = audio.paused ? "play" : "pause";
  for (const id of ["#play", "#fp-play"]) $(id).innerHTML = icon(name);
  if ("mediaSession" in navigator) navigator.mediaSession.playbackState = audio.paused ? "paused" : "playing";
}

function updateStarButtons() {
  const t = current();
  for (const id of ["#np-star", "#fp-star"]) {
    const b = $(id);
    b.classList.toggle("hidden", !t || !t.song_id);
    b.classList.toggle("starred", !!(t && S.starred.has(t.song_id)));
  }
}

async function updateNowPlaying() {
  const t = current();
  $("#player").classList.toggle("hidden", !t);
  if (!t) return;
  const cover = t.cover || "";
  $("#np-cover").src = cover;
  $("#fp-cover").src = t.cover ? (t.song_id ? t.cover.replace(/size=\d+/, "size=800") : bigDeezer(t.cover)) : "";
  const previewTag = t.song_id ? "" : `<span class="tag preview-tag">Preview</span> `;
  $("#np-title").innerHTML = previewTag + esc(t.title);
  $("#np-artist").innerHTML = artistLink(t);
  $("#fp-title").innerHTML = previewTag + esc(t.title);
  $("#fp-artist").innerHTML = artistLink(t);
  document.title = `${t.title} · ${t.artist}`;
  updateStarButtons();
  updatePlayButtons();
  renderFullPlayerGet();
  $$(".track").forEach((el) => {
    const list = registry.get(el.dataset.list);
    el.classList.toggle("playing", !!list && sameTrack(list[Number(el.dataset.i)], t));
  });
  renderQueue();
  if (!$("#fullplayer").classList.contains("hidden") && fpTab === "lyrics") loadLyrics();
  if ("mediaSession" in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: t.title, artist: t.artist, album: t.album || "",
      artwork: cover ? [{ src: new URL(t.song_id ? cover.replace(/size=\d+/, "size=512") : bigDeezer(cover), location.href).href, sizes: "512x512" }] : [],
    });
  }
  const col = await tint(cover);
  if (current() === t) {
    for (const el of [$("#fullplayer"), $("#player")]) el.style.setProperty("--hero", col || "#2a2a36");
    if (!col) $("#player").style.removeProperty("--hero");
  }
}

function renderFullPlayerGet() {
  const t = current();
  const box = $("#fp-get");
  if (!box) return;
  box.innerHTML = t && !t.song_id ? `<span data-list="${reg([t])}" data-i="0">${getBtn(t)}</span>` : "";
}

function setRange(el, frac) {
  el.value = Math.round(frac * 1000);
  el.style.setProperty("--p", `${frac * 100}%`);
}

let seeking = false;
function updateProgress() {
  const d = audio.duration || current()?.duration || 0, c = audio.currentTime || 0;
  const frac = d ? Math.min(1, c / d) : 0;
  if (!seeking) {
    setRange($("#seek"), frac);
    setRange($("#fp-seek"), frac);
  }
  $("#mini-bar").style.width = `${frac * 100}%`;
  $("#t-cur").textContent = $("#fp-cur").textContent = fmt(c);
  $("#t-dur").textContent = $("#fp-dur").textContent = fmt(d);
  maybeScrobble(c, d);
  highlightLyric(c);
}

function maybeScrobble(c, d) {
  const t = current(), s = S.scrobbled;
  if (!t || !t.song_id || !s || s.key !== t.song_id) return;
  if (!s.now && c > 1) {
    s.now = true;
    api("api/scrobble", { json: { id: t.song_id, submission: false, started: s.started } }).catch(() => {});
  }
  if (!s.done && d > 30 && c >= Math.min(d / 2, 240)) {
    s.done = true;
    api("api/scrobble", { json: { id: t.song_id, submission: true, started: s.started } }).catch(() => {});
  }
}

function saveQueue() {
  try {
    const r = resumeAfterPreview;
    localStorage.setItem(KEY + "player", JSON.stringify({
      queue: (r ? r.queue : S.queue).slice(0, 300), index: r ? r.index : S.index, shuffle: S.shuffle, repeat: S.repeat,
      position: r ? r.position : audio.currentTime || 0,
    }));
  } catch { /* storage full */ }
}

function restoreQueue() {
  try {
    const p = JSON.parse(localStorage.getItem(KEY + "player") || "null");
    if (!p || !p.queue || !p.queue.length) return;
    Object.assign(S, { queue: p.queue, index: Math.min(p.index, p.queue.length - 1), shuffle: !!p.shuffle, repeat: p.repeat || "off" });
    load(false);
    if (p.position) audio.addEventListener("loadedmetadata", () => { audio.currentTime = p.position; }, { once: true });
    updateModeButtons();
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ queue & lyrics */

let fpTab = "art";
function openFullPlayer(tab = "art") {
  if (!current()) return;
  if (!playerOpen()) {
    playerFrom = document.activeElement;
    $("#fullplayer").classList.remove("hidden");
    $("#fullplayer").focus();
    $("#shell").inert = true; // so Tab stays out of the page behind it
  }
  setFpTab(tab);
}

const playerOpen = () => !$("#fullplayer").classList.contains("hidden");
function closeFullPlayer() {
  if (!playerOpen()) return;
  $("#shell").inert = false;
  $("#fullplayer").classList.add("hidden");
  playerFrom?.focus({ preventScroll: true });
}

function setFpTab(tab) {
  fpTab = tab;
  $$(".fp-tabs button").forEach((b) => b.classList.toggle("active", b.dataset.fp === tab));
  $$(".fp-pane").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== tab));
  if (tab === "queue") renderQueue();
  if (tab === "lyrics") loadLyrics();
}

function renderQueue() {
  const box = $("#queue-list");
  if (!box || $("#fullplayer").classList.contains("hidden") || fpTab !== "queue") return;
  const t = current();
  const upNext = S.queue.slice(S.index + 1);
  const qid = reg(S.queue);
  const rowFor = (x, i) => trackRow(x, i, qid).replace('class="track', 'data-q="1" class="track');
  box.innerHTML = (t ? `<div class="queue-h">Now playing</div><div class="tracks no-num">${rowFor(t, S.index)}</div>` : "") +
    `<div class="queue-h">Next up</div>` +
    (upNext.length ? `<div class="tracks no-num">${upNext.map((x, i) => rowFor(x, S.index + 1 + i)).join("")}</div>` : `<div class="empty">Nothing queued.</div>`);
}

let lyricsFor = null, syncedLines = null;

function showLyrics(box, lines, synced) {
  if (synced) {
    syncedLines = lines.map((l) => ({ start: (l.start || 0) / 1000 }));
    box.innerHTML = lines.map((l, i) => `<div class="line" data-line="${i}" data-start="${(l.start || 0) / 1000}">${esc(l.value) || "♪"}</div>`).join("");
  } else {
    box.textContent = lines.map((l) => l.value).join("\n");
  }
}

async function loadLyrics() {
  const t = current();
  const box = $("#lyrics");
  if (!t) return;
  const k = t.song_id || t.preview;
  if (lyricsFor === k) return;
  lyricsFor = k;
  syncedLines = null;
  box.innerHTML = spinner();
  if (t.song_id) {
    try {
      const d = await sub("getLyricsBySongId", { id: t.song_id });
      const list = (d.lyricsList && d.lyricsList.structuredLyrics) || [];
      const lyr = list.find((l) => l.synced) || list[0];
      if (lyricsFor !== k) return;
      if (lyr && lyr.line && lyr.line.length) return showLyrics(box, lyr.line, lyr.synced);
    } catch { /* fall through */ }
  }
  try {
    const q = new URLSearchParams({ artist: t.artist || "", title: t.title || "", album: t.album || "", duration: t.duration || 0 });
    const d = await api(`api/lyrics?${q}`);
    if (lyricsFor !== k) return;
    if (d.synced.length) return showLyrics(box, d.synced, true);
    if (d.plain) return showLyrics(box, d.plain.split("\n").map((value) => ({ value })), false);
  } catch { /* none */ }
  if (lyricsFor === k) box.innerHTML = `<div class="empty">No lyrics for this song.</div>`;
}

let lastLine = -1;
function highlightLyric(c) {
  if (!syncedLines || fpTab !== "lyrics" || $("#fullplayer").classList.contains("hidden")) return;
  let i = -1;
  while (i + 1 < syncedLines.length && syncedLines[i + 1].start <= c + 0.3) i++;
  if (i === lastLine) return;
  lastLine = i;
  $$("#lyrics .line").forEach((el, n) => el.classList.toggle("now", n === i));
  const el = $(`#lyrics [data-line="${i}"]`);
  if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
}

/* ------------------------------------------------------------------ events */

async function playCard(kind, id) {
  if (kind === "album") return playList(((await sub("getAlbum", { id })).album.song || []).map(fromSong));
  if (kind === "playlist") return playList(((await sub("getPlaylist", { id })).playlist.entry || []).map(fromSong));
  if (kind === "calbum") return playList((await api(`api/catalog/album/${id}`)).items);
}

async function playArtist(id, shuffle) {
  const a = (await sub("getArtist", { id })).artist;
  const albums = await Promise.all((a.album || []).slice(0, 20).map((al) => sub("getAlbum", { id: al.id })));
  playList(albums.flatMap((d) => (d.album.song || []).map(fromSong)), 0, { shuffle });
}

function pageTracks() {
  const first = $("#view .tracks:not(.recs) [data-list]");
  return first ? registry.get(first.dataset.list) : [];
}

document.addEventListener("click", async (e) => {
  const el = e.target;
  if (!el.closest("#menu") && !el.closest("[data-more]") && !el.closest("[data-playlist-menu], [data-add-music]")) closeMenu();
  if (el.closest("[data-close]") || el === $("#modal")) return closeModal();

  const getB = el.closest("[data-get]");
  if (getB) {
    e.preventDefault();
    e.stopPropagation();
    if (getB.classList.contains("busy") || getB.classList.contains("done")) return;
    const holder = getB.closest("[data-list]");
    const item = registry.get(holder.dataset.list)[Number(holder.dataset.i)];
    return requestDownload(getB.dataset.get, item);
  }
  const recAdd = el.closest("[data-rec-add]");
  if (recAdd) {
    e.stopPropagation();
    if (recAdd.classList.contains("busy") || recAdd.classList.contains("done")) return;
    const holder = recAdd.closest("[data-list]");
    const t = registry.get(holder.dataset.list)[Number(holder.dataset.i)];
    const pid = $("#pl-recs").dataset.pid;
    recAdd.className = "get-btn busy";
    recAdd.innerHTML = `<span class="spinner"></span>Adding`;
    try {
      const r = await api(`api/playlist-suggestions/${encodeURIComponent(pid)}/add`, { json: t });
      if (r.added) {
        recAdd.className = "get-btn done";
        recAdd.innerHTML = `${icon("check")}Added`;
        toast(`Added ${t.title} to the playlist`);
        return setTimeout(() => stillOn(`#/playlist/${encodeURIComponent(pid)}`) && route(), 800);
      }
      S.jobs = [r.job, ...S.jobs.filter((j) => j.id !== r.job.id)];
      S.jobsByKey.set(itemKey("track", t), r.job);
      recAdded.add(itemKey("track", t));
      holder.remove();
      renderPending();
      toast(`Getting ${t.title}, it'll be added to the playlist when it's ready`);
      pollJobs();
    } catch (err) {
      recAdd.className = "get-btn";
      recAdd.innerHTML = `${icon("plus")}Add`;
      if (!(err instanceof SignIn)) toast(err.message);
    }
    return;
  }
  const fyAdd = el.closest("[data-fy-add]");
  if (fyAdd) {
    e.stopPropagation();
    if (fyAdd.disabled) return;
    const holder = fyAdd.closest("[data-list]");
    const t = registry.get(holder.dataset.list)[Number(holder.dataset.i)];
    fyAdd.disabled = true;
    fyAdd.className = "get-btn busy";
    fyAdd.innerHTML = `<span class="spinner"></span>Adding`;
    try {
      const r = await api("api/for-you/add", { json: t });
      toast(r.status === "downloading" ? `Getting ${t.title}…` : `${t.title} is in your library`);
      pollJobs();
      await loadRecommended();
    } catch (err) {
      fyAdd.disabled = false;
      fyAdd.className = "get-btn";
      fyAdd.innerHTML = `${icon("plus")}Add`;
      if (!(err instanceof SignIn)) toast(err.message);
    }
    return;
  }
  const dismiss = el.closest("[data-fy-dismiss], [data-rec-dismiss]");
  if (dismiss) {
    e.stopPropagation();
    const holder = dismiss.closest("[data-list]");
    const t = registry.get(holder.dataset.list)[Number(holder.dataset.i)];
    const url = dismiss.hasAttribute("data-fy-dismiss") ? "api/for-you/dismiss"
      : `api/playlist-suggestions/${encodeURIComponent($("#pl-recs").dataset.pid)}/dismiss`;
    holder.remove();
    try {
      await api(url, { json: { title: t.title, artist: t.artist } });
      toast(`You won't see ${t.title} again`);
    } catch (err) {
      if (!(err instanceof SignIn)) toast(err.message);
    }
    return;
  }
  if (el.closest("[data-logout]")) return signOut();
  if (el.closest("[data-add-music], [data-add-cancel], [data-add-again], [data-add-anyway], [data-add-close]")) return addMusicClick(el, e);
  if (el.closest("[data-find-doubles]")) return findDoubles(el.closest("[data-find-doubles]"));
  const del = el.closest("[data-delete-song], [data-delete-album]");
  if (del) {
    const { deleteSong: song_id, deleteAlbum: album_id, name } = del.dataset;
    del.disabled = true;
    return removeMusic(album_id ? { album_id } : { song_id }, name).finally(() => { del.disabled = false; });
  }
  const forever = el.closest("[data-delete-now]");
  if (forever) return deleteNow(forever);
  const back = el.closest("[data-put-back]");
  if (back) {
    back.disabled = true;
    return putBack(back.dataset.putBack);
  }
  const stRefresh = el.closest("[data-storage-refresh]");
  if (stRefresh) {
    stRefresh.disabled = true;
    stRefresh.textContent = "Checking…";
    return loadStorage(true);
  }
  const dupesRm = el.closest("[data-dupes-remove]");
  if (dupesRm) {
    if (dupesRm.disabled) return;
    dupesRm.disabled = true;
    dupesRm.innerHTML = `<span class="spinner"></span>Removing…`;
    try {
      const r = await api("api/duplicates/remove", { method: "POST" });
      toast(`Removed ${plural(r.removed, "duplicate")}`);
      await loadStorage(true);
    } catch (err) {
      dupesRm.disabled = false;
      dupesRm.textContent = "Remove them now";
      if (!(err instanceof SignIn)) toast(err.message);
    }
    return;
  }
  const getRest = el.closest("[data-get-rest]");
  if (getRest) {
    if (!getRest.disabled) getRestOfAlbum(getRest);
    return;
  }
  const getAll = el.closest("[data-get-all]");
  if (getAll) {
    if (!getAll.disabled) getWholeArtist(getAll);
    return;
  }
  const addAll = el.closest("[data-fy-add-all]");
  if (addAll) {
    const n = $$("#fy-body .tracks:not(.fy-added) .track").length;
    if (!confirm(`Add all ${n} songs? They'll be downloaded and sorted into playlists.`)) return;
    addAll.disabled = true;
    try {
      const r = await api("api/for-you/add-all", { method: "POST" });
      toast(`Getting ${plural(r.added, "song")}, they'll be sorted into playlists as they arrive`);
      pollJobs();
      await loadRecommended();
    } catch (err) {
      addAll.disabled = false;
      if (!(err instanceof SignIn)) toast(err.message);
    }
    return;
  }
  const fyRefresh = el.closest("[data-fy-refresh]");
  if (fyRefresh) {
    if (fyRefresh.disabled) return;
    fyRefresh.disabled = true;
    fyRefresh.textContent = "Finding songs…";
    await api("api/recommendations/refresh", { method: "POST" });
    setTimeout(() => stillOn("#/recommended") && loadRecommended(), 1500);
    return;
  }
  const pendingRm = el.closest("[data-pending-remove]");
  if (pendingRm) {
    e.stopPropagation();
    if (!pendingRm.disabled) removePending(pendingRm);
    return;
  }
  const plRemove = el.closest("[data-pl-remove]");
  if (plRemove) {
    e.stopPropagation();
    if (!plRemove.disabled) removeFromPlaylist(plRemove);
    return;
  }
  const recsRefresh = el.closest("[data-recs-refresh]");
  if (recsRefresh) {
    if (recsRefresh.disabled) return;
    await api(`api/playlist-suggestions/${encodeURIComponent(recsRefresh.dataset.recsRefresh)}/refresh`, { method: "POST" });
    return playlistRecs(recsRefresh.dataset.recsRefresh);
  }
  const star = el.closest("[data-star]");
  if (star) return toggleStar(star.dataset.star);
  const more = el.closest("[data-more]");
  if (more) {
    const rowEl = more.closest("[data-list]");
    const t = registry.get(rowEl.dataset.list)[Number(rowEl.dataset.i)];
    return trackMenu(more, t, registry.get(`${rowEl.dataset.list}:ctx`), Number(rowEl.dataset.i));
  }
  const cardPlay = el.closest("[data-card-play]");
  if (cardPlay) {
    e.preventDefault();
    const it = registry.get(cardPlay.dataset.cardPlay);
    return playCard(it.kind, it.id).catch((err) => toast(err.message));
  }
  if (el.closest("[data-show-more]")) {
    const btn = el.closest("[data-show-more]");
    btn.previousElementSibling.classList.remove("hidden");
    return btn.remove();
  }
  const trackEl = el.closest(".track:not(.pending)");
  if (trackEl && !el.closest("a, button")) {
    const list = registry.get(trackEl.dataset.list), i = Number(trackEl.dataset.i);
    if (trackEl.dataset.q) {
      if (resumeAfterPreview) return;
      S.index = i;
      return load(true);
    }
    if (!playable(list[i])) return toast(`No preview for this one.${canGet() ? " Press Get to download it." : ""}`);
    return list[i].song_id ? playList(list, i) : playPreview(list[i]);
  }
  if (el.closest("[data-play-all]")) return playList(pageTracks());
  if (el.closest("[data-shuffle-all]")) return playList(pageTracks(), 0, { shuffle: true });
  const pa = el.closest("[data-play-artist]");
  if (pa) return playArtist(pa.dataset.playArtist, !!pa.dataset.shuffle).catch((err) => toast(err.message));
  if (el.closest("[data-refresh-recs]")) {
    await api("api/recommendations/refresh", { method: "POST" });
    toast("Finding new recommendations…");
    return setTimeout(() => stillOn("#/") && route(), 1000);
  }
  if (el.closest("[data-new-playlist]") || el.closest("#new-playlist")) return newPlaylistModal();
  const plm = el.closest("[data-playlist-menu]");
  if (plm) return openMenu(plm, playlistMenu(plm.dataset.playlistMenu, plm.dataset.name));
  const sortB = el.closest("[data-album-sort]");
  if (sortB) {
    sessionStorage.setItem(KEY + "albumSort", sortB.dataset.albumSort);
    return route();
  }
  const moreAlbums = el.closest("[data-more-albums]");
  if (moreAlbums) {
    const offset = Number(moreAlbums.dataset.moreAlbums);
    const d = await sub("getAlbumList2", { type: sessionStorage.getItem(KEY + "albumSort") || "newest", size: 120, offset });
    const albums = d.albumList2.album || [];
    $("#album-grid .grid").insertAdjacentHTML("beforeend", albums.map(albumCard).join(""));
    if (albums.length < 120) moreAlbums.remove();
    else moreAlbums.dataset.moreAlbums = offset + 120;
    return;
  }
  const jp = el.closest("[data-job-play]");
  if (jp) {
    const s = (await sub("getSong", { id: jp.dataset.jobPlay })).song;
    return playList([fromSong(s)]);
  }
  const jr = el.closest("[data-job-retry]");
  if (jr) {
    const j = S.jobs.find((x) => x.id === jr.dataset.jobRetry);
    await api(`api/downloads/${j.id}`, { method: "DELETE" });
    return requestDownload(j.kind, j, undefined, { playlists: j.playlists || [], note: j.note || "", auto: !!j.auto });
  }
  const jx = el.closest("[data-job-remove]");
  if (jx) {
    await api(`api/downloads/${jx.dataset.jobRemove}`, { method: "DELETE" });
    S.jobs = S.jobs.filter((j) => j.id !== jx.dataset.jobRemove);
    return route();
  }
  if (el.closest("[data-jobs-clear]")) {
    await api("api/downloads/clear", { method: "POST" });
    return route();
  }
  if (el.closest(".fullplayer a")) closeFullPlayer();
});

$("#play").onclick = $("#fp-play").onclick = togglePlay;
document.addEventListener("click", (e) => { // a mouse click doesn't leave the focus on these, so Space still pauses
  if (e.detail) e.target.closest("#player button, #fullplayer button, #adding button")?.blur();
}, true);
$("#next").onclick = $("#fp-next").onclick = () => next();
$("#prev").onclick = $("#fp-prev").onclick = prev;
$("#shuffle").onclick = $("#fp-shuffle").onclick = toggleShuffle;
$("#repeat").onclick = $("#fp-repeat").onclick = cycleRepeat;
$("#np-star").onclick = $("#fp-star").onclick = (e) => {
  e.stopPropagation();
  if (current() && current().song_id) toggleStar(current().song_id);
};
$("#np-open").onclick = (e) => { if (!e.target.closest("a, button")) openFullPlayer(); };
$("#queue-btn").onclick = () => openFullPlayer("queue");
$("#lyrics-btn").onclick = () => openFullPlayer("lyrics");
$("#fp-close").onclick = closeFullPlayer;
$$(".fp-tabs button").forEach((b) => (b.onclick = () => setFpTab(b.dataset.fp)));
$("#lyrics").onclick = (e) => {
  const line = e.target.closest("[data-start]");
  if (line) audio.currentTime = Number(line.dataset.start);
};

for (const id of ["#seek", "#fp-seek"]) {
  const el = $(id);
  el.addEventListener("input", () => {
    seeking = true;
    el.style.setProperty("--p", `${el.value / 10}%`);
  });
  el.addEventListener("change", () => {
    const d = audio.duration || 0;
    if (d) audio.currentTime = (el.value / 1000) * d;
    seeking = false;
  });
}

const vol = $("#volume");
vol.value = Number(localStorage.getItem(KEY + "volume") ?? 100);
audio.volume = vol.value / 100;
vol.style.setProperty("--p", `${vol.value}%`);
function setVolume(v) {
  vol.value = v;
  audio.muted = false;
  audio.volume = vol.value / 100;
  vol.style.setProperty("--p", `${vol.value}%`);
  localStorage.setItem(KEY + "volume", vol.value);
}
vol.addEventListener("input", () => setVolume(vol.value));

audio.addEventListener("timeupdate", updateProgress);
audio.addEventListener("loadedmetadata", updateProgress);
audio.addEventListener("play", updatePlayButtons);
audio.addEventListener("pause", () => { updatePlayButtons(); saveQueue(); });
audio.addEventListener("ended", () => next(true));
audio.addEventListener("error", () => {
  if (!current()) return;
  if (!$("#toast:not(.hidden) button")) toast(`Couldn't play ${current().title}, skipping`); // not over an Undo
  setTimeout(() => next(true), 800);
});
setInterval(() => { if (!audio.paused) saveQueue(); }, 10000);

if ("mediaSession" in navigator) {
  const ms = navigator.mediaSession;
  ms.setActionHandler("play", () => audio.play());
  ms.setActionHandler("pause", () => audio.pause());
  ms.setActionHandler("previoustrack", prev);
  ms.setActionHandler("nexttrack", () => next());
  try {
    ms.setActionHandler("seekto", (d) => { audio.currentTime = d.seekTime; });
  } catch { /* unsupported */ }
}

/* ------------------------------------------------------------------ drag and drop */

let dragged = null;

function dropSpot(row, e) {
  const r = row.getBoundingClientRect();
  return e.clientY < r.top + r.height / 2 ? "before" : "after";
}

function clearDropMarks() {
  $$(".drop-before, .drop-after, .drop-target").forEach((el) => el.classList.remove("drop-before", "drop-after", "drop-target"));
}

document.addEventListener("dragstart", (e) => {
  const row = e.target.closest?.(".track[draggable='true']");
  if (!row) return;
  const t = registry.get(row.dataset.list)[Number(row.dataset.i)];
  const ctx = registry.get(`${row.dataset.list}:ctx`);
  dragged = { row, song: t, playlist: ctx?.playlist, index: Number(row.dataset.i) };
  e.dataTransfer.effectAllowed = "copyMove";
  e.dataTransfer.setData("text/plain", `${t.artist} – ${t.title}`);
  row.classList.add("dragging");
});

document.addEventListener("dragend", () => {
  dragged?.row.classList.remove("dragging");
  dragged = null;
  clearDropMarks();
});

document.addEventListener("dragover", (e) => {
  if (!dragged) return;
  const link = e.target.closest(".sidebar-playlists a");
  const row = e.target.closest(".track");
  const sameList = row && dragged.playlist && row.dataset.list === dragged.row.dataset.list;
  if (!link && !sameList) return;
  e.preventDefault();
  clearDropMarks();
  if (link) {
    e.dataTransfer.dropEffect = "copy";
    link.classList.add("drop-target");
  } else if (row !== dragged.row) {
    e.dataTransfer.dropEffect = "move";
    row.classList.add(`drop-${dropSpot(row, e)}`);
  }
});

document.addEventListener("drop", async (e) => {
  if (!dragged) return;
  const { song, playlist, index, row: from } = dragged;
  const link = e.target.closest(".sidebar-playlists a");
  const row = e.target.closest(".track");
  clearDropMarks();
  e.preventDefault();
  try {
    if (link) {
      const pid = decodeURIComponent(link.getAttribute("href").replace("#/playlist/", ""));
      if (song.song_id) {
        await sub("updatePlaylist", { playlistId: pid, songIdToAdd: [song.song_id] }, true);
        toast(`Added ${song.title} to ${link.textContent}`);
        loadPlaylists();
        if (playlist === pid) refreshPlaylistPage(pid);
      } else {
        const r = await api(`api/playlist-suggestions/${encodeURIComponent(pid)}/add`, {
          json: { title: song.title, artist: song.artist, album: song.album, duration: song.duration, deezer_id: song.deezer_id, cover: song.cover } });
        toast(r.added ? `Added ${song.title} to ${link.textContent}` : `Getting ${song.title} for ${link.textContent}…`);
        if (r.job) {
          S.jobs.unshift(r.job);
          S.jobsByKey.set(itemKey("track", song), r.job);
          refreshGetButtons();
          renderPending();
          pollJobs();
        }
        loadPlaylists();
      }
    } else if (row && row !== from && playlist && song.song_id && row.dataset.list === from.dataset.list) {
      const ids = registry.get(from.dataset.list).map((t) => t.song_id);
      const spot = dropSpot(row, e);
      const [moved] = ids.splice(index, 1);
      let to = Number(row.dataset.i) + (spot === "after" ? 1 : 0);
      if (to > index) to--;
      ids.splice(to, 0, moved);
      row.insertAdjacentElement(spot === "after" ? "afterend" : "beforebegin", from);
      await sub("createPlaylist", { playlistId: playlist, songId: ids }, true);
      refreshPlaylistPage(playlist);
    }
  } catch (err) {
    if (!(err instanceof SignIn)) toast(err.message);
    if (playlist) refreshPlaylistPage(playlist);
  }
});

/* ------------------------------------------------------------------ shortcuts */

const say = (text) => $("#toast:not(.hidden) button") || toast(text, null, 1500); // not over an Undo
const isHidden = (sel) => $(sel).classList.contains("hidden");
const nothingOver = () => isHidden("#menu") && isHidden("#modal") && !isHidden("#shell");
const hasSong = () => !!current() && !isHidden("#shell"); // not while signing in
const inPlayer = (...tabs) => playerOpen() && nothingOver() && tabs.includes(fpTab);
const showIn = (tab) => (playerOpen() && fpTab === tab ? closeFullPlayer() : openFullPlayer(tab));

function seekBy(sec) { // not past the end, so holding the key doesn't run on into the next songs
  const t = audio.currentTime, d = audio.duration;
  if (d) audio.currentTime = Math.max(0, Math.min(t + sec, Math.max(t, d - 1)));
}

function toggleMute() {
  audio.muted = !audio.muted;
  vol.value = audio.muted ? 0 : audio.volume * 100;
  vol.style.setProperty("--p", `${vol.value}%`);
  say(audio.muted ? "Sound off" : "Sound on");
}

function goSearch() {
  closeFullPlayer();
  const focus = () => { $("#q")?.focus(); $("#q")?.select(); };
  if ($("#q")) return focus();
  window.addEventListener("hashchange", focus, { once: true });
  location.hash = "#/search";
}

const SHORTCUTS = [
  { key: [" ", "k"], does: "Play or pause", run: togglePlay, when: hasSong },
  { key: ["j", "l"], does: "Back or forward 10 seconds", run: (e) => seekBy(e.key.toLowerCase() === "j" ? -10 : 10), when: hasSong },
  { key: ["ArrowLeft", "ArrowRight"], does: "Back or forward 5 seconds", run: (e) => seekBy(e.key === "ArrowLeft" ? -5 : 5), when: () => inPlayer("art", "lyrics") },
  { key: ["ArrowUp", "ArrowDown"], does: "Volume", when: () => inPlayer("art"), run: (e) => {
    setVolume(Math.round(audio.volume * 100) + (e.key === "ArrowUp" ? 5 : -5));
    say(`Volume ${vol.value}%`);
  } },
  { key: ["ArrowUp", "ArrowDown"], does: "Scroll the lyrics", run: (e) => $("[data-pane=lyrics]").scrollBy({ top: e.key === "ArrowUp" ? -120 : 120 }), when: () => inPlayer("lyrics") },
  { key: ["n", "p"], does: "Next or previous song", run: (e) => (e.key.toLowerCase() === "n" ? next() : prev()), when: hasSong },
  { key: "m", does: "Sound off or on", run: toggleMute, when: hasSong },
  { key: "s", does: "Shuffle", run: () => { toggleShuffle(); say(`Shuffle ${S.shuffle ? "on" : "off"}`); }, when: hasSong },
  { key: "r", does: "Repeat all, one or off", run: () => { cycleRepeat(); say({ off: "Repeat off", all: "Repeat all", one: "Repeat one" }[S.repeat]); }, when: hasSong },
  { key: "h", does: "Favourite this song", when: () => !!current()?.song_id, run: () => {
    say(S.starred.has(current().song_id) ? "Removed from favourites" : "Added to favourites");
    toggleStar(current().song_id);
  } },
  { key: "f", does: "Big player", run: () => showIn("art"), when: () => hasSong() && nothingOver() },
  { key: "q", does: "Queue", run: () => showIn("queue"), when: () => hasSong() && nothingOver() },
  { key: "y", does: "Lyrics", run: () => showIn("lyrics"), when: () => hasSong() && nothingOver() },
  { key: "Enter", does: "Play the song", run: () => document.activeElement.click(), when: () => document.activeElement.matches(".track[data-list]") },
  { key: "/", does: "Search", run: goSearch, when: nothingOver },
  { key: "Escape", does: "Close what is open", when: () => playerOpen() || !isHidden("#menu") || !isHidden("#modal"),
    run: () => (!isHidden("#menu") ? closeMenu() : !isHidden("#modal") ? closeModal() : closeFullPlayer()) },
];

/* On a shared site its bar listens, and adds the arrows and the list under "?". Alone, this does. */
if (window.keys) window.keys(SHORTCUTS);
else document.addEventListener("keydown", (e) => {
  if (!e.key || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key, arrow = key.startsWith("Arrow");
  if (e.target.closest(arrow ? "input" : "input:not([type=range])")) return;
  if (e.shiftKey && (arrow || key === " " || key === "Enter")) return;
  if ((key === " " || key === "Enter") && e.target.closest("a, button, input:not([type=range])")) return;
  const k = SHORTCUTS.find((x) => [x.key].flat().includes(key) && (!x.when || x.when()));
  if (!k) return;
  e.preventDefault();
  if (!e.repeat || arrow || key === "j" || key === "l") k.run(e);
});

window.addEventListener("hashchange", () => {
  closeFullPlayer(); // the new page would open behind it
  route();
  if (location.hash === "#/downloads") pollJobs();
});
$("#main").addEventListener("scroll", closeMenu, { passive: true });

/* ------------------------------------------------------------------ adding and removing music (UPLOADS=on) */

const canAdd = () => S.user?.uploads === true;
const SONG_FILE = /\.(mp3|m4a|aac|flac|ogg|oga|opus|wav|aiff?|aifc)$/i;
const COVER_FILE = /(^|\/)(cover|folder|front)\.(jpe?g|png|webp)$/i;
const PIECE = 8e6; // Cloudflare refuses requests over 100 MB, and a dropped connection only loses part of one piece
let adding = null, fromPage = false;

const addMusicBtn = () => (canAdd() ? `<button class="btn primary" data-add-music>${icon("plus")}Add music</button>` : "");
const emptyLibrary = () => `<div class="welcome">${placeholder()}<h2>Your library is empty</h2>
  <p class="muted">Add songs or whole folders from this device.<span class="desktop"> You can also drop them anywhere on this page.</span></p>${addMusicBtn()}</div>`;

function addMusicMenu(btn) {
  const items = [{ label: "Choose songs", run: () => $("#pick-songs").click() }];
  if ("webkitdirectory" in $("#pick-folder")) items.push({ label: "Choose a folder", run: () => $("#pick-folder").click() });
  openMenu(btn, items);
}

for (const id of ["#pick-songs", "#pick-folder"]) {
  $(id).onchange = (e) => {
    const files = [...e.target.files].map((file) => ({ file, path: file.webkitRelativePath || file.name }));
    e.target.value = "";
    addMusic(files);
  };
}

/* One request, as far as it gets. It fails with a status, or 0 when the connection did. */
function send(method, url, { body = null, json, progress } = {}) {
  return new Promise((done, fail) => {
    const x = new XMLHttpRequest(), batch = adding;
    let timer;
    const alive = () => { clearTimeout(timer); timer = setTimeout(() => x.abort(), body ? 60000 : 300000); };
    const over = (err, data) => { clearTimeout(timer); batch.open.delete(x); err ? fail(err) : done(data); };
    const failed = (status, message) => over(Object.assign(new Error(message), { status }));
    x.open(method, url);
    if (json) x.setRequestHeader("Content-Type", "application/json");
    x.upload.onprogress = (e) => { alive(); progress?.(e.loaded); };
    x.onload = () => {
      let data = {};
      try { data = JSON.parse(x.responseText); } catch { /* an error page from something in between */ }
      x.status === 200 && !x.responseURL.includes("/cdn-cgi/") ? over(null, data) : failed(x.status === 200 ? 0 : x.status, data.detail || `Error ${x.status}`);
    };
    x.onerror = x.onabort = () => failed(0, "The connection dropped");
    batch.open.add(x);
    alive();
    x.send(json ? JSON.stringify(json) : body);
  });
}

const newId = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

/* Does something again after a problem that may pass, for about five minutes. */
async function keepTrying(batch, work) {
  let tries = 0;
  const fine = () => { tries = 0; batch.trouble = ""; };
  for (;;) {
    if (batch.stopped) throw new Error(batch.stopped);
    try {
      const result = await work(fine);
      fine();
      return result;
    } catch (err) {
      if (batch.stopped) throw new Error(batch.stopped);
      if (err.status === 507) batch.stopped = err.message; // full: the others wouldn't fit either
      const again = [0, 408, 409, 429].includes(err.status) || (err.status >= 500 && err.status !== 507);
      if (!again || ++tries > 12) throw err;
      batch.trouble = `${err.message}. Trying again…`;
      drawAdding();
      for (const until = Date.now() + Math.min(30000, 500 * 2 ** tries); Date.now() < until && !batch.stopped;) await pause(250);
    }
  }
}

/* Sends a file in pieces. After a problem it asks how much has arrived and goes on from there. */
const sendFile = (batch, item) => keepTrying(batch, async (fine) => {
  const { file } = item, url = `api/upload/${item.id}`;
  let { have } = await send("GET", `${url}?size=${file.size}`);
  while (have < file.size) {
    item.sent = have;
    ({ have } = await send("POST", `${url}?start=${have}&size=${file.size}`,
      { body: file.slice(have, have + PIECE), progress: (n) => { item.sent = have + n; drawAdding(); } }));
    fine();
  }
  item.sent = file.size;
  return send("POST", `${url}/finish`, { json: { size: file.size, path: item.path, folder: item.folder, anyway: item.anyway } });
});

/* After an earlier try, `found` has what became of each song then: only the ones without a result are sent.
   `back` is the place in the list where he was, and whether he got there with the keyboard. */
async function addMusic(found, back) {
  if (!canAdd()) return;
  const names = found.filter(({ path }) => !/(^|\/)(\.[^/]*|thumbs\.db|desktop\.ini)$/i.test(path));
  if (!names.length) return;
  const items = names.filter((x) => SONG_FILE.test(x.path)).map((x) => ({ file: x.file, path: x.path, id: x.id || newId(), anyway: x.anyway,
    result: x.result, failed: x.failed, sent: x.result || x.failed ? x.file.size : 0 }));
  const covers = names.filter((x) => COVER_FILE.test(x.path)).map((x) => ({ file: x.file, path: x.path, id: x.id || newId(), sent: 0 }));
  const skipped = names.filter((x) => !SONG_FILE.test(x.path) && !COVER_FILE.test(x.path)).map(({ path }) => ({ path,
    why: /\.m4p$/i.test(path) ? "It's protected by iTunes, so it only plays in Apple's own apps" : "It isn't a kind of music file this app plays" }));
  for (const x of items.filter((i) => !i.file.size)) x.result = { status: "skipped", why: "It's empty" };
  if (adding && !adding.over && adding.phase !== "send") return adding.later.push(...names);
  if (adding && !adding.over) { // more for the batch that's on its way
    adding.items.push(...items);
    adding.covers.push(...covers);
    adding.skipped.push(...skipped);
    return drawAdding();
  }
  const batch = adding = { items, covers, skipped, open: new Set(), next: 0, stopped: "", trouble: "", phase: "send", later: [], over: false };
  drawAdding(true);
  const lock = await navigator.wakeLock?.request("screen").catch(() => null); // a phone that falls asleep stops sending
  const work = async () => {
    while (batch.next < batch.items.length && !batch.stopped) {
      const item = batch.items[batch.next++];
      if (!item.result && !item.failed) await sendFile(batch, item).then((r) => { item.result = r; }, (err) => { item.failed = err.message; });
      item.sent = item.file.size;
      drawAdding();
    }
  };
  do await Promise.all([work(), work(), work()]); while (batch.next < batch.items.length && !batch.stopped);
  batch.phase = "covers";
  if (batch.cancelled) for (const i of batch.items) if (!i.result && i.failed) send("DELETE", `api/upload/${i.id}`).catch(() => {});
  if (!batch.stopped) await keepTogether(batch);
  if (!batch.stopped) await sendCovers(batch);
  const changed = batch.gathered || batch.items.some((i) => i.result?.status === "added") || batch.covers.some((c) => c.result?.status === "added");
  if (changed) {
    batch.phase = "show";
    drawAdding(true);
    for (let tries = 0; tries < 60; tries++) {
      const r = await send("POST", "api/uploads/show").catch(() => null);
      if (r?.done) { batch.shown = true; break; }
      if (!r) await pause(5000);
    }
  }
  for (const i of batch.items) if (!i.result) i.failed ||= batch.stopped;
  batch.over = true;
  lock?.release().catch(() => {});
  drawAdding(true);
  if (back && adding === batch) {
    const list = $("#adding .add-list"), left = $$("#adding li [data-add-anyway]");
    if (list) list.scrollTop = back.top;
    if (back.keys && document.activeElement === document.body) (left[Math.min(back.nth, left.length - 1)] || $("#adding [data-add-close]")).focus({ preventScroll: true });
  }
  if (batch.shown && !$("#adding").querySelector("ul, .btn, .muted")) setTimeout(() => { // all is well: nothing to read
    if (adding === batch) { adding = null; drawAdding(true); }
  }, 6000);
  if (changed && /^(#\/?|#\/(library|album|artist)\b.*)?$/.test(location.hash)) await refreshPage();
  if (batch.later.length && !batch.stopped) addMusic([...(adding === batch ? whatCame(batch) : []), ...batch.later]); // chosen in the last moment
}

/* All of a batch, to go on with it: what has a result keeps it, so it's still in the list at the end. */
const whatCame = ({ items, covers, skipped }) => [...items, ...covers.filter((c) => !c.result), ...skipped];

const arrived = (batch) => batch.items.filter((i) => i.result?.file);

/* A compilation's songs go to an artist each when they don't say that they belong together. Coming from one folder with
   one album name, they do. */
async function keepTogether(batch) {
  const albums = new Map();
  for (const i of arrived(batch)) {
    const dir = i.path.slice(0, i.path.lastIndexOf("/") + 1).replace(/(^|\/)(cd|dis[ck])[\s._-]*\d{1,2}(\D[^/]*)?\/$/i, "$1");
    const name = `${dir}\n${i.result.folder.split("/")[1].toLowerCase()}`;
    if (dir) albums.set(name, [...(albums.get(name) || []), i]);
  }
  for (const songs of albums.values()) {
    if (new Set(songs.map((i) => i.result.folder)).size < 2) continue;
    const { files } = await keepTrying(batch, () => send("POST", "api/uploads/together", { json: { files: songs.map((i) => i.result.file) } })).catch(() => ({ files: {} }));
    for (const { result: r } of songs) {
      const file = files[r.file];
      if (!file || file === r.file) continue;
      Object.assign(r, { file, folder: file.slice(0, file.lastIndexOf("/")) });
      batch.gathered = true;
    }
  }
}

/* A cover goes beside the songs of its folder, if those all ended up in one place. */
async function sendCovers(batch) {
  for (const c of batch.covers) {
    const dir = c.path.slice(0, c.path.lastIndexOf("/") + 1);
    const folders = new Set(arrived(batch).filter((i) => i.path.startsWith(dir)).map((i) => i.result.folder));
    if (batch.stopped) return;
    if (folders.size === 1) {
      c.folder = [...folders][0];
      c.result = await sendFile(batch, c).catch((err) => { c.why = err.message; });
      if (c.result?.status === "skipped") c.why = c.result.why;
    } else if (folders.size) c.why = "The songs beside it are from more than one album";
    else if (batch.items.some((i) => !i.result && i.path.startsWith(dir))) continue;
    else if (batch.items.some((i) => i.result.status === "have" && i.path.startsWith(dir))) c.why = "The songs beside it were left out";
    else c.why = "Add a cover together with the songs of its album";
  }
}

let drawTimer;
function drawAdding(now = false) {
  if (!now) return drawTimer ||= setTimeout(() => drawAdding(true), 200);
  clearTimeout(drawTimer);
  drawTimer = 0;
  const el = $("#adding"), b = adding;
  el.classList.toggle("hidden", !b);
  if (!b) return $("#main").style.removeProperty("--adding");
  fillAdding(el, b);
  $("#main").style.setProperty("--adding", `${el.offsetHeight + 16}px`); // so the end of a list can be scrolled out from behind it
}

function fillAdding(el, b) {
  const did = (status) => b.items.filter((i) => i.result?.status === status);
  if (!b.over) {
    const size = b.items.reduce((n, i) => n + i.file.size, 0), sent = b.items.reduce((n, i) => n + Math.min(i.sent, i.file.size), 0);
    const done = b.items.filter((i) => i.result || i.failed).length;
    const showing = b.phase === "show";
    if (!$("progress", el)) el.innerHTML = `<div class="add-head"><b></b><button class="btn" data-add-cancel>Cancel</button></div><progress aria-label="Adding music" max="1"></progress><div class="muted"></div>`;
    $("b", el).textContent = showing ? "Putting them in your library…" : `Adding ${Math.min(done + 1, b.items.length)} of ${plural(b.items.length, "song")}`;
    $("progress", el).value = showing ? 1 : size ? sent / size : 0;
    $(".muted", el).textContent = b.trouble || `${bytes(sent)} of ${bytes(size)}`;
    $("button", el).classList.toggle("hidden", showing);
    return;
  }
  const added = did("added").length, same = did("same"), have = did("have"), unsent = b.items.filter((i) => i.failed === "Cancelled"), failed = b.items.filter((i) => !i.result && i.failed !== "Cancelled");
  const skipped = [...did("skipped").map((i) => ({ path: i.path, why: i.result.why })), ...b.covers.filter((c) => c.why), ...b.skipped];
  const parts = [have.length && `${have.length} left out, because you already have ${have.length === 1 ? "it" : "them"}`, same.length && `${same.length} already there`, skipped.length && `${skipped.length} skipped`,
    unsent.length && `${unsent.length} not sent`, failed.length && `${failed.length} didn't arrive`].filter(Boolean);
  const list = [...skipped, ...failed.map((i) => ({ path: i.path, why: i.failed }))];
  const there = b.items.filter((i) => ["have", "same"].includes(i.result?.status));
  el.innerHTML = `<div class="add-head"><b role="status">${added ? `${plural(added, "song")} added` : "Nothing new added"}</b>
      <button class="icon-btn small" data-add-close title="Close">${icon("x")}</button></div>
    ${parts.length ? `<div class="muted">${esc(parts.join(", "))}</div>` : ""}
    ${added && !b.shown ? `<div class="muted">They'll show up in your library in a while.</div>` : ""}
    ${there.length ? `<ul class="add-list">${there.map((i) => `<li class="add-have"><div><b>${esc(i.result.title)}</b><span class="muted">${esc(whereItIs(i.result))}</span></div>
      ${i.result.status === "have" ? `<button class="btn" data-add-anyway="${b.items.indexOf(i)}">Add anyway</button>` : ""}</li>`).join("")}</ul>` : ""}
    ${have.length > 1 ? `<button class="btn" data-add-anyway="all">Add all ${have.length} anyway</button>` : ""}
    ${list.length ? `<ul class="add-list">${list.slice(0, 200).map((x) => `<li><b>${esc(x.path.split("/").pop())}</b><span class="muted">${esc(x.why)}</span></li>`).join("")}</ul>` : ""}
    ${failed.length || unsent.length ? `<button class="btn" data-add-again>${icon("refresh")}${failed.length ? "Try again" : "Send the rest"}</button>` : ""}`;
}

/* Where the song is that he has already, and which album goes without it now. */
function whereItIs({ status, title, folder, there, without, better }) {
  if (status === "same") return `This very file is there already, on ${folder.split("/").reverse().join(" by ")}.`;
  const alike = (a, b) => a.toLowerCase() === b.toLowerCase();
  const it = there.title && !alike(there.title, title) ? `It's ${there.title}` : "It's";
  const where = there.album ? ` on ${there.album}${there.artist ? ` by ${there.artist}` : ""}.` : ` in your library${there.artist ? `, by ${there.artist}` : ""}.`;
  return it + where + (without ? ` ${without} is without it now.` : "") + (better ? " The one you sent has better quality." : "");
}

function addMusicClick(el, e) {
  const btn = el.closest("[data-add-music]");
  if (btn) return addMusicMenu(btn);
  if (el.closest("[data-add-cancel]")) {
    adding.cancelled = true;
    adding.stopped = "Cancelled";
    for (const x of [...adding.open]) x.abort();
  } else if (el.closest("[data-add-again]")) {
    const all = whatCame(adding);
    adding = null;
    addMusic(all.map((x) => ({ ...x, failed: "" })));
  } else if (el.closest("[data-add-anyway]")) {
    const all = whatCame(adding), btn = el.closest("[data-add-anyway]"), which = btn.dataset.addAnyway; // the songs come first in it
    const chosen = (x, i) => x.result?.status === "have" && (which === "all" || i === Number(which));
    const back = { top: $("#adding .add-list").scrollTop, nth: $$("#adding li [data-add-anyway]").indexOf(btn), keys: !e.detail };
    adding = null;
    addMusic(all.map((x, i) => (chosen(x, i) ? { file: x.file, path: x.path, anyway: true } : x)), back);
  } else if (el.closest("[data-add-close]")) {
    adding = null;
    drawAdding(true);
  }
}

window.addEventListener("beforeunload", (e) => { if (adding && !adding.over) e.preventDefault(); });

/* Files and folders dropped on the page. */
const filesOver = (e) => canAdd() && !fromPage && e.dataTransfer?.types.includes("Files");
document.addEventListener("dragstart", () => { fromPage = true; });
document.addEventListener("dragend", () => { fromPage = false; });
document.addEventListener("dragover", (e) => {
  if (!filesOver(e)) return;
  e.preventDefault();
  $("#drop-files").classList.remove("hidden");
});
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) $("#drop-files").classList.add("hidden"); });
document.addEventListener("drop", async (e) => {
  if (!filesOver(e)) return;
  e.preventDefault();
  $("#drop-files").classList.add("hidden");
  const found = [], loose = [...e.dataTransfer.files];
  const walk = async (entry) => {
    if (entry.isFile) {
      const file = await new Promise((ok) => entry.file(ok, () => ok(null)));
      if (file) found.push({ file, path: entry.fullPath.slice(1) });
      return;
    }
    const reader = entry.createReader();
    for (;;) { // it gives at most 100 at a time
      const some = await new Promise((ok) => reader.readEntries(ok, () => ok([])));
      if (!some.length) return;
      for (const x of some) await walk(x);
    }
  };
  const entries = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean);
  for (const x of entries) await walk(x);
  addMusic(entries.length ? found : loose.map((file) => ({ file, path: file.name })));
});

/* Songs that are in the library more than once. Looking takes a while, and only he deletes anything. */
async function loadDoubles(el) {
  const d = await api("api/doubles").catch(() => null);
  if (!d || !document.contains(el)) return;
  const again = `<button class="btn" data-find-doubles ${d.running ? "disabled" : ""}>${d.running ? "Comparing…" : d.at ? "Look again" : "Look for them"}</button>`;
  const unsure = d.error ? `${d.error}. Look again later.` : d.missed ? `${plural(d.missed, "pair")} of songs couldn't be compared: a file is damaged, or the music drive dropped off. Look again to be sure.` : "";
  const text = d.running ? `${d.total ? `Compared ${d.done} of ${d.total}. ` : ""}You can leave this page meanwhile.`
    : d.groups.length ? "The same recording, going by the sound. Delete the ones you don't want; they're kept for 30 days."
      : unsure ? "" : d.at ? "No song is in your library twice." : "Compares songs with the same name by their sound. Nothing is deleted.";
  el.innerHTML = section("Songs you have twice", `${text && `<p class="muted">${text}</p>`}
    ${!d.running && unsure ? `<p class="muted">${esc(unsure)}</p>` : ""}
    ${d.running ? "" : `<div class="dupes">${d.groups.map((g) => `<div class="dupe">${g.map((v) => `<div class="double"><span>${dupeVersion(v)} <span class="muted">· ${esc(v.artist)}</span></span>
      ${v.id ? deleteBtn({ ...v, song_id: v.id }) : ""}</div>`).join("")}</div>`).join("")}</div>`}`, { extra: again });
  if (d.running) setTimeout(() => { if (document.contains(el)) loadDoubles(el); }, 2000);
}

async function findDoubles(btn) {
  btn.disabled = true;
  await api("api/doubles", { method: "POST" }).catch((err) => { if (!(err instanceof SignIn)) toast(err.message); });
  if ($("#dupes")) loadDoubles($("#dupes"));
}

async function refreshPage() {
  const scroll = $("#main").scrollTop;
  await route();
  $("#main").scrollTop = scroll;
}

async function removeMusic(which, title) {
  toast(`Deleting ${title}…`, null, 60000);
  try {
    const r = await api("api/removed", { json: which });
    const now = current(), gone = (t) => t !== now && r.ids.includes(t.song_id); // the one that's playing may finish
    S.queue = S.queue.filter((t) => !gone(t));
    S.unshuffled = S.unshuffled?.filter((t) => !gone(t));
    S.index = S.queue.indexOf(now);
    renderQueue();
    saveQueue();
    const last = which.album_id || pageTracks().length < 2;
    if (last && stillOn("#/album/")) location.hash = "#/library";
    else await refreshPage();
    toast(`Deleted ${title}`, { label: "Undo", run: () => putBack(r.token) }, 10000);
  } catch (err) {
    if (!(err instanceof SignIn)) toast(err.message);
  }
}

async function putBack(token) {
  toast("Putting it back…", null, 60000);
  try {
    const r = await api(`api/removed/${encodeURIComponent(token)}/undo`, { method: "POST" });
    toast(`${r.title} is back`);
  } catch (err) {
    if (err instanceof SignIn) return;
    toast(err.message);
  }
  await refreshPage();
}

async function loadRemoved() {
  const { items } = await api("api/removed").catch(() => ({ items: [] }));
  const el = $("#removed-body");
  if (!el || !items.length) return;
  const day = (t) => new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "long" });
  el.innerHTML = section("Deleted music", items.map((r) => `<div class="removed"><div><b>${esc(r.title)}</b>
    <div class="muted">${esc([r.artist, plural(r.songs, "song"), `kept until ${day(r.until)}`].filter(Boolean).join(" · "))}</div></div>
    <div class="removed-act"><button class="btn" data-put-back="${esc(r.token)}">Put back</button>
    <button class="btn" data-delete-now="${esc(r.token)}" data-name="${esc(r.title)}">Delete for good</button></div></div>`).join(""), { sub: "Kept for 30 days, then gone" });
}

async function deleteNow(btn) {
  const { deleteNow: token, name } = btn.dataset;
  if (!confirm(`Delete ${name} for good? It can't be put back.`)) return;
  btn.disabled = true;
  try {
    await api(`api/removed/${encodeURIComponent(token)}`, { method: "DELETE" });
    toast(`${name} is gone for good`);
  } catch (err) {
    if (err instanceof SignIn) return;
    toast(err.message);
  }
  await refreshPage();
}

/* ------------------------------------------------------------------ sign in */

function showLogin() {
  $("#shell").classList.add("hidden");
  $("#login").classList.remove("hidden");
  audio.pause();
}

$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target;
  $("#login-error").textContent = "";
  try {
    await api("api/login", { json: { username: f.username.value, password: f.password.value } });
    f.password.value = "";
    init();
  } catch (err) {
    $("#login-error").textContent = err.message;
  }
};

async function signOut() {
  if (!confirm("Sign out of Home Music?")) return;
  await api("api/logout", { method: "POST" }).catch(() => {});
  location.hash = "#/";
  showLogin();
}

async function init() {
  try {
    S.user = await api("api/me");
  } catch {
    return;
  }
  $$("[data-nav=downloads]").forEach((a) => a.classList.toggle("hidden", !canGet()));
  $("#login").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  await Promise.all([loadPlaylists().catch(() => {}), loadStarred().catch(() => {})]);
  if (S.index < 0) restoreQueue();
  updateModeButtons();
  pollJobs();
  route();
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
init();
