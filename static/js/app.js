/* ==========================================================================
   NutriSafe AI — dashboard controller
   Wires the interface to the existing FastAPI endpoints. No fabricated data:
   every value shown comes from /api/state or an upload response.
   ========================================================================== */

(function () {
  "use strict";

  var UI = window.NutriSafeUI;
  var Api = window.NutriSafeApi;
  var Charts = window.NutriSafeCharts;

  var app = {
    state: null,
    view: "overview",
    scanFile: null,
    labFile: null,
    scanPreviewUrl: null,
    facilities: [],
    userLocation: null,
    selectedFacility: null,
    map: null,
    markers: [],
    cameraStream: null,
    cameraFacingMode: "environment",
    cameraPreviewUrl: null,
    capturePhotoFromCamera: false
  };

  var VIEWS = {
    overview: { title: "Overview", subtitle: "Your latest nutrition and health records." },
    scan: { title: "Scan Meal", subtitle: "Upload a photo and review the analysis." },
    labs: { title: "Lab Reports", subtitle: "Extract markers and read a plain-language summary." },
    facilities: { title: "Nearby Care", subtitle: "Live OpenStreetMap results around your location." },
    emergency: { title: "Emergency", subtitle: "Genuine emergency alert flow with real notifications." },
    settings: { title: "Settings", subtitle: "Local configuration and emergency contacts." }
  };

  /* ======================================================================
     Navigation
     ====================================================================== */

  function showView(name, options) {
    options = options || {};
    if (!VIEWS[name]) name = "overview";
    app.view = name;

    UI.$$(".view").forEach(function (section) {
      section.classList.toggle("is-active", section.id === "view-" + name);
    });

    UI.$$("[data-view]").forEach(function (button) {
      if (button.getAttribute("data-view") === name) {
        button.setAttribute("aria-current", "page");
      } else {
        button.removeAttribute("aria-current");
      }
    });

    var title = UI.$("#viewTitle");
    var subtitle = UI.$("#viewSubtitle");
    if (title) title.textContent = VIEWS[name].title;
    if (subtitle) subtitle.textContent = VIEWS[name].subtitle;

    if (!options.silentHash) {
      history.replaceState(null, "", "#" + name);
    }

    closeSidebar();
    if (name === "overview") renderCharts();
    if (name === "facilities" && app.map) {
      setTimeout(function () { app.map.invalidateSize(); }, 120);
    }
    window.scrollTo({ top: 0, behavior: UI.prefersReducedMotion() ? "auto" : "smooth" });
  }

  function bindNavigation() {
    document.addEventListener("click", function (event) {
      var trigger = event.target.closest("[data-view]");
      if (trigger) {
        event.preventDefault();
        showView(trigger.getAttribute("data-view"));
        return;
      }
      var link = event.target.closest("[data-view-link]");
      if (link) {
        event.preventDefault();
        showView(link.getAttribute("data-view-link"));
      }
    });

    var hash = (location.hash || "").replace("#", "");
    if (hash && VIEWS[hash]) showView(hash, { silentHash: true });

    window.addEventListener("hashchange", function () {
      var next = (location.hash || "").replace("#", "");
      if (next && VIEWS[next] && next !== app.view) showView(next, { silentHash: true });
    });
  }

  function closeSidebar() {
    var sidebar = UI.$("#sidebar");
    var toggle = UI.$("#sidebarToggle");
    if (sidebar) sidebar.classList.remove("is-open");
    if (toggle) toggle.setAttribute("aria-expanded", "false");
    var backdrop = UI.$(".sidebar-backdrop");
    if (backdrop) backdrop.remove();
  }

  function bindSidebar() {
    var toggle = UI.$("#sidebarToggle");
    var sidebar = UI.$("#sidebar");
    if (!toggle || !sidebar) return;

    toggle.addEventListener("click", function () {
      var open = !sidebar.classList.contains("is-open");
      sidebar.classList.toggle("is-open", open);
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      if (open && window.innerWidth <= 980) {
        var backdrop = document.createElement("div");
        backdrop.className = "sidebar-backdrop";
        backdrop.addEventListener("click", closeSidebar);
        document.body.appendChild(backdrop);
      } else {
        var existing = UI.$(".sidebar-backdrop");
        if (existing) existing.remove();
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") closeSidebar();
    });
  }

  /* ======================================================================
     State loading
     ====================================================================== */

  async function loadState(options) {
    options = options || {};
    if (options.silent !== true) {
      UI.$("#statMeals").textContent = "…";
    }

    try {
      app.state = await Api.state();
      renderMode(app.state);
      renderOverview(app.state);
      renderContacts(app.state);
      renderSettings(app.state);
      renderLabHistory(app.state);
      updateSosContext();
    } catch (error) {
      UI.toast(error.message, "error");
      var modeText = UI.$("#modePillText");
      if (modeText) modeText.textContent = "Offline";
      if (UI.$("#statMeals")) UI.$("#statMeals").textContent = "—";
    }
  }

  function renderMode(state) {
    var available = Boolean(state.ai_available);
    var pill = UI.$("#modePillText");
    var pillWrap = UI.$("#modePill");
    if (pill) pill.textContent = available ? "Live AI mode" : "AI unavailable";
    if (pillWrap) {
      pillWrap.classList.toggle("status-pill--demo", !available);
    }

    var provider = state.provider || "gemini";
    var providerLabel = provider === "deepseek" ? "DeepSeek" : (provider === "freellmapi" ? "FreeLLMAPI" : "Gemini");
    var model = state.model || "";
    var configured = "A " + providerLabel + " key is configured" +
      (model ? " (" + model + ")" : "") + "; uploads are sent for analysis.";

    var title = UI.$("#sidebarModeTitle");
    var text = UI.$("#sidebarModeText");
    if (title) title.textContent = available ? "Live AI mode" : "AI unavailable";
    if (text) {
      text.textContent = available
        ? configured
        : (state.ai_reason || "Real AI analysis is unavailable. Uploads are refused instead of returning sample data.");
    }

    var alert = UI.$("#scanModeText");
    if (alert) {
      alert.innerHTML = available
        ? "<strong>Live AI mode.</strong> Your photo is sent to " + UI.escapeHtml(providerLabel) +
          " for analysis and saved to your local meal history."
        : "<strong>Real AI analysis is unavailable.</strong> " +
          UI.escapeHtml(state.ai_reason || "Add an API key in Settings.") +
          " Uploads are refused instead of returning sample results.";
    }
  }

  /* ======================================================================
     Overview
     ====================================================================== */

  function totalsFor(meals) {
    return (meals || []).reduce(function (acc, meal) {
      acc.protein += Number(meal.protein_g) || 0;
      acc.carbs += Number(meal.carbs_g) || 0;
      acc.fat += Number(meal.fat_g) || 0;
      acc.calories += Number(meal.calories) || 0;
      return acc;
    }, { protein: 0, carbs: 0, fat: 0, calories: 0 });
  }

  function renderOverview(state) {
    var meals = state.meals || [];
    var reports = state.reports || [];
    var contacts = state.contacts || [];

    UI.$("#statMeals").textContent = String(meals.length);
    UI.$("#statReports").textContent = String(reports.length);
    UI.$("#statContacts").textContent = String(contacts.length);

    var totals = totalsFor(meals);
    UI.$("#statCalories").textContent = meals.length
      ? Math.round(totals.calories / meals.length).toLocaleString() + " kcal"
      : "—";

    renderCharts();
    renderRecentMeals(meals);
    renderRecentLabs(reports);
  }

  function renderCharts() {
    if (!app.state) return;
    var meals = app.state.meals || [];

    var trendWrap = UI.$("#trendWrap");
    var trendEmpty = UI.$("#trendEmpty");
    var macroWrap = UI.$("#macroWrap");
    var macroEmpty = UI.$("#macroEmpty");

    if (!Charts.available()) {
      if (trendWrap) trendWrap.hidden = true;
      if (macroWrap) macroWrap.hidden = true;
      if (trendEmpty) {
        trendEmpty.hidden = false;
        trendEmpty.innerHTML = UI.emptyState("", "Charts unavailable",
          "The Chart.js library could not load. Connect to the internet and refresh, or read the tables below.");
      }
      if (macroEmpty) {
        macroEmpty.hidden = false;
        macroEmpty.innerHTML = UI.emptyState("", "Charts unavailable",
          "The Chart.js library could not load.");
      }
      return;
    }

    var hasMeals = meals.length > 0;
    var totals = totalsFor(meals);

    if (trendWrap) trendWrap.hidden = !hasMeals;
    if (trendEmpty) {
      trendEmpty.hidden = hasMeals;
      if (!hasMeals) {
        trendEmpty.innerHTML = UI.emptyState("", "No meals logged yet",
          "Scan a meal and the calorie trend will appear here.",
          '<button class="btn btn--primary btn--sm" type="button" data-view-link="scan">Scan a meal</button>');
      }
    }

    if (macroWrap) macroWrap.hidden = !hasMeals;
    if (macroEmpty) {
      macroEmpty.hidden = hasMeals;
      if (!hasMeals) {
        macroEmpty.innerHTML = UI.emptyState("", "No macro data",
          "Protein, carbohydrate and fat totals appear after your first saved analysis.");
      }
    }

    if (hasMeals) {
      Charts.renderTrend(UI.$("#trendCanvas"), meals);
      Charts.renderMacros(UI.$("#macroCanvas"), totals);
    }
  }

  function renderRecentMeals(meals) {
    var host = UI.$("#recentMeals");
    if (!host) return;

    if (!meals.length) {
      host.innerHTML = UI.emptyState("", "No meals yet",
        "Your scanned meals will be listed here with their nutrition summary.",
        '<button class="btn btn--primary btn--sm" type="button" data-view-link="scan">Analyse a meal</button>');
      return;
    }

    var rows = meals.slice(0, 5).map(function (meal) {
      return (
        "<tr>" +
          "<td>" + UI.escapeHtml(meal.dish_name || "Unnamed meal") + "</td>" +
          "<td>" + UI.escapeHtml(UI.formatDate(meal.timestamp, true)) + "</td>" +
          "<td>" + UI.formatNumber(meal.calories) + "</td>" +
          "<td>" + UI.formatNumber(meal.protein_g, 1) + " g</td>" +
        "</tr>"
      );
    }).join("");

    host.innerHTML =
      '<div class="table-wrap"><table class="table">' +
        "<thead><tr><th>Meal</th><th>When</th><th>Calories</th><th>Protein</th></tr></thead>" +
        "<tbody>" + rows + "</tbody>" +
      "</table></div>";
  }

  function renderRecentLabs(reports) {
    var host = UI.$("#recentLabs");
    if (!host) return;

    if (!reports.length) {
      host.innerHTML = UI.emptyState("", "No reports yet",
        "Upload a lab report to see extracted markers and a summary here.",
        '<button class="btn btn--primary btn--sm" type="button" data-view-link="labs">Upload a report</button>');
      return;
    }

    var items = reports.slice(-3).reverse().map(function (report) {
      return (
        '<div class="result-row">' +
          "<span>" + UI.escapeHtml(UI.formatDate(report.report_date)) + "</span>" +
          "<strong>" + UI.escapeHtml(report.recommended_specialty || "General review") + "</strong>" +
        "</div>"
      );
    }).join("");

    host.innerHTML = '<div class="result-list">' + items + "</div>";
  }

  /* ======================================================================
     Food scanning
     ====================================================================== */

  function validateFile(file, allowed, maxBytes) {
    if (!file) return "Choose a file first.";
    if (allowed.indexOf(file.type) === -1) {
      return "Unsupported file type. Allowed: " + allowed.join(", ") + ".";
    }
    if (file.size > maxBytes) {
      return "That file is " + UI.formatBytes(file.size) + "; the limit is " + UI.formatBytes(maxBytes) + ".";
    }
    return "";
  }

  // The backend accepts up to 1 GiB for both images and PDFs. The browser only
  // tries to decode files up to 25 MB; anything larger is streamed to the
  // server, which resizes it on disk without loading the original into RAM.
  var IMAGE_UPLOAD_LIMIT = 1024 * 1024 * 1024;
  var PDF_UPLOAD_LIMIT = 1024 * 1024 * 1024;
  var CLIENT_DECODE_LIMIT = 25 * 1024 * 1024;
  var ALLOWED_IMAGE_TYPES = [
    "image/jpeg", "image/png", "image/webp",
    "image/gif", "image/bmp", "image/tiff"
  ];

  function prepareForUpload(file) {
    if (file.size > CLIENT_DECODE_LIMIT) {
      UI.toast("Large photo: the server will resize it before analysis.", "info");
      return Promise.resolve(file);
    }
    if (!window.ImageUtils || typeof window.ImageUtils.prepareImage !== "function") {
      if (file.size <= IMAGE_UPLOAD_LIMIT) return Promise.resolve(file);
      return Promise.reject(new Error(
        "This browser cannot resize photos. Choose a smaller image."
      ));
    }
    return window.ImageUtils.prepareImage(file, { maxEdge: 1600, quality: 0.85 })
      .then(function (prepared) {
        if (prepared.size > IMAGE_UPLOAD_LIMIT) {
          throw new Error("The optimised photo is still larger than the 1 GB limit.");
        }
        return prepared;
      }, function () {
        // Decoding can fail on unusual formats or low memory. Falling back to
        // the original keeps the feature usable when it is small enough.
        if (file.size <= CLIENT_DECODE_LIMIT) {
          UI.toast("Could not optimise this photo; uploading the original.", "warning");
          return file;
        }
        return file;
      });
  }

  function bindScan() {
    var input = UI.$("#scanFile");
    var form = UI.$("#scanForm");
    var submit = UI.$("#scanSubmit");
    var clear = UI.$("#scanClear");
    var drop = UI.$("#scanDrop");
    var preview = UI.$("#scanPreview");
    var previewImg = UI.$("#scanPreviewImg");
    var previewMeta = UI.$("#scanPreviewMeta");
    if (!input || !form) return;

    var progress = UI.$("#scanProgress");
    var progressBar = UI.$("#scanProgressBar");
    var progressTrack = UI.$("#scanProgressTrack");
    var progressText = UI.$("#scanProgressText");
    var cancel = UI.$("#scanCancel");
    var scanController = null;
    var scanToken = 0;

    function showProgress(label) {
      if (progress) progress.hidden = false;
      if (progressBar) progressBar.style.width = "0%";
      if (progressTrack) progressTrack.setAttribute("aria-valuenow", "0");
      if (progressText) progressText.textContent = label || "Uploading…";
    }

    function updateProgress(loaded, total) {
      if (!total) {
        if (progressText) progressText.textContent = "Uploading…";
        return;
      }
      var pct = Math.min(100, Math.round((loaded / total) * 100));
      if (progressBar) progressBar.style.width = pct + "%";
      if (progressTrack) progressTrack.setAttribute("aria-valuenow", String(pct));
      if (progressText) progressText.textContent = "Uploading… " + pct + "%";
    }

    function hideProgress() {
      if (progress) progress.hidden = true;
    }

    function setFile(file) {
      var problem = validateFile(file, ALLOWED_IMAGE_TYPES, IMAGE_UPLOAD_LIMIT);
      if (problem) {
        UI.toast(problem, "error");
        return;
      }
      var token = ++scanToken;
      submit.disabled = true;
      previewMeta.textContent = file.size > CLIENT_DECODE_LIMIT
        ? "Large photo — the server will resize it…"
        : "Optimising photo…";
      prepareForUpload(file).then(function (prepared) {
        if (token !== scanToken) return;
        app.scanFile = prepared;
        if (app.scanPreviewUrl) URL.revokeObjectURL(app.scanPreviewUrl);
        app.scanPreviewUrl = URL.createObjectURL(prepared);
        previewImg.src = app.scanPreviewUrl;
        previewMeta.textContent = (prepared.name || file.name) + " · " +
          UI.formatBytes(prepared.size) + " · optimised";
        preview.hidden = false;
        submit.disabled = false;
      }).catch(function (error) {
        if (token !== scanToken) return;
        app.scanFile = null;
        submit.disabled = true;
        UI.toast(error.message, "error");
      });
    }

    input.addEventListener("change", function () {
      if (input.files && input.files[0]) setFile(input.files[0]);
    });

    ["dragenter", "dragover"].forEach(function (name) {
      drop.addEventListener(name, function (event) {
        event.preventDefault();
        drop.classList.add("is-dragging");
      });
    });

    ["dragleave", "drop"].forEach(function (name) {
      drop.addEventListener(name, function (event) {
        event.preventDefault();
        drop.classList.remove("is-dragging");
      });
    });

    drop.addEventListener("drop", function (event) {
      var file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) setFile(file);
    });

    if (clear) {
      clear.addEventListener("click", function () {
        scanToken += 1;
        if (scanController) scanController.abort();
        hideProgress();
        app.scanFile = null;
        input.value = "";
        preview.hidden = true;
        submit.disabled = true;
        if (app.scanPreviewUrl) {
          URL.revokeObjectURL(app.scanPreviewUrl);
          app.scanPreviewUrl = null;
        }
      });
    }

    if (cancel) {
      cancel.addEventListener("click", function () {
        if (scanController) scanController.abort();
      });
    }

    var cameraInFlight = false;

    UI.$("#takeCameraPhotoBtn").addEventListener("click", function () {
      if (cameraInFlight) return;
      cameraInFlight = true;
      startCamera();
    });

    UI.$("#cameraSwitchBtn").addEventListener("click", switchCamera);

    UI.$("#cameraCancelBtn").addEventListener("click", function () {
      stopCamera();
      UI.$("#cameraSection").hidden = true;
      UI.$("#dropzone").hidden = false;
      UI.$("#scanFile").style.display = "block";
    });

    UI.$("#cancelCameraBtn").addEventListener("click", function () {
      stopCamera();
      UI.$("#cameraSection").hidden = true;
      UI.$("#dropzone").hidden = false;
      UI.$("#scanFile").style.display = "block";
    });

    UI.$("#scanFile").addEventListener("change", function () {
      if (input.files && input.files[0]) setFile(input.files[0]);
    });

    var scanInFlight = false;

    async function runScan() {
      // One analysis at a time: a double-click must not spend two provider
      // calls or write two meal rows.
      if (scanInFlight) return;
      if (!app.scanFile) {
        UI.toast("Choose a meal photo first.", "warning");
        return;
      }

      scanInFlight = true;
      var controller = new AbortController();
      scanController = controller;
      showProgress("Uploading photo…");
      UI.setBusy(submit, true, "Uploading…");
      var empty = UI.$("#scanEmpty");
      if (empty) empty.hidden = false;
      if (empty) empty.innerHTML = '<div class="skeleton skeleton--block"></div><div class="skeleton skeleton--text"></div><div class="skeleton skeleton--text"></div>';

      try {
        var result = await Api.scanFood(app.scanFile, undefined, {
          signal: controller.signal,
          onProgress: updateProgress
        });
        renderScanResult(result);
        UI.toast("Meal analysed and saved.", "success");
        await loadState({ silent: true });
      } catch (error) {
        if (controller.signal.aborted) {
          UI.toast("Upload cancelled.", "warning");
          return;
        }
        var info = UI.describeApiError(error);
        renderScanError(info, info.retryable ? runScan : null);
        UI.toast(info.message, "error");
      } finally {
        scanInFlight = false;
        scanController = null;
        hideProgress();
        UI.setBusy(submit, false);
      }
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      runScan();
    });
  }

  function renderScanResult(result) {
    var host = UI.$("#scanResult");
    var empty = UI.$("#scanEmpty");
    var badge = UI.$("#scanResultBadge");
    var sub = UI.$("#scanResultSub");
    if (!host) return;

    if (empty) {
      empty.hidden = true;
      empty.innerHTML = "";
    }
    host.hidden = false;

    if (badge) {
      badge.hidden = false;
      badge.className = "badge badge--live";
      badge.textContent = "Saved";
    }
    if (sub) sub.textContent = "Analysed and saved";

    var notice = result.notice
      ? '<div class="alert alert--warning" style="margin-bottom:var(--space-4)">' +
          '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
          "<span>" + UI.escapeHtml(result.notice) + "</span></div>"
      : "";

    // The honest schema is the source of truth; the aliases above are derived
    // from it server-side, so nothing here is computed twice.
    var portion = result.portion_grams;
    var confidence = typeof result.confidence === "number"
      ? Math.round(result.confidence * 100) + "%"
      : "—";
    var ingredients = (result.ingredients || []).slice(0, 6).join(", ");
    var items = (result.food_items || []).map(function (item) {
      return UI.escapeHtml(item.name) +
        (item.portion_grams ? " · " + UI.formatNumber(item.portion_grams) + " g" : "");
    }).join("<br>");

    var recommendations = (result.recommendations || []).length
      ? '<div class="result-list" style="margin-bottom:var(--space-4)">' +
          result.recommendations.slice(0, 4).map(function (tip) {
            return '<div class="result-row" style="align-items:flex-start">' +
              "<span>" + UI.escapeHtml(tip) + "</span></div>";
          }).join("") + "</div>"
      : "";

    host.innerHTML =
      notice +
      "<h4 style=\"margin-bottom:var(--space-1)\">" + UI.escapeHtml(result.dish_name) + "</h4>" +
      "<p class=\"card__sub\" style=\"margin-bottom:var(--space-4)\">" +
        (portion ? "Estimated portion: " + UI.formatNumber(portion) + " g" : "Portion not estimated") +
      "</p>" +
      '<div class="macro-chips" style="margin-bottom:var(--space-4)">' +
        '<span class="chip">Calories <b>' + UI.formatNumber(result.calories) + " kcal</b></span>" +
        '<span class="chip">Protein <b>' + UI.formatNumber(result.protein_g, 1) + " g</b></span>" +
        '<span class="chip">Carbs <b>' + UI.formatNumber(result.carbs_g, 1) + " g</b></span>" +
        '<span class="chip">Fat <b>' + UI.formatNumber(result.fat_g, 1) + " g</b></span>" +
      "</div>" +
      '<div class="result-list" style="margin-bottom:var(--space-4)">' +
        '<div class="result-row"><span>Fibre</span><strong>' + UI.formatNumber(result.fiber_g, 1) + " g</strong></div>" +
        '<div class="result-row"><span>Confidence</span><strong>' + confidence + "</strong></div>" +
        (items ? '<div class="result-row" style="align-items:flex-start"><span>Detected</span><strong style="text-align:right">' + items + "</strong></div>" : "") +
        (ingredients ? '<div class="result-row" style="align-items:flex-start"><span>Ingredients</span><strong style="text-align:right">' + UI.escapeHtml(ingredients) + "</strong></div>" : "") +
      "</div>" +
      recommendations +
      '<div class="alert">' +
        '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
        "<span>" + UI.escapeHtml(result.clinical_summary || "") + "</span>" +
      "</div>" +
      '<p class="field__hint" style="margin-top:var(--space-3)">Estimates only. Nutrition values vary with portion size and preparation.</p>';
  }

  function renderScanError(info, onRetry) {
    var host = UI.$("#scanResult");
    var empty = UI.$("#scanEmpty");
    var badge = UI.$("#scanResultBadge");
    if (empty) empty.hidden = true;
    if (badge) badge.hidden = true;
    UI.renderError(host, "Analysis failed.", info.message, onRetry, "Retry analysis");
  }

  /* ======================================================================
     Lab reports
     ====================================================================== */

  function bindLabs() {
    var input = UI.$("#labFile");
    var form = UI.$("#labForm");
    var submit = UI.$("#labSubmit");
    var clear = UI.$("#labClear");
    var preview = UI.$("#labPreview");
    var meta = UI.$("#labPreviewMeta");
    var dateInput = UI.$("#labDate");
    if (!input || !form) return;

    if (dateInput) dateInput.value = new Date().toISOString().slice(0, 10);

    var progress = UI.$("#labProgress");
    var progressBar = UI.$("#labProgressBar");
    var progressTrack = UI.$("#labProgressTrack");
    var progressText = UI.$("#labProgressText");
    var cancel = UI.$("#labCancel");
    var labController = null;
    var labToken = 0;

    function showProgress(label) {
      if (progress) progress.hidden = false;
      if (progressBar) progressBar.style.width = "0%";
      if (progressTrack) progressTrack.setAttribute("aria-valuenow", "0");
      if (progressText) progressText.textContent = label || "Uploading…";
    }

    function updateProgress(loaded, total) {
      if (!total) {
        if (progressText) progressText.textContent = "Uploading…";
        return;
      }
      var pct = Math.min(100, Math.round((loaded / total) * 100));
      if (progressBar) progressBar.style.width = pct + "%";
      if (progressTrack) progressTrack.setAttribute("aria-valuenow", String(pct));
      if (progressText) progressText.textContent = "Uploading… " + pct + "%";
    }

    function hideProgress() {
      if (progress) progress.hidden = true;
    }

    function setFile(file) {
      var isPdf = file.type === "application/pdf";
      var problem = validateFile(file,
        ALLOWED_IMAGE_TYPES.concat(["application/pdf"]),
        isPdf ? PDF_UPLOAD_LIMIT : IMAGE_UPLOAD_LIMIT);
      if (problem) {
        UI.toast(problem, "error");
        return;
      }
      var token = ++labToken;
      submit.disabled = true;
      meta.textContent = "Preparing report…";
      preview.hidden = false;
      var ready = isPdf ? Promise.resolve(file) : prepareForUpload(file);
      ready.then(function (prepared) {
        if (token !== labToken) return;
        app.labFile = prepared;
        meta.textContent = (prepared.name || file.name) + " · " + UI.formatBytes(prepared.size);
        submit.disabled = false;
      }).catch(function (error) {
        if (token !== labToken) return;
        app.labFile = null;
        submit.disabled = true;
        UI.toast(error.message, "error");
      });
    }

    input.addEventListener("change", function () {
      if (input.files && input.files[0]) setFile(input.files[0]);
    });

    if (clear) {
      clear.addEventListener("click", function () {
        labToken += 1;
        if (labController) labController.abort();
        hideProgress();
        app.labFile = null;
        input.value = "";
        preview.hidden = true;
        submit.disabled = true;
      });
    }

    if (cancel) {
      cancel.addEventListener("click", function () {
        if (labController) labController.abort();
      });
    }

    var labInFlight = false;

    async function runLab() {
      // One report at a time, same as the food scan.
      if (labInFlight) return;
      if (!app.labFile) {
        UI.toast("Choose a report file first.", "warning");
        return;
      }
      if (!dateInput.value) {
        UI.toast("Choose the report date.", "warning");
        dateInput.focus();
        return;
      }

      labInFlight = true;
      var controller = new AbortController();
      labController = controller;
      showProgress("Uploading report…");
      UI.setBusy(submit, true, "Uploading…");
      UI.$("#labResult").innerHTML = '<div class="skeleton skeleton--block"></div><div class="skeleton skeleton--text"></div>';

      try {
        var result = await Api.analyzeLab(app.labFile, dateInput.value, undefined, {
          signal: controller.signal,
          onProgress: updateProgress
        });
        renderLabResult(result);
        UI.toast("Report analysed and saved.", "success");
        await loadState({ silent: true });
      } catch (error) {
        if (controller.signal.aborted) {
          UI.toast("Upload cancelled.", "warning");
          return;
        }
        var info = UI.describeApiError(error);
        UI.renderError(UI.$("#labResult"), "Could not read the report.",
          info.message, info.retryable ? runLab : null, "Retry reading the report");
        UI.toast(info.message, "error");
      } finally {
        labInFlight = false;
        labController = null;
        hideProgress();
        UI.setBusy(submit, false);
      }
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      runLab();
    });
  }

  /* ======================================================================
     Camera capture
     ====================================================================== */

  function startCamera() {
    var video = UI.$("#cameraPreview");
    if (!video) return;

    var constraints = {
      video: {
        facingMode: app.cameraFacingMode,
        width: { ideal: 1920 },
        height: { ideal: 1080 }
      }
    };

    try {
      app.cameraStream = async function () {
        return await navigator.mediaDevices.getUserMedia(constraints);
      }();

      app.cameraStream.then(function (stream) {
        video.srcObject = stream;
        video.hidden = false;
        UI.toast("Camera active — use the 'Take Photo' button to capture.", "success");
      }).catch(function (err) {
        UI.toast("Could not start camera: " + err.message, "error");
        if (app.cameraFacingMode === "environment") {
          // Try with user-facing camera
          app.cameraFacingMode = "user";
          startCamera();
        } else {
          UI.toast("No camera available on this device. Use the file input to choose a photo.", "warning");
        }
      });
    } catch (err) {
      UI.toast("Camera not available. Use the file input instead.", "warning");
      if (input) input.style.display = "block";
    }
  }

  function capturePhoto() {
    var video = UI.$("#cameraPreview");
    var canvas = UI.$("#captureCanvas");
    var captureBtn = UI.$("#capturePhotoBtn");

    if (!video || !canvas) return;

    if (video.srcObject) {
      var context = canvas.getContext("2d");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      context.drawImage(video, 0, 0, canvas.width, canvas.height);

      // Convert canvas to JPEG blob using existing pipeline
      canvas.toBlob(function (blob) {
        if (!blob) {
          UI.toast("Could not capture photo.", "error");
          return;
        }

        var file = new File([blob], "captured.jpg", { type: "image/jpeg" });
        // Reuse the existing prepareForUpload pipeline
        prepareForUpload(file).then(function (prepared) {
          app.scanFile = prepared;
          if (app.scanPreviewUrl) URL.revokeObjectURL(app.scanPreviewUrl);
          app.scanPreviewUrl = URL.createObjectURL(prepared);
          UI.$("#scanPreviewImg").src = app.scanPreviewUrl;
          UI.$("#scanPreview").hidden = false;
          UI.toast("Photo captured from camera.", "success");
          stopCamera();
        }).catch(function (error) {
          UI.toast("Upload preparation failed: " + error.message, "error");
        });
      }, "image/jpeg", 0.85);
    }
  }

  function switchCamera() {
    if (app.cameraFacingMode === "environment") {
      app.cameraFacingMode = "user";
    } else {
      app.cameraFacingMode = "environment";
    }
    stopCamera();
    startCamera();
  }

  function stopCamera() {
    if (app.cameraStream) {
      app.cameraStream.getTracks().forEach(function (track) {
        track.stop();
      });
      app.cameraStream = null;
    }
    var video = UI.$("#cameraPreview");
    if (video) {
      video.hidden = true;
      video.srcObject = null;
    }
    UI.toast("Camera stopped.", "info");
  }

  function renderLabResult(result) {
    var host = UI.$("#labResult");
    var sub = UI.$("#labResultSub");
    var badge = UI.$("#labResultBadge");
    if (!host) return;

    if (sub) sub.textContent = "Extracted and saved";
    if (badge) {
      badge.hidden = false;
      badge.className = "badge badge--live";
      badge.textContent = "Saved";
    }

    var notice = result.notice
      ? '<div class="alert alert--warning" style="margin-bottom:var(--space-4)">' +
          '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
          "<span>" + UI.escapeHtml(result.notice) + "</span></div>"
      : "";

    var rows = (result.metrics || []).map(function (metric) {
      return (
        "<tr>" +
          "<td>" + UI.escapeHtml(metric.name) + "</td>" +
          "<td>" + UI.escapeHtml(String(metric.value)) + " " + UI.escapeHtml(metric.unit || "") + "</td>" +
          "<td>" + statusBadge(metric.status) + "</td>" +
          "<td>" + UI.escapeHtml(metric.ref_range || "—") + "</td>" +
        "</tr>"
      );
    }).join("");

    var foods = (result.recommended_foods || []).map(function (item) {
      return (
        '<div class="result-row" style="align-items:flex-start">' +
          "<span style=\"flex:1\"><strong>" + UI.escapeHtml(item.foods) + "</strong><br>" +
          UI.escapeHtml(item.clinical_reason || "") + "</span>" +
          "<span class=\"badge badge--info\">" + UI.escapeHtml(item.biomarker_target || "General") + "</span>" +
        "</div>"
      );
    }).join("");

    var summary = result.report_summary
      ? '<div class="alert" style="margin-bottom:var(--space-4)">' +
          '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
          "<span>" + UI.escapeHtml(result.report_summary) + "</span></div>"
      : "";

    var confidence = typeof result.confidence === "number"
      ? " Extraction confidence: " + Math.round(result.confidence * 100) + "%."
      : "";

    host.innerHTML =
      notice +
      summary +
      '<div class="table-wrap" style="margin-bottom:var(--space-4)">' +
        '<table class="table"><thead><tr><th>Marker</th><th>Value</th><th>Status</th><th>Reference</th></tr></thead>' +
        "<tbody>" + rows + "</tbody></table></div>" +
      '<div class="alert" style="margin-bottom:var(--space-4)">' +
        '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
        "<span>" + UI.escapeHtml(result.ai_clinical_analysis || "") + "</span></div>" +
      (foods ? '<h4 style="margin-bottom:var(--space-2)">Suggested foods</h4><div class="result-list">' + foods + "</div>" : "") +
      '<p class="field__hint" style="margin-top:var(--space-3)">' +
        "Suggested specialty: " + UI.escapeHtml(result.recommended_specialty || "General physician") +
        ". Values are reproduced exactly as reported." + confidence +
        " This is not a diagnosis." +
      "</p>";
  }

  function renderLabHistory(state) {
    var host = UI.$("#labHistory");
    if (!host) return;
    var reports = state.reports || [];

    if (!reports.length) {
      host.innerHTML = UI.emptyState("", "No saved reports",
        "Reports analysed with a Gemini key are stored here. Demo results are not saved.");
      return;
    }

    var rows = reports.slice().reverse().map(function (report) {
      var markerCount = (report.metrics || []).length;
      return (
        "<tr>" +
          "<td>" + UI.escapeHtml(UI.formatDate(report.report_date)) + "</td>" +
          "<td>" + markerCount + " marker" + (markerCount === 1 ? "" : "s") + "</td>" +
          "<td>" + UI.escapeHtml(report.recommended_specialty || "—") + "</td>" +
          "<td>" + UI.escapeHtml((report.ai_clinical_analysis || "").slice(0, 90)) + "…</td>" +
        "</tr>"
      );
    }).join("");

    host.innerHTML =
      '<div class="table-wrap"><table class="table">' +
        "<thead><tr><th>Date</th><th>Markers</th><th>Specialty</th><th>Summary</th></tr></thead>" +
        "<tbody>" + rows + "</tbody></table></div>";
  }

  /* ======================================================================
     Nearby facilities (live Overpass)
     ====================================================================== */

  function bindFacilities() {
    var button = UI.$("#locateBtn");
    if (!button) return;

    button.addEventListener("click", locateFacilities);

    UI.$("#facilityList").innerHTML = UI.emptyState("", "No location yet",
      "Choose “Find facilities near me” to query OpenStreetMap within 3 km.");
  }

  function setFacilitySource(text, kind) {
    var badge = UI.$("#facilitySource");
    if (!badge) return;
    badge.textContent = text;
    badge.className = "badge " + (kind || "");
  }

  async function locateFacilities() {
    var button = UI.$("#locateBtn");
    var list = UI.$("#facilityList");

    if (!navigator.geolocation) {
      UI.toast("This browser does not support location access.", "error");
      return;
    }

    UI.setBusy(button, true, "Locating…");
    list.innerHTML = '<div class="skeleton skeleton--block"></div>';
    setFacilitySource("Locating…", "badge--info");

    navigator.geolocation.getCurrentPosition(
      async function (position) {
        var lat = position.coords.latitude;
        var lng = position.coords.longitude;
        app.userLocation = { lat: lat, lng: lng };
        updateSosContext();
        try {
          var data = await Api.nearbyMedical(lat, lng);
          renderFacilities(data, lat, lng);
        } catch (error) {
          list.innerHTML = UI.emptyState("", "Lookup failed", error.message,
            '<button class="btn btn--subtle btn--sm" type="button" id="retryFacilities">Try again</button>');
          bindRetry();
          setFacilitySource("Unavailable", "badge--danger");
          UI.toast(error.message, "error");
        } finally {
          UI.setBusy(button, false);
        }
      },
      function (error) {
        UI.setBusy(button, false);
        var message = error.code === error.PERMISSION_DENIED
          ? "Location permission was denied. Allow it in your browser settings and try again."
          : "Could not determine your location. Check GPS or network access.";
        list.innerHTML = UI.emptyState("", "Location unavailable", message,
          '<button class="btn btn--subtle btn--sm" type="button" id="retryFacilities">Try again</button>');
        bindRetry();
        setFacilitySource("No location", "badge--danger");
      },
      { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 }
    );
  }

  function bindRetry() {
    var retry = UI.$("#retryFacilities");
    if (retry) retry.addEventListener("click", locateFacilities);
  }

  function renderFacilities(data, lat, lng) {
    var list = UI.$("#facilityList");
    var facilities = data.top_3_matches || [];
    app.facilities = facilities;
    if (app.selectedFacility && !facilities.some(function (facility) {
      return facility.name === app.selectedFacility.name;
    })) {
      app.selectedFacility = null;
    }

    if (data.source === "overpass" || data.source === "nominatim") {
      var label = data.source_label || "OpenStreetMap";
      setFacilitySource((data.cached ? "Cached · " : "Live · ") + label, "badge--live");
    } else {
      setFacilitySource("Unavailable", "badge--danger");
    }

    if (!facilities.length) {
      list.innerHTML = UI.emptyState("", "No facilities found",
        data.error || "OpenStreetMap returned no hospitals, clinics or pharmacies within 3 km.",
        '<button class="btn btn--subtle btn--sm" type="button" id="retryFacilities">Try again</button>');
      bindRetry();
      renderMap(lat, lng, []);
      return;
    }

    list.innerHTML = '<div class="facility-list">' + facilities.map(function (facility, index) {
      var selected = app.selectedFacility && app.selectedFacility.name === facility.name;
      return (
        '<div class="facility' + (selected ? " facility--selected" : "") + '">' +
          '<div class="facility__icon"><svg width="20" height="20" aria-hidden="true">' +
            '<use href="/static/img/icons.svg#i-pin"></use></svg></div>' +
          "<div>" +
            '<p class="facility__name">' + UI.escapeHtml(facility.name) + "</p>" +
            '<p class="facility__meta">' +
              UI.escapeHtml(facility.facility_type) +
              " · " + UI.formatNumber(facility.distance_km, 1) + " km" +
              (facility.address ? " · " + UI.escapeHtml(facility.address) : "") +
              (facility.phone ? " · " + UI.escapeHtml(facility.phone) : " · no phone listed") +
            "</p>" +
          "</div>" +
          '<div class="facility__actions">' +
            '<a class="btn btn--subtle btn--sm" href="' + UI.escapeHtml(facility.maps_url) +
              '" target="_blank" rel="noopener noreferrer">Directions</a>' +
            (facility.phone
              ? '<a class="btn btn--ghost btn--sm" href="tel:' + UI.escapeHtml(facility.phone.replace(/\s+/g, "")) + '">Call</a>'
              : "") +
            '<button class="btn btn--ghost btn--sm" type="button" data-facility="' + index + '">' +
              (selected ? "Selected for SOS" : "Use for SOS") + "</button>" +
          "</div>" +
        "</div>"
      );
    }).join("") + "</div>";

    UI.$$("[data-facility]").forEach(function (button) {
      button.addEventListener("click", function () {
        var index = Number(button.getAttribute("data-facility"));
        app.selectedFacility = facilities[index] || null;
        renderFacilities(data, lat, lng);
        updateSosContext();
        if (app.selectedFacility) {
          UI.toast(app.selectedFacility.name + " selected for emergency alert.", "warning");
        }
      });
    });

    renderMap(lat, lng, facilities);

    var hint = UI.$("#facilityHint");
    if (hint && data.fetched_at) {
      hint.textContent = "Updated " + UI.formatDate(data.fetched_at, true) +
        " · " + (data.total_found || facilities.length) + " matches within " +
        (data.radius_km || 3) + " km.";
    }
  }

  function renderMap(lat, lng, facilities) {
    var host = UI.$("#map");
    if (!host) return;

    if (typeof window.L === "undefined") {
      host.innerHTML = '<div class="empty" style="height:100%;border:0">' +
        '<p class="empty__title">Map unavailable</p>' +
        '<p class="empty__text">Leaflet could not load. The facility list is still available.</p></div>';
      return;
    }

    if (!app.map) {
      app.map = window.L.map(host, { scrollWheelZoom: false }).setView([lat, lng], 14);
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
      }).addTo(app.map);
    } else {
      app.map.setView([lat, lng], 14);
    }

    app.markers.forEach(function (marker) { marker.remove(); });
    app.markers = [];

    var you = window.L.circleMarker([lat, lng], {
      radius: 7,
      color: "#328BFF",
      fillColor: "#328BFF",
      fillOpacity: 0.9,
      weight: 3
    }).addTo(app.map).bindPopup("Your approximate location");
    app.markers.push(you);

    facilities.forEach(function (facility) {
      var marker = window.L.marker([facility.lat, facility.lng])
        .addTo(app.map)
        .bindPopup(
          "<strong>" + UI.escapeHtml(facility.name) + "</strong><br>" +
          UI.escapeHtml(facility.facility_type) + " · " +
          UI.formatNumber(facility.distance_km, 1) + " km"
        );
      app.markers.push(marker);
    });

    setTimeout(function () { app.map.invalidateSize(); }, 150);
  }

  /* ======================================================================
     Emergency alert flow
     ====================================================================== */

  function renderContacts(state) {
    var contacts = state.contacts || [];

    var list = UI.$("#contactList");
    if (list) {
      list.innerHTML = contacts.length
        ? contacts.map(function (contact) {
            return (
              '<div class="contact-row">' +
                '<span class="contact-row__avatar">' + UI.escapeHtml(UI.initials(contact.name)) + "</span>" +
                "<div>" +
                  '<div class="contact-row__name">' + UI.escapeHtml(contact.name || "Unnamed") + "</div>" +
                  '<div class="contact-row__meta">' + UI.escapeHtml(contact.relation || "—") +
                    " · " + UI.escapeHtml(contact.phone || "no number") + "</div>" +
                "</div>" +
                '<span class="contact-row__status">' + UI.escapeHtml(contact.last_status || "Standby") + "</span>" +
              "</div>"
            );
          }).join("")
        : UI.emptyState("", "No contacts", "Add emergency contacts in Settings.");
    }

    var editor = UI.$("#contactsEditor");
    if (editor) {
      editor.innerHTML = contacts.map(function (contact) {
        return (
          '<div class="card" style="padding:var(--space-4);margin-bottom:var(--space-3)">' +
            '<div class="row" style="margin-bottom:var(--space-2)">' +
              '<span class="badge badge--accent">Slot ' + UI.escapeHtml(contact.slot) + "</span>" +
              '<span class="card__sub" style="margin:0">' + UI.escapeHtml(contact.last_status || "Standby") + "</span>" +
            "</div>" +
            '<label class="field" style="margin-bottom:var(--space-2)">' +
              '<span class="field__label">Name</span>' +
              '<input class="input" data-contact="' + contact.slot + '" data-field="name" value="' +
                UI.escapeHtml(contact.name || "") + '">' +
            "</label>" +
            '<label class="field" style="margin-bottom:var(--space-2)">' +
              '<span class="field__label">Relation</span>' +
              '<input class="input" data-contact="' + contact.slot + '" data-field="relation" value="' +
                UI.escapeHtml(contact.relation || "") + '">' +
            "</label>" +
            '<label class="field" style="margin-bottom:0">' +
              '<span class="field__label">Phone</span>' +
              '<input class="input" type="tel" data-contact="' + contact.slot + '" data-field="phone" value="' +
                UI.escapeHtml(contact.phone || "") + '">' +
            "</label>" +
          "</div>"
        );
      }).join("");
    }
  }

  function updateSosContext() {
    var host = UI.$("#sosContext");
    if (!host) return;
    if (!app.userLocation) {
      host.className = "alert alert--info";
      host.innerHTML = '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
        "<span>No location yet. Open <strong>Nearby Care</strong>, run a lookup, then choose <strong>Use for SOS</strong> on a facility.</span>";
      return;
    }
    var locationText = app.userLocation.lat.toFixed(4) + ", " + app.userLocation.lng.toFixed(4);
    var accuracyText = "";
    if (app.userLocation.accuracy) {
      accuracyText = " · accuracy ±" + Math.round(app.userLocation.accuracy) + " m";
    }
    var timeText = "";
    if (app.userLocation.timestamp) {
      timeText = " · updated " + UI.formatDate(app.userLocation.timestamp, true);
    }
    if (!app.selectedFacility) {
      host.className = "alert alert--warning";
      host.innerHTML = '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
        "<span>Location: <strong>" + UI.escapeHtml(locationText) + "</strong>" +
        UI.escapeHtml(accuracyText) + UI.escapeHtml(timeText) +
        ". Choose a real nearby facility with <strong>Use for SOS</strong> before recording an alert.</span>";
      return;
    }
    host.className = "alert alert--info";
    host.innerHTML = '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
      "<span>Location: <strong>" + UI.escapeHtml(locationText) + "</strong>" +
      UI.escapeHtml(accuracyText) + UI.escapeHtml(timeText) +
      " · Facility: <strong>" + UI.escapeHtml(app.selectedFacility.name) + "</strong> (" +
      UI.formatNumber(app.selectedFacility.distance_km, 1) + " km).</span>";
  }

  function bindEmergency() {
    var sos = UI.$("#sosBtn");
    var cancel = UI.$("#cancelBtn");
    var copy = UI.$("#copyMsg");

    if (sos) {
      sos.addEventListener("click", async function () {
        if (!app.userLocation) {
          UI.toast("Run a Nearby Care lookup first so your real location can be included.", "error");
          return;
        }
        if (!app.selectedFacility) {
          UI.toast("Choose one of the real nearby facilities with “Use for SOS” first.", "error");
          return;
        }
        var proceed = window.confirm(
          "Create a genuine emergency alert?\n\nThis will record your real GPS location and selected facility, and if an SMS webhook is configured it will notify your contacts via webhook. NutriSafe does NOT contact emergency services or dispatch an ambulance.",
          "Confirm genuine emergency"
        );
        if (!proceed) return;

        sos.classList.add("sos-active");
        UI.setBusy(sos, true, "Sending alert…");
        try {
          var result = await Api.emergencyDispatch({
            reason: "Genuine SOS from dashboard",
            user_lat: app.userLocation.lat,
            user_lng: app.userLocation.lng,
            hosp_lat: app.selectedFacility.lat,
            hosp_lng: app.selectedFacility.lng,
            hosp_name: app.selectedFacility.name
          });
          var preview = UI.$("#msgPreview");
          if (preview) preview.value = result.message_text || "";
          var host = UI.$("#dispatchResult");
          if (host) {
            host.innerHTML =
              '<div class="alert alert--warning">' +
                '<svg class="alert__icon" width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-info"></use></svg>' +
                "<span><strong>Alert recorded.</strong> " + UI.escapeHtml(result.notice || "") +
                "<br>Contacts updated: " + (result.dispatched || []).length +
                " · webhook accepted: " + (result.webhook_accepted ? "yes" : "no") +
                " · delivery confirmed: " + (result.delivery_confirmed ? "yes" : "no") + "</span>" +
              "</div>";
          }
          UI.toast("Emergency alert recorded. " + (result.webhook_accepted ? "Webhook accepted the notification." : "No external notification was sent."), result.webhook_accepted ? "success" : "warn");
          await loadState({ silent: true });
        } catch (error) {
          UI.toast(error.message, "error");
        } finally {
          UI.setBusy(sos, false);
        }
      });
    }

    if (cancel) {
      cancel.addEventListener("click", async function () {
        try {
          await Api.cancelEmergency();
          sos.classList.remove("sos-active");
          UI.toast("Contact statuses reset to standby.", "success");
          await loadState({ silent: true });
        } catch (error) {
          UI.toast(error.message, "error");
        }
      });
    }

    // Call 112 button
    var call112 = UI.$("#call112Btn");
    if (call112) {
      call112.addEventListener("click", function () {
        if (!app.userLocation) {
          UI.toast("Run a Nearby Care lookup first to get your location.", "error");
          return;
        }
        if (!app.selectedFacility) {
          UI.toast("Choose a facility first.", "error");
          return;
        }
        var ok = window.confirm("Call 112 emergency services now?");
        if (!ok) return;
        window.location.href = "tel:112";
      });
    }

    if (copy) {
      copy.addEventListener("click", async function () {
        var preview = UI.$("#msgPreview");
        if (!preview || !preview.value) {
          UI.toast("Run the emergency alert first to generate message text.", "warning");
          return;
        }
        try {
          await navigator.clipboard.writeText(preview.value);
          UI.toast("Message text copied.", "success");
        } catch (error) {
          preview.select();
          UI.toast("Press Ctrl/Cmd + C to copy the selected text.", "warning");
        }
      });
    }
  }

  /* ======================================================================
     Settings
     ====================================================================== */

  function syncProviderFields() {
    var select = UI.$("#aiProvider");
    if (!select) return;
    var provider = select.value || "gemini";
    var gemini = UI.$("#geminiFields");
    var freellm = UI.$("#freellmapiFields");
    if (gemini) gemini.style.display = provider === "gemini" ? "" : "none";
    if (freellm) freellm.style.display = provider === "freellmapi" ? "" : "none";
  }

  function providerLabel(provider) {
    if (provider === "freellmapi") return "FreeLLMAPI";
    if (provider === "deepseek") return "DeepSeek";
    return "Gemini";
  }

  function renderSettings(state) {
    var provider = state.provider || "gemini";
    var select = UI.$("#aiProvider");
    if (select) select.value = provider;

    var keyHint = UI.$("#keyHint");
    if (keyHint) {
      keyHint.textContent = state.has_gemini_key
        ? "A Gemini key is saved. Leave blank to keep it."
        : "No Gemini key saved — real analysis is unavailable until you add one.";
    }

    var freellmHint = UI.$("#freellmKeyHint");
    if (freellmHint) {
      freellmHint.textContent = state.has_freellm_key
        ? "A FreeLLMAPI key is saved. Leave blank to keep it."
        : "No FreeLLMAPI key saved. Paste the Bearer token, or set FREELLM_API_KEY.";
    }

    var baseUrl = UI.$("#freellmBaseUrl");
    if (baseUrl) baseUrl.value = state.freellm_base_url || "";
    var model = UI.$("#freellmModel");
    if (model) model.value = state.freellm_model || "";

    var webhook = UI.$("#smsWebhook");
    if (webhook) webhook.value = state.sms_webhook || "";

    var auto = UI.$("#autoOpenWa");
    if (auto) auto.checked = Boolean(state.auto_open_wa);

    syncProviderFields();
  }

  function bindApiKeyControls() {
    var saveKey = UI.$("#saveKey");
    var testKey = UI.$("#testKey");
    var resetKey = UI.$("#resetKey");
    var freellmTest = UI.$("#freellmTestKey");

    function currentProvider() {
      var select = UI.$("#aiProvider");
      return (select && select.value) || (app.state && app.state.provider) || "gemini";
    }

    function readGeminiKey() {
      var input = UI.$("#geminiKey");
      return input ? input.value.trim() : "";
    }

    function readFreellmKey() {
      var input = UI.$("#freellmKey");
      return input ? input.value.trim() : "";
    }

    async function doSaveSettings() {
      var provider = currentProvider();
      var label = providerLabel(provider);
      var payload = { provider: provider };

      if (provider === "gemini") {
        var geminiKey = readGeminiKey();
        if (!geminiKey) {
          UI.toast("Paste a Gemini API key first.", "warn");
          UI.$("#geminiKey").focus();
          return;
        }
        payload.gemini_key = geminiKey;
      } else if (provider === "freellmapi") {
        payload.freellm_key = readFreellmKey();
        payload.freellm_base_url = UI.$("#freellmBaseUrl").value.trim();
        payload.freellm_model = UI.$("#freellmModel").value.trim();
      } else {
        UI.toast("DeepSeek keys are environment-only; nothing is stored in the browser.", "warn");
        return;
      }

      UI.setBusy(saveKey, true, "Saving…");
      try {
        await Api.saveSettings(payload);
        UI.$("#geminiKey").value = "";
        UI.$("#freellmKey").value = "";
        UI.toast(label + " settings saved.", "success");
        await loadState({ silent: true });
      } catch (error) {
        UI.toast(error.message || "Error saving settings.", "error");
      } finally {
        UI.setBusy(saveKey, false);
      }
    }

    async function doTestKey(provider) {
      provider = provider || currentProvider();
      var key = provider === "gemini" ? readGeminiKey() : (provider === "freellmapi" ? readFreellmKey() : "");
      UI.setBusy(testKey, true, "Testing…");
      try {
        var result = await Api.verifyApiKey(key, provider);
        UI.toast(result.message, result.valid ? "success" : "error");
      } catch (error) {
        UI.toast(error.message || "Error verifying key.", "error");
      } finally {
        UI.setBusy(testKey, false);
      }
    }

    async function doResetKey() {
      var provider = currentProvider();
      if (!window.confirm("Clear the stored " + providerLabel(provider) + " key from the local database? A server-side environment key is not affected.")) {
        return;
      }
      UI.setBusy(resetKey, true, "Resetting…");
      try {
        var result = await Api.resetApiKey(provider);
        UI.$("#geminiKey").value = "";
        UI.$("#freellmKey").value = "";
        UI.toast(result.message || "Key cleared.", "success");
        await loadState({ silent: true });
      } catch (error) {
        UI.toast(error.message || "Error clearing key.", "error");
      } finally {
        UI.setBusy(resetKey, false);
      }
    }

    if (saveKey) saveKey.addEventListener("click", doSaveSettings);
    if (testKey) testKey.addEventListener("click", function () { doTestKey(); });
    if (resetKey) resetKey.addEventListener("click", doResetKey);
    if (freellmTest) {
      freellmTest.addEventListener("click", async function () {
        UI.setBusy(freellmTest, true, "Testing…");
        try {
          var result = await Api.verifyApiKey(readFreellmKey(), "freellmapi");
          UI.toast(result.message, result.valid ? "success" : "error");
        } catch (error) {
          UI.toast(error.message || "Error verifying key.", "error");
        } finally {
          UI.setBusy(freellmTest, false);
        }
      });
    }
  }

  function bindSettings() {
    var form = UI.$("#settingsForm");
    if (!form) return;

    var providerSelect = UI.$("#aiProvider");
    if (providerSelect) providerSelect.addEventListener("change", syncProviderFields);

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      var submit = UI.$("#saveSettings");
      var contacts = UI.$$("[data-contact]").reduce(function (acc, input) {
        var slot = Number(input.getAttribute("data-contact"));
        var field = input.getAttribute("data-field");
        var entry = acc.filter(function (item) { return item.slot === slot; })[0];
        if (!entry) {
          entry = { slot: slot };
          acc.push(entry);
        }
        entry[field] = input.value.trim();
        return acc;
      }, []);

      var provider = providerSelect ? providerSelect.value : "gemini";
      var payload = {
        provider: provider,
        freellm_base_url: UI.$("#freellmBaseUrl").value.trim(),
        freellm_model: UI.$("#freellmModel").value.trim(),
        sms_webhook: UI.$("#smsWebhook").value,
        auto_open_wa: UI.$("#autoOpenWa").checked,
        contacts: contacts
      };
      var geminiKey = UI.$("#geminiKey").value.trim();
      var freellmKey = UI.$("#freellmKey").value.trim();
      if (geminiKey) payload.gemini_key = geminiKey;
      if (freellmKey) payload.freellm_key = freellmKey;

      UI.setBusy(submit, true, "Saving…");
      try {
        await Api.saveSettings(payload);
        UI.$("#geminiKey").value = "";
        UI.$("#freellmKey").value = "";
        UI.toast("Settings saved to the local database.", "success");
        await loadState({ silent: true });
      } catch (error) {
        UI.toast(error.message, "error");
      } finally {
        UI.setBusy(submit, false);
      }
    });
  }

  /* ======================================================================
     Boot
     ====================================================================== */

  function bindMisc() {
    var refresh = UI.$("#refreshOverview");
    if (refresh) {
      refresh.addEventListener("click", function () {
        loadState().then(function () { UI.toast("Overview refreshed.", "success"); });
      });
    }

    document.addEventListener("nutrisafe:theme", function () {
      if (app.state && app.view === "overview") renderCharts();
    });
  }

  function initEmptyStates() {
    var scanEmpty = UI.$("#scanEmpty");
    if (scanEmpty) {
      scanEmpty.innerHTML = UI.emptyState("", "No analysis yet",
        "Choose a meal photo and press “Analyse meal”. Results appear here.");
    }

    var labResult = UI.$("#labResult");
    if (labResult) {
      labResult.innerHTML = UI.emptyState("", "No report analysed yet",
        "Upload a lab report to extract markers and read a summary.");
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindNavigation();
    bindSidebar();
    bindScan();
    bindLabs();
    bindFacilities();
    bindEmergency();
    bindApiKeyControls();
    bindSettings();
    bindMisc();
    initEmptyStates();
    loadState();
  });
})();
