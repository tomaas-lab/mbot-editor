"use strict";

function renderGamepad(pad) {
  const face = document.querySelector(".gamepad svg");
  const states = [];
  for (const button of face.querySelectorAll("[data-key]")) {
    const key = button.dataset.key;
    const value = pad?.[key];
    button.dataset.state = value ?? "";
    if (value != null) {
      states.push(key + (value ? " pressed" : " released"));
    }
  }
  face.setAttribute("aria-label", states.join(", ") || "Buttons unavailable");

  for (const side of ["L", "R"]) {
    for (const axis of [side + "x", side + "y"]) {
      const value = pad?.[axis];
      document.getElementById("pad-" + axis).textContent =
        value == null ? "—" : (value > 0 ? "+" : "") + value;
    }
    const dot = document.getElementById("pad-" + side);
    const x = pad?.[side + "x"];
    const y = pad?.[side + "y"];
    const available = x != null && y != null;
    dot.parentNode.classList.toggle("missing", !available);
    dot.setAttribute("visibility", available ? "visible" : "hidden");
    if (available) {
      const scale = 26 / Math.max(100, Math.hypot(x, y));
      const line = dot.previousElementSibling;
      line.setAttribute("x2", x * scale);
      line.setAttribute("y2", -y * scale);
      dot.setAttribute("cx", x * scale);
      dot.setAttribute("cy", -y * scale);
    }
  }
}

const technical = document.getElementById("technical");
const zones = ["L2", "L1", "R1", "R2"];
const controls = {left:"←", up:"↑", middle:"OK", down:"↓", right:"→", a:"A", b:"B"};

for (const zone of zones) {
  const block = document.createElement("div");
  block.innerHTML = `<small>${zone}</small><i></i><b>—</b>
    <small>Gray <b data-value="line.gray${zone}"></b></small>
    <small>Light <b data-value="line.light${zone}"></b></small>`;
  technical.querySelector(".swatches").append(block);
}

for (const [key, label] of Object.entries(controls)) {
  const button = document.createElement("span");
  button.textContent = label;
  button.dataset.control = key;
  technical.querySelector(".keys").append(button);
}

for (let i = 1; i <= 8; i++) {
  const light = document.createElement("span");
  light.innerHTML = `<small>${i}</small><b data-value="lights.led${i}"></b>`;
  technical.querySelector(".lights").append(light);
}

function drawServoTrace(svg, traces, column, now) {
  const start = now - 30000;
  for (const [i, path] of [...svg.children].entries()) {
    let line = "", lift = true;
    for (const row of traces) {
      const value = row[column + i];
      if (row[0] < start || value == null) {
        lift = true;
        continue;
      }
      const x = (row[0] - start) * 400 / 30000;
      const y = 78 - 74 * (i === 0 ? (value + 100) / 200 : value / 180);
      line += (lift ? "M" : "L") + x + " " + y;
      lift = false;
    }
    path.setAttribute("d", line);
  }
}

function renderAdvanced(state) {
  const groups = state.advanced || {};
  renderGamepad(groups.pad || {});
  for (const el of technical.querySelectorAll("[data-stamp]")) {
    const group = groups[el.dataset.stamp];
    el.textContent = group ? clock.format(group.time) :
      group === null ? "Unavailable" : state.time ? "Waiting" : "—";
  }
  for (const el of technical.querySelectorAll("[data-value], [data-base]")) {
    const [group, key] = (el.dataset.value || "").split(".");
    const v = el.dataset.base ? state[el.dataset.base] : groups[group]?.[key];
    const value = Object.is(v, -0) ? 0 : v;
    let text = "—";
    if (typeof value === "string") text = value === "mbot2" ? "mBot2" : value;
    if (Number.isFinite(value)) {
      text = el.hasAttribute("data-bool") ? (value ? "Yes" : "No") :
        number.format(value) + (el.dataset.unit || "");
    }
    el.textContent = text;
  }
  byId("language").textContent = groups.language ? groups.language[0].toUpperCase() + groups.language.slice(1) : "—";
  for (const key of technical.querySelectorAll("[data-control]")) {
    const value = groups.controls?.[key.dataset.control];
    key.dataset.pressed = value ?? "";
    key.title = value == null ? "Unavailable" : value ? "Pressed" : "Released";
  }
  const imu = groups.imu;
  const board = technical.querySelector(".board");
  const ready = [imu?.yaw, imu?.pitch, imu?.roll].every(Number.isFinite);
  board.hidden = !ready;
  if (ready) {
    board.style.transform = `rotateX(53deg) rotateZ(${imu.yaw}deg) rotateX(${imu.pitch}deg) rotateY(${imu.roll}deg)`;
  }
  for (const [i, block] of [...technical.querySelector(".swatches").children].entries()) {
    const color = groups.colors?.[zones[i]];
    const hex = Number.isInteger(color) && color >= 0 && color <= 0xffffff
      ? "#" + color.toString(16).padStart(6, "0").toUpperCase() : "";
    block.querySelector("i").style.backgroundColor = hex;
    block.querySelector("b").textContent = hex || "—";
    block.title = hex ? `R ${color >> 16} · G ${(color >> 8) & 255} · B ${color & 255}` : "";
  }
  drawServoTrace(byId("armTrace"), groups.traces || [], 1, state.time);
  drawServoTrace(byId("clawTrace"), groups.traces || [], 3, state.time);
}
