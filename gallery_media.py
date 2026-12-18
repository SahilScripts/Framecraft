"""Verify public image URLs, prefer CDN originals and cache small JPEG previews."""
import concurrent.futures
import hashlib
import io
import os
import re
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from lxml import etree
from PIL import Image, ImageFile, ImageOps

from gallery import DATA,connect

TRANSFORMS={"w","h","width","height","fit","crop","q","quality","fm","auto","dpr","ar","rect"}
CDN="static.sadhguru.org"
THUMBS=DATA/"previews"


def original_url(raw):
    p=urlsplit(raw)
    if ((p.hostname==CDN and p.path.startswith("/d/46272/")) or
        (p.hostname=="www.datocms-assets.com" and p.path.startswith("/46272/"))):
        path=p.path.removeprefix("/d")
        query=urlencode([(k,v) for k,v in parse_qsl(p.query) if k not in TRANSFORMS])
        return urlunsplit(("https",CDN,"/d"+path,query,""))
    return raw


def key_for(url):
    return hashlib.sha256(url.encode()).hexdigest()


def media_schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS files(original TEXT PRIMARY KEY, resolved TEXT, width INTEGER, height INTEGER,
        preview TEXT, state TEXT, error TEXT DEFAULT '', tags TEXT DEFAULT '');
    CREATE INDEX IF NOT EXISTS files_state ON files(state);
    CREATE TABLE IF NOT EXISTS asset_keys(id INTEGER PRIMARY KEY,k TEXT);
    CREATE INDEX IF NOT EXISTS keys_by_url ON asset_keys(k,id);
    """)


def permitted(url):
    host=urlsplit(url).hostname or ""
    return any(host==base or host.endswith("."+base) for base in
               ("sadhguru.org","isha.ws","ishafoundation.org","ishaoutreach.org","datocms-assets.com",
                "wikimedia.org","en.wikipedia.org","static.consciousplanet.org","samvada.org","freeimagescollection.com",
                "ic.pics.livejournal.com","ytimg.com","googleusercontent.com","wordpress.com","pinterest.com","instagram.com"))


def get_bytes(client,url,limit,probe=False):
    for _ in range(6):
        if not permitted(url):raise ValueError("external host")
        with client.stream("GET",url,headers={"Range":"bytes=0-131071"} if probe else {}) as r:
            if r.is_redirect:
                url=urljoin(url,r.headers["location"]);continue
            r.raise_for_status()
            output=bytearray()
            parser=ImageFile.Parser() if probe else None
            for chunk in r.iter_bytes(16384):
                output.extend(chunk)
                if parser:
                    parser.feed(chunk)
                    if parser.image:return parser.image.size
                if len(output)>limit:raise ValueError("image exceeds preview limit")
            if probe:raise ValueError("no raster image header")
            return bytes(output)
    raise ValueError("too many redirects")


def candidates(urls):
    seen=set()
    for raw in urls:
        if not raw:continue
        p=urlsplit(raw)
        versions=[]
        if p.hostname in {"commons.wikimedia.org","en.wikipedia.org"} and p.path.startswith("/wiki/File:"):
            versions.append(urlunsplit(("https",p.netloc,"/wiki/Special:FilePath/"+p.path.split("File:",1)[1],"","")))
        if p.hostname=="upload.wikimedia.org" and "/thumb/" in p.path:
            versions.append(urlunsplit(("https",p.netloc,p.path.replace("/thumb/","/",1).rsplit("/",1)[0],"","")))
        if "/wp-content/uploads/" in p.path:
            full=re.sub(r"-\d+x\d+(?=\.[a-zA-Z]+$)","",p.path)
            versions.append(urlunsplit((p.scheme,p.netloc,full,p.query,"")))
        if p.hostname=="i.ytimg.com":
            versions.append(re.sub(r"/(?:hqdefault|mqdefault|sddefault|default)\.(jpe?g|webp)$",r"/maxresdefault.\1",raw))
        versions.append(raw)
        for candidate in versions:
            if candidate not in seen:
                seen.add(candidate)
                yield candidate


def inspect(client,row):
    url=row[0]
    error=""
    for candidate in candidates(row):
        try:
            if not permitted(candidate):
                return (url,candidate,None,None,"","linked","external host")
            if urlsplit(candidate).path.lower().endswith(".svg"):
                raw=get_bytes(client,candidate,12_000_000)
                root=etree.fromstring(raw,etree.XMLParser(resolve_entities=False,no_network=True))
                if etree.QName(root).localname!="svg":raise ValueError("source did not return an SVG")
                return (url,candidate,None,None,"","vector","")
            try:
                raw=get_bytes(client,candidate,24_000_000)
                with Image.open(io.BytesIO(raw)) as im:w,h=im.size
            except ValueError as exc:
                if "exceeds preview limit" not in str(exc) or urlsplit(candidate).hostname not in {CDN,"www.datocms-assets.com"}:
                    raise
                w,h=get_bytes(client,candidate,512*1024,probe=True)
                p=urlsplit(candidate)
                query=dict(parse_qsl(p.query));query.update(w="420",q="80",fit="max")
                raw=get_bytes(client,urlunsplit((p.scheme,p.netloc,p.path,urlencode(query),"")),5_000_000)
            with Image.open(io.BytesIO(raw)) as im:
                im.thumbnail((420,420))
                thumb=ImageOps.exif_transpose(im).convert("RGB")
                key=key_for(url)
                dest=THUMBS/key[:2]/(key+".jpg")
                dest.parent.mkdir(parents=True,exist_ok=True)
                temp=dest.with_suffix(".part")
                thumb.save(temp,"JPEG",quality=80);os.replace(temp,dest)
            return (url,candidate,w,h,key,"ready","")
        except (OSError,ValueError,etree.XMLSyntaxError,httpx.HTTPError,Image.DecompressionBombError) as exc:
            error=str(exc)[:250]
    return (url,url,None,None,"","failed",error)


def sync_keys(db):
    rows=db.execute("SELECT id,url FROM images WHERE id>(SELECT coalesce(max(id),0) FROM asset_keys) ORDER BY id LIMIT 8000").fetchall()
    db.executemany("INSERT OR IGNORE INTO asset_keys VALUES(?,?)",((r[0],original_url(r[1])) for r in rows))
    db.commit()


def recover_sources(upgrade=False):
    """Retry transient failures and use additional renditions actually published for the same asset."""
    with connect() as db, httpx.Client(headers={"User-Agent":"FramecraftGallery/1.0"},timeout=20) as client:
        rows=db.execute("SELECT original,resolved,state,error FROM files").fetchall()
        jobs=[]
        for original,resolved,state,error in rows:
            aliases=[]
            if state=="failed":
                for row in db.execute("SELECT DISTINCT i.fallback FROM images i JOIN asset_keys a ON a.id=i.id WHERE a.k=?", (original,)):
                    if row[0] and row[0]!=original:aliases.append(row[0])
                transient=any(s in error.lower() for s in ("timed out","timeout","429","server error","connection reset","disconnected"))
                if not aliases and not transient and next(candidates([original]))==original:continue
            elif not (upgrade and (state=="linked" or next(candidates([original]))!=resolved)):
                continue
            jobs.append((original,*aliases))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for result in pool.map(lambda job:inspect(client,job),jobs):
                if result[5]=="failed":
                    db.execute("UPDATE files SET state='failed',error=? WHERE original=? AND state!='ready'",(result[6],result[0]))
                else:
                    db.execute("""UPDATE files SET resolved=?,width=?,height=?,preview=?,state=?,error=?
                                  WHERE original=?""", (*result[1:],result[0]))
                db.commit()


def main():
    db=connect();media_schema(db)
    db.execute("INSERT OR REPLACE INTO meta VALUES('media','running')");db.commit()
    with httpx.Client(headers={"User-Agent":"FramecraftGallery/1.0"},timeout=15,limits=httpx.Limits(max_connections=16,max_keepalive_connections=16)) as client, concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        while True:
            sync_keys(db)
            batch=db.execute("""SELECT k,i.fallback FROM asset_keys a JOIN images i ON i.id=a.id
                  WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.original=a.k) GROUP BY k ORDER BY min(a.id) LIMIT 256""").fetchall()
            if not batch:
                state=db.execute("SELECT value FROM meta WHERE key='crawl'").fetchone()
                if state and state[0]=="finished":break
                time.sleep(3);continue
            jobs=[pool.submit(inspect,client,tuple(r)) for r in batch]
            for job in concurrent.futures.as_completed(jobs):
                row=job.result()
                db.execute("INSERT OR REPLACE INTO files(original,resolved,width,height,preview,state,error) VALUES(?,?,?,?,?,?,?)",row)
                db.commit()
    recover_sources()
    db.execute("INSERT OR REPLACE INTO meta VALUES('media','finished')");db.commit()
    print("Media check complete",db.execute("SELECT count(*) FROM files").fetchone()[0],flush=True)


if __name__=="__main__":
    main()
