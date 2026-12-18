"""Render agent-authored headline layouts over the source without resampling the artwork."""
import argparse
import json
import os
from pathlib import Path
import sys

from PIL import Image

ROOT = Path(os.environ.get('FRAMECRAFT_ROOT', Path.home()/'Scripts/THumnnail generator'))
sys.path.insert(0, str(ROOT.resolve()))
from eraser import load_source
from imaging import encode_png
from thumbnail_tools.render import render
from thumbnail_tools.detect import headlines


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('source',type=Path)
    cli.add_argument('spec',type=Path,nargs='?')
    cli.add_argument('out',type=Path,nargs='?')
    args=cli.parse_args()
    src,profile=load_source(args.source.read_bytes())
    if not args.spec:
        print(json.dumps(dict(size=list(src.shape[1::-1]),blocks=headlines(encode_png(src),'eng')),ensure_ascii=False,indent=2))
        return
    if not args.out:
        cli.error('Provide a new destination directory')
    spec=json.loads(args.spec.read_text())
    out,clean,mask,report=render(src,spec)
    dest=args.out
    dest.mkdir(parents=True,exist_ok=False)
    out.save(dest/'localized.png',icc_profile=profile)
    clean.save(dest/'clean.png',icc_profile=profile)
    mask.save(dest/'mask.png')
    out.resize((320,round(320*out.height/out.width)),Image.Resampling.LANCZOS).save(dest/'mobile.png',icc_profile=profile)
    (dest/'layout.json').write_text(json.dumps(spec,indent=2,ensure_ascii=False))
    (dest/'check.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':
    main()
