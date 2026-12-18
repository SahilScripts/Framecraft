export const designs = [
  {id:"field", letter:"A", name:"Field Notes", description:"Cream paper, olive accents and a worktable of illustrated tool cards.", ref:"Saved Pinterest reference", url:"https://in.pinterest.com/pin/1143914374130753851/"},
  {id:"dark", letter:"B", name:"Darkroom", description:"A charcoal console with a persistent tool rail, compact controls and a large viewer.", ref:"DaVinci Resolve", url:"https://www.blackmagicdesign.com/products/davinciresolve/edit/"},
  {id:"swiss", letter:"C", name:"Swiss Grid", description:"A red masthead, bold condensed type and a ruled directory of tools.", ref:"Swissted", url:"https://www.swissted.com/pages/about-us"},
  {id:"gallery", letter:"D", name:"Gallery", description:"A spacious white workspace with an image-led tool shelf and quiet controls.", ref:"Are.na", url:"https://help.are.na/docs/getting-started/channels"}
];

export const pages = [
  {id:"studio", short:"Home"},
  {id:"instagram", short:"Downloader"},
  {id:"redesign", short:"Redesigner"},
  {id:"erase", short:"Image eraser"},
  {id:"video", short:"Video eraser"}
];

export function previewURL(design, page = "studio") {
  return "/?design=" + design + "&preview=1#" + page;
}
