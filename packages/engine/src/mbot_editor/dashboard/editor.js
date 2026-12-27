const pythonEditor = (() => {
  "use strict";
  const get = id => document.getElementById("edit-" + id);
  const panel = document.getElementById("editor");
  const dialog = get("confirm");
  const draftKey = "mbot2.python";
  const hello = `import cyberpi

# Change the message inside the quotes.
message = "Hello mBot2!"

# Display the message on the CyberPi screen.
cyberpi.display.show_label(message, 16, 8, 40, index=1)
`;
  let source = hello;
  let port = null;
  let busy = false;
  let errorLine;
  let filename = "my-mbot2.py";
  let examples;
  let record = null;
  let slot = null;
  let dirty = false;

  function draftStatus(saved) {
    get("draft").classList.toggle("failed", !saved);
    get("name").textContent = filename;
    get("name").title = filename;
    get("plan").hidden = !slot;
    get("plan").textContent = "Planned slot · " + slot?.number;
    get("copy").hidden = !record;
    get("draft").textContent = saved ? (dirty ? "Local draft · Unsaved changes" :
      record ? "Saved in library" : "Local draft") :
      "Draft not saved locally. Export the .py file to keep it.";
  }
  try {
    const saved = JSON.parse(localStorage.getItem(draftKey));
    if (typeof saved?.source === "string") {
      source = saved.source;
      filename = saved.filename || filename;
      record = saved.record || null;
      slot = saved.slot || null;
      dirty = saved.dirty ?? true;
    }
    draftStatus(true);
  } catch { draftStatus(false); }

  const code = CodeMirror(get("code"), {
    value: source, mode: "python", lineNumbers: true, screenReaderLabel: "MicroPython program",
    lineWrapping: true, indentUnit: 4, tabSize: 4, indentWithTabs: false,
    extraKeys: {
      Tab: cm => cm.somethingSelected() ? cm.indentSelection("add") : cm.execCommand("insertSoftTab"),
      "Shift-Tab": "indentLess",
      Esc: () => get("check").focus()
    }
  });
  code.getInputField().setAttribute("aria-describedby", "edit-help");
  new ResizeObserver(() => {
    if (!panel.hidden) code.refresh();
    else {
      examples = null;
      panel.querySelector("dialog[open]")?.close("cancel");
    }
  }).observe(get("code"));

  function report(message, failed = false) {
    get("result").textContent = message;
    get("result").classList.toggle("failed", failed);
  }
  function persist() {
    try {
      localStorage.setItem(draftKey, JSON.stringify({source: code.getValue(), filename, record, slot, dirty}));
      draftStatus(true);
    } catch { draftStatus(false); }
  }

  code.on("change", (_, change) => {
    if (errorLine) code.removeLineClass(errorLine, "wrap", "edit-error-line");
    errorLine = null;
    report("");
    if (change.origin !== "setValue") {
      dirty = true;
      persist();
    }
  });

  async function store(copy) {
    const fromModel = slot && isModel(slot);
    const saved = await library.save(code.getValue(), filename, record, copy);
    if (!saved) return;
    if (copy) slot = null;
    if (slot) slot.id = saved.id;
    record = {id: saved.id, version: saved.version};
    filename = saved.name + ".py";
    dirty = false;
    persist();
    report(fromModel ? "Copy saved. Select it in the slot plan to upload it to this slot." :
      "Saved in library.");
  }
  get("store").onclick = () => run(() => store(false));
  get("copy").onclick = () => run(() => store(true));

  function controls() {
    get("send").disabled = busy || !port;
    for (const id of ["open", "example", "check", "store", "copy"]) get(id).disabled = busy;
  }

  function loadExamples() {
    const select = get("example");
    select.length = 2;
    const request = Promise.all([dashboardRequest("library"), dashboardRequest("programs")])
      .then(([{models, plan}, {programs}]) => {
        if (request !== examples) return;
        if (slot && plan[slot.number - 1] !== slot.id) {
          get("plan").textContent = "Slot " + slot.number + " · Plan changed, check the library";
        }
        for (const model of models) {
          if (!model.archived) select.add(new Option(model.name, model.id.slice(4)));
        }
        return programs;
      }).catch(() => report("Unable to load available examples.", true));
    examples = request;
  }

  window.renderEditor = (state, paused) => {
    if (!examples) loadExamples();
    port = !paused && state.time && state.shield === "mbot2" ? state.port : null;
    get("device").textContent = paused ? "Resume the connection to upload the program." :
      port ? "mBot2 · " + port : "Connect an mBot2 over USB to upload the program.";
    if (dialog.open && dialog.dataset.port !== port) dialog.close("cancel");
    controls();
  };

  async function run(action) {
    if (busy) return;
    busy = true;
    controls();
    code.setOption("readOnly", true);
    try {
      return await action();
    } catch (error) {
      if (error.line) {
        const line = Math.min(error.line, code.lineCount()) - 1;
        if (!errorLine) errorLine = code.addLineClass(line, "wrap", "edit-error-line");
        code.setCursor(line, 0);
        code.scrollIntoView({line, ch: 0}, 40);
      }
      report((error.line ? "Line " + error.line + " · " : "") + error.message, true);
    } finally {
      busy = false;
      code.setOption("readOnly", false);
      controls();
    }
  }

  async function confirmReplace(box) {
    if (panel.hidden) return false;
    box.returnValue = "cancel";
    box.showModal();
    await new Promise(resolve => box.addEventListener("close", resolve, {once: true}));
    return box.returnValue === "replace" && !panel.hidden;
  }

  async function replace(text, name, item = null, planned = null) {
    if (typeof text !== "string") throw new Error("Example unavailable.");
    if (dirty && code.getValue() !== text) {
      const confirmed = panel.hidden
        ? await library.confirm("Replace local draft?", "Your changes in Python are not saved in the library.", "Replace")
        : await confirmReplace(get("discard"));
      if (!confirmed) return;
    }
    filename = name;
    record = item;
    slot = planned;
    dirty = false;
    code.setValue(text);
    code.clearHistory();
    persist();
    if (panel.hidden) document.querySelector('[data-mode="python"]').click();
    code.focus();
  }

  get("example").onchange = event => {
    const {value: key, text} = event.target.selectedOptions[0];
    event.target.value = "";
    if (key === "hello") run(() => replace(hello, "hello.py"));
    else if (key) run(async () => replace((await examples)?.[key], text + ".py"));
  };
  get("open").onclick = () => get("file").click();
  get("file").onchange = event => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) run(async () => {
      const text = await library.readFile(file);
      await replace(text, file.name);
    });
  };
  get("save").onclick = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([code.getValue()], {type: "text/plain;charset=utf-8"}));
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };

  panel.addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      get("store").click();
    }
  });

  async function verify(send) {
    const source = code.getValue();
    const selected = port;
    report("Checking syntax…");
    const checked = await dashboardRequest("check", {source});
    if (!send) return report("Python syntax OK · " + checked.size + " bytes. Verify CyberPi compatibility on hardware.");
    if (!selected || selected !== port || panel.hidden) return report("Upload cancelled.");
    report("Reading selected slot from robot…");
    const destination = {slot: slot?.number, planned: slot?.id};
    const target = await dashboardRequest("target", {source, ...destination});
    if (panel.hidden || target.port !== selected || port !== selected ||
        !Number.isInteger(target.slot) || typeof target.name !== "string") {
      throw new Error("Target slot not confirmed. Check the robot connection.");
    }
    get("target").textContent = filename + " · " + checked.size + " bytes\n" + target.port + " · Slot " + target.slot +
      '\nSelected program "' + target.name + '"';
    const conflict = get("conflict");
    conflict.hidden = target.filename === "main" + target.slot + ".py";
    conflict.textContent = conflict.hidden ? "" :
      "The startup setting also points to " + target.filename +
      ". The destination is uncertain. Cancel if a program must be kept.";
    dialog.dataset.port = selected;
    if (!await confirmReplace(dialog) || port !== selected) return report("Upload cancelled.");
    report("Uploading… Keep this page open and the robot connected.");
    const warn = event => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    try {
      const result = await dashboardRequest("upload", {source, token: target.token});
      report("File received · " + result.size + " bytes. Check the CyberPi screen and restart if needed.");
    } finally {
      window.removeEventListener("beforeunload", warn);
    }
  }
  get("check").onclick = () => run(() => verify(false));
  get("send").onclick = () => run(() => verify(true));
  controls();
  const api = {
    hasUnsavedDraft() {
      return dirty;
    },
    updated(previous, saved) {
      if (record?.id !== saved.id || record.version !== previous.version) return;
      if (saved.archived) {
        record = slot = null;
      } else {
        record.version = saved.version;
        filename = saved.name + ".py";
      }
      persist();
    },
    open(program, planned = null) {
      if (busy) throw new Error("Finish the current operation in Python first.");
      const item = isModel(program) ? null : {id: program.id, version: program.version};
      const destination = planned ? {number: planned, id: program.id} : null;
      return run(() => replace(program.source, program.name + ".py", item, destination));
    }
  };
  window.pythonEditor = api;
  return api;
})();
