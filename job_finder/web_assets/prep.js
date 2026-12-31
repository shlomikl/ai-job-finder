/* AI Job Finder — Bilingual Interview Prep Checklist, Print & Theme Manager */
(function () {
  "use strict";

  const THEME_STORAGE_KEY = "ai-job-finder-theme";

  /* ------------------------------------------------------------------------
     Theme Toggle (shared with dashboard & preferences)
     ------------------------------------------------------------------------ */
  function getPreferredTheme() {
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") {
        return saved;
      }
    } catch (_err) {
      // Ignore storage errors
    }
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      return "dark";
    }
    return "light";
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    const isDark = theme === "dark";
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      const darkLabel = btn.getAttribute("data-label-dark") || "Dark";
      const lightLabel = btn.getAttribute("data-label-light") || "Light";
      btn.textContent = isDark ? "\u2600 " + lightLabel : "\u263E " + darkLabel;
      btn.setAttribute("aria-pressed", String(isDark));
    });
  }

  function initThemeToggle() {
    applyTheme(getPreferredTheme());
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const current = document.documentElement.getAttribute("data-theme") || getPreferredTheme();
        const next = current === "dark" ? "light" : "dark";
        try {
          localStorage.setItem(THEME_STORAGE_KEY, next);
        } catch (_err) {
          // Ignore storage errors
        }
        applyTheme(next);
      });
    });
  }

  /* ------------------------------------------------------------------------
     Interactive Readiness Checklist (keyed by data-job-id)
     ------------------------------------------------------------------------ */
  function initChecklist() {
    const rootEl = document.body;
    const jobId =
      (rootEl && rootEl.getAttribute("data-job-id")) ||
      (document.getElementById("checklist-section") &&
        document.getElementById("checklist-section").getAttribute("data-job-id")) ||
      "default";

    const storageKey = "ai-job-finder-prep:" + jobId;
    const checkboxes = Array.from(document.querySelectorAll("input[data-check-key]"));
    const progressLabel = document.getElementById("checklist-progress-label");
    const progressFill = document.getElementById("checklist-progress-fill");
    const progressTrack = document.getElementById("checklist-progress-track");
    const resetBtn = document.getElementById("reset-checklist-btn");

    if (!checkboxes.length) {
      return;
    }

    let saved = {};
    try {
      const raw = localStorage.getItem(storageKey);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          saved = parsed;
        }
      }
    } catch (_err) {
      saved = {};
    }

    function persist() {
      try {
        localStorage.setItem(storageKey, JSON.stringify(saved));
      } catch (_err) {
        // Ignore storage errors
      }
    }

    function updateProgress() {
      const total = checkboxes.length;
      let done = 0;
      checkboxes.forEach(function (box) {
        const item = box.closest(".checklist-item");
        if (box.checked) {
          done += 1;
          if (item) item.classList.add("is-done");
        } else if (item) {
          item.classList.remove("is-done");
        }
      });

      const pct = total > 0 ? Math.round((done / total) * 100) : 0;

      if (progressFill) {
        progressFill.style.width = pct + "%";
      }
      if (progressTrack) {
        progressTrack.setAttribute("aria-valuenow", String(pct));
      }
      if (progressLabel) {
        const template =
          progressLabel.getAttribute("data-label-complete") ||
          "{done} / {total} completed ({pct}%)";
        const allDoneSuffix =
          done === total && total > 0
            ? progressLabel.getAttribute("data-label-all-done") || ""
            : "";
        const text = template
          .replace("{done}", String(done))
          .replace("{total}", String(total))
          .replace("{pct}", String(pct));
        progressLabel.textContent = allDoneSuffix ? text + " \u2014 " + allDoneSuffix : text;
      }
    }

    checkboxes.forEach(function (box) {
      const key = box.getAttribute("data-check-key");
      if (key && saved[key] === true) {
        box.checked = true;
      }
      box.addEventListener("change", function () {
        if (key) {
          saved[key] = box.checked;
          persist();
        }
        updateProgress();
      });
    });

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        saved = {};
        checkboxes.forEach(function (box) {
          box.checked = false;
        });
        try {
          localStorage.removeItem(storageKey);
        } catch (_err) {
          // Ignore storage errors
        }
        updateProgress();
      });
    }

    updateProgress();
  }

  /* ------------------------------------------------------------------------
     Print & Expandable Hints Helpers
     ------------------------------------------------------------------------ */
  function initPrintAndHints() {
    const printBtn = document.getElementById("print-plan-btn");
    if (printBtn) {
      printBtn.addEventListener("click", function () {
        window.print();
      });
    }

    const toggleHintsBtn = document.getElementById("toggle-all-hints-btn");
    const detailsList = Array.from(document.querySelectorAll("details.qa-details"));

    if (toggleHintsBtn && detailsList.length) {
      let expanded = false;
      const expandText = toggleHintsBtn.getAttribute("data-label-expand") || "Show all hints";
      const collapseText = toggleHintsBtn.getAttribute("data-label-collapse") || "Hide all hints";

      toggleHintsBtn.addEventListener("click", function () {
        expanded = !expanded;
        detailsList.forEach(function (d) {
          d.open = expanded;
        });
        toggleHintsBtn.textContent = expanded ? collapseText : expandText;
      });
    }

    // Automatically open all <details> when printing so hints appear on paper/PDF
    let previousOpenStates = [];
    window.addEventListener("beforeprint", function () {
      previousOpenStates = detailsList.map(function (d) {
        const wasOpen = d.open;
        d.open = true;
        return wasOpen;
      });
    });
    window.addEventListener("afterprint", function () {
      detailsList.forEach(function (d, idx) {
        if (idx < previousOpenStates.length) {
          d.open = previousOpenStates[idx];
        }
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initThemeToggle();
    initChecklist();
    initPrintAndHints();
  });
})();
