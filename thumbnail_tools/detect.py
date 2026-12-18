"""Read English display lettering with macOS Vision and recover missed lines with Tesseract."""
import json
import os
import platform
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from imaging import ImageError, detect_text, png_array
from thumbnail_localize import group_headlines


@lru_cache(maxsize=1)
def native_reader():
    if platform.system() != "Darwin":
        return None
    source = Path(__file__).with_name("headline_ocr.m")
    cache = source.parents[1]/".eraser-models"
    binary = cache/"headline-ocr"
    if binary.exists() and binary.stat().st_mtime >= source.stat().st_mtime:
        return binary
    cache.mkdir(exist_ok=True)
    sdks = sorted(Path("/Library/Developer/CommandLineTools/SDKs").glob("MacOSX*.*.sdk"),reverse=True)
    with tempfile.TemporaryDirectory(dir=cache) as work:
        output=Path(work)/"reader"
        for sdk in [None,*sdks]:
            options=["-isysroot",str(sdk)] if sdk else []
            try:
                run=subprocess.run(["clang",*options,"-O2","-fobjc-arc","-framework","Vision","-framework","Foundation",
                                    "-framework","CoreGraphics",str(source),"-o",str(output)],capture_output=True,timeout=30)
            except (OSError,subprocess.TimeoutExpired):
                break
            if run.returncode==0:
                os.replace(output,binary)
                return binary
    return None


def overlap(a,b):
    w=max(0,min(a["x"]+a["w"],b["x"]+b["w"])-max(a["x"],b["x"]))
    h=max(0,min(a["y"]+a["h"],b["y"]+b["h"])-max(a["y"],b["y"]))
    return w*h/max(1,min(a["w"]*a["h"],b["w"]*b["h"]))


def headlines(raw,language):
    h,w=png_array(raw).shape[:2]
    primary=[]
    reader=native_reader() if language=="eng" else None
    if reader:
        try:
            rows=json.loads(subprocess.check_output([str(reader)],input=raw,timeout=25,stderr=subprocess.DEVNULL))
            for row in rows:
                rect={k:round(row[k]*dim) for k,dim in zip(("x","y","w","h"),(w,h,w,h))}
                primary.append({**rect,"text":row["text"]})
        except (OSError,ValueError,subprocess.SubprocessError):
            pass
    try:
        extra=detect_text(raw,language,"line",min_confidence=68)
    except ImageError:
        if not primary:raise
        extra=[]
    extra=[r for r in extra if r["h"]>=h*.022 and any(c.isalnum() for c in r["text"])]
    if not primary:return group_headlines(extra,w,h)
    blocks=group_headlines(primary,w,h)
    for row in extra:
        if not any(overlap(row,old)>.48 for old in primary) and any(overlap(row,b)>.5 for b in blocks):
            primary.append(row)
    return group_headlines(primary,w,h)
