/* NutriSafe AI — public demo (docs/demo/)
   Static front-end only. No backend calls, no AI calls, no real data.
   Adds smooth scrolling, fade-in on scroll, and small UI behaviours. */

(function () {
  "use strict";

  var prefersReducedMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---- Smooth in-page scrolling ---------------------------------------
  var navAnchors = document.querySelectorAll('nav.mainnav a[href^="#"]');
  navAnchors.forEach(function (link) {
    link.addEventListener("click", function (event) {
      var id = link.getAttribute("href");
      if (id && id.length > 1) {
        var target = document.querySelector(id);
        if (target) {
          event.preventDefault();
          var top = target.getBoundingClientRect().top + window.pageYOffset - 76;
          if (prefersReducedMotion) {
            target.scrollIntoView();
          } else {
            target.scrollIntoView({ behavior: "smooth" });
          }
          if (history && history.pushState) {
            history.pushState(null, "", id);
          }
        }
      }
    });
  });

  // ---- Fade-in on scroll (IntersectionObserver, progressive enhancement) --
  if (!prefersReducedMotion && typeof window.IntersectionObserver === "function") {
    var observer = new window.IntersectionObserver(
      function (entries, obs) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            entry.target.classList.add("visible");
            entry.target.classList.remove("fade-in");
            if (obs) obs.unobserve(entry.target);
          }
        });
      },
      { rootMargin: "0px 0px -40px 0px", threshold: 0.05 }
    );

    document.querySelectorAll(".card").forEach(function (card) {
      card.classList.add("fade-in");
      observer.observe(card);
    });
  }

  // ---- Hero badge toggle (purely decorative state demo) -----------------
  var pulse = document.querySelector(".hero .art .pulse");
  if (pulse) {
    // No data flows in; keep it as a decorative CSS animation.
    pulse.setAttribute("aria-hidden", "true");
  }

  // ---- Footer year -----------------------------------------------------
  var yearEl = document.querySelector("footer .year");
  if (yearEl) {
    yearEl.textContent = String(new Date().getFullYear());
  }

  // ---- Keyboard accessible focus styles are handled by :focus-visible below
  var style = document.createElement("style");
  style.textContent = [
    "a:focus-visible, button:focus-visible { outline: 2px solid var(--teal); outline-offset: 2px; border-radius: 6px; }"
  ].join(" ");
  document.head.appendChild(style);
})();
