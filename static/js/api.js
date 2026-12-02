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
    // Multipart uploads use XMLHttpRequest because fetch() cannot report
    // upload progress. ``options.onProgress(loaded, total)`` is called while
    // the body is sent, and ``options.signal`` aborts the request.
    upload: function (path, formData, options) {
      options = options || {};
      return new Promise(function (resolve, reject) {
        var xhr = new XMLHttpRequest();
        var settled = false;
        var timedOut = false;
        var timer = setTimeout(function () {
          timedOut = true;
          xhr.abort();
        }, options.timeout || 900000);

        function settle(fn, value) {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          fn(value);
        }

        function payloadOf() {
          var raw = xhr.responseText || "";
          if (!raw) return null;
          try {
            return JSON.parse(raw);
          } catch (error) {
            return raw;
          }
        }

        xhr.open("POST", path, true);
        xhr.responseType = "text";
        xhr.setRequestHeader("Accept", "application/json");

        if (xhr.upload && typeof options.onProgress === "function") {
          xhr.upload.onprogress = function (event) {
            if (event.lengthComputable) {
              options.onProgress(event.loaded, event.total);
            }
          };
        }

        xhr.onload = function () {
          var payload = payloadOf();
          if (xhr.status >= 200 && xhr.status < 300) {
            settle(resolve, payload);
            return;
          }
          var detail = payload && payload.detail !== undefined ? payload.detail : payload;
          var message = describeDetail(detail) ||
            ("Upload failed with status " + xhr.status + ".");
          settle(reject, ApiError(message, xhr.status, detail));
        };

        xhr.onerror = function () {
          settle(reject, ApiError("Cannot reach the NutriSafe server. Check that it is running.", 0));
        };

        xhr.onabort = function () {
          settle(reject, ApiError(
            timedOut
              ? "The upload timed out before the server answered. Check the connection and try again."
              : "Upload cancelled.",
            0
          ));
        };

        if (options.signal) {
          if (options.signal.aborted) {
            xhr.abort();
            return;
          }
          options.signal.addEventListener("abort", function () {
            xhr.abort();
          }, { once: true });
        }

        xhr.send(formData);
      });
    },
    state: function () {
      return request("/api/state");
    },
    scanFood: function (file, apiKey, options) {
      var data = new FormData();
      data.append("image", file);
      if (apiKey && apiKey.trim()) data.append("api_key", apiKey);
      // A 1 GiB upload plus server processing needs a generous ceiling; the
      // server still enforces its own AI budget.
      return api.upload("/api/scan-food", data, Object.assign({
        timeout: 900000
      }, options || {}));
    },
    analyzeLab: function (file, reportDate, apiKey, options) {
      var data = new FormData();
      data.append("report_file", file);
      data.append("report_date", reportDate);
      if (apiKey && apiKey.trim()) data.append("api_key", apiKey);
      return api.upload("/api/analyze-lab", data, Object.assign({
        timeout: 1200000
      }, options || {}));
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
    resetApiKey: function (provider) {
      return request("/api/reset-api-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provider || "" }),
        timeout: 40000
      });
    },
    verifyApiKey: function (apiKey, provider) {
      return request("/api/verify-api-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKey || "", provider: provider || "" }),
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
