/* ==========================================================================
   NutriSafe AI — landing page behaviour
   Mobile navigation, footer year and an honest demo-mode indicator.
   ========================================================================== */

(function () {
  "use strict";

  var UI = window.NutriSafeUI;
  var navToggle = UI.$("#navToggle");
  var siteNav = UI.$("#siteNav");

  if (navToggle && siteNav) {
    navToggle.addEventListener("click", function () {
      var open = siteNav.classList.toggle("is-open");
      navToggle.setAttribute("aria-expanded", open ? "true" : "false");
      navToggle.setAttribute("aria-label", open ? "Close menu" : "Open menu");
      navToggle.innerHTML = open
        ? '<svg width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-close"></use></svg>'
        : '<svg width="20" height="20" aria-hidden="true"><use href="/static/img/icons.svg#i-menu"></use></svg>';
    });

    siteNav.addEventListener("click", function (event) {
      if (event.target.tagName === "A") {
        siteNav.classList.remove("is-open");
        navToggle.setAttribute("aria-expanded", "false");
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && siteNav.classList.contains("is-open")) {
        siteNav.classList.remove("is-open");
        navToggle.setAttribute("aria-expanded", "false");
        navToggle.focus();
      }
    });
  }

  var year = UI.$("#year");
  if (year) year.textContent = String(new Date().getFullYear());

  // Reflect the real backend mode in the demo banner instead of hardcoding it.
  window.NutriSafeApi.state()
    .then(function (state) {
      var banner = UI.$(".demo-banner");
      if (!banner) return;
      var text = banner.querySelector("p");
      if (!text) return;
      if (state.demo_mode) {
        text.innerHTML =
          "<strong>Demo mode:</strong> Gemini is not configured, so meal and lab analysis " +
          "returns clearly labelled sample data. Nothing is diagnosed and no real emergency " +
          "service is contacted.";
      } else {
        text.innerHTML =
          "<strong>Live AI mode:</strong> a Gemini key is configured. Uploaded files are sent " +
          "to Google for analysis. Emergency features are genuine alerts with optional webhook notification.";
        banner.classList.remove("alert--warning");
      }
    })
    .catch(function () {
      /* The banner keeps its static, accurate default text. */
    });
})();
