"""Resolve public Instagram media and save the best renditions exposed upstream."""

import http.cookiejar
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import httpx
from lxml import html, etree

from framecraft_config import project_settings

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".avif": "image/avif",
               ".webp": "image/webp", ".mp4": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska"}
MAX_BYTES = 320 * 1024 * 1024


class InstagramError(ValueError):
    pass


def parse_link(link):
    if not isinstance(link, str) or len(link) > 2048:
        raise InstagramError("Paste a direct link to an Instagram Reel or post.")
    link = link.strip()
    if "://" not in link:
        link = "https://" + link
    try:
        url = urllib.parse.urlsplit(link)
        match = re.fullmatch(r"/(?:[A-Za-z0-9._]{1,30}/)?(p|reel|reels|tv)/([A-Za-z0-9_-]{5,24})/?", url.path)
        if (url.scheme in {"https", "http"} and url.hostname in {"instagram.com", "www.instagram.com", "m.instagram.com"}
                and not (url.username or url.password or url.port) and match):
            kind, code = match.groups()
            return kind if kind != "reels" else "reel", code
    except ValueError:
        pass
    raise InstagramError("Paste a direct Instagram Reel or post link, such as instagram.com/p/…")


def numeric_id(code):
    media_id = 0
    for char in code:
        media_id = media_id * 64 + ALPHABET.index(char)
    return str(media_id)


def media_info(code, directory, open_url=None, *, thumbnail_only=False):
    request = urllib.request.Request(
        f"https://i.instagram.com/api/v1/media/{numeric_id(code)}/info/",
        headers={"User-Agent": "Mozilla/5.0", "X-IG-App-ID": "936619743392459"},
    )
    with (open_url or urllib.request.urlopen)(request, timeout=12) as response:
        raw = response.read(5 * 1024 * 1024)
    data = json.loads(raw)
    if not data.get("items"):
        reason = str(data.get("message", "")).lower()
        if "login" in reason or "challenge" in reason:
            raise InstagramError("Instagram requested sign-in.")
        if "wait" in reason or "rate" in reason:
            raise InstagramError("Instagram is rate limiting requests.")
        raise InstagramError("Instagram returned no media details.")
    save_renditions(data["items"][0], code, directory, thumbnail_only=thumbnail_only)


def save_renditions(media, code, directory, *, thumbnail_only=False):
    gallery = (media.get("edge_sidecar_to_children") or {}).get("edges", [])
    items = media.get("carousel_media") or [edge["node"] for edge in gallery] or [media]
    if thumbnail_only:
        has_cover = media.get("display_url") or media.get("display_resources") or (media.get("image_versions2") or {}).get("candidates")
        items = [media] if has_cover else items[:1]
    if len(items) > 20:
        raise InstagramError("This carousel has more than 20 media items.")
    remaining = MAX_BYTES
    for index, item in enumerate(items, 1):
        dimensions = item.get("dimensions") or {}
        video = item.get("video_versions") or (
            [{**dimensions, "url": item["video_url"]}] if item.get("video_url") else []
        )
        photos = (item.get("image_versions2") or {}).get("candidates") or [
            {"url": option["src"], "width": option.get("config_width"), "height": option.get("config_height")}
            for option in (item.get("display_resources") or []) if option.get("src")
        ]
        if item.get("display_url"):
            photos = [*photos, {**dimensions, "url": item["display_url"]}]
        options = photos if thumbnail_only else video or photos
        if not options or (not thumbnail_only and not video and (item.get("media_type") == 2 or item.get("is_video"))):
            raise InstagramError("Instagram did not expose a rendition for every item.")
        ranked = sorted(options, key=lambda version: (int(version.get("width") or 0) * int(version.get("height") or 0),
                                                       int(version.get("bitrate") or 0)), reverse=True)
        destination = directory / f"instagram-{code}-{index:02}{'.mp4' if video and not thumbnail_only else '.jpg'}"
        failure = None
        for version in ranked:
            if not cdn_url(version.get("url", "")):
                continue
            try:
                remaining -= fetch_media(version["url"], destination, remaining)
                break
            except (OSError, InstagramError) as exc:
                failure = exc
                for fragment in directory.glob(destination.stem + ".*"):
                    fragment.unlink()
        else:
            raise InstagramError(str(failure) if failure else "Instagram returned no supported media URL.")


class InstagramPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.reading = None

    def handle_starttag(self, tag, attributes):
        if tag == "script" and dict(attributes).get("type") in {"application/json", "application/ld+json"}:
            self.reading = []

    def handle_data(self, data):
        if self.reading is not None:
            self.reading.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.reading is not None:
            self.scripts.append("".join(self.reading))
            self.reading = None


def embedded_media(url, code, directory, open_url=None, *, embed=True, thumbnail_only=False):
    page = InstagramPage()
    request = urllib.request.Request(url + "embed/" if embed else url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"})
    with (open_url or urllib.request.urlopen)(request, timeout=12) as response:
        if "/accounts/login" in str(getattr(response, "url", "")):
            raise InstagramError("Instagram requested sign-in.")
        page.feed(response.read(8 * 1024 * 1024).decode("utf-8", "replace"))

    pk = numeric_id(code)
    def media_objects(root):
        pending = [root]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                matches = value.get("code") == code or value.get("shortcode") == code or str(value.get("pk")) == pk
                if matches and any(
                    value.get(key) for key in ("image_versions2", "display_url", "carousel_media",
                                                "edge_sidecar_to_children", "video_versions", "video_url")
                ):
                    yield value
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)

    candidates = []
    for script in page.scripts:
        try:
            candidates.extend(media_objects(json.loads(script)))
        except (ValueError, RecursionError):
            continue
    candidates.sort(key=lambda item: bool(item.get("carousel_media") or item.get("edge_sidecar_to_children")), reverse=True)
    for media in candidates:
        try:
            save_renditions(media, code, directory, thumbnail_only=thumbnail_only)
            return media_files(directory)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            for path in directory.glob("instagram-*"):
                path.unlink()
    return []


def cdn_url(value):
    parsed = urllib.parse.urlsplit(value)
    host = parsed.hostname or ""
    return (parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in (None, 443)
            and any(host == suffix or host.endswith("." + suffix) for suffix in ("cdninstagram.com", "fbcdn.net")))


class MediaRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not cdn_url(newurl):
            raise InstagramError("Instagram redirected the file outside its media hosts.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_media(url, destination, remaining):
    opener = urllib.request.build_opener(MediaRedirect())
    request = urllib.request.Request(url, headers={"Referer": "https://www.instagram.com/"})
    with opener.open(request, timeout=20) as response:
        expected = "video/" if destination.suffix == ".mp4" else "image/"
        content_type = response.headers.get_content_type()
        prefix = response.read(32)
        if content_type == "application/octet-stream":
            if prefix.startswith(b"\xff\xd8\xff"):
                content_type = "image/jpeg"
            elif prefix.startswith(b"\x89PNG\r\n\x1a\n"):
                content_type = "image/png"
            elif prefix[:4] == b"RIFF" and prefix[8:12] == b"WEBP":
                content_type = "image/webp"
            elif prefix[4:8] == b"ftyp":
                content_type = "image/avif" if prefix[8:12] in (b"avif", b"avis") else "video/mp4"
        if content_type not in MEDIA_TYPES.values() or not content_type.startswith(expected):
            raise InstagramError("Instagram did not return the expected media.")
        actual_suffix = mimetypes.guess_extension(content_type)
        if actual_suffix in MEDIA_TYPES:
            destination = destination.with_suffix(actual_suffix)
        if int(response.headers.get("Content-Length", "0")) > remaining:
            raise InstagramError("This download exceeds 320 MB.")
        received = len(prefix)
        if received > remaining:
            raise InstagramError("This download exceeds 320 MB.")
        with destination.open("wb") as output:
            output.write(prefix)
            while chunk := response.read(256 * 1024):
                received += len(chunk)
                if received > remaining:
                    raise InstagramError("This download exceeds 320 MB.")
                output.write(chunk)
        if not received:
            raise InstagramError("Instagram returned an empty file.")
        return received


def session_file(text, directory):
    """Materialize only Instagram cookies, for this request, outside the media directory."""
    if not isinstance(text, str) or len(text) > 100_000:
        raise InstagramError("Choose a small Instagram cookies.txt file.")
    rows = []
    for line in text.splitlines():
        fields = line.removeprefix("#HttpOnly_").split("\t")
        if len(fields) != 7:
            continue
        host = fields[0].lower().lstrip(".")
        if host == "instagram.com" or host.endswith(".instagram.com"):
            rows.append(line)
    path = Path(directory) / "session.txt"
    path.write_text("# Netscape HTTP Cookie File\n" + "\n".join(rows) + "\n", encoding="utf-8")
    jar = http.cookiejar.MozillaCookieJar(str(path))
    try:
        jar.load(ignore_discard=True)
    except (OSError, ValueError) as exc:
        raise InstagramError("Choose a valid Netscape-format Instagram cookies.txt file.") from exc
    if not any(cookie.name == "sessionid" and cookie.value for cookie in jar):
        raise InstagramError("The file has no current Instagram session. Export fresh Instagram cookies and retry.")
    return path, urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open


def connected_account():
    settings = project_settings()
    username = (settings.get("FRAMECRAFT_INSTAGRAM_USERNAME") or "").strip().removeprefix("@").lower()
    user_id = (settings.get("FRAMECRAFT_INSTAGRAM_USER_ID") or "").strip()
    token = (settings.get("FRAMECRAFT_INSTAGRAM_ACCESS_TOKEN") or "").strip()
    if not re.fullmatch(r"[a-z0-9._]{1,30}", username) or not re.fullmatch(r"[0-9]+", user_id) or not token:
        return None
    return {"username": username, "ig_user_id": user_id, "token": token}


class NoGraphRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise InstagramError("Meta redirected the account API request.")


def graph_page(account, edge, fields, after=None):
    query = {"fields": fields, "limit": 100}
    if after:
        query["after"] = after
    url = "https://graph.facebook.com/v26.0/" + edge + "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + account["token"]})
    try:
        with urllib.request.build_opener(NoGraphRedirect()).open(request, timeout=12) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise InstagramError(f"Meta returned HTTP {exc.code} for the configured Instagram account.") from None


def graph_items(account, edge, fields):
    after = None
    seen = set()
    while True:
        page = graph_page(account, edge, fields, after)
        if not isinstance(page.get("data"), list):
            raise InstagramError("Meta returned no media list for the saved account.")
        yield from page["data"]
        paging = page.get("paging", {})
        after = paging.get("cursors", {}).get("after")
        if not paging.get("next") or not after or after in seen:
            break
        seen.add(after)


def account_download(account, code, directory, thumbnail_only=False):
    edge = f"{account['ig_user_id']}/media"
    fields = "id,permalink,media_type,media_url" + (",thumbnail_url" if thumbnail_only else "")
    for item in graph_items(account, edge, fields):
        try:
            _, found = parse_link(item.get("permalink"))
        except InstagramError:
            continue
        if found != code:
            continue
        return graph_download_item(account, item, code, directory, thumbnail_only)
    return []


def graph_download_item(account, item, code, directory, thumbnail_only=False):
    items = [item]
    if item.get("media_type") == "CAROUSEL_ALBUM" and not (thumbnail_only and (item.get("thumbnail_url") or item.get("media_url"))):
        children = item.get("children", {})
        if isinstance(children.get("data"), list) and not children.get("paging", {}).get("next"):
            items = children["data"]
        else:
            media_id = str(item.get("id", ""))
            if not media_id.isdigit():
                raise InstagramError("Meta returned an invalid carousel identifier.")
            fields = "id,media_type,media_url" + (",thumbnail_url" if thumbnail_only else "")
            children = graph_items(account, media_id + "/children", fields)
            items = [next(children, {})] if thumbnail_only else list(children)
    if thumbnail_only:
        cover = items[0] if items else {}
        image_url = cover.get("thumbnail_url") or (cover.get("media_url") if cover.get("media_type") != "VIDEO" else None)
        if not image_url:
            raise InstagramError("Meta omitted the cover image for this post.")
        save_renditions({"display_url": image_url}, code, directory)
        return media_files(directory)
    if not items or any(child.get("media_type") not in {"IMAGE", "VIDEO"} or not child.get("media_url") for child in items):
        raise InstagramError("Meta omitted the downloadable source for this post.")
    renditions = [{"video_url" if child["media_type"] == "VIDEO" else "display_url": child["media_url"]} for child in items]
    save_renditions({"carousel_media": renditions}, code, directory)
    return media_files(directory)


def public_creator(url, code):
    try:
        with httpx.stream("GET",url,headers={"User-Agent":"Mozilla/5.0","Accept":"text/html"},timeout=8) as response:
            if response.status_code != 200:
                return None
            head = bytearray()
            for chunk in response.iter_bytes(16384):
                head.extend(chunk)
                if b"</head>" in chunk or len(head) >= 512_000:
                    break
        doc = html.fromstring(bytes(head))
        for href in doc.xpath('//meta[@property="og:url"]/@content | //link[@rel="canonical"]/@href'):
            try:
                _, found = parse_link(href)
            except InstagramError:
                continue
            parts = urllib.parse.urlsplit(href).path.strip("/").split("/")
            if found == code and len(parts) == 3:
                return parts[0]
        title = doc.xpath('string(//meta[@name="twitter:title"]/@content)')
        match = re.search(r"\(@([A-Za-z0-9._]{1,30})\)", title)
        return match[1] if match else None
    except (ValueError,etree.ParserError,httpx.HTTPError):
        return None


def business_download(account, handle, code, directory, thumbnail_only=False):
    if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", handle):
        return []
    # An Instagram media ID encodes its creation time. Query this window even for older posts.
    stamp = ((int(numeric_id(code)) >> 23) + 1314220021721) // 1000
    after = None
    seen = set()
    while True:
        paging = ".after(" + after + ")" if after else ""
        edge = f"media.since({stamp - 172800}).until({stamp + 172800}).limit(100){paging}"
        media_fields = "id,media_type,media_url" + (",thumbnail_url" if thumbnail_only else "")
        fields = ("business_discovery.username(" + handle + "){" + edge +
                  "{permalink," + media_fields + ",children.limit(20){" + media_fields + "}}}")
        page = graph_page(account, account["ig_user_id"], fields).get("business_discovery") or {}
        media = page.get("media") or {}
        for item in media.get("data", []):
            try:
                _, found = parse_link(item.get("permalink"))
            except InstagramError:
                continue
            if found == code:
                return graph_download_item(account, item, code, directory, thumbnail_only)
        after = (media.get("paging", {}).get("cursors") or {}).get("after")
        if len(media.get("data", [])) < 100 or not isinstance(after,str) or not re.fullmatch(r"[a-zA-Z0-9_=+-]+",after) or after in seen:
            break
        seen.add(after)
    return []


def download(link, directory, cookies=None, *, creator=None, thumbnail_only=False):
    kind, code = parse_link(link)
    if creator:
        if not isinstance(creator,str) or not re.fullmatch(r"@?[A-Za-z0-9._]{1,30}",creator):
            raise InstagramError("Enter an Instagram username or leave it blank.")
        parts = urllib.parse.urlsplit(link if "://" in link else "https://" + link).path.strip("/").split("/")
        if len(parts) == 2:
            link = f"https://www.instagram.com/{creator.lstrip('@')}/{kind}/{code}/"
    options = {"thumbnail_only": True} if thumbnail_only else {}
    text = cookies or project_settings().get("FRAMECRAFT_INSTAGRAM_COOKIES")
    if text:
        with tempfile.TemporaryDirectory(prefix="framecraft-session-") as temp:
            try:
                path, open_url = session_file(text, temp)
            except InstagramError:
                if cookies:
                    raise
            else:
                return resolve(link, directory, path, open_url, **options)
    return resolve(link, directory, **options)


def resolve(link, directory, cookie_path=None, open_url=None, *, thumbnail_only=False):
    kind, code = parse_link(link)
    url = f"https://www.instagram.com/{kind}/{code}/"
    errors = []
    auth = ["--cookies", str(cookie_path)] if cookie_path else []
    parts = urllib.parse.urlsplit(link.strip() if "://" in link else "https://" + link.strip()).path.strip("/").split("/")
    account = connected_account()
    if account:
        try:
            handle = parts[0] if len(parts) == 3 else public_creator(url, code)
            if handle and handle.casefold() != account["username"]:
                files = business_download(account, handle, code, directory, thumbnail_only)
            else:
                files = account_download(account, code, directory, thumbnail_only)
            if files:
                return files, False
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(str(exc).lower())
            for fragment in directory.glob("instagram-*"):
                fragment.unlink()
    try:
        media_info(code, directory, open_url, thumbnail_only=thumbnail_only)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        errors.append(str(exc).lower())
        for path in directory.iterdir():
            path.unlink()
    else:
        return sorted(directory.iterdir()), False

    # gallery-dl can keep all slides (including still photos) when installed.
    gallery = shutil.which("gallery-dl")
    if gallery and kind == "p" and not thumbnail_only:
        command = [gallery, "--config-ignore", "--cache-file", str(directory / "gallery-cache.sqlite3"),
                   "--no-input", "--http-timeout", "12", "-R", "1", "--filesize-max", "320M",
                   "-D", str(directory), *auth, "--", url]
        try:
            result = subprocess.run(command, capture_output=True, timeout=75)
            errors.append(result.stderr.decode("utf-8", "replace").lower())
            files = media_files(directory)
            if result.returncode == 0 and files:
                return files, False
        except subprocess.TimeoutExpired:
            pass
        for path in media_files(directory):
            path.unlink()

    for embed in (False, True):
        try:
            if files := embedded_media(url, code, directory, open_url, embed=embed, thumbnail_only=thumbnail_only):
                return files, False
        except (OSError, ValueError) as exc:
            errors.append(str(exc).lower())

    if thumbnail_only:
        raise InstagramError("Instagram did not expose a cover image for this post or Reel.")

    command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir", "--no-progress",
               "--socket-timeout", "12", "--extractor-retries", "1", "--retries", "1",
               "--max-filesize", "320M", "--format-sort-force", "-S", "res,fps,br", "-f", "bv*+ba/b",
               "-o", str(directory / f"instagram-{code}-%(autonumber)02d.%(ext)s"), *auth, "--", url]
    try:
        result = subprocess.run(command, capture_output=True, timeout=130, env={**os.environ, "YTDLP_NO_PLUGINS": "1"})
    except subprocess.TimeoutExpired as error:
        raise InstagramError("Instagram took too long to respond. Try again in a moment.") from error
    files = media_files(directory)
    if files:
        return files, kind == "p" or result.returncode != 0
    message = result.stderr.decode("utf-8", "replace").lower()
    errors.append(message)
    if "no module named yt_dlp" in message:
        raise InstagramError("Install yt-dlp to enable the Instagram video downloader.")
    if any(fragment in message for fragment in ("temporary failure", "nodename nor servname", "name resolution", "network is unreachable", "not known")):
        raise InstagramError("This server could not reach Instagram. Check the internet connection.")
    evidence = " ".join(errors)
    if "429" in evidence or "rate limiting" in evidence:
        raise InstagramError("Instagram is limiting requests. Wait before retrying.")
    if any(term in evidence for term in ("login", "log in", "sign-in", "401", "403", "registered users", "empty media response")):
        raise InstagramError("Instagram restricted anonymous access. The connected account could not retrieve this post.")
    if "no video" in message:
        raise InstagramError("Instagram returned no downloadable photo or carousel for this link.")
    if "404" in message or "not found" in message:
        raise InstagramError("Instagram could not find this link. Copy the permalink from the post and retry.")
    raise InstagramError("Framecraft could not extract media from this link. Check that it opens a public Instagram post or Reel.")


def media_files(directory):
    return sorted(path for path in directory.iterdir() if path.is_file() and not path.is_symlink()
                  and path.suffix.lower() in MEDIA_TYPES and path.stat().st_size > 0)


def describe(path):
    result = {"name": path.name, "type": MEDIA_TYPES[path.suffix.lower()], "size": path.stat().st_size}
    if shutil.which("ffprobe"):
        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                 "-of", "json", str(path)], capture_output=True, timeout=6, check=True,
            )
            stream = json.loads(probe.stdout)["streams"][0]
            result.update(width=stream["width"], height=stream["height"])
        except (OSError, ValueError, subprocess.SubprocessError, KeyError, IndexError):
            pass
    return result
