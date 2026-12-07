"use strict";
const el = id => document.getElementById(id);
const nameOfFace = ["经典时钟", "天气时钟", "闹钟列表"];
const buttons = [...document.querySelectorAll(".nav-item")];
const panels = [...document.querySelectorAll(".tab-panel")];
let current = {status: "idle", history: []};
let active = "home";
let preview = 0;
let clockOrigin = null;
let lastIndex = -1;
let lastLabel = "";
let accessToken = "";
try { accessToken = sessionStorage.getItem("clocklink-mobile-control") || ""; } catch (_) {}
let submitting = false;
let pendingAction = null;
let isPolling = false;
let toastTimeout;
let lastSyncAt = null;
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

function pad(value) { return String(value).padStart(2, "0"); }
function toast(message) {
  const node = el("toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => { node.hidden = true; }, 3300);
}
function enterTab(id) {
  active = id;
  buttons.forEach(button => {
    const chosen = button.dataset.tab === id;
    button.classList.toggle("active", chosen);
    if (chosen) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  panels.forEach(panel => panel.classList.toggle("active", panel.dataset.panel === id));
  if (id === "environment") drawChart();
  window.scrollTo({top: 0, behavior: reducedMotion.matches ? "instant" : "smooth"});
}
for (const button of buttons) button.addEventListener("click", () => enterTab(button.dataset.tab));
document.querySelectorAll("[data-open]").forEach(b => b.addEventListener("click", () => enterTab(b.dataset.open)));

function getClock() {
  if (!clockOrigin || current.status !== "online" || performance.now() - clockOrigin.at > 8000) return null;
  return clockOrigin.seconds + (performance.now() - clockOrigin.at) / 1000;
}
function clockText(seconds) {
  const n = Math.floor(seconds + 0.0001);
  const hour = Math.floor(n / 3600) % 24;
  const min = Math.floor(n / 60) % 60;
  const sec = n % 60;
  return [hour, min, sec].map(pad);
}
function animateClock() {
  const t = getClock();
  const result = t == null ? null : clockText(t);
  const key = result ? result.join(":") : "--:--:--";
  if (key !== lastLabel) {
    lastLabel = key;
    el("time").innerHTML = result ? `${result[0]}:${result[1]}:<span>${result[2]}</span>` : "--:--:<span>--</span>";
    refreshImmersive();
  }
  if (!document.hidden) requestAnimationFrame(animateClock);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) requestAnimationFrame(animateClock); });
requestAnimationFrame(animateClock);

function setText(id, value) { el(id).textContent = value; }
function tempLabel(value) { return Number.isFinite(value) ? value.toFixed(1) : "--.-"; }
function render(data) {
  const previous = current;
  current = data;
  const online = data.status === "online";
  const sample = data.sample;
  const connected = el("connection");
  connected.classList.toggle("online", online);
  connected.classList.toggle("offline", !online && data.status !== "opening" && data.status !== "handshake");
  const modes = {idle: "等待连接", opening: "正在连接", handshake: "握手中", online: "实物在线", retry: "设备重连中", failed: "连接失败", stopping: "正在断开"};
  setText("connect-label", online ? (data.mode === "demo" ? "模拟体验" : "设备在线") : (modes[data.status] || "暂未连接"));
  el("notice").textContent = data.mode === "demo" ? "当前为模拟演示数据，并非连接真实 STM32。" : online ? "" : "尚未获得板卡实时数据：请保持电脑程序运行，并连接 USB 串口。";
  if (online && sample && (sample.index !== lastIndex || previous.session !== data.session)) {
    const parts = String(sample.time || "").split(":").map(Number);
    if (parts.length === 3 && parts.every(Number.isFinite)) {
      const received = parts[0] * 3600 + parts[1] * 60 + parts[2];
      const now = performance.now();
      if (!clockOrigin) clockOrigin = {seconds: received, at: now};
      else {
        // Keep the visible seconds monotonic under normal 1 Hz serial jitter.
        const estimate = clockOrigin.seconds + (now - clockOrigin.at) / 1000;
        const difference = ((received - estimate + 43200 + 86400) % 86400) - 43200;
        clockOrigin = {seconds: Math.abs(difference) > 1.75 ? received : estimate + difference * .18, at: now};
      }
      lastIndex = sample.index;
    }
  }
  if (!online) { clockOrigin = null; lastIndex = -1; }
  setText("date", sample && online ? `${sample.date || ""}  ${sample.weekday || ""}`.trim() : "等待 STM32 时钟回传");
  setText("rtc", online ? (sample?.rtc_ok ? "RTC 已同步" : "时钟等待校准") : "设备未就绪");
  setText("clock-caption", data.mode === "demo" ? "模拟时间" : "STM32 设备时间");
  const temperature = online && sample?.temp_valid ? Number(sample.temperature) : NaN;
  setText("temp", tempLabel(temperature));
  setText("environment-temp", tempLabel(temperature));
  setText("temp-foot", Number.isFinite(temperature) ? "DS18B20 · 实时采集" : "等待传感器");
  setText("environment-hint", Number.isFinite(temperature) ? "板卡传感器 · 实时回传" : "等待传感器回传");
  const alarm = data.alarm;
  const alarmText = alarm ? `${pad(alarm.hour)}:${pad(alarm.minute)}` : "--:--";
  setText("alarm", alarmText);
  setText("alarm-detail", alarmText);
  const alarmEnabled = Boolean(alarm?.enabled);
  setText("alarm-foot", alarm ? (alarmEnabled ? "已开启 · 每日提醒" : "未开启提醒") : "等待同步");
  setText("alarm-description", alarm ? (alarmEnabled ? "已开启每日提醒" : "每日闹钟已关闭") : "等待设备回传");
  el("alarm-toggle").setAttribute("aria-pressed", String(alarmEnabled));
  if (data.face && Number.isInteger(data.face.index) && data.face.index >= 0 && data.face.index < 3) {
    // Only force the preview when a device face changes (visitors can browse locally).
    if (previous.face?.index !== data.face.index || previous.session !== data.session) preview = data.face.index;
  }
  updateFaces();
  setText("device-status", online ? (data.mode === "demo" ? "模拟设备正在运行" : "STM32 已连接") : (modes[data.status] || "设备离线"));
  setText("device-hint", data.hint || "正在等待设备数据");
  setText("device-mode", data.mode === "demo" ? "模拟设备 · 无实物" : data.mode === "serial" ? "USB 串口" : "未连接");
  setText("device-samples", String(data.samples ?? "--"));
  setText("device-face", data.face ? nameOfFace[data.face.index] || "--" : "未读取");
  el("led-toggle").setAttribute("aria-pressed", String(Boolean(data.sample?.led)));
  if (data.control && [12, 24].includes(data.control.format)) el("time-format").value = String(data.control.format);
  if (data.face && [0, 5, 10, 20].includes(data.face.seconds)) el("auto-seconds").value = String(data.face.seconds);
  const isOwner = Boolean(accessToken && data.control_enabled);
  setText("device-role", isOwner ? "已授权 · 可控制" : "访客 · 仅查看");
  el("pair-card").hidden = !data.control_enabled && !accessToken;
  el("pair-info").textContent = isOwner ? "已连接设备控制权限；离开前可手动退出。" : "请向项目负责人索取电脑端本次启动显示的 6 位控制码。";
  el("pair-code").hidden = isOwner;
  el("pair").hidden = isOwner;
  el("unpair").hidden = !isOwner;
  document.querySelectorAll(".needs-control").forEach(node => {
    node.disabled = !isOwner || !online || Boolean(data.busy) || submitting;
    node.title = !isOwner ? "需要负责人授权后才能控制设备" : "";
  });
  document.querySelectorAll(".face-choice").forEach(node => {
    node.title = isOwner ? "选择并发送到 STM32" : "仅切换本地预览（实物不会改变）";
  });
  el("apply-auto").disabled = !isOwner || !online || Boolean(data.busy) || submitting || !data.face;
  el("auto-seconds").disabled = !isOwner || !online || Boolean(data.busy) || submitting || !data.face;
  if (pendingAction && data.result && !data.busy) {
    const next = JSON.stringify(data.result);
    if (next !== pendingAction.initialResult || previous.busy) {
      toast((data.result.ok ? "✓ " : "⚠ ") + (data.result.text || "设备已完成响应"));
      pendingAction = null;
    }
  }
  if (previous.session !== data.session || data.history?.length !== previous.history?.length) drawChart();
  updateInsights();
  refreshImmersive();
  updateSignal();
}
function updateFaces() {
  if (preview < 0 || preview > 2) preview = 0;
  el("featured-oled").src = `/m/oled-${preview}.png`;
  el("home-oled").src = `/m/oled-${current.face?.index ?? 0}.png`;
  setText("featured-name", nameOfFace[preview]);
  setText("home-face-name", current.face ? nameOfFace[current.face.index] : "经典时钟");
  setText("home-face-desc", current.face ? (current.face.seconds ? `自动轮播 · ${current.face.seconds} 秒` : "当前设备表盘") : "等待设备表盘状态");
  document.querySelectorAll(".face-choice").forEach(button => {
    const selected = Number(button.dataset.face) === preview;
    button.classList.toggle("active", selected);
    button.querySelector(".choice-state").textContent = selected ? "正在预览" : "点击预览";
  });
}
async function fetchState() {
  if (isPolling) return;
  isPolling = true;
  try {
    const response = await fetch("/m/api/state", {cache: "no-store"});
    if (!response.ok) throw Error("设备数据读取失败");
    render(await response.json());
    lastSyncAt = performance.now();
    updateSignal();
  } catch (err) {
    render({...current, status: "idle", sample: null, hint: "手机与电脑的局域网连接已断开。"});
    setText("connect-label", "网络离线");
    lastSyncAt = null;
    updateSignal();
  } finally { isPolling = false; }
}
fetchState();
setInterval(() => { if (!document.hidden) fetchState(); }, 1100);
document.addEventListener("visibilitychange", () => { if (!document.hidden) fetchState(); });

async function send(action, fields = {}) {
  if (submitting || !accessToken || !current.control_enabled) { toast("请先在设备页完成控制授权"); return; }
  submitting = true;
  try {
    const response = await fetch("/m/api/action", {method:"POST", headers:{"Content-Type":"application/json", "Authorization": `Bearer ${accessToken}`}, body:JSON.stringify({action, ...fields})});
    const value = await response.json();
    if (!response.ok) {
      if (response.status === 403) {
        try { sessionStorage.removeItem("clocklink-mobile-control"); } catch (_) {}
        accessToken = "";
      }
      throw Error(value.error || "设备未接受操作");
    }
    pendingAction = {name: action, initialResult: JSON.stringify(current.result)};
    toast("指令已提交，正在等待 STM32 回读…");
    await fetchState();
  } catch (error) { toast("⚠ " + error.message); }
  finally { submitting = false; }
}
for (const button of document.querySelectorAll(".face-choice")) {
  button.addEventListener("click", () => {
    preview = Number(button.dataset.face);
    updateFaces();
    if (accessToken && current.control_enabled && current.status === "online") send("face_select", {face: preview});
    else toast("这是本地预览；实物表盘不会改变。");
  });
}
el("apply-auto").addEventListener("click", () => send("face_auto", {seconds:Number(el("auto-seconds").value)}));
el("save-alarm").addEventListener("click", () => {
  const value = el("alarm-input").value;
  if (!/^\d{2}:\d{2}$/.test(value)) return toast("请选择有效时间");
  const [hour, minute] = value.split(":").map(Number);
  if (hour > 23 || minute > 59) return toast("请选择有效时间");
  send("set_alarm", {hour, minute});
});
el("alarm-toggle").addEventListener("click", () => send("alarm_enabled", {enabled: !Boolean(current.alarm?.enabled)}));
el("stop-alarm").addEventListener("click", () => send("stop_alarm"));
el("led-toggle").addEventListener("click", () => send("led", {enabled: !Boolean(current.sample?.led)}));
el("time-format").addEventListener("change", () => send("display_format", {format:Number(el("time-format").value)}));
el("sync-time").addEventListener("click", () => send("sync"));
el("pair").addEventListener("click", async () => {
  const pin = el("pair-code").value.trim();
  if (!/^\d{6}$/.test(pin)) return toast("请输入电脑端显示的 6 位控制码");
  try {
    const response = await fetch("/m/api/pair", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({pin})});
    const value = await response.json();
    if (!response.ok) throw Error(value.error || "授权失败");
    accessToken = value.token;
    try { sessionStorage.setItem("clocklink-mobile-control", accessToken); } catch (_) {}
    el("pair-code").value = "";
    toast("✓ 配对成功，现在可以控制 STM32");
    fetchState();
  } catch (error) { toast("⚠ " + error.message); }
});
el("unpair").addEventListener("click", () => {
  accessToken = "";
  try { sessionStorage.removeItem("clocklink-mobile-control"); } catch (_) {}
  toast("已退出手机控制模式");
  fetchState();
});

function drawChart() {
  const canvas = el("temperature-chart");
  if (active !== "environment") return;
  const width = canvas.clientWidth;
  if (!width) return;
  const pixelRatio = Math.min(devicePixelRatio || 1, 2);
  const height = canvas.clientHeight || 210;
  canvas.width = Math.round(width * pixelRatio);
  canvas.height = Math.round(height * pixelRatio);
  const ctx = canvas.getContext("2d");
  ctx.scale(pixelRatio, pixelRatio);
  const history = (current.history || []).filter(x => Array.isArray(x) && Number.isFinite(x[2])).slice(-120);
  setText("chart-count", `${history.length} 组样本`);
  const left = 12, right = width - 10, top = 22, bottom = height - 20;
  ctx.strokeStyle = "rgba(163,187,237,.10)";
  ctx.lineWidth = 1;
  for (let i=0;i<4;i++) { const y=top+(bottom-top)*i/3;ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke(); }
  if (history.length === 0) {
    ctx.fillStyle = "#8da2c7";ctx.font = '12px "Microsoft YaHei",sans-serif';ctx.textAlign="center";ctx.fillText("等待 STM32 温度样本",width/2,height/2);return;
  }
  const values=history.map(x=>x[2]);
  let min=Math.min(...values)-.4,max=Math.max(...values)+.4;
  if (max-min<1) {const middle=(max+min)/2;min=middle-.5;max=middle+.5;}
  const xy=(n,i)=>[left+(right-left)*i/Math.max(1,history.length-1),bottom-(n-min)/(max-min)*(bottom-top)];
  const points=values.map(xy);
  const shade=ctx.createLinearGradient(0,top,0,bottom);shade.addColorStop(0,"rgba(125,194,252,.25)");shade.addColorStop(1,"rgba(125,194,252,0)");
  ctx.beginPath();points.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));ctx.lineTo(points.at(-1)[0],bottom);ctx.lineTo(left,bottom);ctx.closePath();ctx.fillStyle=shade;ctx.fill();
  ctx.beginPath();points.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));ctx.strokeStyle="#8fe0f2";ctx.lineWidth=2;ctx.shadowColor="rgba(143,224,242,.5)";ctx.shadowBlur=11;ctx.stroke();ctx.shadowBlur=0;
  const [lastX,lastY]=points.at(-1);ctx.beginPath();ctx.arc(lastX,lastY,4,0,2*Math.PI);ctx.fillStyle="#c3f5ff";ctx.fill();
  ctx.font='10px "Segoe UI",sans-serif';ctx.fillStyle="#91a7cb";ctx.textAlign="left";ctx.fillText(`${max.toFixed(1)}°`, left, top-8);ctx.fillText(`${min.toFixed(1)}°`, left, bottom+14);
}
window.addEventListener("resize", () => { resizeSky(); drawChart(); });

// Lightweight original starfield with a rare diagonal shooting star.
const sky = el("sky"), ctx=sky.getContext("2d");
let stars=[],meteor=null,skyW=0,skyH=0,lastSkyTime=0,nextMeteor=0,skyFrame=0;
function resizeSky(){
  const dpr=Math.min(devicePixelRatio||1,1.8);
  skyW=innerWidth;skyH=innerHeight;sky.width=Math.round(skyW*dpr);sky.height=Math.round(skyH*dpr);ctx.setTransform(dpr,0,0,dpr,0,0);
  stars=Array.from({length:Math.min(90,Math.floor(skyW*skyH/7800))},()=>({x:Math.random()*skyW,y:Math.random()*skyH,r:Math.random()*.8+.25,phase:Math.random()*6.28,speed:.15+Math.random()*.5}));
}
function drawSky(t){
  skyFrame=0;
  if(document.hidden)return;
  if(t-lastSkyTime < 33 && motionAllowed()){skyFrame=requestAnimationFrame(drawSky);return;}
  lastSkyTime=t;
  ctx.clearRect(0,0,skyW,skyH);
  for(const star of stars){
    const alpha=motionAllowed()? .26+.45*(.5+.5*Math.sin(t*.001*star.speed+star.phase)):.42;
    ctx.fillStyle=`rgba(204,220,255,${alpha})`;ctx.beginPath();ctx.arc(star.x,star.y,star.r,0,Math.PI*2);ctx.fill();
  }
  if(motionAllowed()){
    if(!meteor && t>nextMeteor){meteor={x:skyW*(.3+Math.random()*.6),y:Math.random()*skyH*.35,start:t};nextMeteor=t+6500+Math.random()*7500;}
    if(meteor){
      const progress=(t-meteor.start)/830;
      if(progress>=1) meteor=null;
      else {
        const x=meteor.x-progress*190,y=meteor.y+progress*115;
        const tail=ctx.createLinearGradient(x+66,y-40,x,y);tail.addColorStop(0,"rgba(170,211,255,0)");tail.addColorStop(1,`rgba(195,224,255,${.7*Math.sin(progress*Math.PI)})`);
        ctx.beginPath();ctx.moveTo(x+66,y-40);ctx.lineTo(x,y);ctx.lineWidth=1.6;ctx.strokeStyle=tail;ctx.stroke();
      }
    }
  }
  if(motionAllowed())skyFrame=requestAnimationFrame(drawSky);
}
function startSky(){if(skyFrame) cancelAnimationFrame(skyFrame);skyFrame=requestAnimationFrame(drawSky);}
resizeSky();startSky();
document.addEventListener("visibilitychange", () => {if(!document.hidden)startSky();});

// Stellar Edition additions: all private tools run on-device; none issue serial commands.
let motionOn = true;
try { motionOn = localStorage.getItem("clocklink-motion") !== "off"; } catch (_) {}
function motionAllowed() { return motionOn && !reducedMotion.matches; }
function applyMotion() {
  document.body.classList.toggle("motion-off", !motionOn);
  el("motion-toggle").setAttribute("aria-pressed", String(motionOn));
  startSky();
}
el("motion-toggle").addEventListener("click", () => {
  motionOn = !motionOn;
  try { localStorage.setItem("clocklink-motion", motionOn ? "on" : "off"); } catch (_) {}
  applyMotion();
  toast(motionOn ? "动态星空已开启 ✦" : "已暂停流星和星云动画");
});
applyMotion();

function updateSignal() {
  const tag = el("ribbon-tag");
  const text = el("signal-freshness");
  if (lastSyncAt == null) { text.textContent="手机网络尚未获得响应"; tag.textContent="等待中"; return; }
  const elapsed = Math.max(0,Math.floor((performance.now()-lastSyncAt)/1000));
  if (current.status === "online") {
    text.textContent = elapsed < 2 ? "刚刚同步 · 设备数据" : `距离手机同步 ${elapsed} 秒`;
    tag.textContent = current.mode === "demo" ? "演示" : "在线";
  } else {
    text.textContent = "服务可访问 · 板卡暂未就绪";
    tag.textContent = "离线";
  }
}
setInterval(updateSignal,1000);

function updateInsights() {
  const valid = (current.history || []).filter(x => Array.isArray(x) && Number.isFinite(x[2]));
  if (!valid.length) {
    setText("insight-min", "--.-°"); setText("insight-max", "--.-°");
    setText("insight-trend", "等待采样");
    setText("insight-note", "等待来自电脑端本次会话的 DS18B20 温度样本。");
    return;
  }
  const temperatures = valid.map(x => x[2]);
  const lo=Math.min(...temperatures),hi=Math.max(...temperatures);
  setText("insight-min", `${lo.toFixed(1)}°`);
  setText("insight-max", `${hi.toFixed(1)}°`);
  const change=temperatures[temperatures.length-1]-temperatures[0];
  setText("insight-trend", temperatures.length<2 ? "采集中" : Math.abs(change)<.05 ? "≈ 保持平稳" : `${change>0?"↗":"↘"} ${Math.abs(change).toFixed(1)}°`);
  setText("insight-note", `基于本次会话最近 ${valid.length} 组温度样本；非长期历史记录。${current.mode==="demo"?" 当前为模拟数据。":""}`);
}

// Full-screen showcase, always showing the same hardware-derived time as the home card.
function refreshImmersive() {
  const time = getClock();
  el("immersive-time").textContent = time==null ? "--:--:--" : clockText(time).join(":");
  el("immersive-date").textContent = current.status === "online" && current.sample ? `${current.sample.date||""}  ${current.sample.weekday||""}`.trim() : "等待设备时钟";
  el("immersive-status").textContent = current.status !== "online" ? "等待 STM32 连接" : current.mode === "demo" ? "模拟演示 · 非实物数据" : "STM32 实物 · 实时同步";
}
function setOverlay(id,open) {
  el(id).hidden = !open;
  document.body.classList.toggle("modal-open", !el("immersive").hidden || !el("poster-sheet").hidden);
  if (open) { (id==="immersive" ? el("close-immersive") : el("close-poster")).focus(); }
}
el("enter-immersive").addEventListener("click",()=>{refreshImmersive();setOverlay("immersive",true);});
el("device-immersive").addEventListener("click",()=>{refreshImmersive();setOverlay("immersive",true);});
el("close-immersive").addEventListener("click",()=>setOverlay("immersive",false));
document.addEventListener("keydown",event=>{if(event.key!=="Escape")return;if(!el("poster-sheet").hidden)setOverlay("poster-sheet",false);else if(!el("immersive").hidden)setOverlay("immersive",false);});

// Poster is drawn locally in Canvas. It never uploads photos or device information.
let generatedPoster = "";
function makePoster() {
  const canvas=document.createElement("canvas");
  canvas.width=900;canvas.height=1300;
  const g=canvas.getContext("2d"),W=900,H=1300;
  const bg=g.createLinearGradient(0,0,730,H);bg.addColorStop(0,"#101844");bg.addColorStop(.52,"#151740");bg.addColorStop(1,"#050e24");g.fillStyle=bg;g.fillRect(0,0,W,H);
  const haze=g.createRadialGradient(510,420,10,510,420,450);haze.addColorStop(0,"rgba(123,115,217,.48)");haze.addColorStop(.64,"rgba(65,72,161,.13)");haze.addColorStop(1,"rgba(65,72,161,0)");g.fillStyle=haze;g.fillRect(0,0,W,H);
  // Reproducible stars create a print-ready card without any external images.
  let seed=91757;const rand=()=>{seed=(seed*1664525+1013904223)>>>0;return seed/4294967296;};
  for(let i=0;i<200;i++){const x=rand()*W,y=rand()*H,rr=.45+rand()*1.35;g.beginPath();g.arc(x,y,rr,0,Math.PI*2);g.fillStyle=`rgba(219,235,255,${.2+rand()*.62})`;g.fill();}
  g.save();g.translate(450,440);g.rotate(-.30);g.beginPath();g.ellipse(0,0,280,77,0,0,Math.PI*2);g.strokeStyle="rgba(223,227,255,.57)";g.lineWidth=4;g.shadowColor="#b4bfff";g.shadowBlur=20;g.stroke();g.restore();
  const planet=g.createRadialGradient(370,315,9,456,438,183);planet.addColorStop(0,"#e1e4ff");planet.addColorStop(.2,"#a8a5e1");planet.addColorStop(.65,"#5b5aab");planet.addColorStop(1,"#17265f");g.fillStyle=planet;g.beginPath();g.arc(450,426,175,0,Math.PI*2);g.fill();
  g.save();g.translate(450,440);g.rotate(-.30);g.beginPath();g.ellipse(0,0,280,77,0,0,Math.PI);g.strokeStyle="rgba(237,231,255,.83)";g.lineWidth=5;g.stroke();g.restore();
  g.font="600 25px system-ui, sans-serif";g.fillStyle="#e9e6ff";g.fillText("✧   CLOCKLINK",75,91);
  g.font="18px system-ui, sans-serif";g.letterSpacing="6px";g.fillStyle="#a2afd8";g.fillText("星伴时钟",75,133);
  g.textAlign="center";g.fillStyle="#c6c8ee";g.font="20px system-ui, sans-serif";g.fillText("时间记录",450,700);
  g.fillStyle="#f9faff";g.font="600 92px system-ui, sans-serif";
  const realTime=getClock();g.fillText(realTime==null?"--:--:--":clockText(realTime).join(":"),450,823);
  g.font="27px sans-serif";g.fillStyle="#b9cbee";g.fillText(current.status==="online"&&current.sample?`${current.sample.date||""}  ${current.sample.weekday||""}`:"此刻 · 仍在等待星光信号",450,875);
  g.strokeStyle="rgba(195,205,255,.25)";g.beginPath();g.moveTo(92,939);g.lineTo(808,939);g.stroke();
  const temp=current.status==="online"&&current.sample?.temp_valid&&Number.isFinite(Number(current.sample.temperature))?Number(current.sample.temperature).toFixed(1)+"°C":"--.-°C";
  g.textAlign="left";g.font="20px sans-serif";g.fillStyle="#98acce";g.fillText("环境温度",99,1013);g.fillText("设备连接",502,1013);
  g.font="600 36px sans-serif";g.fillStyle="#e8efff";g.fillText(temp,99,1073);
  const label=current.status!=="online"?"离线":current.mode==="demo"?"演示":"STM32 在线";
  g.fillText(label,502,1073);
  g.font="20px sans-serif";g.fillStyle="#afbbd5";g.fillText("与这片星空，交换一秒的温柔。",99,1191);
  g.textAlign="right";g.fillText("星伴 · 时光纪念卡",800,1236);
  generatedPoster=canvas.toDataURL("image/png");
  el("poster-image").src=generatedPoster;
}
el("make-poster").addEventListener("click",()=>{makePoster();setOverlay("poster-sheet",true);});
el("close-poster").addEventListener("click",()=>setOverlay("poster-sheet",false));
el("refresh-poster").addEventListener("click",()=>{makePoster();toast("已更新当前星光纪念卡 ✧");});
el("save-poster").addEventListener("click",()=>{
  if(!generatedPoster)makePoster();
  const anchor=document.createElement("a");anchor.href=generatedPoster;anchor.download="ClockLink-星光纪念卡.png";
  document.body.append(anchor);anchor.click();anchor.remove();
  toast("若未自动保存，可长按纪念卡图片选择保存");
});

// Focus capsule: local timer, resilient to tab suspension, never sent to the MCU.
let focusTotal=25*60,focusRemaining=25*60,focusUntil=0,focusRunning=false;
function renderFocus() {
  if (focusRunning) {
    focusRemaining=Math.max(0,(focusUntil-Date.now())/1000);
    if(focusRemaining<=0) {
      focusRunning=false;focusRemaining=0;
      toast("✦ 专注完成！这段时光属于你");
      if(navigator.vibrate)navigator.vibrate(100);
    }
  }
  const seconds=Math.ceil(focusRemaining);
  setText("focus-time",`${pad(Math.floor(seconds/60))}:${pad(seconds%60)}`);
  setText("focus-label",focusRunning?"沉浸其中":focusRemaining<=0?"旅程完成":focusRemaining<focusTotal?"暂停片刻":"准备启程");
  setText("focus-start",focusRunning?"暂停专注":focusRemaining<=0?"重新开始":focusRemaining<focusTotal?"继续专注":"开启专注");
  el("focus-duration").disabled=focusRunning;
  el("focus-progress").style.strokeDashoffset=String(376.991*(1-Math.max(0,Math.min(1,focusRemaining/focusTotal))));
}
el("focus-duration").addEventListener("change",()=>{
  focusRunning=false;focusTotal=Number(el("focus-duration").value)*60;focusRemaining=focusTotal;renderFocus();
});
el("focus-start").addEventListener("click",()=>{
  if(focusRunning){focusRemaining=Math.max(0,(focusUntil-Date.now())/1000);focusRunning=false;}
  else {if(focusRemaining<=0)focusRemaining=focusTotal;focusUntil=Date.now()+focusRemaining*1000;focusRunning=true;}
  renderFocus();
});
el("focus-reset").addEventListener("click",()=>{focusRunning=false;focusRemaining=focusTotal;renderFocus();toast("专注计时已重置");});
setInterval(renderFocus,250);renderFocus();
