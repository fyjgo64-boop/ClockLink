"use strict";

const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="clocklink-token"]').content;
const chart = $("chart");
const dial = $("dial");
const chartContext = chart.getContext("2d");
const statuses = {
  idle: "未连接", opening: "打开连接", handshake: "等待握手", online: "板卡在线",
  retry: "正在重连", failed: "连接失败", stopping: "正在断开"
};
let state = {session: 0, status: "idle", history: []};
let history = [];
let activeEvents = "";
let portCount = 0;
let preferredPort = "";
let renderedPorts = "";
let pending = false;
let quitting = false;
let actionResult = null;
let feedbackTimer;
let pendingPorts = false;
let previousReading;
let lastChime;
let ringKind = 0;
let audioContext;
let audioNodes = [];
let previewFace = 0;
let previewDial = null;
let previewFont = null;
const dialPicker = $("oled-dial");
const dialNames = ["经典翻页", "信息窗", "三针石英"];
const oledFont = $("oled-font");
const recommendedFonts = [8, 7, 9];
for (const [label, fonts] of [["常用字库", recommendedFonts.map(id => ClockLinkFonts[id])],
                              ["其他字库", ClockLinkFonts.filter(({id}) => !recommendedFonts.includes(id))]]) {
  const group = document.createElement("optgroup");
  group.label = label;
  for (const {id, name} of fonts) group.append(new Option(name, String(id)));
  oledFont.append(group);
}
let previewTone = 0;
const tonePicker = $("alarm-tone");
for (const [id, tone] of ClockLinkAlarmTones.entries()) tonePicker.append(new Option(tone.name, String(id)));
const faceNames = ["主时钟", "天气", "闹钟列表"];
const faceOptions = [...document.querySelectorAll(".face-option")];
for (const option of faceOptions) {
  const img = option.querySelector("img");
  if (img) img.dataset.staticSrc = img.getAttribute("src");
}
const liveFaceCanvas = document.createElement("canvas");
liveFaceCanvas.width = 128;
liveFaceCanvas.height = 64;
const chartTip = $("chart-tip");
let chartCursor = null;

const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
const hands = Object.fromEntries(["hour", "minute", "second"].map(name => [name, dial.querySelector(`.${name}`)]));
const dialAngles = {};
const rangeButtons = [...document.querySelectorAll("[data-range]")];
const faceMain = $("face-main");
const faceLive = $("face-live");
const clockNumber = $("device-time");
const pageArrows = [$("face-prev"), $("face-next")];
const alarmCard = $("alarm-state").closest(".alarm-card");
let chartRange = 120;
let chartKey;
let boardFrame = "";
let graphFrame = 0;
let pointBornAt = -Infinity;
let shownFace = 0;
let shownDial = 0;
let liveRenderer = new ClockLinkOled.Renderer();
let liveFaceFrame = 0;
let liveFacePaintedAt = -Infinity;
let liveFaceValue = null;
let liveFaceKey = "";
let requestedFace = null;
let lastTimeLabel;
let clockBase = null;
let clockSampleKey = "";
let clockFreshAt = -Infinity;
let clockFrame = null;
let lastClockFrameAt = -Infinity;
let lastPreviewClock = "";
const CLOCK_STALE_MS = 8000;  // Stop extrapolating if the board has not replied.

let livePreview = true;

function animateIfAllowed(node, keyframes, timing) {
  return reduceMotion.matches || typeof node.animate !== "function" ? null : node.animate(keyframes, timing);
}

function paintTime(text, motion) {
  if (lastTimeLabel === text) return;
  const regularTick = motion && lastTimeLabel && text !== "--:--:--" && lastTimeLabel !== "--:--:--" &&
    lastTimeLabel.slice(0, 6) === text.slice(0, 6);
  lastTimeLabel = text;
  const prefix = text.slice(0, -2);
  const suffix = text.slice(-2);
  let seconds = clockNumber.querySelector(".seconds");
  if (clockNumber.dataset.prefix === prefix && seconds) {
    seconds.textContent = suffix;
  } else {
    seconds = document.createElement("span");
    seconds.className = "seconds";
    seconds.textContent = suffix;
    clockNumber.replaceChildren(document.createTextNode(prefix), seconds);
    clockNumber.dataset.prefix = prefix;
  }
  if (regularTick) animateIfAllowed(seconds, [{opacity: .55}, {opacity: 1}],
    {duration: 180, easing: "ease-out"});
}

// Set hands directly from a monotonic fractional-second clock. Unlike the old
// 380 ms animations, the second hand has no pause at each device poll.
function paintDialAt(total, visible) {
  dial.classList.toggle("live", Boolean(visible));
  const angles = visible ? {
    hour: (total % 43200) / 120,
    minute: (total % 3600) / 10,
    second: (shownDial === 2 ? Math.floor(total % 60) : total % 60) * 6
  } : {hour: 0, minute: 0, second: 0};
  for (const [name, degrees] of Object.entries(angles)) {
    const angle = reduceMotion.matches ? Math.floor(degrees / (name === "hour" ? 0.5 : name === "minute" ? 0.1 : 6)) *
      (name === "hour" ? 0.5 : name === "minute" ? 0.1 : 6) : degrees;
    if (dialAngles[name] !== angle) {
      hands[name].style.transform = `translateX(-50%) rotate(${angle}deg)`;
      dialAngles[name] = angle;
    }
  }
}

function faceStaticSrc(face, dialId = 0) {
  if (face === 0 && dialId) return `/oled-dial-${dialId}.png`;
  const img = faceOptions[face]?.querySelector("img");
  return img?.dataset.staticSrc || img?.getAttribute("src") || `/oled-${face}.png`;
}

function pad(value) {
  return String(value).padStart(2, "0");
}

function faceTimeParts() {
  const current = state.status === "online" && clockBase ?
    formatClock(Math.floor(clockSeconds(performance.now()))) : (state.sample?.time || "00:00:00");
  const parts = String(current).split(":").map(Number);
  const hour24 = Number.isFinite(parts[0]) ? parts[0] : 0;
  const minute = Number.isFinite(parts[1]) ? parts[1] : 0;
  const second = Number.isFinite(parts[2]) ? parts[2] : 0;
  const twelve = state.control?.format === 12;
  return {hour: twelve ? (hour24 % 12 || 12) : hour24, minute, second, hour24};
}

function nextAlarm(hour, minute) {
  const now = hour * 60 + minute;
  const delay = alarm => (alarm.hour * 60 + alarm.minute - now + 1440) % 1440;
  return (state.alarms ?? []).reduce((first, alarm) =>
    alarm.enabled && (!first || delay(alarm) < delay(first)) ? alarm : first, null);
}

function getLiveFaceValue() {
  const sample = state.sample;
  const parts = faceTimeParts();
  const indoor = sample.temp_valid && Number.isFinite(sample.temperature) ?
    sample.temperature.toFixed(1) : "--.-";
  const cn = state.english ? ClockLinkCn.english : ClockLinkCn.words;
  const day = "日一二三四五六".indexOf(sample.weekday || " ");
  const weekday = [cn.sunday, cn.monday, cn.tuesday, cn.wednesday, cn.thursday, cn.friday, cn.saturday][day] || "---";
  const suffix = state.control?.format === 12 ? (parts.hour24 < 12 ? cn.am : cn.pm) : cn.h24;
  const remaining = state.control?.remaining ?? 0;
  const startedAt = (parts.hour24 * 3600 + parts.minute * 60 + parts.second - (60 - remaining) + 86400) % 86400;
  const courseRing = state.control?.ring === 3 ? {
    hour: Math.floor(startedAt / 3600), minute: Math.floor(startedAt / 60) % 60, remaining
  } : null;
  return {...parts, date: sample.date || "", weekday, indoor,
    valid: Boolean(sample.rtc_ok || state.face?.manual), suffix,
    weather: state.weather, alarm: nextAlarm(parts.hour24, parts.minute), alarms: state.alarms,
    selected: state.face?.alarm_index ?? 0, forecastDay: state.face?.forecast_day ?? 0,
    idleScroll: state.control?.ring ? 0 : Number(state.info?.SCROLL || 0),
    autoSeconds: state.face?.seconds, format: state.control?.format, courseRing,
    font: state.font ?? globalThis.ClockLinkDefaultFont, dial: state.dial ?? 0, english: state.english};
}

function updateClockLayout(dialId, prev, value) {
  const clock = $("device-clock");
  const modules = $("clock-modules");
  clock.dataset.dial = String(dialId);
  modules.hidden = dialId !== 1;
  if (!modules.hidden) {
    $("clock-room").textContent = value && value.indoor !== "--.-" ? `${value.indoor}°C` : "--";
    $("clock-alarm").textContent = value?.alarm?.enabled ?
      `${pad(value.alarm.hour)}:${pad(value.alarm.minute)}` : "关闭";
  }
  if (dialId === prev) return;
  const motion = [{transform: "translateY(5px)", opacity: .72}, {transform: "translateY(0)", opacity: 1}];
  animateIfAllowed(clock.querySelector(".clock-body"), motion, {duration: 260, easing: "ease-out"});
  if (dialId === 1 || dialId === 2) animateIfAllowed(dialId === 1 ? modules : dial, motion,
    {duration: 300, easing: "ease-out"});
}

function paintLiveFace(now, direction = 1) {
  const result = liveRenderer.draw(shownFace, liveFaceValue, now, !reduceMotion.matches, direction);
  liveFacePaintedAt = now;
  ClockLinkOled.present(faceLive, result.frame);
  if (result.active && !liveFaceFrame) liveFaceFrame = requestAnimationFrame(tickLiveFace);
}

function tickLiveFace(now) {
  liveFaceFrame = 0;
  if (!liveFaceValue || quitting) return;
  if (now - liveFacePaintedAt < 27) liveFaceFrame = requestAnimationFrame(tickLiveFace);
  else paintLiveFace(now);
}

function stopLiveFace() {
  if (liveFaceFrame) cancelAnimationFrame(liveFaceFrame);
  liveFaceFrame = 0;
  liveFaceValue = null;
  liveFaceKey = "";
  liveRenderer = new ClockLinkOled.Renderer();
}

async function chooseFace(face, direction) {
  if (state.face) {
    const request = {face, direction};
    requestedFace = request;
    if (!await action("face_select", {face}) && requestedFace === request) requestedFace = null;
  } else {
    previewFace = face;
    if (previewFace !== shownFace) requestedFace = {face, direction};
    renderFaces();
  }
}

function updateFramePulse(motion) {
  const source = $("source");
  const key = state.status === "online" && state.sample ? `${state.session}:${state.sample.index}` : "";
  if (key === boardFrame) return;
  boardFrame = key;
  const dot = source.querySelector(".status-dot");
  if (key && motion) animateIfAllowed(dot, [{boxShadow: "0 0 0 0 #b7edbd99"}, {boxShadow: "0 0 0 7px #b7edbd00"}],
    {duration: 540, easing: "ease-out"});
}

function scheduleChart() {
  if (graphFrame) return;
  graphFrame = requestAnimationFrame(now => {
    graphFrame = 0;
    if (document.hidden || quitting) return;
    drawChart(now);
    if (state.status === "online" && !reduceMotion.matches && now - pointBornAt < 640) scheduleChart();
  });
}

for (let i = 0; i < 60; i++) {
  const tick = document.createElement("i");
  tick.className = i % 5 === 0 ? "tick major" : "tick";
  tick.style.transform = `translateX(-50%) rotate(${i * 6}deg)`;
  dial.append(tick);
}

async function api(path, data, timeout = 4000) {
  const options = {headers: {"X-ClockLink-Token": token}, signal: AbortSignal.timeout(timeout)};
  if (data !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const body = await response.json();
    throw new Error(body.error || "请求失败。");
  }
  return response;
}

function feedback(text, error = false) {
  const node = $("feedback");
  node.dataset.error = String(error);
  node.textContent = text;
  node.hidden = false;
  clearTimeout(feedbackTimer);
  feedbackTimer = setTimeout(() => { node.hidden = true; }, error ? 9000 : 5400);
}

async function refreshPorts(showErrors = false) {
  if (pendingPorts) return;
  pendingPorts = true;
  try {
    const ports = await (await api("/api/ports")).json();
    const box = $("ports");
    const nextPorts = JSON.stringify(ports);
    if (renderedPorts === nextPorts) return;
    renderedPorts = nextPorts;
    const available = candidate => ports.ports.some(port => port.device === candidate);
    const current = box.value || preferredPort;
    const selected = available(current) ? current : ports.suggested;
    const options = [new Option(ports.ports.length ? "选择串口" :
      ports.serial_available ? "未发现串口" : "缺少串口组件", "")];
    for (const port of ports.ports) {
      const title = port.known ? `${port.device} · ClockLink` : port.label;
      options.push(new Option(title, port.device));
    }
    box.replaceChildren(...options);
    box.value = ports.ports.some(port => port.device === selected) ? selected : "";
    preferredPort = box.value || preferredPort;
    portCount = ports.ports.length;
    renderControls();
  } catch (error) {
    if (showErrors) feedback(error.message, true);
  } finally {
    pendingPorts = false;
  }
}

function renderControls() {
  const running = !["idle", "failed"].includes(state.status);
  const usable = state.status === "online" && !state.busy && !pending && !quitting;
  const alarmReady = usable && !!state.sample && state.alarm_supported && !!state.alarm;
  const demoRunning = state.mode === "demo" && running;
  $("ports").hidden = demoRunning;
  $("refresh").hidden = demoRunning;
  $("ports").disabled = running || pending;
  $("refresh").disabled = running || pending;
  $("connect").disabled = pending || quitting || state.status === "stopping" || (!running && !$("ports").value);
  $("connect").textContent = running ? "断开连接" : "连接设备";
  $("demo").textContent = state.mode === "demo" && running ? "模拟演示中" : "打开模拟演示";
  $("demo").disabled = running || pending || quitting;
  for (const id of ["read", "keys", "edit-weather", "refresh-weather", "check-link"]) $(id).disabled = !usable;
  $("sync").disabled = !usable || !state.sample;
  for (const id of ["edit-alarm", "toggle-alarm"]) {
    const node = document.getElementById(id);
    if (node) node.disabled = !alarmReady;
  }
  for (const row of document.querySelectorAll("#alarm-list .alarm-item")) {
    for (const btn of row.querySelectorAll("button")) btn.disabled = !alarmReady;
  }
  const enhanced = state.info?.CTL === "1";
  $("stop-alarm").disabled = !usable || (enhanced ? !state.control?.ring : !alarmReady);
  $("test-alarm").disabled = !usable || !state.control || Boolean(state.control.ring);
  $("flash").disabled = !usable || !state.control;
  $("display-format").disabled = !usable || !state.control;
  $("led").disabled = !usable || !state.sample;
  $("csv").disabled = !state.samples || quitting;
  $("face-auto").disabled = !usable || !state.face;
  dialPicker.disabled = quitting || (state.status === "online" && (!usable || state.dial == null));
  oledFont.disabled = quitting || (state.status === "online" && (!usable || state.font == null));
  const fontCount = state.status === "online" ? Number(state.info?.FONTS) : ClockLinkFonts.length;
  for (const option of oledFont.options) option.disabled = Number(option.value) >= fontCount;
  tonePicker.disabled = quitting || (state.tone != null && !usable);
  if (document.activeElement !== tonePicker) tonePicker.value = String(state.tone ?? previewTone);
  $("tone-status").textContent = state.tone != null ? "5 组闹钟共用" :
    (state.status === "online" ? "新版固件可保存到板上" : "可在电脑试听");
  $("time-live").disabled = !usable || !state.face?.manual || !state.sample?.rtc_ok;
  $("time-live").hidden = !state.face?.manual;
  for (const button of [...faceOptions, ...pageArrows]) button.disabled = quitting || (!!state.face && !usable);
  globalThis.ClockLinkCourses?.renderControls(usable);
}

function formatClock(total) {
  total = ((total % 86400) + 86400) % 86400;
  return `${pad(Math.floor(total / 3600))}:${pad(Math.floor(total / 60) % 60)}:${pad(total % 60)}`;
}

// Device samples arrive about once per second; polling the HTTP state is not
// synchronized to the RTC second boundary. Separate sampling from rendering.
function clockSeconds(now) {
  return clockBase.total + Math.max(0, now - clockBase.at) / 1000;
}

function readClockSample(sample) {
  const key = `${state.session}:${sample.index}`;
  if (key === clockSampleKey) return;
  const parts = String(sample.time || "").split(":").map(Number);
  if (parts.length !== 3 || parts.some(n => !Number.isInteger(n)) ||
      parts[0] < 0 || parts[0] > 23 || parts[1] < 0 || parts[1] > 59 ||
      parts[2] < 0 || parts[2] > 59) return;
  const now = performance.now();
  // Both the local HTTP server and browser run on the same PC. Account for
  // transport age but clamp it to avoid bogus host clock/time adjustments.
  const age = Number(sample.received_ms);
  const transitMs = Number.isFinite(age) ? Date.now() - age : 0;
  // A queued/delayed HTTP response must never pull a running clock backwards.
  if (clockBase && transitMs > 3000) {
    clockSampleKey = key;
    return;
  }
  const transit = Math.max(0, Math.min(1.5, transitMs / 1000));
  const observed = parts[0] * 3600 + parts[1] * 60 + parts[2] + transit;
  if (clockBase) {
    const predicted = clockSeconds(now);
    const delta = ((observed - predicted + 129600) % 86400) - 43200;
    // Ordinary one-second quantization/poll jitter is not a clock correction.
    // Only a real jump (e.g. PC synchronization, RTC restore) resets the base.
    if (Math.abs(delta) > 1.4 || now - clockFreshAt > CLOCK_STALE_MS) {
      clockBase = {total: observed, at: now};
      lastPreviewClock = "";
    }
  } else {
    clockBase = {total: observed, at: now};
  }
  clockFreshAt = now;
  clockSampleKey = key;
  startClockTicker();
}

function clockDisplay(now = performance.now(), motion = true) {
  const ready = state.status === "online" && Boolean(clockBase);
  const fresh = ready && now - clockFreshAt <= CLOCK_STALE_MS;
  const total = ready ? clockSeconds(fresh ? now : clockFreshAt + CLOCK_STALE_MS) : null;
  paintTime(total === null ? "--:--:--" : formatClock(Math.floor(total)), motion);
  paintDialAt(total, ready);
  const text = total === null ? "" : formatClock(Math.floor(total));
  if (fresh && text !== lastPreviewClock) {
    lastPreviewClock = text;
    if (state.sample && livePreview) renderFaces();
  }
}

function startClockTicker() {
  if (clockFrame !== null) return;
  // A light timer keeps the display independent from heavy canvas preview work.
  // 30 ms rAF repaints were starving the tick under real device polling.
  clockFrame = setInterval(() => {
    if (!clockBase || state.status !== "online" || quitting) return;
    const now = performance.now();
    if (now - lastClockFrameAt >= 180) {
      lastClockFrameAt = now;
      clockDisplay(now, true);
    }
  }, 120);
}

function resetClock() {
  clockBase = null;
  clockSampleKey = "";
  clockFreshAt = -Infinity;
  lastPreviewClock = "";
  if (clockFrame !== null) clearInterval(clockFrame);
  clockFrame = null;
  lastClockFrameAt = -Infinity;
  for (const key of Object.keys(dialAngles)) delete dialAngles[key];
  clockDisplay(performance.now(), false);
}

function displaySample(sample, motion = false) {
  const manual = Boolean(state.face?.manual);
  const visible = state.status === "online" && sample && (sample.rtc_ok || manual);
  if (visible) readClockSample(sample);
  else if (clockBase) resetClock();
  clockDisplay(performance.now(), motion);
  $("device-date").textContent = visible ? `${sample.date}　星期${sample.weekday}` :
    (sample ? "请同步电脑时间" : "等待板卡回传");
  $("rtc").textContent = manual ? "临时时钟" : (sample ? (sample.rtc_ok ? "RTC 时间" : "校时待确认") : "等待数据");
  $("rtc").dataset.error = String(!!sample && !sample.rtc_ok);
  let offset = "—";
  if (sample?.rtc_ok && !manual) {
    const pcSecond = Math.floor(sample.received_ms / 1000);
    const delta = new Date(sample.device_time).getTime() / 1000 - pcSecond;
    offset = Math.abs(delta) <= 1 ? "与电脑时间一致" : `比电脑${delta > 0 ? "快" : "慢"} ${Math.abs(delta)} 秒`;
  }
  $("offset").textContent = manual ? "板上长按 K1 可恢复" : (sample ? offset : "");
  $("temperature").firstChild.textContent = `${sample?.temperature == null ? "--.-" : sample.temperature.toFixed(1)} `;
  $("led").setAttribute("aria-checked", String(sample?.led === true));
  const control = state.control;
  $("led-state").textContent = control?.ring ? (sample?.led ? "提醒中 · 结束后亮" : "提醒中 · 结束后灭") :
    (control && control.led_output !== control.led_manual ? "PB10 与设置不一致" :
      (sample ? (sample.led ? "已打开" : "已关闭") : "等待回读"));
  $("last-rx").textContent = sample ? new Date(sample.received_ms).toLocaleTimeString("zh-CN", {hour12: false}) : "—";
}

function displayWeather(weather, error) {
  const value = $("outdoor");
  const note = $("outdoor-note");
  if (weather) {
    value.textContent = `${weather.area} ${weather.temp_c}°C · 湿度 ${weather.humidity}%`;
    note.textContent = weather.age_text || "";
    value.dataset.error = "false";
  } else {
    value.textContent = error || "天气读取中…";
    note.textContent = "";
    value.dataset.error = String(!!error);
  }
}

function drawChart(now) {
  const w = chart.clientWidth;
  const h = chart.clientHeight;
  if (!w || !h) return;
  const dpi = window.devicePixelRatio || 1;
  chart.width = Math.round(w * dpi);
  chart.height = Math.round(h * dpi);
  const ctx = chartContext;
  ctx.setTransform(dpi, 0, 0, dpi, 0, 0);
  const end = history.at(-1)?.[1];
  const span = chartRange;
  const start = end - span * 1000;
  const rows = history.filter(row => row[1] >= start);
  const values = rows.map(row => row[2]).filter(value => value !== null);
  const lower = values.length ? Math.min(...values) : 0;
  const upper = values.length ? Math.max(...values) : 0;
  $("low").textContent = values.length ? lower.toFixed(1) : "—";
  $("high").textContent = values.length ? upper.toFixed(1) : "—";
  $("plot-empty").hidden = values.length > 0;
  const bottom = h - 19;
  const left = 34;
  const right = w - 9;
  const top = 9;
  const middle = (lower + upper) / 2;
  const range = Math.max(1, (upper - lower) * 1.35);
  const y = value => bottom - (value - middle + range / 2) * (bottom - top) / range;
  const x = stamp => left + (stamp - start) * (right - left) / (span * 1000);
  ctx.font = '10px "Segoe UI", sans-serif';
  ctx.strokeStyle = "rgba(203,214,232,.13)";
  ctx.fillStyle = "#95a3b8";
  for (let i = 0; i < 3; i++) {
    const pos = top + (bottom - top) * i / 2;
    ctx.beginPath();
    ctx.moveTo(left, pos);
    ctx.lineTo(right, pos);
    ctx.stroke();
    if (values.length) ctx.fillText((middle + range * (1 - i) / 2).toFixed(1), 0, pos + 3);
  }
  ctx.fillText("°C", 0, h - 3);
  ctx.fillText(`−${span} s`, left, h - 3);
  ctx.textAlign = "center";
  ctx.fillText(`−${span / 2} s`, (left + right) / 2, h - 3);
  ctx.textAlign = "right";
  ctx.fillText("Now", right, h - 3);
  ctx.strokeStyle = "#8fe3f0";
  ctx.fillStyle = "#8fe3f0";
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  let segment = [];
  chartTip.hidden = true;
  if (chartCursor !== null && values.length) {
    const ratio = Math.max(0, Math.min(1, (chartCursor - left) / (right - left)));
    const target = start + ratio * span * 1000;
    const closest = rows.filter(row => row[2] !== null).reduce((best, row) =>
      Math.abs(row[1] - target) < Math.abs(best[1] - target) ? row : best);
    const pointX = x(closest[1]);
    const pointY = y(closest[2]);
    ctx.strokeStyle = "rgba(143,227,240,.38)";
    ctx.beginPath();
    ctx.moveTo(pointX, top);
    ctx.lineTo(pointX, bottom);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(pointX, pointY, 3, 0, 2 * Math.PI);
    ctx.fill();
    chartTip.textContent = `${new Date(closest[1]).toLocaleTimeString("zh-CN", {hour12:false})} · ${closest[2].toFixed(1)} °C`;
    chartTip.hidden = false;
    chartTip.style.left = `${Math.max(0, Math.min(w - chartTip.offsetWidth, pointX + 8))}px`;
    ctx.strokeStyle = "#8fe3f0";
  }
  function drawSegment() {
    if (!segment.length) return;
    ctx.beginPath();
    if (segment.length === 1) {
      const [, stamp, value] = segment[0];
      ctx.arc(x(stamp), y(value), 2.3, 0, 2 * Math.PI);
      ctx.fill();
    } else {
      const gradient = ctx.createLinearGradient(0, top, 0, bottom);
      gradient.addColorStop(0, "rgba(143,227,240,.22)");
      gradient.addColorStop(1, "rgba(143,227,240,0)");
      segment.forEach(([, stamp, value], i) => i ? ctx.lineTo(x(stamp), y(value)) :
        ctx.moveTo(x(stamp), y(value)));
      ctx.stroke();
      ctx.lineTo(x(segment.at(-1)[1]), bottom);
      ctx.lineTo(x(segment[0][1]), bottom);
      ctx.closePath();
      ctx.fillStyle = gradient;
      ctx.fill();
      ctx.fillStyle = "#8fe3f0";
    }
    segment = [];
  }
  for (const row of rows) {
    if (row[2] === null || (segment.length && row[1] - segment.at(-1)[1] > 2300)) drawSegment();
    if (row[2] !== null) segment.push(row);
  }
  drawSegment();
  const latest = rows.at(-1);
  if (latest && latest[2] !== null && state.status === "online") {
    const px = x(latest[1]);
    const py = y(latest[2]);
    const elapsed = Math.max(0, (now - pointBornAt) / 640);
    if (elapsed < 1 && !reduceMotion.matches) {
      ctx.beginPath();
      ctx.arc(px, py, 3 + 5 * elapsed, 0, 2 * Math.PI);
      ctx.strokeStyle = `rgba(143,227,240,${.6 * (1 - elapsed)})`;
      ctx.stroke();
    }
    ctx.beginPath();
    ctx.arc(px, py, 2.6, 0, 2 * Math.PI);
    ctx.fill();
  }
  let note = `实时曲线 · 最近 ${span} 秒`;
  if (state.sample && !state.sample.temp_valid) note = "传感器数据无效";
  if (rows.length && state.status !== "online") note = state.mode === "demo" ?
    "上次模拟采样" : "上次实板采样";
  $("temp-note").textContent = note;
}

function renderEvents() {
  const key = JSON.stringify(state.events);
  if (key === activeEvents) return;
  activeEvents = key;
  const events = state.events.map(({time, text, level}) => {
    const row = document.createElement("div");
    row.className = "event";
    row.dataset.level = level;
    const clock = document.createElement("time");
    clock.textContent = time;
    const description = document.createElement("span");
    description.textContent = text;
    row.append(clock, description);
    return row;
  });
  $("events").replaceChildren(...events.reverse());
}

function playChime(tone = state.tone) {
  if (!audioContext || audioContext.state !== "running") return;
  stopChime();
  let at = audioContext.currentTime + 0.02;
  const notes = ClockLinkAlarmTones[tone]?.fast ?? [[784, 220], [0, 10], [988, 220], [0, 10], [1175, 220]];
  for (const [pitch, ms] of notes) {
    const duration = ms / 1000;
    if (!pitch) {
      at += duration;
      continue;
    }
    const oscillator = audioContext.createOscillator();
    const volume = audioContext.createGain();
    oscillator.frequency.value = pitch;
    oscillator.connect(volume).connect(audioContext.destination);
    volume.gain.setValueAtTime(0.001, at);
    volume.gain.exponentialRampToValueAtTime(0.1, at + 0.02);
    volume.gain.exponentialRampToValueAtTime(0.001, at + duration - 0.01);
    oscillator.start(at);
    oscillator.stop(at + duration);
    audioNodes.push(oscillator);
    oscillator.onended = () => { audioNodes = audioNodes.filter(node => node !== oscillator); };
    at += duration;
  }
}

function stopChime() {
  for (const oscillator of audioNodes) oscillator.stop();
  audioNodes = [];
}

function updateAudio() {
  if (state.info?.CTL === "1") {
    const current = state.status === "online" ? state.control?.ring : 0;
    // A missing status frame should not replay the sound when polling resumes.
    if (current === undefined) return;
    if (current && current !== ringKind && $("audio").checked) playChime();
    if (!current && ringKind) stopChime();
    ringKind = current;
    return;
  }
  const sample = state.status === "online" ? state.sample : null;
  const alarm = state.alarm;
  const alarmTime = alarm?.enabled ?
    `${String(alarm.hour).padStart(2, "0")}:${String(alarm.minute).padStart(2, "0")}` : null;
  if (!sample?.rtc_ok) {
    previousReading = null;
    return;
  }
  if (previousReading?.index === sample.index) return;
  const reading = {index: sample.index, deviceAt: new Date(sample.device_time).getTime(),
    minute: sample.time.slice(0, 5), alarmTime};
  if ($("audio").checked && alarmTime && previousReading?.alarmTime === alarmTime &&
      previousReading.minute !== reading.minute && reading.minute === alarmTime) {
    const step = reading.deviceAt - previousReading.deviceAt;
    const chimeKey = `${sample.date} ${alarmTime}`;
    if (step > 0 && step <= 4000 && lastChime !== chimeKey) {
      lastChime = chimeKey;
      playChime();
    }
  }
  previousReading = reading;
}

function render(snapshot) {
  const sameSession = snapshot.session === state.session;
  const motion = sameSession && state.status === "online" && snapshot.status === "online";
  if (!sameSession) {
    history = [];
    chartKey = undefined;
    pointBornAt = -Infinity;
    requestedFace = null;
    previousReading = null;
    lastChime = null;
    resetClock();
    ringKind = 0;
    stopChime();
    actionResult = null;
    $("feedback").hidden = true;
  }
  if (snapshot.history.length) history.push(...snapshot.history);
  history = history.slice(-120);
  state = snapshot;
  const source = $("source");
  source.dataset.status = state.status;
  source.dataset.mode = state.mode || "";
  const synthetic = state.mode === "demo" && !["idle", "failed"].includes(state.status);
  source.lastElementChild.textContent = synthetic ?
    (state.status === "online" ? "模拟数据" : `模拟 · ${statuses[state.status]}`) : statuses[state.status];
  $("link-title").textContent = synthetic ? "模拟设备" : (state.port ? `USB 连接 · ${state.port}` : "USB 连接");
  $("link-hint").textContent = synthetic && state.status === "online" ?
    "当前数据来自模拟器。可操作校时、闹钟和板载 LED2。" :
    state.status === "idle" && !portCount ? "未检测到串口。插好 USB 数据线后刷新，或打开模拟演示。" : state.hint;
  $("board-port").textContent = synthetic ? "模拟器" : (state.port && state.status !== "idle" ? state.port : "USB CDC");
  const alarm = state.alarm;
  const alarms = state.alarms || [];
  const onCount = alarms.filter(a => a.enabled).length;
  $("alarm-state").textContent = alarms.length ? `已开 ${onCount}/${alarms.length}` :
    state.alarm_supported === false ? "固件未提供闹钟接口" : "等待数据";
  renderAlarmList(alarms);
  const control = state.control;
  const ring = control?.ring || 0;
  alarmCard.dataset.ringing = String(ring > 0);
  $("alarm-state").dataset.ring = String(ring > 0);
  if (ring) $("alarm-state").textContent = ring === 3 ? "课表响铃中" : ring === 2 ? "试响中" : "响铃中";
  $("ring-details").hidden = !ring;
  const ringText = ring ? `板卡回传 · 剩余 ${control.remaining} 秒` : "";
  if ($("ring-label").textContent !== ringText) $("ring-label").textContent = ringText;
  $("ring-progress").max = ring === 2 ? 8 : 60;
  $("ring-progress").value = control?.remaining || 0;
  if (control) {
    $("flash").value = String(control.flash);
    $("display-format").value = String(control.format);
  }
  $("config-note").textContent = control ?
    (synthetic ? "设置仅在本次模拟中有效" : ["等待掉电保存", "设置已保存到 RTC", "保存校验失败，板卡正在重试"][control.storage]) :
    (state.status === "online" && state.info?.CTL !== "1" ? "更新到 1.2 可使用闪灯与 OLED 设置" :
      state.status === "online" ? "等待板卡 STATUS 回读" : "连接设备后读取设置");
  $("config-note").dataset.error = String(control?.storage === 2);
  $("frame-count").textContent = state.samples ? `${state.samples} 帧数据 · ${state.bad_frames} 个坏帧` : "—";
  $("diag-info").textContent = Object.keys(state.info).length ?
    Object.entries(state.info).map(([key, value]) => `${key} ${value}`).join("　·　") : state.hint;
  renderFaces();
  displaySample(state.sample, motion);
  updateFramePulse(motion);
  displayWeather(state.weather, state.weather_error);
  renderControls();
  renderEvents();
  const nextChartKey = [state.session, history.at(-1)?.[0], state.status, state.sample?.temp_valid].join(":");
  if (nextChartKey !== chartKey) {
    const nextPoint = history.at(-1);
    if (snapshot.history.length && nextPoint?.[2] != null && state.status === "online") pointBornAt = performance.now();
    chartKey = nextChartKey;
    scheduleChart();
  }
  updateAudio();
  const nextResult = JSON.stringify(state.result);
  if (nextResult !== actionResult) {
    actionResult = nextResult;
    if (state.result) {
      feedback(state.result.text, !state.result.ok);
      if ($("diag-dialog").open) $("diag-feedback").textContent = state.result.text;
    }
  }
}

function renderFaces() {
  const face = state.face?.index ?? previewFace;
  const dialId = state.status === "online" ? (state.dial ?? 0) : (previewDial ?? 0);
  for (const button of faceOptions) button.setAttribute("aria-pressed", String(Number(button.dataset.face) === face));
  const changed = face !== shownFace || dialId !== shownDial;
  const previous = (face - shownFace + faceNames.length) % faceNames.length === faceNames.length - 1;
  const direction = requestedFace?.face === face ? requestedFace.direction :
    (face === shownFace ? dialId < shownDial : previous) ? -1 : 1;
  if (changed) requestedFace = null;
  shownFace = face;
  const prevDial = shownDial;
  shownDial = dialId;
  const live = livePreview && state.status === "online" && Boolean(state.sample);
  const preview = livePreview && state.status !== "online" && (previewDial !== null || previewFont !== null);
  const currentValue = state.sample ? getLiveFaceValue() : null;
  const label = live && currentValue?.courseRing ? "课表闹钟" : face ? faceNames[face] : dialNames[dialId];
  updateClockLayout(dialId, prevDial, currentValue);
  $("dial-preview-name").textContent = dialNames[dialId];
  faceMain.hidden = live || preview;
  faceLive.hidden = !(live || preview);
  if (live || preview) {
    faceLive.setAttribute("aria-label", `${label} OLED 预览`);
    const value = live ? currentValue : {
      hour: 8, minute: 42, second: 36, date: "2026-11-27", weekday: ClockLinkCn.words.friday,
      suffix: ClockLinkCn.words.h24, indoor: "22.8", valid: true, font: previewFont, dial: dialId,
      alarms: [{hour: 7, minute: 0, enabled: true}], alarm: {hour: 7, minute: 0, enabled: true},
    };
    const key = JSON.stringify(value);
    const now = performance.now();
    if (key !== liveFaceKey) {
      liveFaceValue = value;
      liveFaceKey = key;
      for (let index = 0; index < faceOptions.length; index++) {
        const img = faceOptions[index].querySelector("img");
        if (!img) continue;
        const still = new ClockLinkOled.Renderer().draw(index, {...value, courseRing: null}, now, false);
        ClockLinkOled.present(liveFaceCanvas, still.frame);
        img.src = liveFaceCanvas.toDataURL("image/png");
      }
      paintLiveFace(now, direction);
    } else if (changed) paintLiveFace(now, direction);
  } else {
    faceMain.alt = `${label} OLED 示例`;
    if (liveFaceValue) stopLiveFace();
    for (const option of faceOptions) {
      const img = option.querySelector("img");
      if (img?.dataset.staticSrc) img.src = faceStaticSrc(Number(option.dataset.face), dialId);
    }
    faceMain.src = faceStaticSrc(face, dialId);
  }
  $("face-status").textContent = state.face ? `当前 · ${label}` : `预览 · ${label}`;
  $("face-help").textContent = live ? (state.dial == null ? "更新固件后可同步主表盘样式" : "板上按 K2 切换主时钟、天气和闹钟") :
    "128×64 · 使用示例数据";
  $("face-source").textContent = livePreview ? "示例帧" : "实时预览";
  if (state.face && document.activeElement !== $("face-auto")) $("face-auto").value = String(state.face.seconds);
  if (document.activeElement !== dialPicker) dialPicker.value = String(dialId);
  if (document.activeElement !== oledFont) oledFont.value = String(state.font ?? previewFont ?? globalThis.ClockLinkDefaultFont);
}

async function poll() {
  if (quitting) return;
  try {
    const response = await api(`/api/state?session=${state.session}&after=${history.at(-1)?.[0] || 0}`);
    if (!quitting) render(await response.json());
  } catch {
    if (!quitting) {
      $("link-hint").textContent = "仪表台服务暂不可用。请检查启动窗口。";
      state = {...state, status: "failed", sample: null, alarm: null, control: null, face: null, busy: null};
      $("source").dataset.status = "failed";
      $("source").lastElementChild.textContent = "服务暂不可用";
      alarmCard.dataset.ringing = "false";
      $("ring-details").hidden = true;
      stopChime();
      displaySample(null);
      updateAudio();
      updateFramePulse(false);
      pointBornAt = -Infinity;
      renderFaces();
      renderControls();
      scheduleChart();
    }
  } finally {
    if (!quitting) setTimeout(poll, 360);
  }
}

async function send(path, payload = {}) {
  if (pending || quitting) return false;
  pending = true;
  renderControls();
  try {
    await api(path, payload);
    if (path === "/api/action") state = {...state, busy: payload.action};
    if (path === "/api/connect") state = {...state, status: "opening"};
    if (path === "/api/disconnect") state = {...state, status: "stopping"};
    return true;
  } catch (error) {
    feedback(error.message, true);
    return false;
  } finally {
    pending = false;
    renderControls();
  }
}

function action(name, values = {}) {
  return send("/api/action", {action: name, ...values});
}

async function updateShareDialog() {
  $("share-mode").textContent = "正在检测局域网…";
  try {
    const response = await api("/api/share");
    const info = await response.json();
    $("share-ready").hidden = !info.enabled || !info.hosts?.length;
    $("share-empty").hidden = Boolean(info.enabled && info.hosts?.length);
    $("share-code").hidden = !info.control_enabled;
    if (info.control_enabled) $("share-pin").textContent = info.pair_pin;
    $("share-mode").textContent = info.enabled ?
      info.hosts?.length ? "● 手机端已启动 · 访客只读" : "● 手机端已启动 · 待获取局域网 IP" :
      `手机端未启动：${info.error || "启动时关闭了分享"}`;
    if (!info.enabled || !info.hosts?.length) return;
    const hostSelect = $("share-host");
    const previous = hostSelect.value;
    hostSelect.replaceChildren(...info.hosts.map(row => new Option(`${row.ip} · ${row.url}`, row.ip)));
    if (info.hosts.some(row => row.ip === previous)) hostSelect.value = previous;
    const setQr = () => {
      const row = info.hosts.find(value => value.ip === hostSelect.value);
      if (!row) return;
      $("share-url").textContent = row.url;
      $("share-qr").src = `/share/qr?ip=${encodeURIComponent(row.ip)}`;
    };
    hostSelect.onchange = setQr;
    setQr();
  } catch (error) {
    $("share-mode").textContent = `无法读取分享信息：${error.message}`;
    $("share-ready").hidden = true;
    $("share-empty").hidden = false;
  }
}
$("mobile-share").onclick = () => { $("share-dialog").showModal(); updateShareDialog(); };
$("share-reload").onclick = updateShareDialog;
$("share-copy").onclick = async () => {
  const url = $("share-url").textContent;
  try {
    await navigator.clipboard.writeText(url);
    feedback("手机访问地址已复制。请确保手机与电脑在同一局域网。");
  } catch {
    feedback(`请手动复制地址：${url}`);
  }
};

$("ports").onchange = () => { preferredPort = $("ports").value; renderControls(); };
$("refresh").onclick = () => refreshPorts(true);
$("connect").onclick = () => ["idle", "failed"].includes(state.status) ?
  send("/api/connect", {mode: "serial", device: $("ports").value}) : send("/api/disconnect");
$("demo").onclick = () => send("/api/connect", {mode: "demo"});
$("quit").onclick = async () => {
  if (await send("/api/quit")) {
    quitting = true;
    stopChime();
    resetClock();
    $("link-hint").textContent = "仪表台已退出，可以关闭此页面。";
    renderControls();
    for (const id of ["quit", "ports", "refresh", "audio"]) $(id).disabled = true;
  }
};
$("sync").onclick = () => action("sync");
$("refresh-weather").onclick = () => action("weather_refresh");
$("face-source").onclick = () => {
  livePreview = !livePreview;
  lastPreviewClock = "";
  liveFaceKey = "";
  renderFaces();
};
$("time-live").onclick = () => action("time_live");
$("face-auto").onchange = async () => {
  await action("face_auto", {seconds: Number($("face-auto").value)});
  $("face-auto").blur();
  renderFaces();
};

oledFont.onchange = async () => {
  const font = Number(oledFont.value);
  if (state.status === "online") {
    if (state.font == null) return;
    livePreview = true;
    await action("font_select", {font});
  } else {
    previewFont = font;
    livePreview = true;
  }
  oledFont.blur();
  renderFaces();
};
for (const button of faceOptions) {
  button.onclick = () => {
    const face = Number(button.dataset.face);
    if (face !== shownFace) return chooseFace(face, (face - shownFace + faceNames.length) % faceNames.length === 2 ? -1 : 1);
  };
}
for (const [index, button] of pageArrows.entries()) {
  const direction = index === 0 ? -1 : 1;
  button.onclick = () => chooseFace((shownFace + direction + faceNames.length) % faceNames.length, direction);
}
for (const button of rangeButtons) {
  button.onclick = () => {
    chartRange = Number(button.dataset.range);
    for (const item of rangeButtons) item.setAttribute("aria-pressed", String(item === button));
    chartCursor = null;
    scheduleChart();
  };
}
$("led").onclick = () => action("led", {enabled: !state.sample?.led});
dialPicker.onchange = async () => {
  const dialId = Number(dialPicker.value);
  livePreview = true;
  if (state.status === "online") await action("dial_select", {dial: dialId});
  else {
    previewDial = dialId;
    previewFace = 0;
    livePreview = true;
    renderFaces();
  }
  dialPicker.blur();
  dialPicker.value = String(state.status === "online" ? (state.dial ?? 0) : (previewDial ?? 0));
};
$("read").onclick = () => action("read");
$("check-link").onclick = () => action("check_link");
$("test-alarm").onclick = () => action("test_alarm");
tonePicker.onchange = async () => {
  const tone = Number(tonePicker.value);
  if (state.tone != null) {
    await action("tone_select", {tone});
  } else previewTone = tone;
  tonePicker.blur();
  tonePicker.value = String(state.tone ?? previewTone);
};
$("tone-preview").onclick = async () => {
  const tone = Number(tonePicker.value);
  try {
    audioContext ??= new AudioContext();
    await audioContext.resume();
    playChime(tone);
  } catch {
    feedback("浏览器无法播放提示音。", true);
  }
};
$("flash").onchange = () => action("alarm_flash", {flash: Number($("flash").value)});
$("display-format").onchange = () => action("display_format", {format: Number($("display-format").value)});
$("keys").onclick = () => action("keys");
$("stop-alarm").onclick = () => { stopChime(); return action("stop_alarm"); };

/** 按 5 组闹钟刷新列表：每行一个开关 + 一个改时间 */
let alarmEditingIndex = 0;
function renderAlarmList(alarms) {
  for (const row of document.querySelectorAll("#alarm-list .alarm-item")) {
    const index = Number(row.dataset.index);
    const alarm = alarms[index];
    const at = row.querySelector(".alarm-at");
    const toggle = row.querySelector(".alarm-toggle");
    const edit = row.querySelector(".alarm-edit");
    if (!alarm) {
      at.textContent = "--:--";
      toggle.textContent = "--";
      toggle.dataset.enabled = "";
      row.dataset.enabled = "false";
      continue;
    }
    at.textContent = `${pad(alarm.hour)}:${pad(alarm.minute)}`;
    toggle.textContent = alarm.enabled ? "开" : "关";
    toggle.dataset.enabled = String(alarm.enabled);
    row.dataset.enabled = String(alarm.enabled);
    edit.onclick = () => {
      alarmEditingIndex = index;
      $("alarm-input").value = `${pad(alarm.hour)}:${pad(alarm.minute)}`;
      $("alarm-dialog").showModal();
    };
    toggle.onclick = () => action("alarm_enabled", {index, enabled: !alarm.enabled});
  }
}

$("alarm-form").onsubmit = async event => {
  event.preventDefault();
  const [hour, minute] = $("alarm-input").value.split(":").map(Number);
  if (await action("set_alarm", {hour, minute, index: alarmEditingIndex})) $("alarm-dialog").close();
};
$("diagnostics").onclick = () => $("diag-dialog").showModal();
$("edit-weather").onclick = () => $("weather-dialog").showModal();
$("weather-form").onsubmit = async event => {
  event.preventDefault();
  const temperature = $("weather-temp").valueAsNumber;
  const humidity = $("weather-humidity").valueAsNumber;
  if (await action("weather", {temperature, humidity, kind: Number($("weather-kind").value)})) $("weather-dialog").close();
};
for (const button of document.querySelectorAll("[data-close]")) {
  button.onclick = () => $(button.dataset.close).close();
}
$("audio").onchange = async () => {
  if (!$("audio").checked) {
    stopChime();
    return;
  }
  try {
    audioContext ??= new AudioContext();
    await audioContext.resume();
    playChime();
    feedback("电脑提示音已开启，按设备时间报时。");
  } catch {
    $("audio").checked = false;
    feedback("浏览器无法播放提示音。", true);
  }
};
$("csv").onclick = async () => {
  try {
    const blob = await (await api("/api/csv")).blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = state.mode === "demo" ? "ClockLink-demo.csv" : "ClockLink-device.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 500);
  } catch (error) {
    feedback(error.message, true);
  }
};

chart.addEventListener("pointermove", event => { chartCursor = event.offsetX; scheduleChart(); });
chart.addEventListener("pointerleave", () => { chartCursor = null; scheduleChart(); });
new ResizeObserver(scheduleChart).observe(chart);
document.addEventListener("visibilitychange", () => { if (!document.hidden) scheduleChart(); });
reduceMotion.addEventListener("change", () => {
  if (reduceMotion.matches) {
    for (const node of [...Object.values(hands),
                        clockNumber.querySelector(".seconds"), $("source").querySelector(".status-dot")]) {
      for (const animation of node?.getAnimations?.() || []) animation.cancel();
    }
    if (liveFaceFrame) cancelAnimationFrame(liveFaceFrame);
    liveFaceFrame = 0;
    if (liveFaceValue) paintLiveFace(performance.now());
  }
  scheduleChart();
});
refreshPorts();
setInterval(() => {
  if (!quitting && !pending && ["idle", "failed"].includes(state.status)) refreshPorts();
}, 2500);
poll();


// Minimal starfield: no external images, click interception, or network access.
// The same capped 30 fps animation paints a distant sky and a few brighter
// points inside the clock, with rare diagonal meteors and reduced-motion care.
const skyLayers = [
  {canvas: $("starfield"), density: 0.00010, limit: 120, meteorGap: 8200, panel: false},
  {canvas: $("clock-sky"), density: 0.00037, limit: 45, meteorGap: 5700, panel: true}
].filter(layer => layer.canvas).map(layer => ({...layer, ctx: layer.canvas.getContext("2d"), stars: [], meteor: null, nextMeteor: 0}));
let skyAnimation = null;
let skyLastAt = -Infinity;

function sizeSky(layer) {
  const {canvas, ctx} = layer;
  const bounds = canvas.getBoundingClientRect();
  const width = Math.max(1, Math.round(bounds.width));
  const height = Math.max(1, Math.round(bounds.height));
  const ratio = Math.min(window.devicePixelRatio || 1, 1.6);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  layer.width = width;
  layer.height = height;
  layer.stars = Array.from({length: Math.min(layer.limit, Math.max(15, Math.round(width * height * layer.density)))}, (_, i) => ({
    x: Math.random() * width, y: Math.random() * height,
    r: Math.random() * (layer.panel ? 1.15 : 1.0) + .28,
    alpha: .24 + Math.random() * .54,
    phase: i * 2.399 + Math.random() * 3,
    pace: .35 + Math.random() * .8
  }));
  layer.nextMeteor = performance.now() + 1200 + Math.random() * layer.meteorGap;
  layer.meteor = null;
}

function drawSky(layer, now, still = false) {
  const {ctx, width, height} = layer;
  ctx.clearRect(0, 0, width, height);
  for (const star of layer.stars) {
    const flicker = still ? 1 : .83 + .17 * Math.sin(now / 950 * star.pace + star.phase);
    ctx.fillStyle = `rgba(${layer.panel ? "173,230,255" : "185,209,255"},${star.alpha * flicker})`;
    ctx.beginPath();
    ctx.arc(star.x, star.y, star.r, 0, 2 * Math.PI);
    ctx.fill();
  }
  if (still) return;
  if (!layer.meteor && now >= layer.nextMeteor) {
    layer.meteor = {
      fromX: width * (.34 + Math.random() * .61),
      fromY: height * (.06 + Math.random() * .29),
      speed: layer.panel ? .25 : .35,
      start: now, duration: layer.panel ? 800 : 1150,
      length: layer.panel ? 52 : 116
    };
  }
  if (!layer.meteor) return;
  const meteor = layer.meteor;
  const t = Math.min(1, Math.max(0, (now - meteor.start) / meteor.duration));
  if (t >= 1) {
    layer.meteor = null;
    layer.nextMeteor = now + layer.meteorGap * (.75 + Math.random() * .75);
    return;
  }
  const x = meteor.fromX - width * meteor.speed * t;
  const y = meteor.fromY + height * meteor.speed * t;
  const trail = meteor.length * (.4 + .6 * Math.sin(t * Math.PI));
  const opacity = Math.sin(t * Math.PI) * (layer.panel ? .66 : .50);
  const grad = ctx.createLinearGradient(x + trail, y - trail * .52, x, y);
  grad.addColorStop(0, "rgba(143,227,240,0)");
  grad.addColorStop(.72, `rgba(143,227,240,${opacity * .48})`);
  grad.addColorStop(1, `rgba(235,248,255,${opacity})`);
  ctx.strokeStyle = grad;
  ctx.lineWidth = layer.panel ? 1.1 : 1.35;
  ctx.lineCap = "round";
  ctx.beginPath();
  ctx.moveTo(x + trail, y - trail * .52);
  ctx.lineTo(x, y);
  ctx.stroke();
  ctx.fillStyle = `rgba(235,248,255,${opacity})`;
  ctx.beginPath();
  ctx.arc(x, y, layer.panel ? 1.3 : 1.6, 0, Math.PI * 2);
  ctx.fill();
}

function skyTick(now) {
  skyAnimation = null;
  if (document.hidden || reduceMotion.matches || quitting) return;
  if (now - skyLastAt >= 33) {
    skyLastAt = now;
    for (const layer of skyLayers) drawSky(layer, now);
  }
  skyAnimation = requestAnimationFrame(skyTick);
}

function manageSky() {
  if (skyAnimation !== null) cancelAnimationFrame(skyAnimation);
  skyAnimation = null;
  for (const layer of skyLayers) drawSky(layer, performance.now(), reduceMotion.matches);
  if (!document.hidden && !reduceMotion.matches && !quitting && skyLayers.length) {
    skyAnimation = requestAnimationFrame(skyTick);
  }
}

for (const layer of skyLayers) sizeSky(layer);
if (skyLayers.length) {
  window.addEventListener("resize", () => {
    for (const layer of skyLayers) sizeSky(layer);
    manageSky();
  }, {passive: true});
  document.addEventListener("visibilitychange", manageSky);
  reduceMotion.addEventListener("change", manageSky);
  manageSky();
}
