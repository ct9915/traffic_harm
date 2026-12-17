"use strict";

const TAIWAN = [[119.9, 21.85], [122.1, 25.35]];
const $ = (id) => document.getElementById(id);
const fmt = (n) => n.toLocaleString("zh-TW");
const roc = (y) => `${y} 年（${y + 1911}）`;

const state = { year: 0, county: -1, primary: false, a1: true, a2: true };
let data;            // points.json
let map;
const detailCache = new Map();

const isMobile = () => window.matchMedia("(max-width: 640px)").matches;

function readURL() {
  const q = new URLSearchParams(location.search);
  const year = Number(q.get("year"));
  if (data.sources.some((s) => s.year === year)) state.year = year;
  state.county = data.counties.indexOf(q.get("county"));
  state.primary = q.get("primary") === "1";
  state.a1 = q.get("a1") !== "0";
  state.a2 = q.get("a2") !== "0";
}

function writeURL() {
  const q = new URLSearchParams();
  if (state.year) q.set("year", state.year);
  if (state.county >= 0) q.set("county", data.counties[state.county]);
  if (state.primary) q.set("primary", "1");
  if (!state.a1) q.set("a1", "0");
  if (!state.a2) q.set("a2", "0");
  const s = q.toString();
  history.replaceState(null, "", s ? `?${s}` : location.pathname);
}

/* 一次掃描算出：各年份（套用目前縣市）、各縣市（套用目前年份）、目前選取的件數。值為 [A2, A1] */
function tally() {
  const p = data.points;
  const years = new Map([[0, [0, 0]]]);
  for (const s of data.sources) years.set(s.year, [0, 0]);
  const counties = new Map([[-1, [0, 0]]]);
  data.counties.forEach((_, i) => counties.set(i, [0, 0]));
  const picked = { n: [0, 0], primary: [0, 0], deaths: 0, injured: 0, rows: [] };

  for (let i = 0; i < p.id.length; i++) {
    if (state.primary && !p.primary[i]) continue;
    const a1 = p.a1[i], y = p.year[i], c = p.county[i];
    const inYear = !state.year || y === state.year;
    const inCounty = state.county < 0 || c === state.county;
    if (inCounty) {
      years.get(0)[a1]++;
      years.get(y)[a1]++;
    }
    if (inYear) {
      counties.get(-1)[a1]++;
      if (c >= 0) counties.get(c)[a1]++;
    }
    if (inYear && inCounty) {
      picked.n[a1]++;
      picked.deaths += p.deaths[i];
      picked.injured += p.injured[i];
      picked.rows.push(i);
      picked.primary[a1] += p.primary[i];
    }
  }
  return { years, counties, picked };
}

function fillSelect(el, entries, selected, counts) {
  el.replaceChildren(...entries.map(([value, name]) => {
    const [a2, a1] = counts.get(value);
    return new Option(`${name}　${fmt(a1)}｜${fmt(a2)}`, value, false, value === selected);
  }));
  el.disabled = false;
}

function toGeoJSON(rows, a1) {
  const p = data.points;
  const features = [];
  for (const i of rows) {
    if (p.a1[i] !== a1 || p.lon[i] === null) continue;
    features.push({
      type: "Feature",
      geometry: { type: "Point", coordinates: [p.lon[i], p.lat[i]] },
      properties: { i },
    });
  }
  return { type: "FeatureCollection", features };
}

let popup;
function update() {
  const { years, counties, picked } = tally();
  fillSelect($("year"), [[0, "所有年份"], ...data.sources.map((s) => [s.year, roc(s.year)])], state.year, years);
  fillSelect($("county"), [[-1, "全臺"], ...data.counties.map((c, i) => [i, c])], state.county, counties);

  const where = state.county < 0 ? "全臺" : data.counties[state.county];
  const when = state.year ? `${state.year} 年` : `${data.sources[0].year}–${data.sources.at(-1).year} 年`;
  $("summary").textContent =
    `${where}・${when}：死亡事故 ${fmt(picked.n[1])} 件、受傷事故 ${fmt(picked.n[0])} 件` +
    `（死亡 ${fmt(picked.deaths)} 人、受傷 ${fmt(picked.injured)} 人）`;

  $("primary-note").textContent = state.primary
    ? "目前只計違停為主要肇因的事故。"
    : `注意：其中違停是主要肇因的只有死亡 ${fmt(picked.primary[1])} 件、受傷 ${fmt(picked.primary[0])} 件，其餘為某一方當事人涉違停。`;

  map.getSource("a1").setData(toGeoJSON(picked.rows, 1));
  map.getSource("a2").setData(toGeoJSON(picked.rows, 0));
  for (const [key, layers] of [["a1", ["a1-point"]], ["a2", ["a2-heat", "a2-point"]]]) {
    for (const id of layers) map.setLayoutProperty(id, "visibility", state[key] ? "visible" : "none");
  }
  popup?.remove();
  writeURL();
}

function boundsFor(county) {
  if (county < 0) return TAIWAN;
  const p = data.points, lons = [], lats = [];
  for (let i = 0; i < p.id.length; i++) {
    if (p.county[i] === county && p.lon[i] !== null) { lons.push(p.lon[i]); lats.push(p.lat[i]); }
  }
  if (!lons.length) return TAIWAN;
  lons.sort((a, b) => a - b);
  lats.sort((a, b) => a - b);
  // 去掉頭尾 0.5%，避免少數座標錯置的點把範圍撐大
  const q = (arr, f) => arr[Math.round((arr.length - 1) * f)];
  return [[q(lons, 0.005), q(lats, 0.005)], [q(lons, 0.995), q(lats, 0.995)]];
}

function zoomTo(county, animate = true) {
  const padding = isMobile()
    ? { top: 30, left: 20, right: 20, bottom: Math.round(window.innerHeight * 0.3) }
    : { top: 30, left: 360, right: 30, bottom: 30 };
  map.fitBounds(boundsFor(county), { padding, maxZoom: 14, animate });
}

function loadDetail(year) {
  if (!detailCache.has(year)) {
    const url = `data/detail-${year}.json?v=${encodeURIComponent(data.generated)}`;
    const request = fetch(url).then((r) => {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    });
    request.catch(() => detailCache.delete(year));
    detailCache.set(year, request);
  }
  return detailCache.get(year);
}

function el(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

async function showPopup(rows, lngLat) {
  const p = data.points;
  const box = el("div", "");
  box.className = "popup";
  popup?.remove();
  const mine = new maplibregl.Popup({ maxWidth: "300px" }).setLngLat(lngLat).setDOMContent(box).addTo(map);
  popup = mine;
  let index = 0, request = 0;

  async function render() {
    const i = rows[index], turn = ++request;
    box.replaceChildren(el("p", "載入中…"));
    try {
      const d = (await loadDetail(p.year[i]))[p.id[i]];
      if (turn !== request) return;
      const date = `${d.date.slice(0, 4)}/${d.date.slice(4, 6)}/${d.date.slice(6)}`;
      const time = d.time.padStart(6, "0");
      box.replaceChildren(
        el("h2", p.a1[i] ? "涉違停死亡事故（A1）" : "涉違停受傷事故（A2）"),
        el("p", `${date} ${time.slice(0, 2)}:${time.slice(2, 4)}`),
        el("p", d.location),
        el("p", `死亡 ${p.deaths[i]} 人、受傷 ${p.injured[i]} 人`),
        el("p", `當事者：${d.vehicles.join("、")}`),
        el("p", `肇因標籤：${d.labels.join("、")}`),
        el("p", p.primary[i] ? "違停是主要肇因" : "違停不是主要肇因（僅某一方當事人被研判）"),
      );
      if (d.parked.length) box.append(el("p", `被研判該肇因者：${d.parked.join("、")}`));
    } catch {
      if (turn !== request) return;
      box.replaceChildren(el("p", "詳細資料載入失敗，請稍後再點一次。"));
    }
    if (rows.length > 1) {
      const nav = el("div", "");
      nav.className = "pager";
      const step = (name, delta) => {
        const button = el("button", name);
        button.type = "button";
        button.addEventListener("click", () => {
          index = (index + delta + rows.length) % rows.length;
          render();
        });
        return button;
      };
      nav.append(step("上一件", -1), el("span", `此處 ${index + 1}／${rows.length}`), step("下一件", 1));
      box.append(nav);
    }
    mine.setLngLat(lngLat); // 內容變高後重新決定彈窗方向，避免超出畫面
  }
  await render();
}

function addLayers() {
  const empty = { type: "FeatureCollection", features: [] };
  map.addSource("a2", { type: "geojson", data: empty });
  map.addSource("a1", { type: "geojson", data: empty });
  map.addLayer({
    id: "a2-heat", type: "heatmap", source: "a2", maxzoom: 12,
    paint: {
      "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 6, 6, 11, 18],
      "heatmap-intensity": ["interpolate", ["linear"], ["zoom"], 6, 0.06, 11, 0.6],
      "heatmap-color": ["interpolate", ["linear"], ["heatmap-density"],
        0, "rgba(255,200,80,0)", 0.15, "rgba(255,190,60,0.55)", 0.5, "#f08c1a", 1, "#a63603"],
      "heatmap-opacity": ["interpolate", ["linear"], ["zoom"], 10.5, 0.85, 12, 0],
    },
  });
  map.addLayer({
    id: "a2-point", type: "circle", source: "a2", minzoom: 10.5,
    paint: {
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 10.5, 2.5, 16, 7],
      "circle-color": "#e8710a",
      "circle-stroke-color": "#fff",
      "circle-stroke-width": 1,
    },
  });
  map.addLayer({
    id: "a1-point", type: "circle", source: "a1",
    paint: {
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 6, 3.5, 16, 10],
      "circle-color": "#c4001a",
      "circle-stroke-color": "#fff",
      "circle-stroke-width": 1.5,
    },
  });

  map.on("click", (e) => {
    const hits = map.queryRenderedFeatures(e.point, { layers: ["a1-point", "a2-point"] });
    if (!hits.length) return;
    const rows = [...new Set(hits.map((h) => h.properties.i))];
    showPopup(rows, hits[0].geometry.coordinates.slice());
  });
  for (const id of ["a1-point", "a2-point"]) {
    map.on("mouseenter", id, () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", id, () => { map.getCanvas().style.cursor = ""; });
  }
}

function describe() {
  $("meta").textContent = `網站資料產製日期：${data.generated.slice(0, 10)}`;
  $("unmapped").textContent = `有 ${fmt(data.unmapped)} 件事故的官方座標無效或為預設值（多個行政區共用同一點），計入件數但不畫在地圖上。`;
  $("sources").replaceChildren(...data.sources.map((s) => {
    const li = document.createElement("li");
    const a = el("a", `${s.year} 年資料`);
    a.href = s.dataset;
    a.target = "_blank";
    a.rel = "noopener";
    li.append(a, s.provided ? `（資料提供日期 ${s.provided}）` : "");
    return li;
  }));
  $("included").replaceChildren(...data.causes.include.map((c) => el("li", c)));
  $("excluded").replaceChildren(...data.causes.exclude.map((c) => el("li", c)));
}

function bind() {
  $("year").addEventListener("change", (e) => { state.year = Number(e.target.value); update(); });
  $("county").addEventListener("change", (e) => {
    state.county = Number(e.target.value);
    update();
    zoomTo(state.county);
  });
  for (const key of ["primary", "a1", "a2"]) {
    $(key).checked = state[key];
    $(key).addEventListener("change", (e) => { state[key] = e.target.checked; update(); });
  }
}

function setCollapsed(collapsed) {
  $("panel").classList.toggle("collapsed", collapsed);
  $("toggle").textContent = collapsed ? "展開篩選" : "收合";
  $("toggle").setAttribute("aria-expanded", String(!collapsed));
}

async function main() {
  $("toggle").addEventListener("click", () => setCollapsed(!$("panel").classList.contains("collapsed")));
  if (isMobile()) setCollapsed(true);

  map = new maplibregl.Map({
    container: "map",
    style: {
      version: 8,
      sources: {
        base: {
          type: "raster",
          tiles: ["https://wmts.nlsc.gov.tw/wmts/EMAP/default/GoogleMapsCompatible/{z}/{y}/{x}"],
          tileSize: 256,
          maxzoom: 19,
          attribution: "底圖 © 內政部國土測繪中心",
        },
      },
      layers: [{ id: "base", type: "raster", source: "base", paint: { "raster-saturation": -0.6 } }],
    },
    bounds: TAIWAN,
    dragRotate: false,
    pitchWithRotate: false,
  });
  map.touchZoomRotate.disableRotation();
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");

  const loaded = new Promise((resolve) => map.once("load", resolve));
  const response = await fetch("data/points.json", { cache: "no-cache" });
  if (!response.ok) throw new Error(`points.json ${response.status}`);
  data = await response.json();
  await loaded;

  readURL();
  addLayers();
  bind();
  describe();
  update();
  zoomTo(state.county, false);
}

main().catch((err) => {
  console.error(err);
  $("summary").textContent = "資料載入失敗，請重新整理頁面。";
});
