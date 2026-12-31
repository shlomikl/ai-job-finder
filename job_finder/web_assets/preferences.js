/* AI Job Finder — Preferences Fine-Tuning UI Controller (Zero-Dependency, XSS-Safe) */
(function () {
  "use strict";

  const THEME_STORAGE_KEY = "ai-job-finder-theme";

  const DEFAULT_WEIGHTS = {
    skills: 0.40,
    title: 0.25,
    seniority: 0.15,
    keywords: 0.10,
    location_mode: 0.10,
  };

  const TEXT_LIST_FIELDS = [
    "target_roles",
    "must_have_skills",
    "nice_to_have_skills",
    "exclude_keywords",
    "exclude_companies",
    "locations",
    "fields",
  ];

  const WEIGHT_INPUTS = {
    skills: "w_skills",
    title: "w_title",
    seniority: "w_seniority",
    keywords: "w_keywords",
    location_mode: "w_location_mode",
  };

  let extraSeniorityValues = [];

  /* ------------------------------------------------------------------------
     Theme Toggle
     ------------------------------------------------------------------------ */
  function getPreferredTheme() {
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") return saved;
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
     UI Feedback Helpers (Strictly textContent — No innerHTML)
     ------------------------------------------------------------------------ */
  function setBanner(kind, message, showReportLink) {
    const banner = document.getElementById("feedback-banner");
    const textEl = document.getElementById("feedback-text");
    const linkEl = document.getElementById("feedback-report-link");
    if (!banner || !textEl) return;

    banner.className = "banner banner-" + kind;
    textEl.textContent = message;
    if (linkEl) {
      linkEl.hidden = !showReportLink;
    }
  }

  function setModeBadges(isResumeOnly) {
    const headerBadge = document.getElementById("header-mode-badge");
    const modeVal = document.getElementById("status-mode-val");
    const label = isResumeOnly ? "Resume-Only Mode" : "Fine-Tuned Preferences Mode";

    if (headerBadge) {
      headerBadge.textContent = label;
      headerBadge.className =
        "badge " + (isResumeOnly ? "badge-mode-resume" : "badge-mode-finetuned");
    }
    if (modeVal) {
      modeVal.textContent = label;
    }
  }

  function setBusy(isBusy) {
    ["save-btn", "run-btn", "reset-btn", "reset-weights-btn"].forEach(function (id) {
      const el = document.getElementById(id);
      if (el) el.disabled = isBusy;
    });
  }

  function splitCommaList(raw) {
    return String(raw || "")
      .split(",")
      .map(function (item) {
        return item.trim();
      })
      .filter(Boolean);
  }

  function updateWeightsSum() {
    const labelEl = document.getElementById("weights-total-label");
    const badgeEl = document.getElementById("weights-status-badge");
    let sum = 0;

    Object.keys(WEIGHT_INPUTS).forEach(function (key) {
      const input = document.getElementById(WEIGHT_INPUTS[key]);
      const val = input ? parseFloat(input.value) : 0;
      if (!Number.isNaN(val) && val > 0) {
        sum += val;
      }
    });

    const pct = Math.round(sum * 100);
    if (labelEl) {
      labelEl.textContent = "Total Weight Sum: " + sum.toFixed(2) + " (" + pct + "%)";
    }
    if (badgeEl) {
      if (sum <= 0) {
        badgeEl.textContent = "Sum must be > 0";
        badgeEl.className = "badge badge-prio-high";
      } else if (Math.abs(sum - 1.0) < 0.005) {
        badgeEl.textContent = "Balanced (1.00)";
        badgeEl.className = "badge badge-mode-finetuned";
      } else {
        badgeEl.textContent = "Will auto-normalize to 1.00";
        badgeEl.className = "badge badge-prio-medium";
      }
    }
  }

  function updateMinScoreReadout() {
    const input = document.getElementById("min_match_score");
    const readout = document.getElementById("min_match_score_readout");
    if (!input || !readout) return;
    const raw = parseInt(input.value, 10);
    const val = Number.isNaN(raw) ? 0 : Math.max(0, Math.min(100, raw));
    readout.textContent = val + "%";
  }

  /* ------------------------------------------------------------------------
     Populate & Collect Form
     ------------------------------------------------------------------------ */
  function populateForm(data) {
    const prefs = (data && data.preferences) || {};

    TEXT_LIST_FIELDS.forEach(function (fieldId) {
      const el = document.getElementById(fieldId);
      if (el) {
        el.value = Array.isArray(prefs[fieldId]) ? prefs[fieldId].join(", ") : "";
      }
    });

    // Work modes checkboxes
    const workSet = new Set(
      (prefs.work_modes || []).map(function (m) {
        return String(m).toLowerCase();
      })
    );
    document.querySelectorAll('input[name="work_modes"]').forEach(function (cb) {
      cb.checked = workSet.has(cb.value.toLowerCase());
    });

    // Seniority checkboxes (preserve any unrecognized custom values)
    const knownSeniority = new Set();
    const prefSeniority = Array.isArray(prefs.seniority_levels) ? prefs.seniority_levels : [];
    const prefSeniorityLower = new Set(
      prefSeniority.map(function (s) {
        return String(s).toLowerCase();
      })
    );
    document.querySelectorAll('input[name="seniority_levels"]').forEach(function (cb) {
      knownSeniority.add(cb.value.toLowerCase());
      cb.checked = prefSeniorityLower.has(cb.value.toLowerCase());
    });
    extraSeniorityValues = prefSeniority.filter(function (s) {
      return !knownSeniority.has(String(s).toLowerCase());
    });

    // Boolean flags
    const aiEl = document.getElementById("ai_only");
    const mgrEl = document.getElementById("managerial_only");
    const stEl = document.getElementById("startup_only");
    if (aiEl) aiEl.checked = Boolean(prefs.ai_only);
    if (mgrEl) mgrEl.checked = Boolean(prefs.managerial_only);
    if (stEl) stEl.checked = Boolean(prefs.startup_only);

    // Numeric bounds
    const ageEl = document.getElementById("max_job_age_days");
    const appEl = document.getElementById("max_applicants");
    const scoreEl = document.getElementById("min_match_score");
    if (ageEl) {
      ageEl.value = prefs.max_job_age_days !== null && prefs.max_job_age_days !== undefined
        ? String(prefs.max_job_age_days)
        : "";
    }
    if (appEl) {
      appEl.value = prefs.max_applicants !== null && prefs.max_applicants !== undefined
        ? String(prefs.max_applicants)
        : "";
    }
    if (scoreEl) {
      scoreEl.value = String(prefs.min_match_score ?? 0);
    }

    // Scoring weights
    const weights = prefs.scoring_weights || {};
    Object.keys(WEIGHT_INPUTS).forEach(function (key) {
      const el = document.getElementById(WEIGHT_INPUTS[key]);
      if (el) {
        const val = weights[key] !== undefined ? Number(weights[key]) : DEFAULT_WEIGHTS[key];
        el.value = Number.isNaN(val) ? String(DEFAULT_WEIGHTS[key]) : val.toFixed(2);
      }
    });

    setModeBadges(Boolean(data && data.is_resume_only));
    updateWeightsSum();
    updateMinScoreReadout();
  }

  function collectPayload() {
    const payload = {};

    TEXT_LIST_FIELDS.forEach(function (fieldId) {
      const el = document.getElementById(fieldId);
      payload[fieldId] = el ? splitCommaList(el.value) : [];
    });

    payload.work_modes = Array.from(
      document.querySelectorAll('input[name="work_modes"]:checked')
    ).map(function (cb) {
      return cb.value;
    });

    const checkedSeniority = Array.from(
      document.querySelectorAll('input[name="seniority_levels"]:checked')
    ).map(function (cb) {
      return cb.value;
    });
    payload.seniority_levels = checkedSeniority.concat(extraSeniorityValues);

    payload.ai_only = Boolean(document.getElementById("ai_only")?.checked);
    payload.managerial_only = Boolean(document.getElementById("managerial_only")?.checked);
    payload.startup_only = Boolean(document.getElementById("startup_only")?.checked);

    const ageStr = (document.getElementById("max_job_age_days")?.value || "").trim();
    const appStr = (document.getElementById("max_applicants")?.value || "").trim();
    const scoreStr = (document.getElementById("min_match_score")?.value || "0").trim();

    payload.max_job_age_days = ageStr === "" ? null : Number(ageStr);
    payload.max_applicants = appStr === "" ? null : Number(appStr);
    payload.min_match_score = scoreStr === "" ? 0 : Number(scoreStr);

    const weights = {};
    Object.keys(WEIGHT_INPUTS).forEach(function (key) {
      const raw = document.getElementById(WEIGHT_INPUTS[key])?.value;
      const num = parseFloat(raw);
      weights[key] = Number.isNaN(num) ? 0 : num;
    });
    payload.scoring_weights = weights;

    return payload;
  }

  /* ------------------------------------------------------------------------
     API Calls: GET /api/status, GET/POST/DELETE /api/preferences, POST /api/run
     ------------------------------------------------------------------------ */
  function renderStatusStrip(status) {
    const resumeVal = document.getElementById("status-resume-val");
    const resumeSub = document.getElementById("status-resume-sub");
    const liVal = document.getElementById("status-linkedin-val");
    const liSub = document.getElementById("status-linkedin-sub");
    const gzVal = document.getElementById("status-goozali-val");
    const gzSub = document.getElementById("status-goozali-sub");
    const modeSub = document.getElementById("status-mode-sub");
    const fetchGzCheckbox = document.getElementById("opt_fetch_goozali");

    const resume = status.resume || {};
    if (resumeVal && resumeSub) {
      if (resume.found && resume.path) {
        const parts = String(resume.path).replace(/\\/g, "/").split("/");
        resumeVal.textContent = parts[parts.length - 1];
        resumeSub.textContent = resume.path;
      } else {
        resumeVal.textContent = "No file in resumes/";
        resumeSub.textContent = "Sample fallback active when running";
      }
    }

    const li = status.linkedin || {};
    if (liVal && liSub) {
      const jobsCount = Number(li.jobs_count || 0);
      if (li.jobs_exists || li.profile_exists || li.oauth_token_set) {
        const bits = [];
        if (li.jobs_exists) bits.push(jobsCount + " saved jobs");
        if (li.profile_exists) bits.push("Profile imported");
        if (li.oauth_token_set) bits.push("OAuth connected");
        liVal.textContent = bits.join(" \u00B7 ");
        liSub.textContent = li.profile_summary?.name
          ? "Profile: " + li.profile_summary.name
          : "LinkedIn local cache ready";
      } else {
        liVal.textContent = "Not imported yet";
        liSub.textContent = "Run CLI linkedin import or browser sync";
      }
    }

    const gz = status.goozali || {};
    if (gzVal && gzSub) {
      if (gz.configured) {
        gzVal.textContent = "Connected";
        gzSub.textContent = "Key source: " + (gz.key_source || "configured");
      } else {
        gzVal.textContent = "Not authenticated";
        gzSub.textContent = "Run: python -m job_finder goozali login";
      }
      if (fetchGzCheckbox && !gz.configured) {
        fetchGzCheckbox.checked = false;
      }
    }

    const prefs = status.preferences || {};
    setModeBadges(Boolean(prefs.is_resume_only));

    if (modeSub) {
      const lastRun = status.last_run;
      if (lastRun && lastRun.generated_at) {
        const count = lastRun.matched_count ?? 0;
        modeSub.textContent = "Last run: " + lastRun.generated_at + " (" + count + " matches)";
      } else {
        modeSub.textContent = status.reports_ready
          ? "Report ready at /"
          : "No report generated yet";
      }
    }
  }

  async function refreshStatus() {
    try {
      const res = await fetch("/api/status");
      if (!res.ok) return;
      const data = await res.json();
      renderStatusStrip(data);
    } catch (_err) {
      // Keep page usable even if status call fails transiently
    }
  }

  async function loadPreferences() {
    try {
      const res = await fetch("/api/preferences");
      const data = await res.json();
      if (!res.ok) {
        setBanner("error", "Could not load preferences: " + (data.error || res.statusText), false);
        return;
      }
      populateForm(data);
      const modeMsg = data.is_resume_only
        ? "Currently in Resume-Only Mode (zero narrowing filters active)."
        : "Fine-Tuned Preferences loaded from " + (data.preferences_path || "config/preferences.json") + ".";
      setBanner("info", modeMsg, false);
    } catch (err) {
      setBanner("error", "Failed to reach local server API: " + String(err), false);
    }
  }

  async function savePreferences() {
    const payload = collectPayload();
    const weightSum = Object.values(payload.scoring_weights).reduce(function (a, b) {
      return a + (Number.isFinite(b) ? b : 0);
    }, 0);
    if (weightSum <= 0) {
      setBanner("error", "Total scoring weights must be greater than 0.", false);
      return false;
    }

    setBusy(true);
    try {
      const res = await fetch("/api/preferences", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setBanner("error", "Validation error: " + (data.error || "Unable to save preferences."), false);
        return false;
      }

      populateForm(data);
      const warnSuffix =
        Array.isArray(data.warnings) && data.warnings.length
          ? " Warnings: " + data.warnings.join(" | ")
          : "";
      const modeText = data.is_resume_only
        ? "Saved — Resume-Only Mode active."
        : "Saved — Fine-Tuned Preferences active.";
      setBanner(warnSuffix ? "warning" : "success", modeText + warnSuffix, false);
      await refreshStatus();
      return true;
    } catch (err) {
      setBanner("error", "Network error while saving preferences: " + String(err), false);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function saveAndRunAnalysis() {
    const saved = await savePreferences();
    if (!saved) return;

    setBusy(true);
    setBanner("info", "Running job matching pipeline & generating updated HTML reports...", false);

    const fetchGoozali = Boolean(document.getElementById("opt_fetch_goozali")?.checked);

    try {
      const res = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          fetch_goozali: fetchGoozali,
          fallback_to_samples: true,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setBanner("error", "Pipeline run failed: " + (data.error || "Unknown error"), false);
        return;
      }

      const modeName = data.mode === "resume_only" ? "Resume-Only" : "Fine-Tuned";
      const demoNote = data.is_demo ? " [Sample Data]" : "";
      const summary =
        "Analysis complete (" +
        modeName +
        demoNote +
        "): " +
        data.matched_count +
        " matched jobs, " +
        data.duplicates_removed +
        " duplicates merged, " +
        data.prep_count +
        " bilingual interview prep plans generated.";
      const warnText =
        Array.isArray(data.warnings) && data.warnings.length
          ? " Note: " + data.warnings.join(" | ")
          : "";

      setBanner(warnText ? "warning" : "success", summary + warnText, true);
      await refreshStatus();
    } catch (err) {
      setBanner("error", "Error triggering pipeline run: " + String(err), false);
    } finally {
      setBusy(false);
    }
  }

  async function resetToResumeOnly() {
    setBusy(true);
    try {
      const res = await fetch("/api/preferences", { method: "DELETE" });
      const data = await res.json();
      if (!res.ok) {
        setBanner("error", "Failed to reset preferences: " + (data.error || res.statusText), false);
        return;
      }
      extraSeniorityValues = [];
      populateForm(data);
      setBanner(
        "success",
        data.message || "Preferences cleared — restored to Resume-Only Mode.",
        false
      );
      await refreshStatus();
    } catch (err) {
      setBanner("error", "Error resetting preferences: " + String(err), false);
    } finally {
      setBusy(false);
    }
  }

  /* ------------------------------------------------------------------------
     Bootstrap Event Listeners
     ------------------------------------------------------------------------ */
  document.addEventListener("DOMContentLoaded", function () {
    initThemeToggle();

    const form = document.getElementById("prefs-form");
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        savePreferences();
      });
    }

    const runBtn = document.getElementById("run-btn");
    if (runBtn) {
      runBtn.addEventListener("click", saveAndRunAnalysis);
    }

    const resetBtn = document.getElementById("reset-btn");
    if (resetBtn) {
      resetBtn.addEventListener("click", resetToResumeOnly);
    }

    const resetWeightsBtn = document.getElementById("reset-weights-btn");
    if (resetWeightsBtn) {
      resetWeightsBtn.addEventListener("click", function () {
        Object.keys(WEIGHT_INPUTS).forEach(function (key) {
          const el = document.getElementById(WEIGHT_INPUTS[key]);
          if (el) el.value = DEFAULT_WEIGHTS[key].toFixed(2);
        });
        updateWeightsSum();
      });
    }

    Object.values(WEIGHT_INPUTS).forEach(function (id) {
      const el = document.getElementById(id);
      if (el) el.addEventListener("input", updateWeightsSum);
    });

    const minScoreEl = document.getElementById("min_match_score");
    if (minScoreEl) {
      minScoreEl.addEventListener("input", updateMinScoreReadout);
    }

    refreshStatus();
    loadPreferences();
    initAuthControls();
  });

  function initAuthControls() {
    const signInLink = document.getElementById("auth-signin-link");
    const userMenu = document.getElementById("auth-user-menu");
    const avatarEl = document.getElementById("auth-user-avatar");
    const pill = document.getElementById("auth-user-pill");
    const ddName = document.getElementById("auth-user-dropdown-name");
    const ddEmail = document.getElementById("auth-user-email");
    const logoutBtn = document.getElementById("auth-logout-btn");

    const cardAvatar = document.getElementById("account-card-avatar");
    const cardName = document.getElementById("account-card-name");
    const cardEmail = document.getElementById("account-card-email");
    const cardBadge = document.getElementById("account-card-badge");
    const cardSignInBtn = document.getElementById("account-signin-btn");
    const cardLogoutBtn = document.getElementById("account-logout-btn");

    function initialsFor(label) {
      const cleaned = String(label || "").trim();
      if (!cleaned) return "?";
      const parts = cleaned.split(/\s+/).filter(Boolean);
      if (parts.length >= 2) {
        return (parts[0][0] + parts[1][0]).toUpperCase();
      }
      return cleaned.slice(0, 2).toUpperCase();
    }

    function doLogout(btn) {
      if (btn) btn.disabled = true;
      fetch("/api/auth/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      }).finally(function () {
        window.location.href = "/login";
      });
    }

    if (signInLink) {
      signInLink.setAttribute("href", "/login?next=%2Fpreferences");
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
        if (data && data.auth_required && !data.authenticated) {
          window.location.href = "/login?next=%2Fpreferences";
          return;
        }
        if (!data || !data.authenticated || !data.user) {
          if (signInLink) signInLink.hidden = false;
          if (userMenu) userMenu.hidden = true;
          if (cardSignInBtn) cardSignInBtn.hidden = false;
          if (cardLogoutBtn) cardLogoutBtn.hidden = true;
          if (cardBadge) {
            cardBadge.textContent = data && data.auth_required ? "Sign in required" : "Single-User Mode";
          }
          return;
        }
        const label = data.user.display_name || data.user.email || "Signed in";
        const email = data.user.email || "";
        const initials = initialsFor(label);

        if (signInLink) signInLink.hidden = true;
        if (userMenu) userMenu.hidden = false;
        if (avatarEl) avatarEl.textContent = initials;
        if (pill) {
          pill.textContent = label;
          pill.title = email;
        }
        if (ddName) ddName.textContent = label;
        if (ddEmail) ddEmail.textContent = email;

        if (cardAvatar) cardAvatar.textContent = initials;
        if (cardName) cardName.textContent = label;
        if (cardEmail) cardEmail.textContent = email || "Isolated user workspace active";
        if (cardBadge) {
          cardBadge.textContent = "Signed In";
          cardBadge.className = "badge badge-mode-finetuned";
        }
        if (cardSignInBtn) cardSignInBtn.hidden = true;
        if (cardLogoutBtn) {
          cardLogoutBtn.hidden = false;
          cardLogoutBtn.addEventListener("click", function () { doLogout(cardLogoutBtn); });
        }
        if (logoutBtn) {
          logoutBtn.addEventListener("click", function () { doLogout(logoutBtn); });
        }
      })
      .catch(function () {
        if (signInLink) signInLink.hidden = false;
      });
  }
})();
