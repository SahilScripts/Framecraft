"""Index the English India site, its shared English articles and their published image URLs."""
import argparse
import concurrent.futures
import fcntl
import html as entities
import json
import re
import time
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from lxml import etree, html
from protego import Protego

from gallery import DATA, connect, initialize, stats

ORIGIN = "https://isha.sadhguru.org"
HOME = ORIGIN + "/in/en"
AGENT = "FramecraftGallery/1.0"
IMAGE = re.compile(r"\.(?:jpe?g|webp|png|avif|gif|svg|bmp|tiff?)(?:[?#]|$)",re.I)
CSS_IMAGE = re.compile(r"url\(\s*['\"]?([^'\")]+)",re.I)
IMAGE_URL = re.compile(r"""(?:https?:)?//[^\s"'<>\\()]+?\.(?:jpeg|jpg|png|webp|avif|gif|svg)(?:\?[^\s"'<>\\()]+)?""",re.I)
RESIZE = {"w","h","width","height","q","quality","fm","fit","auto","dpr","ar","crop","rect"}
SCOPE = re.compile(r"^/(?:in/en|global/en|en|linga-bhairavi/(?:in/en|global/en|en))(/|$)")


def page_url(base, href):
    try:
        value = urlsplit(urljoin(base,href))
    except ValueError:
        return None
    if value.scheme not in ("https","http") or value.netloc.lower() != "isha.sadhguru.org":
        return None
    path = re.sub('/+','/',value.path).rstrip('/')
    if not SCOPE.match(path) or re.search(r"\.[a-z0-9]{2,5}$",path,re.I):
        return None
    navigation=[(k,v) for k,v in parse_qsl(value.query) if k in {"offset","cursor","year","month","category","topic","tag","start","page"}]
    return ORIGIN+path+("?" + urlencode(sorted(navigation)) if navigation else "")


def clean(value):
    return " ".join(entities.unescape(str(value or "")).split())


def priority(url):
    if url==HOME: return -1
    if "/article/" in url: return 0
    if "/image/" in url: return 2
    return 1


def image_urls(base, raw):
    raw = entities.unescape(raw.strip())
    if not raw or raw.startswith(("data:", "blob:", "#")): return None
    try:
        absolute=urljoin(base,raw)
        parts=urlsplit(absolute)
        if parts.scheme not in {"http","https"} or not parts.hostname or parts.username: return None
        if parts.path.endswith("/_next/image"):
            params=dict(parse_qsl(parts.query))
            if params.get("url"): return image_urls(base,params["url"])
        original=absolute.split("#")[0]
        if parts.hostname in {"static.sadhguru.org","images.sadhguru.org"} and parts.path.startswith("/d/"):
            keep=[(k,v) for k,v in parse_qsl(parts.query) if k not in RESIZE]
            original=urlunsplit(("https",parts.netloc,parts.path,urlencode(keep),""))
        return original,absolute.split("#")[0]
    except ValueError:
        return None


def extract(body, page):
    doc=html.fromstring(body,base_url=page,parser=html.HTMLParser(encoding="utf-8"))
    title=clean(doc.xpath('string((//meta[@property="og:title"]/@content | //h1)[1])') or doc.xpath("string(//title)")) or unquote(urlsplit(page).path.rsplit("/",1)[-1]).replace("-"," ").title()
    summary=clean(doc.xpath('string((//meta[@name="description" or @property="og:description"]/@content)[1])'))[:600]
    links=set()
    records={}
    kind="Article" if "/article/" in page else "Quotes" if "/quotes/" in page else "Photo story" if "/image/" in page else "Video" if "/video/" in page else "Site"
    def link(value):
        if isinstance(value,str):
            target=page_url(page,value)
            if target: links.add(target)
    def add(raw,alt="",caption="",title_hint="",penalty=0):
        if not isinstance(raw,str): return
        pair=image_urls(page,raw)
        if not pair: return
        original,fallback=pair
        path=unquote(urlsplit(original).path)
        asset=path.lower().endswith(".svg") or "/assets/images/" in path or bool(re.search(r"(?i)(?:menu[_-]|notfound|loading[-_.]|[-_]icon[-_.]|mom_btn)",path))
        filename=clean(re.sub(r"[-_]+"," ",path.rsplit("/",1)[-1].rsplit(".",1)[0]))
        desc=clean(alt or caption)[:500]
        context_title=clean(title_hint or title)[:300]
        grade=(15 if desc else 0)+(7 if kind=="Article" else 0)+int(bool(caption))-penalty
        row=(original,fallback,context_title,desc,clean(" ".join((caption,summary)))[:700],filename,page,
             "Design asset" if asset else kind,grade)
        if original not in records or grade>records[original][-1]:
            records[original]=row
    def nodes(root):
        for a in root.xpath(".//a[@href]"):
            href=a.get("href")
            if IMAGE.search(href):add(href,a.get("title",""))
            else:link(href)
        for node in root.xpath(".//img|.//picture/source|.//video[@poster]|.//meta[@property='og:image']|.//meta[@name='twitter:image']"):
            alt=node.get("alt") or node.get("title") or ""
            caption=node.xpath("string(ancestor::figure[1]/figcaption)")[:400]
            candidates=[]
            for attr in ("srcset","srcSet","data-srcset"):
                for item in (node.get(attr) or "").split(","):
                    bits=item.split()
                    if bits:
                        size=re.match(r"([\d.]+)([wx])$",bits[-1])
                        candidates.append((float(size[1])*(1000 if size[2]=="x" else 1) if size else 0,bits[0]))
            for attr in ("data-original","data-full","data-zoom-image"):
                if node.get(attr): candidates.append((1e7,node.get(attr)))
            for attr in ("data-src","data-lazy-src","src","poster","content"):
                if node.get(attr): candidates.append((0,node.get(attr)))
            candidates=[c for c in candidates if not c[1].startswith("data:")]
            if candidates:add(max(candidates,key=lambda c:c[0])[1],alt,caption)
        for text in root.xpath(".//@style | .//style/text()"):
            for url in CSS_IMAGE.findall(text):
                if IMAGE.search(url): add(url)
    nodes(doc)
    def walk(obj, parent=""):
        if isinstance(obj,list):
            for child in obj: walk(child,parent)
        elif isinstance(obj,dict):
            label=next((obj[k] for k in ("alt","altText","caption","title") if isinstance(obj.get(k),str)), "")
            for key,value in obj.items():
                if key=="availableLocales":continue
                if isinstance(value,str):
                    if IMAGE.search(value) and "<" not in value and (value.startswith(("https:","http:","//","/"))):
                        add(value,label,penalty=3 if parent=="related_content" else 0)
                    elif "<img" in value or "<a " in value or "<picture" in value:
                        try:nodes(html.fragment_fromstring(value,create_parent=True))
                        except (etree.ParserError,ValueError):pass
                    elif value.startswith(("/","https://isha.sadhguru.org/")):link(value)
                    elif IMAGE_URL.search(value):
                        for raw in IMAGE_URL.findall(value):add(raw,label)
                elif isinstance(value,(dict,list)):walk(value,key)
    for script in doc.xpath('//script[@id="__NEXT_DATA__" or @type="application/ld+json"]/text()'):
        try:walk(json.loads(script))
        except (ValueError,RecursionError):pass
    return links,list(records.values())


def enqueue(db, urls, robots):
    db.executemany("INSERT OR IGNORE INTO pages(url,priority) VALUES(?,?)",
                   ((u,priority(u)) for u in urls if u and robots.can_fetch(u,AGENT)))


def save_rows(db, rows):
    db.executemany("""INSERT INTO images(url,fallback,title,description,context,filename,page,kind,grade)
      VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET fallback=excluded.fallback,
      title=excluded.title,description=excluded.description,context=excluded.context,
      filename=excluded.filename,page=excluded.page,kind=excluded.kind,grade=excluded.grade
      WHERE excluded.grade>images.grade""",rows)
    db.executemany("INSERT OR IGNORE INTO appearances SELECT id,? FROM images WHERE url=?",((row[6],row[0]) for row in rows))


def import_maps(client,db,robots):
    index=client.get(ORIGIN+"/sitemap.xml")
    index.raise_for_status()
    maps=etree.fromstring(index.content).xpath("//*[local-name()='loc']/text()")
    missed=[]
    for url in maps:
        if not re.search(r"/(?:english-|linga-bhairavi-(?:india|global)-english-)",url):continue
        try:
            res=client.get(url);res.raise_for_status()
            xml=etree.fromstring(res.content)
            hrefs=xml.xpath("//*[local-name()='loc']/text() | //*[@hreflang='en-in']/@href")
            enqueue(db,{page_url(HOME,h) for h in hrefs},robots)
            # Image sitemaps also publish originals for pages whose HTML has disappeared.
            rows=[]
            for entry in xml.xpath("//*[local-name()='url'][*[local-name()='image']]"):
                page=page_url(HOME,entry.findtext("{*}loc") or "")
                if not page or not robots.can_fetch(page,AGENT):continue
                for item in entry.findall("{*}image"):
                    raw=item.findtext("{*}loc") or ""
                    pair=image_urls(page,raw)
                    if not pair:continue
                    title=clean(item.findtext("{*}title") or unquote(urlsplit(page).path.rsplit("/",1)[-1]).replace("-"," "))
                    desc=clean(item.findtext("{*}caption"))
                    kind="Article" if "/article/" in page or "/sadhguru-spot/" in page else "Video" if "/video/" in page else "Quotes" if "/quotes/" in page else "Site"
                    rows.append((*pair,title,desc,"",unquote(urlsplit(raw).path.rsplit("/",1)[-1]),page,kind,-20))
            save_rows(db,rows)
            db.commit()
        except (httpx.HTTPError,etree.XMLSyntaxError) as exc:
            missed.append(url)
            print("Sitemap unavailable",url,str(exc),flush=True)
    db.execute("INSERT OR REPLACE INTO meta VALUES('sitemaps_missed',?)",(str(len(missed)),))
    db.commit()


def classify_assets(db):
    db.execute("""UPDATE images SET kind='Design asset' WHERE kind!='Design asset' AND
        (instr(lower(url),'menu_')>0 OR lower(url) LIKE '%-icon-%'
         OR lower(url) LIKE '%mom_btn%' OR lower(description) LIKE '% icon'
         OR id IN (SELECT image FROM appearances GROUP BY image HAVING count(*) > 2200))""")
    db.execute("UPDATE images SET kind='Quotes' WHERE kind='Site' AND page LIKE '%/wisdom/quotes/%'")
    db.execute("UPDATE images SET kind='Article' WHERE kind='Site' AND page LIKE '%/sadhguru-spot/%'")
    db.commit()


def run(refresh=False):
    DATA.mkdir(exist_ok=True)
    with (DATA/"crawl.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        _crawl(refresh)


def _crawl(refresh):
    db=connect()
    initialize(db)
    with httpx.Client(headers={"User-Agent":AGENT},timeout=22,limits=httpx.Limits(max_connections=10,max_keepalive_connections=10)) as client:
        response=client.get(ORIGIN+"/robots.txt");response.raise_for_status()
        robots=Protego.parse(response.text)
        enqueue(db,[HOME],robots)
        if refresh:
            db.execute("UPDATE pages SET state='queued',attempts=0,error=''")
        db.execute("INSERT OR REPLACE INTO meta VALUES('crawl','running')")
        db.commit()
        import_maps(client,db,robots)
        print("Discovery",stats(db),flush=True)
        def fetch(url):
            try:
                target=url
                for _ in range(7):
                    r=client.get(target)
                    if r.is_redirect:
                        target=page_url(target,r.headers.get('location',''))
                        if not target or not robots.can_fetch(target,AGENT):return set(),[], "out of scope",0
                        continue
                    if r.status_code==429:
                        delay=r.headers.get('retry-after','30')
                        return set(),[], "HTTP 429",max(15,int(delay) if delay.isdigit() else 30)
                    r.raise_for_status()
                    if "html" not in r.headers.get("content-type",""):return set(),[],"not HTML",0
                    links, rows=extract(r.content,target)
                    return links,rows,"",0
                return set(),[],"redirect loop",0
            except Exception as exc:
                return set(),[],str(exc)[:300],0
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                batch=db.execute("SELECT url,attempts FROM pages WHERE state='queued' ORDER BY priority,rowid LIMIT 48").fetchall()
                if not batch:break
                futures={pool.submit(fetch,u):(u,n) for u,n in batch}
                backoff=0
                for task in concurrent.futures.as_completed(futures):
                    u,n=futures[task]
                    links,rows,err,delay=task.result()
                    backoff=max(backoff,delay)
                    if err:
                        retry=n<2 and not any(code in err for code in ("404","410","403","out of scope","not HTML"))
                        db.execute("UPDATE pages SET state=?,attempts=attempts+1,error=? WHERE url=?",("queued" if retry else "failed",err,u))
                    else:
                        enqueue(db,links,robots)
                        save_rows(db,rows)
                        db.execute("UPDATE pages SET state='done',error='' WHERE url=?",(u,))
                    db.commit()
                if backoff:time.sleep(backoff)
        classify_assets(db)
        db.execute("INSERT OR REPLACE INTO meta VALUES('crawl','finished')")
        db.commit()
        print("Finished",stats(db),flush=True)
    db.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--refresh",action="store_true")
    run(parser.parse_args().refresh)
