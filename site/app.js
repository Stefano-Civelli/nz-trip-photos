import PhotoSwipeLightbox from "https://cdn.jsdelivr.net/npm/photoswipe@5.4.4/dist/photoswipe-lightbox.esm.min.js";

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const thumb = (p) => `p/${p.id}-t.webp`;
const large = (p) => `p/${p.id}-l.webp`;
const NZ = "Pacific/Auckland";
const fmtTime = new Intl.DateTimeFormat("en-NZ", { timeZone: NZ, hour: "numeric", minute: "2-digit" });
const fmtDate = new Intl.DateTimeFormat("en-NZ", { timeZone: NZ, weekday: "short", day: "numeric", month: "short" });
// Itinerary dates are plain "YYYY-MM-DD"; read them as calendar days, never through a timezone.
const calDay = (iso) => new Date(iso + "T00:00:00Z");
const calFmt = (iso, opts) => calDay(iso).toLocaleDateString("en-NZ", { ...opts, timeZone: "UTC" });
const isSmall = () => matchMedia("(max-width: 900px)").matches;

const [photos, trip] = await Promise.all([
  fetch("data/photos.json").then((r) => r.json()),
  fetch("data/trip.json").then((r) => r.json()),
]);

const state = { person: "all", activeDay: null, visible: photos };
const people = [...new Set(photos.map((p) => p.by).filter(Boolean))].sort();
const dayById = Object.fromEntries(trip.days.map((d) => [d.id, d]));

/* ------------------------------------------------------------ header + nav */

const lastDay = trip.days.at(-1);
$("#stats").textContent = `${calFmt(trip.days[0].date, { day: "numeric", month: "long" })} – ` +
  `${calFmt(lastDay.end_date || lastDay.date, { day: "numeric", month: "long", year: "numeric" })} · ` +
  (photos.length ? `${photos.length} photos · ` : "Photos coming soon · ") + `${trip.days.length} days`;

$("#days").innerHTML = trip.days.map((d) => {
  return `<a href="#${d.id}" data-day="${d.id}" title="${esc(d.title)}">${calDay(d.date).getUTCDate()}<small>${calFmt(d.date, { weekday: "short" })}</small></a>`;
}).join("");

if (people.length > 1) {
  $("#people").innerHTML = ["all", ...people].map((p) =>
    `<button type="button" data-person="${esc(p)}" aria-pressed="${p === "all"}">${p === "all" ? "All" : esc(p)}</button>`).join("");
  $("#people").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    state.person = b.dataset.person;
    for (const x of $("#people").children) x.setAttribute("aria-pressed", x === b);
    render();
  });
}

/* ------------------------------------------------------------ feed */

const feed = $("#feed");

function groups() {
  const byDay = new Map(trip.days.map((d) => [d.id, []]));
  const other = [];
  for (const p of state.visible) (byDay.get(p.day) ?? other).push(p);
  const out = trip.days.map((d) => ({ day: d, items: byDay.get(d.id) }));
  if (other.length) out.push({ day: { id: "other", title: "Before & after", date: null, stops: [] }, items: other });
  return out;
}

function dayHeader(day, items) {
  if (!day.date) return `<header class="dayhead"><div></div><div><h2>${esc(day.title)}</h2><p class="meta">${items.length} photos</p></div></header>`;
  const n = calDay(day.date).getUTCDate();
  const m = calFmt(day.date, { month: "short" });
  const w = calFmt(day.date, { weekday: "short" });
  const meta = [`${items.length} photo${items.length === 1 ? "" : "s"}`, day.tonight && `night in ${day.tonight}`].filter(Boolean).join(" · ");
  return `<header class="dayhead"><div class="date"><span class="n">${n}</span><span class="m">${m}<br>${w}</span></div>
    <div><h2>${esc(day.title)}</h2><p class="meta">${esc(meta)}</p></div></header>`;
}

function render() {
  state.visible = state.person === "all" ? photos : photos.filter((p) => p.by === state.person);
  const gs = groups();
  const counts = Object.fromEntries(gs.map((g) => [g.day.id, g.items.length]));
  for (const a of $("#days").children) a.classList.toggle("none", !counts[a.dataset.day]);
  const shown = gs.filter((g) => g.items.length);
  feed.innerHTML = shown.length ? shown.map(({ day, items }) =>
    `<section class="day" id="${day.id}" data-day="${day.id}">${dayHeader(day, items)}
      <div class="grid" data-day="${day.id}"></div></section>`).join("")
    : `<p class="empty">Photos coming soon.</p>`;
  layoutGrids();
  observeDays();
  updateMarkers();
}

/* Justified rows: fill each row edge to edge, aiming for a target height. */
let lastWidth = 0;
function layoutGrids() {
  const width = feed.clientWidth;
  lastWidth = width;
  const target = width < 500 ? 150 : width < 900 ? 200 : 260;
  const gap = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--gap")) || 6;
  const byDay = new Map(groups().map((g) => [g.day.id, g.items]));
  for (const grid of feed.querySelectorAll(".grid")) {
    const items = byDay.get(grid.dataset.day) || [];
    if (!items.length) continue;
    const rows = [];
    let row = [], sum = 0;
    for (const p of items) {
      row.push(p);
      sum += p.w / p.h;
      const h = (width - gap * (row.length - 1)) / sum;
      if (h <= target) { rows.push({ row, h, full: true }); row = []; sum = 0; }
    }
    if (row.length) rows.push({ row, h: Math.min(target, (width - gap * (row.length - 1)) / sum), full: false });
    grid.innerHTML = rows.map(({ row, h, full }) => `<div class="row" style="height:${h.toFixed(1)}px">${row.map((p) => {
      const ar = p.w / p.h;
      const size = full ? `flex:${ar.toFixed(4)} 1 0` : `width:${(ar * h).toFixed(1)}px;flex:none`;
      const cap = [p.place, p.t && fmtTime.format(new Date(p.t))].filter(Boolean).join(" · ");
      return `<a class="tile" href="${large(p)}" data-id="${p.id}" style="${size};background-image:url(${p.ph})">` +
        `<img src="${thumb(p)}" alt="${esc(p.place || p.name)}" loading="lazy" decoding="async">` +
        (p.by ? `<span class="who p${people.indexOf(p.by) % 2}" title="by ${esc(p.by)}">${esc(p.by[0].toUpperCase())}</span>` : "") +
        (cap ? `<span class="cap">${esc(cap)}</span>` : "") + `</a>`;
    }).join("")}</div>`).join("");
  }
}
feed.addEventListener("load", (e) => e.target.tagName === "IMG" && e.target.classList.add("in"), true);
new ResizeObserver(() => { if (Math.abs(feed.clientWidth - lastWidth) > 2) layoutGrids(); }).observe(feed);

/* ------------------------------------------------------------ lightbox */

const lightbox = new PhotoSwipeLightbox({
  pswpModule: () => import("https://cdn.jsdelivr.net/npm/photoswipe@5.4.4/dist/photoswipe.esm.min.js"),
  dataSource: [],
  bgOpacity: 0.96,
  showHideAnimationType: "zoom",
  paddingFn: (vp) => (vp.x < 700 ? { top: 0, bottom: 0, left: 0, right: 0 } : { top: 30, bottom: 90, left: 70, right: 70 }),
});
lightbox.addFilter("thumbEl", (el, data) => feed.querySelector(`.tile[data-id="${data.id}"] img`) || el);
lightbox.addFilter("placeholderSrc", (src, slide) => thumb(slide.data.photo));
lightbox.on("uiRegister", () => {
  lightbox.pswp.ui.registerElement({
    name: "info", appendTo: "root", className: "pswp__info",
    onInit: (el, pswp) => {
      const update = () => {
        const p = pswp.currSlide?.data.photo;
        if (!p) return;
        const t = p.t ? new Date(p.t) : null;
        const ex = p.exif || {};
        const tech = [p.cam, ex.focal && `${Math.round(ex.focal)}mm`, ex.f && `f/${ex.f}`,
          ex.exposure && (ex.exposure < 1 ? `1/${Math.round(1 / ex.exposure)}s` : `${ex.exposure}s`), ex.iso && `ISO ${ex.iso}`].filter(Boolean).join(" · ");
        const mb = p.size ? ` (${(p.size / 1e6).toFixed(1)} MB)` : "";
        el.innerHTML = `<div class="where">${esc(p.place || dayById[p.day]?.title || "")}</div>
          ${t ? `<span class="when">${fmtDate.format(t)}, ${fmtTime.format(t)}${p.by ? ` · by ${esc(p.by)}` : ""}</span>` : ""}
          ${tech ? `<span class="tech">${esc(tech)}</span>` : ""}
          ${p.loc === "plan" || p.loc === "nearby" ? `<span class="est">location estimated from ${p.loc === "plan" ? "the plan" : "a nearby phone photo"}</span>` : ""}
          <span class="acts">${p.pos ? `<button type="button" data-act="map">Show on map</button>` : ""}
            ${p.orig ? `<a href="${esc(p.orig)}" target="_blank" rel="noopener" download>Original${mb}</a>` : ""}</span>`;
        history.replaceState(null, "", `#p=${p.id}`);
      };
      pswp.on("change", update);
      update();
      el.addEventListener("click", (e) => {
        if (e.target.closest("[data-act=map]")) {
          const p = pswp.currSlide.data.photo;
          pswp.close();
          showOnMap(p);
        }
      });
    },
  });
});
lightbox.on("close", () => history.replaceState(null, "", location.pathname + location.search));
lightbox.init();

function openPhoto(id) {
  const items = state.visible;
  const i = items.findIndex((p) => p.id === id);
  if (i < 0) return;
  lightbox.options.dataSource = items.map((p) => ({ src: large(p), width: p.w, height: p.h, alt: p.place || p.name, id: p.id, photo: p }));
  lightbox.loadAndOpen(i);
}
feed.addEventListener("click", (e) => {
  const a = e.target.closest(".tile");
  if (!a || e.metaKey || e.ctrlKey) return;
  e.preventDefault();
  openPhoto(a.dataset.id);
});

/* ------------------------------------------------------------ map */

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const dark = matchMedia("(prefers-color-scheme: dark)");
const map = L.map("map", { zoomSnap: 0.25, attributionControl: false }).fitBounds([[-46.9, 166.5], [-41.3, 174.3]]);
L.control.attribution({ prefix: false }).addAttribution('© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>').addTo(map);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19 }).addTo(map);
dark.addEventListener("change", () => styleRoutes());

const routes = {};
for (const d of trip.days) {
  const line = d.route || d.stops.map((s) => s.pos);
  if (line.length > 1) routes[d.id] = L.polyline(line, { weight: 2.5, interactive: false }).addTo(map);
}
const stopLayer = L.layerGroup().addTo(map);
function styleRoutes() {
  for (const [id, line] of Object.entries(routes)) {
    const on = id === state.activeDay;
    line.setStyle({ color: on ? css("--route") : css("--route-dim"), weight: on ? 4 : 2.5, dashArray: dashFor(id) });
    if (on) line.bringToFront();
  }
  stopLayer.clearLayers();
  for (const s of dayById[state.activeDay]?.stops || []) {
    L.marker(s.pos, { icon: L.divIcon({ className: "stopdot", iconSize: [9, 9] }), interactive: true, keyboard: false, zIndexOffset: -1000 })
      .bindTooltip(`${s.time ? s.time + " · " : ""}${esc(s.name)}`, { direction: "top", offset: [0, -4] }).addTo(stopLayer);
  }
}
// Boat days are dashed.
const dashFor = (id) => (/Doubtful Sound/.test(dayById[id]?.title) ? "6 6" : null);

const cluster = L.markerClusterGroup({
  showCoverageOnHover: false, maxClusterRadius: 48, spiderfyDistanceMultiplier: 1.6,
  iconCreateFunction: (c) => {
    const kids = c.getAllChildMarkers();
    const p = kids[0].photo;
    return L.divIcon({ className: "pc", iconSize: [48, 48], html: `<img src="${thumb(p)}" alt=""><span>${kids.length}</span>` });
  },
});
map.addLayer(cluster);
const markers = new Map();
function updateMarkers() {
  cluster.clearLayers();
  markers.clear();
  const ms = [];
  for (const p of state.visible) {
    if (!p.pos) continue;
    const m = L.marker(p.pos, {
      icon: L.divIcon({ className: `pm ${p.loc === "gps" || p.loc === "manual" ? "exact" : "approx"}`, iconSize: [38, 38], html: `<img src="${thumb(p)}" alt="" loading="lazy">` }),
      title: p.place || "", keyboard: false,
    });
    m.photo = p;
    m.on("click", () => openPhoto(p.id));
    markers.set(p.id, m);
    ms.push(m);
  }
  cluster.addLayers(ms);
}

function dayBounds(id) {
  const pts = state.visible.filter((p) => p.day === id && p.pos).map((p) => p.pos);
  if (!pts.length) pts.push(...(dayById[id]?.stops || []).map((s) => s.pos));
  return pts.length ? L.latLngBounds(pts) : null;
}

let userMovedMapAt = 0;
map.on("dragstart zoomstart", (e) => { if (e.originalEvent || e.type === "dragstart") userMovedMapAt = Date.now(); });

function setActiveDay(id) {
  if (id === state.activeDay) return;
  state.activeDay = id;
  for (const a of $("#days").children) {
    const on = a.dataset.day === id;
    a.classList.toggle("on", on);
    if (on) a.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" });
  }
  styleRoutes();
  const b = dayBounds(id);
  if (b && Date.now() - userMovedMapAt > 4000) map.flyToBounds(b, { padding: [50, 50], maxZoom: 11, duration: 0.8 });
}

let dayObserver;
function observeDays() {
  dayObserver?.disconnect();
  dayObserver = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting && e.target.dataset.day !== "other") setActiveDay(e.target.dataset.day);
  }, { rootMargin: "-30% 0px -65% 0px" });
  for (const s of feed.querySelectorAll(".day")) dayObserver.observe(s);
}

function highlight(id, on) {
  const m = markers.get(id);
  if (!m) return;
  const parent = cluster.getVisibleParent(m);
  parent?._icon?.classList.toggle("hl", on);
}
feed.addEventListener("pointerover", (e) => { const t = e.target.closest(".tile"); if (t) highlight(t.dataset.id, true); });
feed.addEventListener("pointerout", (e) => { const t = e.target.closest(".tile"); if (t) highlight(t.dataset.id, false); });

function openMapSheet() {
  document.body.classList.add("map-open");
  setTimeout(() => map.invalidateSize(), 320);
}
function showOnMap(p) {
  if (isSmall()) openMapSheet();
  userMovedMapAt = Date.now();
  const m = markers.get(p.id);
  setTimeout(() => {
    map.invalidateSize();
    if (m) cluster.zoomToShowLayer(m, () => { m._icon?.classList.add("hl"); setTimeout(() => m._icon?.classList.remove("hl"), 2500); });
    else map.flyTo(p.pos, 13);
  }, isSmall() ? 340 : 0);
}
$("#mapfab").addEventListener("click", () => {
  openMapSheet();
  const b = state.activeDay && dayBounds(state.activeDay);
  setTimeout(() => b && map.fitBounds(b, { padding: [40, 40], maxZoom: 11 }), 330);
});
$("#mapclose").addEventListener("click", () => document.body.classList.remove("map-open"));
addEventListener("keydown", (e) => { if (e.key === "Escape") document.body.classList.remove("map-open"); });

/* ------------------------------------------------------------ go */

render();
const deep = location.hash.match(/^#p=([\w-]+)/);
const dayLink = location.hash.length > 1 && !deep && document.getElementById(location.hash.slice(1));
if (deep) openPhoto(deep[1]);
else if (dayLink) dayLink.scrollIntoView();
else setActiveDay($("#feed [data-day]")?.dataset.day ?? trip.days[0].id);  // first day that has photos
