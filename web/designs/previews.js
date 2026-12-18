import {designs, pages, previewURL} from "./catalog.js";

const screen = document.querySelector("#screen");
const tabs = document.querySelector("#variants");
function draw() {
  const route = location.hash.slice(1);
  const legacy = designs.find(d => d.id === route);
  if (legacy) {
    location.replace(previewURL(legacy.id));
    return;
  }
  const page = pages.find(p => p.id === route) || pages[0];
  tabs.innerHTML = pages.map(p => `<a href="#${p.id}" ${p.id === page.id ? 'aria-current="page"' : ""}>${p.short}</a>`).join("");
  screen.className = "overview";
  screen.innerHTML = `<header><p>Framecraft Studio</p><h1>Choose a workspace.</h1><p>Compare the same screen across four designs. Open any preview to use the full studio.</p></header>
    <section class="cards">${designs.map(d => `<article><a href="${previewURL(d.id,page.id)}"><img src="media/preview-${d.id}-${page.id}.jpg" alt="${d.name} · ${page.short}"><h2><small>${d.letter}</small> ${d.name}<span>↗</span></h2></a>
    <p>${d.description}</p><a class="source" href="${d.url}" target="_blank" rel="noopener">Reference · ${d.ref} ↗</a></article>`).join("")}</section>`;
}
window.addEventListener("hashchange", draw);
draw();
