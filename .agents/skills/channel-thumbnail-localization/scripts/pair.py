"""Read the FrameFlow tracker and collect public stills, not video streams."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
from PIL import Image, ImageOps, ImageDraw

ROOT = Path.home() / 'FrameFlow/sadhguru-broll/channel_match'


def catalog(path):
    result = {}
    for line in path.read_text().splitlines():
        fields = line.split('\t', 2)
        if len(fields) == 3:
            result[fields[0]] = fields[1:]
    return result


def fetch(item):
    video, kind, dest = item
    if not re.fullmatch(r'[\w-]{11}', video, re.ASCII):
        raise ValueError('Use an 11-character YouTube ID')
    for key in (['maxresdefault', 'hqdefault'] if kind == 'cover' else [kind]):
        p = subprocess.run(['curl','-fsS','--max-time','22','--max-filesize','6000000',
                            f'https://i.ytimg.com/vi/{video}/{key}.jpg'], capture_output=True)
        if p.returncode:
            continue
        im = Image.open(BytesIO(p.stdout))
        if im.format != 'JPEG' or not 320 <= im.width <= 4096 or im.height > 4096:
            continue
        im.load()
        with dest.open('xb') as out:
            out.write(p.stdout)
        return im.convert('RGB')
    raise ValueError(f'No usable {kind} for {video}; do not infer a match')


def collect(ids, out):
    out.mkdir(parents=True, exist_ok=False)
    jobs = [(v, k, out/f'{i}-{k}.jpg') for i,v in enumerate(ids) for k in ['cover','hq1','hq2','hq3']]
    with ThreadPoolExecutor(4) as pool:
        images = list(pool.map(fetch,jobs))
    board = Image.new('RGB',(1312,410),'#16181f')
    draw = ImageDraw.Draw(board)
    for i,v in enumerate(ids):
        y = i*204
        draw.text((10,y+3),v,fill='white',font_size=15)
        for j in range(4):
            board.paste(ImageOps.fit(images[i*4+j],(320,180)),(5+326*j,y+22))
    board.save(out/'compare.jpg', quality=94)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('english')
    parser.add_argument('language')
    parser.add_argument('output', type=Path)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--target', help='Explicit regional video ID, if the tracker is ambiguous')
    args=parser.parse_args()
    root=args.root
    mapping=json.loads((root/'dashboard/mapping.json').read_text())
    lang=args.language.title()
    if lang not in mapping:
        raise SystemExit('Choose '+', '.join(mapping))
    matches={v:s for v,(en,s) in mapping[lang].items() if en==args.english}
    if not args.target and len(matches)!=1:
        raise SystemExit('No unique candidate. Use --target after checking these: '+str(matches))
    target=args.target or next(iter(matches))
    en=catalog(root/'sadhguru_videos.tsv')
    local=catalog(root/('hindi_videos.tsv' if lang=='Hindi' else f'langs/{lang}_videos.tsv'))
    print('Tracker:',matches.get(target,'not mapped'),'• independently verify both rows')
    for vid,table in [(args.english,en),(target,local)]:
        print(vid,table.get(vid,'No long-form metadata; check duration separately'))
    collect([args.english,target],args.output)


if __name__ == '__main__':
    main()
