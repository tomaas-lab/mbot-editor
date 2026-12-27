import { describe, expect, test } from "bun:test";

const dashboard = new URL("../../../packages/engine/src/mbot_editor/dashboard/", import.meta.url);
const page = await Bun.file(new URL("index.html", dashboard)).text();
const script = await Bun.file(new URL("updater.js", dashboard)).text();

class FakeElement {
  constructor(hidden) {
    this.hidden = hidden;
    this.disabled = false;
    this.open = false;
    this.textContent = "";
    this.dataset = {};
    this.listeners = [];
  }
  set innerHTML(value) {
    throw new Error("The updater must render text only");
  }
  addEventListener(type, listener) {
    expect(type).toBe("click");
    this.listeners.push(listener);
  }
  click() {
    for (const listener of this.listeners) listener();
  }
  removeAttribute(name) {
    delete this[name];
  }
  showModal() {
    this.open = true;
  }
}

function pageElements() {
  const elements = new Map();
  new HTMLRewriter()
    .on("[id]", {
      element(node) {
        elements.set(node.getAttribute("id"), new FakeElement(node.hasAttribute("hidden")));
      },
    })
    .transform(page);
  return elements;
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

async function mount(commands, extras = {}) {
  const elements = pageElements();
  const calls = [];
  const timers = new Map();
  let now = 0;
  let nextTimer = 1;

  class Channel {}
  const invoke = async (command, args) => {
    calls.push([command, args]);
    return commands[command](args);
  };
  const document = {
    getElementById(id) {
      if (!elements.has(id)) throw new Error(`index.html has no #${id}`);
      return elements.get(id);
    },
  };
  const win = commands ? { __TAURI__: { core: { invoke, Channel } }, ...extras } : { ...extras };
  new Function("window", "document", "setTimeout", "clearTimeout", script)(
    win,
    document,
    (callback, delay) => {
      timers.set(nextTimer, { callback, at: now + delay });
      return nextTimer++;
    },
    (id) => timers.delete(id),
  );
  await flush();

  return {
    calls,
    byId: (id) => document.getElementById(id),
    count: (command) => calls.filter(([name]) => name === command).length,
    async click(id) {
      const node = document.getElementById(id);
      expect(node.hidden || node.disabled).toBe(false);
      node.click();
      await flush();
    },
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].callback();
        await flush();
      }
      now = end;
    },
  };
}

function snapshot(state, overrides = {}) {
  return {
    currentVersion: "0.1.3",
    canInstall: true,
    manualReason: null,
    releasePageUrl: "https://github.com/example/robot/releases/latest",
    state,
    ...overrides,
  };
}

const available = {
  status: "available",
  version: "0.2.0",
  notes: "Faster uploads\n<img src=x onerror=alert(1)>",
  pubDate: "2026-01-02T12:00:00Z",
  releaseUrl: "https://github.com/example/robot/releases/tag/v0.2.0",
};
const mountState = (state, overrides) =>
  mount({ get_updater_state: () => snapshot(state, overrides), open_release_page: () => null });

describe("dashboard updater", () => {
  test("stays hidden and idle in a standalone browser", async () => {
    const app = await mount(null);
    expect(app.byId("app-update").hidden).toBe(true);
    expect(app.byId("app-update").listeners).toEqual([]);
  });

  test("header pill follows the update state", async () => {
    for (const [state, text] of [
      [{ status: "idle" }, "v0.1.3"],
      [{ status: "checking" }, "Checking…"],
      [{ status: "upToDate", checkedAtMs: 1767355200000 }, "v0.1.3"],
      [available, "Update v0.2.0"],
      [{ status: "downloading", version: "0.2.0", downloaded: 0, total: null }, "Downloading…"],
      [{ status: "downloading", version: "0.2.0", downloaded: 45, total: 100 }, "Downloading 45%"],
      [{ status: "installing", version: "0.2.0" }, "Installing…"],
      [{ status: "error", message: "offline" }, "v0.1.3"],
    ]) {
      const app = await mountState(state);
      const pill = app.byId("app-update");
      expect([pill.hidden, pill.textContent, pill.dataset.status]).toEqual([false, text, state.status]);
    }
  });

  test("an available update shows its notes as text and offers to install", async () => {
    const app = await mountState(available);
    await app.click("app-update");
    expect(app.byId("update-dialog").open).toBe(true);
    expect(app.byId("update-current").textContent).toBe("Installed version 0.1.3");
    expect(app.byId("update-status").textContent).toBe("Version 0.2.0 is available.");
    expect(app.byId("update-date").textContent).toBe("Released January 2, 2026");
    expect(app.byId("update-notes").textContent).toBe(available.notes);
    expect(app.byId("update-install").hidden).toBe(false);
    expect(app.byId("update-release").hidden).toBe(true);
    expect(app.byId("update-hint").hidden).toBe(true);

    await app.click("update-notes-link");
    expect(app.calls.at(-1)).toEqual(["open_release_page", { version: "0.2.0" }]);
  });

  test("a copy that cannot update itself explains why and opens the release page", async () => {
    for (const [manualReason, hint] of [
      ["packagedInstall", /package manager/],
      ["readOnlyLocation", /read-only location/],
      ["devBuild", /Development builds/],
    ]) {
      const app = await mountState(available, { canInstall: false, manualReason });
      expect(app.byId("update-hint").hidden).toBe(false);
      expect(app.byId("update-hint").textContent).toMatch(hint);
      expect(app.byId("update-install").hidden).toBe(true);
      await app.click("update-release");
      expect(app.calls.at(-1)).toEqual(["open_release_page", { version: "0.2.0" }]);
    }
  });

  test("a build without an update feed cannot check", async () => {
    const app = await mountState({ status: "idle" }, { canInstall: false, manualReason: "notConfigured" });
    expect(app.byId("update-check").disabled).toBe(true);
    expect(app.byId("update-hint").textContent).toMatch(/not configured/);
  });

  test("Check now reports progress, then the result", async () => {
    const reply = Promise.withResolvers();
    let state = { status: "upToDate", checkedAtMs: null };
    const app = await mount({
      get_updater_state: () => snapshot(state),
      check_for_update: () => reply.promise,
    });
    expect(app.byId("update-status").textContent).toBe("mBot Editor is up to date.");

    state = { status: "checking" };
    await app.click("update-check");
    expect(app.byId("app-update").textContent).toBe("Checking…");
    expect(app.byId("update-check").disabled).toBe(true);

    state = { status: "error", message: "Unable to check for updates: offline" };
    reply.resolve(snapshot(state));
    await flush();
    expect(app.count("check_for_update")).toBe(1);
    expect(app.byId("update-error").textContent).toBe(state.message);
    expect(app.byId("update-error").hidden).toBe(false);
    expect(app.byId("update-check").disabled).toBe(false);
  });

  test("installing streams progress and surfaces a failure", async () => {
    const reply = Promise.withResolvers();
    let state = available;
    let channel;
    const app = await mount({
      get_updater_state: () => snapshot(state),
      install_update: ({ onEvent }) => {
        channel = onEvent;
        return reply.promise;
      },
    });
    const send = (next) => channel.onmessage(snapshot((state = next)));

    await app.click("update-install");
    expect(app.byId("update-install").hidden).toBe(true);
    expect(app.byId("update-check").disabled).toBe(true);
    expect(app.byId("update-bar").hidden).toBe(false);

    send({ status: "downloading", version: "0.2.0", downloaded: 512_000, total: 2_048_000 });
    expect(app.byId("app-update").textContent).toBe("Downloading 25%");
    expect(app.byId("update-bar").value).toBe(25);
    expect(app.byId("update-bytes").textContent).toBe("512 kB of 2.0 MB");

    send({ status: "installing", version: "0.2.0" });
    expect(app.byId("app-update").textContent).toBe("Installing…");
    expect(app.byId("update-bar").value).toBeUndefined();

    send({ status: "error", message: "Unable to install the update: bad signature" });
    reply.reject(state.message);
    await flush();
    expect(app.byId("update-error").textContent).toBe(state.message);
    expect(app.byId("update-bar").hidden).toBe(true);
    expect(app.byId("update-check").disabled).toBe(false);
  });

  test("a release page that fails to open keeps the update installable", async () => {
    const app = await mount({
      get_updater_state: () => snapshot(available),
      open_release_page: () => Promise.reject("No browser"),
    });
    await app.click("update-notes-link");
    expect(app.byId("update-error").textContent).toBe("No browser");
    expect(app.byId("update-install").hidden).toBe(false);
  });

  test("the startup check lights up the pill, even when the dialog was opened first", async () => {
    let state = { status: "idle" };
    const app = await mount({ get_updater_state: () => snapshot(state) });
    await app.click("app-update");
    state = { status: "checking" };
    await app.advance(5000);
    expect(app.byId("app-update").textContent).toBe("Checking…");
    state = available;
    await app.advance(500);
    expect(app.byId("app-update").textContent).toBe("Update v0.2.0");

    const settled = app.count("get_updater_state");
    await app.advance(60_000);
    expect(app.count("get_updater_state")).toBe(settled);
  });

  test("warns before restarting when the Python editor has unsaved changes", async () => {
    let dirty = true;
    const app = await mount(
      { get_updater_state: () => snapshot(available) },
      { pythonEditor: { hasUnsavedDraft: () => dirty } },
    );
    expect(app.byId("update-draft-warning").hidden).toBe(false);
    expect(app.byId("update-draft-warning").textContent).toMatch(/unsaved changes/i);

    dirty = false;
    await app.click("app-update");
    expect(app.byId("update-draft-warning").hidden).toBe(true);
  });

  test("polling gives up on a check that never ends", async () => {
    const app = await mountState({ status: "checking" });
    await app.advance(120_000);
    const polls = app.count("get_updater_state");
    expect(polls).toBeGreaterThan(60);
    await app.advance(120_000);
    expect(app.count("get_updater_state")).toBe(polls);
  });
});
