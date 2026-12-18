const section = document.getElementById("profile-grid");
const element = name => section.querySelector(`#pg-${name}`);
const cover = element("cover");
const grid = element("grid");
const gridHeight = cover.width * grid.height / grid.width;
const gridTop = (cover.height - gridHeight) / 2;
const controls = element("controls");
const zoom = element("zoom");
const horizontal = element("horizontal");
const vertical = element("vertical");
const dropZone = element("drop");
const fileInput = element("file");
const saveButton = element("save");
const status = element("status");
const viewButtons = section.querySelectorAll("[data-pg-view]");
const center = {x: 0, y: 0};
const pointers = new Map();

let artwork = null;
let coverScale = 1;
let crop = {zoom: 100, ...center};
let filename = "";
let loadVersion = 0;
let frame = 0;
let gesture = null;

function showStatus(message, error = false) {
  status.textContent = message;
  status.classList.toggle("error", error);
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function artworkSize(percent) {
  if (!artwork) return {width: cover.width, height: gridHeight};
  const scale = coverScale * percent / 100;
  return {width: artwork.width * scale, height: artwork.height * scale};
}

function render() {
  if (!artwork) return;
  const context = cover.getContext("2d");
  const {width, height} = artworkSize(crop.zoom);
  context.fillStyle = "#000";
  context.fillRect(0, 0, cover.width, cover.height);
  context.imageSmoothingQuality = "high";
  context.drawImage(artwork, (cover.width - width) / 2 + crop.x,
    (cover.height - height) / 2 + crop.y, width, height);
  grid.getContext("2d").drawImage(cover, 0, gridTop, cover.width, gridHeight, 0, 0, grid.width, grid.height);
}

function syncSlider(input, value, unit) {
  input.value = value;
  const label = Math.round(value) + unit;
  input.parentElement.querySelector("output").value = label;
  input.setAttribute("aria-valuetext", label);
}

function panLimit(input, imageSize, viewportSize) {
  const limit = Math.floor(Math.abs(imageSize - viewportSize) / 2);
  input.min = -limit;
  input.max = limit;
  input.disabled = limit === 0;
  return limit;
}

function setCrop(percent, offsetX, offsetY) {
  const level = clamp(percent, Number(zoom.min), Number(zoom.max));
  const {width, height} = artworkSize(level);
  const maxX = panLimit(horizontal, width, cover.width);
  const maxY = panLimit(vertical, height, gridHeight);
  crop = {zoom: level, x: clamp(offsetX, -maxX, maxX), y: clamp(offsetY, -maxY, maxY)};
  syncSlider(zoom, crop.zoom, "%");
  syncSlider(horizontal, crop.x, " px");
  syncSlider(vertical, crop.y, " px");
  const exposed = width + .01 < cover.width + 2 * Math.abs(crop.x) ||
    height + .01 < cover.height + 2 * Math.abs(crop.y);
  element("edges").hidden = !artwork || !exposed;
  if (status.textContent) showStatus("");
  if (frame || !artwork) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    render();
  });
}

function zoomAt(start, from, to, percent) {
  const level = clamp(percent, Number(zoom.min), Number(zoom.max));
  const ratio = level / start.zoom;
  setCrop(level, to.x + (start.x - from.x) * ratio, to.y + (start.y - from.y) * ratio);
}

function selectView(view) {
  endGesture();
  for (const button of viewButtons) {
    const active = button.dataset.pgView === view;
    document.getElementById(button.getAttribute("aria-controls")).hidden = !active;
    button.setAttribute("aria-pressed", String(active));
  }
}

function showCover() {
  const loaded = Boolean(artwork);
  element("empty").hidden = loaded;
  element("previews").hidden = !loaded;
  element("preview-hint").hidden = !loaded;
  element("clear").hidden = !loaded;
  element("file-label").textContent = loaded ? "Replace cover" : "Choose cover";
  element("file-info").textContent = loaded ? `${filename} · ${artwork.width} × ${artwork.height}` : "";
  controls.disabled = !loaded;
}

async function openCover(file) {
  if (!file) return;
  const version = ++loadVersion;
  endGesture();
  controls.disabled = true;
  showStatus("Opening cover…");
  let decoded;
  try {
    const validType = file.type ? /^image\/(jpeg|png|webp)$/i.test(file.type) : /\.(jpe?g|png|webp)$/i.test(file.name);
    if (!validType) throw new Error("Choose a JPG, PNG or WebP image.");
    try {
      decoded = await createImageBitmap(file);
    } catch {
      throw new Error("This image could not be opened. Choose another JPG, PNG or WebP.");
    }
    if (version !== loadVersion) return;
    artwork?.close();
    artwork = decoded;
    filename = file.name;
    coverScale = Math.max(cover.width / artwork.width, cover.height / artwork.height);
    const fitScale = Math.min(cover.width / artwork.width, gridHeight / artwork.height);
    zoom.min = 100 * fitScale / coverScale;
    setCrop(100, 0, 0);
    selectView("grid");
    showCover();
    showStatus("Cover ready.");
  } catch (error) {
    if (version === loadVersion) {
      controls.disabled = !artwork;
      showStatus(error.message, true);
    }
  } finally {
    if (decoded && decoded !== artwork) decoded.close();
  }
}

fileInput.addEventListener("change", () => {
  const file = fileInput.files[0];
  fileInput.value = "";
  openCover(file);
});

dropZone.addEventListener("dragover", event => {
  event.preventDefault();
  dropZone.classList.add("dragging");
});
dropZone.addEventListener("dragleave", event => {
  if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", event => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
  openCover(event.dataTransfer.files[0]);
});

element("clear").addEventListener("click", () => {
  loadVersion++;
  endGesture();
  artwork?.close();
  artwork = null;
  filename = "";
  for (const canvas of [cover, grid]) canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
  setCrop(100, 0, 0);
  selectView("grid");
  showCover();
  showStatus("");
  fileInput.focus();
});

for (const button of viewButtons) button.addEventListener("click", () => selectView(button.dataset.pgView));
element("fill").addEventListener("click", () => setCrop(100, 0, 0));
element("fit").addEventListener("click", () => setCrop(Number(zoom.min), 0, 0));
zoom.addEventListener("input", () => zoomAt(crop, center, center, zoom.valueAsNumber));
horizontal.addEventListener("input", () => setCrop(crop.zoom, horizontal.valueAsNumber, crop.y));
vertical.addEventListener("input", () => setCrop(crop.zoom, crop.x, vertical.valueAsNumber));

function canvasPoint(canvas, event) {
  const bounds = canvas.getBoundingClientRect();
  const scale = cover.width / bounds.width;
  return {
    x: (event.clientX - bounds.left - bounds.width / 2) * scale,
    y: (event.clientY - bounds.top - bounds.height / 2) * scale,
  };
}

function touchGeometry() {
  const [first, second] = pointers.values();
  if (!second) return {point: first, distance: 0};
  return {
    point: {x: (first.x + second.x) / 2, y: (first.y + second.y) / 2},
    distance: Math.hypot(first.x - second.x, first.y - second.y),
  };
}

function startGesture(canvas) {
  gesture = {canvas, start: crop, ...touchGeometry()};
  canvas.parentElement.classList.add("is-adjusting");
}

function endGesture() {
  if (!gesture) return;
  const {canvas} = gesture;
  gesture = null;
  for (const id of pointers.keys()) {
    if (canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
  }
  pointers.clear();
  canvas.parentElement.classList.remove("is-adjusting");
}

function movePointer(event) {
  const canvas = event.currentTarget;
  if (gesture?.canvas !== canvas || !pointers.has(event.pointerId)) return;
  pointers.set(event.pointerId, canvasPoint(canvas, event));
  const current = touchGeometry();
  const factor = gesture.distance > 0 ? current.distance / gesture.distance : 1;
  zoomAt(gesture.start, gesture.point, current.point, gesture.start.zoom * factor);
}

function removePointer(event) {
  const canvas = event.currentTarget;
  if (gesture?.canvas !== canvas || !pointers.delete(event.pointerId)) return;
  if (pointers.size) startGesture(canvas);
  else endGesture();
}

for (const canvas of [cover, grid]) {
  canvas.addEventListener("pointerdown", event => {
    if (controls.disabled || event.button !== 0 || pointers.size >= 2 || (gesture && gesture.canvas !== canvas)) return;
    pointers.set(event.pointerId, canvasPoint(canvas, event));
    canvas.setPointerCapture(event.pointerId);
    startGesture(canvas);
  });
  canvas.addEventListener("pointermove", movePointer);
  canvas.addEventListener("pointerup", removePointer);
  canvas.addEventListener("pointercancel", removePointer);
  canvas.addEventListener("lostpointercapture", removePointer);
  canvas.addEventListener("wheel", event => {
    if (controls.disabled || !event.deltaY || gesture) return;
    event.preventDefault();
    const point = canvasPoint(canvas, event);
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? canvas.clientHeight : 1;
    const factor = Math.exp(-clamp(event.deltaY * unit, -500, 500) * (event.ctrlKey ? .01 : .002));
    zoomAt(crop, point, point, crop.zoom * factor);
  }, {passive: false});
  canvas.addEventListener("keydown", event => {
    if (controls.disabled) return;
    const directions = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    const direction = directions[event.key];
    if (!direction) return;
    event.preventDefault();
    const step = event.shiftKey ? 10 : 1;
    setCrop(crop.zoom, crop.x + step * direction[0], crop.y + step * direction[1]);
  });
}
window.addEventListener("blur", endGesture);
window.addEventListener("hashchange", endGesture);

saveButton.addEventListener("click", async () => {
  const version = loadVersion;
  saveButton.disabled = true;
  try {
    render();
    const jpg = await new Promise(resolve => cover.toBlob(resolve, "image/jpeg", .95));
    if (version !== loadVersion) return;
    if (!jpg) throw new Error("The JPG could not be saved. Try downloading it again.");
    const url = URL.createObjectURL(jpg);
    const link = document.createElement("a");
    link.href = url;
    link.download = (filename.replace(/\.[^.]+$/, "") || "reel") + "-profile-grid.jpg";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    showStatus("JPG ready for Metricool.");
  } catch (error) {
    if (version === loadVersion) showStatus(error.message, true);
  } finally {
    saveButton.disabled = false;
  }
});
