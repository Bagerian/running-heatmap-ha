"""Custom grouped layer panel (replaces Folium's default LayerControl).

The default control renders all layers as a flat radio list. With 10+ tile
layers grouped into ~5 categories, a flat list gets hard to scan. This
panel puts them in dropdowns, on a card in the style of the Settings page. The
legend and the filter use the same card (`.map-card`).
"""

from __future__ import annotations

import json
from itertools import groupby

from heatmap.basemaps import available_basemaps

# (group, display_name, subdir, legend_id, visible_by_default)
# Single source of truth for the layer list. render.py consumes the (display,
# subdir, visible) triple to create TileLayers; this module emits the panel
# HTML + JS using all five fields.
LAYERS: list[tuple[str, str, str, str, bool]] = [
    ("Frequency", "Top routes", "count", "legend-frequency", False),
    ("Frequency", "All routes", "count_log", "legend-frequency-log", True),
    ("Time", "Recency", "recency", "legend-recency", False),
    ("Time", "Freshness 3 mo", "freshness_3mo", "legend-freshness-3mo", False),
    ("Time", "Freshness 12 mo", "freshness", "legend-freshness", False),
    ("Time", "Freshness 36 mo", "freshness_36mo", "legend-freshness-36mo", False),
]

# (canonical activity type, display label, route colour)
ROUTE_TYPES = [
    ("Run", "Runs", "#db2777"),
    ("Trail Run", "Trail runs", "#16a34a"),
    ("Hike", "Hikes", "#ea580c"),
]


_PANEL_CSS = """
<style>
  /* The cards on the map, in the style of the Settings page. */
  .map-card {
    position: fixed; z-index: 9999; box-sizing: border-box; width: 270px;
    background: #1b1b1b; color: #eee; padding: 14px 16px;
    border: 1px solid #2a2a2a; border-radius: 14px;
    box-shadow: 0 4px 16px rgba(0,0,0,0.45);
    font: 13px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  }
  .map-card *, .map-card *::before { box-sizing: border-box; }
  .map-card h2 { margin: 0 0 8px; font: inherit; font-size: 15px; font-weight: 700; color: #eee; }
  .map-card label { margin: 0; font-weight: 600; color: #eee; cursor: pointer; }
  .map-card .field {
    display: flex; align-items: center; gap: 12px;
    padding: 9px 0; border-top: 1px solid #2a2a2a;
  }
  .map-card .field > :first-child { flex: 1; min-width: 0; }
  .map-card .field:last-child { padding-bottom: 0; }
  .map-card .help { color: #9a9a9a; font-size: 12px; }
  .map-card select {
    width: 150px; height: auto; margin: 0; padding: 5px 8px; font: inherit; color: #eee;
    background: #262626; border: 1px solid #3a3a3a; border-radius: 6px;
    color-scheme: dark; cursor: pointer;
  }
  .map-card input[type=checkbox] { width: 17px; height: 17px; margin: 0; accent-color: #ffb14b; cursor: pointer; }
  .map-card :focus-visible { outline: 2px solid #ffb14b; outline-offset: 1px; }
  #layer-panel { top: 10px; right: 10px; max-height: calc(100% - 20px); overflow-y: auto; }
  #layer-panel .mode-toggle {
    display: grid; grid-template-columns: 1fr 1fr; gap: 3px;
    padding: 3px; border-radius: 8px; background: #262626; border: 1px solid #3a3a3a;
  }
  #layer-panel .mode-toggle label { position: relative; }
  #layer-panel .mode-toggle input { position: absolute; opacity: 0; pointer-events: none; }
  #layer-panel .mode-toggle span { display: block; padding: 4px 8px; border-radius: 6px; text-align: center; color: #9a9a9a; }
  #layer-panel .mode-toggle input:checked + span { background: #ffb14b; color: #111; }
  #layer-panel .mode-toggle input:focus-visible + span { outline: 2px solid #ffb14b; outline-offset: 2px; }
  #layer-panel .route-type { display: flex; align-items: center; gap: 9px; }
  #layer-panel .route-swatch { width: 10px; height: 10px; border-radius: 50%; flex: 0 0 10px; }
  #view-updated-at { margin: 7px 0 9px; }
  #route-status { padding: 9px 0 0; border-top: 1px solid #2a2a2a; }
  @media (max-width: 700px) {
    #layer-panel, #stats-panel { left: 10px; right: 10px; width: auto; }
  }
  .route-tooltip.leaflet-tooltip {
    background: rgba(15,15,15,0.94); color: #eee;
    border: 1px solid rgba(255,255,255,0.14); border-radius: 7px;
    box-shadow: 0 2px 8px rgba(0,0,0,0.55); padding: 7px 9px;
  }
  .route-tooltip.leaflet-tooltip:before { display: none; }
  .route-open { margin-top: 8px; font: inherit; font-weight: 600; color: #111; background: #ffb14b; border: 0; border-radius: 6px; padding: 4px 12px; cursor: pointer; }
  .route-popup .leaflet-popup-content-wrapper,
  .route-popup .leaflet-popup-tip {
    background: rgba(15,15,15,0.96); color: #eee;
  }
  .route-popup .leaflet-popup-content { margin: 11px 13px; }
  .route-detail-title { font-weight: 700; margin-bottom: 3px; }
  .route-detail-meta { color: #bbb; line-height: 1.5; }
</style>
"""


def _select(name: str, label: str, options: str, css_class: str = "") -> str:
    """One row with a dropdown."""
    return (
        f'<div class="field {css_class}"><label for="panel-{name}">{label}</label>'
        f'<select id="panel-{name}" name="{name}">{options}</select></div>'
    )


def _option(value: str, label: str, selected: bool) -> str:  # noqa: FBT001
    return f'<option value="{value}"{" selected" if selected else ""}>{label}</option>'


def _panel_html(profiles: list[str], default_profile: str) -> str:
    rows = [
        "<h2>View</h2>",
        '<div class="mode-toggle">',
        '<label><input type="radio" name="map-mode" value="routes" checked><span>Routes</span></label>',
        '<label><input type="radio" name="map-mode" value="heatmap"><span>Heatmap</span></label>',
        "</div>",
        '<div id="view-updated-at" class="help">Updated —</div>',
    ]

    # Hidden if there is only one profile, no point cluttering the UI
    if len(profiles) > 1:
        options = "".join(_option(p, p.replace("_", " ").capitalize(), p == default_profile) for p in profiles)
        rows.append(_select("profile", "Activities", options, "heatmap-only"))

    options = ""
    for group, layers in groupby(LAYERS, key=lambda layer: layer[0]):
        inner = "".join(_option(subdir, display, visible) for _, display, subdir, _, visible in layers)
        options += f'<optgroup label="{group}">{inner}</optgroup>'
    rows.append(_select("heatmap-layer", "Show", options, "heatmap-only"))

    options = "".join(_option(b.key, b.label, i == 0) for i, b in enumerate(available_basemaps()))
    rows.append(_select("basemap", "Background", options))

    for activity_type, label, colour in ROUTE_TYPES:
        rows.append(
            f'<label class="field routes-only"><span class="route-type">'
            f'<span class="route-swatch" style="background:{colour}"></span>{label}</span>'
            f'<input type="checkbox" name="route-type" value="{activity_type}" checked></label>'
        )
    rows.append('<div id="route-status" class="help routes-only">Loading activities…</div>')
    return '<div id="layer-panel" class="map-card">\n' + "\n".join(rows) + "\n</div>"


def _layer_meta_json() -> str:
    """Subdir → {legendId} so the JS can also swap the legend section."""
    return json.dumps({subdir: {"legend": legend_id} for _, _, subdir, legend_id, _ in LAYERS})


def _basemap_meta_json() -> str:
    """Key → url_match substring so the JS can locate each TileLayer."""
    return json.dumps({b.key: b.url_match for b in available_basemaps()})


def _route_type_meta_json() -> str:
    """Canonical activity type → route colour."""
    return json.dumps({activity_type: {"colour": colour} for activity_type, _, colour in ROUTE_TYPES})


_PANEL_JS_TMPL = """
<script>
(function() {
  var LAYER_META = __LAYER_META__;
  var BASEMAP_META = __BASEMAP_META__;
  var ROUTE_TYPE_META = __ROUTE_TYPE_META__;
  var HEATMAP_UPDATED_AT = __HEATMAP_UPDATED_AT__;

  function findMap() {
    for (var k in window) {
      try { if (window[k] instanceof L.Map) return window[k]; } catch(e) {}
    }
    return null;
  }

  function indexHeatmapLayers() {
    // Two-level: { profile: { layer: TileLayer } }.
    // URL template at build time is `tiles/<profile>/<layer>/{z}/{x}/{y}.png`.
    var by = {};
    for (var k in window) {
      var v;
      try { v = window[k]; } catch (e) { continue; }
      if (!v || !(v instanceof L.TileLayer) || !v._url) continue;
      var m = v._url.match(/^tiles\\/([^/]+)\\/([^/]+)\\//);
      if (m) {
        var p = m[1], l = m[2];
        by[p] = by[p] || {};
        by[p][l] = v;
      }
    }
    return by;
  }

  function indexBasemaps() {
    var byName = {};
    for (var k in window) {
      var v;
      try { v = window[k]; } catch (e) { continue; }
      if (!v || !(v instanceof L.TileLayer) || !v._url) continue;
      var url = v._url;
      Object.keys(BASEMAP_META).forEach(function(key) {
        if (url.indexOf(BASEMAP_META[key]) >= 0) byName[key] = v;
      });
    }
    return byName;
  }

  function hideAllHeatmap(mapObj, byProfile) {
    Object.keys(byProfile).forEach(function(p) {
      Object.keys(byProfile[p]).forEach(function(l) {
        if (mapObj.hasLayer(byProfile[p][l])) mapObj.removeLayer(byProfile[p][l]);
      });
    });
  }

  function showHeatmap(mapObj, byProfile, profile, layer) {
    hideAllHeatmap(mapObj, byProfile);
    if (byProfile[profile] && byProfile[profile][layer]) {
      byProfile[profile][layer].addTo(mapObj);
    }
  }

  function showLegend(name) {
    Object.keys(LAYER_META).forEach(function(k) {
      var id = LAYER_META[k].legend;
      var el = document.getElementById(id);
      if (el) el.style.display = (k === name) ? "block" : "none";
    });
  }

  function setup() {
    var mapObj = findMap();
    if (!mapObj) { setTimeout(setup, 100); return; }
    var layersByProfile = indexHeatmapLayers();
    var basemaps = indexBasemaps();
    var routeRenderer = L.canvas({padding: 0.5, tolerance: 6});
    var routeGlowGroup = L.layerGroup();
    var routeGroup = L.layerGroup();
    var highlightGroup = L.layerGroup();
    var routeRecords = [];
    var routesPromise = null;
    var presentTypes = null;
    var routeFiltersInitialized = false;
    var routesUpdatedAt = null;
    var selectedRoute = null;
    var hoveredRoute = null;
    var heatmapMaxZoom = mapObj.getMaxZoom();
    var routesMaxZoom = heatmapMaxZoom + 1;

    var modeInput = document.querySelector('input[name="map-mode"]:checked');
    var activeMode = modeInput ? modeInput.value : "routes";
    var profileInput = document.querySelector('select[name="profile"]');
    var activeProfile = profileInput ? profileInput.value
                                     : Object.keys(layersByProfile)[0];

    var layerInput = document.querySelector('select[name="heatmap-layer"]');
    var activeLayer = layerInput ? layerInput.value : "count_log";

    function updateLastUpdated() {
      var element = document.getElementById("view-updated-at");
      if (!element) return;
      var value = activeMode === "routes" ? routesUpdatedAt : HEATMAP_UPDATED_AT[activeProfile];
      if (!value) {
        element.textContent = "Updated —";
        element.removeAttribute("title");
        return;
      }
      var updated = new Date(value);
      var ageMinutes = Math.max(0, Math.floor((Date.now() - updated.getTime()) / 60000));
      var age;
      if (ageMinutes < 1) age = "just now";
      else if (ageMinutes < 60) age = ageMinutes + " min ago";
      else if (ageMinutes < 1440) age = Math.floor(ageMinutes / 60) + " h ago";
      else age = Math.floor(ageMinutes / 1440) + " d ago";
      element.textContent = "Updated " + age;
      element.title = updated.toLocaleString();
    }

    function routeStyle(activityType) {
      var zoom = mapObj.getZoom();
      var weight = zoom <= 3 ? 8.0 : zoom <= 5 ? 4.0 : zoom <= 8 ? 2.5 : zoom <= 11 ? 1.7 : zoom <= 14 ? 1.8 : zoom <= 16 ? 2.4 : 3.2;
      var opacity = zoom <= 3 ? 1.0 : zoom <= 5 ? 0.90 : zoom <= 8 ? 0.70 : zoom <= 11 ? 0.55 : zoom <= 14 ? 0.55 : zoom <= 16 ? 0.62 : 0.70;
      return {
        color: ROUTE_TYPE_META[activityType].colour,
        weight: weight,
        opacity: opacity,
        lineCap: "round",
        lineJoin: "round",
        interactive: true,
        bubblingMouseEvents: false,
        renderer: routeRenderer
      };
    }

    function routeGlowStyle(activityType) {
      var zoom = mapObj.getZoom();
      return {
        color: ROUTE_TYPE_META[activityType].colour,
        weight: zoom <= 3 ? 24 : zoom <= 5 ? 14 : zoom <= 8 ? 8 : 1,
        opacity: zoom <= 3 ? 0.28 : zoom <= 5 ? 0.22 : zoom <= 8 ? 0.15 : 0,
        lineCap: "round",
        lineJoin: "round",
        interactive: false,
        renderer: routeRenderer
      };
    }

    function clearRouteHighlight() {
      if (mapObj.hasLayer(highlightGroup)) mapObj.removeLayer(highlightGroup);
      highlightGroup.clearLayers();
    }

    function showRouteHighlight(record) {
      clearRouteHighlight();
      if (!record || activeMode !== "routes") return;
      var activity = record.activity;
      var style = routeStyle(activity.type);
      L.polyline(activity.points, {
        color: "#fff", weight: style.weight + 6, opacity: 0.60,
        lineCap: "round", lineJoin: "round", interactive: false
      }).addTo(highlightGroup);
      L.polyline(activity.points, {
        color: style.color, weight: style.weight + 2.5, opacity: 1,
        lineCap: "round", lineJoin: "round", interactive: false
      }).addTo(highlightGroup);

      highlightGroup.addTo(mapObj);
    }

    function focusRoute(record) {
      var bounds = record.layer.getBounds();
      if (!bounds.isValid()) return;
      var fitZoom = mapObj.getBoundsZoom(bounds, false, L.point(80, 80));
      var targetZoom = Math.max(mapObj.getMinZoom(), Math.min(routesMaxZoom, fitZoom));
      mapObj.setView(bounds.getCenter(), targetZoom, {animate: true});
    }

    function selectRoute(record) {
      selectedRoute = record;
      updateRouteStyles();
      focusRoute(record);
    }

    function clearRouteSelection() {
      if (!selectedRoute) return;
      selectedRoute = null;
      updateRouteStyles();
    }

    function escapeHtml(value) {
      return String(value).replace(/[&<>"']/g, function(character) {
        return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[character];
      });
    }

    function formatDate(days) {
      return new Date(Date.UTC(1970, 0, 1) + days * 86400000).toISOString().slice(0, 10);
    }

    function formatDuration(seconds) {
      if (!seconds) return "—";
      var totalMinutes = Math.round(seconds / 60);
      var hours = Math.floor(totalMinutes / 60);
      var minutes = totalMinutes % 60;
      return hours ? hours + " h " + minutes + " min" : minutes + " min";
    }

    function formatPace(activity) {
      if (!activity.distance_m || !activity.moving_time_s) return "—";
      var totalSeconds = Math.round(activity.moving_time_s / (activity.distance_m / 1000));
      var minutes = Math.floor(totalSeconds / 60);
      return minutes + ":" + String(totalSeconds % 60).padStart(2, "0") + " /km";
    }

    function activityDetails(activity) {
      var title = activity.label.replace(/^\\d{4}-\\d{2}-\\d{2}\\s+/, "");
      var distance = activity.distance_m ? (activity.distance_m / 1000).toFixed(1) + " km" : "—";
      var elevation = activity.elevation_gain_m == null ? "—" : Math.round(activity.elevation_gain_m) + " m";
      return '<div class="route-detail-title">' + escapeHtml(title) + '</div>' +
        '<div class="route-detail-meta">' + escapeHtml(activity.type) + ' · ' + formatDate(activity.date_days) + '<br>' +
        distance + ' · ' + formatDuration(activity.moving_time_s) + ' · ' + formatPace(activity) +
        '<br>Elevation ' + elevation + '</div>';
    }

    function setRouteStatus(message) {
      var status = document.getElementById("route-status");
      if (status) status.textContent = message;
    }

    function loadRoutes() {
      if (routesPromise) return routesPromise;
      setRouteStatus("Loading activities…");
      routesPromise = fetch("routes.json")
        .then(function(response) {
          if (!response.ok) throw new Error("HTTP " + response.status);
          return response.json();
        })
        .then(function(payload) {
          routesUpdatedAt = payload.generated_at || null;
          updateLastUpdated();
          var loaded = 0;
          payload.activities.forEach(function(activity) {
            if (!ROUTE_TYPE_META[activity.type] || !activity.points || activity.points.length < 2) return;
            var record = {activity: activity, layer: null, glowLayer: null};
            var layer = L.polyline(activity.points, routeStyle(activity.type));
            record.layer = layer;
            record.glowLayer = L.polyline(activity.points, routeGlowStyle(activity.type));
            layer.bindTooltip(activityDetails(activity), {sticky: true, direction: "top", className: "route-tooltip"});
            layer.on("mouseover", function() {
              hoveredRoute = record;
              showRouteHighlight(record);
            });
            layer.on("mouseout", function() {
              hoveredRoute = null;
              if (selectedRoute) showRouteHighlight(selectedRoute);
              else clearRouteHighlight();
            });
            layer.on("click", function(event) {
              mapObj.closePopup();
              selectRoute(record);
              L.popup({className: "route-popup", maxWidth: 280, autoPan: false})
                .setLatLng(event.latlng)
                .setContent(activityDetails(activity) +
                  '<button class="route-open" data-id="' + escapeHtml(activity.id) + '">Details</button>')
                .openOn(mapObj);
            });
            routeRecords.push(record);
            loaded += 1;
          });
          presentTypes = {};
          routeRecords.forEach(function(record) { presentTypes[record.activity.type] = true; });
          setModeUI();
          setRouteStatus(loaded + " activities loaded");
          return routeRecords;
        })
        .catch(function(error) {
          setRouteStatus("Routes unavailable. Press Update now.");
          throw error;
        });
      return routesPromise;
    }

    function hideRoutes() {
      if (mapObj.hasLayer(routeGlowGroup)) mapObj.removeLayer(routeGlowGroup);
      if (mapObj.hasLayer(routeGroup)) mapObj.removeLayer(routeGroup);
      hoveredRoute = null;
      clearRouteHighlight();
    }

    function enabledRouteTypes() {
      var enabled = {};
      document.querySelectorAll('input[name="route-type"]:checked').forEach(function(input) {
        enabled[input.value] = true;
      });
      return enabled;
    }

    function routeStatsActivities() {
      var enabled = enabledRouteTypes();
      return routeRecords
        .filter(function(record) { return enabled[record.activity.type]; })
        .map(function(record) {
          var activity = record.activity;
          return {d: activity.date_days, km: activity.distance_m || 0, s: activity.moving_time_s || 0,
                  el: activity.elevation_gain_m || 0};
        });
    }

    function syncRouteStats(resetRanges) {
      if (window.__statsPanelSetRouteActivities__) {
        window.__statsPanelSetRouteActivities__(routeStatsActivities(), resetRanges);
      }
    }

    function applyRouteFilters() {
      if (activeMode !== "routes") return;
      var enabled = enabledRouteTypes();
      var filters = window.__statsPanelGetFilters__ ? window.__statsPanelGetFilters__() : null;
      routeGlowGroup.clearLayers();
      routeGroup.clearLayers();
      var visible = 0;
      var visibleRecords = [];
      routeRecords.forEach(function(record) {
        var activity = record.activity;
        var distance = activity.distance_m || 0;
        if (!enabled[activity.type]) return;
        if (filters && (activity.date_days < filters.date_min_days || activity.date_days > filters.date_max_days)) return;
        if (filters && (distance < filters.distance_min_m || distance > filters.distance_max_m)) return;
        visibleRecords.push(record);
        visible += 1;
      });
      visibleRecords.forEach(function(record) { routeGlowGroup.addLayer(record.glowLayer); });
      visibleRecords.forEach(function(record) { routeGroup.addLayer(record.layer); });
      if (!mapObj.hasLayer(routeGlowGroup)) routeGlowGroup.addTo(mapObj);
      if (!mapObj.hasLayer(routeGroup)) routeGroup.addTo(mapObj);
      setRouteStatus(visible + " of " + routeRecords.length + " activities visible");
      if (hoveredRoute && !routeGroup.hasLayer(hoveredRoute.layer)) hoveredRoute = null;
      if (selectedRoute && !routeGroup.hasLayer(selectedRoute.layer)) {
        clearRouteSelection();
        mapObj.closePopup();
      }
      else updateRouteStyles();
    }

    function showRoutes() {
      applyRouteFilters();
    }

    function updateRouteStyles() {
      routeRecords.forEach(function(record) {
        var glowStyle = routeGlowStyle(record.activity.type);
        var style = routeStyle(record.activity.type);
        if (selectedRoute && record !== selectedRoute) {
          glowStyle.opacity *= 0.2;
          style.opacity *= 0.2;
        }
        record.glowLayer.setStyle(glowStyle);
        record.layer.setStyle(style);
      });
      if (hoveredRoute || selectedRoute) showRouteHighlight(hoveredRoute || selectedRoute);
    }

    function setModeUI() {
      document.querySelectorAll(".heatmap-only").forEach(function(el) {
        el.style.display = activeMode === "heatmap" ? "" : "none";
      });
      document.querySelectorAll(".routes-only").forEach(function(el) {
        el.style.display = activeMode === "routes" ? "" : "none";
      });
      // Only list the types there are activities of.
      document.querySelectorAll('input[name="route-type"]').forEach(function(input) {
        if (presentTypes && !presentTypes[input.value]) input.closest("label").style.display = "none";
      });
      var legend = document.getElementById("heatmap-legend");
      if (legend) legend.style.display = activeMode === "heatmap" ? "" : "none";
      var stats = document.getElementById("stats-panel");
      if (stats) stats.style.display = "";
      updateLastUpdated();
    }

    function applyActive() {
      setModeUI();
      if (activeMode === "heatmap") {
        mapObj.setMaxZoom(heatmapMaxZoom);
        if (mapObj.getZoom() > heatmapMaxZoom) mapObj.setZoom(heatmapMaxZoom);
        mapObj.closePopup();
        hideRoutes();
        routeFiltersInitialized = false;
        showHeatmap(mapObj, layersByProfile, activeProfile, activeLayer);
        showLegend(activeLayer);
        if (window.__statsPanelSetProfile__) window.__statsPanelSetProfile__(activeProfile);
      } else {
        mapObj.setMaxZoom(routesMaxZoom);
        hideAllHeatmap(mapObj, layersByProfile);
        showLegend(null);
        loadRoutes().then(function() {
          if (activeMode === "routes") {
            syncRouteStats(!routeFiltersInitialized);
            routeFiltersInitialized = true;
            showRoutes();
          }
        }).catch(function() {});
      }
    }

    applyActive();

    document.querySelectorAll('input[name="map-mode"]').forEach(function(input) {
      input.addEventListener('change', function() {
        activeMode = input.value;
        applyActive();
      });
    });

    document.querySelectorAll('select[name="heatmap-layer"]').forEach(function(input) {
      input.addEventListener('change', function() {
        activeLayer = input.value;
        applyActive();
      });
    });
    document.querySelectorAll('select[name="profile"]').forEach(function(input) {
      input.addEventListener('change', function() {
        activeProfile = input.value;
        applyActive();
      });
    });
    document.querySelectorAll('input[name="route-type"]').forEach(function(input) {
      input.addEventListener('change', function() {
        if (activeMode === "routes") {
          syncRouteStats(false);
          showRoutes();
        }
      });
    });
    // "Details" in a route's popup: the app around the map opens the activity.
    document.addEventListener("click", function(event) {
      var button = event.target.closest && event.target.closest(".route-open");
      if (!button || window.parent === window) return;
      window.parent.postMessage({type: "open-activity", id: button.dataset.id}, location.origin);
    });

    mapObj.on("click", function() {
      mapObj.closePopup();
      clearRouteSelection();
    });
    window.addEventListener("activityfilterschange", function() {
      if (activeMode === "routes") applyRouteFilters();
    });
    mapObj.on("zoomend", function() {
      if (activeMode === "routes") updateRouteStyles();
    });
    mapObj.on("popupclose", function() {
      clearRouteSelection();
    });
    setInterval(updateLastUpdated, 60000);

    // Basemap dropdown — show one, hide the others. Layers must sit below the
    // heatmap tiles; setZIndex keeps the chosen basemap behind.
    function setBasemap(name) {
      Object.keys(basemaps).forEach(function(k) {
        if (mapObj.hasLayer(basemaps[k])) mapObj.removeLayer(basemaps[k]);
      });
      if (basemaps[name]) {
        basemaps[name].addTo(mapObj);
        if (basemaps[name].setZIndex) basemaps[name].setZIndex(0);
      }
    }
    var bInit = document.querySelector('select[name="basemap"]');
    if (bInit) setBasemap(bInit.value);
    document.querySelectorAll('select[name="basemap"]').forEach(function(input) {
      input.addEventListener('change', function() { setBasemap(input.value); });
    });
  }

  document.addEventListener("DOMContentLoaded", setup);
})();
</script>
"""


def build_layer_panel_html(
    profiles: list[str],
    default_profile: str,
    heatmap_updated_at: dict[str, str] | None = None,
) -> str:
    js = _PANEL_JS_TMPL.replace("__LAYER_META__", _layer_meta_json())
    js = js.replace("__BASEMAP_META__", _basemap_meta_json())
    js = js.replace("__ROUTE_TYPE_META__", _route_type_meta_json())
    js = js.replace("__HEATMAP_UPDATED_AT__", json.dumps(heatmap_updated_at or {}))
    return _PANEL_CSS + _panel_html(profiles, default_profile) + js
