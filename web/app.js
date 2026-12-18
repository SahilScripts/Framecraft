const icons = {
  aperture: '<circle cx="12" cy="12" r="9"/><path d="m14 3-3 6 3 5h7M5 6l4 6-3 6m-3-5h7l3 7m3-.5-3-6 4-6m3 1h-8"/>',
  home: '<path d="m3 10 9-7 9 7M5 9v11h14V9M10 20v-6h4v6"/>',
  monitor: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/>',
  download: '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
  upload: '<path d="M12 16V4m-5 5 5-5 5 5M4 17v4h16v-4"/>',
  eraser: '<path d="M7 20 3 16a2 2 0 0 1 0-3l9-9a2 2 0 0 1 3 0l5 5a2 2 0 0 1 0 3l-8 8H7Zm0-11 8 8M12 20h9"/>',
  type: '<path d="M3 19 9 5l6 14M5 15h8m3 4v-6a2.5 2.5 0 0 1 5 0v6m-5-3h5"/>',
  instagram: '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><path d="M17.6 6.4h.01"/>',
  film: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 3v18M17 3v18M3 8h4m-4 8h4m10-8h4m-4 8h4"/>',
  compare: '<path d="m9 7-5 5 5 5m6-10 5 5-5 5"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="9" cy="8" r="1.5"/><path d="m4 18 5-5 3 3 4-5 5 6"/>',
  scan: '<path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5m3-3h10"/>',
  link: '<path d="m10 13 4-4m-6 7-2 2a3 3 0 0 1-4-4l5-5a3 3 0 0 1 4 0m2 6a3 3 0 0 0 4 0l5-5a3 3 0 0 0-4-4l-2 2"/>',
};
const $ = id => document.getElementById(id);
const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]}</svg>`;
document.querySelectorAll("[data-icon]").forEach(node => { node.innerHTML = icon(node.dataset.icon); });

async function request(path, data) {
  const response = await fetch(path, {
    ...(data && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }),
  });
  if (!response.ok) {
    throw new Error((await response.json().catch(() => null))?.error || "The server could not finish this request.");
  }
  return response.headers.get("Content-Type") === "image/png" ? response.blob() : response.json();
}

function report(id, message, error = false) {
  $(id).textContent = message;
  $(id).classList.toggle("error", error);
}

function showRoute() {
  const next = location.hash.slice(1);
  const route = next === "instagram" ? "downloader" : next;
  const view = ["downloader", "erase", "video", "redesign", "gallery", "profile-grid"].includes(route) ? route : "studio";
  $("studio").hidden = view !== "studio";
  $("downloader").hidden = view !== "downloader";
  $("gallery").hidden = view !== "gallery";
  $("profile-grid").hidden = view !== "profile-grid";
  $("image-tool").hidden = view !== "redesign";
  $("erase-workspace").hidden = view !== "erase";
  $("video-workspace").hidden = view !== "video";
  document.querySelectorAll("[data-view]").forEach(link => {
    if (link.dataset.view === view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (!($("image-tool").hidden)) openEditor(view);
}
window.addEventListener("hashchange", showRoute);
document.querySelector(".skip").addEventListener("click", event => {
  event.preventDefault();
  $("main").focus();
  $("main").scrollIntoView();
});

function updateDownloadActions() {
  const facebook = /^(?:https?:\/\/)?(?:(?:www|m|web)\.)?(?:facebook\.com|fb\.watch)(?:\/|$)/i.test($("download-url").value.trim());
  $("fetch-media").value = facebook ? "thumbnail" : "media";
  $("fetch-label").textContent = facebook ? "Fetch thumbnail" : "Fetch media";
  $("fetch-thumbnail").hidden = facebook;
}
$("download-url").addEventListener("input", updateDownloadActions);
$("paste-link").addEventListener("click", async () => {
  try {
    $("download-url").value = await navigator.clipboard.readText();
    updateDownloadActions();
    $("download-url").focus();
  } catch {
    $("download-url").focus();
    report("download-message", "Use your keyboard’s paste shortcut to insert the link.");
  }
});
$("download-form").addEventListener("submit", async event => {
  event.preventDefault();
  const results = $("media-results");
  if ($("fetch-media").disabled) return;
  const kind = event.submitter?.value || $("fetch-media").value;
  results.replaceChildren();
  results.hidden = true;
  const controls = [$("fetch-media"), $("fetch-thumbnail"), $("download-url"), $("paste-link")];
  controls.forEach(control => { control.disabled = true; });
  report("download-message", kind === "thumbnail" ? "Finding the published thumbnail…" : "Preparing the media download…");
  try {
    const payload = { url: $("download-url").value.trim(), kind };
    const { items, partial, archive } = await request("/api/download", payload);
    if (archive) {
      const all = document.createElement("a");
      all.className="secondary";all.href=archive;all.download="instagram-carousel.zip";
      all.textContent="Save all "+items.length+" files (.zip)";
      results.append(all);
    }
    items.forEach((item, index) => {
      const line = document.createElement("div");
      line.className = "media-item";
      const info = document.createElement("div");
      info.innerHTML = "<strong></strong><small></small>";
      const label = kind === "thumbnail" ? "Thumbnail" : (item.type.startsWith("video") ? "Video" : "Photo");
      info.firstElementChild.textContent = items.length > 1 ? `${label} ${index + 1}` : label;
      const details = [item.width && `${item.width} × ${item.height}`, `${(item.size / 1048576).toFixed(2)} MB`, item.name.split(".").pop().toUpperCase()];
      info.lastElementChild.textContent = details.filter(Boolean).join(" · ");
      const link = document.createElement("a");
      link.href = item.url;
      link.download = item.name;
      link.innerHTML = `${icon("download")} ${kind === "thumbnail" ? "Save thumbnail" : "Save"}`;
      if (kind === "thumbnail") {
        const preview = document.createElement("img");
        preview.className = "thumbnail-preview";
        preview.alt = "Published thumbnail";
        preview.src = item.url;
        line.append(preview);
      }
      line.append(info, link);
      results.append(line);
    });
    results.hidden = false;
    report("download-message", partial
      ? `${items.length} available ${items.length === 1 ? "file" : "files"}. Some carousel slides may be unavailable.`
      : `${items.length} ${items.length === 1 ? "file" : "files"} ready to save.`);
  } catch (error) {
    report("download-message", error.message, true);
  } finally {
    controls.forEach(control => { control.disabled = false; });
  }
});

function freshState() {
  return { source: null, sourceData: "", name: "", regions: [], strokes: [], current: null,
    mode: "box", preview: "source", output: null, busy: false, padding: 5, brushSize: 24,
    language: "eng", grouping: "line", engine: "local", gesture: null, message: "", error: false, customFont: null,
    automatic: false, target: "Hindi", translation: null, originalBytes: null, translatedPNG: null };
}
const drafts = { erase: freshState(), redesign: freshState() };
drafts.redesign.grouping = "headline";
drafts.redesign.automatic = true;
let activeView = "erase";
let state = drafts.erase;
const imageCanvas = $("image-canvas");
const overlay = $("overlay");
const canvasContext = imageCanvas.getContext("2d");
const overlayContext = overlay.getContext("2d");
const editorInfo = {
  erase: ["Text Remover", "Remove selected letters, outlines, or shadows and restore the background.", "eraser", "Remove text"],
  redesign: ["Thumbnail Redesigner", "Fit a translated headline to the original artwork, or replace individual words and lines.", "type", "Redesign thumbnail"],
};
const families = {
  auto: '"Noto Sans Devanagari", "Kohinoor Devanagari", system-ui, sans-serif',
  sans: '"Arial", "Kohinoor Devanagari", system-ui, sans-serif',
  condensed: '"Impact", "Arial Narrow", "Kohinoor Devanagari", sans-serif',
  serif: '"Georgia", "Kohinoor Devanagari", serif',
};
const scriptFonts = [
  [/\p{Script=Arabic}/u, '"Noto Sans Arabic", "Geeza Pro", Arial'],
  [/\p{Script=Hebrew}/u, '"Noto Sans Hebrew", "Arial Hebrew", Arial'],
  [/\p{Script=Devanagari}/u, '"Noto Sans Devanagari", "Kohinoor Devanagari", "Devanagari Sangam MN"'],
  [/\p{Script=Tamil}/u, '"Noto Sans Tamil", "Tamil Sangam MN"'],
  [/\p{Script=Telugu}/u, '"Noto Sans Telugu", "Kohinoor Telugu"'],
  [/\p{Script=Bengali}/u, '"Noto Sans Bengali", "Kohinoor Bangla"'],
  [/\p{Script=Kannada}/u, '"Noto Sans Kannada", "Kannada Sangam MN"'],
  [/\p{Script=Malayalam}/u, '"Noto Sans Malayalam", "Malayalam Sangam MN"'],
  [/\p{Script=Gujarati}/u, '"Noto Sans Gujarati", "Kohinoor Gujarati"'],
  [/[\p{Script=Hiragana}\p{Script=Katakana}]/u, '"Hiragino Sans", "Noto Sans JP"'],
];
let serviceStatus = { cloud: false, ocr: true };

function openEditor(view) {
  activeView = view;
  state = drafts[view];
  const [title, subtitle, glyph, action] = editorInfo[view];
  $("editor-title").textContent = title;
  const dot = document.createElement("span");
  dot.textContent = ".";
  $("editor-title").append(dot);
  $("editor-subtitle").textContent = subtitle;
  $("inspector-icon").innerHTML = icon(glyph);
  $("inspector-title").textContent = view === "erase" ? "Text selections" : "Text layers";
  $("apply").textContent = action;
  $("image-file").value = "";
  $("ocr-language").value = state.language;
  $("grouping").value = state.grouping;
  $("padding").value = $("padding-value").value = state.padding;
  $("brush-size").value = $("brush-value").value = state.brushSize;
  $("engine").value = state.engine;
  renderControls();
  renderRegions();
  renderCanvas();
  updateEngine();
  report("editor-message", state.message, state.error);
}

function notify(draft, message, error = false) {
  draft.message = message;
  draft.error = error;
  if (draft === state) report("editor-message", message, error);
}

function renderTranslation() {
  const auto = state.automatic;
  $("image-tool").toggleAttribute("data-automatic", auto);
  $("image-tool").toggleAttribute("data-hindi", state.target === "Hindi");
  $("inspector-title").textContent = auto ? "Translate headline" : "Text layers";
  $("translation-mode").setAttribute("aria-pressed", String(auto));
  $("manual-mode").setAttribute("aria-pressed", String(!auto));
  for (const id of ["translation-mode", "manual-mode", "target-language", "cover-fetch", "cover-url"]) $(id).disabled = state.busy;
  $("target-language").value = state.target;
  $("target-label").hidden = !auto && state.grouping !== "headline";
  $("translation-controls").hidden = !auto;
  $("translation-controls").disabled = state.busy;
  $("editor-controls").hidden = auto;
  $("translate").disabled = !state.source || !serviceStatus.redesign_model;
  $("translate").textContent = `${state.translation ? "Retranslate" : "Translate"} to ${state.target}`;
  $("refit").hidden = !state.translation;
  const face = state.target === "Hindi" ? "Vesper Libre Heavy" : "Noto Sans";
  $("translation-model").textContent = serviceStatus.redesign_model ? `Vertex AI · ${serviceStatus.redesign_model} · ${face}`
    : "Vertex AI is not configured. Choose Manual to work locally.";
  if (auto) $("canvas-hint").textContent = state.output ? "Compare the original and translated headline." : "Choose a language to translate the English headline.";
}

function editTranslation() {
  const container = $("translation-lines");
  container.replaceChildren();
  for (const block of state.translation?.blocks || []) {
    const label = document.createElement("label");
    label.textContent = block.source;
    const text = document.createElement("textarea");
    text.lang = { Hindi: "hi", Marathi: "mr", Tamil: "ta", Telugu: "te", Kannada: "kn", Malayalam: "ml", Bengali: "bn" }[state.target];
    text.rows = Math.max(2, block.lines.length);
    text.value = block.lines.map(line => line.text).join("\n");
    const styles = block.lines;
    text.oninput = () => {
      block.lines = text.value.split("\n").map((value, index) => ({ ...styles[Math.min(index, styles.length - 1)], text: value }));
    };
    label.append(text);
    const placement = block.placement;
    text.style.textAlign = placement.align;
    const heading = document.createElement("div");
    heading.className = "region-head";
    const title = document.createElement("h3");
    title.textContent = "Layout · px";
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "text-button";
    reset.textContent = "Match English";
    reset.title = "Restore the original margins, alignment and spacing without changing the translation";
    reset.onclick = () => {
      block.placement = { ...block.reference };
      editTranslation();
      invalidate();
      translateHeadline(true);
    };
    heading.append(title, reset);
    const controls = document.createElement("div");
    controls.className = "region-style";
    controls.append(makeSelect("Alignment", { left: "Left", center: "Center", right: "Right" }, placement.align, value => {
      placement.align = value;
      text.style.textAlign = value;
    }));
    const { width, height } = state.source;
    for (const [key, name, max] of [["top", "Top margin", height - 1], ["left", "Left margin", width - 1],
      ["right", "Right margin", width - 1], ["lineGap", "Line gap", height], ["wordGap", "Word gap", width],
      ["height", "Max height", height]]) {
      const field = document.createElement("label");
      const input = document.createElement("input");
      Object.assign(input, { type: "number", name: key, min: key === "height" ? 1 : 0, max, step: 1,
        required: key !== "wordGap", value: placement[key] ?? "", placeholder: key === "wordGap" ? "Font default" : "" });
      input.oninput = () => { placement[key] = input.value === "" ? null : input.valueAsNumber; };
      field.append(name, input);
      controls.append(field);
    }
    const hint = document.createElement("p");
    hint.className = "engine-hint";
    hint.textContent = "Margins start at the image edges. Leave word gap blank for the font’s own spacing.";
    container.append(label, heading, controls, hint);
  }
}

$("translation-lines").addEventListener("input", () => {
  invalidate();
  notify(state, "Apply edits locally to update the preview.");
});

function changeMode(automatic) {
  if (state.busy || state.automatic === automatic) return;
  state.automatic = automatic;
  state.gesture = null;
  invalidate();
  notify(state, "");
  refresh();
}
$("translation-mode").onclick = () => changeMode(true);
$("manual-mode").onclick = () => changeMode(false);
$("target-language").onchange = event => {
  state.target = event.target.value;
  state.translation = null;
  editTranslation();
  invalidate();
  notify(state, "");
};

async function translateHeadline(local) {
  const draft = state;
  if (draft.busy || !draft.source || (local && !draft.translation)) return;
  if (local) {
    for (const input of $("translation-lines").querySelectorAll("input")) {
      if (!input.reportValidity()) return;
    }
    for (const { placement: p } of draft.translation.blocks) {
      if (p.left + p.right >= draft.source.width || p.top + p.height > draft.source.height) {
        notify(draft, "Keep the margins and maximum height within the image.", true);
        return;
      }
    }
  }
  draft.busy = true;
  renderControls();
  notify(draft, local ? "Fitting your changes locally…" : `Translating to ${draft.target} and reviewing the draft with Vertex AI…`);
  let bitmap;
  try {
    const payload = { image: draft.originalBytes || draft.sourceData, language: draft.target };
    if (local) payload.layout = draft.translation;
    const result = await request("/api/redesign/translate", payload);
    const bytes = Uint8Array.from(atob(result.image), char => char.charCodeAt(0));
    const png = new Blob([bytes], { type: "image/png" });
    bitmap = await makeImage(png);
    draft.output = imageFromUpload(bitmap);
    draft.translatedPNG = png;
    draft.translation = result.layout;
    draft.preview = "result";
    editTranslation();
    const message = local ? "Updated locally." : "Draft ready.";
    notify(draft, `${message} ${result.warnings.join(" ") || "Check the wording and artwork before downloading."}`);
  } catch (error) {
    notify(draft, error.message, true);
  } finally {
    bitmap?.close();
    draft.busy = false;
    refresh();
  }
}
$("translate").onclick = () => translateHeadline(false);
$("refit").onclick = () => translateHeadline(true);

function renderControls() {
  const available = !!state.source;
  const result = !!state.output;
  $("empty-canvas").hidden = available;
  $("stage").hidden = !available;
  $("canvas-controls").hidden = !available;
  $("editor-controls").disabled = !available || state.busy;
  $("detect").disabled = !(serviceStatus.ocr || (state.grouping === "headline" && serviceStatus.headline_ocr));
  $("export").disabled = !result || state.busy;
  $("show-result").disabled = !result;
  $("show-result").setAttribute("aria-pressed", String(state.preview === "result"));
  $("show-source").setAttribute("aria-pressed", String(state.preview === "source"));
  $("undo-brush").disabled = !state.strokes.length;
  $("clear").disabled = !state.regions.length && !state.strokes.length;
  $("dimensions").textContent = available ? `${state.source.width} × ${state.source.height}` : "";
  $("upload-label").textContent = available ? "Replace image" : "Upload image";
  const headline = activeView === "redesign" && state.grouping === "headline";
  $("channel-examples").hidden = !headline && !state.automatic;
  $("channel-example").disabled = state.busy;
  $("channel-hint").hidden = !headline;
  $("font-button").hidden = activeView !== "redesign" || headline;
  for (const node of [$("engine"),$("engine-hint"),document.querySelector('label[for="engine"]'),
    $("image-tool").querySelector(".mask-settings"),$("image-tool").querySelector(".selection-tools"),$("undo-brush")]) node.hidden=headline;
  $("font-label").textContent = state.customFont?.label || "Import a matching font";
  $("image-file").disabled = state.busy;
  $("load-sample").disabled = state.busy;
  $("canvas-hint").textContent = state.preview === "result" ? "Switch to Original to revise selections."
    : ({ box: "Drag over the text to draw a box.", brush: "Paint directly over lettering and shadows.", protect: "Paint over details to protect them." })[state.mode];
  document.querySelectorAll("[data-tool]").forEach(button => button.setAttribute("aria-pressed", String(state.mode === button.dataset.tool)));
  renderTranslation();
}

function makeCanvas(width, height) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  return canvas;
}

function renderCanvas() {
  if (!state.source) return;
  const { width, height } = state.source;
  for (const canvas of [imageCanvas, overlay]) {
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
  }
  $("stage").style.setProperty("--stage-width", `${Math.min(width, 620 * width / height)}px`);
  canvasContext.clearRect(0, 0, width, height);
  canvasContext.drawImage(state.preview === "result" && state.output ? state.output : state.source, 0, 0);
  renderOverlay();
}

function paintStroke(ctx, stroke, color) {
  const [first, ...rest] = stroke.points;
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineCap = ctx.lineJoin = "round";
  ctx.lineWidth = stroke.size;
  ctx.beginPath();
  ctx.arc(first.x, first.y, stroke.size / 2, 0, Math.PI * 2);
  ctx.fill();
  if (!rest.length) return;
  ctx.beginPath();
  ctx.moveTo(first.x, first.y);
  rest.forEach(point => ctx.lineTo(point.x, point.y));
  ctx.stroke();
}

function renderOverlay() {
  const ctx = overlayContext;
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  if (state.automatic || !state.source || state.preview !== "source") return;
  const scale = Math.max(1, overlay.width / 640);
  const marker = state.gesture?.box;
  [...state.regions, ...(marker ? [marker] : [])].forEach(region => {
    const selected = region.id === state.current || region === marker;
    ctx.fillStyle = selected ? "#e6af5148" : "#f2c04730";
    ctx.strokeStyle = selected ? "#fff4bf" : "#f2bc5a";
    ctx.lineWidth = (selected ? 2 : 1.4) * scale;
    ctx.setLineDash(selected ? [] : [5 * scale, 3 * scale]);
    ctx.fillRect(region.x, region.y, region.w, region.h);
    ctx.strokeRect(region.x, region.y, region.w, region.h);
  });
  ctx.setLineDash([]);
  [...state.strokes, ...(state.gesture?.stroke ? [state.gesture.stroke] : [])].forEach(stroke => {
    paintStroke(ctx, stroke, stroke.protect ? "#64cb99a6" : "#ee963b9a");
  });
}

function renderRegions() {
  const container = $("regions");
  container.replaceChildren();
  $("region-empty").hidden = !!state.regions.length;
  const redesign = activeView === "redesign";
  const headline = redesign && state.grouping === "headline";
  state.regions.forEach((region, index) => {
    const item = document.createElement("div");
    item.className = "region";
    item.classList.toggle("active", state.current === region.id);
    const header = document.createElement("div");
    header.className = "region-row";
    const select = document.createElement("button");
    select.type = "button";
    select.className = "region-name";
    select.textContent = region.text || `Region ${index + 1}`;
    select.title = select.textContent;
    select.addEventListener("click", () => {
      state.current = region.id;
      if (state.preview === "result") setPreview("source");
      [...container.children].forEach((node, i) => node.classList.toggle("active", i === index));
      renderOverlay();
    });
    const remove = document.createElement("button");
    remove.className = "region-remove";
    remove.type = "button";
    remove.setAttribute("aria-label", `Delete region ${index + 1}`);
    remove.textContent = "×";
    remove.addEventListener("click", () => {
      state.regions = state.regions.filter(candidate => candidate !== region);
      invalidate();
      refresh();
    });
    header.append(select, remove);
    item.append(header);

    let words, alignment;
    if (redesign) {
      words = document.createElement(headline ? "textarea" : "input");
      if (headline) words.style.textAlign = region.align;
      words.placeholder = "Replacement text";
      words.dir = "auto";
      words.value = region.replacement;
      words.maxLength = headline ? 300 : 200;
      words.setAttribute("aria-label", `Replacement text for ${select.textContent}`);
      words.addEventListener("focus", () => select.click());
      words.addEventListener("input", () => { region.replacement = words.value; invalidate(); });
      item.append(words);
      if (headline) {
        const emphasis = makeField("Accent phrase (optional)", "text", region.emphasis || "", value => {
          region.emphasis = value; invalidate();
        });
        item.append(emphasis);
      }
    }

    const detail = document.createElement("details");
    const caption = document.createElement("summary");
    caption.textContent = redesign ? "Position and type" : "Position and size";
    detail.append(caption);
    const geometry = document.createElement("div");
    geometry.className = "region-style region-number";
    for (const [key, label] of Object.entries({ x: "X", y: "Y", w: "W", h: "H" })) {
      const field = makeField(label, "number", region[key], value => {
        const { width, height } = state.source;
        const limits = { x: width - region.w, y: height - region.h, w: width - region.x, h: height - region.y };
        region[key] = Math.max(key === "x" || key === "y" ? 0 : 1, Math.min(limits[key], Number(value) || 0));
        if (headline && !region.customAlign && (key === "x" || key === "w")) {
          region.align = headlineAlignment(region.x, region.w, width);
          words.style.textAlign = region.align;
          alignment.querySelector("select").value = region.align;
        }
        invalidate();
        renderOverlay();
        return region[key];
      });
      geometry.append(field);
    }
    detail.append(geometry);
    const stencil = document.createElement("div");
    stencil.className = "region-style";
    stencil.append(
      makeSelect("Mask", { box: "Whole box", ink: "Match ink color" }, region.maskKind, value => {
        region.maskKind = value;
        invalidate();
      }),
      makeField("Original ink color", "color", region.inkColor, value => {
        region.inkColor = value;
        invalidate();
      }),
    );
    if (!headline) detail.append(stencil);
    if (headline) {
      alignment = makeSelect("Alignment", { left: "Left", center: "Center", right: "Right" }, region.align, value => {
        region.align = value;
        region.customAlign = true;
        words.style.textAlign = value;
        invalidate();
      });
      detail.append(alignment);
      const pick=makeSelect("Headline colours",{source:"Sample from original",manual:"Choose colours"},region.mainColor?"manual":"source",value=>{
        region.mainColor=value==="manual"?(region.mainColor||region.color):null;
        region.accentColor=value==="manual"?(region.accentColor||"#ffc74d"):null;
        invalidate();renderRegions();
      });
      detail.append(pick);
      if (region.mainColor) detail.append(
        makeField("Main colour","color",region.mainColor,value=>{region.mainColor=value;invalidate();}),
        makeField("Accent colour","color",region.accentColor,value=>{region.accentColor=value;invalidate();})
      );
    } else if (redesign) {
      const type = document.createElement("div");
      type.className = "region-style";
      const fonts = { auto: "Auto · Bold", sans: "Sans", condensed: "Condensed", serif: "Serif" };
      if (state.customFont) fonts.custom = state.customFont.label;
      type.append(
        makeField("Text color", "color", region.color, value => { region.color = value; invalidate(); }),
        makeField("Outline color", "color", region.outline, value => { region.outline = value; invalidate(); }),
        makeSelect("Font", fonts, region.font, value => { region.font = value; invalidate(); }),
        makeSelect("Alignment", { left: "Left", center: "Center", right: "Right" }, region.align, value => { region.align = value; invalidate(); }),
        makeField("Outline width", "number", region.stroke, value => {
          region.stroke = Math.max(0, Math.min(25, Number(value) || 0));
          invalidate();
          return region.stroke;
        }),
        makeField("Rotation °", "number", region.angle, value => {
          region.angle = Math.max(-180, Math.min(180, Number(value) || 0));
          invalidate();
          return region.angle;
        }),
      );
      detail.append(type);
    }
    item.append(detail);
    container.append(item);
  });
}

function makeField(name, type, value, change) {
  const label = document.createElement("label");
  label.textContent = name;
  const input = document.createElement("input");
  input.type = type;
  input.value = value;
  input.addEventListener(type === "color" ? "input" : "change", () => {
    const updated = change(input.value);
    if (updated !== undefined) input.value = updated;
  });
  label.append(input);
  return label;
}
function makeSelect(name, options, value, change) {
  const label = document.createElement("label");
  label.textContent = name;
  const select = document.createElement("select");
  Object.entries(options).forEach(([key, text]) => select.add(new Option(text, key)));
  select.value = value;
  select.addEventListener("change", () => change(select.value));
  label.append(select);
  return label;
}

function makeRegion(data, draft = state) {
  const { width, height } = draft.source;
  const x = Math.max(0, Math.min(width - 1, Math.round(data.x)));
  const y = Math.max(0, Math.min(height - 1, Math.round(data.y)));
  const w = Math.min(width - x, Math.max(1, Math.round(data.w)));
  const h = Math.min(height - y, Math.max(1, Math.round(data.h)));
  const ctx = draft.source.getContext("2d");
  const sample = ctx.getImageData(x, y, w, h).data;
  const bins = new Map();
  for (let i = 0; i < sample.length; i += 4 * Math.max(1, Math.floor(w * h / 3000))) {
    if (sample[i + 3] < 180) continue;
    const key = ((sample[i] >> 5) << 6) + ((sample[i + 1] >> 5) << 3) + (sample[i + 2] >> 5);
    const bin = bins.get(key) || [0, 0, 0, 0];
    bin[0]++;
    bin[1] += sample[i];
    bin[2] += sample[i + 1];
    bin[3] += sample[i + 2];
    bins.set(key, bin);
  }
  const colors = [...bins.values()].sort((a, b) => b[0] - a[0]);
  const mean = bin => bin.slice(1).map(channel => Math.round(channel / bin[0]));
  const base = colors.length ? mean(colors[0]) : [0, 0, 0];
  const contrast = colors.find((bin, index) => index > 0 && bin[0] >= colors[0][0] * .15
    && mean(bin).reduce((sum, channel, i) => sum + Math.abs(channel - base[i]), 0) > 230);
  const bright = base.reduce((sum, channel) => sum + channel, 0) > 400;
  const color = contrast ? "#" + mean(contrast).map(channel => channel.toString(16).padStart(2, "0")).join("") : bright ? "#20201d" : "#fff4cf";
  return { id: crypto.randomUUID(), x, y, w, h, text: data.text || "", replacement: "", color,
    inkColor: color, maskKind: "box", outline: bright ? "#f5eacf" : "#201d18", stroke: 0,
    font: "auto", align: data.align || (draft.grouping === "headline" ? headlineAlignment(x, w, width) : "left"), angle: 0 };
}

function headlineAlignment(x, w, width) {
  const center = (x + w / 2) / width;
  return center < .44 ? "left" : center > .56 ? "right" : "center";
}

function refresh() {
  renderControls();
  renderRegions();
  renderCanvas();
}

function invalidate() {
  const wasResult = state.preview === "result";
  state.output = null;
  state.translatedPNG = null;
  state.preview = "source";
  if (state.message && !state.error) notify(state, "");
  renderControls();
  if (wasResult) renderCanvas();
}

function setPreview(mode) {
  state.preview = mode;
  renderControls();
  renderCanvas();
}
$("show-source").addEventListener("click", () => setPreview("source"));
$("show-result").addEventListener("click", () => setPreview("result"));

function makeImage(blob) {
  return createImageBitmap(blob);
}

function imageFromUpload(bitmap) {
  if (bitmap.width * bitmap.height > 24_000_000 || Math.max(bitmap.width, bitmap.height) > 8192) {
    throw new Error("Choose an image below 24 megapixels and 8192 pixels per side.");
  }
  const source = makeCanvas(bitmap.width, bitmap.height);
  source.getContext("2d", { willReadFrequently: true }).drawImage(bitmap, 0, 0);
  return source;
}

function dataPng(canvas) {
  return canvas.toDataURL("image/png").split(",")[1];
}

function assignImage(draft, canvas, filename, boxes = []) {
  const options = { automatic: draft.automatic, target: draft.target, language: draft.language, grouping: draft.grouping, engine: draft.engine, customFont: draft.customFont };
  Object.assign(draft, freshState(), options, { source: canvas, name: filename, sourceData: dataPng(canvas) });
  draft.regions = boxes.map(box => Object.assign(makeRegion(box, draft), box.style || {}));
  draft.current = draft.regions[0]?.id || null;
  $("cover-url").value = "";
  editTranslation();
}

function originalData(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

$("cover-form").onsubmit = async event => {
  event.preventDefault();
  const draft = state;
  if (draft.busy) return;
  const url = $("cover-url").value.trim();
  if (!/^(?:https?:\/\/)?(?:(?:www|m|music)\.)?(?:youtu\.be|youtube\.com)\//i.test(url)) {
    notify(draft, "Paste a link to a YouTube video or Short.", true);
    return;
  }
  draft.busy = true;
  renderControls();
  notify(draft, "Loading the YouTube thumbnail…");
  try {
    const { items } = await request("/api/download", { url, kind: "thumbnail" });
    const response = await fetch(items[0].url);
    if (!response.ok) throw new Error("Thumbnail unavailable. Try uploading the image instead.");
    const file = new File([await response.blob()], items[0].name);
    draft.busy = false;
    await handleFile(file);
    if (!draft.error) $("cover-url").value = url;
  } catch (error) {
    notify(draft, error.message, true);
  } finally {
    draft.busy = false;
    renderControls();
  }
};

async function handleFile(file) {
  if (!file || state.busy) return;
  if (!/\.(jpe?g|png|webp)$/i.test(file.name) || file.size > 30 * 1024 * 1024) {
    notify(state, "Choose a PNG, JPEG or WebP under 30 MB.", true);
    return;
  }
  const draft = state;
  draft.busy = true;
  renderControls();
  let bitmap;
  try {
    bitmap = await makeImage(file);
    const canvas = imageFromUpload(bitmap);
    const original = await originalData(file);
    assignImage(draft, canvas, file.name);
    draft.originalBytes = original;
    notify(draft, draft.automatic ? "Image ready. Choose a language and translate." : "Image ready. Detect text or mark the exact area you want to edit.");
  } catch (error) {
    notify(draft, error.message || "This image could not be opened.", true);
  } finally {
    bitmap?.close();
    draft.busy = false;
    if (draft === state) refresh();
  }
}

$("image-file").addEventListener("change", event => {
  const file = event.target.files[0];
  event.target.value = "";
  handleFile(file);
});
$("choose-image").addEventListener("click", () => $("image-file").click());
$("font-file").addEventListener("change", async event => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file || state.busy) return;
  const draft = state;
  if (!/\.(ttf|otf|woff2?)$/i.test(file.name) || file.size > 18 * 1024 * 1024) {
    notify(draft, "Choose a TTF, OTF, WOFF, or WOFF2 font under 18 MB.", true);
    return;
  }
  try {
    draft.busy = true;
    renderControls();
    const family = "Framecraft_" + crypto.randomUUID().replaceAll("-", "");
    const face = await new FontFace(family, await file.arrayBuffer(), { weight: "900" }).load();
    document.fonts.add(face);
    if (draft.customFont) document.fonts.delete(draft.customFont.face);
    draft.customFont = { face, family, label: file.name.replace(/\.[^.]+$/, "") };
    const selected = draft.regions.find(region => region.id === draft.current);
    if (selected) selected.font = "custom";
    draft.output = null;
    draft.preview = "source";
    notify(draft, "Font imported. Choose it under Position and type for each region.");
  } catch {
    notify(draft, "This font could not be loaded.", true);
  } finally {
    draft.busy = false;
    if (draft === state) refresh();
  }
});
const dropZone = $("drop-zone");
dropZone.addEventListener("dragover", event => { event.preventDefault(); dropZone.classList.add("dragging"); });
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragging"));
dropZone.addEventListener("drop", event => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
  handleFile(event.dataTransfer.files[0]);
});
$("load-sample").addEventListener("click", async () => {
  const draft = state;
  const redesign = activeView === "redesign";
  draft.busy = true;
  renderControls();
  let bitmap;
  try {
    if (redesign && (draft.automatic || draft.grouping === "headline")) {
      const slug = $("channel-example").value;
      const [source,brief]=await Promise.all([fetch("/demos/"+slug+"/english.png"),request("/demos/"+slug+"/brief.json")]);
      if (!source.ok) throw Error("Could not load the example image.");
      bitmap=await makeImage(await source.blob());
      const r=brief.region;
      assignImage(draft,imageFromUpload(bitmap),slug+"-example.png",[{...r,text:"Headline",style:r}]);
      draft.target = { hindi: "Hindi", tamil: "Tamil", bangla: "Bengali", malayalam: "Malayalam" }[slug];
      notify(draft, draft.automatic ? "Example ready. Translate now or switch to Manual for the sample wording." : "The example translation is ready. Edit it or choose Redesign thumbnail.");
      return;
    }
    const path = redesign ? "/assets/sample-alpine.webp" : "/assets/sample-paper.webp";
    const response = await fetch(path);
    if (!response.ok) throw new Error("The sample could not be loaded.");
    bitmap = await makeImage(await response.blob());
    const canvas = imageFromUpload(bitmap);
    const context = canvas.getContext("2d");
    const labels = redesign ? ["HIGH", "ALTITUDE"] : ["FIELD NOTES"];
    const boxes = labels.map((label, i) => {
      const x = redesign ? 52 : 110;
      const y = redesign ? 150 + i * 89 : 225;
      context.font = '900 78px system-ui';
      context.textBaseline = "top";
      const measure = context.measureText(label);
      context.fillStyle = redesign ? (i === 0 ? "#fff1d2" : "#ffca73") : "#36220f";
      context.fillText(label, x, y);
      return { x: x - measure.actualBoundingBoxLeft, y: y - measure.actualBoundingBoxAscent,
        w: measure.actualBoundingBoxLeft + measure.actualBoundingBoxRight,
        h: measure.actualBoundingBoxAscent + measure.actualBoundingBoxDescent, text: label,
        style: { color: context.fillStyle, inkColor: context.fillStyle, maskKind: "ink",
          replacement: redesign ? ["ऊँची", "उड़ान"][i] : "" } };
    });
    assignImage(draft, canvas, redesign ? "high-altitude.webp" : "field-notes.webp", boxes);
    notify(draft, redesign ? "Sample replacements are filled in. Edit them or click Redesign thumbnail." : "The sample text is selected. Click Remove text to see the result.");
  } catch (error) {
    notify(draft, error.message, true);
  } finally {
    bitmap?.close();
    draft.busy = false;
    if (draft === state) refresh();
  }
});

$("ocr-language").addEventListener("input", event => { state.language = event.target.value; });
$("grouping").addEventListener("change", event => {
  state.grouping = event.target.value;
  if (state.grouping === "headline") state.mode="box";
  invalidate();refresh();
});
$("detect").addEventListener("click", async () => {
  const draft = state;
  try {
    draft.busy = true;
    renderControls();
    notify(draft, "Detecting text…");
    const { regions } = await request("/api/detect", { image: draft.sourceData, language: draft.language.trim(), grouping: draft.grouping });
    if (regions.length) {
      const prior = draft.regions;
      // Preserve manual selections and customized layers across repeated detection.
      for (const item of regions) {
        const duplicate = prior.some(region => {
          const w = Math.max(0, Math.min(region.x + region.w, item.x + item.w) - Math.max(region.x, item.x));
          const h = Math.max(0, Math.min(region.y + region.h, item.y + item.h) - Math.max(region.y, item.y));
          return w * h / (region.w * region.h + item.w * item.h - w * h) > .6;
        });
        if (!duplicate) prior.push(makeRegion(item, draft));
      }
      draft.current = prior[0]?.id || null;
      draft.output = null;
      draft.preview = "source";
    }
    notify(draft, regions.length ? `Found ${regions.length} text ${regions.length === 1 ? "region" : "regions"}. Review selections before applying.`
      : "No text detected. Draw a box or use the brush.");
  } catch (error) {
    notify(draft, error.message, true);
  } finally {
    draft.busy = false;
    if (draft === state) refresh();
  }
});

$("padding").addEventListener("input", event => {
  state.padding = Number(event.target.value);
  $("padding-value").value = state.padding;
  invalidate();
});
$("brush-size").addEventListener("input", event => {
  state.brushSize = Number(event.target.value);
  $("brush-value").value = state.brushSize;
});
$("clear").addEventListener("click", () => {
  state.regions = [];
  state.strokes = [];
  state.current = null;
  invalidate();
  refresh();
});
$("undo-brush").addEventListener("click", () => {
  state.strokes.pop();
  invalidate();
  renderOverlay();
});
const addBox = document.createElement("button");
addBox.type = "button";
addBox.id = "add-box";
addBox.className = "text-button";
addBox.textContent = "Add box";
addBox.addEventListener("click", () => {
  const { width, height } = state.source;
  const region = makeRegion({ x: .25 * width, y: .25 * height, w: .3 * width, h: .12 * height });
  state.regions.push(region);
  state.current = region.id;
  invalidate();
  refresh();
  const entry = $("regions").lastElementChild;
  entry.querySelector("details").open = true;
  (entry.querySelector("input") || entry.querySelector("summary")).focus();
});
$("clear").before(addBox);

document.querySelectorAll("[data-tool]").forEach(button => button.addEventListener("click", () => {
  state.mode = button.dataset.tool;
  setPreview("source");
}));

function coordinates(event) {
  const bounds = overlay.getBoundingClientRect();
  return { x: Math.max(0, Math.min(overlay.width, (event.clientX - bounds.left) * overlay.width / bounds.width)),
    y: Math.max(0, Math.min(overlay.height, (event.clientY - bounds.top) * overlay.height / bounds.height)) };
}
overlay.addEventListener("pointerdown", event => {
  if (state.automatic || state.busy || state.preview !== "source" || state.gesture || event.button !== 0) return;
  overlay.setPointerCapture(event.pointerId);
  const start = coordinates(event);
  state.gesture = { id: event.pointerId, start };
  if (state.mode !== "box") state.gesture.stroke = { size: state.brushSize, protect: state.mode === "protect", points: [start] };
  renderOverlay();
});
overlay.addEventListener("pointermove", event => {
  const gesture = state.gesture;
  if (gesture?.id !== event.pointerId) return;
  const point = coordinates(event);
  if (gesture.stroke) gesture.stroke.points.push(point);
  else gesture.box = { x: Math.min(gesture.start.x, point.x), y: Math.min(gesture.start.y, point.y),
    w: Math.abs(point.x - gesture.start.x), h: Math.abs(point.y - gesture.start.y) };
  renderOverlay();
});
overlay.addEventListener("pointerup", event => {
  const gesture = state.gesture;
  if (gesture?.id !== event.pointerId) return;
  state.gesture = null;
  if (gesture.stroke) {
    state.strokes.push(gesture.stroke);
    invalidate();
  } else if (gesture.box?.w >= 3 && gesture.box.h >= 3) {
    const region = makeRegion(gesture.box);
    state.regions.push(region);
    state.current = region.id;
    invalidate();
    renderRegions();
  } else {
    const point = coordinates(event);
    const hit = state.regions.findLast(r => r.x <= point.x && r.x + r.w >= point.x && r.y <= point.y && r.y + r.h >= point.y);
    if (hit) {
      state.current = hit.id;
      renderRegions();
    }
  }
  renderOverlay();
});
overlay.addEventListener("pointercancel", () => { state.gesture = null; renderOverlay(); });

function updateEngine() {
  $("cloud-option").disabled = !serviceStatus.cloud;
  $("cloud-option").textContent = serviceStatus.cloud ? "AI Restore · Detailed backgrounds" : "AI Restore · Setup required";
  const text = {
    local: "Keeps pixels outside your selection intact. Use tight marks around busy details.",
    smooth: "Use for softer fills on flatter backgrounds.",
    cloud: "Sends the selected area and nearby context to the configured OpenAI image model.",
  };
  $("engine-hint").textContent = text[state.engine];
}
$("engine").addEventListener("change", event => { state.engine = event.target.value; invalidate(); updateEngine(); });

function createMask(draft, regions) {
  const mask = makeCanvas(draft.source.width, draft.source.height);
  const ctx = mask.getContext("2d", { willReadFrequently: true });
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, mask.width, mask.height);
  ctx.fillStyle = "#fff";
  regions.forEach(region => {
    const gap = draft.padding;
    if (region.maskKind === "box") {
      ctx.fillRect(region.x - gap, region.y - gap, region.w + 2 * gap, region.h + 2 * gap);
      return;
    }
    const ink = region.inkColor.slice(1).match(/../g).map(hex => parseInt(hex, 16));
    const { x, y, w, h } = region;
    const source = draft.source.getContext("2d").getImageData(x, y, w, h).data;
    const inkCanvas = makeCanvas(w, h);
    const inkContext = inkCanvas.getContext("2d");
    const inkPixels = inkContext.createImageData(w, h);
    for (let i = 0; i < source.length; i += 4) {
      if (source[i + 3] > 10 && Math.hypot(source[i] - ink[0], source[i + 1] - ink[1], source[i + 2] - ink[2]) < 67) {
        inkPixels.data[i] = inkPixels.data[i + 1] = inkPixels.data[i + 2] = inkPixels.data[i + 3] = 255;
      }
    }
    inkContext.putImageData(inkPixels, 0, 0);
    const padding = Math.min(gap, 18);
    for (const [dx, dy] of [[0, 0], [0, -padding], [0, padding], [-padding, 0], [padding, 0]]) {
      ctx.drawImage(inkCanvas, x + dx, y + dy);
    }
    if (padding > 1) {
      // Fill the gaps between each offset and the original ink for a continuous border.
      ctx.save();
      ctx.filter = `drop-shadow(0 0 ${padding * .48}px white)`;
      ctx.drawImage(inkCanvas, x, y);
      ctx.restore();
    }
  });
  draft.strokes.forEach(stroke => paintStroke(ctx, stroke, stroke.protect ? "#000" : "#fff"));
  return mask;
}

function drawReplacement(ctx, region, customFont, target) {
  const text = region.replacement.trim();
  ctx.save();
  ctx.direction = /^[\s\p{P}]*[\u0590-\u08ff]/u.test(text) ? "rtl" : "ltr";
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  const native = target !== "Marathi" && /\p{Script=Devanagari}/u.test(text) ? '"Vesper Libre"' : scriptFonts.find(([script]) => script.test(text))?.[1];
  const fallback = native ? `${native}, ${families.auto}` : families.auto;
  const family = region.font === "custom" && customFont ? `"${customFont.family}", ${fallback}`
    : region.font === "auto" ? fallback : `${families[region.font]}, ${fallback}`;
  const font = size => `900 ${size}px ${family}`;
  const bounds = () => {
    const metrics = ctx.measureText(text);
    const left = metrics.actualBoundingBoxLeft;
    const width = left + metrics.actualBoundingBoxRight;
    const valid = width > metrics.width * .7 && width < metrics.width * 1.6;
    return { left: valid ? left : 0, width: valid ? width : metrics.width,
      height: metrics.actualBoundingBoxAscent + metrics.actualBoundingBoxDescent,
      ascent: metrics.actualBoundingBoxAscent };
  };
  ctx.font = font(100);
  const { width, height } = bounds();
  const gap = Math.min(region.stroke / 2, region.w * .2, region.h * .2);
  const angle = region.angle * Math.PI / 180;
  const sin = Math.abs(Math.sin(angle));
  const cos = Math.abs(Math.cos(angle));
  const ratio = Math.min((region.w - 2 * gap) / Math.max(1, width * cos + height * sin),
    (region.h - 2 * gap) / Math.max(1, height * cos + width * sin));
  ctx.font = font(Math.max(1, ratio * 100));
  const measured = bounds();
  const { width: actualWidth, height: actualHeight } = measured;
  const xOffset = region.angle ? (region.w - actualWidth) / 2
    : { left: gap, center: (region.w - actualWidth) / 2, right: region.w - actualWidth - gap }[region.align];
  const yOffset = (region.h - actualHeight) / 2;
  ctx.beginPath();
  ctx.rect(region.x, region.y, region.w, region.h);
  ctx.clip();
  ctx.translate(region.x + region.w / 2, region.y + region.h / 2);
  ctx.rotate(angle);
  const x = -region.w / 2 + xOffset + measured.left;
  const y = -region.h / 2 + yOffset + measured.ascent;
  if (region.stroke) {
    ctx.lineWidth = region.stroke;
    ctx.lineJoin = "round";
    ctx.strokeStyle = region.outline;
    ctx.strokeText(text, x, y);
  }
  ctx.fillStyle = region.color;
  ctx.fillText(text, x, y);
  ctx.restore();
}

$("apply").addEventListener("click", async () => {
  const draft = state;
  const redesign = activeView === "redesign";
  const regions = redesign ? draft.regions.filter(region => region.replacement.trim()) : draft.regions;
  if (redesign && !regions.length) {
    notify(draft, "Add replacement text in at least one region.", true);
    return;
  }
  if (!regions.length && !draft.strokes.length) {
    notify(draft, "Select text using OCR, a box, or the brush first.", true);
    return;
  }
  let bitmap;
  try {
    draft.busy = true;
    renderControls();
    notify(draft, draft.engine === "cloud" ? "Restoring the selected background with AI. This can take a few minutes." : "Restoring the selected background…");
    if (redesign && draft.grouping === "headline") {
      notify(draft,"Restoring the original lettering and fitting the translated headline…");
      const result=await request("/api/redesign/headline",{image:draft.sourceData,regions,language:draft.target});
      bitmap=await makeImage(result);
      draft.output=imageFromUpload(bitmap);
      draft.preview="result";
      notify(draft,`Result ready at ${bitmap.width} × ${bitmap.height}. Review the text and download the PNG.`);
      return;
    }
    const mask = createMask(draft, regions);
    // Whole-box regions: the server erases only the letters found inside each box.
    const boxes = regions.filter(region => region.maskKind === "box").map(region => ({
      x: region.x - draft.padding, y: region.y - draft.padding,
      w: region.w + 2 * draft.padding, h: region.h + 2 * draft.padding,
    }));
    const result = await request("/api/restore", { image: draft.sourceData, mask: dataPng(mask), engine: draft.engine, boxes });
    bitmap = await makeImage(result);
    const canvas = imageFromUpload(bitmap);
    if (redesign) {
      if (draft.target !== "Marathi" && regions.some(r => /\p{Script=Devanagari}/u.test(r.replacement))) {
        await document.fonts.load('900 100px "Vesper Libre"');
      }
      await document.fonts.ready;
      const context = canvas.getContext("2d");
      regions.forEach(region => drawReplacement(context, region, draft.customFont, draft.target));
    }
    draft.output = canvas;
    draft.preview = "result";
    notify(draft, `Result ready at ${canvas.width} × ${canvas.height}. Download the PNG or revise your selections.`);
  } catch (error) {
    notify(draft, error.message, true);
  } finally {
    bitmap?.close();
    draft.busy = false;
    if (draft === state) { renderControls(); renderCanvas(); }
  }
});
$("export").addEventListener("click", () => {
  const name = state.name.replace(/\.[^.]+$/, "");
  const suffix = state.automatic ? state.target.toLowerCase() : activeView === "erase" ? "clean" : "redesigned";
  function download(blob) {
    if (!blob) return;
    const href = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = `${name}-${suffix}.png`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }
  if (state.automatic) download(state.translatedPNG);
  else state.output?.toBlob(download, "image/png");
});

showRoute();
request("/api/status").then(status => {
  serviceStatus = status;
  renderControls();
  updateEngine();
}).catch(() => {});

const previewDesign = new URLSearchParams(location.search).get("design");
if (previewDesign && (previewDesign !== "dark" || new URLSearchParams(location.search).has("preview"))) import("/designs/studio.js").then(module => module.openPreview(previewDesign));
