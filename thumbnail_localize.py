"""Reflow approved Indic headlines into the original thumbnail's text panel."""
from functools import lru_cache
import re
import unicodedata
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np
from PIL import Image, ImageColor, ImageDraw, ImageFont, features

from imaging import ImageError, encode_png, png_array
from eraser import lama_path, model_fill

FONTS = Path(__file__).with_name("thumbnail_fonts")
SCRIPTS = {"Devanagari":0x900, "Bengali":0x980, "Tamil":0xB80, "Telugu":0xC00,
           "Kannada":0xC80, "Malayalam":0xD00}


def script_for(text):
    scripts = [name for name, start in SCRIPTS.items() if any(start <= ord(c) < start+128 for c in text)]
    if len(scripts) != 1:
        raise ImageError("Use one supported target script per headline, or use Line mode for other scripts.")
    for c in text:
        if c.isalpha() and not (SCRIPTS[scripts[0]] <= ord(c) < SCRIPTS[scripts[0]]+128 or "LATIN" in unicodedata.name(c,"")):
            raise ImageError("Use Line mode for this script combination.")
    return scripts[0]


def headline_font(script, language="Hindi"):
    if script == "Devanagari" and language.lower() in ("hindi", "hi"):
        return FONTS / "VesperLibre-Heavy.ttf"
    return FONTS / f"NotoSans{script}.ttf"


@lru_cache(maxsize=100)
def font_for(script, size, language="Hindi"):
    if not features.check_feature("raqm"):
        raise ImageError("Install Pillow with libraqm for shaped headline rendering.")
    font = ImageFont.truetype(str(headline_font(script, language)), size, layout_engine=ImageFont.Layout.RAQM)
    try:
        axes = font.get_variation_axes()
    except OSError:
        return font
    font.set_variation_by_axes([760 if b"weight" in axis["name"].lower() else axis["default"] for axis in axes])
    return font


def source_ink(crop):
    rgb = crop[:,:,:3].copy()
    h,w = rgb.shape[:2]
    radius = min(81,max(9,round(h*.16)|1))
    background = cv2.medianBlur(rgb,radius)
    delta = np.mean(np.abs(rgb.astype(np.int16)-background),axis=2)
    pixels = rgb[delta>37]
    if len(pixels)<12:
        raise ImageError("The box contains too little contrasting type. Tighten it around the original headline.")
    packed = (pixels[:,0].astype(int)//16)*256+(pixels[:,1].astype(int)//16)*16+pixels[:,2].astype(int)//16
    bins,counts = np.unique(packed,return_counts=True)
    candidates = []
    for i in counts.argsort()[::-1][:40]:
        color = np.median(pixels[packed==bins[i]],axis=0)
        if not candidates or all(np.linalg.norm(color-c)>42 for c in candidates):
            if counts[i] < counts.max()*.10:break
            candidates.append(color)
        if len(candidates)==6:break
    primary=candidates[0]
    # A fringe colour similar to the backdrop is rarely a second headline colour.
    surround=np.median(np.concatenate((rgb[0],rgb[-1],rgb[:,0],rgb[:,-1])),axis=0)
    sign=np.sign(primary.mean()-surround.mean())
    accents=[c for c in candidates[1:] if sign*(c.mean()-surround.mean())>35]
    colors=[primary,*accents[:2]]
    near=np.zeros((h,w),bool)
    for color in colors:
        near |= np.max(np.abs(rgb.astype(np.float32)-color),axis=2)<42
    # Find letters by colour, retaining components connected to local contrast.
    n,labels,stats,_=cv2.connectedComponentsWithStats(near.astype(np.uint8),8)
    seeds=np.bincount(labels[delta>32].ravel(),minlength=n)
    keep=(seeds>=2)&(stats[:,cv2.CC_STAT_AREA]>=3)
    keep[0]=False
    ink=keep[labels].astype(np.uint8)*255
    grow=max(3,min(13,round(h*.026)))
    mask=cv2.dilate(ink,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*grow+1,2*grow+1)))
    if not np.any(mask):raise ImageError("No lettering found in this box.")
    return mask,tuple(int(x) for x in primary),tuple(int(x) for x in (accents[0] if accents else primary)),ink


def headline_alignment(x, width, canvas_width):
    middle = (x + width / 2) / canvas_width
    return 'left' if middle < .44 else 'right' if middle > .56 else 'center'


def headline_guides(ink, x, y, canvas_width):
    """Measure visible ink before the cleanup mask is expanded to cover shadows."""
    h, w = ink.shape
    rows = np.flatnonzero(np.count_nonzero(ink, axis=1) >= max(2, round(w * .008)))
    bands = []
    spaces = []
    for band in np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1):
        if len(band) < max(3, h * .035):
            continue
        top, bottom = int(band[0]), int(band[-1]) + 1
        height = bottom - top
        columns = np.flatnonzero(np.count_nonzero(ink[top:bottom], axis=0) >= max(1, round(height * .025)))
        if len(columns) < 2:
            continue
        bands.append((x + int(columns[0]), y + top, x + int(columns[-1]) + 1, y + bottom))
        spaces.extend(int(d) for d in np.diff(columns) - 1 if .25 * height <= d <= .8 * height)
    if not bands:
        raise ImageError('Could not measure the headline. Select the printed letters more tightly.')
    left, top, right, bottom = zip(*bands)
    start, end = min(left), max(right)
    align = headline_alignment(start, end - start, canvas_width)
    # The common outer edge is more stable than punctuation or a single overhanging glyph.
    if align == 'right':
        end = round(float(np.median(right)))
    if align == 'left':
        start = round(float(np.median(left)))
    height = bottom[-1] - top[0]
    gaps = [b - a for a, b in zip(bottom, top[1:])]
    return dict(align=align, top=top[0], left=start, right=canvas_width-end, height=height,
                lineGap=round(float(np.median(gaps))) if gaps else round(height * .05),
                wordGap=round(float(np.median(spaces))) if spaces else None)


def restore_letters(patch,stencil):
    selected=stencil!=0
    # Solve a smooth continuation across flat panels; weight textured areas toward edge-aware fill.
    initial=cv2.inpaint(patch,stencil,5,cv2.INPAINT_NS).astype(np.float32)
    known=(~selected).astype(np.float32)
    def weighted(values,scale):
        weight=cv2.GaussianBlur(known,(0,0),scale)
        blur=cv2.GaussianBlur(values*known[:,:,None],(0,0),scale)
        return blur/np.maximum(weight[:,:,None],1e-5)
    rgb=patch.astype(np.float32)
    smooth=weighted(rgb,16)
    texture=np.sqrt(np.maximum(0,weighted(rgb*rgb,16)-smooth*smooth)).mean(2)
    ratio=np.clip((texture-3)/8,0,1)[:,:,None]
    fill=initial*ratio+smooth*(1-ratio)
    # Use texture measured on intact pixels (JPEG outlines of the masked letters distort this test).
    detail=np.abs(rgb-cv2.GaussianBlur(rgb,(0,0),2)).mean(2)
    safe=cv2.erode(known,np.ones((7,7),np.uint8))
    signal=cv2.GaussianBlur(detail*safe,(0,0),14)/np.maximum(cv2.GaussianBlur(safe,(0,0),14),1e-4)
    textured=(signal>1.8)&selected
    if lama_path() and np.count_nonzero(textured)>180:
        # Keep the network input bounded and apply its estimate only inside the original native mask.
        scale=min(1.,1024/max(patch.shape[:2]))
        patch_small=cv2.resize(patch,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA) if scale<1 else patch
        mask_small=cv2.resize(stencil,(patch_small.shape[1],patch_small.shape[0]),interpolation=cv2.INTER_AREA)
        prediction=model_fill(patch_small,((mask_small>0)*255).astype(np.uint8),"LaMa","")
        prediction=cv2.resize(prediction,(patch.shape[1],patch.shape[0]))
        weight=np.clip((signal-.8)/1.5,0,1)[:,:,None]
        fill=prediction*weight+fill*(1-weight)
    return np.clip(np.rint(fill),0,255).astype(np.uint8)


class InkLine(NamedTuple):
    width: int
    height: int
    baseline: int
    runs: list[tuple[str, int, int, int, int]]

    def layer(self, font, color, accent=None, span=None):
        image = Image.new('RGBA', (self.width, self.height), color)
        alpha = Image.new('L', image.size)
        draw = ImageDraw.Draw(alpha)
        for word, start, x, edge, end in self.runs:
            draw.text((x, self.baseline), word, font=font, anchor='ls', fill=255)
            if span and start < span[1] and start + len(word) > span[0]:
                a = max(0, span[0] - start)
                b = min(len(word), span[1] - start)
                left = edge if a == 0 else max(edge, round(x + font.getlength(word[:a])))
                right = end if b == len(word) else min(end, round(x + font.getlength(word[:b])))
                if left < right:
                    image.paste(accent, (left, 0, right, self.height))
        if alpha.getbbox() != (0, 0, self.width, self.height):
            raise ImageError('Headline ink did not match its measured edges.')
        image.putalpha(alpha)
        return image


def shape_line(font, text, width, height, word_gap=None):
    # Shape complete words on one baseline; advance widths include invisible side bearings.
    words = [(text, 0)] if word_gap is None else [(m[0], m.start()) for m in re.finditer(r'\S+', text)]
    runs = []
    cursor = 0
    tops, bottoms = [], []
    for word, start in words:
        if runs:
            cursor += word_gap
        a, b, c, d = font.getbbox(word, anchor='ls')
        if cursor + c - a > width + font.size or d - b > height + font.size:
            return None
        mask, (dx, dy) = font.getmask2(word, mode='L', anchor='ls')
        bounds = mask.getbbox()
        if not bounds:
            return None
        left, top, right, bottom = bounds
        end = cursor + right - left
        runs.append((word, start, cursor - dx - left, cursor, end))
        cursor = end
        tops.append(dy + top)
        bottoms.append(dy + bottom)
        if cursor > width:
            return None
    if not runs or max(bottoms) - min(tops) > height:
        return None
    return InkLine(cursor, max(bottoms) - min(tops), -min(tops), runs)


def wrap_lines(font, text, width, word_gap):
    if '\n' in text:
        return [' '.join(line.split()) for line in text.splitlines() if line.strip()]
    lines = []
    gap = font.getlength(' ') if word_gap is None else word_gap
    for word in text.split():
        length = font.getlength(word)
        if not lines or used + gap + length > width:
            lines.append(word)
            used = length
        else:
            lines[-1] += ' ' + word
            used += gap + length
    return lines


def plan(text, w, h, emph, language='Hindi', *, line_gap=None, word_gap=None):
    script = script_for(text)
    lo, hi = 3, min(h * 2, 1500)
    best = None
    while lo <= hi:
        size = (lo + hi) // 2
        font = font_for(script, size, language)
        lines = wrap_lines(font, text, w, word_gap)
        gap = max(2, round(size * .15)) if line_gap is None else line_gap
        total = gap * (len(lines) - 1)
        fonts, shapes = [], []
        for line in lines:
            face = font_for(script, round(size * 1.18), language) if line == emph else font
            shape = shape_line(face, line, w, h - total, word_gap)
            if not shape:
                break
            total += shape.height
            fonts.append(face)
            shapes.append(shape)
        if shapes and len(shapes) == len(lines):
            best = (fonts, lines, shapes, gap, total)
            lo = size + 1
        else:
            hi = size - 1
    if not best:
        raise ImageError('The translation cannot fit. Shorten the headline or adjust the line breaks.')
    return best


def checked_color(value, fallback):
    if not value:return fallback
    if not isinstance(value,str) or not re.fullmatch(r"#[a-fA-F0-9]{6}",value):
        raise ImageError("Choose a valid headline colour.")
    return ImageColor.getrgb(value)


def localize(raw,regions,language="Hindi"):
    if not isinstance(language, str):raise ImageError("Choose a language.")
    source=png_array(raw)
    h,w=source.shape[:2]
    if not isinstance(regions,list) or not 1<=len(regions)<=30:
        raise ImageError("Select between one and 30 translated headline blocks.")
    output=Image.fromarray(source)
    reports=[]
    for region in regions:
        if not isinstance(region,dict):raise ImageError("Invalid headline block.")
        text=region.get("replacement")
        if not isinstance(text,str) or not text.strip() or len(text)>300:
            raise ImageError("Enter up to 300 characters of translated headline copy in each selected block.")
        text=text.strip()
        coords=[region.get(k) for k in ("x","y","w","h")]
        if not all(type(v) in (int,float) and np.isfinite(v) for v in coords):raise ImageError("Invalid headline coordinates.")
        x,y,bw,bh=map(round,coords)
        if x<0 or y<0 or bw<6 or bh<6 or x+bw>w or y+bh>h:raise ImageError("Keep the headline box inside the image.")
        if any(x<px+pw and px<x+bw and y<py+ph and py<y+bh for px,py,pw,ph in (r["box"] for r in reports)):
            raise ImageError("Headline boxes overlap. Keep one box around each headline.")
        crop=source[y:y+bh,x:x+bw]
        mask,primary,accent,ink=source_ink(crop)
        # Restore against neighbouring context. Only the detected original ink is writable.
        margin=96
        l,t=max(0,x-margin),max(0,y-margin)
        patch=source[t:min(h,y+bh+margin),l:min(w,x+bw+margin),:3].copy()
        stencil=np.zeros(patch.shape[:2],np.uint8)
        stencil[y-t:y-t+bh,x-l:x-l+bw]=mask
        fill=restore_letters(patch,stencil)[y-t:y-t+bh,x-l:x-l+bw]
        clean=crop.copy();clean[:,:,:3][mask!=0]=fill[mask!=0]
        canvas=Image.fromarray(clean)
        main=checked_color(region.get("mainColor"),primary)
        highlight=checked_color(region.get("accentColor"),accent)
        emph=" ".join(str(region.get("emphasis") or "").split())
        plain=" ".join(text.split())
        if emph and emph not in plain:raise ImageError("The accent phrase must appear in the translated headline.")
        start=plain.find(emph) if emph else -1
        guides = headline_guides(ink, x, y, w)
        align = region.get('align', guides['align'])
        if align not in ('left', 'center', 'right'):
            raise ImageError('Choose left, center, or right alignment.')
        width = w - guides['left'] - guides['right']
        fonts, lines, shapes, gap, _ = plan(text, width, guides['height'], emph, language,
                                           line_gap=guides['lineGap'], word_gap=guides['wordGap'])
        cursor = guides['top'] - y
        offset = 0
        for line, shape, font in zip(lines, shapes, fonts):
            free = width - shape.width
            left = guides['left'] - x + {'left': 0, 'center': free // 2, 'right': free}[align]
            span = (start - offset, start + len(emph) - offset) if emph else None
            canvas.alpha_composite(shape.layer(font, main, highlight, span), (left, cursor))
            cursor += shape.height + gap
            offset += len(line) + 1
        output.paste(canvas, (x, y))
        reports.append(dict(box=[x, y, bw, bh], lines=lines, mobileInk=round(min(s.height for s in shapes)*320/w, 1),
                            main=main, accent=highlight, reference=guides, align=align))
    return encode_png(np.asarray(output)),reports


def group_headlines(lines,width,height):
    """Group nearby OCR lines sharing a text column; leave distant logos and subtitles independent."""
    blocks=[]
    for row in sorted(lines,key=lambda r:(r["y"],r["x"])):
        matches=[]
        for block in blocks:
            prev=block[-1]
            gap=row["y"]-prev["y"]-prev["h"]
            overlap=min(row["x"]+row["w"],prev["x"]+prev["w"])-max(row["x"],prev["x"])
            tolerance=max(row["h"],prev["h"])
            if (-.25*tolerance<=gap<=tolerance*.95 and overlap>.44*min(row["w"],prev["w"])
                    and max(row["h"],prev["h"])<=3.1*min(row["h"],prev["h"])):
                matches.append((abs(gap),block))
        if matches:min(matches,key=lambda pair:pair[0])[1].append(row)
        else:blocks.append([row])
    result=[]
    for block in blocks:
        left=[r["x"] for r in block];right=[r["x"]+r["w"] for r in block]
        pad=max(4,round(max(r["h"] for r in block)*.12))
        x=max(0,min(left)-pad);y=max(0,block[0]["y"]-pad)
        end=min(width,max(right)+pad);bottom=min(height,max(r["y"]+r["h"] for r in block)+pad)
        align = headline_alignment(min(left), max(right)-min(left), width)
        result.append(dict(x=x,y=y,w=end-x,h=bottom-y,text=" ".join(r["text"] for r in block),align=align))
    return result
