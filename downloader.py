"""Download a single public post, video, or published cover image."""
import io
import os
import re
import shutil
import subprocess
import sys
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx
from lxml import etree, html
from PIL import Image

import instagram


class DownloadError(ValueError):
    pass


FACEBOOK_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com", "fb.watch", "www.fb.watch"}
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be",
                 "www.youtube-nocookie.com", "youtube-nocookie.com"}
META_IMAGES = ("fbcdn.net", "cdninstagram.com", "lookaside.fbsbx.com", "lookaside.facebook.com", "lookaside.instagram.com")
IMAGE_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "AVIF": ".avif"}


def facebook_link(host, path, query):
    if host in {"fb.watch", "www.fb.watch"}:
        if re.fullmatch(r"/[\w-]+/?", path, re.ASCII):
            return "https://fb.watch" + path
    else:
        post_id = r"(?:\d+|pfbid[A-Za-z0-9]+)"
        routes = (r"/reels?/\d+", r"/share/(?:[rvp]/)?[A-Za-z0-9_-]+", r"/[\w.-]+/videos/(?:[\w.-]+/)?\d+",
                  rf"/[\w.-]+/posts/{post_id}", rf"/groups/[\w.-]+/(?:posts|permalink)/{post_id}")
        if any(re.fullmatch(route + "/?", path, re.ASCII) for route in routes):
            return "https://www.facebook.com" + path
        query_ids = {"/watch": "v", "/watch/live": "v", "/video.php": "v", "/photo.php": "fbid",
                     "/photo": "fbid", "/permalink.php": "story_fbid", "/story.php": "story_fbid"}
        field = query_ids.get(path.rstrip("/"))
        if field and re.fullmatch(post_id, query.get(field, [""])[0]):
            fields = {field: query[field][0]}
            if field == "story_fbid" and re.fullmatch(r"\d+", query.get("id", [""])[0]):
                fields["id"] = query["id"][0]
            return "https://www.facebook.com" + path + "?" + urlencode(fields)
    raise DownloadError("Paste a Facebook post, photo, video, or Reel link.")


def parse_link(link):
    if not isinstance(link, str) or not link.strip() or len(link) > 2048:
        raise DownloadError("Paste a YouTube, Instagram, or Facebook link.")
    link = link.strip()
    try:
        parts = urlsplit(link if "://" in link else "https://" + link)
        if parts.scheme not in {"http", "https"} or parts.username is not None or parts.password is not None or parts.port is not None:
            raise ValueError
        host = parts.hostname
    except ValueError:
        raise DownloadError("Paste a direct link to a supported platform.") from None
    query = parse_qs(parts.query)
    if host in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
        instagram.parse_link(link)
        return "instagram", "https://www.instagram.com" + parts.path
    if host in YOUTUBE_HOSTS:
        path = parts.path.strip("/").split("/")
        if host in {"youtu.be", "www.youtu.be"} and len(path) == 1:
            video_id = path[0]
        elif path == ["watch"]:
            video_id = query.get("v", [""])[0]
        elif len(path) == 2 and path[0] in {"shorts", "embed", "live", "v"}:
            video_id = path[1]
        else:
            video_id = ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            return "youtube", "https://www.youtube.com/watch?v=" + video_id
        raise DownloadError("Paste a link to one YouTube video or Short.")
    if host in FACEBOOK_HOSTS:
        return "facebook", facebook_link(host, parts.path, query)
    raise DownloadError("Use a YouTube, Instagram, or Facebook link.")


def read_public(url, domains, *, page=False):
    def check_host(request):
        target = request.url
        if (target.scheme != "https" or target.userinfo or target.port not in (None, 443)
                or not any(target.host == domain or target.host.endswith("." + domain) for domain in domains)):
            raise DownloadError("The platform returned an unsupported thumbnail link.")

    limit = (2 if page else 20) * 1024 * 1024
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "text/html" if page else "image/*"}
    with httpx.Client(follow_redirects=True, max_redirects=5, timeout=15,
                      event_hooks={"request": [check_host]}, headers=headers) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(32768):
                data.extend(chunk)
                if page and (b"</head>" in chunk or len(data) >= limit):
                    break
                if len(data) > limit:
                    raise DownloadError("The thumbnail exceeds 20 MB.")
            return bytes(data), str(response.url)


def save_thumbnail(urls, directory, domains, *, youtube=False):
    for url in dict.fromkeys(urls):
        try:
            raw, _ = read_public(url, domains)
            with Image.open(io.BytesIO(raw)) as image:
                suffix = IMAGE_EXTENSIONS.get(image.format)
                if not suffix or min(image.size) < 2 or image.width * image.height > 40_000_000:
                    continue
                if youtube and image.width <= 120 and image.height <= 90:
                    continue
                image.verify()
        except (DownloadError, httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            continue
        file = directory / ("thumbnail" + suffix)
        file.write_bytes(raw)
        return file
    return None


def run_extractor(url, options, extractor, timeout):
    command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir", "--no-progress",
               "--no-playlist", "--playlist-end", "1", "--socket-timeout", "15", "--retries", "1",
               "--extractor-retries", "1", "--use-extractors", extractor, *options, "--", url]
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout,
                              env={**os.environ, "YTDLP_NO_PLUGINS": "1"})
    except subprocess.TimeoutExpired:
        raise DownloadError("The platform took too long to respond. Try again in a moment.") from None


def youtube_video(url, directory):
    within_limit = "[filesize<?320M][filesize_approx<?320M]"
    formats = "b" + within_limit
    if shutil.which("ffmpeg"):
        formats = f"bv{within_limit}+ba{within_limit}/{formats}"
    options = ["--max-filesize", "320M", "--match-filters", "!is_live", "-f", formats, "-S", "res,fps,ext:mp4:m4a",
               "--merge-output-format", "mp4/mkv", "-o", str(directory / "youtube.%(ext)s")]
    result = run_extractor(url, options, "youtube", 240)
    files = [file for file in instagram.media_files(directory) if file.stem == "youtube"
             and instagram.MEDIA_TYPES[file.suffix.lower()].startswith("video/")]
    if result.returncode == 0 and len(files) == 1:
        if files[0].stat().st_size > instagram.MAX_BYTES:
            raise DownloadError("This video exceeds the 320 MB download limit.")
        return files[0]
    detail = (result.stderr + result.stdout).lower()
    if "no module named yt_dlp" in detail:
        raise DownloadError("Install the project’s yt-dlp dependency to download YouTube videos.")
    if any(word in detail for word in ("sign in", "sign-in", "login", "private", "members-only", "bot")):
        raise DownloadError("YouTube requires sign-in or has restricted access to this video.")
    if "does not pass filter" in detail or "does not pass filters" in detail:
        raise DownloadError("This video is live. Try again after the stream ends.")
    if "larger than" in detail or "requested format is not available" in detail:
        raise DownloadError("YouTube did not offer a downloadable video within the 320 MB limit.")
    raise DownloadError("YouTube could not provide this video. Check that the link opens a public video.")


def thumbnail(platform, url, directory, creator):
    if platform == "youtube":
        video_id = parse_qs(urlsplit(url).query)["v"][0]
        urls = [f"https://i.ytimg.com/vi/{video_id}/{size}.jpg"
                for size in ("maxresdefault", "hq720", "sddefault", "hqdefault", "mqdefault")]
        file = save_thumbnail(urls, directory, ("ytimg.com",), youtube=True)
        if file:
            return file
        raise DownloadError("YouTube did not provide a thumbnail for this video.")

    if platform == "instagram":
        # Instagram's og:image for a Reel is a small preview with the play button drawn into the pixels,
        # so the clean cover from Meta's API or the post data comes first.
        try:
            files, _ = instagram.download(url, directory, creator=creator, thumbnail_only=True)
            if files:
                return files[0]
        except ValueError:
            for leftover in directory.glob("instagram-*"):
                leftover.unlink()

    domains = ("instagram.com",) if platform == "instagram" else ("facebook.com", "fb.watch")
    try:
        raw, final_url = read_public(url, domains, page=True)
        if not any(part == "login" for part in urlsplit(final_url).path.split("/")):
            document = html.fromstring(raw)
            sources = document.xpath('//meta[@property="og:image" or @property="og:image:secure_url" or @name="twitter:image"]/@content')
            urls = [urljoin(final_url, src) for src in sources if "/rsrc.php/" not in src and src.strip()]
            file = save_thumbnail(urls, directory, META_IMAGES)
            if file:
                return file
            if platform == "facebook":
                _, url = parse_link(final_url)
    except (DownloadError, httpx.HTTPError, ValueError, etree.ParserError):
        pass
    if platform == "instagram":
        raise DownloadError("Instagram did not expose a cover image for this post or Reel.")
    result = run_extractor(url, ["--skip-download", "--ignore-no-formats-error", "--print", "thumbnail"],
                           "facebook,facebook:reel", 50)
    urls = [line for line in result.stdout.splitlines() if line.startswith("https://")]
    file = save_thumbnail(urls, directory, META_IMAGES)
    if file:
        return file
    if any(term in result.stderr.lower() for term in ("log in", "login", "sign in", "requires authentication")):
        raise DownloadError("Facebook requires sign-in to access the thumbnail on this link.")
    raise DownloadError("Facebook did not expose a cover image. Check that the post or Reel is public.")


def download(link, directory, kind="media", creator=None):
    platform, url = parse_link(link)
    if kind == "thumbnail":
        return platform, [thumbnail(platform, url, directory, creator)], False
    if kind != "media":
        raise DownloadError("Choose media or thumbnail.")
    if platform == "instagram":
        files, partial = instagram.download(url, directory, creator=creator)
        return platform, files, partial
    if platform == "youtube":
        return platform, [youtube_video(url, directory)], False
    raise DownloadError("Choose Fetch thumbnail for a Facebook link.")
