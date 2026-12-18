"""Framecraft's local web server."""

import argparse
import base64
import binascii
import errno
import hashlib
from contextlib import closing
import gallery
import gallery_http
from gallery_media import media_schema
import json
import logging
import mimetypes
import re
import shutil
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from imaging import ImageError, cloud_key, detect_text, repair
from thumbnail_localize import localize, FONTS
from thumbnail_tools import vertex
from thumbnail_tools.detect import headlines, native_reader
from eraser import erase_api, lama_path, diffusion_path
from erase_jobs import EraseJobs
from ai_erase import CURRENT_JOB, LANE, gateway as ai_gateway
from photopea import available as photopea_available
import video_eraser
from video_eraser import MAX_UPLOAD, MAX_SELECTION
from downloader import DownloadError, download
from instagram import InstagramError, MAX_BYTES, MEDIA_TYPES, describe, parse_link as instagram_link

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
MAX_REQUEST = 84 * 1024 * 1024
TTL = 3600
WORK_SLOTS = threading.BoundedSemaphore(3)
ERASE_LOG = logging.getLogger("framecraft.erase")


def decode_png(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ImageError("Upload a valid image to continue.") from error


class StudioServer(ThreadingHTTPServer):
    def service_actions(self):
        self.erase_jobs.expire()


class App(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        if args and len(args) > 1:
            path = urlsplit(self.path).path
            if path.startswith("/api/erase/job/") and str(args[1]) in {"200", "202"}:
                return
            print(f"{self.log_date_time_string()} {self.command} {path} {args[1]}", flush=True)

    def reply(self, payload, status=200, content_type="application/json"):
        body = json.dumps(payload, ensure_ascii=False).encode() if content_type == "application/json" and not isinstance(payload,bytes) else payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def local_request(self):
        hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if self.server.public_host and host == self.server.public_host:
            return origin in (None, f"https://{host}")
        return host in hosts and origin in (None, f"http://{host}")

    def do_GET(self):
        if not self.local_request():
            return self.reply({"error": "Open the local Framecraft URL."}, 403)
        path = urlsplit(self.path).path
        if path.startswith("/api/gallery/"):
            return gallery_http.handle(self,path,urlsplit(self.path).query)
        if path == "/fonts/VesperLibre-Heavy.ttf":
            return self.reply((FONTS / "VesperLibre-Heavy.ttf").read_bytes(), content_type="font/ttf")
        if path == "/api/status":
            return self.reply({"eraser_version": 4, "ai_jobs": True, "redesign_model": vertex.model() if ai_gateway() else None, "ai": bool(ai_gateway()), "photopea": photopea_available(), "lama": bool(lama_path()), "diffusion": bool(diffusion_path()), "cloud": bool(cloud_key()), "ocr": bool(shutil.which("tesseract")), "headline_ocr": bool(shutil.which("tesseract") or native_reader())})
        edit = re.fullmatch(r"/api/erase/job/([a-f0-9]{32})", path)
        if edit:
            return self.reply(*self.server.erase_jobs.read(edit[1]))
        job = re.fullmatch(r"/api/video/job/([a-f0-9]{32})(/clean\.mp4)?", path)
        if job:
            if not job[2]:
                state = video_eraser.status(job[1])
                return self.reply(state if state else {"error": "This job has expired."}, 200 if state else 404)
            file = video_eraser.output(job[1])
            if not file or not file.is_file():
                return self.reply({"error": "This video has expired. Clean it again."}, 404)
            try:
                with file.open("rb") as source:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(file.stat().st_size))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    shutil.copyfileobj(source, self.wfile)
            except (BrokenPipeError, ConnectionResetError, FileNotFoundError):
                pass
            return
        archive = re.fullmatch(r"/api/media/([a-f0-9]{32})/carousel.zip", path)
        if archive:
            directory = self.server.media_root/archive[1]
            if not (directory/".ready").is_file():
                return self.reply({"error":"This download has expired. Fetch the post again."},404)
            files = sorted(file for file in directory.glob("instagram-*")
                           if file.is_file() and not file.is_symlink() and file.suffix.lower() in MEDIA_TYPES)
            self.send_response(200)
            self.send_header("Content-Type","application/zip")
            self.send_header("Content-Disposition",'attachment; filename="instagram-carousel.zip"')
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            try:
                with zipfile.ZipFile(self.wfile,"w",compression=zipfile.ZIP_STORED) as out:
                    for file in files:
                        out.write(file,file.name)
            except (BrokenPipeError,ConnectionResetError,FileNotFoundError):
                self.close_connection=True
            return
        match = re.fullmatch(r"/api/media/([a-f\d]{32})/([\w.-]+)", path, re.ASCII)
        if match:
            job, filename = match.groups()
            directory = self.server.media_root / job
            file = directory / filename
            if not (directory / ".ready").is_file() or filename in {".", ".."} or not file.is_file() or file.is_symlink() or file.suffix.lower() not in MEDIA_TYPES:
                return self.reply({"error": "This download has expired. Fetch the post again."}, 404)
            try:
                with file.open("rb") as source:
                    self.send_response(200)
                    self.send_header("Content-Type", MEDIA_TYPES[file.suffix.lower()])
                    self.send_header("Content-Length", str(file.stat().st_size))
                    self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    shutil.copyfileobj(source, self.wfile)
            except (BrokenPipeError, ConnectionResetError, FileNotFoundError):
                pass
            return

        file = WEB / ("index.html" if path == "/" else path.lstrip("/"))
        if not file.resolve().is_relative_to(WEB) or not file.is_file():
            return self.reply({"error": "Page not found."}, 404)
        return self.reply(file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "application/octet-stream")

    def do_POST(self):
        if not self.local_request():
            return self.reply({"error": "Open the local Framecraft URL."}, 403)
        path = urlsplit(self.path).path
        video = path == "/api/video/start"
        media_request = path in {"/api/download", "/api/instagram"}
        stop = re.fullmatch(r"/api/video/job/([a-f0-9]{32})/stop", path)
        if stop:
            return self.reply({"stopped": video_eraser.stop(stop[1])})
        if not video and not media_request and path not in {"/api/detect", "/api/restore", "/api/redesign/translate", "/api/redesign/headline", "/api/erase/detect", "/api/erase/mask", "/api/erase/render", "/api/erase/export"}:
            return self.reply({"error": "Unknown action."}, 404)
        if self.headers.get_content_type() != ("multipart/form-data" if video else "application/json"):
            return self.reply({"error": "Choose a video file." if video else "Send JSON."}, 415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        limit = MAX_UPLOAD + MAX_SELECTION if video else (140_000 if media_request else MAX_REQUEST)
        if not 0 < size <= limit:
            self.close_connection = True
            return self.reply({"error": "The request is empty or too large."}, 413)
        if not WORK_SLOTS.acquire(blocking=False):
            self.close_connection = True
            return self.reply({"error": "Framecraft is busy. Try again in a moment."}, 503)
        release_here = True
        try:
            self.connection.settimeout(20)
            if video:
                return self.reply(video_eraser.start_request(self, size))
            request_body = self.rfile.read(size)
            background = path == "/api/erase/render" and self.headers.get("Prefer") == "respond-async"
            signature = hashlib.sha256(request_body).digest() if background else None
            payload = json.loads(request_body)
            del request_body
            self.connection.settimeout(None)
            if not isinstance(payload, dict):
                raise ValueError
            if media_request:
                url = payload.get("url")
                kind = payload.get("kind", "media")
                if path == "/api/instagram":
                    instagram_link(url)
                    kind = "media"
                return self.reply(self.prepare_download(url, kind, payload.get("creator")))
            image = decode_png(payload.pop("image", None))
            if background and payload.get("engine") == "ai":
                key = self.headers.get("Idempotency-Key") or uuid.uuid4().hex
                if not re.fullmatch(r"[0-9a-f]{32}", key):
                    return self.reply({"error": "Invalid edit reference."}, 400)
                def render():
                    CURRENT_JOB.set(key)
                    return erase_api("render", image, payload, decode_png)
                # A queued AI edit waits in the Gemini lane, so it gives its work slot back straight away.
                self.server.erase_jobs.start(key, signature, payload.get("filename"), render, lambda: None)
                return self.reply({"job": key, "state": "working", **LANE.status(key)}, 202)
            if path.startswith("/api/erase/"):
                return self.reply(erase_api(path.split("/")[-1], image, payload, decode_png))
            if path == "/api/redesign/translate":
                return self.reply(vertex.redesign(image, payload))
            if path == "/api/redesign/headline":
                output, _ = localize(image, payload.get("regions"), payload.get("language", "Hindi"))
                return self.reply(output, content_type="image/png")
            if path == "/api/detect":
                grouping = payload.get("grouping", "line")
                language = payload.get("language", "eng")
                regions = headlines(image, language) if grouping=="headline" else detect_text(image, language, grouping)
                return self.reply({"regions": regions})
            boxes = payload.get("boxes") if isinstance(payload.get("boxes"), list) else []
            output = repair(image, decode_png(payload.get("mask")), payload.get("engine", "local"), boxes[:200])
            return self.reply(output, content_type="image/png")
        except (ImageError, InstagramError, DownloadError) as error:
            status = getattr(error, "status", 422)
            if path.startswith("/api/erase/"):
                ERASE_LOG.warning("%s status=%s reason=%s", path, status, error)
            return self.reply({"error": str(error)}, status)
        except (json.JSONDecodeError, ValueError, UnicodeError, TypeError, KeyError):
            return self.reply({"error": "The submitted data was invalid."}, 400)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as error:
            print(f"Processing failed: {type(error).__name__}", flush=True)
            return self.reply({"error": "The operation failed. Please try again."}, 500)
        finally:
            if release_here:
                WORK_SLOTS.release()

    def prepare_download(self, url, kind, creator=None):
        root = self.server.media_root
        now = time.time()
        for previous in root.iterdir():
            if previous.is_dir() and (previous / ".ready").exists() and now - previous.stat().st_mtime > TTL:
                shutil.rmtree(previous, ignore_errors=True)
        job = uuid.uuid4().hex
        directory = root / job
        directory.mkdir()
        try:
            platform, files, partial = download(url, directory, kind, creator)
            if len(files) > 20 or sum(path.stat().st_size for path in files) > MAX_BYTES:
                raise DownloadError("This download exceeds the 20-item or 320 MB limit.")
            items = []
            prefix = platform + ("-thumbnail" if kind == "thumbnail" else "")
            for index, file in enumerate(files, 1):
                safe_name = f"{prefix}-{job[:8]}-{index:02d}{file.suffix.lower()}"
                file = file.rename(directory / safe_name)
                items.append({**describe(file), "url": f"/api/media/{job}/{safe_name}"})
            (directory / ".ready").touch()
            return {"platform": platform, "kind": kind, "items": items, "partial": partial,
                    "archive": f"/api/media/{job}/carousel.zip" if len(items)>1 else None}
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise


def main():
    logging.basicConfig(format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    ERASE_LOG.setLevel(logging.INFO)
    parser = argparse.ArgumentParser(description="Run the local Framecraft studio")
    parser.add_argument("--port", type=int, default=8427)
    parser.add_argument("--public-host", help="Exact HTTPS host, including any port, served by the reverse proxy")
    parser.add_argument("--open", action="store_true", help="Open the studio in your default browser")
    options = parser.parse_args()
    with closing(gallery.connect()) as db:
        gallery.initialize(db)
        media_schema(db)
    with tempfile.TemporaryDirectory(prefix="framecraft-") as directory:
        try:
            listener = StudioServer(("127.0.0.1", options.port), App)
        except OSError as error:
            if not options.open or error.errno != errno.EADDRINUSE:
                raise
            listener = StudioServer(("127.0.0.1", 0), App)
        with listener as server:
            server.public_host = options.public_host
            server.media_root = Path(directory)
            server.erase_jobs = EraseJobs(server.media_root / "erase-jobs", LANE.status)
            url = f"http://127.0.0.1:{server.server_port}"
            print(f"Framecraft is ready at {url}", flush=True)
            if options.open:
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
