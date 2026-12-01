/* ==========================================================================
   NutriSafe AI — API client
   Thin wrapper around fetch with JSON handling, timeouts and readable errors.
   ========================================================================== */

(function (global) {
  "use strict";

  var DEFAULT_TIMEOUT = 25000;

  function ApiError(message, status, detail) {
    var error = new Error(message);
    error.name = "ApiError";
    error.status = status || 0;
    error.detail = detail || null;
    return error;
  }

  function describeDetail(detail) {
    if (!detail) return "";
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map(function (item) {
          if (!item) return "";
          if (typeof item === "string") return item;
          var loc = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
          return (loc ? loc + ": " : "") + (item.msg || JSON.stringify(item));
        })
        .filter(Boolean)
        .join("; ");
    }
    if (typeof detail === "object") return detail.message || JSON.stringify(detail);
    return String(detail);
  }

  // Identical GETs that are already in flight share one network request.
  // The entry is dropped as soon as it settles, so later reads still see
  // fresh data (mutations such as a scan invalidate nothing by accident).
  var inflight = Object.create(null);

  async function request(path, options) {
    options = options || {};
    var method = options.method || "GET";
    if (method !== "GET") return performRequest(path, options);

    var pending = inflight[path];
    if (pending) return pending;

    pending = performRequest(path, options);
    inflight[path] = pending;
    try {
      return await pending;
    } finally {
      if (inflight[path] === pending) delete inflight[path];
    }
  }

  async function performRequest(path, options) {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, options.timeout || DEFAULT_TIMEOUT);

    try {
      var response = await fetch(path, {
        method: options.method || "GET",
        headers: options.headers,
        body: options.body,
        signal: controller.signal,
        credentials: "same-origin"
      });

      var contentType = response.headers.get("content-type") || "";
      var payload;
      if (contentType.indexOf("application/json") !== -1) {
        payload = await response.json();
      } else {
        payload = await response.text();
      }

      if (!response.ok) {
        var detail = payload && payload.detail !== undefined ? payload.detail : payload;
        var message = describeDetail(detail) || ("Request failed with status " + response.status + ".");
        throw ApiError(message, response.status, detail);
      }

      return payload;
    } catch (error) {
      if (error && error.name === "AbortError") {
        throw ApiError("The server took too long to respond. Please try again.", 0);
      }
      if (error && error.name === "ApiError") throw error;
      if (error instanceof TypeError) {
        throw ApiError("Cannot reach the NutriSafe server. Check that it is running.", 0);
      }
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  var api = {
    request: request,
    get: function (path, options) {
      return request(path, options);
    },
    post: function (path, body, options) {
      options = options || {};
      return request(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
        timeout: options.timeout
      });
    },
    postForm: function (path, formData, options) {
      options = options || {};
      return request(path, {
        method: "POST",
        body: formData,
        timeout: options.timeout
      });
    },
    state: function () {
      return request("/api/state");
    },
    scanFood: function (file, apiKey) {
      var data = new FormData();
      data.append("image", file);
      if (apiKey) data.append("api_key", apiKey);
      // Must stay above NUTRISAFE_AI_BUDGET_SECONDS (70 s) so the browser
      // never gives up before the server has finished retrying.
      return request("/api/scan-food", { method: "POST", body: data, timeout: 90000 });
    },
    analyzeLab: function (file, reportDate, apiKey) {
      var data = new FormData();
      data.append("report_file", file);
      data.append("report_date", reportDate);
      if (apiKey) data.append("api_key", apiKey);
      return request("/api/analyze-lab", { method: "POST", body: data, timeout: 120000 });
    },
    nearbyMedical: function (lat, lng) {
      var query = "?lat=" + encodeURIComponent(lat) + "&lng=" + encodeURIComponent(lng);
      return request("/api/nearby-medical" + query, { timeout: 20000 });
    },
    emergencyDispatch: function (payload) {
      return request("/api/emergency-dispatch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
    },
    cancelEmergency: function () {
      return request("/api/cancel-emergency", { method: "POST" });
    },
    saveSettings: function (payload) {
      return request("/api/save-settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
    },
    resetApiKey: function () {
      return request("/api/reset-api-key", { method: "POST" });
    },
    verifyApiKey: function (apiKey) {
      return request("/api/verify-api-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKey || "" }),
        timeout: 40000
      });
    },
    // Connection status for the active provider: configured model, key state
    // and, with live=true, a token-free probe of key + model availability.
    aiStatus: function (live) {
      return request("/api/ai-status" + (live ? "?probe=true" : ""), { timeout: 45000 });
    },
    getTelemetry: function () {
      return request("/api/ambulance-telemetry");
    },
    setTelemetry: function (payload) {
      return request("/api/ambulance-telemetry", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
    }
  };

  global.NutriSafeApi = api;
})(window);
