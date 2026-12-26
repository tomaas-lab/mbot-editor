"use strict";

async function dashboardRequest(path, body) {
  const headers = {"X-MBot-Monitor": "1"};
  if (body) headers["Content-Type"] = "application/json";
  let response, data;
  try {
    response = await fetch("/api/" + path, {
      method: body ? "POST" : "GET", headers, body: JSON.stringify(body)
    });
    data = await response.json();
  } catch {
    throw new Error(path === "upload" ? "Upload not confirmed. Check the robot before trying again." :
      "Unable to reach the local server.");
  }
  if (!response.ok) {
    const message = data.error === "invalid syntax" ? "Invalid syntax." : data.error;
    throw Object.assign(new Error(message), {line: data.line, status: response.status});
  }
  return data;
}

function isModel(program) {
  return program.id.startsWith("app:");
}

const library = (() => {
  const get = id => document.getElementById("lib-" + id);
  const slots = document.getElementById("slots");
  const dialog = get("dialog");
  let data;
  let archives = false;
  let online = false;
  let paused = false;
  let busy = false;
  let reading = false;

  async function ask(title, description, label, name) {
    const input = get("name");
    get("title").textContent = title;
    get("description").textContent = description;
    get("confirm").textContent = label;
    input.hidden = input.disabled = name === undefined;
    input.value = name || "";
    dialog.returnValue = "cancel";
    dialog.showModal();
    if (!input.hidden) {
      input.focus();
      input.select();
    }
    await new Promise(resolve => dialog.addEventListener("close", resolve, {once: true}));
    if (dialog.returnValue !== "ok") return null;
    return input.hidden ? true : input.value.trim().replace(/\.py$/i, "").trim();
  }

  get("name").onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      get("confirm").click();
    }
  };

  async function readFile(file) {
    if (!/\.py$/i.test(file.name) || file.size > 65536) {
      throw new Error("Choose a .py file up to 64 KiB.");
    }
    try {
      return new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
    } catch {
      throw new Error("Unable to decode this Python file as UTF-8.");
    }
  }

  async function save(source, filename, record, copy) {
    let name = filename.replace(/\.py$/i, "");
    if (copy || !record) {
      name = await ask(copy ? "Save a copy" : "Save to library",
        "Program name on this computer", "Save", copy ? name.slice(0, 56) + " (copy)" : name.slice(0, 64));
      if (name === null) return null;
      archives = false;
      get("search").value = "";
    }
    return dashboardRequest("library", {action: "save", name, source, ...(copy ? null : record)});
  }

  function report(message, failed = false) {
    get("message").textContent = message;
    get("message").classList.toggle("failed", failed);
  }

  function available() {
    return [...data.programs, ...data.models].filter(p => !p.archived && p.source !== undefined);
  }

  function drawSlots() {
    if (!data) return;
    renderSlots(slots, {online, paused, reading, busy, programs: available(), plan: data.plan, snapshot: data.snapshot}, {
      assign(slot, id) {
        run(async () => {
          await dashboardRequest("library", {action: "assign", slot, id, previous: data.plan[slot - 1]});
          data.plan[slot - 1] = id;
          report("Slot plan saved on this computer.");
        });
      },
      refresh() {
        run(async () => {
          data.snapshot = await dashboardRequest("slots", {});
        }, true);
      },
      open(slot) {
        run(() => pythonEditor.open(available().find(p => p.id === data.plan[slot - 1]), slot));
      }
    });
  }

  async function run(action, usb = false) {
    if (busy) return;
    busy = true;
    reading = usb;
    const focus = document.activeElement;
    for (const id of ["new", "import", "reload"]) get(id).disabled = true;
    report("");
    drawSlots();
    if (data) slots.querySelector(".slot-error").textContent = "";
    try {
      await action();
    } catch (error) {
      if (slots.contains(focus) || usb) {
        slots.querySelector(".slot-error").textContent = error.message;
      } else {
        report(error.message, true);
      }
      if (error.status === 409 && data) {
        await fetchLibrary().catch(() => {});
      }
    } finally {
      busy = reading = false;
      get("reload").disabled = false;
      get("new").disabled = get("import").disabled = !data;
      drawSlots();
      if (document.activeElement === document.body && slots.contains(focus)) focus.focus();
    }
  }

  async function fetchLibrary() {
    const [latest, {programs}] = await Promise.all([
      dashboardRequest("library"), dashboardRequest("programs").catch(() => ({programs: {}}))
    ]);
    for (const model of latest.models) model.source = programs[model.id.slice(4)];
    data = latest;
    showList();
  }

  function load() {
    return run(fetchLibrary);
  }

  async function create(file) {
    const source = file ? await readFile(file) : "";
    const saved = await save(source, file?.name || "My program", null, false);
    if (!saved) return;
    data.programs.unshift(saved);
    showList();
    report("Program saved to library.");
    await pythonEditor.open(saved);
  }

  async function change(program, action) {
    const {id, version, name, source} = program;
    const model = isModel(program);
    let saved;
    if (action === "copy") {
      saved = await save(source, name, null, true);
      if (!saved) return;
      data.programs.unshift(saved);
    } else {
      const body = {action: action === "delete" ? "archive" : action, id, version};
      if (action === "save") {
        body.name = await ask(model ? "Rename template" : "Rename program", "New name", "Rename", name);
        if (body.name === null || body.name === name) return;
        if (model) body.action = "rename";
        else body.source = source;
      }
      if (action === "delete" && !await ask('Remove "' + name + '"?',
        "This template will be hidden from the library and slot plan on this computer. Source files, your copies, and " +
        "the robot are not changed. You can restore it from the archive.", "Remove")) return;
      if (action === "archive" && !await ask('Archive "' + name + '"?',
        "This program will be removed from the local slot plan. You can restore it from the archive.", "Archive")) return;
      saved = await dashboardRequest("library", body);
      pythonEditor.updated(program, saved);
      Object.assign(program, saved);
      if (saved.archived) data.plan = data.plan.map(key => key === id ? null : key);
    }
    showList();
    report('"' + saved.name + '" ' + {archive: "archived", delete: "removed", restore: "restored", copy: "created", save: "renamed"}[action] + ".");
  }

  function row(program) {
    const node = document.getElementById("program-row").content.firstElementChild.cloneNode(true);
    const open = node.querySelector(".lib-open");
    open.querySelector("bdi").textContent = program.name;
    open.title = program.name;
    const model = isModel(program);
    open.querySelector("small").textContent = model ? (program.archived ? "Template · " : "") + program.id.slice(4) + ".py"
      : new Date(program.modified).toLocaleString("en-US", {dateStyle: "medium", timeStyle: "short"});
    open.disabled = !!program.archived;
    open.onclick = () => run(() => pythonEditor.open(program));
    const actions = program.archived ? ["restore"] : ["save", "copy", model ? "delete" : "archive"];
    for (const button of node.querySelectorAll("[data-action]")) {
      const action = button.dataset.action;
      if (!actions.includes(action)) {
        button.remove();
        continue;
      }
      button.setAttribute("aria-label", button.title + " " + program.name);
      button.onclick = () => run(() => change(program, action));
    }
    return node;
  }

  function showList() {
    if (!data) return;
    const query = get("search").value.trim().toLocaleLowerCase("en");
    const items = (archives ? [...data.programs, ...data.models] : data.programs)
      .filter(p => !!p.archived === archives && p.name.toLocaleLowerCase("en").includes(query));
    items.sort(get("sort").value === "name" ? (a, b) => a.name.localeCompare(b.name, "en", {numeric: true})
      : (a, b) => (b.modified || 0) - (a.modified || 0));
    document.getElementById("collection-label").textContent = archives ? "Archive" : "My programs";
    document.getElementById("program-count").textContent = items.length;
    get("archive").textContent = archives ? "Back to programs" : "Archive";
    get("archive").setAttribute("aria-pressed", archives);
    get("list").replaceChildren(...items.map(row));
    if (!items.length) {
      const empty = document.createElement("p");
      empty.textContent = query ? "No matching programs." : archives ? "No archived programs." :
        "Create a program or open a template below to get started.";
      get("list").append(empty);
    }
    const models = available().filter(isModel);
    get("models").replaceChildren(...models.map(row));
    if (!models.length) {
      get("models").textContent = data.models.some(m => !m.archived) ? "Templates unavailable." :
        "No active templates. Restore a removed template from the archive.";
    }
  }

  get("new").onclick = () => run(() => create());
  get("import").onclick = () => get("file").click();
  get("file").onchange = event => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) run(() => create(file));
  };
  get("archive").onclick = () => {
    archives = !archives;
    get("search").value = "";
    report("");
    showList();
  };
  get("search").oninput = showList;
  get("sort").onchange = showList;
  get("reload").onclick = load;

  function connection(state, pause) {
    const connected = Boolean(!pause && state.time && state.shield === "mbot2");
    if (connected === online && paused === pause) return;
    online = connected;
    paused = pause;
    drawSlots();
  }

  return {load, connection, readFile, save, confirm: ask};
})();
