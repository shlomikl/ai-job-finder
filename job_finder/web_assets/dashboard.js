/* AI Job Finder — Interactive Dashboard Filtering, Sorting, Detail Rows & Theme Toggle */
(function () {
  "use strict";

  const THEME_STORAGE_KEY = "ai-job-finder-theme";
  const APPLIED_STORAGE_KEY = "ai-job-finder-applied-jobs";
  const PAGE_SIZE_STORAGE_KEY = "ai-job-finder-page-size";
  const VALID_PAGE_SIZES = new Set([0, 25, 50, 100]);

  function loadPageSize() {
    try {
      const raw = localStorage.getItem(PAGE_SIZE_STORAGE_KEY);
      if (raw !== null && raw !== "") {
        const parsed = Number(raw);
        if (VALID_PAGE_SIZES.has(parsed)) {
          return parsed;
        }
      }
    } catch (_err) {
      // Ignore storage errors in restricted file:// contexts
    }
    return 25;
  }

  function savePageSize(size) {
    try {
      localStorage.setItem(PAGE_SIZE_STORAGE_KEY, String(size));
    } catch (_err) {
      // Ignore storage errors in restricted file:// contexts
    }
  }

  function loadAppliedMap() {
    try {
      const raw = localStorage.getItem(APPLIED_STORAGE_KEY);
      if (!raw) {
        return {};
      }
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch (_err) {
      return {};
    }
  }

  function saveAppliedMap(map) {
    try {
      localStorage.setItem(APPLIED_STORAGE_KEY, JSON.stringify(map));
    } catch (_err) {
      // Ignore storage errors in restricted file:// contexts
    }
  }

  /* ------------------------------------------------------------------------
     Theme Manager (shared across reports & local UI)
     ------------------------------------------------------------------------ */
  function getPreferredTheme() {
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") {
        return saved;
      }
    } catch (_err) {
      // Ignore storage access errors in restricted file:// contexts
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
     Progressive Enhancement for file:// Preferences Link
     ------------------------------------------------------------------------ */
  function initPreferencesLinks() {
    if (window.location.protocol !== "file:") {
      return;
    }
    document.querySelectorAll("[data-preferences-link]").forEach(function (link) {
      link.setAttribute("href", "http://127.0.0.1:8765/preferences");
      link.setAttribute(
        "title",
        "Opens the local Preferences UI when running: python -m job_finder serve"
      );
    });
  }

  /* ------------------------------------------------------------------------
     Job Matches Interactive Table (Filter, Sort, Expandable Detail Rows)
     ------------------------------------------------------------------------ */
  function initJobsDashboard() {
    const table = document.getElementById("jobs-table");
    const tbody = document.getElementById("jobs-tbody");
    if (!table || !tbody) {
      return;
    }

    const searchInput = document.getElementById("filter-search");
    const sourceSelect = document.getElementById("filter-source");
    const workModeSelect = document.getElementById("filter-work-mode");
    const locationSelect = document.getElementById("filter-location");
    const senioritySelect = document.getElementById("filter-seniority");
    const fieldSelect = document.getElementById("filter-field");
    const excludeInput = document.getElementById("filter-exclude");
    const aiOnlyCheckbox = document.getElementById("filter-ai-only");
    const managerialOnlyCheckbox = document.getElementById("filter-managerial-only");
    const minMatchRange = document.getElementById("filter-min-match");
    const minMatchVal = document.getElementById("filter-min-match-val");
    const maxAgeSelect = document.getElementById("filter-max-age");
    const appliedSelect = document.getElementById("filter-applied");
    const sortSelect = document.getElementById("sort-select");
    const resetBtn = document.getElementById("reset-filters-btn");
    const UI_FILTERS_STORAGE_KEY = "ai-job-finder-ui-filters";

    function loadUiFilters() {
      try {
        const raw = localStorage.getItem(UI_FILTERS_STORAGE_KEY);
        if (!raw) return;
        const f = JSON.parse(raw);
        if (!f || typeof f !== "object") return;
        if (searchInput && typeof f.search === "string") searchInput.value = f.search;
        if (sourceSelect && typeof f.source === "string") sourceSelect.value = f.source;
        if (workModeSelect && typeof f.workMode === "string") workModeSelect.value = f.workMode;
        if (locationSelect && typeof f.location === "string") {
          const hasLocOpt = Array.from(locationSelect.options).some(function (o) {
            return o.value === f.location;
          });
          if (hasLocOpt) locationSelect.value = f.location;
        }
        if (senioritySelect && typeof f.seniority === "string") senioritySelect.value = f.seniority;
        if (fieldSelect && typeof f.field === "string") {
          const hasOpt = Array.from(fieldSelect.options).some(function (o) {
            return o.value === f.field;
          });
          if (hasOpt) fieldSelect.value = f.field;
        }
        if (excludeInput && typeof f.exclude === "string") excludeInput.value = f.exclude;
        if (aiOnlyCheckbox) aiOnlyCheckbox.checked = Boolean(f.aiOnly);
        if (managerialOnlyCheckbox) managerialOnlyCheckbox.checked = Boolean(f.managerialOnly);
        if (minMatchRange && typeof f.minMatch !== "undefined") minMatchRange.value = String(f.minMatch);
        if (maxAgeSelect && typeof f.maxAge === "string") maxAgeSelect.value = f.maxAge;
        if (appliedSelect && typeof f.applied === "string") appliedSelect.value = f.applied;
      } catch (_err) {
        // Ignore storage errors
      }
    }

    function saveUiFilters() {
      try {
        localStorage.setItem(
          UI_FILTERS_STORAGE_KEY,
          JSON.stringify({
            search: searchInput ? searchInput.value : "",
            source: sourceSelect ? sourceSelect.value : "all",
            workMode: workModeSelect ? workModeSelect.value : "all",
            location: locationSelect ? locationSelect.value : "all",
            seniority: senioritySelect ? senioritySelect.value : "all",
            field: fieldSelect ? fieldSelect.value : "all",
            exclude: excludeInput ? excludeInput.value : "",
            aiOnly: aiOnlyCheckbox ? aiOnlyCheckbox.checked : false,
            managerialOnly: managerialOnlyCheckbox ? managerialOnlyCheckbox.checked : false,
            minMatch: minMatchRange ? Number(minMatchRange.value || "0") : 0,
            maxAge: maxAgeSelect ? maxAgeSelect.value : "all",
            applied: appliedSelect ? appliedSelect.value : "all",
          })
        );
      } catch (_err) {
        // Ignore storage errors
      }
    }

    loadUiFilters();
    const visibleCountEl = document.getElementById("visible-count");
    const emptyFilterRow = document.getElementById("empty-filter-row");
    const paginationBar = document.getElementById("pagination-bar");
    const paginationInfo = document.getElementById("pagination-info");
    const paginationControls = document.getElementById("pagination-controls");
    const pageSizeSelect = document.getElementById("page-size-select");
    const supportsHas =
      typeof CSS !== "undefined" &&
      typeof CSS.supports === "function" &&
      CSS.supports("selector(:has(*))");
    const appliedMap = loadAppliedMap();

    const jobRows = Array.from(tbody.querySelectorAll("tr.job-row"));
    const records = jobRows.map(function (row) {
      const detailId = row.getAttribute("data-detail-id") || "";
      const detailRow = detailId ? document.getElementById(detailId) : null;
      const appRaw = row.getAttribute("data-applicants");
      const ageRaw = row.getAttribute("data-age");

      return {
        row: row,
        detailRow: detailRow,
        jobId: row.getAttribute("data-job-id") || "",
        rank: Number(row.getAttribute("data-rank") || "9999"),
        match: Number(row.getAttribute("data-match") || "0"),
        applicants: appRaw !== null && appRaw !== "" ? Number(appRaw) : null,
        age: ageRaw !== null && ageRaw !== "" ? Number(ageRaw) : null,
        source: (row.getAttribute("data-source") || "").toLowerCase(),
        workMode: row.getAttribute("data-work-mode") || "Unknown",
        locationKeys: (row.getAttribute("data-location-keys") || "").toLowerCase(),
        seniority: (row.getAttribute("data-seniority") || "").toLowerCase(),
        field: (row.getAttribute("data-field") || "").toLowerCase(),
        isAi: row.getAttribute("data-is-ai") === "true",
        isManagerial: row.getAttribute("data-is-managerial") === "true",
        company: (row.getAttribute("data-company") || "").toLowerCase(),
        searchText: (row.getAttribute("data-search") || "").toLowerCase(),
        appliedCheckbox: row.querySelector("[data-applied-checkbox]"),
        appliedToggle: row.querySelector(".applied-toggle"),
        appliedLabel: row.querySelector("[data-applied-label]"),
        applied: false,
        expanded: false,
      };
    });

    function syncAppliedUI(rec, appliedDate) {
      rec.applied = Boolean(appliedDate);
      if (rec.appliedCheckbox) {
        rec.appliedCheckbox.checked = rec.applied;
      }
      if (rec.appliedLabel) {
        rec.appliedLabel.textContent = rec.applied ? "Applied" : "No";
      }
      if (rec.appliedToggle) {
        rec.appliedToggle.title =
          rec.applied && typeof appliedDate === "string"
            ? "Applied on " + appliedDate
            : "Mark as applied";
      }
      if (!supportsHas) {
        rec.row.classList.toggle("is-applied", rec.applied);
        if (rec.appliedToggle) {
          rec.appliedToggle.classList.toggle("is-applied", rec.applied);
        }
      }
    }

    const useServerApplied = window.location.protocol !== "file:";
    const recordsById = {};

    records.forEach(function (rec) {
      if (rec.jobId) {
        recordsById[rec.jobId] = rec;
      }
      const initialDate = rec.jobId ? appliedMap[rec.jobId] : "";
      syncAppliedUI(rec, initialDate);
      if (!rec.appliedCheckbox) {
        return;
      }
      rec.appliedCheckbox.addEventListener("change", function () {
        if (!rec.jobId) {
          return;
        }
        const checked = rec.appliedCheckbox.checked;
        if (checked) {
          const today = new Date().toISOString().slice(0, 10);
          appliedMap[rec.jobId] = today;
          syncAppliedUI(rec, today);
        } else {
          delete appliedMap[rec.jobId];
          syncAppliedUI(rec, "");
        }
        if (useServerApplied) {
          fetch("/api/applied", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              job_id: rec.jobId,
              applied: checked,
              applied_at: checked ? appliedMap[rec.jobId] : undefined,
            }),
          })
            .then(function (resp) {
              if (resp.status === 401) {
                window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname || "/");
                return null;
              }
              return resp.json();
            })
            .then(function (data) {
              if (data && data.applied && typeof data.applied === "object") {
                Object.keys(recordsById).forEach(function (jid) {
                  syncAppliedUI(recordsById[jid], data.applied[jid] || "");
                });
                applyFiltersAndSort();
              }
            })
            .catch(function () {
              // Keep optimistic state on transient error
            });
        } else {
          saveAppliedMap(appliedMap);
        }
        applyFiltersAndSort();
      });
    });

    if (useServerApplied) {
      fetch("/api/applied")
        .then(function (resp) {
          if (!resp.ok) return null;
          return resp.json();
        })
        .then(function (data) {
          if (!data || !data.applied || typeof data.applied !== "object") return;
          Object.keys(appliedMap).forEach(function (k) { delete appliedMap[k]; });
          Object.keys(data.applied).forEach(function (k) {
            appliedMap[k] = data.applied[k];
          });
          Object.keys(recordsById).forEach(function (jid) {
            syncAppliedUI(recordsById[jid], appliedMap[jid] || "");
          });
          applyFiltersAndSort();
        })
        .catch(function () {
          // Offline / unauthenticated fallback stays silent
        });
    }

    let currentSortKey = "match";
    let currentSortDir = "desc";
    let pageSize = loadPageSize();
    let currentPage = 1;
    if (pageSizeSelect) {
      pageSizeSelect.value = String(pageSize);
    }

    // Wire expandable detail rows
    records.forEach(function (rec) {
      const btn = rec.row.querySelector("[data-expand-btn]");
      if (!btn || !rec.detailRow) {
        return;
      }
      btn.addEventListener("click", function () {
        rec.expanded = !rec.expanded;
        btn.setAttribute("aria-expanded", String(rec.expanded));
        rec.row.classList.toggle("is-expanded", rec.expanded);
        rec.detailRow.hidden = !rec.expanded;
      });
    });

    function compareNullableNumber(a, b, dir) {
      const aNull = a === null || Number.isNaN(a);
      const bNull = b === null || Number.isNaN(b);
      if (aNull && bNull) return 0;
      // Always push unknown/missing metrics to the bottom
      if (aNull) return 1;
      if (bNull) return -1;
      return dir === "asc" ? a - b : b - a;
    }

    function sortRecords() {
      records.sort(function (a, b) {
        let cmp = 0;
        switch (currentSortKey) {
          case "match":
            cmp = currentSortDir === "asc" ? a.match - b.match : b.match - a.match;
            break;
          case "applicants":
            cmp = compareNullableNumber(a.applicants, b.applicants, currentSortDir);
            break;
          case "age":
            cmp = compareNullableNumber(a.age, b.age, currentSortDir);
            break;
          case "company":
            cmp =
              currentSortDir === "asc"
                ? a.company.localeCompare(b.company)
                : b.company.localeCompare(a.company);
            break;
          case "applied":
            cmp =
              currentSortDir === "asc"
                ? (a.applied ? 1 : 0) - (b.applied ? 1 : 0)
                : (b.applied ? 1 : 0) - (a.applied ? 1 : 0);
            break;
          case "rank":
          default:
            cmp = currentSortDir === "asc" ? a.rank - b.rank : b.rank - a.rank;
            break;
        }
        if (cmp !== 0) {
          return cmp;
        }
        return a.rank - b.rank;
      });

      const frag = document.createDocumentFragment();
      records.forEach(function (rec) {
        frag.appendChild(rec.row);
        if (rec.detailRow) {
          frag.appendChild(rec.detailRow);
        }
      });
      if (emptyFilterRow) {
        frag.appendChild(emptyFilterRow);
      }
      tbody.appendChild(frag);
    }

    function updateSortHeaderUI() {
      const buttons = table.querySelectorAll("thead button[data-sort-key]");
      buttons.forEach(function (btn) {
        const key = btn.getAttribute("data-sort-key");
        const th = btn.closest("th");
        const indicator = btn.querySelector(".sort-indicator");
        const isActive = key === currentSortKey;
        btn.setAttribute("data-active", String(isActive));
        if (th) {
          if (isActive) {
            th.setAttribute("aria-sort", currentSortDir === "asc" ? "ascending" : "descending");
          } else {
            th.setAttribute("aria-sort", "none");
          }
        }
        if (indicator) {
          if (!isActive) {
            indicator.textContent = "\u2195";
          } else {
            indicator.textContent = currentSortDir === "asc" ? "\u25B2" : "\u25BC";
          }
        }
      });

      if (sortSelect) {
        const combined = currentSortKey + "-" + currentSortDir;
        const hasOption = Array.from(sortSelect.options).some(function (opt) {
          return opt.value === combined;
        });
        if (hasOption) {
          sortSelect.value = combined;
        }
      }
    }

    function getWindowedPages(page, totalPages) {
      if (totalPages <= 7) {
        const all = [];
        for (let i = 1; i <= totalPages; i += 1) {
          all.push(i);
        }
        return all;
      }
      const wanted = new Set([1, totalPages, page - 1, page, page + 1]);
      if (page <= 3) {
        wanted.add(2);
      }
      if (page >= totalPages - 2) {
        wanted.add(totalPages - 1);
      }
      const sorted = Array.from(wanted)
        .filter(function (p) {
          return p >= 1 && p <= totalPages;
        })
        .sort(function (a, b) {
          return a - b;
        });

      const items = [];
      let prev = 0;
      sorted.forEach(function (p) {
        if (prev && p - prev > 1) {
          items.push("ellipsis");
        }
        items.push(p);
        prev = p;
      });
      return items;
    }

    function makePageButton(label, targetPage, options) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm page-btn";
      btn.textContent = label;
      if (options && options.ariaLabel) {
        btn.setAttribute("aria-label", options.ariaLabel);
      }
      if (options && options.active) {
        btn.classList.add("is-active");
        btn.setAttribute("aria-current", "page");
      }
      if (options && options.disabled) {
        btn.disabled = true;
      } else {
        btn.addEventListener("click", function () {
          if (targetPage === currentPage) {
            return;
          }
          currentPage = targetPage;
          applyFiltersAndSort({ scrollToTop: true });
        });
      }
      return btn;
    }

    function renderPagination(totalFiltered, totalPages) {
      if (paginationBar) {
        paginationBar.hidden = records.length === 0;
      }
      if (paginationInfo) {
        paginationInfo.textContent =
          totalFiltered === 0 ? "0 results" : "Page " + currentPage + " of " + totalPages;
      }
      if (!paginationControls) {
        return;
      }
      paginationControls.textContent = "";
      if (totalFiltered === 0) {
        return;
      }

      const frag = document.createDocumentFragment();
      frag.appendChild(
        makePageButton("Prev", currentPage - 1, {
          ariaLabel: "Previous page",
          disabled: currentPage <= 1,
        })
      );

      getWindowedPages(currentPage, totalPages).forEach(function (entry) {
        if (entry === "ellipsis") {
          const span = document.createElement("span");
          span.className = "page-ellipsis";
          span.setAttribute("aria-hidden", "true");
          span.textContent = "\u2026";
          frag.appendChild(span);
        } else {
          frag.appendChild(
            makePageButton(String(entry), entry, {
              ariaLabel: "Page " + entry,
              active: entry === currentPage,
            })
          );
        }
      });

      frag.appendChild(
        makePageButton("Next", currentPage + 1, {
          ariaLabel: "Next page",
          disabled: currentPage >= totalPages,
        })
      );
      paginationControls.appendChild(frag);
    }

    function applyFiltersAndSort(options) {
      if (options && options.resetPage) {
        currentPage = 1;
      }

      const query = searchInput ? searchInput.value.trim().toLowerCase() : "";
      const sourceVal = sourceSelect ? sourceSelect.value : "all";
      const workModeVal = workModeSelect ? workModeSelect.value : "all";
      const locationVal = locationSelect ? locationSelect.value.toLowerCase() : "all";
      const seniorityVal = senioritySelect ? senioritySelect.value.toLowerCase() : "all";
      const fieldVal = fieldSelect ? fieldSelect.value.toLowerCase() : "all";
      const excludeTerms = excludeInput
        ? excludeInput.value
            .split(",")
            .map(function (s) {
              return s.trim().toLowerCase();
            })
            .filter(Boolean)
        : [];
      const aiOnly = aiOnlyCheckbox ? aiOnlyCheckbox.checked : false;
      const managerialOnly = managerialOnlyCheckbox ? managerialOnlyCheckbox.checked : false;
      const minMatch = minMatchRange ? Number(minMatchRange.value || "0") : 0;
      const maxAgeVal = maxAgeSelect ? maxAgeSelect.value : "all";
      const maxAgeDays = maxAgeVal === "all" ? null : Number(maxAgeVal);
      const appliedVal = appliedSelect ? appliedSelect.value : "all";

      saveUiFilters();

      if (minMatchVal) {
        minMatchVal.textContent = minMatch + "%";
      }

      sortRecords();

      const filteredRecords = [];
      let appliedCount = 0;
      records.forEach(function (rec) {
        if (rec.applied) {
          appliedCount += 1;
        }
        let matches = true;

        if (query && rec.searchText.indexOf(query) === -1) {
          matches = false;
        }
        if (matches && sourceVal !== "all" && rec.source !== sourceVal) {
          matches = false;
        }
        if (matches && workModeVal !== "all" && rec.workMode !== workModeVal) {
          matches = false;
        }
        if (matches && locationVal !== "all" && rec.locationKeys.indexOf("|" + locationVal + "|") === -1) {
          matches = false;
        }
        if (matches && seniorityVal !== "all" && rec.seniority !== seniorityVal) {
          matches = false;
        }
        if (matches && fieldVal !== "all" && rec.field !== fieldVal) {
          matches = false;
        }
        if (matches && aiOnly && !rec.isAi) {
          matches = false;
        }
        if (matches && managerialOnly && !rec.isManagerial) {
          matches = false;
        }
        if (matches && excludeTerms.length > 0) {
          for (let ei = 0; ei < excludeTerms.length; ei += 1) {
            if (rec.searchText.indexOf(excludeTerms[ei]) !== -1) {
              matches = false;
              break;
            }
          }
        }
        if (matches && rec.match < minMatch) {
          matches = false;
        }
        if (matches && maxAgeDays !== null) {
          if (rec.age === null || Number.isNaN(rec.age) || rec.age > maxAgeDays) {
            matches = false;
          }
        }
        if (matches && appliedVal === "applied" && !rec.applied) {
          matches = false;
        }
        if (matches && appliedVal === "not-applied" && rec.applied) {
          matches = false;
        }

        if (matches) {
          filteredRecords.push(rec);
        }
      });

      const totalFiltered = filteredRecords.length;
      const effectivePageSize = pageSize > 0 ? pageSize : Math.max(1, totalFiltered);
      const totalPages = totalFiltered > 0 ? Math.ceil(totalFiltered / effectivePageSize) : 1;
      currentPage = Math.max(1, Math.min(currentPage, totalPages));
      const startIdx = (currentPage - 1) * effectivePageSize;
      const endIdx = Math.min(startIdx + effectivePageSize, totalFiltered);
      const pageSliceSet = new Set(filteredRecords.slice(startIdx, endIdx));

      records.forEach(function (rec) {
        const isVisible = pageSliceSet.has(rec);
        rec.row.hidden = !isVisible;
        if (rec.detailRow) {
          rec.detailRow.hidden = !isVisible || !rec.expanded;
        }
      });

      if (visibleCountEl) {
        const total = records.length;
        const noun = total === 1 ? "job" : "jobs";
        if (totalFiltered === 0) {
          visibleCountEl.textContent =
            "Showing 0 of " + total + " " + noun + " \u00B7 " + appliedCount + " applied";
        } else if (pageSize > 0 && totalPages > 1) {
          if (totalFiltered === total) {
            visibleCountEl.textContent =
              "Showing " +
              (startIdx + 1) +
              "\u2013" +
              endIdx +
              " of " +
              total +
              " " +
              noun +
              " \u00B7 " +
              appliedCount +
              " applied";
          } else {
            visibleCountEl.textContent =
              "Showing " +
              (startIdx + 1) +
              "\u2013" +
              endIdx +
              " of " +
              totalFiltered +
              " matching (" +
              total +
              " total) \u00B7 " +
              appliedCount +
              " applied";
          }
        } else {
          visibleCountEl.textContent =
            "Showing " +
            totalFiltered +
            " of " +
            total +
            " " +
            noun +
            " \u00B7 " +
            appliedCount +
            " applied";
        }
      }

      if (emptyFilterRow) {
        emptyFilterRow.hidden = !(records.length > 0 && totalFiltered === 0);
      }

      renderPagination(totalFiltered, totalPages);
      updateSortHeaderUI();

      if (options && options.scrollToTop) {
        const reducedMotion =
          window.matchMedia &&
          window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        table.scrollIntoView({
          behavior: reducedMotion ? "auto" : "smooth",
          block: "start",
        });
      }
    }

    function onFilterChange() {
      applyFiltersAndSort({ resetPage: true });
    }

    // Bind filter controls
    if (searchInput) {
      searchInput.addEventListener("input", onFilterChange);
    }
    if (sourceSelect) {
      sourceSelect.addEventListener("change", onFilterChange);
    }
    if (workModeSelect) {
      workModeSelect.addEventListener("change", onFilterChange);
    }
    if (locationSelect) {
      locationSelect.addEventListener("change", onFilterChange);
    }
    if (senioritySelect) {
      senioritySelect.addEventListener("change", onFilterChange);
    }
    if (fieldSelect) {
      fieldSelect.addEventListener("change", onFilterChange);
    }
    if (excludeInput) {
      excludeInput.addEventListener("input", onFilterChange);
    }
    if (aiOnlyCheckbox) {
      aiOnlyCheckbox.addEventListener("change", onFilterChange);
    }
    if (managerialOnlyCheckbox) {
      managerialOnlyCheckbox.addEventListener("change", onFilterChange);
    }
    if (minMatchRange) {
      minMatchRange.addEventListener("input", onFilterChange);
    }
    if (maxAgeSelect) {
      maxAgeSelect.addEventListener("change", onFilterChange);
    }
    if (appliedSelect) {
      appliedSelect.addEventListener("change", onFilterChange);
    }

    // Bind page size control
    if (pageSizeSelect) {
      pageSizeSelect.addEventListener("change", function () {
        const chosen = Number(pageSizeSelect.value || "25");
        pageSize = VALID_PAGE_SIZES.has(chosen) ? chosen : 25;
        savePageSize(pageSize);
        applyFiltersAndSort({ resetPage: true });
      });
    }

    // Bind sort dropdown
    if (sortSelect) {
      sortSelect.addEventListener("change", function () {
        const parts = sortSelect.value.split("-");
        if (parts.length === 2) {
          currentSortKey = parts[0];
          currentSortDir = parts[1];
          applyFiltersAndSort({ resetPage: true });
        }
      });
    }

    // Bind clickable table headers
    table.querySelectorAll("thead button[data-sort-key]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const key = btn.getAttribute("data-sort-key");
        const defaultDir = btn.getAttribute("data-default-dir") || "asc";
        if (currentSortKey === key) {
          currentSortDir = currentSortDir === "asc" ? "desc" : "asc";
        } else {
          currentSortKey = key;
          currentSortDir = defaultDir;
        }
        applyFiltersAndSort({ resetPage: true });
      });
    });

    // Reset filters
    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        if (searchInput) searchInput.value = "";
        if (sourceSelect) sourceSelect.value = "all";
        if (workModeSelect) workModeSelect.value = "all";
        if (locationSelect) locationSelect.value = "all";
        if (senioritySelect) senioritySelect.value = "all";
        if (fieldSelect) fieldSelect.value = "all";
        if (excludeInput) excludeInput.value = "";
        if (aiOnlyCheckbox) aiOnlyCheckbox.checked = false;
        if (managerialOnlyCheckbox) managerialOnlyCheckbox.checked = false;
        if (minMatchRange) minMatchRange.value = "0";
        if (maxAgeSelect) maxAgeSelect.value = "all";
        if (appliedSelect) appliedSelect.value = "all";
        currentSortKey = "match";
        currentSortDir = "desc";
        applyFiltersAndSort({ resetPage: true });
      });
    }

    // Bind on-demand interview prep generation buttons (table row & expanded detail panel)
    const prepBanner = document.getElementById("prep-status-banner");

    function showPrepBanner(kind, builder, opts) {
      if (!prepBanner) {
        return;
      }
      const shouldScroll = !opts || opts.scroll !== false;
      prepBanner.textContent = "";
      prepBanner.className = "prep-status-banner is-" + kind;
      const body = document.createElement("div");
      body.className = "prep-status-body";
      builder(body);
      prepBanner.appendChild(body);

      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.className = "btn btn-xs prep-status-close";
      closeBtn.setAttribute("aria-label", "Dismiss notice");
      closeBtn.textContent = "Dismiss";
      closeBtn.addEventListener("click", function () {
        prepBanner.hidden = true;
      });
      prepBanner.appendChild(closeBtn);
      prepBanner.hidden = false;
      if (shouldScroll) {
        const reducedMotion =
          window.matchMedia &&
          window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        prepBanner.scrollIntoView({
          behavior: reducedMotion ? "auto" : "smooth",
          block: "nearest",
        });
      }
    }

    function getPrepStageLabel(elapsedSec) {
      if (elapsedSec < 4) return "Sending to Gemini\u2026";
      if (elapsedSec < 9) return "Drafting EN + HE prep\u2026";
      if (elapsedSec < 15) return "Building questions & checklist\u2026";
      return "Finalizing HTML pages\u2026";
    }

    function renderInlinePrepProgress(container, stageText, elapsedSec) {
      container.textContent = "";
      const box = document.createElement("div");
      box.className = "prep-progress-box";
      box.setAttribute("aria-busy", "true");

      const topRow = document.createElement("div");
      topRow.className = "prep-progress-top";

      const spinner = document.createElement("span");
      spinner.className = "prep-spinner";
      spinner.setAttribute("aria-hidden", "true");
      topRow.appendChild(spinner);

      const label = document.createElement("span");
      label.className = "prep-progress-label tabular";
      label.textContent = stageText + " " + elapsedSec + "s";
      topRow.appendChild(label);
      box.appendChild(topRow);

      const track = document.createElement("div");
      track.className = "prep-progress-track";
      track.setAttribute("role", "progressbar");
      track.setAttribute("aria-label", "Generating interview preparation");
      const fill = document.createElement("div");
      fill.className = "prep-progress-fill";
      track.appendChild(fill);
      box.appendChild(track);

      container.appendChild(box);
      return label;
    }

    function copyTextWithFallback(text, onDone) {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        navigator.clipboard.writeText(text).then(onDone, function () {
          fallbackCopy();
        });
        return;
      }
      fallbackCopy();

      function fallbackCopy() {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try {
          document.execCommand("copy");
        } catch (_err) {
          // Ignore copy failure
        }
        document.body.removeChild(ta);
        onDone();
      }
    }

    function makeSafeLink(href, text, className, attrs) {
      const a = document.createElement("a");
      a.className = className;
      a.href = href;
      a.textContent = text;
      if (attrs) {
        Object.keys(attrs).forEach(function (k) {
          a.setAttribute(k, attrs[k]);
        });
      }
      return a;
    }

    function swapPrepSlots(jobId, enPath, hePath) {
      const escapedId =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(jobId)
          : jobId.replace(/["\\]/g, "\\$&");

      document.querySelectorAll('[data-prep-cell="' + escapedId + '"]').forEach(function (cell) {
        cell.textContent = "";
        const wrap = document.createElement("div");
        wrap.className = "prep-links is-ready";
        if (enPath) {
          wrap.appendChild(
            makeSafeLink(enPath, "EN", "prep-pill prep-pill-en", {
              title: "English Interview Prep Plan",
            })
          );
        }
        if (hePath) {
          wrap.appendChild(
            makeSafeLink(hePath, "עברית", "prep-pill prep-pill-he", {
              title: "תוכנית הכנה לראיון בעברית",
              lang: "he",
            })
          );
        }
        cell.appendChild(wrap);
      });

      document.querySelectorAll('[data-detail-prep="' + escapedId + '"]').forEach(function (slot) {
        slot.textContent = "";
        if (enPath) {
          slot.appendChild(makeSafeLink(enPath, "Prep Plan (EN)", "btn btn-sm"));
        }
        if (hePath) {
          slot.appendChild(
            makeSafeLink(hePath, "תוכנית הכנה (עברית)", "btn btn-sm", {
              lang: "he",
            })
          );
        }
      });
    }

    tbody.addEventListener("click", function (ev) {
      const target = ev.target && ev.target.closest ? ev.target.closest("[data-generate-prep]") : null;
      if (!target) {
        return;
      }
      const jobId = target.getAttribute("data-job-id") || "";
      const rank = target.getAttribute("data-job-rank") || "";
      const company = target.getAttribute("data-job-company") || "";
      const title = target.getAttribute("data-job-title") || "";
      if (!jobId) {
        return;
      }

      if (window.location.protocol === "file:") {
        const cliCmd = "python -m job_finder prep --job-id " + jobId;
        showPrepBanner("info", function (body) {
          const msg = document.createElement("span");
          msg.textContent =
            "On-demand generation requires the local server (python -m job_finder serve). Or run in terminal: ";
          body.appendChild(msg);
          const code = document.createElement("code");
          code.textContent = cliCmd;
          body.appendChild(code);

          const copyBtn = document.createElement("button");
          copyBtn.type = "button";
          copyBtn.className = "btn btn-xs";
          copyBtn.textContent = "Copy command";
          copyBtn.addEventListener("click", function () {
            copyTextWithFallback(cliCmd, function () {
              copyBtn.textContent = "Copied!";
            });
          });
          body.appendChild(copyBtn);

          body.appendChild(
            makeSafeLink("http://127.0.0.1:8765/", "Open Local Server", "btn btn-xs btn-primary")
          );
        });
        return;
      }

      const escapedId =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(jobId)
          : jobId.replace(/["\\]/g, "\\$&");

      const prepCells = Array.from(document.querySelectorAll('[data-prep-cell="' + escapedId + '"]'));
      const detailSlots = Array.from(document.querySelectorAll('[data-detail-prep="' + escapedId + '"]'));
      const savedCells = prepCells.map(function (el) {
        return { el: el, nodes: Array.from(el.childNodes) };
      });
      const savedDetails = detailSlots.map(function (el) {
        return { el: el, nodes: Array.from(el.childNodes) };
      });

      let elapsedSec = 0;
      const labelEls = [];
      prepCells.forEach(function (el) {
        labelEls.push(renderInlinePrepProgress(el, getPrepStageLabel(0), 0));
      });
      detailSlots.forEach(function (el) {
        labelEls.push(renderInlinePrepProgress(el, getPrepStageLabel(0), 0));
      });

      let bannerLabelEl = null;
      showPrepBanner(
        "loading",
        function (body) {
          const spinner = document.createElement("span");
          spinner.className = "prep-spinner";
          spinner.setAttribute("aria-hidden", "true");
          body.appendChild(spinner);

          bannerLabelEl = document.createElement("span");
          bannerLabelEl.className = "tabular";
          bannerLabelEl.textContent =
            "Generating Gemini AI bilingual interview prep for #" +
            rank +
            " " +
            company +
            " \u2014 " +
            title +
            " (" +
            getPrepStageLabel(0) +
            " 0s)";
          body.appendChild(bannerLabelEl);

          const track = document.createElement("div");
          track.className = "prep-progress-track prep-progress-track-wide";
          track.setAttribute("role", "progressbar");
          track.setAttribute("aria-label", "Generating Gemini interview prep");
          const fill = document.createElement("div");
          fill.className = "prep-progress-fill";
          track.appendChild(fill);
          body.appendChild(track);
        },
        { scroll: false }
      );

      const timerId = window.setInterval(function () {
        elapsedSec += 1;
        const stage = getPrepStageLabel(elapsedSec);
        labelEls.forEach(function (lbl) {
          lbl.textContent = stage + " " + elapsedSec + "s";
        });
        if (bannerLabelEl) {
          bannerLabelEl.textContent =
            "Generating Gemini AI bilingual interview prep for #" +
            rank +
            " " +
            company +
            " \u2014 " +
            title +
            " (" +
            stage +
            " " +
            elapsedSec +
            "s)";
        }
      }, 1000);

      fetch("/api/prep/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, rank: rank ? Number(rank) : undefined }),
      })
        .then(function (resp) {
          return resp.json().then(function (data) {
            return { ok: resp.ok, status: resp.status, data: data };
          });
        })
        .then(function (res) {
          window.clearInterval(timerId);
          if (!res.ok || !res.data || !res.data.prep_en_path) {
            const err = new Error((res.data && res.data.error) || "HTTP " + res.status);
            err.code = (res.data && res.data.code) || "";
            throw err;
          }
          swapPrepSlots(jobId, res.data.prep_en_path, res.data.prep_he_path);
          showPrepBanner(
            "success",
            function (body) {
              const msg = document.createElement("span");
              msg.textContent =
                "Generated Gemini AI bilingual interview prep for #" +
                res.data.rank +
                " " +
                (res.data.company || company) +
                " \u2014 " +
                (res.data.job_title || title) +
                ": ";
              body.appendChild(msg);
              body.appendChild(
                makeSafeLink(res.data.prep_en_path, "EN", "prep-pill prep-pill-en")
              );
              body.appendChild(
                makeSafeLink(res.data.prep_he_path, "עברית", "prep-pill prep-pill-he", {
                  lang: "he",
                })
              );
            },
            { scroll: false }
          );
        })
        .catch(function (err) {
          window.clearInterval(timerId);
          savedCells.forEach(function (entry) {
            entry.el.textContent = "";
            entry.nodes.forEach(function (node) {
              if (node.removeAttribute) node.removeAttribute("aria-busy");
              if (typeof node.disabled !== "undefined") node.disabled = false;
              entry.el.appendChild(node);
            });
          });
          savedDetails.forEach(function (entry) {
            entry.el.textContent = "";
            entry.nodes.forEach(function (node) {
              if (node.removeAttribute) node.removeAttribute("aria-busy");
              if (typeof node.disabled !== "undefined") node.disabled = false;
              entry.el.appendChild(node);
            });
          });
          if (err && err.code === "MISSING_GEMINI_KEY") {
            const loginBtn = document.getElementById("gemini-browser-login-btn");
            if (loginBtn) {
              loginBtn.focus();
            }
          }
          showPrepBanner("error", function (body) {
            const msg = document.createElement("span");
            msg.textContent = "Could not generate interview prep: " + (err && err.message ? err.message : err);
            body.appendChild(msg);
          });
        });
    });

    applyFiltersAndSort();
  }

  /* ------------------------------------------------------------------------
     Gemini LLM Configuration & Manual AI Resume Upload
     ------------------------------------------------------------------------ */
  function initGeminiAndUpload() {
    const statusBadge = document.getElementById("gemini-status-badge");
    const providerSelect = document.getElementById("llm-provider-select");
    const loginBtn = document.getElementById("gemini-browser-login-btn");
    const logoutBtn = document.getElementById("gemini-logout-btn");
    const authLinkSlot = document.getElementById("gemini-auth-link-slot");
    const advancedKeyDetails = document.getElementById("gemini-advanced-key");
    const keyInput = document.getElementById("gemini-api-key-input");
    const modelSelect = document.getElementById("gemini-model-select");
    const saveKeyBtn = document.getElementById("save-gemini-btn");
    const llmKeyPanel = document.getElementById("llm-api-key-panel");
    const llmKeyLabel = document.getElementById("llm-api-key-label");
    const llmKeyInput = document.getElementById("llm-api-key-input");
    const llmBaseUrlWrap = document.getElementById("llm-base-url-wrap");
    const llmBaseUrlInput = document.getElementById("llm-base-url-input");
    const saveLlmBtn = document.getElementById("save-llm-btn");
    const configStatus = document.getElementById("gemini-config-status");

    let llmState = null;
    let selectedProvider = "gemini";

    const dropzone = document.getElementById("resume-dropzone");
    const fileInput = document.getElementById("resume-upload-input");
    const fileLabel = document.getElementById("resume-file-label");
    const analyzeBtn = document.getElementById("analyze-resume-btn");
    const uploadStatus = document.getElementById("resume-upload-status");

    let selectedFile = null;
    let pollTimer = null;
    let pollAttempts = 0;

    function stopLoginPolling() {
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
      pollAttempts = 0;
    }

    function renderSafeAuthLink(url) {
      if (!authLinkSlot) return;
      const raw = String(url || "").trim();
      if (!raw.startsWith("https://accounts.google.com/")) {
        authLinkSlot.hidden = true;
        authLinkSlot.textContent = "";
        return;
      }
      authLinkSlot.hidden = false;
      authLinkSlot.textContent = "";
      const note = document.createElement("span");
      note.className = "muted";
      note.textContent = "Browser didn\u2019t pop up? ";
      const a = document.createElement("a");
      a.href = raw;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.className = "btn btn-xs btn-primary";
      a.textContent = "Open Google Sign-In Page";
      authLinkSlot.appendChild(note);
      authLinkSlot.appendChild(a);
    }

    function renderLoginProgress(msg) {
      if (!configStatus) return;
      configStatus.textContent = "";
      configStatus.className = "ai-status-line is-warn";
      const wrap = document.createElement("div");
      wrap.className = "prep-progress-box";
      const top = document.createElement("div");
      top.className = "prep-progress-top";
      const sp = document.createElement("span");
      sp.className = "prep-spinner";
      sp.setAttribute("aria-hidden", "true");
      top.appendChild(sp);
      const lbl = document.createElement("span");
      lbl.className = "prep-progress-label";
      lbl.textContent =
        msg || "Opening Google sign-in in your browser\u2026 Complete authorization to connect.";
      top.appendChild(lbl);
      wrap.appendChild(top);
      const tr = document.createElement("div");
      tr.className = "prep-progress-track prep-progress-track-wide";
      tr.setAttribute("role", "progressbar");
      tr.setAttribute("aria-label", "Waiting for Google browser authorization");
      const fl = document.createElement("div");
      fl.className = "prep-progress-fill";
      tr.appendChild(fl);
      wrap.appendChild(tr);
      configStatus.appendChild(wrap);
    }

    function updateGeminiStatusUI(data) {
      if (!data) return;
      if (modelSelect && data.model) {
        const hasOpt = Array.from(modelSelect.options).some(function (o) {
          return o.value === data.model;
        });
        if (hasOpt) modelSelect.value = data.model;
      }

      const mode = data.auth_mode || (data.configured ? "api_key" : "none");
      if (statusBadge) {
        if (mode === "browser_oauth") {
          statusBadge.textContent = "Gemini AI: Google Account (" + (data.model || "") + ")";
          statusBadge.className = "badge badge-gemini-ok";
        } else if (mode === "api_key") {
          statusBadge.textContent = "Gemini AI: API Key (" + (data.model || "") + ")";
          statusBadge.className = "badge badge-gemini-ok";
        } else {
          statusBadge.textContent = "Gemini AI: Sign in Needed";
          statusBadge.className = "badge badge-gemini-missing";
        }
      }

      if (logoutBtn) {
        logoutBtn.hidden = !data.oauth_logged_in;
      }
      if (loginBtn) {
        if (data.login_in_progress) {
          loginBtn.disabled = true;
          loginBtn.textContent = "Waiting for Google\u2026";
        } else if (mode === "browser_oauth") {
          loginBtn.disabled = false;
          loginBtn.textContent = "Reconnect Google";
        } else {
          loginBtn.disabled = false;
          loginBtn.textContent = "Sign in with Google (Browser Auth)";
        }
      }

      if (data.login_in_progress) {
        renderLoginProgress(data.login_message);
        renderSafeAuthLink(data.login_auth_url);
        return;
      }

      renderSafeAuthLink("");
      if (configStatus) {
        if (mode === "browser_oauth") {
          const who = data.oauth_email ? " (" + data.oauth_email + ")" : "";
          configStatus.textContent =
            "Signed in via Google Browser OAuth" + who + " \u00b7 model: " + (data.model || "");
          configStatus.className = "ai-status-line is-ok";
        } else if (mode === "api_key") {
          configStatus.textContent =
            "Configured via API Key (" + data.masked_key + ") \u00b7 model: " + (data.model || "");
          configStatus.className = "ai-status-line is-ok";
        } else if (data.login_error) {
          configStatus.textContent = data.login_error;
          configStatus.className = "ai-status-line is-err";
        } else if (data.cli_installed === false) {
          configStatus.textContent =
            "Antigravity CLI (agy) not detected. Install Google Antigravity or add an API key under Advanced.";
          configStatus.className = "ai-status-line is-warn";
        } else {
          configStatus.textContent =
            "Not signed in yet. Click \u2018Sign in with Google (Browser Auth)\u2019 \u2014 no API key needed.";
          configStatus.className = "ai-status-line is-warn";
        }
      }
    }

    function startLoginPolling() {
      stopLoginPolling();
      pollTimer = window.setInterval(function () {
        pollAttempts += 1;
        if (pollAttempts > 90) {
          stopLoginPolling();
          if (loginBtn) {
            loginBtn.disabled = false;
            loginBtn.textContent = "Sign in with Google (Browser Auth)";
          }
          if (configStatus) {
            configStatus.textContent =
              "Timed out waiting for Google browser sign-in. Click the button again to retry.";
            configStatus.className = "ai-status-line is-err";
          }
          return;
        }
        fetch("/api/gemini/status")
          .then(function (r) {
            return r.json();
          })
          .then(function (data) {
            if (data.oauth_logged_in) {
              stopLoginPolling();
              updateGeminiStatusUI(data);
            } else if (data.login_in_progress) {
              updateGeminiStatusUI(data);
            } else {
              stopLoginPolling();
              updateGeminiStatusUI(data);
            }
          })
          .catch(function () {
            // Transient poll error; keep trying until timeout
          });
      }, 2000);
    }

    function populateModelSelectForProvider(providerId, provInfo) {
      if (!modelSelect) return;
      modelSelect.textContent = "";
      if (providerId === "gemini") {
        const g1 = document.createElement("optgroup");
        g1.label = "Google Browser Auth (Antigravity)";
        (provInfo.browser_oauth_models || []).forEach(function (m) {
          const opt = document.createElement("option");
          opt.value = m;
          opt.textContent = m;
          g1.appendChild(opt);
        });
        const g2 = document.createElement("optgroup");
        g2.label = "API Key Models (Optional)";
        (provInfo.api_key_models || []).forEach(function (m) {
          const opt = document.createElement("option");
          opt.value = m;
          opt.textContent = m;
          g2.appendChild(opt);
        });
        modelSelect.appendChild(g1);
        modelSelect.appendChild(g2);
      } else {
        (provInfo.models || []).forEach(function (m) {
          const opt = document.createElement("option");
          opt.value = m;
          opt.textContent = m;
          modelSelect.appendChild(opt);
        });
      }
      if (provInfo.model) {
        const hasOpt = Array.from(modelSelect.options).some(function (o) {
          return o.value === provInfo.model;
        });
        if (!hasOpt) {
          const custom = document.createElement("option");
          custom.value = provInfo.model;
          custom.textContent = provInfo.model;
          modelSelect.appendChild(custom);
        }
        modelSelect.value = provInfo.model;
      }
    }

    function updateLlmStatusUI(fullState) {
      if (!fullState) return;
      llmState = fullState;
      selectedProvider = fullState.active_provider || "gemini";
      if (providerSelect) {
        providerSelect.value = selectedProvider;
      }
      const provs = fullState.providers || {};
      const provInfo = provs[selectedProvider] || {};
      const isGemini = selectedProvider === "gemini";

      populateModelSelectForProvider(selectedProvider, provInfo);

      if (loginBtn) loginBtn.hidden = !isGemini;
      if (advancedKeyDetails) advancedKeyDetails.hidden = !isGemini;
      if (llmKeyPanel) llmKeyPanel.hidden = isGemini;
      if (llmBaseUrlWrap) llmBaseUrlWrap.hidden = selectedProvider !== "openai_compatible";
      if (llmBaseUrlInput && selectedProvider === "openai_compatible" && !llmBaseUrlInput.value) {
        llmBaseUrlInput.value = provInfo.base_url || "";
      }
      if (llmKeyLabel) {
        if (selectedProvider === "claude") llmKeyLabel.textContent = "Anthropic Claude API Key";
        else if (selectedProvider === "openai") llmKeyLabel.textContent = "OpenAI API Key";
        else llmKeyLabel.textContent = "API Key (optional for local Ollama)";
      }

      if (isGemini) {
        updateGeminiStatusUI(provInfo);
        return;
      }

      if (logoutBtn) logoutBtn.hidden = true;
      renderSafeAuthLink("");
      if (statusBadge) {
        const shortName =
          selectedProvider === "claude"
            ? "Claude"
            : selectedProvider === "openai"
            ? "OpenAI GPT"
            : "Custom LLM";
        if (provInfo.configured) {
          statusBadge.textContent = shortName + ": Ready (" + (provInfo.model || "") + ")";
          statusBadge.className = "badge badge-gemini-ok";
        } else {
          statusBadge.textContent = shortName + ": Setup Needed";
          statusBadge.className = "badge badge-gemini-missing";
        }
      }
      if (configStatus) {
        if (provInfo.configured) {
          const detail = provInfo.masked_key ? "key " + provInfo.masked_key : (provInfo.base_url || "ready");
          configStatus.textContent =
            (provInfo.label || selectedProvider) + " connected (" + detail + ") \u00b7 model: " + (provInfo.model || "");
          configStatus.className = "ai-status-line is-ok";
        } else {
          configStatus.textContent =
            selectedProvider === "openai_compatible"
              ? "Enter a base URL (e.g. http://127.0.0.1:11434/v1) and click Save."
              : "Enter your " + (provInfo.label || selectedProvider) + " API key above and click Save.";
          configStatus.className = "ai-status-line is-warn";
        }
      }
    }

    if (window.location.protocol === "file:") {
      if (configStatus) {
        configStatus.textContent =
          "Open http://127.0.0.1:8765/ (python -m job_finder serve) to configure LLMs & upload a resume.";
        configStatus.className = "ai-status-line is-warn";
      }
    } else if (statusBadge || loginBtn || saveKeyBtn || providerSelect) {
      fetch("/api/llm/status")
        .then(function (r) {
          return r.json();
        })
        .then(function (data) {
          if (data && data.providers) {
            updateLlmStatusUI(data);
            if (data.active_provider === "gemini" && data.providers.gemini && data.providers.gemini.login_in_progress) {
              startLoginPolling();
            }
          } else {
            updateGeminiStatusUI(data);
          }
        })
        .catch(function () {
          if (configStatus) {
            configStatus.textContent = "Could not reach local server /api/llm/status.";
            configStatus.className = "ai-status-line is-err";
          }
        });
    }

    if (providerSelect) {
      providerSelect.addEventListener("change", function () {
        if (window.location.protocol === "file:") return;
        const chosen = providerSelect.value;
        fetch("/api/llm/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ provider: chosen }),
        })
          .then(function (resp) {
            return resp.json().then(function (d) {
              return { ok: resp.ok, data: d };
            });
          })
          .then(function (res) {
            if (!res.ok) throw new Error((res.data && res.data.error) || "Failed to switch provider.");
            updateLlmStatusUI(res.data);
          })
          .catch(function (err) {
            if (configStatus) {
              configStatus.textContent = err && err.message ? err.message : String(err);
              configStatus.className = "ai-status-line is-err";
            }
          });
      });
    }

    if (saveLlmBtn) {
      saveLlmBtn.addEventListener("click", function () {
        if (window.location.protocol === "file:") return;
        const payload = {
          provider: selectedProvider,
          model: modelSelect ? modelSelect.value : undefined,
        };
        if (llmKeyInput && llmKeyInput.value.trim()) {
          payload.api_key = llmKeyInput.value.trim();
        }
        if (selectedProvider === "openai_compatible" && llmBaseUrlInput) {
          payload.base_url = llmBaseUrlInput.value.trim();
        }
        saveLlmBtn.disabled = true;
        fetch("/api/llm/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        })
          .then(function (resp) {
            return resp.json().then(function (d) {
              return { ok: resp.ok, data: d };
            });
          })
          .then(function (res) {
            if (!res.ok) throw new Error((res.data && res.data.error) || "Failed to save LLM config.");
            if (llmKeyInput) llmKeyInput.value = "";
            updateLlmStatusUI(res.data);
          })
          .catch(function (err) {
            if (configStatus) {
              configStatus.textContent = err && err.message ? err.message : String(err);
              configStatus.className = "ai-status-line is-err";
            }
          })
          .finally(function () {
            saveLlmBtn.disabled = false;
          });
      });
    }

    if (loginBtn) {
      loginBtn.addEventListener("click", function () {
        if (window.location.protocol === "file:") {
          if (configStatus) {
            configStatus.textContent = "Start the local server first: python -m job_finder serve";
            configStatus.className = "ai-status-line is-err";
          }
          return;
        }
        loginBtn.disabled = true;
        loginBtn.textContent = "Opening Google\u2026";
        renderLoginProgress("Starting official Google browser authorization\u2026");
        fetch("/api/gemini/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        })
          .then(function (resp) {
            return resp.json().then(function (d) {
              return { ok: resp.ok, data: d };
            });
          })
          .then(function (res) {
            if (!res.ok) {
              throw new Error((res.data && res.data.error) || "Could not start Google sign-in.");
            }
            updateGeminiStatusUI(res.data);
            if (!res.data.oauth_logged_in) {
              startLoginPolling();
            }
          })
          .catch(function (err) {
            stopLoginPolling();
            loginBtn.disabled = false;
            loginBtn.textContent = "Sign in with Google (Browser Auth)";
            renderSafeAuthLink("");
            if (configStatus) {
              configStatus.textContent = err && err.message ? err.message : String(err);
              configStatus.className = "ai-status-line is-err";
            }
          });
      });
    }

    if (logoutBtn) {
      logoutBtn.addEventListener("click", function () {
        stopLoginPolling();
        logoutBtn.disabled = true;
        fetch("/api/gemini/logout", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        })
          .then(function (resp) {
            return resp.json();
          })
          .then(function (data) {
            updateGeminiStatusUI(data);
          })
          .catch(function (err) {
            if (configStatus) {
              configStatus.textContent = err && err.message ? err.message : String(err);
              configStatus.className = "ai-status-line is-err";
            }
          })
          .finally(function () {
            logoutBtn.disabled = false;
          });
      });
    }

    if (modelSelect) {
      modelSelect.addEventListener("change", function () {
        if (window.location.protocol === "file:") return;
        const model = modelSelect.value;
        if (!model) return;
        fetch("/api/llm/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ provider: selectedProvider, model: model }),
        })
          .then(function (resp) {
            return resp.json().then(function (d) {
              return { ok: resp.ok, data: d };
            });
          })
          .then(function (res) {
            if (res.ok) updateLlmStatusUI(res.data);
          })
          .catch(function () {
            // Keep UI quiet on transient save error
          });
      });
    }

    if (saveKeyBtn) {
      saveKeyBtn.addEventListener("click", function () {
        if (window.location.protocol === "file:") {
          if (configStatus) {
            configStatus.textContent = "Start the local server first: python -m job_finder serve";
            configStatus.className = "ai-status-line is-err";
          }
          return;
        }
        const apiKey = keyInput ? keyInput.value.trim() : "";
        const model = modelSelect ? modelSelect.value : "";
        if (!apiKey && !model) return;
        saveKeyBtn.disabled = true;
        fetch("/api/gemini/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ api_key: apiKey || undefined, model: model || undefined }),
        })
          .then(function (resp) {
            return resp.json().then(function (d) {
              return { ok: resp.ok, data: d };
            });
          })
          .then(function (res) {
            if (!res.ok) throw new Error((res.data && res.data.error) || "Failed to save key.");
            if (keyInput) keyInput.value = "";
            stopLoginPolling();
            updateGeminiStatusUI(res.data);
          })
          .catch(function (err) {
            if (configStatus) {
              configStatus.textContent = err && err.message ? err.message : String(err);
              configStatus.className = "ai-status-line is-err";
            }
          })
          .finally(function () {
            saveKeyBtn.disabled = false;
          });
      });
    }

    function setSelectedFile(file) {
      selectedFile = file || null;
      if (fileLabel) {
        fileLabel.textContent = selectedFile
          ? selectedFile.name + " (" + Math.max(1, Math.round(selectedFile.size / 1024)) + " KB)"
          : "Choose or drop a resume file";
      }
      if (analyzeBtn) {
        analyzeBtn.disabled = !selectedFile;
      }
      if (uploadStatus) {
        uploadStatus.textContent = "";
        uploadStatus.className = "ai-status-line";
      }
    }

    if (fileInput) {
      fileInput.addEventListener("change", function () {
        setSelectedFile(fileInput.files && fileInput.files[0]);
      });
    }

    if (dropzone) {
      ["dragenter", "dragover"].forEach(function (evName) {
        dropzone.addEventListener(evName, function (e) {
          e.preventDefault();
          dropzone.classList.add("is-dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (evName) {
        dropzone.addEventListener(evName, function (e) {
          e.preventDefault();
          dropzone.classList.remove("is-dragover");
        });
      });
      dropzone.addEventListener("drop", function (e) {
        const dt = e.dataTransfer;
        if (dt && dt.files && dt.files[0]) {
          setSelectedFile(dt.files[0]);
        }
      });
    }

    if (analyzeBtn) {
      analyzeBtn.addEventListener("click", function () {
        if (!selectedFile) return;
        if (window.location.protocol === "file:") {
          if (uploadStatus) {
            uploadStatus.textContent = "Open http://127.0.0.1:8765/ to upload and analyze with Gemini.";
            uploadStatus.className = "ai-status-line is-err";
          }
          return;
        }
        analyzeBtn.disabled = true;
        analyzeBtn.textContent = "Analyzing with Gemini\u2026";
        if (uploadStatus) {
          uploadStatus.textContent = "";
          uploadStatus.className = "ai-status-line is-warn";
          const wrap = document.createElement("div");
          wrap.className = "prep-progress-box";
          const top = document.createElement("div");
          top.className = "prep-progress-top";
          const sp = document.createElement("span");
          sp.className = "prep-spinner";
          sp.setAttribute("aria-hidden", "true");
          top.appendChild(sp);
          const lbl = document.createElement("span");
          lbl.className = "prep-progress-label";
          lbl.textContent = "Extracting resume text, calling Gemini LLM, and scoring jobs\u2026";
          top.appendChild(lbl);
          wrap.appendChild(top);
          const tr = document.createElement("div");
          tr.className = "prep-progress-track prep-progress-track-wide";
          tr.setAttribute("role", "progressbar");
          tr.setAttribute("aria-label", "Analyzing resume with Gemini");
          const fl = document.createElement("div");
          fl.className = "prep-progress-fill";
          tr.appendChild(fl);
          wrap.appendChild(tr);
          uploadStatus.appendChild(wrap);
        }

        const reader = new FileReader();
        reader.onload = function () {
          const dataUrl = String(reader.result || "");
          fetch("/api/resume/analyze", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              filename: selectedFile.name,
              content_base64: dataUrl,
              use_gemini: true,
            }),
          })
            .then(function (resp) {
              return resp.json().then(function (d) {
                return { ok: resp.ok, status: resp.status, data: d };
              });
            })
            .then(function (res) {
              if (!res.ok) {
                const err = new Error((res.data && res.data.error) || "HTTP " + res.status);
                err.code = (res.data && res.data.code) || "";
                throw err;
              }
              if (uploadStatus) {
                uploadStatus.textContent =
                  "Done! Matched " + res.data.matched_count + " jobs for " + res.data.candidate_name + ". Reloading...";
                uploadStatus.className = "ai-status-line is-ok";
              }
              window.location.href = res.data.redirect || "/";
            })
            .catch(function (err) {
              analyzeBtn.disabled = false;
              analyzeBtn.textContent = "Analyze with Gemini & Find Matches";
              if (err && err.code === "MISSING_GEMINI_KEY" && loginBtn) {
                loginBtn.focus();
              }
              if (uploadStatus) {
                uploadStatus.textContent = err && err.message ? err.message : String(err);
                uploadStatus.className = "ai-status-line is-err";
              }
            });
        };
        reader.onerror = function () {
          analyzeBtn.disabled = false;
          analyzeBtn.textContent = "Analyze with Gemini & Find Matches";
          if (uploadStatus) {
            uploadStatus.textContent = "Could not read selected file.";
            uploadStatus.className = "ai-status-line is-err";
          }
        };
        reader.readAsDataURL(selectedFile);
      });
    }
  }

  /* ------------------------------------------------------------------------
     Live Hourly Job Sync Bar
     ------------------------------------------------------------------------ */
  function initLiveRefresh() {
    const syncBar = document.getElementById("job-sync-bar");
    const statusText = document.getElementById("sync-status-text");
    const nextRunEl = document.getElementById("sync-next-run");
    const dotEl = document.getElementById("sync-status-dot");
    const refreshBtn = document.getElementById("refresh-jobs-btn");
    const reloadBtn = document.getElementById("sync-reload-btn");
    if (!syncBar || window.location.protocol === "file:") {
      return;
    }

    const pageGeneratedAt = document.body.getAttribute("data-generated-at") || "";
    let manualTriggered = false;
    let pollHandle = null;

    function formatLocalTime(iso) {
      if (!iso) return "";
      try {
        const dt = new Date(iso);
        if (Number.isNaN(dt.getTime())) return "";
        return dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      } catch (_err) {
        return "";
      }
    }

    function schedulePoll(ms) {
      if (pollHandle !== null) {
        window.clearTimeout(pollHandle);
      }
      pollHandle = window.setTimeout(pollStatus, ms);
    }

    function applyRefreshStatus(data) {
      if (!data) return;
      const isRunning = Boolean(data.running);
      if (refreshBtn) {
        refreshBtn.disabled = isRunning;
        refreshBtn.textContent = isRunning ? "Refreshing\u2026" : "Refresh Jobs Now";
      }
      if (dotEl) {
        dotEl.className = "sync-dot" + (isRunning ? " is-running" : data.last_status === "partial" ? " is-warn" : " is-ok");
      }
      if (statusText) {
        if (isRunning) {
          statusText.textContent = "Refreshing job sources in background\u2026";
        } else if (data.last_completed_at) {
          const t = formatLocalTime(data.last_completed_at);
          const extra = data.goozali_plan ? " \u00b7 Goozali: " + data.goozali_plan : "";
          statusText.textContent = "Last sync " + (t || data.last_completed_at) + extra;
        }
      }
      if (nextRunEl) {
        if (data.enabled && data.next_run_at) {
          const nt = formatLocalTime(data.next_run_at);
          nextRunEl.textContent = nt ? "(Next hourly sync: " + nt + ")" : "(Hourly sync active)";
        } else if (!data.enabled) {
          nextRunEl.textContent = "(Auto-refresh off)";
        }
      }

      if (data.report_generated_at && pageGeneratedAt && data.report_generated_at !== pageGeneratedAt) {
        if (manualTriggered && !isRunning) {
          window.location.reload();
          return;
        }
        if (reloadBtn) {
          reloadBtn.hidden = false;
        }
        if (statusText && !isRunning) {
          statusText.textContent = "New job matches ready (" + data.report_generated_at + ").";
        }
      }

      if (!isRunning) {
        manualTriggered = false;
      }
      schedulePoll(isRunning ? 4000 : 60000);
    }

    function pollStatus() {
      fetch("/api/refresh/status")
        .then(function (r) {
          return r.json();
        })
        .then(applyRefreshStatus)
        .catch(function () {
          schedulePoll(60000);
        });
    }

    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        manualTriggered = true;
        refreshBtn.disabled = true;
        refreshBtn.textContent = "Starting\u2026";
        fetch("/api/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        })
          .then(function (r) {
            return r.json();
          })
          .then(applyRefreshStatus)
          .catch(function () {
            manualTriggered = false;
            refreshBtn.disabled = false;
            refreshBtn.textContent = "Refresh Jobs Now";
          });
      });
    }

    if (reloadBtn) {
      reloadBtn.addEventListener("click", function () {
        window.location.reload();
      });
    }

    pollStatus();
  }

  /* ------------------------------------------------------------------------
     Authenticated User Controls (per-user workspace + Sign Out)
     ------------------------------------------------------------------------ */
  function initAuthControls() {
    const signInLink = document.getElementById("auth-signin-link");
    const userMenu = document.getElementById("auth-user-menu");
    const avatarEl = document.getElementById("auth-user-avatar");
    const pill = document.getElementById("auth-user-pill");
    const ddName = document.getElementById("auth-user-dropdown-name");
    const ddEmail = document.getElementById("auth-user-email");
    const logoutBtn = document.getElementById("auth-logout-btn");

    if (window.location.protocol === "file:") {
      if (signInLink) signInLink.hidden = true;
      if (userMenu) userMenu.hidden = true;
      return;
    }

    function initialsFor(label) {
      const cleaned = String(label || "").trim();
      if (!cleaned) return "?";
      const parts = cleaned.split(/\s+/).filter(Boolean);
      if (parts.length >= 2) {
        return (parts[0][0] + parts[1][0]).toUpperCase();
      }
      return cleaned.slice(0, 2).toUpperCase();
    }

    if (signInLink) {
      const nextParam = encodeURIComponent(window.location.pathname || "/");
      signInLink.setAttribute("href", "/login?next=" + nextParam);
    }

    if (userMenu) {
      document.addEventListener("click", function (ev) {
        if (userMenu.open && !userMenu.contains(ev.target)) {
          userMenu.open = false;
        }
      });
      document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && userMenu.open) {
          userMenu.open = false;
        }
      });
    }

    fetch("/api/auth/me")
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || !data.authenticated || !data.user) {
          if (signInLink) signInLink.hidden = false;
          if (userMenu) userMenu.hidden = true;
          return;
        }
        const label = data.user.display_name || data.user.email || "Signed in";
        const email = data.user.email || "";
        if (signInLink) signInLink.hidden = true;
        if (userMenu) userMenu.hidden = false;
        if (avatarEl) avatarEl.textContent = initialsFor(label);
        if (pill) {
          pill.textContent = label;
          pill.title = email;
        }
        if (ddName) ddName.textContent = label;
        if (ddEmail) ddEmail.textContent = email;
        if (logoutBtn) {
          logoutBtn.addEventListener("click", function () {
            logoutBtn.disabled = true;
            fetch("/api/auth/logout", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({}),
            }).finally(function () {
              window.location.href = "/login";
            });
          });
        }
      })
      .catch(function () {
        if (signInLink) signInLink.hidden = false;
      });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initThemeToggle();
    initPreferencesLinks();
    initAuthControls();
    initLiveRefresh();
    initGeminiAndUpload();
    initJobsDashboard();
  });
})();
