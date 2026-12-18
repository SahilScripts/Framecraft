const el = name => document.getElementById("er-" + name);
const queue = [];
let current = null;
let tool = "box";
let aiTool = "auto";
let mode = "classic";
let aiReady = false;
let aiUnavailable = "Checking AI availability…";
let busy = false;
let gesture = null;
const preview = el("preview");
const context = preview.getContext("2d");

function canvas(w, h) {
  const layer = document.createElement("canvas");
  layer.width = w;
  layer.height = h;
  return layer;
}
function as64(blob) {
  return new Promise((resolve,reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}
function pngBlob(encoded) {
  const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
  return new Blob([bytes], {type:"image/png"});
}
let aiJobsReady = false;
async function sendImage(item, action, options, headers = {}) {
  return fetch("/api/erase/" + action, {
    method:"POST", headers:{"Content-Type":"application/json", ...headers},
    body:JSON.stringify({image:await as64(item.file), ...options}),
  });
}
async function api(item, action, options) {
  if (aiJobsReady && action === "render" && options.engine === "ai") return aiRender(item, options);
  const response = await sendImage(item, action, options);
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "The operation failed.");
  return data;
}
async function checkEdit(key) {
  try {
    const response = await fetch("/api/erase/job/" + key, {cache: "no-store"});
    return {status: response.status, data: await response.json()};
  } catch {
    return null;
  }
}
async function aiRender(item, options) {
  const key = item.aiJob || crypto.randomUUID().replaceAll("-", "");
  let reply = item.aiJob ? await checkEdit(key) : null;
  item.aiJob = key;
  const ref = " Reference " + key.slice(0, 12) + ".";
  if (!reply || reply.status === 404) {
    try {
      const response = await sendImage(item, "render", {...options, filename: item.file.name},
        {"Prefer": "respond-async", "Idempotency-Key": key});
      reply = {status: response.status, data: await response.json()};
    } catch {
      reply = null;
    }
    if (reply?.data?.error && (reply.status < 500 || reply.status === 503)) {
      if (reply.status !== 503) delete item.aiJob;
      throw Error(reply.data.error + ref);
    }
  }
  let started = Date.now();
  let misses = 0;
  for (;;) {
    if (reply?.status === 200 && Array.isArray(reply.data?.patches)) {
      delete item.aiJob;
      return reply.data;
    }
    if (reply?.data?.state === "failed" && reply.data.job === key) {
      delete item.aiJob;
      throw Error(reply.data.error + ref);
    }
    if (reply?.status === 404 && misses >= 2) throw Error("Framecraft could not find this edit. Use Retry AI removal." + ref);
    if (reply?.status === 202 && reply.data?.job === key && reply.data.state === "working") {
      misses = 0;
      const ahead = reply.data.ahead;
      if (ahead > 0) {
        started = Date.now();
        message("In the queue: " + ahead + (ahead === 1 ? " edit is" : " edits are") +
          " ahead of yours. " + item.file.name + " will start automatically…", "loading");
      } else if (reply.data.retrying) {
        message("Gemini is busy right now. Retrying " + item.file.name + " automatically…", "loading");
      } else {
        aiProgress(item, 15 * Math.floor((Date.now() - started) / 15000));
      }
    } else {
      if (++misses >= 5) throw Error("Lost contact with Framecraft. Use Retry AI removal to reconnect to this edit." + ref);
      message("Reconnecting to your AI edit…", "loading");
    }
    await new Promise(resolve => setTimeout(resolve, misses ? 3000 : 2000));
    reply = await checkEdit(key);
  }
}
function message(text, state = "") {
  const status = el("message");
  if (status.textContent !== text) status.textContent = text;
  status.classList.toggle("error", state === "error");
  status.classList.toggle("loading", state === "loading");
}
function aiProgress(item, seconds = 0) {
  const elapsed = seconds ? " (" + seconds + "s)" : "";
  message("Gemini is removing text from " + item.file.name + elapsed + "…", "loading");
}
function showCurrentStatus() {
  if (!current) return message(queue.length ? "Choose a queued image or add a new one." : "Choose an image to start.");
  if (mode === "ai" && current.aiJob) return message("Use Retry AI removal to reconnect to this edit.");
  if (current.resultMode === mode && current.note) return message(current.note);
  if (mode === "ai" && aiTool !== "auto" && !current.aiMarks.length) {
    return message(aiTool === "box" ? "Drag a box around each piece of text to remove." : "Brush over the text you want removed.");
  }
  message(mode === "ai" ? "Ready to remove text from " + current.file.name + "." :
    "Find text, drag a search box, or brush over the letters.");
}
function controls() {
  const ai = mode === "ai";
  el("settings").disabled = busy || !current;
  for (const button of document.querySelectorAll("[data-er-mode]")) {
    button.disabled = busy || (button.dataset.erMode === "ai" && !aiReady);
  }
  for (const id of ["files","sample","queue"]) el(id).disabled = busy;
  el("queue-label").hidden = queue.length < (current ? 2 : 1);
  el("clear").hidden = !current;
  el("clear").disabled = busy;
  el("overlay").disabled = !current;
  el("run").textContent = ai ? (current?.aiJob ? "Retry AI removal" : aiTool === "auto" ? "Remove Text" : "Remove marked text") :
    "Remove selected text";
  el("ai-undo").disabled = busy || !current?.aiMarks.length;
  el("batch").hidden = queue.length < 2 || (ai && queue.every(item => item.resultMode === "ai"));
  el("batch").textContent = ai ? "Process remaining images" : "Process reviewed images";
  el("empty").hidden = !!current;
  el("stage").hidden = !current;
  el("compare-label").hidden = !current?.result;
  el("save").hidden = !current?.result;
  el("redo").disabled = current?.resultMode !== "classic" || !current.regions[current.active]?.enabled;
  el("undo").disabled = !current?.strokes.length;
  el("rebuild").disabled = !current?.regions[current.active];
  el("save").disabled = busy;
}
async function task(work) {
  if (busy) return;
  busy = true;
  controls();
  try { await statusReady; await work(); } catch (error) { message(error.message, "error"); }
  finally { busy = false; controls(); }
}
function disposeResult(item) {
  item.result=null;
  item.resultMode=null;
  item.patches=[];
  item.note="";
}
function stroke(ctx, line) {
  const [first,...rest] = line.points;
  ctx.globalCompositeOperation = line.tool === "protect" ? "destination-out" : "source-over";
  ctx.strokeStyle = ctx.fillStyle = "#fff";
  ctx.lineWidth = line.width;
  ctx.lineCap = ctx.lineJoin = "round";
  ctx.beginPath(); ctx.arc(first.x, first.y, line.width/2, 0, Math.PI*2); ctx.fill();
  if (rest.length) {
    ctx.beginPath(); ctx.moveTo(first.x, first.y);
    for (const p of rest) ctx.lineTo(p.x,p.y);
    ctx.stroke();
  }
  ctx.globalCompositeOperation = "source-over";
}
function maskLayer(item, only=null) {
  const layer = canvas(item.width,item.height);
  const ctx = layer.getContext("2d");
  for (const region of item.regions) {
    if (region.enabled && (!only || only === region)) ctx.drawImage(region.glyphs,region.x,region.y);
  }
  if (only) {
    ctx.beginPath(); ctx.rect(only.x,only.y,only.glyphs.width,only.glyphs.height); ctx.clip();
  }
  for (const line of item.strokes) stroke(ctx,line);
  return layer;
}
function aiLayer(item) {
  const layer = canvas(item.width, item.height);
  const ctx = layer.getContext("2d");
  ctx.fillStyle = "#fff";
  for (const mark of item.aiMarks) {
    if (mark.box) ctx.fillRect(mark.box.x, mark.box.y, mark.box.w, mark.box.h);
    else stroke(ctx, mark.line);
  }
  return layer;
}
function updateMask() {
  if (!current) return;
  if (mode === "ai" && (aiTool === "auto" || !current.aiMarks.length)) {
    current.tint = null;
    draw();
    return;
  }
  current.tint = mode === "ai" ? aiLayer(current) : maskLayer(current);
  const ctx = current.tint.getContext("2d");
  ctx.globalCompositeOperation = "source-in";
  ctx.fillStyle = "#ff594b"; ctx.fillRect(0,0,current.width,current.height);
  ctx.globalCompositeOperation = "source-over";
  draw();
}
function draw() {
  if (!current?.source) return;
  const {width:w,height:h} = current;
  if (preview.width !== w || preview.height !== h) {preview.width=w; preview.height=h;}
  el("stage").style.setProperty("--er-width", Math.min(w,620*w/h)+"px");
  context.clearRect(0,0,w,h);
  context.drawImage(current.source,0,0);
  const split = w*Number(el("compare").value)/100;
  if (current.result && split>0) {
    context.save();
    context.beginPath(); context.rect(0,0,split,h); context.clip();
    context.clearRect(0,0,w,h); context.drawImage(current.result,0,0); context.restore();
    if (split<w) {context.fillStyle="white";context.fillRect(split,0,Math.max(1,w/600),h);}
  }
  if (el("overlay").checked && current.tint) {
    context.globalAlpha=.65; context.drawImage(current.tint,0,0); context.globalAlpha=1;
    context.save();
    context.lineWidth = Math.max(1, w / 700);
    context.setLineDash([4 * context.lineWidth, 3 * context.lineWidth]);
    context.strokeStyle = "#f08357";
    for (const {box, enabled} of current.regions) {
      if (box.text && !enabled) context.strokeRect(box.x, box.y, box.w, box.h);
    }
    context.restore();
  }
  if (gesture?.box) {
    const b=gesture.box;context.strokeStyle="#e65c36";context.lineWidth=Math.max(2,w/500);context.strokeRect(b.x,b.y,b.w,b.h);
  } else if (gesture?.line) {
    context.save();context.globalAlpha=.65;
    const line=gesture.line;
    context.strokeStyle=line.tool==="protect"?"#59bc90":"#ff594b";context.lineWidth=line.width;
    context.lineCap=context.lineJoin="round";context.beginPath();
    line.points.forEach((p,i)=>i?context.lineTo(p.x,p.y):context.moveTo(p.x,p.y));context.stroke();context.restore();
  }
}
function invalidate() {
  disposeResult(current);
  el("overlay").checked=true;
  updateMask();controls();
}
function list() {
  el("regions").replaceChildren();
  const regions = current?.regions || [];
  const detected = regions.filter(region => region.box.text);
  const count = detected.filter(region => region.enabled).length;
  el("all-label").hidden = detected.length === 0;
  el("all").checked = count > 0 && count === detected.length;
  el("all").indeterminate = count > 0 && count < detected.length;
  // OCR can return a mixture of words and whole lines in arbitrary order.
  const lines = [];
  const entries = regions.map((region, index) => ({box:region.box, index}));
  entries.sort((a,b) => a.box.y - b.box.y || a.box.x - b.box.x);
  for (const entry of entries) {
    const {y, h} = entry.box;
    const line = lines.find(line =>
      Math.min(y+h, line.bottom) - Math.max(y, line.top) >= Math.min(h, line.bottom-line.top) / 2);
    if (line) {
      line.entries.push(entry);
      line.top = Math.max(line.top, y);
      line.bottom = Math.min(line.bottom, y+h);
    } else {
      lines.push({top:y, bottom:y+h, entries:[entry]});
    }
  }
  for (const line of lines) {
    const group = document.createElement("div");
    group.className = "er-text-line";
    for (const {index:i} of line.entries.sort((a,b) => a.box.x - b.box.x)) {
      group.append(regionControl(regions[i], i));
    }
    el("regions").append(group);
  }
}
function regionControl(r, i) {
  // One tap toggles the word in or out of the removal and marks it on the picture.
  const chip=document.createElement("button");
  chip.type="button";chip.className="er-chip"+(current.active===i?" active":"");
  chip.textContent=r.box.text || "Area "+(i+1);chip.dir="auto";
  chip.setAttribute("aria-pressed",String(r.enabled));
  chip.onclick=()=>{
    if(busy)return;
    r.enabled=!r.enabled;current.active=i;invalidate();list();
    const b=r.box;context.strokeStyle="#e98331";context.lineWidth=Math.max(2,current.width/500);context.strokeRect(b.x,b.y,b.w,b.h);
  };
  return chip;
}
el("all").onchange = () => {
  for (const region of current.regions) {
    if (region.box.text) region.enabled = el("all").checked;
  }
  if (!current.regions[current.active]?.enabled) {
    current.active = current.regions.findIndex(region => region.enabled);
  }
  invalidate();
  list();
};
async function openSource(item) {
  const source=await createImageBitmap(item.file);
  if (source.width*source.height>24000000 || Math.max(source.width,source.height)>8192) {
    source.close(); throw Error("Choose an image below 24 MP and 8192 pixels per side.");
  }
  return source;
}
async function activate(item, added = []) {
  const source = await openSource(item);
  if (current) {current.source?.close();current.source=null;current.tint=null;}
  current=item;current.source=source;current.width=source.width;current.height=source.height;
  queue.push(...added);
  refreshQueue();
  el("overlay").checked=!item.result;el("compare").value=100;
  updateMask();list();controls();
  showCurrentStatus();
}
async function add(files) {
  const added=[];
  for(const file of files){
    if (!/\.(png|jpe?g|webp)$/i.test(file.name)||file.size>30*1024*1024) throw Error("Choose PNG, JPEG or WebP files below 30 MB.");
    added.push({file,regions:[],active:-1,strokes:[],aiMarks:[],seed:0});
  }
  if(!added.length)return;
  await activate(added[0], added);
}
function refreshQueue() {
  const select = el("queue");
  select.replaceChildren();
  if (!current && queue.length) {
    const placeholder = new Option("Choose an image", "");
    placeholder.disabled = true;
    select.add(placeholder);
  }
  queue.forEach((item, i) => select.add(new Option(item.file.name, String(i))));
  select.value = current ? String(queue.indexOf(current)) : "";
}
el("clear").onclick = () => {
  if (busy || !current) return;
  current.source.close();
  queue.splice(queue.indexOf(current), 1);
  current = null;
  gesture = null;
  preview.width = preview.height = 1;
  el("files").value = "";
  el("compare").value = 100;
  el("overlay").checked = true;
  el("prompt").value = "";
  selectTool("box");
  refreshQueue();
  list();
  controls();
  showCurrentStatus();
  (queue.length ? el("queue") : el("files")).focus();
};
el("files").onchange=e=>{const files=[...e.target.files];e.target.value="";task(()=>add(files));};
el("queue").onchange=e=>task(async()=>{
  try { await activate(queue[Number(e.target.value)]); } finally { refreshQueue(); }
});
el("drop").ondragover=e=>e.preventDefault();
el("drop").ondrop=e=>{e.preventDefault();task(()=>add([...e.dataTransfer.files]));};
el("sample").onclick=()=>task(async()=>{
  const response=await fetch("/assets/sample-erase.png");if(!response.ok) throw Error("Sample unavailable.");
  await add([new File([await response.blob()],"sample-erase.png",{type:"image/png"})]);
});
function settings(){
  return {language:el("lang").value.trim(),threshold:Number(el("threshold").value),radius:Number(el("radius").value),ink:el("use-ink").checked?el("ink").value:null};
}
async function regionFrom(data, enabled) {
  const bitmap=await createImageBitmap(pngBlob(data.mask));
  const glyphs=canvas(bitmap.width,bitmap.height),ctx=glyphs.getContext("2d");
  ctx.drawImage(bitmap,0,0);bitmap.close();
  const pixels=ctx.getImageData(0,0,glyphs.width,glyphs.height);
  for(let i=0;i<pixels.data.length;i+=4) {pixels.data[i+3]=pixels.data[i];pixels.data[i]=pixels.data[i+1]=pixels.data[i+2]=255;}
  ctx.putImageData(pixels,0,0);
  return {box:data.box,x:data.x,y:data.y,glyphs,enabled};
}
el("detect").onclick=()=>task(async()=>{
  message("Looking for text…");
  const data=await api(current,"detect",settings());
  for(const region of data.regions) {
    if(!current.regions.some(r=>JSON.stringify(r.box)===JSON.stringify(region.box)))
      current.regions.push(await regionFrom(region,true));
  }
  if(current.active<0 && current.regions.length) current.active=0;
  invalidate();list();
  message(data.regions.length ? "Found "+data.regions.length+" and selected them all. Tap a word to keep it, or brush over any letters that were missed."
    : "No text found. Drag a search box or brush over the letters.");
});
async function searchBox(box,replace=false) {
  const data=await api(current,"mask",{...settings(),box});
  if(!data.regions.length)throw Error("No glyphs found here. Try a different threshold or use Add brush.");
  const region=await regionFrom(data.regions[0],true);
  if(replace)current.regions[current.active]=region;
  else {current.regions.push(region);current.active=current.regions.length-1;}
  invalidate();list();message("Review the coral mask. Brush to include or protect details.");
}
el("rebuild").onclick=()=>task(()=>searchBox(current.regions[current.active].box,true));
function selectTool(name) {
  tool = name;
  document.querySelectorAll("[data-er-tool]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.erTool === name)));
}
document.querySelectorAll("[data-er-tool]").forEach(button =>
  button.onclick = () => selectTool(button.dataset.erTool));
function pos(event) {
  const b=preview.getBoundingClientRect();
  return {x:Math.round(Math.max(0,Math.min(1,(event.clientX-b.left)/b.width))*preview.width),
    y:Math.round(Math.max(0,Math.min(1,(event.clientY-b.top)/b.height))*preview.height)};
}
function drawingTool() {
  if (mode !== "ai") return tool;
  return aiTool === "brush" ? "add" : aiTool === "box" ? "box" : null;
}
preview.onpointerdown=e=>{
  const using=drawingTool();
  if(!current||!using||busy||gesture||e.button!==0)return;
  const p=pos(e);preview.setPointerCapture(e.pointerId);
  gesture={id:e.pointerId,start:p};
  if(using!=="box")gesture.line={tool:using,width:Number(el(mode==="ai"?"ai-size":"size").value),points:[p]};
};
preview.onpointermove=e=>{
  if(!gesture||e.pointerId!==gesture.id)return;
  const p=pos(e),s=gesture.start;
  if(gesture.line)gesture.line.points.push(p);
  else gesture.box={x:Math.min(p.x,s.x),y:Math.min(p.y,s.y),w:Math.abs(p.x-s.x),h:Math.abs(p.y-s.y)};
  draw();
};
preview.onpointerup=e=>{
  if(!gesture||e.pointerId!==gesture.id)return;
  const g=gesture;gesture=null;
  if(mode==="ai"){
    if(g.line)current.aiMarks.push({line:g.line});
    else if(g.box?.w>2&&g.box?.h>2)current.aiMarks.push({box:g.box});
    marksChanged();
  }
  else if(g.line){current.strokes.push(g.line);invalidate();}
  else if(g.box?.w>2&&g.box?.h>2)task(()=>searchBox(g.box));
  draw();
};
preview.onpointercancel=()=>{gesture=null;draw();};
el("undo").onclick=()=>{current.strokes.pop();invalidate();};
function marksChanged() {
  // A changed selection is a new edit, so a failed earlier job must not be reused for it.
  delete current.aiJob;
  invalidate();
  showCurrentStatus();
}
el("ai-undo").onclick=()=>{if(!busy&&current?.aiMarks.length){current.aiMarks.pop();marksChanged();}};
const aiHints = {
  auto: "Gemini finds and removes all the text by itself.",
  box: "Drag boxes over the text. Only the boxed areas change; the rest of the picture stays exactly as it is.",
  brush: "Brush over the text. Only the brushed areas change; the rest of the picture stays exactly as it is.",
};
function selectAiTool(name) {
  aiTool = name;
  document.getElementById("erase-workspace").dataset.aiTool = name;
  document.querySelectorAll("[data-er-ai-tool]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.erAiTool === name)));
  el("ai-hint").textContent = aiHints[name];
  el("ai-marks").hidden = name === "auto";
  el("ai-size-label").hidden = name !== "brush";
  gesture = null;
  if (current) delete current.aiJob;
  updateMask();
  controls();
  if (mode === "ai") showCurrentStatus();
}
document.querySelectorAll("[data-er-ai-tool]").forEach(button => button.onclick = () => {
  if (!busy && aiTool !== button.dataset.erAiTool) selectAiTool(button.dataset.erAiTool);
});
el("overlay").onchange=draw;el("compare").oninput=draw;
function setMode(name) {
  mode = name === "ai" && aiReady ? "ai" : "classic";
  document.getElementById("erase-workspace").dataset.mode = mode;
  document.querySelectorAll("[data-er-mode]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.erMode === mode)));
  el("mode-hint").textContent = aiUnavailable;
  el("mode-hint").hidden = !aiUnavailable;
  gesture = null;
  updateMask();
  controls();
  showCurrentStatus();
}
document.querySelectorAll("[data-er-mode]").forEach(button => button.onclick = () => {
  if (busy || button.disabled) return;
  const name = button.dataset.erMode;
  if (mode !== name) setMode(name);
});
window.addEventListener("hashchange", () => {
  if (location.hash === "#erase" && !busy && mode !== "classic") setMode("classic");
});
function renderOptions(item, only) {
  if (mode === "ai" && aiTool === "auto") return {engine:"ai"};
  if (mode === "ai" && !item.aiMarks.length) throw Error((aiTool === "box" ? "Drag a box" : "Brush") + " over the text in " + item.file.name + " first.");
  const layer=mode === "ai" ? aiLayer(item) : maskLayer(item,only),ctx=layer.getContext("2d");
  ctx.globalCompositeOperation="destination-over";ctx.fillStyle="black";ctx.fillRect(0,0,layer.width,layer.height);
  const mask=layer.toDataURL("image/png").split(",")[1];
  if (mode === "ai") return {engine:"ai",mask,exact:true};
  return {mask,engine:el("engine").value,prompt:el("prompt").value,language:el("lang").value.trim(),seed:item.seed++};
}
async function render(item,only=null) {
  if (mode === "ai") aiProgress(item);
  else message("Restoring and checking the selected text in " + item.file.name + "…");
  // Apply small native-resolution patches to a preview only. Export uses original source bytes.
  const original=item.source || await openSource(item);
  const result=canvas(original.width,original.height), out=result.getContext("2d",{willReadFrequently:true});
  out.drawImage(only ? item.result : original,0,0);
  if (!item.source) original.close();
  const data=await api(item,"render",renderOptions(item,only));
  for(const patch of data.patches){
    const region=canvas(patch.w,patch.h), ctx=region.getContext("2d",{willReadFrequently:true});
    const rgba=await createImageBitmap(pngBlob(patch.rgba));
    ctx.drawImage(rgba,0,0);rgba.close();
    const pixels=ctx.getImageData(0,0,patch.w,patch.h);
    const maskBitmap=await createImageBitmap(pngBlob(patch.mask));
    ctx.drawImage(maskBitmap,0,0);maskBitmap.close();
    const stencil=ctx.getImageData(0,0,patch.w,patch.h).data;
    const target=out.getImageData(patch.x,patch.y,patch.w,patch.h);
    for(let i=0;i<stencil.length;i+=4){
      if(stencil[i]) target.data.set(pixels.data.subarray(i,i+4),i);
    }
    out.putImageData(target,patch.x,patch.y);
  }
  item.patches=only ? [...item.patches,...data.patches] : data.patches;
  item.result=result;
  item.resultMode=mode;
  item.note=[data.methods.join(", "),...data.warnings].join(". ");
  if(item===current){el("overlay").checked=false;el("compare").value=100;draw();message(item.note);}
}
el("run").onclick=()=>task(()=>render(current));
el("redo").onclick=()=>task(()=>render(current,current.regions[current.active]));
el("batch").onclick=()=>task(async()=>{
  const items=mode==="ai" ? queue.filter(item=>item.resultMode!=="ai"&&(aiTool==="auto"||item.aiMarks.length)) :
    queue.filter(i=>i.regions.some(r=>r.enabled)||i.strokes.some(s=>s.tool==="add"));
  if(!items.length)throw Error(mode==="ai"&&aiTool!=="auto" ? "Mark the text on at least one more image first." : "Review and select text on at least one image first.");
  let done=0;
  const failures=[];
  for(const item of items){
    try{await render(item);done++;}catch(error){item.note=error.message;failures.push(item.file.name+": "+error.message);}
  }
  message(done+" processed. Select an image to compare and download. "+failures.join(" "),failures.length ? "error" : "");
});
selectAiTool(aiTool);
setMode(mode);
const statusReady = fetch("/api/status").then(r=>r.json()).then(s=>{
  aiJobsReady = !!s.ai_jobs;
  aiReady = !!s.ai && s.eraser_version === 4;
  aiUnavailable = aiReady ? "" : "Configure the org gateway URL and API key in the Framecraft server’s .env to enable AI.";
  if (s.eraser_version !== 4) aiUnavailable = "Open Framecraft.command to start the updated AI eraser.";
  setMode("classic");
  if (s.photopea) {
    const option = el("engine").querySelector('[value="photopea"]');
    option.disabled = false;
    option.textContent = "Photopea · Content-Aware Fill (online)";
    el("engine").value = "photopea";
  }
  for(const name of ["lama","diffusion"]){
    const option=el("engine").querySelector('[value="'+name+'"]');
    if(s[name]){option.disabled=false;option.textContent=name==="lama"?"LaMa":"Diffusion";}
  }
}).catch(()=>{
  aiUnavailable = "Could not check AI availability. Reload to try again.";
  setMode("classic");
});

el("save").onclick=()=>task(async()=>{
  const item=current;
  const data=await api(item,"export",{patches:item.patches});
  const url=URL.createObjectURL(pngBlob(data.png));
  const link=document.createElement("a");
  link.download=item.file.name.replace(/\.[^.]+$/,"")+"-clean.png";link.href=url;link.click();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
});
