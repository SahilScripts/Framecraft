"""Framecraft's persistent catalog of publicly linked Isha images."""
import re
import sqlite3
from pathlib import Path

DATA = Path(__file__).resolve().parent / ".gallery"
DB = DATA / "isha.sqlite3"


def connect(path=DB):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=120)
    db.row_factory = sqlite3.Row
    return db


def initialize(db):
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS pages(url TEXT PRIMARY KEY, priority INTEGER, state TEXT DEFAULT 'queued',
        attempts INTEGER DEFAULT 0, error TEXT DEFAULT '');
    CREATE INDEX IF NOT EXISTS frontier ON pages(state,priority);
    CREATE TABLE IF NOT EXISTS images(id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, fallback TEXT,
        title TEXT, description TEXT, context TEXT, filename TEXT, page TEXT, kind TEXT, grade INTEGER);
    CREATE INDEX IF NOT EXISTS image_order ON images(kind,id);
    CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(title,description,context,filename,
        content='images',content_rowid='id',tokenize='porter unicode61');
    CREATE TRIGGER IF NOT EXISTS ix_insert AFTER INSERT ON images BEGIN
        INSERT INTO search(rowid,title,description,context,filename)
        VALUES(new.id,new.title,new.description,new.context,new.filename); END;
    CREATE TRIGGER IF NOT EXISTS ix_update AFTER UPDATE ON images BEGIN
        INSERT INTO search(search,rowid,title,description,context,filename)
        VALUES('delete',old.id,old.title,old.description,old.context,old.filename);
        INSERT INTO search(rowid,title,description,context,filename)
        VALUES(new.id,new.title,new.description,new.context,new.filename); END;
    CREATE TABLE IF NOT EXISTS appearances(image INTEGER, page TEXT, PRIMARY KEY(image,page)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
    """)


def stats(db):
    counts = dict(db.execute("SELECT state,count(*) FROM pages GROUP BY state"))
    return {"images":db.execute("SELECT count(*) FROM images").fetchone()[0],
            "discovered":sum(counts.values()), "visited":counts.get("done",0),
            "pending":counts.get("queued",0), "unavailable":counts.get("failed",0),
            "articles":db.execute("SELECT count(*) FROM pages WHERE state='done' AND url LIKE '%/article/%'").fetchone()[0],
            **dict(db.execute("SELECT key,value FROM meta"))}


STOP = set("a an the of and or at on in with is are from by to for showing image photo picture images photos pictures looking show find me near wearing that where there it".split())
SYNONYMS = [
    "meditation meditating meditate meditator dhyana", "mountain mountains hill hills foothills",
    "people group crowd gathering", "sitting seated sits", "river stream riverbank", "forest woods woodland",
    "temple shrine sanctuary", "tree trees", "statue sculpture bust", "children child kids",
    "sunrise dawn", "sunset dusk", "shiva siva adiyogi", "yogi yogis", "smiling smile",
]


def catalog_stats(db):
    result=stats(db)
    counts=dict(db.execute("SELECT state,count(*) FROM files GROUP BY state"))
    result.update(unique=db.execute("SELECT count(DISTINCT k) FROM asset_keys").fetchone()[0],
                  previews=counts.get("ready",0), vectors=counts.get("vector",0), linked=counts.get("linked",0),
                  checked=sum(counts.values()), broken=counts.get("failed",0),
                  labeled=db.execute("SELECT count(*) FROM files WHERE length(tags)>1").fetchone()[0])
    return result


def lookup(db, query="", kind="all", offset=0, requested_mode=""):
    offset = max(0, int(offset))
    words = [s for s in dict.fromkeys(re.findall(r"[^\W_]+",query.lower()[:300])) if s not in STOP][:12]
    groups=[]
    for word in words:
        aliases=next((s.split() for s in SYNONYMS if word in s.split()), [word])
        groups.append("("+" OR ".join('"'+w+'"*' for w in aliases)+")")
    params=[]
    filters=["coalesce(f.state,'')!='failed'"]
    duplicate_filter = ""
    if kind in {"Article","Photo story","Quotes","Video","Site","Design asset"}:
        filters.append("i.kind=?")
        params.append(kind)
        duplicate_filter = "AND i2.kind=i.kind"
    elif kind != "all":
        filters.append("i.kind!='Design asset'")
        duplicate_filter = "AND i2.kind!='Design asset'"
    columns="""i.id,i.title,i.description,i.page,i.kind,i.fallback,
        coalesce(f.resolved,a.k) AS url,f.width,f.height,f.preview,f.tags"""
    tables="images i JOIN asset_keys a ON a.id=i.id LEFT JOIN files f ON f.original=a.k"
    where=" AND ".join(filters)
    def query_rows(expression):
        if expression:
            sql=f"""WITH matches AS MATERIALIZED (
                SELECT {columns},a.k, bm25(search,7,12,2,3) AS score,
                       i.id IN (SELECT rowid FROM search WHERE search MATCH ?) AS caption_match
                FROM {tables} JOIN search ON search.rowid=i.id WHERE search MATCH ? AND {where}),
                ranked AS (SELECT *,row_number() OVER(PARTITION BY k ORDER BY caption_match DESC,score,id) AS n FROM matches)
                SELECT * FROM ranked WHERE n=1 ORDER BY caption_match DESC,score,id LIMIT 49 OFFSET ?"""
            return db.execute(sql,["description : ("+" AND ".join(groups)+")",expression,*params,offset]).fetchall()
        return db.execute(f"""SELECT {columns} FROM {tables} WHERE {where}
            AND i.id=(SELECT k2.id FROM asset_keys k2 JOIN images i2 ON i2.id=k2.id WHERE k2.k=a.k
                      {duplicate_filter} ORDER BY i2.grade DESC,k2.id LIMIT 1)
            ORDER BY i.id LIMIT 49 OFFSET ?""",[*params,offset]).fetchall()
    mode="all"
    if requested_mode=="related":mode="related"
    rows=query_rows((" OR " if mode=="related" else " AND ").join(groups))
    if not rows and len(groups)>1 and offset==0:
        rows=query_rows(" OR ".join(groups));mode="related"
    items=[]
    for row in rows[:48]:
        item={key:row[key] for key in ("id","url","fallback","title","description","page","kind","width","height","tags")}
        item["preview"]="/api/gallery/preview/"+row["preview"] if row["preview"] else item["url"]
        items.append(item)
    return {"items":items,"more":len(rows)>48,"mode":mode,"stats":catalog_stats(db)}
