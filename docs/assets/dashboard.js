// The routes map: Leaflet draws what src/dashboard.py wrote into the page (#map-data). No number
// is computed here: the netbacks, leads, gaps and traffic shares arrive ready to show.
(function () {
  "use strict";
  const el = document.getElementById("map");
  const source = document.getElementById("map-data");
  if (!el || !source || !window.L) {
    if (el) el.textContent = "The map library could not be loaded.";
    return;
  }
  const data = JSON.parse(source.textContent);
  const COLORS = { midwest: "#2c63a8", rotterdam: "#b8620f", japan: "#17876b" };

  // number and text formats
  const fmt = (x, digits = 0, sign = false) => {
    if (x === null || x === undefined || Number.isNaN(x)) return "n/a";
    const text = Math.abs(x).toLocaleString("en-GB", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    if (Number(x.toFixed(digits)) < 0) return "−" + text;
    return (sign && Number(x.toFixed(digits)) > 0 ? "+" : "") + text;
  };
  const esc = (s) => String(s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  const trafficColor = (t) => (!t ? "#9aa3ad" : t.share < 0.5 ? "#c0392b" : t.share < 0.9 ? "#d89614" : "#2f8f4e");

  // the basemap: Esri's light grey canvas, no key; countries below, capitals and cities above
  const map = L.map(el, { worldCopyJump: true, minZoom: 2, maxZoom: 9, zoomSnap: 0.5 });
  const esri = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/";
  L.tileLayer(esri + "World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}", {
    maxZoom: 16, attribution: 'Tiles &copy; <a href="https://www.esri.com">Esri</a> &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors',
  }).addTo(map);
  L.tileLayer(esri + "World_Light_Gray_Reference/MapServer/tile/{z}/{y}/{x}", { maxZoom: 16 }).addTo(map);
  map.fitBounds([[-45, -170], [68, 170]]);

  // oceans always, seas from zoom 3
  const label = (name, lat, lon, cls) => L.marker([lat, lon], { interactive: false, keyboard: false,
    icon: L.divIcon({ className: "sea-label " + cls, html: esc(name), iconSize: null }) });
  const oceans = [["North Atlantic Ocean", 31, -48], ["Indian Ocean", -18, 76], ["North Pacific Ocean", 24, -150],
                  ["North Pacific Ocean", 28, 165], ["South Atlantic Ocean", -24, -15]];
  const seas = [["Red Sea", 20.5, 38.3], ["Gulf of Aden", 12.4, 47.5], ["Arabian Sea", 15, 63], ["Gulf of Oman", 24.6, 58.8],
                ["Bay of Bengal", 14, 88], ["Andaman Sea", 10, 96.3], ["South China Sea", 13, 114], ["Mediterranean Sea", 34.5, 18],
                ["North Sea", 56, 3.2], ["Labrador Sea", 58, -54], ["Gulf of St. Lawrence", 48.4, -61.5], ["Caribbean Sea", 15, -75],
                ["Gulf of Mexico", 25.3, -90], ["Philippine Sea", 20, 131], ["East China Sea", 29.5, 126], ["Persian Gulf", 27, 51.5]];
  L.layerGroup(oceans.map(([n, la, lo]) => label(n, la, lo, "ocean"))).addTo(map);
  const seaLayer = L.layerGroup(seas.map(([n, la, lo]) => label(n, la, lo, "sea")));
  const showSeas = () => (map.getZoom() >= 3 ? seaLayer.addTo(map) : seaLayer.remove());
  map.on("zoomend", showSeas);
  showSeas();

  // the routes, with what a trader asks of each on hover (or tap)
  const tip = (p) => {
    const row = (k, v) => `<div class="row"><span class="k">${k}</span><span>${v}</span></div>`;
    let out = `<b>${esc(p.origin)} → ${esc(p.destination)}</b>`;
    out += row("Netback", `${fmt(p.netback, 0, true)} USD/t FOB`);
    out += row("Best destination", p.best ? "Yes" : `No (${esc(p.best_name)})`);
    out += p.best ? row("Lead over next-best", `${fmt(p.lead, 0, true)} USD/t`)
                  : row(`Gap to ${esc(p.best_name)}`, `${fmt(p.gap, 0, true)} USD/t`);
    out += row("Route", esc(p.variant) + (p.leg === "inland" ? " (inland leg, schematic)" : ""));
    if (p.leg === "rail") return out + row("Transit", `${fmt(p.days)} days by rail or truck (schematic line)`);
    out += row("Distance", `${fmt(p.distance_nm)} nm ${esc(p.port_from)} → ${esc(p.port_to)}`);
    out += row("Transit", `${fmt(p.sea_days, 1)} days at sea` + (p.land_days ? ` + ${fmt(p.land_days)} inland` : ""));
    out += row("Passages", p.passages.length ? p.passages.map(esc).join(", ") : "open sea");
    if (p.red_sea) out += row("Why the detour", `Bab el-Mandeb ${fmt(100 * p.red_sea.share)}% of 2019 (rule: under ${fmt(100 * data.threshold)}%)`);
    const traffic = Object.entries(p.traffic || {});
    if (traffic.length) {
      out += row("PortWatch vs 2019", traffic.map(([n, t]) => `${esc(n.replace(/ (Strait|Canal)$/, ""))} ${fmt(100 * t.share)}%`).join(", "));
    }
    return out;
  };
  const style = (p, hover) => ({
    color: COLORS[p.dest], opacity: p.best ? 0.95 : 0.55, weight: (p.best ? 3.6 : 1.8) + (hover ? 2 : 0),
    dashArray: p.schematic ? "6 6" : null,
  });
  const layers = data.routes.features.map((f) => {
    const p = f.properties;
    const layer = L.geoJSON(f, { style: () => style(p, false) });
    layer.bindTooltip(tip(p), { sticky: true, className: "route-tip", direction: "top", offset: [0, -6] });
    layer.on("mouseover", () => layer.setStyle(style(p, true)));
    layer.on("mouseout", () => layer.setStyle(style(p, false)));
    layer.on("click", (e) => L.popup({ className: "route-tip" }).setLatLng(e.latlng).setContent(tip(p)).openOn(map));
    layer.props = p;
    return layer;
  });
  layers.sort((a, b) => Number(a.props.best) - Number(b.props.best)); // best routes on top

  // passages coloured by their traffic, then the ports
  const marks = L.layerGroup();
  data.passages.forEach((x) => {
    const t = x.traffic;
    L.circleMarker([x.lat, x.lon], { radius: 6, color: "#fff", weight: 1.5, fillColor: trafficColor(t), fillOpacity: 1 })
      .bindTooltip(`<b>${esc(x.name)}</b><br>Container transits ${t ? fmt(100 * t.share) + "% of 2019" : "n/a"}` +
        (t ? `<br>PortWatch, week to ${esc(t.week_to)}` : "") +
        (x.name === "Bab el-Mandeb Strait" ? `<br>Cape rule below ${fmt(100 * data.threshold)}%` : "") +
        (x.name === "Strait of Hormuz" ? "<br>Not crossed: Khor Fakkan loads outside the strait" : ""), { className: "route-tip" })
      .addTo(marks);
    L.tooltip({ permanent: true, direction: "right", className: "passage-label", offset: [6, 0], interactive: false })
      .setLatLng([x.lat, x.lon]).setContent(esc(x.name)).addTo(marks);
  });
  data.ports.forEach((p) => {
    const origin = p.kind === "origin";
    L.circleMarker([p.lat, p.lon], {
      radius: origin ? 6 : p.kind === "port" ? 4 : 7, color: origin ? "#13233a" : COLORS[p.dest], weight: 2,
      fillColor: origin ? "#fff" : COLORS[p.dest], fillOpacity: 1,
    }).bindTooltip(origin ? `<b>${esc(p.name)}</b>, ${esc(p.port)}<br>Best destination today: ${esc(p.best)}`
      : p.kind === "port" ? `<b>${esc(p.name)}</b><br>US entry port, then barge or rail to the Midwest` : `<b>${esc(p.name)}</b>`,
      { className: "route-tip" }).addTo(marks);
    if (p.kind !== "port") {
      L.tooltip({ permanent: true, direction: "left", className: "place-label", offset: [-8, 0], interactive: false })
        .setLatLng([p.lat, p.lon]).setContent(esc(p.name)).addTo(marks);
    }
  });

  // filters: destinations, one origin, best destinations only
  const destBoxes = Array.from(document.querySelectorAll(".filters input[data-dest]"));
  const originSel = document.getElementById("origin-filter");
  const bestOnly = document.getElementById("best-only");
  const apply = () => {
    const dests = destBoxes.filter((b) => b.checked).map((b) => b.dataset.dest);
    layers.forEach((layer) => {
      const p = layer.props;
      const show = dests.includes(p.dest) && (!originSel.value || originSel.value === p.o) && (!bestOnly.checked || p.best);
      if (show) layer.addTo(map); else layer.remove();
    });
    marks.addTo(map);
  };
  destBoxes.forEach((b) => b.addEventListener("change", apply));
  originSel.addEventListener("change", apply);
  bestOnly.addEventListener("change", apply);
  apply();
})();
