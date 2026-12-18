const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const { chromium } = require(require.resolve("playwright", {paths: [
  __dirname, path.join(os.homedir(), ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules")
]}));
const posters = require("./posters.json");

async function run() {
  const browser = await chromium.launch({
    executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    headless: true, timeout: 25000,
  });
  let folder;
  try {
    const page = await browser.newPage();
    await page.route("http://127.0.0.1/photopea-test", route => route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><html><body></body></html>"
    }));
    page.on("pageerror", error => console.error("Browser:", error.message));
    await page.goto("http://127.0.0.1/photopea-test");
    await page.evaluate(async () => {
      const origin = "https://www.photopea.com";
      const frame = document.createElement("iframe");
      frame.width = 1200; frame.height = 830;
      let pending;
      function untilDone() {
        return new Promise((resolve,reject) => {
          const timer = setTimeout(() => { pending=null; reject(Error("Photopea did not respond. Check your connection and retry.")); }, 120000);
          pending = {messages:[], done() { clearTimeout(timer); resolve(this.messages); }};
        });
      }
      window.addEventListener("message", e => {
        if (e.origin !== origin || e.source !== frame.contentWindow || !pending) return;
        if (e.data === "done") {pending.done(); pending=null;}
        else pending.messages.push(e.data);
      });
      window.sendToEditor = async data => {
        const result=untilDone();
        frame.contentWindow.postMessage(data,origin);
        const messages=await result;
        const error=messages.find(m => typeof m==="string" && m.startsWith("EDIT-ERROR"));
        if (error) throw Error(error);
        return messages;
      };
      const ready=untilDone();
      frame.src=origin+"/#"+encodeURIComponent(JSON.stringify({environment:{}})); document.body.append(frame);
      await ready;
    });
    const editor = page.frameLocator("iframe").first();
    await page.exposeFunction("applyPhotopeaFill", async () => {
      await editor.getByText("Edit", {exact:true}).first().click();
      await editor.getByText(/^Fill(?:…|\.\.\.|$)/).first().click();
      const frame=page.frames().find(f=>f.url().startsWith("https://www.photopea.com/"));
      const mode = frame.locator("select:visible").filter({has:frame.locator("option",{hasText:/content.aware/i})});
      const label = await mode.locator("option").filter({hasText:/content.aware/i}).innerText();
      await mode.selectOption({label});
      await frame.getByText("OK",{exact:true}).filter({visible:true}).last().click();
      await frame.getByText("OK",{exact:true}).filter({visible:true}).last().waitFor({state:"hidden"});
    });
    for (const item of posters) {
      process.stdout.write("Processing Artboard " + item.id + " in Photopea…\n");
      const png = await page.evaluate(async item => {
        function bytes(s) { return Uint8Array.from(atob(s), c=>c.charCodeAt(0)); }
        const cut = bytes(item.cut);
        await window.sendToEditor(cut.buffer);
        // The prepared PNG is transparent precisely at the reviewed glyphs.
        // Select the layer's transparency, invert to the holes, then fill.
        const script = `
          try {
            var c=charIDToTypeID;
            var a=new ActionDescriptor(), s=new ActionReference(), t=new ActionReference();
            s.putProperty(c("Chnl"),c("fsel")); a.putReference(c("null"),s);
            t.putEnumerated(c("Chnl"),c("Chnl"),c("Trsp")); a.putReference(c("T   "),t);
            executeAction(c("setd"),a,DialogModes.NO);
            app.activeDocument.selection.invert();
            app.echoToOE("SELECTED");
          } catch(e) { app.echoToOE("EDIT-ERROR: "+e); }
        `;
        const messages=await window.sendToEditor(script);
        if (!messages.includes("SELECTED")) throw Error("Photopea did not confirm the selection.");
        await window.applyPhotopeaFill();
        const reply=await window.sendToEditor('app.activeDocument.saveToOE("png");');
        const file=reply.find(m=>m instanceof ArrayBuffer);
        if (!file) throw Error("Photopea returned no PNG.");
        const original = await createImageBitmap(new Blob([bytes(item.original)],{type:"image/jpeg"}));
        const mask = await createImageBitmap(new Blob([cut],{type:"image/png"}));
        const edited = await createImageBitmap(new Blob([file],{type:"image/png"}));
        const canvas=document.createElement("canvas");
        canvas.width=original.width; canvas.height=original.height;
        if([mask,edited].some(im=>im.width!==canvas.width||im.height!==canvas.height)) throw Error("Export dimensions differ from source.");
        const ctx=canvas.getContext("2d",{willReadFrequently:true});
        function read(im) {
          ctx.clearRect(0,0,canvas.width,canvas.height);ctx.drawImage(im,0,0);
          return ctx.getImageData(0,0,canvas.width,canvas.height);
        }
        const result=read(original), alpha=read(mask).data, patch=read(edited).data;
        let filled=0;
        for (let i=0;i<patch.length;i+=4) {
          if(alpha[i+3]!==0) continue;
          if(patch[i+3]!==255) throw Error("Photopea left unfilled pixels in the lettering. No file was saved for this poster.");
          result.data.set(patch.subarray(i,i+4),i); filled++;
        }
        if(!filled) throw Error("The lettering mask was empty.");
        ctx.putImageData(result,0,0);
        return canvas.toDataURL("image/png").split(",")[1];
      }, item);
      if (!folder) {
        const base=path.join(os.homedir(),"Downloads","Kalabhairava - Photopea");
        for(let n=1;;n++){
          const candidate=n===1?base:base+" ("+n+")";
          try { await fs.mkdir(candidate); folder=candidate; break; }
          catch(error){if(error.code!=="EEXIST") throw error;}
        }
      }
      const filename=path.join(folder,item.name);
      await fs.writeFile(filename,Buffer.from(png,"base64"),{flag:"wx"});
      console.log(filename);
    }
  } finally { await browser.close(); }
}
run().catch(error=>{console.error(error.message);process.exitCode=1;});
