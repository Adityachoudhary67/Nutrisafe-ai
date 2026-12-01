/* ==========================================================================
   NutriSafe AI — responder telemetry (demo)
   Reads the simulated ambulance row and refreshes it every five seconds.
   ========================================================================== */

(function () {
  "use strict";

  var UI = window.NutriSafeUI;
  var Api = window.NutriSafeApi;

  var map = null;
  var marker = null;
  var lastPosition = null;
  var timer = null;
  var lastError = "";

  function initMap() {
    var host = UI.$("#responderMap");
    if (!host) return;

    if (typeof window.L === "undefined") {
      host.innerHTML = '<div class="empty" style="height:100%;border:0">' +
        '<p class="empty__title">Map unavailable</p>' +
        '<p class="empty__text">Leaflet could not load. Telemetry values are still shown.</p></div>';
      return;
    }

    // Start with a neutral world view; the map only moves to a real stored
    // position once POST /api/ambulance-telemetry has supplied one.
    map = window.L.map(host, { scrollWheelZoom: false }).setView([20, 0], 2);
    window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
  }

  function setState(text, kind) {
    var badge = UI.$("#telemetryState");
    if (!badge) return;
    badge.textContent = text;
    badge.className = "badge " + (kind || "");
  }

  function render(data) {
    UI.$("#tStatus").textContent = data.status || "—";
    UI.$("#tUpdated").textContent = UI.formatDate(data.updated_at, true);
    UI.$("#tLat").textContent = Number(data.lat).toFixed(5);
    UI.$("#tLng").textContent = Number(data.lng).toFixed(5);
    setState("Simulated", "badge--demo");

    if (!map) return;

    var position = [data.lat, data.lng];
    if (!marker) {
      marker = window.L.marker(position).addTo(map).bindPopup("Simulated responder position");
      map.setView(position, 14);
    } else {
      marker.setLatLng(position);
    }

    var moved = !lastPosition ||
      lastPosition[0] !== position[0] ||
      lastPosition[1] !== position[1];

    if (moved) {
      map.panTo(position, { animate: !UI.prefersReducedMotion() });
      lastPosition = position;
    }
  }

  function clearReadouts() {
    ["#tStatus", "#tUpdated", "#tLat", "#tLng"].forEach(function (selector) {
      var node = UI.$(selector);
      if (node) node.textContent = "—";
    });
  }

  async function refresh() {
    try {
      var data = await Api.getTelemetry();
      lastError = "";
      render(data);
    } catch (error) {
      clearReadouts();
      if (error.status === 404) {
        // Nothing has ever been posted. Keep polling quietly: a responder can
        // start sending positions later, but no movement is invented meanwhile.
        setState("No telemetry", "badge--demo");
        lastError = "no-telemetry";
      } else {
        setState("Unavailable", "badge--danger");
        if (lastError !== error.message) UI.toast(error.message, "error");
        lastError = error.message;
      }
    }
  }

  function start() {
    initMap();
    refresh();
    timer = setInterval(refresh, 5000);
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        clearInterval(timer);
        timer = null;
      } else if (!timer) {
        refresh();
        timer = setInterval(refresh, 5000);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    start();
    var button = UI.$("#refreshTelemetry");
    if (button) button.addEventListener("click", refresh);
  });
})();
