"""Find burned-in captions through a whole video from one marked frame.

The user marks the caption area on a frame where a caption shows. From that frame we learn the caption's ink
colour, stroke thickness and text height (plus a backing box, if it has one). Then for every frame:
  * ink pixels  = thin strokes in that colour inside the area;
  * text boxes  = macOS Vision's text detector (works for any script; misses some frames on busy backgrounds).
Frames are split wherever the ink pattern changes (a new caption). A stretch counts as a caption when Vision
confirms text on enough of its frames; its mask is the ink seen in most of its frames, so moving background
whites (beards, shirts) drop out and the mask holds still while the caption does.
"""
import json
import os
import platform
import struct
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent


def ellipse(radius):
    radius = max(1, int(round(radius)))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius*2+1,)*2)


@lru_cache(1)
def detector_binary():
    if platform.system() != "Darwin":
        return None
    source = HERE/"video_tools/caption_boxes.m"
    binary = HERE/".eraser-models/caption-boxes"
    if binary.exists() and binary.stat().st_mtime >= source.stat().st_mtime:
        return binary
    binary.parent.mkdir(exist_ok=True)
    sdks = sorted(Path("/Library/Developer/CommandLineTools/SDKs").glob("MacOSX*.*.sdk"), reverse=True)
    with tempfile.TemporaryDirectory(dir=binary.parent) as work:
        output = Path(work)/"caption-boxes"
        for sdk in [None, *sdks]:
            options = ["-isysroot", str(sdk)] if sdk else []
            try:
                run = subprocess.run(["clang", *options, "-O2", "-fobjc-arc", "-framework", "Vision", "-framework", "Foundation",
                                      "-framework", "CoreGraphics", str(source), "-o", str(output)], capture_output=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                break
            if run.returncode == 0:
                os.replace(output, binary)
                return binary
    return None


class TextBoxes:
    """A long-running Vision text detector; boxes come back in crop pixels."""
    def __init__(self):
        binary = detector_binary()
        self.process = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE) if binary else None

    def __call__(self, rgb):
        if not self.process:
            return []
        h, w = rgb.shape[:2]
        ok, png = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_PNG_COMPRESSION, 1])
        self.process.stdin.write(struct.pack("<I", len(png)) + png.tobytes())
        self.process.stdin.flush()
        return [(round(x*w), round(y*h), round(bw*w), round(bh*h)) for x, y, bw, bh in json.loads(self.process.stdout.readline())]

    def close(self):
        if self.process:
            self.process.stdin.close()
            self.process.wait(timeout=10)


def contrast(gray, height):
    k = int(np.clip(height, 15, 61)) | 1
    return gray.astype(np.int16) - cv2.medianBlur(gray, k).astype(np.int16)


def learn(rgb, boxes):
    """rgb: the marked area on a frame showing a caption. Returns the caption's profile or None."""
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    text = np.zeros((h, w), bool)
    usable = [b for b in boxes if b[2] > b[3] * .8]
    for x, y, bw, bh in usable or [(0, 0, w, h)]:
        text[y:y+bh, x:x+bw] = True
    height = float(np.median([b[3] for b in usable])) if usable else h / 3
    diff = contrast(gray, height)
    strong = text & (np.abs(diff) >= 28)
    if strong.sum() < 30:
        return None
    # The ink is the colour that repeats most among the strong strokes. Outlined captions (white fill, black
    # outline) have two: both are taken, so the whole letter goes.
    def dominant(pool):
        quant = rgb[pool].astype(np.int32) // 24
        codes, counts = np.unique(quant[:, 0]*121 + quant[:, 1]*11 + quant[:, 2], return_counts=True)
        members = quant[:, 0]*121 + quant[:, 1]*11 + quant[:, 2] == codes[counts.argmax()]
        return np.median(rgb[pool][members], axis=0).tolist(), int(counts.max())
    inks = []
    for sign in (1, -1):
        pool = strong & ((diff > 0) if sign > 0 else (diff < 0))
        if pool.sum() >= 30:
            colour, count = dominant(pool)
            inks.append((count, colour, sign))
    inks.sort(reverse=True)
    inks = [ink for ink in inks if ink[0] >= .35 * inks[0][0]]
    profile = {"inks": [(colour, sign) for _, colour, sign in inks], "height": height, "tolerance": 24}
    mask = ink_mask(rgb, profile, gray, stroke=None)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    thick = []
    distance = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)
    for index in range(1, count):
        if stats[index, cv2.CC_STAT_AREA] >= 12:
            thick.append(distance[labels == index].max())
    if not thick:
        return None
    profile["stroke"] = float(np.percentile(thick, 90))
    ink = ink_mask(rgb, profile, gray)
    profile["pixels"] = int(ink.sum())
    lines = text_lines(ink, height, profile["stroke"])[0] or usable
    if not lines:
        return None
    line = max(lines, key=lambda b: b[2] * b[3])
    # Tight line box from its own strokes (text_lines adds room for marks above and below).
    ys, xs = np.nonzero(letters(ink, text_lines(ink, height, profile["stroke"])[1], line, height))
    tight = (int(xs.min()), int(ys.min()), int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1) if xs.size else line
    profile["backing"] = backing(gray, ink, tight, height)
    strokes = letters(ink, text_lines(ink, height, profile["stroke"])[1], line, height)
    profile["halo"] = halo(gray, strokes, tight, height)
    return profile


def halo(gray, strokes, box, height):
    """How far an outline or drop shadow reaches past the letters: walk out in rings until the shade matches
    the background further away. Anything left behind would be redrawn as ghost letters by the fill."""
    if not strokes.any():
        return 0
    x, y, w, h = box
    reach = int(height * .7)
    y1, y2, x1, x2 = max(0, y - reach), min(gray.shape[0], y + h + reach), max(0, x - reach), min(gray.shape[1], x + w + reach)
    distance = cv2.distanceTransform((~strokes[y1:y2, x1:x2]).astype(np.uint8), cv2.DIST_L2, 3)
    part = gray[y1:y2, x1:x2]
    far = part[(distance > height * .5) & (distance <= reach)]
    if far.size < 50:
        return 0
    background = float(np.median(far))
    run = 0
    for d in range(1, int(height * .5)):
        ring = part[(distance > d - 1) & (distance <= d)]
        # Three rings in a row at the background shade (the edge itself can pass through it on the way).
        run = run + 1 if ring.size and abs(float(np.median(ring)) - background) < 12 else 0
        if run == 3:
            return d - 1
    return int(height * .5)


def ink_mask(rgb, profile, gray=None, stroke="profile"):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if gray is None else gray
    diff = contrast(gray, profile["height"])
    mask = np.zeros(gray.shape, bool)
    for colour, sign in profile["inks"]:
        near = np.max(np.abs(rgb.astype(np.int16) - np.array(colour, np.int16)), axis=2) < profile["tolerance"]
        mask |= near & (diff * sign > 10)
    if stroke and profile.get("stroke"):
        # Drop blobs thicker than the caption's strokes (shirts, walls, sky).
        thick = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, ellipse(profile["stroke"] * 1.6)) > 0
        mask &= ~cv2.dilate(thick.astype(np.uint8), ellipse(2)).astype(bool)
    return mask


def backing(gray, ink, box, height):
    """A caption box behind the letters (semi-transparent dark or a solid card): its margins around the text line,
    found by walking out from the line until the shade changes. None when there is no box."""
    x, y, w, h = box
    rows, cols = gray.shape
    letters = cv2.dilate(ink.astype(np.uint8), ellipse(3)) > 0
    inner = gray[y:y+h, x:x+w][~letters[y:y+h, x:x+w]]
    if inner.size < 50:
        return None
    shade = float(np.median(inner))
    limit = int(height * 1.5)
    def walk(segment):
        for step, values in enumerate(segment, 1):
            if values.size and abs(float(np.median(values)) - shade) > 28:
                return step - 1, float(np.median(values))
        return None, None
    top, a = walk(gray[y-d, x:x+w] for d in range(1, min(limit, y) + 1))
    bottom, b = walk(gray[y+h-1+d, x:x+w] for d in range(1, min(limit, rows-y-h) + 1))
    left, c = walk(gray[y:y+h, x-d] for d in range(1, min(limit, x) + 1))
    right, e = walk(gray[y:y+h, x+w-1+d] for d in range(1, min(limit, cols-x-w) + 1))
    if None in (top, bottom, left, right):
        return None
    side, cap = max(left, right), max(top, bottom)       # boxes are drawn evenly around the text
    return [side, cap, side, cap]


def text_lines(ink, height, stroke):
    """Boxes of caption-like lines in an ink mask. Words of a line join into long horizontal runs; a vertical
    chain (beads, a beard) or scattered blobs (a crowd) does not."""
    closed = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE,
                              cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(height * .45)), 1)))
    long = cv2.morphologyEx(closed, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(5, int(height * 1.2)), 1)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(long)
    found = []
    rows, cols = ink.shape
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index])
        if not (.12 * height <= h <= 1.3 * height and area >= .5 * w * max(1, height * .12)):
            continue
        top, bottom = max(0, y - int(height * .55)), min(rows, y + h + int(height * .55))
        part = ink[top:bottom, x:x+w]
        if not .05 <= part.mean() <= .55:
            continue
        found.append((x, top, w, bottom - top))
    return found, long > 0


def letters(ink, core, box, height):
    """The line's own strokes: pieces joined to its long runs, plus small marks (dots, matras) within its width.
    Things that only pass by (pearls, shirt edges beside the line) are left out."""
    x, y, w, h = box
    pad, side = int(height * .2), int(height * .9)
    top, left = max(0, y - pad), max(0, x - side)
    part = ink[top:y+h+pad, left:x+w+side].astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(part, connectivity=8)
    if count < 2:
        return np.zeros(ink.shape, bool)
    touches = np.bincount(labels[core[top:y+h+pad, left:x+w+side]], minlength=count) > 0
    touches[0] = False
    picked = touches.copy()
    if touches.any():
        xs = stats[touches, cv2.CC_STAT_LEFT]
        x1, x2 = xs.min(), (xs + stats[touches, cv2.CC_STAT_WIDTH]).max()
        ys = stats[touches, cv2.CC_STAT_TOP]
        y1, y2 = ys.min(), (ys + stats[touches, cv2.CC_STAT_HEIGHT]).max()
        small = stats[:, cv2.CC_STAT_AREA] <= (height * .22) ** 2
        inside = (stats[:, cv2.CC_STAT_LEFT] >= x1) & (stats[:, cv2.CC_STAT_LEFT] + stats[:, cv2.CC_STAT_WIDTH] <= x2)
        near = (stats[:, cv2.CC_STAT_TOP] >= y1 - height * .35) & (stats[:, cv2.CC_STAT_TOP] + stats[:, cv2.CC_STAT_HEIGHT] <= y2 + height * .2)
        picked |= small & inside & near
        # End marks just past the line (। ! ? |): thin, upright, sitting in the line's rows.
        lefts, widths = stats[:, cv2.CC_STAT_LEFT], stats[:, cv2.CC_STAT_WIDTH]
        heights = stats[:, cv2.CC_STAT_HEIGHT]
        beside = ((lefts >= x2) & (lefts <= x2 + height * .8)) | ((lefts + widths <= x1) & (lefts + widths >= x1 - height * .8))
        upright = (widths <= height * .35) & (heights >= height * .3) & (heights <= height * 1.2)
        picked |= beside & upright & near
        picked[0] = False
    out = np.zeros(ink.shape, bool)
    out[top:y+h+pad, left:x+w+side] = picked[labels]
    return out


def overlap(a, b):
    w = max(0, min(a[0]+a[2], b[0]+b[2]) - max(a[0], b[0]))
    h = max(0, min(a[1]+a[3], b[1]+b[3]) - max(a[1], b[1]))
    return w * h / max(1, min(a[2]*a[3], b[2]*b[3]))


class MaskStream:
    """Feed the caption area of each frame in order; get back (index, mask or None) a few frames later.
    A line counts as a caption when it is found in at least 3 of the 5 frames around it (captions hold still)."""
    WINDOW, NEED = 2, 3
    DELAY = WINDOW + 1

    def __init__(self, profile, shape):
        self.profile, self.shape = profile, shape
        self.frames, self.raw, self.count = {}, {}, 0

    def push(self, rgb):
        index = self.count
        self.count += 1
        ink = ink_mask(rgb, self.profile)
        lines, core = text_lines(ink, self.profile["height"], self.profile["stroke"])
        self.frames[index] = (ink, lines, core)
        out = []
        if index - self.WINDOW >= 0:
            self._raw(index - self.WINDOW)
        if index - self.DELAY >= 0:
            out.append(self._final(index - self.DELAY))
        for old in [k for k in self.frames if k < index - 2*self.WINDOW - 2]:
            del self.frames[old]
        for old in [k for k in self.raw if k < index - 2*self.WINDOW - 2]:
            del self.raw[old]
        return out

    def flush(self):
        n = self.count
        for index in range(max(0, n - self.WINDOW), n):
            self._raw(index)
        return [self._final(index) for index in range(max(0, n - self.DELAY), n)]

    def _raw(self, index):
        height, stroke = self.profile["height"], self.profile["stroke"]
        ink, lines, core = self.frames[index]
        near = [self.frames[j][1] for j in range(index - self.WINDOW, index + self.WINDOW + 1) if j in self.frames]
        keep = [line for line in lines if sum(any(overlap(line, other) > .6 for other in found) for found in near)
                >= min(self.NEED, len(near))]
        if not keep:
            self.raw[index] = None
            return
        strokes = np.zeros(self.shape, bool)
        for line in keep:
            strokes |= letters(ink, core, line, height)
        mask = np.zeros(self.shape, np.uint8)
        if self.profile.get("backing"):
            ys, xs = np.nonzero(strokes)
            if xs.size:
                l, t, r, b = self.profile["backing"]
                mask[max(0, ys.min()-t-2):ys.max()+b+3, max(0, xs.min()-l-2):xs.max()+r+3] = 255   # one box per caption
        else:
            mask[strokes] = 255
            # Captions hold still; pearls, hair and cloth shift a little. Keep pixels inked in the frames around too.
            # (Either neighbour: on a caption's first and last frame only one of them shows the same caption.)
            around = [self.frames[j][0] for j in (index - 1, index + 1) if j in self.frames]
            if around:
                still = np.logical_or.reduce(around).astype(np.uint8)
                mask[~cv2.dilate(still, ellipse(1)).astype(bool)] = 0
            grow = max(3, stroke * 1.4 + 2)
            if self.profile.get("halo", 0) > grow:           # outlined letters: outline plus its soft drop shadow
                grow = self.profile["halo"] * 1.5
            mask = cv2.dilate(mask, ellipse(grow))
        self.raw[index] = mask if mask.any() else None

    def _final(self, index):
        mask = self.raw.get(index)
        if mask is None:                                     # fades: carry a neighbour's mask one frame out
            mask = self.raw.get(index - 1)
            if mask is None:
                mask = self.raw.get(index + 1)
        return index, mask
