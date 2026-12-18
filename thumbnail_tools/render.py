"""Native-resolution headline rendering shared by Framecraft and the agent CLI."""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageFont, ImageColor, features

from thumbnail_localize import headline_font, headline_guides, script_for, shape_line, source_ink, restore_letters


def region(box, shape):
    x, y, w, h = box
    if not all(type(n) is int for n in box) or min(x, y) < 0 or min(w, h) < 1 or x+w > shape[1] or y+h > shape[0]:
        raise ValueError(f'Invalid native pixel rectangle: {box}')
    return np.s_[y:y+h, x:x+w]


@lru_cache(maxsize=128)
def font(path, index, weight, size):
    f = ImageFont.truetype(path, size, index=index, layout_engine=ImageFont.Layout.RAQM)
    try:
        axes = f.get_variation_axes()
    except OSError:
        axes = []
    if axes:
        f.set_variation_by_axes([min(a['maximum'], max(a['minimum'], weight)) if a['name'].lower()==b'weight' else a['default'] for a in axes])
    return f


def typeface(spec):
    text = ' '.join(line['text'] for b in spec['blocks'] for line in b['lines'])
    if 'font' in spec:
        return str(Path(spec['font']).expanduser()), spec.get('index',0)
    script = script_for(text)
    return str(headline_font(script, spec['language'])), 0



def measured_panel(block, ink, width, height):
    x, y, _, _ = block['box']
    reference = headline_guides(ink, x, y, width)
    placement = reference | block['placement']
    if placement['align'] not in ('left', 'right', 'center'):
        raise ValueError('Choose left, center or right alignment')
    for key in ('top', 'left', 'right', 'height', 'lineGap', 'wordGap'):
        value = placement[key]
        if key == 'wordGap' and value is None:
            continue
        limit = width if key in ('left', 'right', 'wordGap') else height
        if type(value) is not int or not 0 <= value <= limit:
            raise ValueError('Use whole pixel values within the image dimensions')
    bw = width - placement['left'] - placement['right']
    if bw < 1 or placement['height'] < 1 or placement['top'] + placement['height'] > height:
        raise ValueError('Check the left and right margins, top margin and maximum height')
    panel = dict(block, box=[placement['left'], placement['top'], bw, placement['height']],
                 align=placement['align'], valign='top', gap=placement['lineGap'], wordGap=placement['wordGap'])
    return panel, dict(reference=reference, placement=placement)


def layout(block, face, width, height):
    lines = block['lines']
    if not 1 <= len(lines) <= 8 or any(not l['text'].strip() or '\n' in l['text'] or len(l['text'])>160 or not .25<=l.get('scale',1)<=3 for l in lines):
        raise ValueError('Use one short phrase per line and scales between 0.25 and 3')
    gap = block.get('gap', round(height * .05))
    word_gap = block.get('wordGap')
    if type(gap) is not int or gap < 0 or (word_gap is not None and (type(word_gap) is not int or word_gap < 0)):
        raise ValueError('Use nonnegative whole pixels for line and word gaps')
    lo, hi = 4, min(height * 3, 1800)
    best = None
    while lo <= hi:
        size = (lo + hi) // 2
        fits = []
        total = gap * (len(lines) - 1)
        for line in lines:
            f = font(face[0], line.get('index', face[1]), line.get('weight', 760), round(size * line.get('scale', 1)))
            shape = shape_line(f, line['text'], width, height - total, word_gap)
            if not shape:
                break
            fits.append((f, shape))
            total += shape.height
        if len(fits) == len(lines):
            best = fits, total, gap
            lo = size + 1
        else:
            hi = size - 1
    if not best:
        raise ValueError('Text will not fit. Reduce spacing, shorten a line or increase the available width or height')
    return best


def render(src, spec):
    if not features.check_feature('raqm'):
        raise ValueError('Pillow requires libraqm for shaped headlines')
    if not spec.get('protect') or not spec.get('blocks') or not spec.get('language'):
        raise ValueError('Supply language, protected artwork rectangles and headline blocks')
    face=typeface(spec)
    h,w=src.shape[:2]
    locked=np.zeros((h,w),bool)
    erase=np.zeros((h,w),np.uint8)
    ink=Image.new('RGBA',(w,h))
    reports, guides, panels = [], [], []
    for rect in spec['protect']:
        locked[region(rect,src.shape)]=True
    for block in spec['blocks']:
        palette = {}
        erasures = block.get('erase', [block['box']])
        if 'placement' in block and erasures != [block['box']]:
            raise ValueError('Measure one English selection or specify a separate destination box')
        for rect in erasures:
            sel = region(rect, src.shape)
            mask, main, accent, letters = source_ink(src[sel])
            erase[sel] = np.maximum(erase[sel], mask)
            palette.setdefault('main', main)
            palette.setdefault('accent', accent)
        if 'placement' in block:
            block, guide = measured_panel(block, letters, w, h)
            guides.append(guide)
        region(block['box'], src.shape)
        x, y, bw, bh = block['box']
        if any(x < a+c and a < x+bw and y < b+d and b < y+bh for a, b, c, d in panels):
            raise ValueError('Overlapping text panels')
        panels.append(block['box'])
        fits, total, gap = layout(block, face, bw, bh)
        top = y + {'center': (bh-total)//2, 'top': 0, 'bottom': bh-total}[block.get('valign', 'center')]
        for line, (f, shape) in zip(block['lines'], fits):
            lw, lh = shape.width, shape.height
            left = x + {'left': 0, 'center': (bw-lw)//2, 'right': bw-lw}[block['align']]
            color=line.get('color','main')
            rgb=palette[color] if color in palette else ImageColor.getrgb(color)
            if len(rgb)!=3:
                raise ValueError('Use opaque RGB ink')
            text=line['text']
            missing=bytes(f.getmask('\U0010ffff'))
            if any(not c.isspace() and c not in '‌‍' and bytes(f.getmask(c))==missing for c in set(text)):
                raise ValueError(f'Missing glyph in {text}; choose a compatible font')
            ink.paste(shape.layer(f, rgb), (left, top))
            reports.append(dict(text=text,font=f.getname(),size=f.size,color=rgb,box=[left,top,lw,lh],mobile_px=round(lh*320/w,1)))
            top += lh + gap
    alpha=np.asarray(ink)[:,:,3]>0
    mask=(erase!=0)|alpha
    if (locked & mask).any():
        raise ValueError('Lettering or cleanup reaches protected artwork; tighten the selections')
    if not alpha.any() or not erase.any() or np.any(src[:,:,3][mask]!=255):
        raise ValueError('Expected visible lettering and opaque source panel')
    x,y,bw,bh=cv2.boundingRect(erase)
    area=np.s_[max(0,y-96):y+bh+96,max(0,x-96):x+bw+96]
    cleaned=src.copy()
    restored=restore_letters(src[area][:,:,:3].copy(),erase[area])
    selected=erase[area]!=0
    cleaned[area][:,:,:3][selected]=restored[selected]
    out=Image.alpha_composite(Image.fromarray(cleaned),ink)
    changed=np.any(np.asarray(out)!=src,axis=2)
    if (changed & (~mask | locked)).any():
        raise ValueError('Non-text pixels changed')
    report = dict(lines=reports, guides=guides, changed=int(changed.sum()), outside_mask=0,
                  protected_changes=0, protected=spec['protect'])
    return out, Image.fromarray(cleaned), Image.fromarray(mask.astype('uint8') * 255), report
