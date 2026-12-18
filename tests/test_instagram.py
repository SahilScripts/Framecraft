import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import framecraft_config
import instagram as ig


class InstagramTests(unittest.TestCase):
    def setUp(self):
        self.config = tempfile.TemporaryDirectory()
        self.addCleanup(self.config.cleanup)
        self.env_file = Path(self.config.name) / ".env"
        location = patch.object(framecraft_config, "ENV_FILE", self.env_file)
        location.start()
        self.addCleanup(location.stop)
        environment = patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("FRAMECRAFT_INSTAGRAM_")}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def test_connection_requires_complete_settings_and_accepts_environment_overrides(self):
        self.env_file.write_text("FRAMECRAFT_INSTAGRAM_USERNAME=owner\nFRAMECRAFT_INSTAGRAM_USER_ID=123\n")
        self.assertIsNone(ig.connected_account())
        os.environ["FRAMECRAFT_INSTAGRAM_ACCESS_TOKEN"] = "test-token"
        self.assertEqual(ig.connected_account(), {"username":"owner", "ig_user_id":"123", "token":"test-token"})
        os.environ["FRAMECRAFT_INSTAGRAM_USER_ID"] = "invalid"
        self.assertIsNone(ig.connected_account())

    def test_authorized_account_and_paginated_carousel(self):
        self.env_file.write_text("FRAMECRAFT_INSTAGRAM_USERNAME=@Creator.One\n"
                                 "FRAMECRAFT_INSTAGRAM_USER_ID=123\nFRAMECRAFT_INSTAGRAM_ACCESS_TOKEN=test-only\n")
        self.assertEqual(ig.connected_account(), {"username":"creator.one","ig_user_id":"123","token":"test-only"})
        first = {"data":[], "paging":{"next":"ignored","cursors":{"after":"next-page"}}}
        second = {"data":[{"permalink":"https://www.instagram.com/p/ABCabc123/", "id":"456","media_type":"CAROUSEL_ALBUM"}]}
        slides = {"data":[{"media_type":"IMAGE","media_url":"https://s.fbcdn.net/image"},
                          {"media_type":"VIDEO","media_url":"https://s.fbcdn.net/video"}]}
        def fetch(url, dest, budget):
            dest.write_bytes(b"media")
            return 5
        with tempfile.TemporaryDirectory() as folder, patch.object(ig,"media_info",side_effect=PermissionError()), \
                patch.object(ig,"embedded_media",return_value=[]), patch("instagram.shutil.which",return_value=None), \
                patch.object(ig,"public_creator",return_value=None), patch.object(ig,"graph_page",side_effect=[first,second,slides]) as graph, patch.object(ig,"fetch_media",side_effect=fetch):
            files, partial = ig.download("https://www.instagram.com/Creator.One/p/ABCabc123/",Path(folder))
        self.assertFalse(partial)
        self.assertEqual([p.suffix for p in files],[".jpg",".mp4"])
        self.assertEqual(graph.call_args_list[-1].args[1],"456/children")
        self.assertEqual(graph.call_args_list[1].args[-1],"next-page")

    def test_public_permalink_uses_creator_discovery_before_extractors(self):
        code="DgZxCqZmpMi"
        account={"username":"owner","ig_user_id":"123","token":"test-only"}
        media={"business_discovery":{"media":{"data":[{"id":"456","permalink":f"https://www.instagram.com/p/{code}/",
               "media_type":"CAROUSEL_ALBUM","children":{"data":[{"media_type":"IMAGE","media_url":"https://s.fbcdn.net/pic"}]}}]}}}
        def fetch(url,dest,budget):
            dest.write_bytes(b"photo")
            return 5
        with tempfile.TemporaryDirectory() as folder, patch.object(ig,"connected_account",return_value=account), \
                patch.object(ig,"public_creator",return_value="creator"), patch.object(ig,"graph_page",return_value=media) as graph, \
                patch.object(ig,"fetch_media",side_effect=fetch), patch.object(ig,"media_info") as fallback:
            files,partial=ig.download(f"https://instagram.com/p/{code}/",Path(folder))
            self.assertEqual(files[0].read_bytes(),b"photo")
            self.assertFalse(partial)
            self.assertIn("business_discovery.username(creator)",graph.call_args.args[2])
            fallback.assert_not_called()

    def test_saved_session_automatically_used_only_with_sessionid(self):
        self.env_file.write_text("FRAMECRAFT_INSTAGRAM_COOKIES='# Netscape HTTP Cookie File\n"
                                 ".instagram.com\tTRUE\t/\tTRUE\t2147483647\tcsrftoken\ttest-only'\n")
        with patch.object(ig,"resolve",return_value=([],False)) as resolve:
            ig.download("https://instagram.com/p/ABCabc123/",Path(self.config.name))
            self.assertEqual(len(resolve.call_args.args),2)
            self.env_file.write_text(self.env_file.read_text().replace("csrftoken","sessionid"))
            ig.download("https://instagram.com/p/ABCabc123/",Path(self.config.name))
            self.assertEqual(len(resolve.call_args.args),4)
            self.assertFalse(resolve.call_args.args[2].exists())

    def test_reel_from_normal_page_when_info_is_gated(self):
        code = "ABCabc123"
        data = {"if_not_gated_logged_out": {"pk": ig.numeric_id(code), "media_type": 2,
                "video_versions": [{"url": "https://s.cdninstagram.com/video.mp4", "width":1080, "height":1920}]}}
        page = '<script type="application/json">' + json.dumps(data) + '</script>'
        def fetch(url, dest, remaining):
            dest.write_bytes(b"video")
            return 5
        with tempfile.TemporaryDirectory() as folder, patch.object(ig, "media_info", side_effect=PermissionError()), \
                patch("instagram.urllib.request.urlopen", return_value=io.BytesIO(page.encode())) as opened, \
                patch.object(ig, "fetch_media", side_effect=fetch):
            files, partial = ig.download("https://instagram.com/creator/reel/"+code+"/?igsh=test", Path(folder))
            self.assertFalse(partial)
            self.assertEqual(files[0].read_bytes(), b"video")
            self.assertEqual(opened.call_args.args[0].full_url, "https://www.instagram.com/reel/"+code+"/")

    def test_session_is_scoped_and_removed(self):
        cookies = ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\ttest-only\n.other.test\tTRUE\t/\tTRUE\t0\tother\tignore"
        paths = []
        def resolve(link, directory, path, opener):
            paths.append(path)
            self.assertNotIn("other.test", path.read_text())
            self.assertIn("sessionid", path.read_text())
            return [], False
        with tempfile.TemporaryDirectory() as folder, patch.object(ig, "resolve", side_effect=resolve):
            ig.download("https://instagram.com/p/ABCabc123", Path(folder), cookies)
        self.assertFalse(paths[0].exists())

    def test_login_failure_is_actionable(self):
        result = SimpleNamespace(returncode=1, stderr=b"Instagram returned an empty media response")
        with tempfile.TemporaryDirectory() as folder, patch.object(ig, "media_info", side_effect=ValueError()), \
                patch.object(ig, "embedded_media", return_value=[]), patch("instagram.shutil.which", return_value=None), \
                patch("instagram.subprocess.run", return_value=result):
            with self.assertRaisesRegex(ig.InstagramError, "anonymous access"):
                ig.download("https://instagram.com/reel/ABCabc123/", Path(folder))

    def test_best_available_after_failed_cdn_rendition(self):
        media={"image_versions2":{"candidates":[{"width":1280,"height":960,"url":"https://s.fbcdn.net/best"},
                                                {"width":640,"height":480,"url":"https://s.fbcdn.net/next"}]}}
        with tempfile.TemporaryDirectory() as folder, patch.object(ig,"fetch_media",side_effect=[OSError(),123]) as fetch:
            ig.save_renditions(media,"ABCabc123",Path(folder))
        self.assertEqual([entry.args[0] for entry in fetch.call_args_list],["https://s.fbcdn.net/best","https://s.fbcdn.net/next"])
        self.assertFalse(ig.cdn_url("https://s.fbcdn.net.example.org/redirect"))
