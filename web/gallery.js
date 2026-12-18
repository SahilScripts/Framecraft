const el = name => document.getElementById("gallery-" + name);
let currentRequest,offset=0,mode="",started=false;
let searchText="",searchKind="";
const number = n => Number(n||0).toLocaleString();
function displayImage(node, urls, label) {
  const sources=[...new Set(urls.filter(Boolean))];
  node.alt=label || "Isha image";
  node.onerror=()=>{if(sources.length) node.src=sources.shift(); else node.onerror=null;};
  node.src=sources.shift();
}
function show(item) {
  const dialog=el("detail");
  displayImage(el("large"),[item.url,item.fallback,item.preview],item.description || item.title);
  el("title").textContent=item.title || "Isha image";
  el("description").textContent=item.description || "";
  el("meta").textContent=[item.kind,item.width && item.height ? item.width+" × "+item.height+" px":""].filter(Boolean).join(" · ");
  el("tags").textContent=item.tags?.trim()?"Visual tags · "+item.tags:"";
  el("save").href="/api/gallery/download/"+item.id;
  el("save").hidden=item.downloadable===false;
  el("original").href=item.url;
  el("page").href=item.page;
  dialog.showModal();
}
function card(item) {
  const button=document.createElement("button");
  button.type="button";button.className="gallery-item";
  const img=document.createElement("img");
  img.loading="lazy";img.decoding="async";
  displayImage(img,[item.preview,item.url,item.fallback],item.description || item.title);
  const details=document.createElement("span");details.className="details";
  const label=document.createElement("strong");label.textContent=item.description || item.title || "Isha image";
  const meta=document.createElement("small");meta.textContent=[item.kind,item.width && item.height?item.width+" × "+item.height:""].filter(Boolean).join(" · ");
  details.append(label,meta);button.append(img,details);
  button.onclick=()=>show(item);
  return button;
}
async function search(append=false) {
  currentRequest?.abort();
  const request=new AbortController();
  currentRequest=request;
  if (!append) {
    offset=0;
    mode="";
    searchText=el("query").value.trim();
    const selectedKind=el("kind").value;
    // The empty kind is the catalog's Photographs and artwork collection.
    searchKind=selectedKind==="all" && !searchText ? "" : selectedKind;
    el("grid").replaceChildren();
  }
  el("more").hidden=true;
  el("status").textContent="Searching the collection…";
  try {
    const params=new URLSearchParams({q:searchText,kind:searchKind,offset,mode});
    const response=await fetch("/api/gallery/search?"+params,{signal:request.signal});
    if (!response.ok) throw Error("The gallery could not load. Try the search again.");
    const data=await response.json();
    if (request!==currentRequest) return;
    mode=data.mode;offset+=data.items.length;
    el("grid").append(...data.items.map(card));
    el("more").hidden=!data.more;
    const s=data.stats;
    el("status").textContent=offset ? (mode==="related"?"Related matches · ":"")+number(offset)+" shown · "+number(s.unique)+" source images indexed" : "No matches. Try a different subject or source.";
    coverage(s);
  } catch(error) {
    if(error.name!=="AbortError"){el("status").textContent=error.message;if(append)el("more").hidden=false;}
  }
}
el("search").onsubmit=event=>{event.preventDefault();search();};
el("query").oninput=()=>{
  if (searchText && !el("query").value.trim()) search();
};
el("kind").onchange=()=>search();
el("more").onclick=()=>search(true);
el("detail").querySelector("button").onclick=()=>el("detail").close();
el("detail").addEventListener("close",()=>{el("large").onerror=null;el("large").removeAttribute("src");});
function coverage(s) {
  el("coverage").textContent=number(s.visited)+" pages indexed, including "+number(s.articles)+" articles. "+
    number(s.pending)+" pages pending. "+number(s.unavailable)+" unavailable or redirected outside the collection. "+
    number(s.previews)+" verified photos and raster images, "+number(s.vectors)+" verified SVGs, "+number(s.labeled)+" visually tagged. "+
    (s.linked?number(s.linked)+" linked assets without local previews. ":"")+
    number(Math.max(0,s.unique-s.checked))+" image links awaiting verification and "+number(s.broken)+" unavailable image links.";
}
setInterval(async () => {
  if (document.hidden || location.hash !== "#gallery") return;
  try {
    const r=await fetch("/api/gallery/status");
    if(r.ok) coverage(await r.json());
  } catch { /* Existing results remain available when offline. */ }
},30000);
function openGallery(){if(location.hash==="#gallery"&&!started){started=true;search();}}
window.addEventListener("hashchange",openGallery);
openGallery();
