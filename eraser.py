"""Native-resolution text removal. Boxes bound the glyph search; the reviewed mask bounds writes."""
import base64
import io
import json
import os
import subprocess
import re
import threading
from contextlib import nullcontext
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from imaging import ImageError, MAX_PIXELS, detect_text, encode_png
from photopea import photopea_session

MODEL_LOCK = threading.RLock()


def load_source(raw):
    try:
        with Image.open(io.BytesIO(raw)) as original:
            if original.format not in {"PNG", "JPEG", "WEBP"} or original.width * original.height > MAX_PIXELS:
                raise ImageError("Use a PNG, JPEG or WebP below 24 megapixels.")
            if original.mode.startswith("I") or original.mode == "F" or (original.format == "PNG" and raw[24] == 16):
                raise ImageError("Use an 8-bit source to preserve its channel values.")
            image = ImageOps.exif_transpose(original)
            return np.array(image.convert("RGBA")), image.info.get("icc_profile")
    except OSError as exc:
        raise ImageError("Could not decode the source image.") from exc


def ellipse(radius):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius * 2 + 1,) * 2)


def rect(box, shape, pad=0):
    h, w = shape[:2]
    x, y, width, height = (int(box[key]) for key in ("x", "y", "w", "h"))
    x1, y1 = max(0, x-pad), max(0, y-pad)
    x2, y2 = min(w, x+width+pad), min(h, y+height+pad)
    if x1 >= x2 or y1 >= y2 or width <= 0 or height <= 0:
        raise ImageError("The selection must intersect the image.")
    return x1, y1, x2, y2


def glyph_mask(image, box, threshold=28, radius=4, ink=None):
    x, y, right, bottom = rect(box, image.shape, 10)
    rgb = np.ascontiguousarray(image[y:bottom, x:right, :3])
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    kernel = max(31, min(51, int(box["h"] * .75) | 1))
    difference = gray.astype(np.int16) - cv2.medianBlur(gray, kernel).astype(np.int16)
    if ink:
        if not re.fullmatch("#[a-fA-F0-9]{6}", ink):
            raise ImageError("Select a valid ink colour.")
        target = np.array(list(bytes.fromhex(ink[1:])), np.float32).reshape(1, 1, 3) / 255
        lab = cv2.cvtColor(rgb.astype(np.float32)/255, cv2.COLOR_RGB2LAB)
        candidate = np.linalg.norm(lab - cv2.cvtColor(target, cv2.COLOR_RGB2LAB), axis=2) < 20
    else:
        candidate = abs(difference) >= threshold
    nx, ny, nr, nb = rect(box, image.shape)
    inner = np.zeros(gray.shape, np.uint8)
    inner[ny-y:nb-y, nx-x:nr-x] = 1
    if not ink:
        # Flat printed ink repeats across characters. When its colour is strongly
        # overrepresented in the box, discard unrelated edges in the same box.
        quant = rgb.astype(np.int32) // 16
        codes = quant[:, :, 0]*256 + quant[:, :, 1]*16 + quant[:, :, 2]
        inside = candidate & (inner > 0)
        counts = np.bincount(codes[inside], minlength=4096)
        outside = np.bincount(codes[inner == 0], minlength=4096)
        colors = []
        for code in np.argsort(counts)[-3:]:
            fraction = counts[code] / max(1, inside.sum())
            if fraction > .16 and fraction > 3 * outside[code] / max(1, (inner == 0).sum()):
                colors.append(np.median(rgb[inside & (codes == code)], axis=0))
        if colors:
            near_ink = np.zeros(gray.shape, bool)
            for color in colors:
                near_ink |= np.max(abs(rgb.astype(np.float32)-color), axis=2) < 30
            core = near_ink & (inner > 0)
            neighbors = cv2.dilate(core.astype(np.uint8), ellipse(2)) > 0
            candidate = core | (candidate & neighbors)
            # Coherent offset shadows repeat beside many glyphs. Look for a
            # darker companion colour even when its contrast is below threshold.
            fringe = (cv2.dilate(core.astype(np.uint8), ellipse(6)) > 0) & ~core
            shadow = fringe & (difference < -max(6, threshold//3))
            if shadow.any():
                shadow_codes = np.bincount(codes[shadow], minlength=4096)
                code = int(shadow_codes.argmax())
                if shadow_codes[code] >= max(6, .22 * shadow.sum()):
                    shade = np.median(rgb[shadow & (codes == code)], axis=0)
                    candidate |= fringe & (np.max(abs(rgb.astype(np.float32)-shade), axis=2) < 16)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate.astype(np.uint8))
    hits = np.bincount(labels[inner.astype(bool)], minlength=count)
    keep = (stats[:, cv2.CC_STAT_AREA] >= 6) & (hits > 0)
    keep[0] = False
    mask = cv2.dilate(keep[labels].astype(np.uint8) * 255, ellipse(radius))
    return x, y, mask


@lru_cache(1)
def craft_reader():
    import easyocr
    return easyocr.Reader(["en"], gpu=False, detect_network="craft", download_enabled=False, verbose=False)


def vision_lines(image):
    """macOS Vision reads display lettering (big thumbnail titles) far better than Tesseract."""
    from thumbnail_tools.detect import native_reader   # imported here: detect -> thumbnail_localize -> eraser
    reader = native_reader()
    if not reader:
        return []
    h, w = image.shape[:2]
    try:
        rows = json.loads(subprocess.check_output([str(reader)], input=encode_png(image), timeout=25, stderr=subprocess.DEVNULL))
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    boxes = []
    for row in rows:
        box = {key: round(row[key]*dim) for key, dim in zip(("x", "y", "w", "h"), (w, h, w, h))}
        if box["w"] > 2 and box["h"] > 2 and any(char.isalnum() for char in str(row.get("text", ""))):
            boxes.append({**box, "text": str(row["text"])})
    return boxes


def candidates(image, language):
    found, detector = _candidates(image, language)
    seen = vision_lines(image) if language == "eng" else []
    if not seen:
        return found, detector
    def overlap(a, b):
        w = max(0, min(a["x"]+a["w"], b["x"]+b["w"]) - max(a["x"], b["x"]))
        h = max(0, min(a["y"]+a["h"], b["y"]+b["h"]) - max(a["y"], b["y"]))
        return w*h / max(1, min(a["w"]*a["h"], b["w"]*b["h"]))
    extra = [box for box in found if not any(overlap(box, line) > .3 for line in seen)]
    return (seen + extra)[:100], "Apple Vision" + (" + " + detector if extra else "")


def _candidates(image, language):
    if language == "eng":
        try:
            with MODEL_LOCK:
                predictions = craft_reader().readtext(image[:, :, :3].copy(), paragraph=False)
            boxes = []
            for points, text, confidence in predictions:
                if confidence >= .82 and any(char.isalnum() for char in text):
                    x, y, w, h = cv2.boundingRect(np.asarray(points, np.int32))
                    boxes.append(dict(x=x, y=y, w=w, h=h, text=text))
            return boxes[:100], "EasyOCR / CRAFT"
        except (ImportError, FileNotFoundError, RuntimeError, OSError):
            pass
    words = detect_text(encode_png(image), language, "word", min_confidence=83)
    verified = []
    def letters(text):
        return "".join(char for char in text.casefold() if char.isalnum())
    for word in words:
        left, top, right, bottom = rect(word, image.shape, 5)
        crop = encode_png(image[top:bottom, left:right])
        second = detect_text(crop, language, "word", min_confidence=55, page_mode=7)
        if letters(word["text"]) == letters("".join(hit["text"] for hit in second)):
            verified.append(word)
    # One confirmed word vouches for its whole line: words OCR read less surely (display fonts,
    # single letters) on that line are still erased. glyph_mask keeps only the letters inside.
    lines = []
    for line in detect_text(encode_png(image), language, "line", min_confidence=40):
        if any(word["x"] < line["x"]+line["w"] and line["x"] < word["x"]+word["w"]
               and word["y"] < line["y"]+line["h"] and line["y"] < word["y"]+word["h"] for word in verified):
            lines.append(line)
    covered = [word for word in verified if not any(
        line["x"] <= word["x"] and word["x"]+word["w"] <= line["x"]+line["w"]
        and line["y"] <= word["y"] and word["y"]+word["h"] <= line["y"]+line["h"] for line in lines)]
    return (lines + covered)[:100], "Tesseract (confirmed on crop)"


def lama_path():
    bundled = Path(__file__).resolve().parent / ".eraser-models/big-lama.pt"
    default = bundled if bundled.is_file() else Path.home()/".cache/torch/hub/checkpoints/big-lama.pt"
    value = os.getenv("FRAMECRAFT_LAMA_MODEL", str(default))
    return value if Path(value).is_file() and find_spec("torch") else None


def diffusion_path():
    value = os.getenv("FRAMECRAFT_SD_MODEL", str(Path(__file__).resolve().parent / ".eraser-models/sd-inpaint"))
    return value if value and (Path(value)/"model_index.json").is_file() else None


@lru_cache(1)
def lama_model(path):
    import torch
    return torch.jit.load(path, map_location="cpu").eval()


@lru_cache(1)
def diffusion_model(path):
    from diffusers import StableDiffusionInpaintPipeline
    import torch
    model = StableDiffusionInpaintPipeline.from_pretrained(path, local_files_only=True)
    return model.to("mps" if torch.backends.mps.is_available() else "cpu")


def model_fill(rgb, mask, method, prompt):
    ph, pw = (-rgb.shape[0]) % 8, (-rgb.shape[1]) % 8
    padded = cv2.copyMakeBorder(rgb, 0, ph, 0, pw, cv2.BORDER_REPLICATE)
    stencil = cv2.copyMakeBorder(mask, 0, ph, 0, pw, cv2.BORDER_CONSTANT)
    try:
        with MODEL_LOCK:
            if method == "LaMa":
                import torch
                src = torch.from_numpy(padded.copy()).permute(2, 0, 1)[None].float()/255
                selection = torch.from_numpy(stencil.copy())[None, None].float()/255
                with torch.inference_mode():
                    result = lama_model(lama_path())(src, selection)[0].permute(1, 2, 0).clamp(0, 1).mul(255).byte().numpy()
            else:
                result = np.asarray(diffusion_model(diffusion_path())(
                    prompt=prompt or "Restore the natural scene behind the lettering, continuing existing objects, light and detail.",
                    negative_prompt="letters, text, captions, blurred patches", strength=.9,
                    image=Image.fromarray(padded), mask_image=Image.fromarray(stencil),
                    height=padded.shape[0], width=padded.shape[1],
                ).images[0].convert("RGB"))
    except (ImportError, RuntimeError, OSError, ValueError) as exc:
        raise ImageError(f"{method} could not run. Check its installation or select Local.") from exc
    return result[:rgb.shape[0], :rgb.shape[1]].copy()


def highpass(rgb):
    values = rgb.astype(np.float32)
    return values - cv2.GaussianBlur(values, (0, 0), 3)


@lru_cache(1)
def face_detector():
    return cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")


def crosses_face(rgb, mask):
    with MODEL_LOCK:
        faces = face_detector().detectMultiScale(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 1.15, 5, minSize=(30, 30))
    return any(mask[y:y+h, x:x+w].any() for x, y, w, h in faces)


def crosses_contour(rgb, mask):
    """Find a long visible contour interrupted by the approved lettering."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 70, 150)
    edges[cv2.dilate(mask, ellipse(3)) > 0] = 0
    segments = cv2.HoughLinesP(edges, 1, np.pi/180, 35, minLineLength=55, maxLineGap=24)
    if segments is None:
        return False
    for x1, y1, x2, y2 in segments[:120, 0]:
        steps = max(abs(int(x2-x1)), abs(int(y2-y1))) + 1
        xs = np.linspace(x1, x2, steps).round().astype(int)
        ys = np.linspace(y1, y2, steps).round().astype(int)
        covered = np.flatnonzero(mask[ys, xs])
        if len(covered) >= 4 and covered[0] > 10 and covered[-1] < steps-10:
            return True
    return False


def fill_tile(image, mask, engine, prompt, seed):
    rgb = np.ascontiguousarray(image[:, :, :3])
    selected = mask.astype(bool)
    ring = (cv2.dilate(mask, ellipse(22)) > 0) & ~selected & (image[:, :, 3] > 0)
    if not np.any(ring):
        raise ImageError("Leave nearby visible background around the selection.")
    residual = highpass(rgb)
    # Exclude the immediate ink boundary from reference grain.
    clean_ring = ring & (cv2.dilate(mask, ellipse(5)) == 0)
    if clean_ring.any():
        ring = clean_ring
    reference = residual[ring]
    sigma = reference.std(axis=0)
    method = "Local"
    if engine == "diffusion" or (engine == "auto" and diffusion_path()
                                 and (prompt.strip() or crosses_face(rgb, mask) or crosses_contour(rgb, mask))):
        if not diffusion_path():
            raise ImageError("Set FRAMECRAFT_SD_MODEL to a local diffusion inpainting model.")
        method = "Diffusion"
    elif engine == "lama" or (engine == "auto" and sigma.mean() > 5 and lama_path()):
        if not lama_path():
            raise ImageError("Install big-lama.pt to use LaMa.")
        method = "LaMa"
    rng = np.random.default_rng(seed)
    if method == "Local":
        # Grain is matched below with smooth noise; copying single ring pixels in gave bright speckles.
        fill = cv2.inpaint(rgb, mask, 9, cv2.INPAINT_TELEA).astype(np.float32)
    else:
        fill = model_fill(rgb, mask, method, prompt).astype(np.float32)
        # Match corresponding known pixels to avoid flattening the structure behind the letters.
        ref, predicted = rgb[ring].astype(np.float32), fill[ring]
        gain = np.clip(ref.std(axis=0) / np.maximum(predicted.std(axis=0), 1), .7, 1.4)
        fill[selected] = (fill[selected] - predicted.mean(axis=0)) * gain + ref.mean(axis=0)
    # Full fill inside, a short ramp only at the mask's own edge (a blurred mask left half the
    # letter's glow in the outer pixels as a ghost outline).
    inside = cv2.distanceTransform(selected.astype(np.uint8), cv2.DIST_L2, 3)
    edge = np.clip(0.5 + inside / 4, 0, 1).astype(np.float32)[selected, None]
    output = image.copy()
    output[selected, :3] = np.clip(rgb[selected]*(1-edge) + fill[selected]*edge, 0, 255).round().astype(np.uint8)
    if np.any(image[:, :, 3] != 255):
        alpha = image[:, :, 3].copy()
        repaired = cv2.inpaint(alpha, mask, 7, cv2.INPAINT_TELEA)
        weight = edge[:, 0]
        output[selected, 3] = np.rint(alpha[selected]*(1-weight)+repaired[selected]*weight).astype(np.uint8)
    interior = cv2.erode(mask, ellipse(2)) > 0
    current = highpass(output[:, :, :3])[interior if interior.any() else selected].std(axis=0)
    noise = np.where(current < .7*sigma, np.sqrt(np.maximum(sigma**2-current**2, 0)), 0)
    if noise.any():
        values = output[selected, :3].astype(np.float32) + rng.normal(size=(selected.sum(), 3))*noise*edge
        output[selected, :3] = np.clip(values, 0, 255).round().astype(np.uint8)
    return output, method


def clusters(mask):
    # Group neighboring glyphs so distant captions use independent context and texture statistics.
    linked = cv2.dilate(mask, ellipse(12))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(linked)
    for index, (x, y, w, h, area) in enumerate(stats[1:], 1):
        yield int(x), int(y), int(w), int(h), labels[y:y+h, x:x+w] == index


def restore(image, mask, engine, prompt="", seed=0, language="eng"):
    if mask.shape != image.shape[:2] or not mask.any() or np.all(mask):
        raise ImageError("Review the mask and leave some surrounding background.")
    if engine not in {"auto", "local", "lama", "diffusion", "photopea"}:
        raise ImageError("Unknown restore method.")
    with (photopea_session() if engine == "photopea" else nullcontext()) as editor_fill:
        return _restore_regions(image, mask, engine, prompt, seed, language, editor_fill)


def _restore_regions(image, mask, engine, prompt, seed, language, editor_fill):
    output = image.copy()
    methods, warnings = set(), set()
    for x, y, w, h, members in clusters(mask):
        approved = mask[y:y+h, x:x+w] * members
        if not approved.any():
            continue
        # Reserve one boundary pixel for a single retry, inside the reviewed mask.
        first = cv2.erode(approved, ellipse(1))
        if not first.any():
            first = approved
        def render(stencil, attempt):
            for dy in range(0, h, 1792):
                for dx in range(0, w, 1792):
                    a, b = x+dx, y+dy
                    c, d = min(x+w, a+1792), min(y+h, b+1792)
                    if not np.any(stencil[dy:dy+d-b, dx:dx+c-a]):
                        continue
                    l, t = max(0, a-128), max(0, b-128)
                    r, bot = min(image.shape[1], c+128), min(image.shape[0], d+128)
                    tile = np.zeros((bot-t, r-l), np.uint8)
                    il, it, ir, ib = max(l, x), max(t, y), min(r, x+w), min(bot, y+h)
                    tile[it-t:ib-t, il-l:ir-l] = stencil[it-y:ib-y, il-x:ir-x]
                    crop = image[t:bot,l:r]
                    if editor_fill:
                        restored, method = editor_fill(crop, tile), "Photopea Content-Aware Fill"
                    else:
                        restored, method = fill_tile(crop, tile, engine, prompt, seed+dx+dy+attempt)
                    methods.add(method)
                    core = tile[b-t:d-t, a-l:c-l] > 0
                    output[b:d,a:c][core] = restored[b-t:d-t,a-l:c-l][core]
        stencils = (approved,) if editor_fill else (first, approved)
        for attempt, stencil in enumerate(stencils):
            render(stencil, attempt)
            try:
                hits = detect_text(encode_png(output[y:y+h, x:x+w]), language, "word", min_confidence=65)
            except ImageError:
                warnings.add("OCR verification unavailable.")
                break
            if not any(approved[hit["y"]:hit["y"]+hit["h"], hit["x"]:hit["x"]+hit["w"]].any() for hit in hits):
                break
            if attempt == len(stencils) - 1:
                warnings.add("OCR still sees possible text. Review the mask and redo this area.")
    return output, sorted(methods), sorted(warnings)


def erase_api(action, raw, payload, decode):
    image, profile = load_source(raw)
    if action in {"detect", "mask"}:
        if action == "detect":
            boxes, detector = candidates(image, payload.get("language", "eng"))
        else:
            boxes, detector = [payload["box"]], "Manual"
        result = []
        for box in boxes:
            x, y, mask = glyph_mask(image, box, int(np.clip(int(payload.get("threshold", 28)), 5, 100)),
                                    int(np.clip(int(payload.get("radius", 4)), 1, 8)), payload.get("ink"))
            if mask.any():
                result.append(dict(box=box, x=x, y=y, mask=base64.b64encode(encode_png(mask)).decode()))
        return {"regions": result, "detector": detector}
    if action == "export":
        for patch in payload["patches"]:
            x, y, right, bottom = rect(patch, image.shape)
            with Image.open(io.BytesIO(decode(patch["rgba"]))) as tile, Image.open(io.BytesIO(decode(patch["mask"]))) as stencil:
                if tile.size != (right-x, bottom-y) or stencil.size != tile.size:
                    raise ImageError("The edit patch dimensions differ from the selection.")
                selected = np.asarray(stencil.convert("L")) > 0
                image[y:bottom, x:right][selected] = np.asarray(tile.convert("RGBA"))[selected]
        stream = io.BytesIO()
        Image.fromarray(image).save(stream, "PNG", icc_profile=profile)
        return {"png": base64.b64encode(stream.getvalue()).decode()}
    def read_mask(name):
        with Image.open(io.BytesIO(decode(payload.get(name)))) as data:
            if data.size != (image.shape[1], image.shape[0]):
                raise ImageError("Mask dimensions differ from the original.")
            return (np.asarray(data.convert("L")) >= 128).astype(np.uint8)*255
    if payload.get("engine") == "ai":
        from ai_erase import LABEL, ai_restore
        mask = read_mask("mask") if "mask" in payload else None
        texts = [str(text)[:80] for text in payload.get("texts") or [] if isinstance(text, str)][:20]
        restored, mask = ai_restore(image, mask, str(payload.get("prompt", ""))[:600], texts,
                                    exact=mask is not None and bool(payload.get("exact")))
        methods, warnings = [LABEL if mask.any() else "AI returned no visible text edits"], []
    else:
        mask = read_mask("mask")
        restored, methods, warnings = restore(image, mask, payload.get("engine", "auto"), str(payload.get("prompt", ""))[:600],
                                              int(payload.get("seed", 0)) & 0xffffffff, payload.get("language", "eng"))
    patches = []
    for x, y, w, h, members in clusters(mask):
        selected = mask[y:y+h, x:x+w] * members
        def encoded(array):
            return base64.b64encode(encode_png(array)).decode()
        patches.append(dict(x=x, y=y, w=w, h=h, mask=encoded(selected), rgba=encoded(restored[y:y+h, x:x+w])))
    return {"patches": patches, "methods": methods, "warnings": warnings}
