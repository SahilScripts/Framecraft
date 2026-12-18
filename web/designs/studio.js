import {designs, pages, previewURL} from "./catalog.js";

export function openPreview(id) {
  if (!designs.some(d => d.id === id)) return;
  const root = document.documentElement;
  const chooser = document.createElement("nav");
  chooser.className = "concept-bar";
  chooser.setAttribute("aria-label","Design previews");
  document.body.prepend(chooser);
  function sync() {
    const theme = new URLSearchParams(location.search).get("design");
    root.dataset.design = designs.some(d=>d.id===theme) ? theme : id;
    const hash = location.hash === "#downloader" ? "#instagram" : location.hash;
    const page = pages.find(p=>"#"+p.id === hash) || pages[0];
    const livePage = Array.from(document.querySelectorAll(".topbar [data-view]")).some(link => link.hash === hash) ? hash.slice(1) : page.id;
    chooser.innerHTML = `<a href="/designs/index.html#${page.id}">‹ Compare all</a><div>${designs.map(d=>`<a data-theme="${d.id}" href="${previewURL(d.id,livePage)}" ${d.id===root.dataset.design?'aria-current="true"':""}>${d.letter} · ${d.name}</a>`).join("")}</div>`;
  }
  chooser.onclick = event => {
    const a = event.target.closest("a[data-theme]");
    if (!a || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    history.pushState(null, "", a.href);
    sync();
    chooser.querySelector('[aria-current]').focus({preventScroll:true});
  };
  window.addEventListener("popstate",sync);
  window.addEventListener("hashchange",sync);
  sync();
}
