const API = "";
const state = { fields: [], field: null, drawnFeature: null, analysis: null, resultMap: null, resultLayer: null, fieldBase: null, resultBase: null, chart: null, cloudChart: null, activeLayer: "stress", selectedObservationDate: null, basemap: "street" };
const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, { headers: { "Content-Type": "application/json", ...(options.headers || {}) }, ...options });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try { const body = await response.json(); message = body.detail || message; } catch (_) { /* keep status */ }
    throw new Error(message);
  }
  if (response.status === 204) return null;
  return response.json();
}

function localDate(daysAgo = 0) {
  const d = new Date(); d.setDate(d.getDate() - daysAgo);
  const local = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

function setMessage(text, kind = "") {
  const node = $("global-message");
  node.textContent = text;
  node.className = `global-message ${kind}`;
  node.classList.remove("hidden");
}
function clearMessage() { $("global-message").classList.add("hidden"); }

function initFieldMap() {
  const map = L.map("field-map", { zoomControl: true }).setView([30.9, 75.85], 8);
  state.fieldBase = addBasemap(map, "street");
  const drawnItems = new L.FeatureGroup().addTo(map);
  const control = new L.Control.Draw({
    position: "topleft", draw: { polygon: { allowIntersection: false, showArea: true }, rectangle: true, polyline: false, circle: false, circlemarker: false, marker: false },
    edit: { featureGroup: drawnItems, edit: false, remove: true },
  });
  map.addControl(control);
  map.on(L.Draw.Event.CREATED, (event) => {
    drawnItems.clearLayers(); drawnItems.addLayer(event.layer);
    state.drawnFeature = event.layer.toGeoJSON(); state.field = null;
    $("field-select").value = ""; $("field-name").disabled = false; $("field-name").value ||= "My field";
    $("save-field").disabled = false; $("analyze").disabled = true;
    $("field-message").textContent = "Boundary drawn. Name it and save it to continue.";
  });
  map.on(L.Draw.Event.DELETED, () => {
    state.drawnFeature = null; $("save-field").disabled = true; $("field-message").textContent = "Boundary removed.";
  });
  state.fieldMap = map; state.drawnItems = drawnItems;
}

function addBasemap(map, style) {
  const imagery = style === "street" ? null : L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", { maxZoom: 19, attribution: "Tiles &copy; Esri", pane: "tilePane" });
  const base = style === "street" ? L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "&copy; OpenStreetMap contributors" }) : imagery;
  const layers = [base];
  if (style === "hybrid") {
    if (!map.getPane("hybridLabels")) { map.createPane("hybridLabels"); map.getPane("hybridLabels").style.zIndex = 650; }
    layers.push(L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", { maxZoom: 19, attribution: "Labels &copy; Esri", pane: "hybridLabels" }));
  }
  return L.layerGroup(layers).addTo(map);
}
function switchBasemap(map, key, style) {
  if (state[key]) state[key].remove();
  state[key] = addBasemap(map, style);
}

async function loadStatus() {
  try {
    const status = await api("/api/status");
    const node = $("connection");
    node.classList.toggle("connected", status.satellite_data_connected);
    node.classList.toggle("offline", !status.satellite_data_connected);
    $("connection-label").textContent = status.satellite_data_connected ? "Copernicus data configured" : "Copernicus setup needed";
    node.title = status.message;
  } catch (error) { $("connection-label").textContent = "Connection status unavailable"; $("connection").title = error.message; }
}

async function loadFields(selectedId = "") {
  state.fields = await api("/api/fields");
  const select = $("field-select");
  select.innerHTML = '<option value="">Draw a new field</option>' + state.fields.map(f => `<option value="${f.id}">${escapeHtml(f.name)} · ${Number(f.area_ha).toFixed(1)} ha</option>`).join("");
  select.value = selectedId ? String(selectedId) : "";
  renderFieldList();
  if (selectedId) chooseField(selectedId);
}

function chooseField(id) {
  const field = state.fields.find(item => String(item.id) === String(id));
  state.drawnItems.clearLayers(); state.drawnFeature = null; state.field = field || null;
  state.analysis = null; $("results-section").classList.add("hidden");
  $("field-message").textContent = "";
  $("save-field").disabled = true;
  if (field) {
    $("field-name").value = field.name; $("field-name").disabled = true; $("analyze").disabled = false;
    const layer = L.geoJSON(field.geojson, { style: { color: "#318156", weight: 3, fillOpacity: 0.12 } });
    state.drawnItems.addLayer(layer); state.fieldMap.fitBounds(layer.getBounds(), { padding: [25, 25], maxZoom: 15 });
  } else {
    $("field-name").disabled = false; $("field-name").value = "My field"; $("analyze").disabled = true;
    state.drawnItems.clearLayers(); state.fieldMap.setView([30.9, 75.85], 8);
  }
}

async function saveField() {
  if (!state.drawnFeature) return;
  try {
    const name = $("field-name").value.trim();
    const saved = await api("/api/fields", { method: "POST", body: JSON.stringify({ name, geojson: state.drawnFeature }) });
    $("field-message").textContent = `Saved “${saved.name}” (${Number(saved.area_ha).toFixed(2)} ha).`;
    await loadFields(saved.id);
    $("analyze").disabled = false;
    setTimeout(clearMessage, 2500);
  } catch (error) { $("field-message").textContent = error.message; $("field-message").classList.add("error"); }
}

async function findPlace() {
  const query = $("place-query").value.trim();
  if (query.length < 2) { $("field-message").textContent = "Enter a place name to search."; return; }
  $("find-place").disabled = true;
  try {
    const found = await api(`/api/geocode?q=${encodeURIComponent(query)}`);
    $("field-latitude").value = found.latitude.toFixed(6);
    $("field-longitude").value = found.longitude.toFixed(6);
    if (["", "My field"].includes($("field-name").value.trim())) $("field-name").value = query;
    $("field-message").textContent = `Found: ${found.name}`;
    $("field-message").classList.remove("error");
    state.fieldMap.setView([found.latitude, found.longitude], 14);
  } catch (error) { $("field-message").textContent = error.message; $("field-message").classList.add("error"); }
  finally { $("find-place").disabled = false; }
}

async function createLocationField() {
  const latitudeText = $("field-latitude").value.trim();
  const longitudeText = $("field-longitude").value.trim();
  const areaText = $("field-area").value.trim();
  const latitude = Number(latitudeText), longitude = Number(longitudeText), area_ha = Number(areaText);
  if (!latitudeText || !longitudeText || !areaText || !Number.isFinite(latitude) || !Number.isFinite(longitude) || !Number.isFinite(area_ha)) {
    $("field-message").textContent = "Enter valid latitude, longitude, and field area."; return;
  }
  const name = $("field-name").value.trim() || $("place-query").value.trim() || "Location field";
  $("create-location-field").disabled = true;
  try {
    const saved = await api("/api/fields/from-location", { method: "POST", body: JSON.stringify({ name, latitude, longitude, area_ha }) });
    $("field-message").textContent = `Created “${saved.name}” (${Number(saved.area_ha).toFixed(2)} ha).`;
    await loadFields(saved.id);
    $("analyze").disabled = false;
  } catch (error) { $("field-message").textContent = error.message; $("field-message").classList.add("error"); }
  finally { $("create-location-field").disabled = false; }
}

async function runAnalysis() {
  if (!state.field) return;
  const start = $("start-date").value; const end = $("end-date").value;
  if (!start || !end || start >= end) { setMessage("Choose a start date before the end date.", "error"); return; }
  $("analyze").disabled = true; setMessage("Searching the selected timeline and processing available field observations…", "loading");
  try {
    const payload = { field_id: state.field.id, start_date: start, end_date: end, cloud_limit: Number($("cloud-limit").value), threshold: Number($("threshold").value), baseline_years: Number($("baseline-years").value) };
    const response = await api("/api/analyze", { method: "POST", body: JSON.stringify(payload) });
    state.analysis = response;
    if (response.analysis_id) state.historyItems = undefined;
    clearMessage();
    if (!response.result.summary.image_count) { setMessage("No Sentinel‑2 scenes were found for this field and date window. Widen the dates or raise the cloud limit.", "error"); return; }
    renderAnalysis(response);
  } catch (error) { setMessage(error.message, "error"); }
  finally { $("analyze").disabled = !state.field; }
}

function renderAnalysis(response) {
  const result = response.result; const summary = result.summary;
  $("results-section").classList.remove("hidden");
  $("combined-assessment").classList.add("hidden");
  $("result-title").textContent = `${state.field.name} · screening results`;
  $("result-subtitle").textContent = `${result.start_date} through ${result.end_date} · ${summary.image_count} Sentinel‑2 scenes · compared with the prior ${summary.baseline_years}-year seasonal baseline`;
  const cards = [
    ["Mean NDVI", fmt(summary.mean_ndvi, 3), "B8 and B4 surface reflectance"],
    ["Mean NDRE", fmt(summary.mean_ndre, 3), "Red-edge vegetation signal"],
    ["Mean NDMI", fmt(summary.mean_ndmi, 3), "Vegetation moisture signal"],
    ["Potential stress", fmt(summary.stress_percent, 1, "%"), `${fmt(summary.stress_hectares, 2, " ha")} estimated area`],
    ["Valid-pixel coverage", fmt(summary.valid_pixel_percent, 1, "%"), "After cloud and shadow masking"],
    ["Historical scenes", summary.baseline_count ?? "—", `Threshold: ${Number(summary.threshold).toFixed(2)} NDVI`],
  ];
  $("metrics").innerHTML = cards.map(([label, value, foot]) => `<article class="metric"><div class="metric-label">${label}</div><div class="metric-value">${value}</div><div class="metric-foot">${foot}</div></article>`).join("");
  $("quality-warning").textContent = summary.quality_warning || "";
  $("quality-badge").textContent = summary.quality_warning ? "Review image quality" : "Image quality available";
  renderObservations(result.observations || []);
  $("data-metadata").textContent = `${summary.source_collection || "Copernicus Sentinel-2 Level-2A"} · ${(summary.platforms || ["Sentinel-2"]).join(", ")} · ${summary.spatial_resolution_m || 20} m analysis grid · Copernicus returns field-sized bands; stress analysis runs locally · Bands: ${(summary.bands_used || []).join(", ") || "legacy record"}`;
  const dateSelect = $("map-date-select");
  dateSelect.innerHTML = (result.observations || []).map(row => `<option value="${row.date}">${row.date}</option>`).join("");
  state.selectedObservationDate = result.observations?.[0]?.date || null;
  dateSelect.value = state.selectedObservationDate || "";
  dateSelect.disabled = !state.selectedObservationDate;
  renderWeather(result);
  $("check-date").min = result.start_date; $("check-date").max = result.end_date;
  $("check-date").value = state.selectedObservationDate || result.start_date;
  createResultMap(result);
  if (response.analysis_id) loadFieldChecks(response.analysis_id);
  $("results-section").scrollIntoView({ behavior: "smooth", block: "start" });
}

function createResultMap(result) {
  const boundaryGeo = state.field.geojson;
  const boundaryBounds = L.geoJSON(boundaryGeo).getBounds();
  const bounds = result.bounds || [[boundaryBounds.getSouth(), boundaryBounds.getWest()], [boundaryBounds.getNorth(), boundaryBounds.getEast()]];
  const center = result.center || [boundaryBounds.getCenter().lat, boundaryBounds.getCenter().lng];
  if (!state.resultMap) {
    state.resultMap = L.map("result-map", { zoomControl: true }).setView(center, 13);
    state.resultBase = addBasemap(state.resultMap, state.basemap);
  }
  if (state.resultLayer) state.resultLayer.remove();
  const layers = {};
  const boundary = L.geoJSON(boundaryGeo, { style: { color: "#26734d", weight: 2, fillOpacity: 0 } });
  layers.stress = result.stress_image ? L.imageOverlay(result.stress_image, bounds, { opacity: .86 }) : null;
  const selected = (result.observations || []).find(row => row.date === state.selectedObservationDate);
  const chosenUrl = selected?.map_urls?.[state.activeLayer] || (state.activeLayer === "ndvi" ? selected?.map_url || result.ndvi_image : result[`${state.activeLayer}_image`]);
  for (const index of ["ndvi", "ndre", "ndmi"]) {
    const url = index === state.activeLayer ? chosenUrl : null;
    layers[index] = url ? L.imageOverlay(url, bounds, { opacity: .88 }) : null;
  }
  state.resultLayer = L.layerGroup([boundary]);
  for (const [key, layer] of Object.entries(layers)) if (layer && key === state.activeLayer) state.resultLayer.addLayer(layer);
  state.resultLayer.addTo(state.resultMap);
  state.resultMap.fitBounds(boundaryBounds, { padding: [12, 12], maxZoom: 14 });
  renderMapLegend(state.activeLayer);
  setTimeout(() => state.resultMap.invalidateSize(), 40);
}

function renderMapLegend(layer) {
  const legend = $("map-legend");
  if (layer === "stress") {
    legend.innerHTML = `<span class="legend-item"><i class="legend-swatch stress-swatch"></i>Red: possible stress pixels (NDVI below baseline by the selected threshold)</span><span class="legend-note">No red means not flagged, or no valid comparison data.</span>`;
    return;
  }
  const details = {
    ndvi: "Lower NDVI: weaker vegetation greenness signal · Higher NDVI: stronger greenness signal",
    ndre: "Lower NDRE: weaker red-edge vegetation signal · Higher NDRE: stronger red-edge signal",
    ndmi: "Lower NDMI: lower vegetation moisture signal · Higher NDMI: higher moisture signal",
  }[layer];
  legend.innerHTML = `<div class="legend-gradient-group"><div class="legend-gradient" aria-hidden="true"></div><div class="legend-scale-labels"><span>−1 · Low</span><span>0</span><span>+1 · High</span></div></div><span class="legend-note">${details}. Transparent areas have no valid pixels.</span>`;
}

function renderObservations(observations) {
  if (state.chart) state.chart.destroy();
  if (state.cloudChart) state.cloudChart.destroy();
  const canvas = $("trend-chart");
  state.chart = new Chart(canvas, {
    type: "line",
    data: {
      labels: observations.map(item => item.date),
      datasets: [
        { label: "Mean NDVI", data: observations.map(item => item.mean_ndvi), borderColor: "#28734c", backgroundColor: "transparent", fill: false, borderWidth: 2.5, tension: .25, pointRadius: 1.5, pointHoverRadius: 5, pointBackgroundColor: "#28734c" },
        { label: "Mean NDRE", data: observations.map(item => item.mean_ndre ?? null), borderColor: "#286ca3", backgroundColor: "transparent", fill: false, borderWidth: 2.5, tension: .25, pointRadius: 1.5, pointHoverRadius: 5, pointBackgroundColor: "#286ca3" },
        { label: "Mean NDMI", data: observations.map(item => item.mean_ndmi ?? null), borderColor: "#81539c", backgroundColor: "transparent", fill: false, borderWidth: 2.5, tension: .25, pointRadius: 1.5, pointHoverRadius: 5, pointBackgroundColor: "#81539c" },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: true, position: "top", labels: { usePointStyle: true } },
        tooltip: { callbacks: { label: item => `${item.dataset.label}: ${Number(item.raw).toFixed(3)}` } },
      },
      scales: {
        y: { min: -1, max: 1, title: { display: true, text: "Vegetation index" }, grid: { color: "#edf0ed" }, ticks: { font: { size: 9 } } },
        x: { title: { display: true, text: "Acquisition date" }, grid: { display: false }, ticks: { maxTicksLimit: 8, font: { size: 9 } } },
      },
    },
  });
  state.cloudChart = new Chart($("cloud-chart"), {
    type: "line",
    data: { labels: observations.map(item => item.date), datasets: [{ label: "Cloud cover", data: observations.map(item => item.cloud_percent), borderColor: "#c77b24", backgroundColor: "rgba(199,123,36,.12)", fill: true, borderWidth: 2, tension: .2, pointRadius: 1.5, pointHoverRadius: 5, pointBackgroundColor: "#c77b24" }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: item => `Scene cloud cover: ${Number(item.raw).toFixed(1)}%` } },
      },
      scales: {
        y: { min: 0, max: 100, title: { display: true, text: "Cloud cover (%)" }, grid: { color: "#edf0ed" }, ticks: { font: { size: 9 }, callback: value => value + "%" } },
        x: { title: { display: true, text: "Acquisition date" }, grid: { display: false }, ticks: { maxTicksLimit: 8, font: { size: 9 } } },
      },
    },
  });
  $("observation-table").innerHTML = observations.length ? `<table><thead><tr><th>Date</th><th>NDVI</th><th>NDRE</th><th>NDMI</th><th>Cloud</th><th>Valid pixels</th><th>Scene</th></tr></thead><tbody>${observations.map(row => `<tr title="${escapeHtml(row.scene_id || "")}"><td>${row.date}</td><td>${fmt(row.mean_ndvi, 3)}</td><td>${fmt(row.mean_ndre, 3)}</td><td>${fmt(row.mean_ndmi, 3)}</td><td>${fmt(row.cloud_percent, 1, "%")}</td><td>${fmt(row.valid_pixel_percent, 1, "%")}</td><td>${escapeHtml(row.scene_id || "—")}</td></tr>`).join("")}</tbody></table>` : '<div class="empty-state">No usable observations in this date range.</div>';
}

function renderWeather(result) {
  const context = result.weather_context || {};
  $("weather-note").textContent = context.available ? `${context.source} · ${context.resolution_note} ${context.message}` : (context.message || "Regional weather data is unavailable.");
  const row = (result.observations || []).find(item => item.date === state.selectedObservationDate);
  const w = row?.weather;
  if (!w) { $("weather-details").innerHTML = '<p class="muted">No weather values for this acquisition date.</p>'; return; }
  const clues = w.possible_causes || [];
  $("weather-details").innerHTML = `<div class="weather-stat"><small>RAIN IN PRIOR 30 DAYS</small><b>${fmt(w.rainfall_30d_mm, 1, " mm")}</b></div><div class="weather-stat"><small>MEAN TEMPERATURE IN PRIOR 30 DAYS</small><b>${fmt(w.mean_temperature_30d_c, 1, " °C")}</b></div><div class="weather-clues">${clues.length ? clues.map(text => `<p>${escapeHtml(text)}</p>`).join("") : '<p>No simple low-rainfall or high-temperature flag was found for this date. Other causes are still possible.</p>'}</div>`;
}

async function loadFieldChecks(analysisId) {
  try {
    const checks = await api(`/api/analyses/${analysisId}/field-checks`);
    $("field-check-list").innerHTML = checks.length ? checks.map(c => `<article class="field-check-item"><strong>${escapeHtml(c.observed_date)} · ${escapeHtml(c.outcome.replaceAll("_", " "))}</strong><span>${escapeHtml(c.details?.crop_type || "Crop not recorded")} · ${escapeHtml(c.details?.growth_stage || "stage unknown")} · Possible cause reported: ${escapeHtml(c.suspected_cause)}${c.notes ? ` · ${escapeHtml(c.notes)}` : ""}</span>${c.assessment ? `<div class="assessment-result"><b>${escapeHtml(c.assessment.verdict)}</b><p>${escapeHtml(c.assessment.explanation)}</p><ul>${(c.assessment.evidence || []).map(e => `<li>${escapeHtml(e)}</li>`).join("")}</ul><small>${escapeHtml(c.assessment.limitation || "")}</small></div>` : ""}</article>`).join("") : '<p class="muted">No on-site reports recorded for this analysis yet.</p>';
  } catch (error) { $("field-check-list").textContent = error.message; }
}

async function saveFieldCheck(event) {
  event.preventDefault();
  const analysisId = state.analysis?.analysis_id;
  if (!analysisId) { setMessage("This analysis was not saved, so a field check cannot be attached.", "error"); return; }
  const button = $("save-check"); button.disabled = true;
  try {
    const response = await api(`/api/analyses/${analysisId}/field-checks`, { method: "POST", body: JSON.stringify({ observed_date: $("check-date").value, outcome: $("check-outcome").value, suspected_cause: $("check-cause").value, notes: $("check-notes").value, crop_presence: $("check-crop-present").value, crop_type: $("check-crop-type").value || "unknown", growth_stage: $("check-growth").value, leaf_condition: $("check-leaf").value, soil_moisture: $("check-soil").value, irrigation: $("check-irrigation").value, pest_signs: $("check-pest").value, disease_signs: $("check-disease").value, nutrient_signs: $("check-nutrient").value, waterlogging: $("check-waterlog").value, non_crop_mixed: $("check-noncrop").value }) });
    renderCombinedAssessment(response.assessment); await loadFieldChecks(analysisId); setMessage("On-site report saved and compared with this satellite analysis.", "success");
  } catch (error) { setMessage(error.message, "error"); }
  finally { button.disabled = false; }
}

function renderCombinedAssessment(a) {
  const root = $("combined-assessment"); if (!a) return;
  root.classList.remove("hidden");
  root.innerHTML = `<p class="eyebrow">RULE-BASED EVIDENCE SUMMARY</p><h3>${escapeHtml(a.verdict)}</h3><p>${escapeHtml(a.explanation)}</p><ul>${(a.evidence || []).map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul><small>${escapeHtml(a.limitation || "")}</small>`;
}

function setDownload(id, dataUrl, filename) {
  const link = $(id);
  if (dataUrl) { link.href = dataUrl; link.download = filename; link.classList.remove("hidden"); }
  else { link.classList.add("hidden"); }
}

function renderFieldList() {
  const root = $("fields-list");
  if (!state.fields.length) { root.innerHTML = emptyState("No saved fields yet", "Draw a field boundary on the Analyze page and save it here."); return; }
  root.innerHTML = state.fields.map(field => `<article class="field-item"><div class="item-head"><div><h3>${escapeHtml(field.name)}</h3><div class="item-meta">${Number(field.area_ha).toFixed(2)} hectares · saved ${field.created_at.slice(0, 10)}</div></div><span class="step-tag">FIELD</span></div><div class="item-actions"><button class="button button-secondary" data-use-field="${field.id}">Analyze this field</button><button class="button button-secondary" data-delete-field="${field.id}">Delete</button></div></article>`).join("");
}

async function renderHistory() {
  const root = $("history-list");
  try {
    if (!Array.isArray(state.historyItems)) state.historyItems = await api("/api/analyses");
    const items = state.historyItems;
    if (!items.length) { root.innerHTML = emptyState("No analyses saved", "Completed analyses will appear here with their charts and reports."); return; }
    const query = ($("history-query").value || "").trim().toLowerCase();
    const filtered = items.filter(item => `${item.field_name} ${item.start_date} ${item.end_date} ${item.created_at}`.toLowerCase().includes(query));
    if (!filtered.length) { root.innerHTML = emptyState("No matching analyses", "Try a different field name or date."); return; }
    root.innerHTML = filtered.map(item => {
      const s = item.summary;
      return `<article class="history-item"><div class="history-main"><h3>${escapeHtml(item.field_name)} <span class="muted">· ${item.end_date}</span></h3><p>Observation window ${item.start_date} to ${item.end_date} · saved ${item.created_at.slice(0, 10)} · ${s.image_count || 0} scenes</p><div class="history-metrics"><div class="history-metric"><small>MEAN NDVI</small><b>${fmt(s.mean_ndvi, 3)}</b></div><div class="history-metric"><small>MEAN NDRE</small><b>${fmt(s.mean_ndre, 3)}</b></div><div class="history-metric"><small>MEAN NDMI</small><b>${fmt(s.mean_ndmi, 3)}</b></div><div class="history-metric"><small>POTENTIAL STRESS</small><b>${fmt(s.stress_percent, 1, "%")}</b></div></div></div><div class="item-actions"><button class="button button-primary" data-open-analysis="${item.id}">Open saved result</button><button class="button button-secondary button-danger" data-delete-analysis="${item.id}">Delete</button></div></article>`;
    }).join("");
  } catch (error) { root.innerHTML = emptyState("Could not load history", escapeHtml(error.message)); }
}

async function loadDashboard() {
  try {
    const [fields, analyses] = await Promise.all([api("/api/fields"), api("/api/analyses")]);
    $("dashboard-content").innerHTML = `<article class="card dashboard-stat"><small>SAVED FIELDS</small><strong>${fields.length}</strong></article><article class="card dashboard-stat"><small>ARCHIVED ANALYSES</small><strong>${analyses.length}</strong></article><article class="card dashboard-stat"><small>RECENT FIELDS REVIEWED</small><strong>${new Set(analyses.slice(0, 10).map(a => a.field_name)).size}</strong></article><article class="card dashboard-recent"><h2>Recent screenings</h2>${analyses.slice(0, 5).map(a => `<button class="recent-row" data-dashboard-open="${a.id}"><b>${escapeHtml(a.field_name)}</b><span>${a.end_date} · ${a.summary.image_count || 0} scenes · possible stress ${fmt(a.summary.stress_percent, 1, "%")}</span></button>`).join("") || '<p class="muted">No saved analysis yet.</p>'}</article>`;
  } catch (e) { $("dashboard-content").innerHTML = emptyState("Dashboard unavailable", escapeHtml(e.message)); }
}

async function loadCompare() {
  try {
    if (!Array.isArray(state.historyItems)) state.historyItems = await api("/api/analyses");
    const options = state.historyItems.map(a => `<option value="${a.id}">${escapeHtml(a.field_name)} · ${a.start_date} to ${a.end_date}</option>`).join("");
    $("compare-a").innerHTML = options; $("compare-b").innerHTML = options;
    if (state.historyItems.length > 1) $("compare-b").selectedIndex = 1;
    renderCompare();
  } catch (e) { $("compare-output").textContent = e.message; }
}
function renderCompare() {
  const list = state.historyItems || []; const a = list.find(x => String(x.id) === $("compare-a").value); const b = list.find(x => String(x.id) === $("compare-b").value);
  if (!a || !b) { $("compare-output").innerHTML = '<p class="muted">Save at least two analyses to compare results.</p>'; return; }
  const metric = (key, digits=3, suffix="") => { const x=Number(a.summary[key]), y=Number(b.summary[key]); return `<tr><th>${key.replaceAll("_", " ")}</th><td>${Number.isFinite(x)?x.toFixed(digits)+suffix:"—"}</td><td>${Number.isFinite(y)?y.toFixed(digits)+suffix:"—"}</td><td>${Number.isFinite(x)&&Number.isFinite(y)?(y-x>0?"+":"")+(y-x).toFixed(digits)+suffix:"—"}</td></tr>`; };
  $("compare-output").innerHTML = `<div class="table-scroll"><table class="compare-table"><thead><tr><th>Measure</th><th>${escapeHtml(a.field_name)}<br>${a.start_date} to ${a.end_date}</th><th>${escapeHtml(b.field_name)}<br>${b.start_date} to ${b.end_date}</th><th>Change B − A</th></tr></thead><tbody>${metric("mean_ndvi")}${metric("mean_ndre")}${metric("mean_ndmi")}${metric("stress_percent",1,"%")}${metric("valid_pixel_percent",1,"%")}${metric("image_count",0)}</tbody></table></div><p class="muted">Compare similar crop types, growth stages, and seasons where possible. Different fields or dates can make values non-comparable.</p>`;
}

async function openSavedAnalysis(id) {
  try {
    const item = await api(`/api/analyses/${id}`);
    state.field = { id: item.field_id, name: item.field_name, area_ha: item.area_ha, geojson: item.field_geojson };
    state.analysis = { analysis_id: item.id, result: item.result };
    showPage("analyze");
    renderAnalysis(state.analysis);
    loadFieldChecks(item.id);
  } catch (error) { setMessage(error.message, "error"); }
}

function emptyState(title, description) { return `<div class="empty-state"><strong>${title}</strong>${description}</div>`; }
function fmt(value, decimals = 2, suffix = "") { return value === null || value === undefined || Number.isNaN(Number(value)) ? "—" : `${Number(value).toFixed(decimals)}${suffix}`; }
function escapeHtml(value) { return String(value).replace(/[&<>"']/g, char => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]); }

function showPage(page) {
  document.querySelectorAll(".nav-link").forEach(button => button.classList.toggle("active", button.dataset.page === page));
  document.querySelectorAll(".page").forEach(section => section.classList.toggle("active", section.id === `page-${page}`));
  if (page === "history") renderHistory();
  if (page === "fields") loadFields();
  if (page === "analyze") setTimeout(() => state.fieldMap.invalidateSize(), 40);
  if (page === "dashboard") loadDashboard();
  if (page === "compare") loadCompare();
}

document.querySelectorAll(".nav-link").forEach(button => button.addEventListener("click", () => showPage(button.dataset.page)));
$("field-select").addEventListener("change", event => chooseField(event.target.value));
$("save-field").addEventListener("click", saveField);
$("find-place").addEventListener("click", findPlace);
$("place-query").addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); findPlace(); } });
$("create-location-field").addEventListener("click", createLocationField);
$("analyze").addEventListener("click", runAnalysis);
$("cloud-limit").addEventListener("input", event => $("cloud-value").textContent = `${event.target.value}%`);
$("threshold").addEventListener("input", event => $("threshold-value").textContent = `${Number(event.target.value).toFixed(2)} NDVI`);
document.querySelectorAll(".layer-button").forEach(button => button.addEventListener("click", () => {
  state.activeLayer = button.dataset.layer;
  document.querySelectorAll(".layer-button").forEach(item => item.classList.toggle("active", item === button));
  if (state.analysis) createResultMap(state.analysis.result);
}));
$("map-date-select").addEventListener("change", event => {
  state.selectedObservationDate = event.target.value;
  if (state.analysis) { renderWeather(state.analysis.result); createResultMap(state.analysis.result); }
});
$("field-check-form").addEventListener("submit", saveFieldCheck);
$("field-basemap").addEventListener("change", event => switchBasemap(state.fieldMap, "fieldBase", event.target.value));
$("result-basemap").addEventListener("change", event => { state.basemap = event.target.value; if (state.resultMap) { switchBasemap(state.resultMap, "resultBase", state.basemap); if (state.resultLayer) state.resultLayer.bringToFront?.(); } });
$("compare-a").addEventListener("change", renderCompare); $("compare-b").addEventListener("change", renderCompare);
$("dashboard-content").addEventListener("click", event => { const btn = event.target.closest("[data-dashboard-open]"); if (btn) openSavedAnalysis(btn.dataset.dashboardOpen); });
const sidebarToggle = $("sidebar-toggle");
function setSidebarCollapsed(collapsed) {
  document.body.classList.toggle("sidebar-collapsed", collapsed);
  sidebarToggle.setAttribute("aria-expanded", String(!collapsed));
  sidebarToggle.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
  sidebarToggle.querySelector(".toggle-label").textContent = collapsed ? "Expand menu" : "Collapse menu";
  try { localStorage.setItem("fieldwatch-sidebar-collapsed", String(collapsed)); } catch (_) { /* storage is optional */ }
}
sidebarToggle.addEventListener("click", () => setSidebarCollapsed(!document.body.classList.contains("sidebar-collapsed")));
try { setSidebarCollapsed(localStorage.getItem("fieldwatch-sidebar-collapsed") === "true"); } catch (_) { setSidebarCollapsed(false); }
$("fields-list").addEventListener("click", async event => {
  const use = event.target.closest("[data-use-field]"); const remove = event.target.closest("[data-delete-field]");
  if (use) { await loadFields(use.dataset.useField); showPage("analyze"); }
  if (remove) {
    if (!confirm("Delete this saved field? Past analysis records will remain in history.")) return;
    try { await api(`/api/fields/${remove.dataset.deleteField}`, { method: "DELETE" }); await loadFields(); }
    catch (error) { setMessage(error.message, "error"); }
  }
});
$("history-query").addEventListener("input", () => renderHistory());
$("history-list").addEventListener("click", event => {
  const open = event.target.closest("[data-open-analysis]");
  const remove = event.target.closest("[data-delete-analysis]");
  if (open) openSavedAnalysis(open.dataset.openAnalysis);
  if (remove) {
    if (!confirm("Delete this archived analysis and its saved on-site reports? This cannot be undone.")) return;
    api(`/api/analyses/${remove.dataset.deleteAnalysis}`, { method: "DELETE" }).then(() => {
      state.historyItems = undefined;
      renderHistory();
      setMessage("Archived analysis deleted.", "success");
    }).catch(error => setMessage(error.message, "error"));
  }
});

$("start-date").value = localDate(50);
$("end-date").value = localDate(5);
initFieldMap();
loadStatus();
loadFields().catch(error => setMessage(error.message, "error"));
