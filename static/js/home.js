/* ==========================================================================
   NutriSafe AI — real-data dashboard controller
   Every value on this page comes from the local FastAPI server:
     GET  /api/state            records, AI availability, settings
     POST /api/scan-food        Gemini meal analysis (503 when unavailable)
     POST /api/analyze-lab      Gemini lab-report extraction (503 when unavailable)
     GET  /api/nearby-medical   real OpenStreetMap facilities
     POST /api/emergency-dispatch / cancel-emergency   local simulation
     POST /api/save-settings    contacts and configuration
   Nothing here invents a meal, a marker, a facility or a notification.
   ========================================================================== */

(function () {
  "use strict";

  var Api = window.NutriSafeApi;

  var app = {
    data: null,
    foodFile: null,
    foodUrl: null,
    labFile: null,
    facilities: [],
    selectedFacility: null,
    userPos: null,
    map: null,
    markers: [],
    leaflet: null,
    view: "overview",
    contactsDirty: false
  };

  /* ------------------------------------------------------------------ DOM */

  function $(selector, root) {
    return (root || document).querySelector(selector);
  }

  function $$(selector, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(selector));
  }

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function num(value, digits) {
    var n = Number(value);
    if (!isFinite(n)) return "—";
    return n.toLocaleString(undefined, {
      minimumFractionDigits: digits || 0,
      maximumFractionDigits: digits === undefined ? 0 : digits
    });
  }

  function fmtDate(value, withTime) {
    if (!value) return "—";
    var date = new Date(String(value).replace(" ", "T"));
    if (isNaN(date.getTime())) return String(value);
    var opts = { year: "numeric", month: "short", day: "numeric" };
    if (withTime) {
      opts.hour = "2-digit";
      opts.minute = "2-digit";
    }
    return date.toLocaleString(undefined, opts);
  }

  function fmtBytes(bytes) {
    if (bytes === null || bytes === undefined) return "";
    var units = ["B", "KB", "MB"];
    var size = Number(bytes);
    var i = 0;
    while (size >= 1024 && i < units.length - 1) { size /= 1024; i += 1; }
    return size.toFixed(i === 0 ? 0 : 1) + " " + units[i];
  }

  function stateNote(kind, html) {
    return '<div class="state' + (kind ? " state--" + kind : "") + '">' + html + "</div>";
  }

  function loadingNote(text) {
    return stateNote("", '<span class="spinner"></span>' + esc(text || "Loading…"));
  }

  // Structured failures carry {"code","message","retryable"}; pull the parts
  // the page needs without string-matching the sentence.
  function describeError(error) {
    var detail = error && error.detail;
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      return {
        code: detail.code || "",
        retryable: detail.retryable === true,
        message: (error && error.message) || detail.message || "Something went wrong."
      };
    }
    return { code: "", retryable: false, message: (error && error.message) || "Something went wrong." };
  }

  // Failure note plus an optional Retry button wired to a real handler, so the
  // user can re-run the exact same request after a transient provider error.
  function showError(host, message, onRetry, retryLabel) {
    if (!host) return;
    host.className = "";
    host.innerHTML = stateNote("error", "<strong>Analysis failed.</strong> " + esc(message));
    if (typeof onRetry !== "function") return;
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn--primary btn--sm";
    button.style.marginTop = "10px";
    button.textContent = retryLabel || "Retry";
    button.addEventListener("click", onRetry);
    host.appendChild(button);
  }

  function toast(message, kind) {
    var host = $("#h-toast-host");
    if (!host) {
      host = document.createElement("div");
      host.id = "h-toast-host";
      host.setAttribute("role", "status");
      host.setAttribute("aria-live", "polite");
      host.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:99;display:grid;gap:8px;max-width:min(380px,92vw)";
      document.body.appendChild(host);
    }
    var node = document.createElement("div");
    node.className = "state" + (kind ? " state--" + kind : "");
    node.style.cssText = "background:#13202f;box-shadow:0 12px 34px #0009;margin:0";
    node.textContent = message;
    host.appendChild(node);
    setTimeout(function () { node.remove(); }, kind === "error" ? 8000 : 4500);
  }

  function statusClass(status) {
    var value = String(status || "").toUpperCase();
    if (value.indexOf("NORMAL") !== -1 || value.indexOf("OPTIMAL") !== -1 || value.indexOf("IN RANGE") !== -1) {
      return "status-pill--ok";
    }
    if (value.indexOf("LOW") !== -1 || value.indexOf("HIGH") !== -1 || value.indexOf("REVIEW") !== -1 || value.indexOf("ABNORMAL") !== -1) {
      return "status-pill--bad";
    }
    return "status-pill--muted";
  }

  /* ------------------------------------------------------------- navigation */

  function showPage(name) {
    if (!name) return;
    app.view = name;
    $$(".page").forEach(function (page) {
      page.classList.toggle("active", page.id === name);
    });
    $$("[data-page]").forEach(function (button) {
      var active = button.getAttribute("data-page") === name;
      button.classList.toggle("active", active);
      if (button.closest("nav")) {
        if (active) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
      }
    });
    var more = $("#h-mobile-more-menu");
    var moreBtn = $("#h-mobile-more-button");
    if (more) more.classList.remove("open");
    if (moreBtn) {
      moreBtn.setAttribute("aria-expanded", "false");
      moreBtn.classList.toggle("active", name === "contacts" || name === "settings");
    }
    window.scrollTo({ top: 0, behavior: "auto" });
    if (name === "network" && app.map) setTimeout(function () { app.map.invalidateSize(); }, 120);
    if (history.replaceState) history.replaceState(null, "", "#" + name);
  }

  function bindNavigation() {
    document.addEventListener("click", function (event) {
      var trigger = event.target.closest("[data-page]");
      if (!trigger) return;
      event.preventDefault();
      showPage(trigger.getAttribute("data-page"));
    });

    var moreBtn = $("#h-mobile-more-button");
    var moreMenu = $("#h-mobile-more-menu");
    if (moreBtn && moreMenu) {
      moreBtn.addEventListener("click", function (event) {
        event.stopPropagation();
        var open = moreMenu.classList.toggle("open");
        moreBtn.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && moreMenu) {
        moreMenu.classList.remove("open");
        if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
      }
    });

    var hash = (location.hash || "").replace("#", "");
    if (hash && $("#" + hash)) showPage(hash);
  }

  function bindClock() {
    var dateEl = $("#h-today-date");
    var timeEl = $("#h-current-time");
    function tick() {
      var now = new Date();
      if (dateEl) dateEl.textContent = now.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
      if (timeEl) timeEl.textContent = now.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
    }
    tick();
    setInterval(tick, 30000);
  }

  /* ------------------------------------------------------------ state load */

  async function loadState() {
    try {
      app.data = await Api.state();
      renderAll();
    } catch (error) {
      var banner = $("#h-mode-banner");
      if (banner) banner.outerHTML = stateNote("error",
        "<strong>Cannot reach the local server.</strong> " + esc(error.message) +
        " Start the FastAPI server and refresh this page.");
      var conn = $("#h-conn-status");
      if (conn) conn.textContent = "API offline";
      var dot = $("#h-status-dot");
      if (dot) dot.style.background = "var(--red)";
      toast(error.message, "error");
    }
  }

  function renderAll() {
    renderMode();
    renderOverview();
    renderFood();
    renderLabs();
    renderInsights();
    renderNetwork();
    renderSos();
    renderContacts();
    renderSettings();
  }

  /* ---------------------------------------------------------------- status */

  function renderMode() {
    var d = app.data;
    var banner = $("#h-mode-banner");
    if (banner) {
      if (d.ai_available) {
        banner.className = "state state--ok";
        banner.innerHTML = "<strong>Live AI mode.</strong> Gemini is configured. Photos and lab reports are sent to Google for analysis and saved to your local database.";
      } else {
        banner.className = "state state--warn";
        banner.innerHTML = "<strong>Real AI analysis is unavailable.</strong> " + esc(d.ai_reason) +
          " Food and lab uploads are refused instead of being replaced with sample results.";
      }
    }

    var conn = $("#h-conn-status");
    if (conn) conn.textContent = "Connected · local SQLite";
    var dot = $("#h-status-dot");
    if (dot) dot.style.background = "var(--teal)";
    var mobile = $("#h-mobile-mode");
    if (mobile) mobile.textContent = d.ai_available ? "Live AI mode" : "AI unavailable";

    [["#h-food-mode-pill", "#h-food-mode", "#h-food-analyse"],
     ["#h-lab-mode-pill", "#h-lab-mode", "#h-lab-analyse"]].forEach(function (group) {
      var pill = $(group[0]);
      var note = $(group[1]);
      var button = $(group[2]);
      if (pill) {
        pill.className = "pill " + (d.ai_available ? "green" : "amber");
        pill.textContent = d.ai_available ? "Live AI" : "AI unavailable";
      }
      if (note) {
        note.className = "state" + (d.ai_available ? " state--ok" : " state--warn");
        note.innerHTML = d.ai_available
          ? "Gemini is configured. Uploads are analysed by Google and the result is stored locally."
          : "<strong>Real AI analysis is unavailable.</strong> " + esc(d.ai_reason) +
            " The Analyse button stays disabled; no placeholder values are produced.";
      }
      if (button) button.disabled = !d.ai_available || !(group[0].indexOf("food") !== -1 ? app.foodFile : app.labFile);
    });
  }

  /* -------------------------------------------------------------- overview */

  function totals(meals) {
    return (meals || []).reduce(function (acc, meal) {
      acc.protein += Number(meal.protein_g) || 0;
      acc.carbs += Number(meal.carbs_g) || 0;
      acc.fat += Number(meal.fat_g) || 0;
      acc.calories += Number(meal.calories) || 0;
      return acc;
    }, { protein: 0, carbs: 0, fat: 0, calories: 0 });
  }

  function macroBars(totalsValue) {
    var sum = totalsValue.protein + totalsValue.carbs + totalsValue.fat;
    var rows = [
      ["Protein", totalsValue.protein, "fill"],
      ["Carbohydrates", totalsValue.carbs, "fill blue"],
      ["Fat", totalsValue.fat, "fill purple"]
    ];
    return '<div class="macro-bars">' + rows.map(function (row) {
      var pct = sum > 0 ? Math.round((row[1] / sum) * 100) : 0;
      return '<div><div class="bar-label"><span>' + row[0] + "</span><span>" +
        num(row[1], 1) + " g</span></div>" +
        '<div class="track"><div class="' + row[2] + '" style="width:' + pct + '%"></div></div></div>';
    }).join("") + "</div>";
  }

  function renderOverview() {
    var d = app.data;
    var meals = d.meals || [];
    var reports = d.reports || [];
    var contacts = d.contacts || [];
    var sum = totals(meals);

    $("#h-stat-meals").textContent = String(meals.length);
    $("#h-stat-reports").textContent = String(reports.length);
    $("#h-stat-contacts").textContent = String(contacts.length);
    $("#h-stat-calories").textContent = meals.length ? num(Math.round(sum.calories / meals.length)) : "—";
    $("#h-overview-updated").textContent = "Server time " + fmtDate(d.server_time, true);

    var recent = $("#h-recent-meal");
    if (!meals.length) {
      recent.innerHTML = stateNote("", "No meals are saved yet. When Gemini is configured, an analysed photo is stored in the meals table and appears here.");
    } else {
      var meal = meals[0];
      recent.innerHTML =
        '<div class="food-row"><div class="feature-icon"><svg class="lucide" aria-hidden="true"><use href="#lu-utensils"></use></svg></div>' +
        "<div><strong>" + esc(meal.dish_name) + "</strong>" +
        "<p>" + fmtDate(meal.timestamp, true) + " · " + num(meal.portion_grams) + " g</p>" +
        '<p style="color:var(--teal)">' + num(meal.calories) + " kcal · " +
        num(meal.protein_g, 1) + " g protein</p></div></div>" +
        macroBars({
          protein: Number(meal.protein_g) || 0,
          carbs: Number(meal.carbs_g) || 0,
          fat: Number(meal.fat_g) || 0
        });
    }
    $("#h-meal-badge").hidden = !meals.length;

    var labHost = $("#h-lab-overview");
    if (!reports.length) {
      labHost.innerHTML = stateNote("", "No lab reports are saved yet. Upload a report when Gemini is configured and the extracted markers appear here.");
    } else {
      var report = reports[reports.length - 1];
      var metrics = (report.metrics || []).slice(0, 3);
      labHost.innerHTML =
        '<p class="small muted" style="margin-bottom:10px">' + fmtDate(report.report_date) +
        " · " + esc(report.recommended_specialty || "No specialty suggested") + "</p>" +
        (metrics.length ? metrics.map(function (metric) {
          return '<div class="stat-row"><div><strong>' + esc(metric.name) + "</strong><br><span>" +
            esc(metric.value) + " " + esc(metric.unit || "") +
            (metric.ref_range ? " · ref " + esc(metric.ref_range) : "") + "</span></div>" +
            '<span class="status-pill ' + statusClass(metric.status) + '">' + esc(metric.status || "—") + "</span></div>";
        }).join("") : stateNote("", "This report has no marker list."));
    }
    $("#h-lab-badge").hidden = !reports.length;

    var macros = $("#h-macros");
    macros.innerHTML = meals.length
      ? macroBars(sum) + '<p class="small muted" style="margin-top:12px">' + num(sum.calories) +
        " kcal across " + meals.length + " saved meal" + (meals.length === 1 ? "" : "s") + ".</p>"
      : stateNote("", "Nutrition totals appear after the first saved meal.");

    var events = [];
    meals.forEach(function (meal) {
      events.push({ when: meal.timestamp, label: "Meal analysed", detail: meal.dish_name, icon: "utensils" });
    });
    reports.forEach(function (report) {
      events.push({ when: report.report_date, label: "Lab report saved", detail: report.recommended_specialty || "Report", icon: "file-text" });
    });
    events.sort(function (a, b) { return String(b.when).localeCompare(String(a.when)); });

    $("#h-timeline").innerHTML = events.length
      ? '<div class="timeline">' + events.slice(0, 4).map(function (event) {
          return '<div class="timeline-item"><div class="timeline-icon"><svg class="lucide" aria-hidden="true"><use href="#lu-' +
            event.icon + '"></use></svg></div><div><strong>' + esc(event.label) + "</strong><span>" +
            esc(event.detail) + " · " + fmtDate(event.when, true) + "</span></div></div>";
        }).join("") + "</div>"
      : stateNote("", "No recorded activity yet.");

    var networkSummary = $("#h-network-summary");
    var latestSpecialty = reports.length ? reports[reports.length - 1].recommended_specialty : "";
    networkSummary.textContent = latestSpecialty
      ? "Your latest report suggests: " + latestSpecialty + ". Run a lookup to find matching facilities near you."
      : "Run a location lookup to see real hospitals, clinics and pharmacies near you.";

    $("#h-sos-readiness").textContent = contacts.length ? contacts.length + " contacts" : "No contacts";
    $("#h-sos-readiness").className = "pill " + (contacts.length ? "green" : "amber");
    $("#h-sos-summary").textContent = contacts.length
      ? "A simulated alert updates the status of your " + contacts.length + " saved contact(s) locally. Nothing is sent."
      : "No emergency contacts are configured. Add them on the Contacts page. Alerts remain local simulations.";
  }

  /* ------------------------------------------------------------------ food */

  function renderFood() {
    var meals = app.data.meals || [];
    var host = $("#h-food-history");
    if (!meals.length) {
      host.innerHTML = stateNote("", "No meals saved yet. Nothing is shown until Gemini analyses a real photo.");
      return;
    }
    host.innerHTML = '<div style="overflow:auto"><table class="mini-table"><thead><tr><th>When</th><th>Dish</th><th>Portion</th><th>Calories</th><th>Protein</th></tr></thead><tbody>' +
      meals.map(function (meal) {
        return "<tr><td>" + fmtDate(meal.timestamp, true) + "</td><td>" + esc(meal.dish_name) +
          "</td><td>" + num(meal.portion_grams) + " g</td><td>" + num(meal.calories) +
          " kcal</td><td>" + num(meal.protein_g, 1) + " g</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  function renderFoodResult(result) {
    $("#h-food-result-note").textContent = result.saved ? "Saved to meals" : "Not saved";
    $("#h-food-result").className = "";

    // Rendered from the honest schema; the top-level aliases the server sends
    // are derived from it, so there is nothing to recompute on this side.
    var confidence = typeof result.confidence === "number"
      ? Math.round(result.confidence * 100) + "%"
      : "—";
    var ingredients = (result.ingredients || []).slice(0, 6).join(", ");
    var tips = (result.recommendations || []).slice(0, 4);

    $("#h-food-result").innerHTML =
      '<h3 style="margin-bottom:4px">' + esc(result.dish_name) + "</h3>" +
      '<p class="small muted">' +
        (result.portion_grams
          ? num(result.portion_grams) + " g estimated portion"
          : "Portion not estimated") +
      "</p>" +
      '<div class="metric-grid" style="grid-template-columns:repeat(4,1fr);margin-top:14px">' +
        '<div class="metric"><span>Calories</span><strong>' + num(result.calories) + "</strong><small>kcal</small></div>" +
        '<div class="metric"><span>Protein</span><strong>' + num(result.protein_g, 1) + "</strong><small>g</small></div>" +
        '<div class="metric"><span>Carbs</span><strong>' + num(result.carbs_g, 1) + "</strong><small>g</small></div>" +
        '<div class="metric"><span>Fat</span><strong>' + num(result.fat_g, 1) + "</strong><small>g</small></div>" +
      "</div>" +
      '<div class="stat-row"><span>Fibre</span><strong>' + num(result.fiber_g, 1) + " g</strong></div>" +
      '<div class="stat-row"><span>Confidence</span><strong>' + esc(confidence) + "</strong></div>" +
      (ingredients
        ? '<div class="stat-row"><span>Ingredients</span><strong style="text-align:right;font-weight:500">' + esc(ingredients) + "</strong></div>"
        : "") +
      (tips.length
        ? '<div class="demo-note" style="margin-top:14px"><strong>Suggestions</strong><ul style="margin:6px 0 0 18px;padding:0">' +
            tips.map(function (tip) { return "<li>" + esc(tip) + "</li>"; }).join("") +
          "</ul></div>"
        : "") +
      '<div class="demo-note" style="margin-top:14px">' + esc(result.nutritional_summary || result.clinical_summary || "") + "</div>" +
      '<p class="small muted" style="margin-top:10px">Estimates from a photograph — not measured values.</p>';
  }

  /* ------------------------------------------------------------------ labs */

  function renderLabs() {
    var reports = app.data.reports || [];
    var host = $("#h-lab-history");
    if (!reports.length) {
      host.innerHTML = stateNote("", "No reports saved yet. Nothing is shown until Gemini reads a real report.");
      return;
    }
    host.innerHTML = '<div style="overflow:auto"><table class="mini-table"><thead><tr><th>Date</th><th>Markers</th><th>Specialty</th><th>Summary</th></tr></thead><tbody>' +
      reports.slice().reverse().map(function (report) {
        return "<tr><td>" + fmtDate(report.report_date) + "</td><td>" + (report.metrics || []).length +
          "</td><td>" + esc(report.recommended_specialty || "—") + "</td><td>" +
          esc((report.ai_clinical_analysis || "").slice(0, 110)) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  function renderLabResult(parsed) {
    var metrics = parsed.metrics || [];
    $("#h-lab-result-note").textContent = parsed.saved ? "Saved to lab_reports" : "Not saved";
    $("#h-lab-result").className = "";
    $("#h-lab-result").innerHTML =
      '<div style="overflow:auto"><table class="mini-table"><thead><tr><th>Marker</th><th>Value</th><th>Reference</th><th>Status</th></tr></thead><tbody>' +
      metrics.map(function (metric) {
        return "<tr><td>" + esc(metric.name) + "</td><td>" + esc(metric.value) + " " + esc(metric.unit || "") +
          "</td><td>" + esc(metric.ref_range || "—") + '</td><td><span class="status-pill ' +
          statusClass(metric.status) + '">' + esc(metric.status || "—") + "</span></td></tr>";
      }).join("") + "</tbody></table></div>" +
      '<div class="demo-note" style="margin-top:14px">' + esc(parsed.ai_clinical_analysis || "") + "</div>" +
      ((parsed.recommended_foods || []).length
        ? '<div style="margin-top:14px">' + parsed.recommended_foods.map(function (item) {
            return '<div class="stat-row"><div><strong>' + esc(item.biomarker_target || "General") +
              "</strong><br><span>" + esc(item.foods || "") + "</span></div></div>";
          }).join("") + "</div>"
        : "");
  }

  /* -------------------------------------------------------------- insights */

  function renderInsights() {
    var meals = app.data.meals || [];
    var reports = app.data.reports || [];
    var empty = $("#h-insight-empty");
    var chart = $("#h-insight-chart");
    var macroHost = $("#h-insight-macros");
    var summary = $("#h-insight-summary");

    if (!meals.length && !reports.length) {
      empty.hidden = false;
      empty.innerHTML = "No records yet. Insights are computed from saved meals and lab reports, so there is nothing to chart.";
      chart.innerHTML = "";
      macroHost.innerHTML = stateNote("", "No meal data.");
      summary.innerHTML = stateNote("", "No records.");
      return;
    }
    empty.hidden = true;

    var buckets = {};
    meals.forEach(function (meal) {
      var date = new Date(String(meal.timestamp || "").replace(" ", "T"));
      if (isNaN(date.getTime())) return;
      var key = date.toISOString().slice(0, 10);
      buckets[key] = (buckets[key] || 0) + (Number(meal.calories) || 0);
    });
    var keys = Object.keys(buckets).sort().slice(-7);
    var max = keys.reduce(function (m, key) { return Math.max(m, buckets[key]); }, 0);
    chart.innerHTML = keys.length
      ? keys.map(function (key) {
          var pct = max > 0 ? Math.round((buckets[key] / max) * 100) : 0;
          var label = new Date(key + "T00:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
          return '<div class="chart-col" title="' + num(buckets[key]) + ' kcal"><div class="chart-bar" style="height:' +
            pct + '%"></div><span>' + label + "</span></div>";
        }).join("")
      : stateNote("", "No dated meals to chart.");

    var sum = totals(meals);
    macroHost.innerHTML = macroBars(sum) + '<p class="small muted" style="margin-top:12px">' +
      num(sum.calories) + " kcal · " + num(sum.protein, 1) + " g protein · " +
      num(sum.carbs, 1) + " g carbs · " + num(sum.fat, 1) + " g fat</p>";

    var allMarkers = 0;
    var flagged = 0;
    reports.forEach(function (report) {
      (report.metrics || []).forEach(function (metric) {
        allMarkers += 1;
        if (statusClass(metric.status) === "status-pill--bad") flagged += 1;
      });
    });
    summary.innerHTML =
      '<div class="metric canva-card"><span>Meals</span><strong>' + meals.length + "</strong><small>saved</small></div>" +
      '<div class="metric canva-card"><span>Markers</span><strong>' + allMarkers + "</strong><small>across " + reports.length + " report(s)</small></div>" +
      '<div class="metric canva-card"><span>Flagged</span><strong>' + flagged + "</strong><small>outside reference range</small></div>";
  }

  /* --------------------------------------------------------------- network */

  function renderNetwork() {
    var reports = app.data.reports || [];
    var specialty = $("#h-network-specialty");
    if (reports.length) {
      var latest = reports[reports.length - 1];
      specialty.textContent = "Latest report suggests: " + (latest.recommended_specialty || "general review") +
        (latest.report_date ? " (" + fmtDate(latest.report_date) + ")" : "") + ".";
    } else {
      specialty.textContent = "No lab report saved yet, so no specialty is suggested.";
    }
    renderFacilityList();
    renderSos();
  }

  function renderFacilityList() {
    var host = $("#h-facility-list");
    var query = ($("#h-facility-search").value || "").trim().toLowerCase();
    var list = app.facilities.filter(function (facility) {
      if (!query) return true;
      return (facility.name + " " + facility.facility_type + " " + (facility.address || "")).toLowerCase().indexOf(query) !== -1;
    });

    if (!app.facilities.length) {
      host.innerHTML = stateNote("", "Press “Find facilities near me” to query OpenStreetMap for hospitals, clinics and pharmacies within 3 km.");
      return;
    }
    if (!list.length) {
      host.innerHTML = stateNote("", "No facility matches “" + esc(query) + "”.");
      return;
    }
    host.innerHTML = list.map(function (facility, index) {
      var selected = app.selectedFacility && app.selectedFacility.name === facility.name;
      return '<article class="facility-item"><div class="card-header" style="margin-bottom:6px"><h3>' +
        esc(facility.name) + '</h3><span class="pill blue">' + esc(facility.facility_type) + "</span></div>" +
        "<p>" + num(facility.distance_km, 1) + " km away" + (facility.address ? " · " + esc(facility.address) : "") + "</p>" +
        "<p>" + (facility.phone ? "Phone: " + esc(facility.phone) : "No phone number listed in OpenStreetMap") + "</p>" +
        '<div class="facility-actions">' +
          '<a href="' + esc(facility.maps_url) + '" target="_blank" rel="noopener noreferrer">Directions</a>' +
          (facility.phone ? '<a href="tel:' + esc(String(facility.phone).replace(/\s+/g, "")) + '">Call</a>' : "") +
          '<a href="' + esc(facility.osm_url) + '" target="_blank" rel="noopener noreferrer">OSM record</a>' +
          '<button class="btn canva-button" type="button" data-select-facility="' + index + '" style="margin-top:8px;padding:7px 11px;min-height:34px">' +
            (selected ? "Selected for SOS" : "Use for SOS") + "</button>" +
        "</div></article>";
    }).join("");
  }

  function loadLeaflet() {
    if (app.leaflet) return app.leaflet;
    app.leaflet = new Promise(function (resolve, reject) {
      var css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
      document.head.appendChild(css);
      var js = document.createElement("script");
      js.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
      js.onload = resolve;
      js.onerror = reject;
      document.head.appendChild(js);
    });
    return app.leaflet;
  }

  function renderMap() {
    var host = $("#h-facility-map");
    if (!app.facilities.length || !app.userPos) return;
    loadLeaflet().then(function () {
      if (!app.map) {
        app.map = window.L.map(host, { scrollWheelZoom: false }).setView([app.userPos.lat, app.userPos.lng], 14);
        window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19,
          attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        }).addTo(app.map);
      } else {
        app.map.setView([app.userPos.lat, app.userPos.lng], 14);
      }
      app.markers.forEach(function (marker) { marker.remove(); });
      app.markers = [];
      app.markers.push(window.L.circleMarker([app.userPos.lat, app.userPos.lng], {
        radius: 7, color: "#36d6b0", fillColor: "#36d6b0", fillOpacity: 0.9, weight: 3
      }).addTo(app.map).bindPopup("Your approximate location"));
      app.facilities.forEach(function (facility) {
        app.markers.push(window.L.marker([facility.lat, facility.lng]).addTo(app.map).bindPopup(
          "<strong>" + esc(facility.name) + "</strong><br>" + esc(facility.facility_type) +
          " · " + num(facility.distance_km, 1) + " km"
        ));
      });
      setTimeout(function () { app.map.invalidateSize(); }, 120);
    }).catch(function () {
      host.innerHTML = stateNote("warn", "Leaflet could not load from the CDN, so the map is unavailable. The facility list above still works.");
    });
  }

  function locateFacilities() {
    var button = $("#h-locate-btn");
    var status = $("#h-facility-status");
    var host = $("#h-facility-list");

    if (!navigator.geolocation) {
      host.innerHTML = stateNote("error", "This browser does not support location access.");
      return;
    }
    button.disabled = true;
    host.innerHTML = loadingNote("Locating and querying OpenStreetMap…");
    status.textContent = "Locating…";
    status.className = "pill amber";

    navigator.geolocation.getCurrentPosition(function (position) {
      app.userPos = { lat: position.coords.latitude, lng: position.coords.longitude };
      renderSos();
      Api.nearbyMedical(app.userPos.lat, app.userPos.lng).then(function (data) {
        app.facilities = data.top_3_matches || [];
        app.selectedFacility = null;
        status.textContent = data.source === "overpass" || data.source === "nominatim"
          ? (data.cached ? "Cached · " : "Live · ") + (data.source_label || "OpenStreetMap")
          : "Unavailable";
        status.className = "pill " + (data.source === "unavailable" ? "red" : "green");
        if (!app.facilities.length) {
          host.innerHTML = stateNote("warn", esc(data.error || "OpenStreetMap returned no facilities within 3 km.") +
            "<br>" + esc(data.hint || "Try again in a moment."));
        } else {
          renderFacilityList();
          renderMap();
        }
        renderSos();
      }).catch(function (error) {
        status.textContent = "Lookup failed";
        status.className = "pill red";
        host.innerHTML = stateNote("error", esc(error.message) + "<br>No placeholder facilities are shown.");
      }).finally(function () {
        button.disabled = false;
      });
    }, function (error) {
      button.disabled = false;
      status.textContent = "No location";
      status.className = "pill red";
      host.innerHTML = stateNote("error", error.code === error.PERMISSION_DENIED
        ? "Location permission was denied. Allow it in your browser settings and try again."
        : "Could not determine your location. Check GPS or network access.");
    }, { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 });
  }

  /* ------------------------------------------------------------------- SOS */

  function renderSos() {
    var d = app.data;
    $("#h-sos-location").textContent = app.userPos
      ? app.userPos.lat.toFixed(4) + ", " + app.userPos.lng.toFixed(4) + " (approximate)"
      : "Not available — run a lookup on Medical Network";
    $("#h-sos-facility").textContent = app.selectedFacility
      ? app.selectedFacility.name
      : "None selected";
    $("#h-sos-contacts").textContent = (d.contacts || []).length
      ? (d.contacts || []).length + " saved contact(s)"
      : "No contacts configured";
  }

  function recordAlert() {
    var result = $("#h-sos-result");
    if (!app.userPos) {
      result.innerHTML = stateNote("error", "Your location is unknown. Open Medical Network, allow location access and run a lookup first.");
      return;
    }
    if (!app.selectedFacility) {
      result.innerHTML = stateNote("error", "Select a real nearby facility from the Medical Network list first. No hospital is assumed.");
      return;
    }
    if (!window.confirm("Record a simulated emergency alert?\n\nThis writes to your local database only. No message is sent and no ambulance is dispatched.")) {
      return;
    }
    var button = $("#h-sos-confirm");
    button.disabled = true;
    result.innerHTML = loadingNote("Recording the simulated alert…");
    Api.emergencyDispatch({
      reason: "SIMULATED SOS from dashboard",
      user_lat: app.userPos.lat,
      user_lng: app.userPos.lng,
      hosp_lat: app.selectedFacility.lat,
      hosp_lng: app.selectedFacility.lng,
      hosp_name: app.selectedFacility.name
    }).then(function (data) {
      result.innerHTML = stateNote("warn",
        "<strong>Simulation complete.</strong> " + esc(data.notice) +
        '<br><br><span class="small">Contacts updated: ' + (data.dispatched || []).length +
        " · message sent: " + (data.message_sent ? "yes" : "no") + "</span>" +
        '<pre style="white-space:pre-wrap;font-size:11px;margin-top:10px;color:var(--muted)">' +
        esc(data.message_text || "") + "</pre>");
      toast("Simulated alert recorded locally. Nothing was sent.", "warn");
      loadState();
    }).catch(function (error) {
      result.innerHTML = stateNote("error", esc(error.message));
    }).finally(function () {
      button.disabled = false;
    });
  }

  /* -------------------------------------------------------------- contacts */

  function renderContacts() {
    var contacts = app.data.contacts || [];
    var list = $("#h-contact-list");
    list.innerHTML = contacts.length
      ? contacts.map(function (contact) {
          return '<div class="contact-line"><div><strong>' + esc(contact.name || "Unnamed") +
            '</strong><br><span class="small muted">' + esc(contact.relation || "—") + " · " +
            esc(contact.phone || "no number") + '</span></div><span class="pill blue">' +
            esc(contact.last_status || "Standby") + "</span></div>";
        }).join("")
      : stateNote("", "No contacts are configured. Use the editor to add up to five.");

    if (app.contactsDirty) return;

    var bySlot = {};
    contacts.forEach(function (contact) { bySlot[contact.slot] = contact; });
    var slots = [1, 2, 3, 4, 5];
    $("#h-contact-editor").innerHTML = slots.map(function (slot) {
      var contact = bySlot[slot] || {};
      return '<div style="border:1px solid #263449;border-radius:11px;padding:12px;margin-bottom:10px">' +
        '<div class="small muted" style="margin-bottom:8px">Slot ' + slot + "</div>" +
        '<div class="field-row"><div><label for="h-c' + slot + '-name">Name</label><input id="h-c' + slot +
        '-name" class="canva-input" data-contact="' + slot + '" data-field="name" value="' + esc(contact.name || "") + '"></div>' +
        '<div><label for="h-c' + slot + '-relation">Relation</label><input id="h-c' + slot +
        '-relation" class="canva-input" data-contact="' + slot + '" data-field="relation" value="' + esc(contact.relation || "") + '"></div></div>' +
        '<div><label for="h-c' + slot + '-phone" style="font-size:10px;letter-spacing:1px;text-transform:uppercase;color:var(--muted)">Phone</label>' +
        '<input id="h-c' + slot + '-phone" class="canva-input" data-contact="' + slot +
        '" data-field="phone" type="tel" value="' + esc(contact.phone || "") + '"></div></div>';
    }).join("");

    $$("[data-contact]").forEach(function (input) {
      input.addEventListener("input", function () { app.contactsDirty = true; });
    });
  }

  function saveContacts() {
    var entries = [];
    $$("[data-contact]").forEach(function (input) {
      var slot = Number(input.getAttribute("data-contact"));
      var field = input.getAttribute("data-field");
      var entry = entries.filter(function (item) { return item.slot === slot; })[0];
      if (!entry) { entry = { slot: slot }; entries.push(entry); }
      entry[field] = input.value.trim();
    });
    var button = $("#h-save-contacts");
    button.disabled = true;
    Api.saveSettings({ contacts: entries }).then(function () {
      app.contactsDirty = false;
      toast("Contacts saved to the local database.", "ok");
      return loadState();
    }).catch(function (error) {
      toast(error.message, "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  /* -------------------------------------------------------------- settings */

  function renderSettings() {
    var d = app.data;
    var provider = d.provider || "gemini";
    var providerLabel = provider === "deepseek" ? "DeepSeek" : "Gemini";
    var model = d.model || "";
    var pill = $("#h-ai-pill");
    pill.className = "pill " + (d.ai_available ? "green" : "amber");
    pill.textContent = d.ai_available ? "Live AI" : "Unavailable";
    $("#h-ai-status").className = "state" + (d.ai_available ? " state--ok" : " state--warn");
    $("#h-ai-status").innerHTML =
      "<strong>" + (d.ai_available
        ? providerLabel + " is configured" + (model ? " (" + esc(model) + ")" : "") + "."
        : "Real AI analysis is unavailable.") + "</strong><br>" +
      esc(d.ai_reason) +
      "<br><span class=\"small\">provider package: " + (d.genai_installed ? "yes" : "no") +
      " · key stored: " + (d.has_api_key ? "yes" : "no") + "</span>";
    var webhookInput = $("#h-sms-webhook");
    if (webhookInput && document.activeElement !== webhookInput) {
      webhookInput.value = d.sms_webhook || "";
    }
    var autoInput = $("#h-auto-wa");
    if (autoInput && document.activeElement !== autoInput) {
      autoInput.checked = Boolean(d.auto_open_wa);
    }
    $("#h-server-time").textContent = fmtDate(d.server_time, true);
  }

  function saveSettings() {
    var button = $("#h-save-settings");
    button.disabled = true;
    Api.saveSettings({
      sms_webhook: $("#h-sms-webhook").value.trim(),
      auto_open_wa: $("#h-auto-wa").checked
    }).then(function () {
      toast("Messaging settings saved to the local database.", "ok");
      return loadState();
    }).catch(function (error) {
      toast(error.message, "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  function saveApiKey() {
    var input = $("#h-gemini-key");
    var key = input.value.trim();
    if (!key) {
      toast("Paste a Gemini API key first.", "warn");
      input.focus();
      return;
    }
    var button = $("#h-save-key");
    button.disabled = true;
    Api.saveSettings({ gemini_key: key }).then(function () {
      input.value = "";
      return verifyStoredKey();
    }).then(function (result) {
      toast(result.message, result.valid ? "ok" : "error");
      return loadState();
    }).catch(function (error) {
      toast(error.message, "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  function testApiKey() {
    var input = $("#h-gemini-key");
    var button = $("#h-test-key");
    button.disabled = true;
    toast("Checking the key with Google…");
    Api.verifyApiKey(input.value.trim()).then(function (result) {
      toast(result.message, result.valid ? "ok" : "error");
      return loadState();
    }).catch(function (error) {
      toast(error.message, "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  function verifyStoredKey() {
    return Api.verifyApiKey("").catch(function (error) {
      return { valid: false, message: error.message };
    });
  }

  // Live connection check: reports the configured provider/model and asks the
  // server to verify the key and model against the provider (no token is sent
  // by this page, the probe runs server-side).
  function checkConnection() {
    var button = $("#h-ai-check");
    var host = $("#h-ai-status");
    button.disabled = true;
    host.className = "state";
    host.innerHTML = "Checking the connection with the provider…";
    Api.aiStatus(true).then(function (status) {
      var probe = status.probe || {};
      var configured = status.ai || {};
      var ok = probe.available === true;
      host.className = "state " + (ok ? "state--ok" : "state--warn");
      host.innerHTML =
        "<strong>" + esc(configured.provider || status.provider || "gemini") + " · " +
        esc(configured.model || status.model || "") + "</strong><br>" +
        esc(probe.message || probe.hint || "No probe was performed.") +
        "<br><span class=\"small\">mode: " + esc(configured.api_mode || "—") +
        " · timeout: " + esc(configured.timeout_seconds) + "s" +
        " · attempts: " + esc(configured.max_attempts) +
        " · budget: " + esc(configured.budget_seconds) + "s</span>";
      toast(probe.message || "Connection checked.", ok ? "ok" : "error");
      // Deliberately no loadState() here: a probe changes nothing in state, and
      // re-rendering would overwrite the result the user just asked for.
    }).catch(function (error) {
      host.className = "state state--warn";
      host.innerHTML = "<strong>Connection check failed.</strong><br>" + esc(error.message);
      toast(error.message, "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  function resetApiKey() {
    if (!window.confirm("Clear the Gemini API key stored in the local database? A server-side GEMINI_API_KEY is not affected.")) {
      return;
    }
    var button = $("#h-reset-key");
    button.disabled = true;
    Api.resetApiKey().then(function (result) {
      $("#h-gemini-key").value = "";
      toast(result.message || "Stored Gemini API key cleared.", "ok");
      return loadState();
    }).catch(function (error) {
      toast(error.message, "error");
    }).finally(function () {
      button.disabled = false;
    });
  }

  /* --------------------------------------------------------------- binding */

  function setFoodFile(file) {
    if (!file) return;
    if (["image/jpeg", "image/png", "image/webp"].indexOf(file.type) === -1) {
      toast("Unsupported file type. Use JPEG, PNG or WebP.", "error");
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      toast("That image is " + fmtBytes(file.size) + "; the limit is 10 MB.", "error");
      return;
    }
    app.foodFile = file;
    if (app.foodUrl) URL.revokeObjectURL(app.foodUrl);
    app.foodUrl = URL.createObjectURL(file);
    $("#h-food-preview-image").src = app.foodUrl;
    $("#h-food-preview-image").classList.add("visible");
    $("#h-food-filename").textContent = file.name;
    $("#h-food-filesize").textContent = fmtBytes(file.size) + " · preview only";
    $("#h-food-preview").classList.add("visible");
    $("#h-food-analyse").disabled = !app.data || !app.data.ai_available;
  }

  function bindFood() {
    ["#h-food-input", "#h-food-camera"].forEach(function (selector) {
      var input = $(selector);
      if (input) input.addEventListener("change", function (event) {
        if (event.target.files && event.target.files[0]) setFoodFile(event.target.files[0]);
      });
    });

    var foodInFlight = false;

    function runFoodScan() {
      var button = $("#h-food-analyse");
      var host = $("#h-food-result");
      // One analysis at a time: a double tap must not spend two provider calls.
      if (foodInFlight) return;
      if (!app.foodFile) { toast("Choose a photo first.", "error"); return; }

      foodInFlight = true;
      button.disabled = true;
      $("#h-food-result-note").textContent = "Analysing…";
      host.className = "";
      host.innerHTML = loadingNote("Analysing the photo with real AI…");

      Api.scanFood(app.foodFile).then(function (result) {
        renderFoodResult(result);
        toast("Meal analysed and saved.", "ok");
        loadState();
      }).catch(function (error) {
        var info = describeError(error);
        $("#h-food-result-note").textContent = "Not analysed";
        showError(host, info.message, info.retryable ? runFoodScan : null, "Retry analysis");
        toast(info.message, "error");
      }).finally(function () {
        foodInFlight = false;
        button.disabled = !app.data || !app.data.ai_available;
      });
    }

    $("#h-food-analyse").addEventListener("click", runFoodScan);
  }

  function bindLabs() {
    var date = $("#h-lab-date");
    if (date) date.value = new Date().toISOString().slice(0, 10);

    $("#h-lab-input").addEventListener("change", function (event) {
      var file = event.target.files && event.target.files[0];
      if (!file) return;
      var allowed = ["application/pdf", "image/jpeg", "image/png", "image/webp"];
      if (allowed.indexOf(file.type) === -1) {
        toast("Unsupported file type. Use PDF, JPEG, PNG or WebP.", "error");
        return;
      }
      if (file.size > 10 * 1024 * 1024) {
        toast("That file is " + fmtBytes(file.size) + "; the limit is 10 MB.", "error");
        return;
      }
      app.labFile = file;
      $("#h-lab-filename").textContent = file.name;
      $("#h-lab-filesize").textContent = fmtBytes(file.size) + " · selected locally";
      $("#h-lab-preview").classList.add("visible");
      $("#h-lab-analyse").disabled = !app.data || !app.data.ai_available;
    });

    var labInFlight = false;

    function runLabScan() {
      var button = $("#h-lab-analyse");
      var host = $("#h-lab-result");
      if (labInFlight) return;
      if (!app.labFile) { toast("Choose a report first.", "error"); return; }

      labInFlight = true;
      button.disabled = true;
      $("#h-lab-result-note").textContent = "Reading…";
      host.className = "";
      host.innerHTML = loadingNote("Reading the report with real AI…");

      Api.analyzeLab(app.labFile, $("#h-lab-date").value || new Date().toISOString().slice(0, 10))
        .then(function (parsed) {
          renderLabResult(parsed);
          toast("Report analysed and saved.", "ok");
          loadState();
        })
        .catch(function (error) {
          var info = describeError(error);
          $("#h-lab-result-note").textContent = "Not analysed";
          showError(host, info.message, info.retryable ? runLabScan : null, "Retry reading the report");
          toast(info.message, "error");
        })
        .finally(function () {
          labInFlight = false;
          button.disabled = !app.data || !app.data.ai_available;
        });
    }

    $("#h-lab-analyse").addEventListener("click", runLabScan);
  }

  function bindNetwork() {
    $("#h-locate-btn").addEventListener("click", locateFacilities);
    $("#h-facility-search").addEventListener("input", renderFacilityList);
    $("#h-global-search").addEventListener("input", function (event) {
      if (app.view !== "network") showPage("network");
      $("#h-facility-search").value = event.target.value;
      renderFacilityList();
    });
    document.addEventListener("click", function (event) {
      var trigger = event.target.closest("[data-select-facility]");
      if (!trigger) return;
      var index = Number(trigger.getAttribute("data-select-facility"));
      var query = ($("#h-facility-search").value || "").trim().toLowerCase();
      var list = app.facilities.filter(function (facility) {
        if (!query) return true;
        return (facility.name + " " + facility.facility_type + " " + (facility.address || "")).toLowerCase().indexOf(query) !== -1;
      });
      app.selectedFacility = list[index] || null;
      renderFacilityList();
      renderSos();
      toast(app.selectedFacility ? app.selectedFacility.name + " selected for the SOS simulation." : "Selection cleared.", "ok");
    });
  }

  function bindSos() {
    var sos = $("#h-sos-btn");
    var actions = $("#h-emergency-actions");
    sos.addEventListener("click", function () {
      var open = actions.classList.toggle("visible");
      sos.setAttribute("aria-expanded", open ? "true" : "false");
      $("#h-sos-notice").textContent = open
        ? "These controls write to your local database only. Nothing is sent."
        : "Press SOS to reveal the simulation controls.";
    });
    $("#h-sos-confirm").addEventListener("click", recordAlert);
    $("#h-sos-cancel").addEventListener("click", function () {
      Api.cancelEmergency().then(function () {
        toast("Contact statuses reset to standby.", "ok");
        return loadState();
      }).catch(function (error) { toast(error.message, "error"); });
    });
  }

  function bindSettings() {
    $("#h-save-settings").addEventListener("click", saveSettings);
    $("#h-save-key").addEventListener("click", saveApiKey);
    $("#h-test-key").addEventListener("click", testApiKey);
    $("#h-ai-check").addEventListener("click", checkConnection);
    $("#h-reset-key").addEventListener("click", resetApiKey);
    $("#h-save-contacts").addEventListener("click", saveContacts);

    var contrast = $("#h-contrast-toggle");
    contrast.addEventListener("click", function () {
      var on = document.body.classList.toggle("high-contrast");
      contrast.textContent = on ? "Turn off" : "Turn on";
      contrast.setAttribute("aria-pressed", on ? "true" : "false");
    });

    $("#h-notifications").addEventListener("click", function () {
      if (!app.data) { toast("The server has not responded yet.", "error"); return; }
      toast(app.data.ai_available
        ? "Live AI mode: Gemini is configured."
        : "Real AI analysis is unavailable. " + app.data.ai_reason, app.data.ai_available ? "ok" : "warn");
    });
  }

  /* ------------------------------------------------------------------ boot */

  document.addEventListener("DOMContentLoaded", function () {
    bindNavigation();
    bindClock();
    bindFood();
    bindLabs();
    bindNetwork();
    bindSos();
    bindSettings();
    loadState();
    setInterval(loadState, 60000);
  });
})();
