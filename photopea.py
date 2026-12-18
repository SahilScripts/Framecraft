"""Run Photopea's Content Aware Fill in an isolated Chrome session for a render."""
import base64
import os
import re
import shutil
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

import cv2
import numpy as np

from imaging import ImageError, encode_png, png_array


def chrome_path():
    for directory in (Path("/Applications"), Path.home() / "Applications"):
        binary = directory / "Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.access(binary, os.X_OK):
            return str(binary)
    return shutil.which("google-chrome") or shutil.which("chromium")


def available():
    return bool(find_spec("playwright") and chrome_path())


# Only accept replies from the embedded editor. Each command ends with a "done" message.
BRIDGE = """async () => {
  const origin = "https://www.photopea.com";
  const editor = document.createElement("iframe");
  editor.width = 1200;
  editor.height = 830;
  let pending;
  function waitForReply() {
    return new Promise((resolve, reject) => {
      const messages = [];
      const timer = setTimeout(() => reject(Error("Photopea response timed out")), 60000);
      pending = data => {
        if (data !== "done") { messages.push(data); return; }
        clearTimeout(timer);
        pending = null;
        resolve(messages);
      };
    });
  }
  window.addEventListener("message", event => {
    if (event.origin === origin && event.source === editor.contentWindow && pending) pending(event.data);
  });
  window.sendToEditor = data => {
    const reply = waitForReply();
    editor.contentWindow.postMessage(data, origin);
    return reply;
  };
  const ready = waitForReply();
  editor.src = origin + "/#" + encodeURIComponent(JSON.stringify({environment:{lang:"en"}}));
  document.body.append(editor);
  await ready;
}"""

SELECT_HOLES = """
var c = charIDToTypeID;
var args = new ActionDescriptor(), selection = new ActionReference(), transparency = new ActionReference();
selection.putProperty(c("Chnl"), c("fsel"));
args.putReference(c("null"), selection);
transparency.putEnumerated(c("Chnl"), c("Chnl"), c("Trsp"));
args.putReference(c("T   "), transparency);
executeAction(c("setd"), args, DialogModes.NO);
app.activeDocument.selection.invert();
app.echoToOE("selected");
"""

EXPORT = """async () => {
  const messages = await sendToEditor('app.activeDocument.saveToOE("png");');
  const file = messages.find(data => data instanceof ArrayBuffer);
  if (!file) throw Error("Photopea returned no PNG");
  const reader = new FileReader();
  const encoded = new Promise((resolve, reject) => {
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = reject;
  });
  reader.readAsDataURL(new Blob([file], {type:"image/png"}));
  return encoded;
}"""


def fill_crop(page, image, mask):
    selected = mask > 0
    if not np.any((~selected) & (image[:, :, 3] > 0)):
        raise ImageError("Leave nearby visible background around the selection.")
    # The alpha channel encodes the reviewed selection independently of source opacity.
    cut = image.copy()
    cut[:, :, 3] = np.where(selected, 0, 255)
    cut[selected, :3] = 0
    encoded = base64.b64encode(encode_png(cut)).decode("ascii")
    page.evaluate("data => sendToEditor(Uint8Array.from(atob(data), c => c.charCodeAt(0)).buffer)", encoded)
    if "selected" not in page.evaluate("script => sendToEditor(script)", SELECT_HOLES):
        raise ImageError("Photopea could not select the reviewed lettering.")

    # Photopea exposes Content Aware through Edit > Fill.
    editor = page.frame_locator("iframe")
    editor.get_by_text("Edit", exact=True).first.click()
    editor.get_by_text(re.compile(r"^Fill(?:…|\.\.\.|$)")).first.click()
    mode = editor.locator("select:visible").filter(has=editor.locator('option', has_text="Content Aware"))
    mode.select_option(label="Content Aware")
    confirm = editor.get_by_text("OK", exact=True).filter(visible=True).last
    confirm.click()
    confirm.wait_for(state="hidden")
    filled = png_array(base64.b64decode(page.evaluate(EXPORT)))
    if filled.shape != image.shape or np.any(filled[selected, 3] != 255):
        raise ImageError("Photopea returned an incomplete fill. Review the mask and try again.")
    page.evaluate("""() => sendToEditor('app.activeDocument.close(SaveOptions.DONOTSAVECHANGES);')""")
    output = image.copy()
    output[selected, :3] = filled[selected, :3]
    if np.any(image[:, :, 3] != 255):
        alpha = cv2.inpaint(image[:, :, 3].copy(), mask, 7, cv2.INPAINT_TELEA)
        output[selected, 3] = alpha[selected]
    return output


@contextmanager
def photopea_session():
    if not available():
        raise ImageError("Photopea needs Google Chrome and the Playwright package on the Framecraft server.")
    from playwright.sync_api import Error as BrowserError, sync_playwright

    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=chrome_path(), headless=True)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                host = "http://127.0.0.1/photopea-bridge"
                page.route(host, lambda route: route.fulfill(content_type="text/html", body="<!doctype html><body></body>"))
                page.goto(host)
                page.evaluate(BRIDGE)
                yield lambda image, mask: fill_crop(page, image, mask)
            finally:
                browser.close()
    except BrowserError as exc:
        raise ImageError("Photopea could not complete the fill. Check your internet connection and retry, or choose Local.") from exc
