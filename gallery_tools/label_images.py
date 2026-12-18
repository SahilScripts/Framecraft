"""Add local Vision scene labels to the catalog while previews are being built."""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gallery import DATA,connect
from gallery_media import THUMBS


def run():
    db=connect()
    with subprocess.Popen([str(DATA/"labeler")],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as process:
        while True:
            rows=db.execute("SELECT original,preview FROM files WHERE state='ready' AND tags='' LIMIT 128").fetchall()
            if not rows:
                status=dict(db.execute('SELECT key,value FROM meta'))
                if status.get('media')=='finished':break
                time.sleep(3);continue
            batch=[]
            for original,key in rows:
                process.stdin.write(str(THUMBS/key[:2]/(key+".jpg"))+"\n")
                process.stdin.flush()
                result=process.stdout.readline()
                if not result: raise RuntimeError("Visual classifier stopped.")
                batch.append((original,result.strip()))
            for original,labels in batch:
                db.execute("UPDATE files SET tags=? WHERE original=?",(labels or " ",original))
                if labels:
                    db.execute("UPDATE images SET context=context||' '||? WHERE id IN (SELECT id FROM asset_keys WHERE k=?)",
                               (labels,original))
            db.commit()
        process.stdin.close()


if __name__=="__main__":
    run()
