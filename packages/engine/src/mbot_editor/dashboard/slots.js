function renderSlots(root, model, actions) {
  "use strict";
  if (!root.querySelector(".slot-list")) {
    root.setAttribute("aria-labelledby", "slot-title");
    root.innerHTML = `
      <div class="slot-top">
        <h2 id="slot-title">mBot2 slots</h2>
        <button type="button" class="slot-refresh"></button>
      </div>
      <p class="slot-intro">The slot plan is stored on this computer. Every upload to the robot requires confirmation.</p>
      <p class="slot-status" role="status"></p>
      <p class="slot-error" role="alert"></p>
      <div class="slot-columns" aria-hidden="true"><span>Planned program</span><span>Last USB snapshot</span></div>
      <ol class="slot-list">${`
        <li>
          <b class="slot-number"></b>
          <select></select>
          <button type="button" class="slot-open">Open</button>
          <div class="slot-robot">
            <span class="slot-prefix">USB snapshot · </span><bdi class="slot-name"></bdi>
            <span class="slot-active">Selected</span>
          </div>
        </li>`.repeat(8)}
      </ol>
      <p class="slot-file"></p>
      <p class="slot-default">A name like Program3 can still refer to a slot in use.</p>`;
  }

  const {online, reading, busy, programs, plan, snapshot} = model;
  const find = selector => root.querySelector(selector);
  const names = snapshot?.names || [];

  root.classList.toggle("slot-offline", !online);
  const refresh = find(".slot-refresh");
  refresh.hidden = !online;
  refresh.disabled = reading || busy;
  refresh.textContent = reading ? "Reading…" : "Read slot names";
  refresh.onclick = () => actions.refresh();

  const status = [];
  if (!online) status.push(model.paused ? "Paused ·" : "Offline ·");
  if (reading) status.push("Reading over USB.");
  if (snapshot) {
    const date = snapshot.date || new Intl.DateTimeFormat("en-US", {dateStyle: "long", timeStyle: "short"}).format(snapshot.time);
    status.push(`Snapshot from ${date}.`);
    if (!online) status.push("Slot names may have changed since then.");
  } else if (!reading) {
    status.push(online ? "Robot slot names have not been read yet." : "Connect the robot to read slot names.");
  }
  if (find(".slot-status").textContent !== status.join(" ")) find(".slot-status").textContent = status.join(" ");

  root.querySelectorAll(".slot-list li").forEach((row, index) => {
    const n = index + 1;
    const id = plan[index];
    const program = programs.find(item => item.id === id);
    const active = snapshot?.active === n;
    row.classList.toggle("slot-current", active);
    row.querySelector(".slot-number").textContent = n;

    const select = row.querySelector("select");
    const options = [new Option("Unassigned", "")];
    for (const label of ["My programs", "Templates"]) {
      const group = document.createElement("optgroup");
      group.label = label;
      for (const item of programs) {
        if (item.id.startsWith("app:") === (label === "Templates")) group.append(new Option(item.name, item.id));
      }
      if (group.children.length) options.push(group);
    }
    if (id !== null && !program) options.push(new Option("Program not found", id));
    select.replaceChildren(...options);
    select.value = id ?? "";
    select.title = program?.name || "";
    select.classList.toggle("slot-empty", id === null);
    select.setAttribute("aria-label", `Planned program for slot ${n}`);
    select.disabled = busy || reading;
    select.onchange = () => actions.assign(n, select.value || null);

    const open = row.querySelector(".slot-open");
    open.hidden = !program;
    open.disabled = busy || reading;
    open.setAttribute("aria-label", `Open ${program?.name || ""} in Python editor for slot ${n}`);
    open.onclick = () => actions.open(n);

    const name = row.querySelector(".slot-name");
    name.textContent = names[index] || (snapshot ? "Name unavailable" : "Unknown");
    name.classList.toggle("slot-unknown", !names[index]);
    row.querySelector(".slot-active").hidden = !active;
  });

  find(".slot-file").hidden = !snapshot?.filename;
  const mismatch = snapshot?.active && snapshot.filename !== `main${snapshot.active}.py`;
  find(".slot-file").textContent = `Startup file · ${snapshot?.filename}` +
    (mismatch ? ` · Does not match slot ${snapshot.active}. Verify selection before uploading.` : "");
  find(".slot-default").hidden = !names.some(name => /^program\s*\d+$/i.test(name));
}
