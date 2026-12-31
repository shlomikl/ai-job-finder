/* AI Job Finder — Sign In / Create Account Controller (Zero-Dependency, XSS-Safe) */
(function () {
  "use strict";

  const THEME_STORAGE_KEY = "ai-job-finder-theme";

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

  function initTheme() {
    let theme = "light";
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "dark" || saved === "light") {
        theme = saved;
      } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
        theme = "dark";
      }
    } catch (_err) {
      // Ignore storage errors
    }
    applyTheme(theme);
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const cur = document.documentElement.getAttribute("data-theme") || "light";
        const next = cur === "dark" ? "light" : "dark";
        try {
          localStorage.setItem(THEME_STORAGE_KEY, next);
        } catch (_err) {
          // Ignore storage errors
        }
        applyTheme(next);
      });
    });
  }

  function safeNextPath() {
    try {
      const params = new URLSearchParams(window.location.search || "");
      const next = params.get("next") || "/";
      if (next.startsWith("/") && !next.startsWith("//") && !next.includes("\\")) {
        return next;
      }
    } catch (_err) {
      // Fallback safely to root
    }
    return "/";
  }

  function showError(msg) {
    const banner = document.getElementById("auth-error-banner");
    if (!banner) return;
    if (!msg) {
      banner.hidden = true;
      banner.textContent = "";
      return;
    }
    banner.textContent = msg;
    banner.hidden = false;
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTheme();

    const tabSignIn = document.getElementById("tab-signin");
    const tabSignUp = document.getElementById("tab-signup");
    const signInForm = document.getElementById("signin-form");
    const signUpForm = document.getElementById("signup-form");
    const signInBtn = document.getElementById("signin-submit");
    const signUpBtn = document.getElementById("signup-submit");

    function selectMode(mode) {
      const isUp = mode === "signup";
      showError("");
      if (tabSignIn) {
        tabSignIn.classList.toggle("is-active", !isUp);
        tabSignIn.setAttribute("aria-selected", String(!isUp));
      }
      if (tabSignUp) {
        tabSignUp.classList.toggle("is-active", isUp);
        tabSignUp.setAttribute("aria-selected", String(isUp));
      }
      if (signInForm) signInForm.hidden = isUp;
      if (signUpForm) signUpForm.hidden = !isUp;
    }

    if (tabSignIn) tabSignIn.addEventListener("click", function () { selectMode("signin"); });
    if (tabSignUp) tabSignUp.addEventListener("click", function () { selectMode("signup"); });

    if (window.location.pathname === "/register") {
      selectMode("signup");
    }

    // Show/hide password toggles
    document.querySelectorAll("[data-toggle-password]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const targetId = btn.getAttribute("data-toggle-password");
        const input = targetId ? document.getElementById(targetId) : null;
        if (!input) return;
        const showing = input.type === "text";
        input.type = showing ? "password" : "text";
        btn.textContent = showing ? "Show" : "Hide";
        btn.setAttribute("aria-pressed", String(!showing));
        btn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
      });
    });

    // Display any OAuth redirect error safely (strictly textContent)
    try {
      const oauthErr = new URLSearchParams(window.location.search || "").get("oauth_error");
      if (oauthErr) {
        showError(oauthErr);
      }
    } catch (_err) {
      // Ignore query parsing errors
    }

    const oauthButtons = Array.from(document.querySelectorAll("[data-oauth-provider]"));
    const oauthState = {};

    function wireOauthButton(btn, providerMeta) {
      const pid = btn.getAttribute("data-oauth-provider") || "";
      if (!pid) return;
      oauthState[pid] = providerMeta || { id: pid, label: pid, configured: false, env_vars: [] };
      const isReady = Boolean(providerMeta && providerMeta.configured);
      btn.classList.toggle("is-unconfigured", !isReady);
      if (!isReady && providerMeta && Array.isArray(providerMeta.env_vars) && providerMeta.env_vars.length) {
        btn.title = "Set " + providerMeta.env_vars.join(" & ") + " in .env to enable " + providerMeta.label + " sign-in.";
      } else {
        btn.title = "Sign in or register with " + ((providerMeta && providerMeta.label) || pid);
      }
    }

    oauthButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const pid = btn.getAttribute("data-oauth-provider") || "";
        const meta = oauthState[pid];
        if (!meta || !meta.configured) {
          const envs = meta && Array.isArray(meta.env_vars) && meta.env_vars.length
            ? meta.env_vars.join(" and ")
            : pid.toUpperCase() + "_OAUTH_CLIENT_ID and " + pid.toUpperCase() + "_OAUTH_CLIENT_SECRET";
          const label = (meta && meta.label) || pid;
          showError(label + " sign-in is not configured yet. Set " + envs + " in your server .env file.");
          return;
        }
        const startUrl = meta.start_url || ("/auth/oauth/" + encodeURIComponent(pid) + "/start");
        window.location.href = startUrl + "?next=" + encodeURIComponent(safeNextPath());
      });
    });

    // Check whether public registration & OAuth providers are enabled
    fetch("/api/auth/me")
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data && data.authenticated) {
          window.location.href = safeNextPath();
          return;
        }
        if (data && Array.isArray(data.oauth_providers)) {
          const byId = {};
          data.oauth_providers.forEach(function (p) { byId[p.id] = p; });
          oauthButtons.forEach(function (btn) {
            const pid = btn.getAttribute("data-oauth-provider") || "";
            if (byId[pid]) wireOauthButton(btn, byId[pid]);
          });
        }
        if (data && data.allow_registration === false && tabSignUp) {
          tabSignUp.hidden = true;
          selectMode("signin");
        }
      })
      .catch(function () {
        // Ignore transient network check
      });

    if (signInForm) {
      signInForm.addEventListener("submit", function (e) {
        e.preventDefault();
        showError("");
        const email = (document.getElementById("signin-email") || {}).value || "";
        const password = (document.getElementById("signin-password") || {}).value || "";
        if (signInBtn) {
          signInBtn.disabled = true;
          signInBtn.textContent = "Signing In\u2026";
        }
        fetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: email.trim(), password: password }),
        })
          .then(function (resp) {
            return resp.json().then(function (d) { return { ok: resp.ok, data: d }; });
          })
          .then(function (res) {
            if (!res.ok) {
              throw new Error((res.data && res.data.error) || "Sign in failed.");
            }
            window.location.href = safeNextPath();
          })
          .catch(function (err) {
            showError(err && err.message ? err.message : String(err));
            if (signInBtn) {
              signInBtn.disabled = false;
              signInBtn.textContent = "Sign In";
            }
          });
      });
    }

    if (signUpForm) {
      signUpForm.addEventListener("submit", function (e) {
        e.preventDefault();
        showError("");
        const displayName = (document.getElementById("signup-name") || {}).value || "";
        const email = (document.getElementById("signup-email") || {}).value || "";
        const password = (document.getElementById("signup-password") || {}).value || "";
        if (signUpBtn) {
          signUpBtn.disabled = true;
          signUpBtn.textContent = "Creating Account\u2026";
        }
        fetch("/api/auth/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            display_name: displayName.trim(),
            email: email.trim(),
            password: password,
          }),
        })
          .then(function (resp) {
            return resp.json().then(function (d) { return { ok: resp.ok, data: d }; });
          })
          .then(function (res) {
            if (!res.ok) {
              throw new Error((res.data && res.data.error) || "Could not create account.");
            }
            window.location.href = safeNextPath();
          })
          .catch(function (err) {
            showError(err && err.message ? err.message : String(err));
            if (signUpBtn) {
              signUpBtn.disabled = false;
              signUpBtn.textContent = "Create Account";
            }
          });
      });
    }
  });
})();
