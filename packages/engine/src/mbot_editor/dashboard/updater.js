(function () {
  "use strict";

  const POLL_MS = 500;
  const STARTUP_REFRESH_MS = 5000;
  const CHECK_POLL_LIMIT = 70;
  const MANUAL_HINTS = {
    packagedInstall: "A package manager installed this copy, so it cannot update itself. Download new versions from the release page.",
    readOnlyLocation: "This copy is in a read-only location, so it cannot update itself. Use your package manager or the release page.",
    devBuild: "Development builds do not update themselves.",
    notConfigured: "Updates are not configured in this build."
  };

  function formatBytes(bytes) {
    return bytes < 1e6 ? `${Math.round(bytes / 1e3)} kB` : `${(bytes / 1e6).toFixed(1)} MB`;
  }

  function formatDate(value, options) {
    const date = new Date(value ?? NaN);
    return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat("en-US", options).format(date);
  }

  function describe({state, currentVersion, canInstall, manualReason}) {
    const view = {
      pill: `v${currentVersion}`,
      message: "",
      error: "",
      date: "",
      notes: "",
      hint: canInstall ? "" : MANUAL_HINTS[manualReason],
      progress: null,
      canCheck: manualReason !== "notConfigured",
      action: null
    };
    switch (state.status) {
      case "idle":
        view.message = "No update check has completed yet.";
        break;
      case "checking":
        view.pill = view.message = "Checking…";
        view.canCheck = false;
        break;
      case "upToDate": {
        const time = formatDate(state.checkedAtMs, {timeStyle: "short"});
        view.message = "mBot Editor is up to date." + (time && ` Checked at ${time}.`);
        break;
      }
      case "available":
        view.pill = `Update v${state.version}`;
        view.message = `Version ${state.version} is available.`;
        view.date = formatDate(state.pubDate, {dateStyle: "long"});
        view.notes = state.notes || "";
        view.action = canInstall ? "install" : "release";
        break;
      case "downloading": {
        const {downloaded, total} = state;
        const percent = total ? Math.min(100, Math.floor(downloaded / total * 100)) : null;
        view.pill = percent === null ? "Downloading…" : `Downloading ${percent}%`;
        view.message = `Downloading version ${state.version}…`;
        view.progress = {
          percent,
          text: total ? `${formatBytes(downloaded)} of ${formatBytes(total)}` : formatBytes(downloaded)
        };
        view.canCheck = false;
        break;
      }
      case "installing":
        view.pill = "Installing…";
        view.message = `Installing version ${state.version}. mBot Editor will restart.`;
        view.progress = {percent: null, text: ""};
        view.canCheck = false;
        break;
      case "error":
        view.message = "The last update attempt failed.";
        view.error = state.message;
        break;
    }
    return view;
  }

  function start(core) {
    const byId = id => document.getElementById(id);
    const pill = byId("app-update");
    let snapshot;
    let actionError = "";
    let timer;
    let checkPolls = 0;

    function setText(id, value) {
      const node = byId(id);
      if (node.textContent !== value) node.textContent = value;
      node.hidden = !value;
    }

    function render() {
      const {status} = snapshot.state;
      const view = describe(snapshot);
      pill.textContent = view.pill;
      pill.dataset.status = byId("update-status").dataset.status = status;
      setText("update-current", `Installed version ${snapshot.currentVersion}`);
      setText("update-status", view.message);
      setText("update-error", view.error || actionError);
      setText("update-date", view.date && `Released ${view.date}`);
      setText("update-notes", view.notes);
      const draftWarning = view.action === "install" && window.pythonEditor?.hasUnsavedDraft?.()
        ? "You have unsaved changes in the Python editor. Save them in the Library before restarting."
        : "";
      setText("update-draft-warning", draftWarning);
      setText("update-hint", view.hint);
      setText("update-bytes", view.progress?.text ?? "");
      const bar = byId("update-bar");
      bar.hidden = !view.progress;
      if (view.progress?.percent == null) bar.removeAttribute("value");
      else bar.value = view.progress.percent;
      byId("update-check").disabled = !view.canCheck;
      byId("update-install").hidden = view.action !== "install";
      byId("update-release").hidden = view.action !== "release";
      byId("update-notes-link").hidden = view.action === "release";
    }

    function show(next) {
      snapshot = next;
      actionError = "";
      render();
      clearTimeout(timer);
      const {status} = snapshot.state;
      checkPolls = status === "checking" ? checkPolls + 1 : 0;
      const busy = status === "downloading" || status === "installing";
      if (busy || (checkPolls > 0 && checkPolls <= CHECK_POLL_LIMIT)) timer = setTimeout(refresh, POLL_MS);
    }

    async function refresh() {
      show(await core.invoke("get_updater_state"));
    }

    async function run(action) {
      try {
        await action();
      } catch (error) {
        await refresh();
        actionError = String(error);
        render();
      }
    }

    function check() {
      show({...snapshot, state: {status: "checking"}});
      return run(async () => show(await core.invoke("check_for_update")));
    }

    function install() {
      const {version} = snapshot.state;
      const channel = new core.Channel();
      channel.onmessage = show;
      show({...snapshot, state: {status: "downloading", version, downloaded: 0, total: null}});
      return run(() => core.invoke("install_update", {onEvent: channel}));
    }

    function openRelease() {
      const version = snapshot.state.version ?? null;
      return run(() => core.invoke("open_release_page", {version}));
    }

    pill.addEventListener("click", () => {
      byId("update-dialog").showModal();
      refresh();
    });
    byId("update-check").addEventListener("click", check);
    byId("update-install").addEventListener("click", install);
    byId("update-release").addEventListener("click", openRelease);
    byId("update-notes-link").addEventListener("click", openRelease);

    refresh().then(() => {
      pill.hidden = false;
      if (snapshot.state.status === "idle") setTimeout(refresh, STARTUP_REFRESH_MS);
    });
  }

  const core = window.__TAURI__?.core;
  if (core?.invoke) start(core);
})();
