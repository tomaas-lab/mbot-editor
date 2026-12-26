"use strict";

const byId = id => document.getElementById(id);
const number = new Intl.NumberFormat("en-US", {maximumFractionDigits: 1});
const clock = new Intl.DateTimeFormat("en-US", {timeStyle: "medium"});
const canvas = byId("chart");
const tooltip = byId("tooltip");
const threshold = 15;
let duration = 30;
let state = {};
let paused = false;
let mode;
let timer;
let pending;
let pointer = null;

function draw() {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);

  const left = 32, right = width - 10, top = 10, bottom = height - 27;
  const since = state.time - duration * 1000;
  const points = (state.history || []).filter(([time]) => time >= since);
  const max = Math.max(50, ...points.map(([, value]) => value + 2));
  const step = Math.ceil(max / 25) * 5;
  const x = t => left + (t - since) / (duration * 1000) * (right - left);
  const y = v => bottom - v / (step * 5) * (bottom - top);
  ctx.font = "12px system-ui";
  ctx.fillStyle = "#687a92";
  ctx.textAlign = "right";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 5; i++) {
    const row = y(i * step);
    ctx.fillText(i * step, left - 11, row + 4);
    ctx.strokeStyle = "#e7edf5";
    ctx.beginPath();
    ctx.moveTo(left, row);
    ctx.lineTo(right, row);
    ctx.stroke();
  }
  const ticks = width < 330 ? 2 : 5;
  for (let i = 0; i <= ticks; i++) {
    ctx.textAlign = i === 0 ? "left" : i === ticks ? "right" : "center";
    const text = i === ticks ? "0 s" : "−" + (ticks - i) * duration / ticks + " s";
    ctx.fillText(text, left + i * (right - left) / ticks, height - 4);
  }

  const area = ctx.createLinearGradient(0, top, 0, bottom);
  area.addColorStop(0, "#287bff43");
  area.addColorStop(1, "#287bff03");
  const path = new Path2D();
  const fill = new Path2D();
  let last = null;
  let hover = null;
  for (const [time, value] of points) {
    if (value === null) {
      last = null;
      continue;
    }
    const px = x(time), py = y(value);
    if (last === null) {
      path.moveTo(px, py);
    } else {
      path.lineTo(px, py);
      fill.moveTo(last.x, bottom);
      fill.lineTo(last.x, last.y);
      fill.lineTo(px, py);
      fill.lineTo(px, bottom);
    }
    last = {x: px, y: py, time, value};
    if (pointer !== null && (!hover || Math.abs(px - pointer) < Math.abs(hover.x - pointer))) {
      hover = last;
    }
  }
  ctx.fillStyle = area;
  ctx.fill(fill);
  ctx.lineJoin = "round";
  ctx.strokeStyle = "#1765ed";
  ctx.lineWidth = 2.5;
  ctx.stroke(path);
  ctx.beginPath();
  ctx.moveTo(left, y(threshold));
  ctx.lineTo(right, y(threshold));
  ctx.strokeStyle = "#ec9231";
  ctx.lineWidth = 1.5;
  ctx.setLineDash([5, 5]);
  ctx.stroke();
  ctx.setLineDash([]);

  tooltip.hidden = !hover || Math.abs(hover.x - pointer) > 22;
  if (!tooltip.hidden) {
    ctx.fillStyle = "#9ab6de";
    ctx.fillRect(hover.x, top, 1, bottom - top);
    tooltip.textContent = clock.format(hover.time) + " · " + number.format(hover.value) + " cm";
    tooltip.style.left = Math.max(0, Math.min(hover.x - 65, width - tooltip.offsetWidth)) + "px";
  }
  const dot = tooltip.hidden ? last : hover;
  if (dot) {
    ctx.fillStyle = "#1765ed";
    ctx.beginPath();
    ctx.arc(dot.x, dot.y, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "white";
    ctx.lineWidth = 2;
    ctx.stroke();
  }
}

function render() {
  const status = byId("status");
  const live = Boolean(state.time);
  status.className = paused ? "" : live ? "live" : state.error ? "offline" : "";
  status.textContent = paused ? "Paused" : live ? "Connected" : state.error ? "Disconnected" : "Connecting…";
  const workspace = mode === "library" || mode === "python";
  byId("error").hidden = !state.error || workspace;
  document.querySelector(".update").hidden = workspace;
  if (mode === "library") {
    library.connection(state, paused);
    return;
  }
  byId("error").textContent = state.error || "";
  byId("time").textContent = live ? clock.format(state.time) : "—";
  byId("port").textContent = state.port ?? "—";
  byId("shield").textContent = state.shield === "mbot2" ? "mBot2" : state.shield ?? "—";
  byId("firmware").textContent = state.firmware ?? "—";
  for (const name of ["distance", "arm", "claw", "battery"]) {
    byId(name).textContent = state[name] == null ? "—" : number.format(state[name]);
  }
  byId("level").value = state.battery ?? 0;
  const proximity = byId("proximity");
  proximity.hidden = state.distance == null;
  const near = state.distance < threshold;
  proximity.textContent = near ? "Obstacle nearby" : "Path clear";
  proximity.classList.toggle("near", near);
  if (mode === "python") {
    renderEditor(state, paused);
    return;
  }
  if (mode === "advanced") renderAdvanced(state);
  draw();
}

async function refresh() {
  const request = new AbortController();
  pending = request;
  const timeout = setTimeout(() => request.abort(), 3000);
  try {
    const response = await fetch(mode === "advanced" ? "/api/advanced" : "/api/state", {
      headers: {"X-MBot-Monitor": "1"},
      signal: request.signal
    });
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (pending !== request) return;
    state = data;
  } catch {
    if (pending !== request) return;
    state = {error: "Local server unreachable. Check that the dashboard is running."};
  } finally {
    clearTimeout(timeout);
  }
  render();
  timer = setTimeout(refresh, state.error ? 1000 : 450);
}

byId("pause").addEventListener("click", () => {
  paused = !paused;
  clearTimeout(timer);
  pending?.abort();
  pending = null;
  byId("pause").querySelector("span").textContent = paused ? "Resume" : "Pause";
  byId("pauseIcon").setAttribute("d", paused ? "M4 2l10 6-10 6z" : "M4 3h3v10H4zm5 0h3v10H9z");
  if (!paused) {
    state = {};
    refresh();
  }
  render();
});

for (const button of byId("ranges").children) {
  button.addEventListener("click", () => {
    duration = Number(button.dataset.seconds);
    for (const item of byId("ranges").children) item.setAttribute("aria-pressed", item === button);
    draw();
  });
}

canvas.addEventListener("pointermove", e => { pointer = e.offsetX; draw(); });
canvas.addEventListener("pointerleave", () => { pointer = null; draw(); });
new ResizeObserver(draw).observe(canvas);

function changeMode() {
  const titles = {standard: "Overview", advanced: "Telemetry", library: "Library", python: "Python Editor"};
  const hash = location.hash.slice(1);
  mode = Object.hasOwn(titles, hash) ? hash : "standard";
  for (const button of byId("modes").children) {
    button.setAttribute("aria-pressed", button.dataset.mode === mode);
  }
  document.querySelector("h1").textContent = titles[mode];
  const advanced = mode === "advanced";
  byId("editor").hidden = mode !== "python";
  byId("library").hidden = mode !== "library";
  if (mode === "library") library.load();
  technical.hidden = !advanced;
  const distance = document.querySelector(".distance");
  if (advanced) technical.querySelector(".diagnostics").after(distance);
  else document.querySelector(".primary").append(distance);
  for (const panel of document.querySelectorAll(".primary, .metrics, .note")) panel.hidden = mode !== "standard";
  if (!paused) {
    clearTimeout(timer);
    pending?.abort();
    refresh();
  }
  render();
}

for (const button of byId("modes").children) {
  button.addEventListener("click", () => {
    history.replaceState(null, "", "#" + button.dataset.mode);
    changeMode();
  });
}
window.addEventListener("hashchange", changeMode);
changeMode();
