"""AI text removal with Gemini 3.1 Flash Image (Nano Banana 2) and native-resolution paste-back.
An automatic edit uses the changed areas of Gemini's aligned reply. A caller can also supply a letter mask.

The server reads its gateway credentials from Framecraft's .env or the process environment."""
import base64
import contextvars
import io
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager

import cv2
import httpx
import numpy as np
from PIL import Image

from framecraft_config import project_settings
from imaging import ImageError

# Flash returns an edit in about 10 s; gemini-3-pro-image (Nano Banana Pro) thinks first and takes 2–3 min.
MODEL = os.getenv("FRAMECRAFT_AI_ERASE_MODEL", "gemini-3.1-flash-image")
LABEL = "Text removed with AI"
# Flash repaints freely on a bare "remove the text" prompt (it invented people and lamps), so spell out what must stay.
AUTO_PROMPT = ("Remove all the text, lettering, logos and graphic text badges from this image. Where they were, continue only "
               "the surrounding background: the same colours, grain and paper or photo texture, as if the text had never been "
               "placed there. Do not draw any new shapes, patterns, rays, glows, frames or graphics in those areas, and do not "
               "add any new people, body parts, objects, lamps or decorations. Keep everything else exactly as it is: the "
               "people, faces, hands, objects, colours, lighting, texture, composition and framing. Output the edited image only.")
LOG = logging.getLogger("framecraft.erase")
RATIOS = {"1:1": 1, "2:3": 2/3, "3:2": 3/2, "3:4": 3/4, "4:3": 4/3, "4:5": 4/5, "5:4": 5/4, "9:16": 9/16, "16:9": 16/9, "21:9": 21/9}


CURRENT_JOB = contextvars.ContextVar("framecraft_erase_job", default=None)


class Lane:
    """Give out Gemini turns in arrival order, a few at a time, so people sharing Framecraft wait in a queue
    instead of all hitting the gateway's rate limit at once."""

    def __init__(self, limit):
        self.limit = max(1, limit)
        self.changed = threading.Condition()
        self.waiting = []
        self.active = set()
        self.retrying = set()

    @contextmanager
    def turn(self, key):
        with self.changed:
            self.waiting.append(key)
            try:
                self.changed.wait_for(lambda: self.waiting[0] is key and len(self.active) < self.limit)
            finally:
                self.waiting.remove(key)
                self.changed.notify_all()
            self.active.add(key)
        try:
            yield
        finally:
            with self.changed:
                self.active.discard(key)
                self.retrying.discard(key)
                self.changed.notify_all()

    def backing_off(self, key, waiting):
        with self.changed:
            (self.retrying.add if waiting else self.retrying.discard)(key)

    def status(self, key):
        """What the browser shows while it polls: how many edits are ahead, or that Gemini asked us to wait."""
        with self.changed:
            for position, queued in enumerate(self.waiting):
                if queued == key:
                    return {"ahead": len(self.active) + position}
            return {"retrying": True} if key in self.retrying else {}


def concurrency():
    try:
        return int(os.getenv("FRAMECRAFT_AI_CONCURRENCY", "2"))
    except ValueError:
        return 2


LANE = Lane(concurrency())


def gateway():
    config = project_settings()
    url = (config.get("FRAMECRAFT_GATEWAY_URL") or "").strip().rstrip("/")
    key = (config.get("FRAMECRAFT_GATEWAY_API_KEY") or "").strip()
    return (url, key) if url.startswith("https://") and key else None


def ellipse(radius):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius*2+1,)*2)


class GatewayError(ImageError):
    def __init__(self, code, message=None):
        self.code = code
        if code in (408, 504, 522, 524):
            self.status = 504
            detail = f"Gemini’s gateway timed out (HTTP {code}). Try AI removal again."
        elif code == 429:
            self.status = 429
            detail = "Gemini’s gateway is busy. Try AI removal again in a minute."
        elif code == 401:
            self.status = 502
            detail = "The org gateway could not authenticate the request (HTTP 401). Check the server’s API key."
        elif code == 403:
            self.status = 502
            detail = "The org gateway denied access (HTTP 403). Ask the gateway administrator to check model permissions and access rules."
        else:
            self.status = 502
            detail = f"Gemini’s gateway could not complete the edit (HTTP {code})."
        super().__init__(message or detail)

    @classmethod
    def from_response(cls, response):
        if response.status_code != 403:
            return cls(response.status_code)
        # A Ray ID alone also appears on denials from the model provider.
        try:
            info = json.loads(next(response.iter_bytes(chunk_size=8192), b""))
        except (ValueError, httpx.HTTPError):
            info = None
        if not isinstance(info, dict):
            info = {}
        if str(info.get("error_code")) == "1010":
            detail = "Cloudflare blocked the gateway client (HTTP 403, error 1010)."
        elif response.headers.get("cf-mitigated") == "challenge":
            detail = "Cloudflare requested a browser check on the gateway API (HTTP 403)."
        else:
            return cls(403)
        ray = response.headers.get("cf-ray") or info.get("ray_id")
        if isinstance(ray, str) and re.fullmatch(r"[0-9a-fA-F]{16,32}(?:-[A-Z]{3})?", ray):
            detail += f" Ray ID: {ray}."
        return cls(403, detail + " Contact the gateway administrator.")


def model_request(rgb, prompt, compact):
    h, w = rgb.shape[:2]
    ratio = min(RATIOS, key=lambda name: abs(np.log(RATIOS[name] * h / w)))
    scale = min(1, (1280 if compact else 2048) / max(h, w))
    small = cv2.resize(rgb, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA) if scale < 1 else rgb
    stream = io.BytesIO()
    Image.fromarray(small).save(stream, "JPEG", quality=93)
    config = {"aspect_ratio": ratio}
    if not compact and max(h, w) > 1600:
        config["image_size"] = "2K"
    return {"model": f"vertex_ai/{MODEL}", "stream": True, "modalities": ["image", "text"], "image_config": config,
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode()}},
                {"type": "text", "text": prompt}]}]}


def reply_packets(response):
    if response.headers.get("content-type", "").partition(";")[0].strip().lower() != "text/event-stream":
        yield json.loads(response.read())
        return
    data = []
    deadline = time.monotonic() + 300
    for line in response.iter_lines():
        if time.monotonic() >= deadline:
            raise TimeoutError
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif not line and data:
            event = "\n".join(data)
            if event.strip() == "[DONE]":
                return
            yield json.loads(event)
            data.clear()
    if data:
        event = "\n".join(data)
        if event.strip() == "[DONE]":
            return
        yield json.loads(event)
    raise GatewayError(502, "The Gemini stream ended before the edit finished.")


def read_edit(response):
    last_image = None
    for packet in reply_packets(response):
        if error := packet.get("error"):
            code = error.get("code") if isinstance(error, dict) else None
            raise GatewayError(int(code) if str(code).isdigit() else 502)
        completed = False
        for choice in packet.get("choices") or []:
            finish = choice.get("finish_reason")
            if finish in {"content_filter", "safety"}:
                raise ImageError("Google’s safety filter blocked this picture. You can use Traditional for this image.")
            if finish == "length":
                raise GatewayError(502, "Gemini reached its output limit before the edit finished.")
            content = choice.get("delta") or choice.get("message") or {}
            for entry in content.get("images") or []:
                data = (entry.get("image_url") or {}).get("url", "")
                if data.startswith("data:image/"):
                    last_image = data
            if finish == "stop":
                completed = True
        if completed:
            break
    if last_image:
        with Image.open(io.BytesIO(base64.b64decode(last_image.partition(",")[2], validate=True))) as out:
            return np.asarray(out.convert("RGB"))
    raise GatewayError(502, "Gemini finished without returning an edited image. Try AI removal again.")


def fetch_edit(url, key, body):
    headers = {"Authorization": "Bearer " + key, "Accept": "text/event-stream, application/json"}
    try:
        with httpx.stream("POST", url + "/v1/chat/completions", json=body, headers=headers,
                          timeout=155, follow_redirects=False) as response:
            if not response.is_success:
                raise GatewayError.from_response(response)
            return read_edit(response)
    except ImageError:
        raise
    except (httpx.TimeoutException, TimeoutError) as error:
        raise GatewayError(504, "The connection timed out while waiting for Gemini’s edited image.") from error
    except httpx.ConnectError as error:
        raise GatewayError(502, "Could not reach the org gateway.") from error
    except (httpx.HTTPError, OSError, ValueError) as error:
        raise GatewayError(502, "The connection to Gemini ended without a readable edited image.") from error


def ask_model(rgb, prompt):
    access = gateway()
    if not access:
        raise ImageError("Set FRAMECRAFT_GATEWAY_URL and FRAMECRAFT_GATEWAY_API_KEY in Framecraft’s .env to enable AI removal.")
    key = CURRENT_JOB.get() or object()
    with LANE.turn(key):
        return attempts(access, rgb, prompt, key)


def attempts(access, rgb, prompt, key):
    compact = False
    # Google's shared capacity answers 429 even to a single edit, so "busy" gets more patient retries than other failures.
    for attempt, pause in enumerate((0, 10, 20, 30, 45), 1):
        if pause:
            LANE.backing_off(key, True)
            time.sleep(pause)
            LANE.backing_off(key, False)
        body = model_request(rgb, prompt, compact)
        started = time.monotonic()
        LOG.info("Gemini attempt=%d model=%s source=%dx%d output=%s", attempt, MODEL, rgb.shape[1], rgb.shape[0],
                 body["image_config"].get("image_size", "default"))
        try:
            return fetch_edit(*access, body)
        except GatewayError as error:
            LOG.warning("Gemini attempt=%d elapsed=%.1fs reason=%s", attempt, time.monotonic() - started, error)
            size_rejected = error.code == 400 and "image_size" in body["image_config"]
            transient = error.code in {408, 429, 500, 502, 503, 504, 520, 522, 524}
            if attempt == 5 or (attempt >= 3 and error.code != 429) or not (size_rejected or transient):
                raise
            if size_rejected or error.status == 504:
                compact = True


def align(painted, original, keep_out=None):
    """Line the AI picture up with the original: it comes back at its own size and a few pixels shifted."""
    h, w = original.shape[:2]
    fallback = cv2.resize(painted, (w, h), interpolation=cv2.INTER_AREA)
    if min(h, w, *painted.shape[:2]) < 32:
        return fallback
    orb = cv2.ORB_create(6000)
    features = (keep_out == 0).astype(np.uint8)*255 if keep_out is not None else None
    k0, d0 = orb.detectAndCompute(cv2.cvtColor(original, cv2.COLOR_RGB2GRAY), features)
    k1, d1 = orb.detectAndCompute(cv2.cvtColor(painted, cv2.COLOR_RGB2GRAY), None)
    if d0 is None or d1 is None or len(k0) < 30 or len(k1) < 30:
        return fallback
    matches = sorted(cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d1, d0), key=lambda m: m.distance)[:1500]
    if len(matches) < 30:
        return fallback
    source = np.float32([k1[m.queryIdx].pt for m in matches])
    target = np.float32([k0[m.trainIdx].pt for m in matches])
    matrix, inliers = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC, ransacReprojThreshold=2.0)
    expected = w / painted.shape[1]
    if matrix is None or inliers.sum() < 30 or abs(np.hypot(matrix[0, 0], matrix[1, 0]) / expected - 1) > .06:
        return fallback
    return cv2.warpAffine(painted, matrix, (w, h), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)


def changed_areas(original, painted):
    """Find missing ink while allowing for noise and small shifts in surviving artwork."""
    height, width = original.shape[:2]
    neighborhood = ellipse(max(1, min(8, round(min(height, width) / 128))))
    source = cv2.GaussianBlur(original, (3, 3), 0)
    reply = cv2.GaussianBlur(painted, (3, 3), 0)
    brighter = cv2.subtract(source, cv2.dilate(reply, neighborhood)).max(axis=2)
    darker = cv2.subtract(cv2.erode(reply, neighborhood), source).max(axis=2)
    delta = np.maximum(brighter, darker)
    sample = delta[::max(1, height//256), ::max(1, width//256)].astype(np.float32)
    median = np.median(sample)
    threshold = max(6, median + 4 * np.median(np.abs(sample - median)))
    return (delta > threshold).astype(np.uint8) * 255


def significant(mask):
    """Keep solid changed shapes such as letters, badges and logos. Drop the scattered specks where the model only
    redrew grain, hair or skin detail, so Automatic leaves faces and backgrounds on their original pixels."""
    h, w = mask.shape
    joined = cv2.dilate(mask, ellipse(2))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(joined)
    filled = np.bincount(labels[mask > 0], minlength=count)
    area = stats[:, cv2.CC_STAT_AREA]
    keep = (area >= max(80, h * w // 3000)) & (filled >= .45 * area)
    keep[0] = False
    return np.where(keep[labels], mask, 0).astype(np.uint8)


def grow_letters(mask):
    h, w = mask.shape
    # Grow the letters to take their soft shadow/outline too; size follows the lettering.
    count, _, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8))
    heights = stats[1:, cv2.CC_STAT_HEIGHT]
    radius = int(np.clip(round(.35 * np.median(heights)) if count > 1 else 8, 6, max(8, round(.04*max(h, w)))))
    return cv2.dilate(mask, ellipse(radius)), radius


def ai_restore(image, mask=None, hint="", texts=(), exact=False):
    """Return the edited RGBA image and the mask to paste onto the original.
    exact: the mask is a box or brush selection drawn by hand, so the paste stays inside it with only a thin soft edge."""
    rgb = np.ascontiguousarray(image[:, :, :3])
    if mask is None:
        painted = align(ask_model(rgb, AUTO_PROMPT), rgb)
        mask = significant(changed_areas(rgb, painted))
        mask[image[:, :, 3] == 0] = 0
        if not mask.any():
            return image, mask
        grown, radius = grow_letters(mask)
    else:
        if mask.shape != image.shape[:2] or not mask.any():
            raise ImageError("Select the text to remove first.")
        if exact:
            grown, radius = mask, max(2, round(max(mask.shape) / 500))
            prompt = AUTO_PROMPT + (f" The background behind the text: {hint.strip()}." if hint.strip() else "")
            painted = align(ask_model(rgb, prompt), rgb, cv2.dilate(grown, ellipse(radius * 3)))
            return paste(image, rgb, painted, mask, grown, radius, radius * 4)
        grown, radius = grow_letters(mask)
        words = " ".join(text.strip() for text in texts if text.strip())[:300]
        prompt = ((f'Remove the text "{words}" from this image.' if words else "Remove the text from this image.") +
                  " Fill the area where the letters and their shadows or outlines were with the background continuing naturally "
                  "behind them" + (f" ({hint.strip()})" if hint.strip() else "") +
                  ". Keep everything else exactly as it is: the people, faces, hands, objects, colours, lighting, brush or photo "
                  "texture, composition and framing. Do not add any new text, letters, logos or objects. Output the edited image only.")
        painted = align(ask_model(rgb, prompt), rgb, cv2.dilate(grown, ellipse(radius)))
    return paste(image, rgb, painted, mask, grown, radius)


def membrane(values, known):
    """Spread values from the known pixels smoothly across the rest (a push-pull pyramid, close to a Poisson membrane)."""
    levels, weights = [values * known[..., None]], [known]
    while min(weights[-1].shape) > 8:
        levels.append(cv2.pyrDown(levels[-1]))
        weights.append(cv2.pyrDown(weights[-1]))
    estimate = levels[-1] / np.maximum(weights[-1], 1e-6)[..., None]
    for level in range(len(levels) - 2, -1, -1):
        up = cv2.pyrUp(estimate, dstsize=weights[level].shape[::-1])
        trust = np.clip(weights[level] * 4, 0, 1)[..., None]
        estimate = trust * levels[level] / np.maximum(weights[level], 1e-6)[..., None] + (1 - trust) * up
    return estimate


def harmonize(rgb, painted, area, ring_width):
    """Make Gemini's fill meet the original without a visible edge: carry the colour and brightness difference measured
    just outside the area smoothly inward, then put back the film or paper grain that the model smooths away."""
    h, w = area.shape
    inside = area > 0
    ring = ((cv2.dilate(area, ellipse(max(ring_width, round(max(h, w) / 100)))) > 0) & ~inside).astype(np.float32)
    fill = painted.astype(np.float32)
    if ring.sum() < 50:
        return fill
    # The correction only carries tone, so it is worked out on a small copy and scaled back up.
    scale = min(1, 640 / max(h, w))
    small = (max(1, round(w * scale)), max(1, round(h * scale)))
    smooth = max(2, max(small) / 160)
    known = cv2.resize(ring, small, interpolation=cv2.INTER_AREA)
    gap = cv2.resize(rgb.astype(np.float32) - fill, small, interpolation=cv2.INTER_AREA)
    gap = cv2.GaussianBlur(gap * known[..., None], (0, 0), smooth) / np.maximum(cv2.GaussianBlur(known, (0, 0), smooth), 1e-3)[..., None]
    correction = cv2.GaussianBlur(membrane(gap, (known > .5).astype(np.float32)), (0, 0), smooth)
    fill += cv2.resize(correction, (w, h), interpolation=cv2.INTER_LINEAR)
    # Grain is measured per separate area, so a smooth sky and a textured wall each get their own.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(area, ellipse(12)))
    rng = np.random.default_rng(int(area.sum()) % 2**32)
    margin = max(ring_width * 2, 16)
    for index in range(1, count):
        x, y, bw, bh = stats[index, :4]
        x0, y0, x1, y1 = max(0, x - margin), max(0, y - margin), min(w, x + bw + margin), min(h, y + bh + margin)
        part = (labels[y0:y1, x0:x1] == index) & inside[y0:y1, x0:x1]
        around = (ring[y0:y1, x0:x1] > 0) & ~inside[y0:y1, x0:x1]
        if part.sum() < 100 or around.sum() < 100:
            continue
        def grain(pixels, where):
            detail = pixels - cv2.GaussianBlur(pixels, (0, 0), 1.2)
            return detail[where].std(axis=0)
        source = rgb[y0:y1, x0:x1].astype(np.float32)
        extra = np.sqrt(np.maximum(grain(source, around) ** 2 - grain(fill[y0:y1, x0:x1], part) ** 2, 0))
        if extra.max() > .5:
            noise = cv2.GaussianBlur(rng.standard_normal((y1 - y0, x1 - x0)).astype(np.float32), (0, 0), .9)
            noise /= max(float(noise.std()), 1e-6)
            fill[y0:y1, x0:x1][part] += noise[part][:, None] * extra
    return fill


def paste(image, rgb, painted, mask, grown, radius, ring_width=None):
    alpha = cv2.GaussianBlur(grown.astype(np.float32)/255, (0, 0), radius/2.5)
    alpha = np.maximum(alpha, (mask > 0).astype(np.float32))
    reach = cv2.dilate(grown, ellipse(max(1, round(radius))))
    fill = harmonize(rgb, painted, reach, ring_width or radius)
    blended = rgb.astype(np.float32) * (1 - alpha[..., None]) + fill * alpha[..., None]
    output = image.copy()
    output[:, :, :3] = np.clip(blended, 0, 255).round().astype(np.uint8)
    written = (alpha > 1/255).astype(np.uint8) * 255
    written[image[:, :, 3] == 0] = 0
    output[written == 0] = image[written == 0]
    return output, written
