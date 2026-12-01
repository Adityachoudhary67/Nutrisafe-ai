/* ==========================================================================
   NutriSafe AI — chart helpers (Chart.js)
   Charts only render values that come from the backend. When there is no
   data the caller shows an empty state instead of a placeholder chart.
   ========================================================================== */

(function (global) {
  "use strict";

  var instances = {};

  function cssVar(name, fallback) {
    var value = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (value && value.trim()) || fallback;
  }

  function palette() {
    return {
      text: cssVar("--text-soft", "#44536F"),
      muted: cssVar("--text-muted", "#78849A"),
      grid: cssVar("--border", "#E2E8F4"),
      primary: cssVar("--primary", "#328BFF"),
      accent: cssVar("--accent", "#5148F5"),
      success: cssVar("--success", "#0E9A6D"),
      warning: cssVar("--warning", "#B0701A"),
      surface: cssVar("--surface", "#FFFFFF")
    };
  }

  function ready() {
    return typeof global.Chart !== "undefined";
  }

  function destroy(key) {
    if (instances[key]) {
      instances[key].destroy();
      delete instances[key];
    }
  }

  function baseOptions(colors) {
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: global.NutriSafeUI && global.NutriSafeUI.prefersReducedMotion() ? false : { duration: 500 },
      plugins: {
        legend: {
          labels: {
            color: colors.text,
            boxWidth: 12,
            boxHeight: 12,
            usePointStyle: true,
            font: { family: "Plus Jakarta Sans", size: 12, weight: "600" }
          }
        },
        tooltip: {
          backgroundColor: colors.surface,
          titleColor: colors.text,
          bodyColor: colors.text,
          borderColor: colors.grid,
          borderWidth: 1,
          padding: 10,
          displayColors: true,
          boxPadding: 4
        }
      }
    };
  }

  /**
   * Macro split for the totals the backend actually returned.
   * @param {HTMLCanvasElement} canvas
   * @param {{protein:number, carbs:number, fat:number}} totals grams
   */
  function renderMacros(canvas, totals) {
    if (!canvas || !ready()) return false;
    var colors = palette();
    destroy("macros");
    instances.macros = new global.Chart(canvas, {
      type: "doughnut",
      data: {
        labels: ["Protein", "Carbohydrates", "Fat"],
        datasets: [{
          data: [totals.protein || 0, totals.carbs || 0, totals.fat || 0],
          backgroundColor: [colors.primary, colors.accent, colors.success],
          borderColor: colors.surface,
          borderWidth: 3,
          hoverOffset: 6
        }]
      },
      options: Object.assign(baseOptions(colors), {
        cutout: "66%",
        plugins: Object.assign(baseOptions(colors).plugins, {
          legend: Object.assign(baseOptions(colors).plugins.legend, { position: "bottom" })
        })
      })
    });
    return true;
  }

  /**
   * Calories per day for the most recent meals (max 7 days present in data).
   * @param {HTMLCanvasElement} canvas
   * @param {Array<{timestamp:string, calories:number}>} meals
   */
  function renderTrend(canvas, meals) {
    if (!canvas || !ready()) return false;
    var colors = palette();
    var buckets = {};

    (meals || []).forEach(function (meal) {
      if (!meal.timestamp) return;
      var date = new Date(String(meal.timestamp).replace(" ", "T"));
      if (isNaN(date.getTime())) return;
      var key = date.toISOString().slice(0, 10);
      buckets[key] = (buckets[key] || 0) + (Number(meal.calories) || 0);
    });

    var keys = Object.keys(buckets).sort().slice(-7);
    if (!keys.length) return false;

    destroy("trend");
    instances.trend = new global.Chart(canvas, {
      type: "bar",
      data: {
        labels: keys.map(function (key) {
          var date = new Date(key + "T00:00:00");
          return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
        }),
        datasets: [{
          label: "Calories logged",
          data: keys.map(function (key) { return Math.round(buckets[key]); }),
          backgroundColor: colors.primary,
          hoverBackgroundColor: colors.accent,
          borderRadius: 8,
          maxBarThickness: 42
        }]
      },
      options: Object.assign(baseOptions(colors), {
        plugins: { legend: { display: false }, tooltip: baseOptions(colors).plugins.tooltip },
        scales: {
          x: {
            grid: { display: false },
            ticks: { color: colors.muted, font: { size: 11 } }
          },
          y: {
            beginAtZero: true,
            grid: { color: colors.grid },
            ticks: { color: colors.muted, font: { size: 11 }, precision: 0 }
          }
        }
      })
    });
    return true;
  }

  function refreshTheme() {
    document.dispatchEvent(new CustomEvent("nutrisafe:charts-stale"));
  }

  global.NutriSafeCharts = {
    available: ready,
    renderMacros: renderMacros,
    renderTrend: renderTrend,
    destroy: destroy,
    refreshTheme: refreshTheme
  };
})(window);
