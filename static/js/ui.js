/* ==========================================================================
   NutriSafe AI — shared UI helpers
   DOM helpers, escaping, formatting, toasts, theme control and loading states.
   ========================================================================== */

(function (global) {
  "use strict";

  var THEME_KEY = "nutrisafe-theme";

  function $(selector, scope) {
    return (scope || document).querySelector(selector);
  }

  function $$(selector, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(selector));
  }

  function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatNumber(value, digits) {
    var number = Number(value);
    if (!isFinite(number)) return "—";
    return number.toLocaleString(undefined, {
      minimumFractionDigits: digits || 0,
      maximumFractionDigits: digits === undefined ? 0 : digits
    });
  }

  function formatDate(value, withTime) {
    if (!value) return "—";
    var date = new Date(String(value).replace(" ", "T"));
    if (isNaN(date.getTime())) return String(value);
    var options = { year: "numeric", month: "short", day: "numeric" };
    if (withTime) {
      options.hour = "2-digit";
      options.minute = "2-digit";
    }
    return date.toLocaleString(undefined, options);
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return "";
    var units = ["B", "KB", "MB"];
    var size = Number(bytes);
    var index = 0;
    while (size >= 1024 && index < units.length - 1) {
      size /= 1024;
      index += 1;
    }
    return size.toFixed(index === 0 ? 0 : 1) + " " + units[index];
  }

  function initials(name) {
    return String(name || "?")
      .trim()
      .split(/\s+/)
      .slice(0, 2)
      .map(function (part) { return part.charAt(0).toUpperCase(); })
      .join("");
  }

  /* ---------- Theme ---------- */

  function preferredTheme() {
    try {
      var stored = localStorage.getItem(THEME_KEY);
      if (stored === "light" || stored === "dark") return stored;
    } catch (error) { /* storage blocked */ }
    return global.matchMedia && global.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    $$("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
      button.setAttribute("aria-label", theme === "dark" ? "Switch to light theme" : "Switch to dark theme");
    });
    document.dispatchEvent(new CustomEvent("nutrisafe:theme", { detail: { theme: theme } }));
  }

  function initTheme() {
    applyTheme(preferredTheme());
    $$("[data-theme-toggle]").forEach(function (button) {
      button.addEventListener("click", function () {
        var next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
        try { localStorage.setItem(THEME_KEY, next); } catch (error) { /* ignore */ }
        applyTheme(next);
      });
    });
  }

  /* ---------- Toasts ---------- */

  function toastStack() {
    var stack = $(".toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.className = "toast-stack";
      stack.setAttribute("role", "status");
      stack.setAttribute("aria-live", "polite");
      document.body.appendChild(stack);
    }
    return stack;
  }

  function toast(message, type, timeout) {
    var stack = toastStack();
    var node = document.createElement("div");
    node.className = "toast" + (type ? " toast--" + type : "");
    node.innerHTML = "<span>" + escapeHtml(message) + "</span>";
    stack.appendChild(node);
    var life = timeout || (type === "error" ? 7000 : 4200);
    setTimeout(function () {
      node.style.opacity = "0";
      node.style.transform = "translateY(6px)";
      setTimeout(function () { node.remove(); }, 220);
    }, life);
    return node;
  }

  /* ---------- Loading helpers ---------- */

  function setBusy(button, busy, label) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.originalHtml) button.dataset.originalHtml = button.innerHTML;
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      button.innerHTML = '<span class="spinner" aria-hidden="true"></span><span>' +
        escapeHtml(label || "Working…") + "</span>";
    } else {
      button.disabled = false;
      button.removeAttribute("aria-busy");
      if (button.dataset.originalHtml) {
        button.innerHTML = button.dataset.originalHtml;
        delete button.dataset.originalHtml;
      }
    }
  }

  function skeletonBlock(lines) {
    var html = '<div class="skeleton skeleton--title"></div>';
    for (var i = 0; i < (lines || 3); i += 1) {
      html += '<div class="skeleton skeleton--text" style="width:' + (100 - i * 12) + '%"></div>';
    }
    return html;
  }

  function emptyState(icon, title, text, actionHtml) {
    return (
      '<div class="empty">' +
        (icon || "") +
        '<p class="empty__title">' + escapeHtml(title) + "</p>" +
        '<p class="empty__text">' + escapeHtml(text) + "</p>" +
        (actionHtml || "") +
      "</div>"
    );
  }

  /* ---------- Misc ---------- */

  function debounce(fn, wait) {
    var timer;
    return function () {
      var args = arguments;
      var scope = this;
      clearTimeout(timer);
      timer = setTimeout(function () { fn.apply(scope, args); }, wait || 200);
    };
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function prefersReducedMotion() {
    return global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  /* ---------------------------------------------------------------- errors */

  // Pull the stable error code and the server's retry hint out of an ApiError.
  // detail is either a string, a list of field errors, or the structured
  // {"code","message","retryable"} object the API always uses for failures.
  function describeApiError(error) {
    var detail = error && error.detail;
    var code = "";
    var retryable = false;
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      code = detail.code || "";
      retryable = detail.retryable === true;
    }
    return {
      code: code,
      retryable: retryable,
      message: (error && error.message) || "Something went wrong."
    };
  }

  // Render an accessible failure panel with an optional Retry button.
  // `onRetry` is wired to a real click handler (not an inline attribute) so it
  // can call back into the submitting code and re-run the same request.
  function renderError(host, heading, message, onRetry, retryLabel) {
    if (!host) return;
    host.hidden = false;

    var panel = document.createElement("div");
    panel.className = "alert alert--danger";
    panel.setAttribute("role", "alert");
    panel.innerHTML =
      '<svg class="alert__icon" width="20" height="20" aria-hidden="true">' +
      '<use href="/static/img/icons.svg#i-alert"></use></svg>' +
      "<span><strong>" + escapeHtml(heading) + "</strong> " +
      escapeHtml(message) + "</span>";

    host.innerHTML = "";
    host.appendChild(panel);

    if (typeof onRetry === "function") {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn--primary btn--sm";
      button.style.marginTop = "var(--space-3)";
      button.textContent = retryLabel || "Retry";
      button.addEventListener("click", onRetry);
      host.appendChild(button);
    }
  }

  global.NutriSafeUI = {
    $: $,
    $$: $$,
    escapeHtml: escapeHtml,
    formatNumber: formatNumber,
    formatDate: formatDate,
    formatBytes: formatBytes,
    initials: initials,
    initTheme: initTheme,
    applyTheme: applyTheme,
    toast: toast,
    setBusy: setBusy,
    renderError: renderError,
    describeApiError: describeApiError,
    skeletonBlock: skeletonBlock,
    emptyState: emptyState,
    debounce: debounce,
    clamp: clamp,
    prefersReducedMotion: prefersReducedMotion
  };

  initTheme();
})(window);
