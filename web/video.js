// Video Text Remover: pause on a caption, drag a box around it, and every caption shown in that spot is removed.
const el = id => document.getElementById("vi-" + id);
const video = el("source");
const overlay = el("overlay");
const ctx = overlay.getContext("2d");
let file = null;
let sourceURL = "";
let outputURL = "";
let boxes = [];
let drag = null;
let job = null;
let quality = "best";
let bestReady = true;

function message(text, error = false) {
  el("message").textContent = text;
  el("message").classList.toggle("error", error);
}

function controls() {
  const loaded = Boolean(file && video.videoWidth && Number.isFinite(video.duration));
  el("empty").hidden = loaded;
  el("stage").hidden = el("timeline").hidden = !loaded;
  el("clear").hidden = !file;
  el("file").disabled = el("clear").disabled = el("play").disabled = el("seek").disabled = Boolean(job);
  el("settings").disabled = !loaded || Boolean(job);
  el("render").disabled = !boxes.length;
  el("stop").hidden = el("progress").hidden = !job;
}

function discardOutput() {
  if (outputURL) {
    el("output").removeAttribute("src");
    el("output").load();
    URL.revokeObjectURL(outputURL);
    outputURL = "";
  }
  el("result").hidden = true;
  el("download").removeAttribute("href");
}

function clear() {
  if (job) return;
  file = null;
  drag = null;
  boxes = [];
  discardOutput();
  video.pause();
  video.removeAttribute("src");
  video.load();
  URL.revokeObjectURL(sourceURL);
  sourceURL = "";
  overlay.width = overlay.height = 1;
  list();
  el("file").value = "";
  message("Choose a video to start.");
}

function openFile(next) {
  if (!next || job) return;
  if (next.size > 320 * 1024 * 1024) return message("Choose a video below 320 MB.", true);
  clear();
  file = next;
  sourceURL = URL.createObjectURL(file);
  video.src = sourceURL;
  controls();
  message("Opening video…");
}

el("file").onchange = event => openFile(event.target.files[0]);
el("clear").onclick = clear;
el("drop").ondragover = event => event.preventDefault();
el("drop").ondrop = event => { event.preventDefault(); openFile(event.dataTransfer.files[0]); };
video.onloadeddata = () => {
  if (!file) return;
  if (!Number.isFinite(video.duration) || video.duration <= 0 || video.duration > 600 ||
      video.videoWidth * video.videoHeight > 4096 * 2160) {
    clear();
    return message("Choose a video up to 10 minutes and 4K resolution.", true);
  }
  overlay.width = video.videoWidth;
  overlay.height = video.videoHeight;
  el("stage").style.setProperty("--vi-width", Math.min(overlay.width, 600 * overlay.width / overlay.height) + "px");
  el("seek").max = video.duration;
  updateTime();
  controls();
  message("Pause where a caption shows, then drag a box around it.");
};
video.onerror = () => {
  if (!file) return;
  clear();
  message("This browser could not play the clip. Try an H.264 MP4.", true);
};
el("play").onclick = async () => {
  if (!video.paused) return video.pause();
  try { await video.play(); } catch { message("Could not play this clip.", true); }
};
video.onplay = () => { el("play").textContent = "Pause"; };
video.onpause = () => { el("play").textContent = "Play"; };
el("seek").oninput = () => { video.pause(); video.currentTime = Number(el("seek").value); };
function updateTime() {
  el("seek").value = video.currentTime;
  el("clock").textContent = video.currentTime.toFixed(2) + " / " + video.duration.toFixed(2) + " s";
  draw();
}
video.ontimeupdate = video.onseeked = updateTime;

function draw() {
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  ctx.lineWidth = Math.max(2, overlay.width / 400);
  ctx.strokeStyle = "#ff594b";
  ctx.fillStyle = "#ff594b22";
  for (const box of boxes) { ctx.fillRect(box.x, box.y, box.w, box.h); ctx.strokeRect(box.x, box.y, box.w, box.h); }
  if (drag) ctx.strokeRect(drag.x, drag.y, drag.dx, drag.dy);
}

function list() {
  el("regions").replaceChildren(...boxes.map((box, index) => {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "er-chip";
    chip.setAttribute("aria-pressed", "true");
    chip.setAttribute("aria-label", "Remove caption box " + (index + 1));
    chip.append("Caption box " + (index + 1) + " ");
    const cross = document.createElement("span");
    cross.textContent = "×";
    chip.append(cross);
    chip.onclick = () => { if (job) return; boxes.splice(index, 1); discardOutput(); list(); };
    return chip;
  }));
  controls();
  draw();
}

function point(event) {
  const bounds = overlay.getBoundingClientRect();
  return {x:Math.round(Math.max(0, Math.min(1, (event.clientX-bounds.left)/bounds.width))*overlay.width),
    y:Math.round(Math.max(0, Math.min(1, (event.clientY-bounds.top)/bounds.height))*overlay.height)};
}
overlay.onpointerdown = event => {
  if (job || drag || event.button !== 0) return;
  video.pause();
  overlay.setPointerCapture(event.pointerId);
  drag = {...point(event), dx:0, dy:0, id:event.pointerId};
};
overlay.onpointermove = event => {
  if (drag?.id !== event.pointerId) return;
  const {x, y} = point(event);
  drag.dx = x - drag.x;
  drag.dy = y - drag.y;
  draw();
};
overlay.onpointerup = event => {
  if (drag?.id !== event.pointerId) return;
  const {x, y} = point(event);
  const box = {x:Math.min(x, drag.x), y:Math.min(y, drag.y), w:Math.abs(x-drag.x), h:Math.abs(y-drag.y)};
  drag = null;
  if (box.w >= 12 && box.h >= 8) {
    if (boxes.length >= 8) message("Up to 8 caption boxes.", true);
    else {
      boxes.push({...box, t:Number(video.currentTime.toFixed(3))});
      discardOutput();
      message(boxes.length === 1 ? "Ready. Add another box if captions also show elsewhere, or remove the captions now."
        : "Ready. Remove the captions when every caption spot has a box.");
    }
  }
  list();
};
overlay.onpointercancel = () => { drag = null; draw(); };

function setQuality(name) {
  quality = name === "best" && bestReady ? "best" : "fast";
  document.querySelectorAll("[data-vi-quality]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.viQuality === quality)));
}
document.querySelectorAll("[data-vi-quality]").forEach(button => button.onclick = () => setQuality(button.dataset.viQuality));

function finish() {
  job = null;
  el("stop").disabled = false;
  el("progress").value = 0;
  controls();
}

async function poll() {
  if (!job) return;
  let state;
  try {
    const response = await fetch("/api/video/job/" + job);
    state = await response.json();
    if (!response.ok) throw Error(state.error || "The job was lost.");
  } catch (error) {
    finish();
    return message(error.message, true);
  }
  if (state.state === "cleaning" || state.state === "starting") {
    const share = state.total ? state.done / state.total : 0;
    el("progress").value = share;
    if (!el("stop").disabled) message(state.state === "starting" ? "Reading the captions you marked…"
      : share >= 1 ? "Finishing the video file…"
      : "Removing captions… " + Math.round(share * 100) + "% (" + state.done + " of " + state.total + " frames)");
    return setTimeout(poll, 1500);
  }
  if (state.state === "done") {
    const response = await fetch("/api/video/job/" + job + "/clean.mp4");
    if (!response.ok) { finish(); return message("Could not download the cleaned video.", true); }
    discardOutput();
    outputURL = URL.createObjectURL(await response.blob());
    el("output").src = outputURL;
    el("download").href = outputURL;
    el("download").download = file.name.replace(/\.[^.]+$/, "") + "-clean.mp4";
    el("result").hidden = false;
    finish();
    return message(state.seconds ? "Done. Captions removed from " + state.seconds + " s of the video. Watch it below or download it."
      : "Done, but no captions were found. Pause on a caption and draw the box tightly around it.", !state.seconds);
  }
  finish();
  message(state.message || "Video cleaning failed.", state.state !== "stopped");
}

el("render").onclick = async () => {
  if (job || !boxes.length) return;
  video.pause();
  const data = new FormData();
  data.append("selection", JSON.stringify({width:overlay.width, height:overlay.height, quality, areas:boxes}));
  data.append("video", file);
  job = "uploading";
  controls();
  message("Uploading the video…");
  try {
    const response = await fetch("/api/video/start", {method:"POST", body:data});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(result.error || "Could not start cleaning the video.");
    job = result.job;
    discardOutput();
    poll();
  } catch (error) {
    finish();
    message(error.message, true);
  }
};
el("stop").onclick = () => {
  if (!job || job === "uploading") return;
  el("stop").disabled = true;
  message("Stopping…");
  fetch("/api/video/job/" + job + "/stop", {method:"POST"});
};

fetch("/api/status").then(r => r.json()).then(s => {
  bestReady = Boolean(s.lama);
  document.querySelector('[data-vi-quality="best"]').disabled = !bestReady;
  setQuality(bestReady ? "best" : "fast");
}).catch(() => {});
controls();
