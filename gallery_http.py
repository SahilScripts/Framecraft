"""Read-only gallery endpoints for the local Framecraft application."""
import mimetypes
import re
from contextlib import closing
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from gallery import catalog_stats, connect, lookup
from gallery_media import THUMBS, permitted


def handle(handler, path, query):
    if path=="/api/gallery/status":
        with closing(connect()) as db:
            return handler.reply(catalog_stats(db))
    if path=="/api/gallery/search":
        options=parse_qs(query, keep_blank_values=True)
        offset=options.get("offset",["0"])[0]
        if not re.fullmatch(r"\d{1,8}",offset):
            return handler.reply({"error":"Invalid page offset."},400)
        with closing(connect()) as db:
            result=lookup(db, options.get("q",[""])[0], options.get("kind",["all"])[0], int(offset),
                          options.get("mode",[""])[0])
        for item in result["items"]:
            item["downloadable"]=permitted(item["url"]) or permitted(item["fallback"])
        return handler.reply(result)
    match=re.fullmatch(r"/api/gallery/preview/([a-f0-9]{64})",path)
    if match:
        key=match[1]
        file=THUMBS/key[:2]/(key+".jpg")
        if file.is_file():
            return handler.reply(file.read_bytes(),content_type="image/jpeg")
        return handler.reply({"error":"Preview unavailable."},404)
    match=re.fullmatch(r"/api/gallery/download/(\d{1,12})",path)
    if match:
        with closing(connect()) as db:
            row=db.execute("""SELECT coalesce(f.resolved,a.k),i.fallback FROM images i JOIN asset_keys a ON a.id=i.id
                              LEFT JOIN files f ON f.original=a.k WHERE i.id=?""",(match[1],)).fetchone()
        if row:
            return download(handler,row,match[1])
    return handler.reply({"error":"Image not found."},404)


def download(handler,row,image_id):
    with httpx.Client(timeout=30,headers={"User-Agent":"FramecraftGallery/1.0"}) as client:
        for url in dict.fromkeys(row):
            try:
                for _ in range(5):
                    parts=urlsplit(url)
                    if not permitted(url) or parts.scheme not in {"http","https"} or parts.port not in {None,80,443}:
                        break
                    with client.stream("GET",url) as result:
                        if result.is_redirect:
                            url=urljoin(url,result.headers["location"]);continue
                        result.raise_for_status()
                        mime=result.headers.get("content-type","").split(";")[0]
                        if not mime.startswith("image/"):break
                        ext=mimetypes.guess_extension(mime) or ".img"
                        handler.send_response(200)
                        handler.send_header("Content-Type","application/octet-stream")
                        handler.send_header("Content-Disposition",f'attachment; filename="isha-{image_id}{ext}"')
                        handler.send_header("X-Content-Type-Options","nosniff")
                        handler.end_headers()
                        try:
                            for block in result.iter_bytes(131072):handler.wfile.write(block)
                        except (BrokenPipeError,ConnectionResetError,httpx.HTTPError):
                            handler.close_connection=True
                        return
            except (httpx.HTTPError,ValueError):continue
    return handler.reply({"error":"The source did not return an image. Open the source page to check availability."},422)
