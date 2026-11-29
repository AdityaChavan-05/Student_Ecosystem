"use strict";

/* ==========================================================================
   STUDENT ECOSYSTEM — BOOT & WIRING
   ========================================================================== */

let authMode = "login";

function applyAuth(data) {
  state.authenticated = Boolean(data?.authenticated);
  state.user = data?.user || null;
  state.csrfToken = data?.csrf_token || state.csrfToken;
  if (data?.password_min_length) {
    state.passwordMinLength = data.password_min_length;
  }
  updateProfileUI();
  updateAccountUI();
}

function updateAccountUI() {
  const email = state.user?.email || "Not signed in";
  const sidebarEmail = $("#account-email");
  if (sidebarEmail) sidebarEmail.textContent = email;
  const settingsEmail = $("#settings-account-email");
  if (settingsEmail) settingsEmail.textContent = email;
  const gmailAccount = $("#settings-gmail-account");
  if (gmailAccount) {
    gmailAccount.textContent = state.gmailConnected
      ? state.gmailAccountEmail || "Connected"
      : "Not connected";
  }
}

function showAuthGate() {
  resetUserData();
  state.authenticated = false;
  state.user = null;
  updateProfileUI();
  updateAccountUI();
  const gate = $("#auth-gate");
  if (gate) gate.hidden = false;
  const shell = $(".app-shell");
  if (shell) shell.setAttribute("aria-hidden", "true");
  document.body.classList.add("auth-open");
}

function hideAuthGate() {
  const gate = $("#auth-gate");
  if (gate) gate.hidden = true;
  const shell = $(".app-shell");
  if (shell) shell.removeAttribute("aria-hidden");
  document.body.classList.remove("auth-open");
}

function setAuthMode(mode) {
  authMode = mode === "signup" ? "signup" : "login";
  const signup = authMode === "signup";
  const loginTab = $("#auth-tab-login");
  const signupTab = $("#auth-tab-signup");
  if (loginTab) {
    loginTab.classList.toggle("active", !signup);
    loginTab.setAttribute("aria-selected", String(!signup));
  }
  if (signupTab) {
    signupTab.classList.toggle("active", signup);
    signupTab.setAttribute("aria-selected", String(signup));
  }
  const nameField = $("#auth-name-field");
  if (nameField) nameField.hidden = !signup;
  const submit = $("#auth-submit");
  if (submit) submit.textContent = signup ? "Create account" : "Sign in";
  const password = $("#auth-password");
  if (password) password.autocomplete = signup ? "new-password" : "current-password";
  const error = $("#auth-error");
  if (error) {
    error.hidden = true;
    error.textContent = "";
  }
}

async function handleAuthSubmit(event) {
  event.preventDefault();
  const submit = $("#auth-submit");
  const error = $("#auth-error");
  const email = ($("#auth-email")?.value || "").trim();
  const password = $("#auth-password")?.value || "";
  const name = ($("#auth-name")?.value || "").trim();

  if (error) {
    error.hidden = true;
    error.textContent = "";
  }
  if (submit) submit.disabled = true;

  try {
    // Refresh the anonymous CSRF token after a logout or an expired session.
    const session = await api("/api/auth/me");
    state.csrfToken = session.csrf_token || state.csrfToken;
    const body = authMode === "signup" ? { email, password, name } : { email, password };
    const data = await api(
      authMode === "signup" ? "/api/auth/signup" : "/api/auth/login",
      { method: "POST", body }
    );
    resetUserData();
    applyAuth({
      authenticated: true,
      user: data.user,
      csrf_token: data.csrf_token,
      password_min_length: data.password_min_length,
    });
    hideAuthGate();
    await loadWorkspace();
    toast(
      authMode === "signup" ? "Your workspace is ready." : "Welcome back.",
      { title: "Signed in" }
    );
  } catch (requestError) {
    if (error) {
      error.textContent = requestError.message || "Unable to sign in.";
      error.hidden = false;
    }
  } finally {
    if (submit) submit.disabled = false;
  }
}

async function handleLogout() {
  try {
    const data = await api("/api/auth/logout", { method: "POST" });
    state.csrfToken = data.csrf_token || state.csrfToken;
  } catch {
    /* Clear the local workspace even if the server call fails. */
  }
  window.location.hash = "";
  showAuthGate();
}

async function boot() {
  initTheme();
  initViewModes();
  updateClockUI();
  initGlobalShortcuts();
  bindInterface();
  updateProfileUI();
  updateAccountUI();

  try {
    const me = await api("/api/auth/me");
    applyAuth(me);
  } catch (error) {
    console.error("Session check failed:", error);
    showAuthGate();
    return;
  }

  if (!state.authenticated) {
    showAuthGate();
    return;
  }

  hideAuthGate();
  await loadWorkspace();
}

async function loadWorkspace() {
  try {
    const data = await api("/api/bootstrap");
    state.profile = data.profile || state.profile;
    state.branches = data.branches || [];
    state.topics = data.topics || {};
    state.college = data.college || state.college;
    state.features = data.features || state.features;
    const social = data.features?.social || {};
    state.social = {
      ...social,
      profiles: social.profiles || social.links || [],
    };
    state.stats = data.stats || state.stats;
    state.today = data.today || todayISO();

    const branchSelect = $("#news-branch");
    if (branchSelect) {
      branchSelect.innerHTML = state.branches
        .map((branch) => `<option value="${esc(branch)}">${esc(branch)}</option>`)
        .join("");
      branchSelect.value = state.profile.branch;
    }
    const settingsBranch = $("#settings-branch");
    if (settingsBranch) {
      settingsBranch.innerHTML = state.branches
        .map((branch) => `<option value="${esc(branch)}">${esc(branch)}</option>`)
        .join("");
      settingsBranch.value = state.profile.branch;
    }
    updateProfileUI();
    setActiveView(currentView());
  } catch (error) {
    toast(error.message, { type: "error", title: "Could not connect to the server" });
    console.error("Bootstrap failed:", error);
  }

  await loadBookmarks();
  updateBadges();
  await route();

  // Warm the opportunity + vault data in the background.
  if (!state.loaded.opportunities) {
    fetchOpportunities().then(() => {
      if (
        currentView() === "opportunities" ||
        currentView() === "overview"
      ) {
        rerenderActiveView();
      }
    }).catch(() => {});
  }

  if (!state.loaded.vault) {
    fetchVault().catch(() => {});
  }
}

function bindInterface() {
  /* Mobile navigation ---------------------------------------------------- */
  $("#menu-btn")?.addEventListener("click", () => {
    const open = document.body.classList.toggle("nav-open");
    $("#menu-btn").setAttribute("aria-expanded", String(open));
  });

  document.addEventListener("click", (event) => {
    if (document.body.classList.contains("nav-open")) {
      const sidebar = $("#sidebar");
      // The menu button itself toggles the drawer, so ignore its own click.
      if (sidebar && !sidebar.contains(event.target) && !event.target.closest("#menu-btn")) {
        document.body.classList.remove("nav-open");
        $("#menu-btn")?.setAttribute("aria-expanded", "false");
      }
    }
  });

  $$("[data-open-settings]").forEach((element) => {
    element.addEventListener("click", () => navigate("settings"));
  });

  /* Account -------------------------------------------------------------- */
  $("#auth-form")?.addEventListener("submit", handleAuthSubmit);
  $$("[data-action='auth-mode']").forEach((button) => {
    button.addEventListener("click", () => setAuthMode(button.dataset.mode));
  });
  $("#logout-btn")?.addEventListener("click", handleLogout);
  $("#settings-logout")?.addEventListener("click", () => {
    confirmAction({
      title: "Sign out?",
      message: "Your saved workspace stays on this server and will be here when you sign back in.",
      confirmLabel: "Sign out",
      onConfirm: handleLogout,
    });
  });

  /* Palette -------------------------------------------------------------- */
  $("#search-trigger")?.addEventListener("click", openPalette);
  $("#palette-close")?.addEventListener("click", closePalette);
  $("#palette-overlay")?.addEventListener("click", (event) => {
    if (event.target === $("#palette-overlay")) closePalette();
  });
  $("#palette-input")?.addEventListener("input", (event) => {
    const value = event.target.value;
    renderPalette(value, null);
    debouncedPaletteSearch(value);
  });
  $("#palette-results")?.addEventListener("click", (event) => {
    const option = event.target.closest(".palette-item");
    if (option) activatePaletteOption(option);
  });

  /* Modal ---------------------------------------------------------------- */
  $("#modal-close")?.addEventListener("click", closeModal);
  $("#modal-overlay")?.addEventListener("click", (event) => {
    if (event.target === $("#modal-overlay")) closeModal();
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-close-modal]")) closeModal();
  });

  /* Notifications -------------------------------------------------------- */
  $("#notification-btn")?.addEventListener("click", (event) => {
    event.stopPropagation();
    openNotificationPanel();
  });
  document.addEventListener("click", (event) => {
    const panel = $("#notification-panel");
    if (!panel || panel.hidden) return;
    if (!panel.contains(event.target) && !event.target.closest("#notification-btn")) {
      panel.hidden = true;
    }
  });
  $("#notification-list")?.addEventListener("click", () => {
    closeNotificationPanel();
  });

  /* Global action delegation -------------------------------------------- */
  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-action]");
    if (!trigger) return;
    const action = trigger.dataset.action;
    if (!action || action.startsWith("auth-")) return;
    event.preventDefault();
    handleAction(action, trigger.dataset, trigger).catch((error) => {
      console.error("Action failed:", action, error);
      toast(error.message || "That action could not be completed.", {
        type: "error",
        title: "Something went wrong",
      });
    });
  });

  /* Overview ------------------------------------------------------------- */
  $("#briefing-refresh")?.addEventListener("click", (event) => {
    const button = event.currentTarget;
    handleAction("refresh-briefing", {}, button).catch(() => {});
  });

  /* Campus --------------------------------------------------------------- */
  $("#campus-refresh")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.classList.add("spinning");
    try {
      await loadCampusView(true);
      toast("Campus feed refreshed from the official site and curated guide.", { title: "Up to date" });
    } catch (error) {
      toast(error.message, { type: "error", title: "Refresh failed" });
    } finally {
      button.disabled = false;
      button.classList.remove("spinning");
    }
  });
  $("#campus-search")?.addEventListener("input", (event) => {
    state.filters.campusQuery = event.target.value;
    renderCampus();
  });

  /* Opportunities -------------------------------------------------------- */
  $("#opp-refresh")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.classList.add("spinning");
    try {
      await fetchOpportunities(true);
      renderOpportunities();
      toast("Opportunity radar refreshed.", { title: "Up to date" });
    } catch (error) {
      toast(error.message, { type: "error", title: "Refresh failed" });
    } finally {
      button.disabled = false;
      button.classList.remove("spinning");
    }
  });
  $("#opp-search")?.addEventListener("input", (event) => {
    state.filters.oppQuery = event.target.value;
    renderOpportunities();
  });
  $("#opp-mode")?.addEventListener("change", (event) => {
    state.filters.oppMode = event.target.value;
    renderOpportunities();
  });
  $("#opp-deadline")?.addEventListener("change", (event) => {
    state.filters.oppDeadline = event.target.value;
    renderOpportunities();
  });

  /* News ----------------------------------------------------------------- */
  $("#news-branch")?.addEventListener("change", async (event) => {
    const branch = event.target.value;
    state.profile.branch = branch;
    state.loaded.news = false;
    state.filters.newsTopic = "All";
    updateProfileUI();
    try {
      const updated = await api("/api/profile", { method: "PATCH", body: { branch } });
      if (updated?.profile?.news_preferences) {
        state.profile.news_preferences = updated.profile.news_preferences;
      }
    } catch {
      /* keep the local preference even if the write fails */
    }
    try {
      await loadNewsView(true);
    } catch (error) {
      toast(error.message, { type: "error", title: "Could not load that branch" });
    }
  });
  $("#news-refresh")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.classList.add("spinning");
    try {
      await loadNewsView(true);
      toast("Briefings refreshed.", { title: "Up to date" });
    } catch (error) {
      toast(error.message, { type: "error", title: "Refresh failed" });
    } finally {
      button.disabled = false;
      button.classList.remove("spinning");
    }
  });
  $("#news-search")?.addEventListener("input", (event) => {
    state.filters.newsQuery = event.target.value;
    renderNews();
  });

  /* Mail ----------------------------------------------------------------- */
 $("#gmail-refresh")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;

  try {
    await loadGmailInbox();
    toast("Gmail inbox refreshed.", { title: "Up to date" });
  } catch (error) {
    toast(error.message, { type: "error", title: "Refresh failed" });
  } finally {
    button.disabled = false;
  }
});

$("#gmail-disconnect")?.addEventListener("click", () => {
  confirmAction({
    title: "Disconnect Gmail?",
    message: "The saved Google token will be removed. Existing summaries stay in your history, but no further email can be read until you reconnect.",
    confirmLabel: "Disconnect",
    onConfirm: async () => {
      await api("/api/gmail/disconnect", { method: "POST" });
      state.gmailConnected = false;
      state.gmailAccountEmail = "";
      updateAccountUI();
      state.loaded.gmailInbox = false;
      if (state.currentSummary?.source === "gmail") state.currentSummary = null;
      await checkGmailConnection();
      await loadGmailInbox();
      toast("Gmail disconnected.", { title: "Done", type: "info" });
    },
  });
});

$("#gmail-load-more")?.addEventListener("click", async () => {
  await loadGmailInbox(true);
});

  $("#mail-form")?.addEventListener("submit", handleMailSubmit);
  $("#mail-sample")?.addEventListener("click", sampleNotice);

  const updateMailFileName = (file) => {
    const name = $("#mail-file-name");
    if (name) {
      name.textContent = file ? file.name : "";
      name.hidden = !file;
    }
  };
  $("#mail-file")?.addEventListener("change", (event) => {
    updateMailFileName(event.target.files?.[0]);
  });

  const dropZone = $(".file-drop");
  dropZone?.addEventListener("dragover", (event) => {
    event.preventDefault();
    dropZone.classList.add("dragover");
  });
  dropZone?.addEventListener("dragleave", () => {
    dropZone.classList.remove("dragover");
  });
  dropZone?.addEventListener("drop", (event) => {
    event.preventDefault();
    dropZone.classList.remove("dragover");
    const input = $("#mail-file");
    const files = event.dataTransfer?.files;
    if (input && files?.length) {
      input.files = files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });

  /* Vault ---------------------------------------------------------------- */
  $("#vault-add")?.addEventListener("click", () => openVaultModal(null));
  $("#vault-search")?.addEventListener("input", (event) => {
    state.filters.vaultQuery = event.target.value;
    renderVault();
  });
  $("#vault-type")?.addEventListener("change", (event) => {
    state.filters.vaultType = event.target.value;
    renderVault();
  });
  $("#vault-scope")?.addEventListener("change", (event) => {
    state.filters.vaultScope = event.target.value;
    renderVault();
  });

  /* Tasks ---------------------------------------------------------------- */
  $("#task-add")?.addEventListener("click", () => openTaskModal(null, { priority: "medium", status: "todo" }));
  $("#task-search")?.addEventListener("input", (event) => {
    state.filters.taskQuery = event.target.value;
    renderTasks();
  });
  $("#task-priority")?.addEventListener("change", (event) => {
    state.filters.taskPriority = event.target.value;
    renderTasks();
  });

  /* Settings ------------------------------------------------------------- */
  $("#settings-form")?.addEventListener("submit", handleSettingsSubmit);

  /* Routing -------------------------------------------------------------- */
  window.addEventListener("hashchange", () => {
    route();
    document.body.classList.remove("nav-open");
  });

  // Close mobile navigation after choosing a link.
  $$("[data-nav]").forEach((link) => {
    link.addEventListener("click", () => {
      document.body.classList.remove("nav-open");
      $("#menu-btn")?.setAttribute("aria-expanded", "false");
    });
  });
}

/* --------------------------------------------------------------------------
   Start
   -------------------------------------------------------------------------- */

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
