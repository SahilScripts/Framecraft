"""Text detection and masked restoration at the source image dimensions."""

import base64
import csv
import io
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from collections import defaultdict

import cv2
import numpy as np
from PIL import Image

MAX_PIXELS = 24_000_000
PNG = b"\x89PNG\r\n\x1a\n"


class ImageError(ValueError):
    pass


def png_array(raw):
    try:
        if not raw.startswith(PNG):
            raise ImageError("The editor expects a PNG image.")
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ImageError("Choose an image below 24 megapixels.")
            return np.array(image.convert("RGBA"))
    except (OSError, Image.DecompressionBombError) as error:
        raise ImageError("This image could not be decoded.") from error


def encode_png(array):
    buffer = io.BytesIO()
    Image.fromarray(array).save(buffer, format="PNG")
    return buffer.getvalue()


def detect_text(raw, language, grouping, min_confidence=20, page_mode=11):
    if not isinstance(language, str) or not re.fullmatch(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+){0,4}", language):
        raise ImageError("Enter an installed OCR language code, such as eng.")
    image = png_array(raw)
    height, width = image.shape[:2]
    scale = min(2, 2200 / max(height, width))
    background = np.full(image.shape[:2] + (3,), 255, np.uint8)
    rgb = np.where(image[:, :, 3:4] > 0, image[:, :, :3], background)
    resized = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", language, "--psm", str(page_mode), "tsv"],
            input=encode_png(resized), capture_output=True, timeout=35, check=True,
        )
    except FileNotFoundError as error:
        raise ImageError("Install Tesseract for auto-detection, or draw a text box manually.") from error
    except subprocess.CalledProcessError as error:
        raise ImageError("OCR could not read this image with that language. Choose an installed language or draw a box.") from error
    except subprocess.TimeoutExpired as error:
        raise ImageError("Text detection timed out. Try a smaller image or draw a box.") from error
    if b"Failed loading language" in result.stderr:
        raise ImageError("At least one selected OCR language is missing. Choose an installed language.")

    lines = defaultdict(list)
    for row in csv.DictReader(result.stdout.decode("utf-8", "replace").splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
        label = (row.get("text") or "").strip()
        if row["level"] != "5" or not label or float(row["conf"]) < min_confidence or (min_confidence >= 65 and not any(c.isalnum() for c in label)):
            continue
        x, y, w, h = (int(row[key]) for key in ("left", "top", "width", "height"))
        key = tuple(row[field] for field in ("block_num", "par_num", "line_num"))
        lines[key].append({"x": round(x / scale), "y": round(y / scale), "w": max(1, round(w / scale)),
                           "h": max(1, round(h / scale)), "text": label})

    if grouping == "word":
        return [word for words in lines.values() for word in words][:100]
    regions = []
    for words in lines.values():
        x = min(word["x"] for word in words)
        y = min(word["y"] for word in words)
        right = max(word["x"] + word["w"] for word in words)
        bottom = max(word["y"] + word["h"] for word in words)
        regions.append(dict(x=x, y=y, w=right - x, h=bottom - y, text=" ".join(word["text"] for word in words)))
    return regions[:100]


def repair(raw, mask_raw, engine, boxes=None):
    image = png_array(raw)
    mask_image = png_array(mask_raw)
    if image.shape != mask_image.shape:
        raise ImageError("The mask must match the image dimensions.")
    mask = (mask_image[:, :, 0] >= 128).astype(np.uint8) * 255
    if not np.any(mask):
        raise ImageError("Select some text or paint over it first.")
    if np.all(mask):
        raise ImageError("Leave some of the background around the selected area.")
    # Text boxes are only where to look: inside them, erase just the letters (and their glow),
    # so the picture between and around the letters is never repainted.
    mask = refine_to_glyphs(image, mask, boxes or [])
    if engine == "cloud":
        return encode_png(cloud_repair(image, mask))
    if engine not in {"local", "smooth"}:
        raise ImageError("Choose a supported restoration method.")
    return encode_png(local_repair(image, mask, engine))


def _ellipse(radius):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius * 2 + 1,) * 2)


def letter_pixels(rgb, threshold=28, kernel=41):
    """Pixels that differ sharply from the local background: thin strokes such as letters.

    A median blur wider than a stroke erases letters but keeps the picture's broad tones, so the
    difference from it is the lettering (light-on-dark or dark-on-light), not the scene."""
    gray = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY)
    background = cv2.medianBlur(gray, max(3, int(kernel) | 1))
    found = (np.abs(gray.astype(np.int16) - background.astype(np.int16)) >= threshold).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(found)
    keep = stats[:, cv2.CC_STAT_AREA] >= 6  # Paint specks and noise are not letters.
    keep[0] = False
    return keep[labels]


def refine_to_glyphs(image, mask, boxes, threshold=28, grow=5):
    """Within each text box, keep only the letters, grown by `grow` px for anti-aliasing and glow.

    Brush strokes outside the boxes stay as painted. A box where no letters stand out (a
    low-contrast logo, say) is kept whole, as before."""
    if not boxes:
        return mask
    rgb = np.ascontiguousarray(image[:, :, :3])
    height, width = mask.shape
    out = mask.copy()
    for box in boxes:
        try:
            x, y, w, h = (int(round(float(box[key]))) for key in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            continue
        x1, y1, x2, y2 = max(0, x), max(0, y), min(width, x + w), min(height, y + h)
        if x1 >= x2 or y1 >= y2:
            continue
        selected = mask[y1:y2, x1:x2] > 0
        if not selected.any():
            continue
        # Look a little beyond the box so the median sees real background around the letters.
        cx1, cy1, cx2, cy2 = max(0, x1 - 24), max(0, y1 - 24), min(width, x2 + 24), min(height, y2 + 24)
        kernel = int(np.clip((y2 - y1) * 0.75, 31, 51))
        letters = letter_pixels(rgb[cy1:cy2, cx1:cx2], threshold, kernel)[y1 - cy1:y2 - cy1, x1 - cx1:x2 - cx1] & selected
        if letters.sum() < 12:
            continue  # Nothing letter-like here: keep the whole selection.
        grown = cv2.dilate(letters.astype(np.uint8) * 255, _ellipse(grow)) > 0
        region = out[y1:y2, x1:x2]
        region[selected & ~grown] = 0
    return out


def local_repair(image, mask, engine, seed=0):
    """Rebuild the masked pixels from their surroundings, add back the picture's grain, and leave
    every pixel outside the mask exactly as it was."""
    rgb = np.ascontiguousarray(image[:, :, :3])
    output = image.copy()
    selected = mask > 0
    color = cv2.inpaint(rgb, mask, 9, cv2.INPAINT_TELEA if engine == "local" else cv2.INPAINT_NS).astype(np.float32)
    # Inpainting is smoother than paint or photo: match the grain of a ring around the mask.
    ring = (cv2.dilate(mask, _ellipse(22)) > 0) & (cv2.dilate(mask, _ellipse(5)) == 0)
    if ring.any():
        values = rgb.astype(np.float32)
        sigma = (values - cv2.GaussianBlur(values, (0, 0), 3))[ring].std(axis=0)
        current = (color - cv2.GaussianBlur(color, (0, 0), 3))[selected].std(axis=0)
        noise = np.sqrt(np.maximum(sigma ** 2 - current ** 2, 0))
        if noise.any():
            color[selected] += np.random.default_rng(seed).normal(size=(int(selected.sum()), 3)) * noise
    # Soften only the inner edge of the mask; outside it nothing changes.
    inside = cv2.distanceTransform(selected.astype(np.uint8), cv2.DIST_L2, 3)
    weight = np.clip(0.5 + inside / 4, 0, 1)[selected, None]
    output[selected, :3] = np.clip(rgb[selected] * (1 - weight) + color[selected] * weight, 0, 255).round().astype(np.uint8)
    if not np.all(image[:, :, 3] == 255):
        alpha = cv2.inpaint(np.ascontiguousarray(image[:, :, 3]), mask, 4, cv2.INPAINT_TELEA)
        output[selected, 3] = alpha[selected]
    return output


def cloud_key():
    return os.environ.get("FRAMECRAFT_OPENAI_KEY", "").strip()


def cloud_repair(image, mask):
    key = cloud_key()
    if not key:
        raise ImageError("Set FRAMECRAFT_OPENAI_KEY in this project's environment to enable AI Restore.")
    left, top, width, height = cv2.boundingRect(mask)
    source_height, source_width = mask.shape
    margin = max(90, int(max(width, height) * 0.35))
    x1, y1 = max(0, left - margin), max(0, top - margin)
    x2, y2 = min(source_width, left + width + margin), min(source_height, top + height + margin)
    patch = image[y1:y2, x1:x2]
    selected = mask[y1:y2, x1:x2] > 0
    h, w = selected.shape
    # Pad the crop toward a supported model aspect ratio before resizing it.
    padded_w, padded_h = max(w, (h + 2) // 3), max(h, (w + 2) // 3)
    patch = np.pad(patch, ((0, padded_h - h), (0, padded_w - w), (0, 0)), mode="edge")
    editable = np.pad(selected, ((0, padded_h - h), (0, padded_w - w)))
    scale = min(2304 / max(padded_w, padded_h), max(1, (800_000 / (padded_w * padded_h)) ** .5))
    target = tuple(max(16, round(dimension * scale / 16) * 16) for dimension in (padded_w, padded_h))
    if max(target) > 3 * min(target):
        target = (max(target[0], ((target[1] + 47) // 48) * 16),
                  max(target[1], ((target[0] + 47) // 48) * 16))
    resized = cv2.resize(patch, target, interpolation=cv2.INTER_CUBIC)
    stencil = np.zeros_like(resized)
    stencil[:, :, 3] = 255 - cv2.resize(editable.astype(np.uint8) * 255, target, interpolation=cv2.INTER_NEAREST)
    model = os.environ.get("FRAMECRAFT_IMAGE_MODEL", "").strip() or "gpt-image-2"
    payload = {
        "model": model, "quality": "high", "size": f"{target[0]}x{target[1]}",
        "prompt": ("Restore the scene behind the text only in the transparent masked portions. Remove every marked "
                   "letter, its outlines and shadows. Continue nearby texture, lighting, contours, perspective and "
                   "grain into the masked pixels. Preserve the crop composition and geometry. Add no new text."),
        "images": [{"image_url": "data:image/png;base64," + base64.b64encode(encode_png(resized)).decode()}],
        "mask": {"image_url": "data:image/png;base64," + base64.b64encode(encode_png(stencil)).decode()},
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/images/edits", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            result = json.load(response)
        restored = png_array(base64.b64decode(result["data"][0]["b64_json"]))
    except urllib.error.HTTPError as error:
        details = {401: "Check the API key.", 403: "Check the project's model access.",
                   429: "Check the project's rate limits and billing."}.get(error.code, "Try a smaller selection or Local Restore.")
        raise ImageError(f"AI Restore returned HTTP {error.code}. {details}") from error
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as error:
        raise ImageError("AI Restore could not return an image. Retry or choose Local Restore.") from error

    restored = cv2.resize(restored, (padded_w, padded_h), interpolation=cv2.INTER_CUBIC)[:h, :w]
    output = image.copy()
    output[y1:y2, x1:x2][selected, :3] = restored[selected, :3]
    return output
