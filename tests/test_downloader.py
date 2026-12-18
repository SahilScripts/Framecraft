import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from PIL import Image

import downloader
import instagram


def picture(size, kind="JPEG"):
    output = io.BytesIO()
    Image.new("RGB", size, "teal").save(output, kind)
    return output.getvalue()


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_accepts_single_video_links_and_preserves_meta_post_identity(self):
        code = "jNQXAC9IVRw"
        for link in (f"youtu.be/{code}?t=2", f"https://youtube.com/watch?v={code}&list=abc",
                     f"https://m.youtube.com/shorts/{code}", f"https://www.youtube-nocookie.com/embed/{code}"):
            with self.subTest(link=link):
                self.assertEqual(downloader.parse_link(link), ("youtube", f"https://www.youtube.com/watch?v={code}"))
        self.assertEqual(downloader.parse_link("instagram.com/creator/reel/ABCabc123/?igsh=foo")[1],
                         "https://www.instagram.com/creator/reel/ABCabc123/")
        for link in ("fb.watch/abc123/", "facebook.com/share/r/ABC123/", "m.facebook.com/watch/?v=123",
                     "facebook.com/creator/posts/pfbidAbc123", "facebook.com/photo.php?fbid=123"):
            self.assertEqual(downloader.parse_link(link)[0], "facebook")
        for link in ("youtube.com/playlist?list=test", "instagram.com/creator/", "facebook.com/",
                     "https://youtube.com.example.org/watch?v=" + code, "https://user@facebook.com/reel/123"):
            with self.subTest(link=link), self.assertRaises(ValueError):
                downloader.parse_link(link)

    def test_youtube_thumbnail_skips_placeholder_and_preserves_image_format(self):
        urls = []
        actual = picture((640, 480), "WEBP")
        def read(url, domains):
            urls.append(url)
            return (picture((120, 90)) if len(urls) == 1 else actual), url
        with patch.object(downloader, "read_public", side_effect=read), patch.object(downloader, "run_extractor") as video:
            platform, files, partial = downloader.download("youtu.be/jNQXAC9IVRw", self.folder, "thumbnail")
        self.assertEqual((platform, partial), ("youtube", False))
        self.assertEqual(files[0].suffix, ".webp")
        self.assertEqual(files[0].read_bytes(), actual)
        self.assertTrue(urls[0].endswith("/maxresdefault.jpg"))
        self.assertEqual(len(urls), 2)
        video.assert_not_called()

    def test_facebook_share_redirect_and_preview_only_fetch_platform_hosts(self):
        visited = []
        actual = picture((300, 420))
        def respond(request):
            visited.append(str(request.url))
            if request.url.host == "fb.watch":
                return httpx.Response(302, headers={"Location": "https://www.facebook.com/reel/123"})
            if request.url.host == "www.facebook.com":
                return httpx.Response(200, text='<meta property="og:image" content="https://s.fbcdn.net/first">'
                                                '<meta property="og:image" content="https://s.fbcdn.net/cover">')
            if request.url.path == "/first":
                return httpx.Response(302, headers={"Location": "https://example.org/image"})
            self.assertEqual(str(request.url), "https://s.fbcdn.net/cover")
            return httpx.Response(200, content=actual)
        client = httpx.Client
        def with_transport(**options):
            return client(transport=httpx.MockTransport(respond), **options)
        with patch.object(httpx, "Client", side_effect=with_transport), patch.object(downloader, "run_extractor") as video:
            _, files, _ = downloader.download("https://fb.watch/abc123/", self.folder, "thumbnail")
        self.assertEqual(files[0].read_bytes(), actual)
        self.assertEqual(len(visited), 4)
        video.assert_not_called()

    def test_instagram_reel_thumbnail_uses_cover_and_never_fetches_video(self):
        item = {"media_type": "VIDEO", "media_url": "https://s.fbcdn.net/video", "thumbnail_url": "https://s.fbcdn.net/cover"}
        def fetch(url, destination, budget):
            self.assertEqual(url, item["thumbnail_url"])
            destination.write_bytes(picture((350, 200)))
            return destination.stat().st_size
        with patch.object(instagram, "fetch_media", side_effect=fetch):
            files = instagram.graph_download_item({}, item, "ABCabc123", self.folder, thumbnail_only=True)
        self.assertEqual([file.suffix for file in files], [".jpg"])
        with patch.object(instagram, "fetch_media") as fetch, self.assertRaises(instagram.InstagramError):
            instagram.graph_download_item({}, {"media_type": "VIDEO", "media_url": item["media_url"]},
                                          "ABCabc123", self.folder, thumbnail_only=True)
        fetch.assert_not_called()

    def test_instagram_thumbnail_prefers_clean_cover_over_og_preview(self):
        cover = self.folder / "instagram-ABCabc123-01.jpg"
        cover.write_bytes(picture((640, 1136)))
        with patch.object(instagram, "download", return_value=([cover], False)) as fetch, \
                patch.object(downloader, "read_public") as page:
            _, files, _ = downloader.download("https://www.instagram.com/reel/ABCabc123/", self.folder, "thumbnail")
        self.assertEqual(files, [cover])
        self.assertTrue(fetch.call_args.kwargs["thumbnail_only"])
        page.assert_not_called()

    def test_instagram_carousel_thumbnail_prefers_published_cover(self):
        cover = "https://s.fbcdn.net/post-cover"
        media = {"display_url": cover, "carousel_media": [{"display_url": "https://s.fbcdn.net/first"},
                                                         {"video_url": "https://s.fbcdn.net/video"}]}
        with patch.object(instagram, "fetch_media", return_value=200) as fetch:
            instagram.save_renditions(media, "ABCabc123", self.folder, thumbnail_only=True)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], cover)

    def test_youtube_returns_only_a_finished_video_and_reports_restrictions(self):
        video = self.folder / "youtube.mp4"
        video.write_bytes(b"finished video")
        done = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(downloader, "run_extractor", return_value=done) as run:
            platform, files, partial = downloader.download("youtu.be/jNQXAC9IVRw", self.folder)
        self.assertEqual((platform, files, partial), ("youtube", [video], False))
        self.assertIn("--max-filesize", run.call_args.args[1])
        self.assertNotIn("--skip-download", run.call_args.args[1])
        video.rename(self.folder / "youtube.f137.mp4")
        failed = SimpleNamespace(returncode=1, stdout="", stderr="Private video. Sign in")
        with patch.object(downloader, "run_extractor", return_value=failed), self.assertRaisesRegex(downloader.DownloadError, "restricted"):
            downloader.download("youtu.be/jNQXAC9IVRw", self.folder)

    def test_facebook_media_mode_gives_the_thumbnail_action(self):
        with patch.object(downloader, "run_extractor") as extractor, self.assertRaisesRegex(downloader.DownloadError, "Fetch thumbnail"):
            downloader.download("facebook.com/reel/123", self.folder)
        extractor.assert_not_called()
