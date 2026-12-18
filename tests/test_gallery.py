import tempfile
import unittest
from pathlib import Path
import httpx

from gallery import connect, initialize, lookup
from gallery_crawl import extract, page_url, save_rows
from gallery_media import candidates, inspect, media_schema, original_url, sync_keys


class GalleryTests(unittest.TestCase):
    def test_all_sources_and_filtered_search_deduplicate_within_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = connect(Path(tmp) / "test.db")
            self.addCleanup(db.close)
            initialize(db)
            media_schema(db)
            base = "https://static.sadhguru.org/d/46272/"
            rows = [
                (base + file, "", "Mountain", "", "", "", "", kind, grade)
                for file, kind, grade in [
                    ("hill.jpg?w=100", "Article", 1),
                    ("hill.jpg?w=200", "Design asset", 2),
                    ("icon.svg", "Design asset", 1),
                    ("peak.jpg", "Site", 1),
                ]
            ]
            save_rows(db, rows)
            sync_keys(db)
            for query in ("", "mountain"):
                all_items = lookup(db, query)["items"]
                self.assertCountEqual([item["url"] for item in all_items],
                                      [base + name for name in ("hill.jpg", "icon.svg", "peak.jpg")])
                for kind, expected in [("", ["Article", "Site"]), ("Article", ["Article"]),
                                       ("Design asset", ["Design asset", "Design asset"])]:
                    items = lookup(db, query, kind)["items"]
                    self.assertCountEqual([item["kind"] for item in items], expected)

    def test_largest_published_source_and_vector_validation(self):
        small="https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Mountain.jpg/220px-Mountain.jpg"
        self.assertEqual(list(candidates([small,small])),
                         ["https://upload.wikimedia.org/wikipedia/commons/a/ab/Mountain.jpg",small])
        url="https://static.sadhguru.org/logo.svg"
        for body,expected in [(b'<svg xmlns="http://www.w3.org/2000/svg"/>',"vector"),(b"<html/>","failed")]:
            with httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,content=body))) as client:
                self.assertEqual(inspect(client,(url,url))[5],expected)

    def test_scope_and_cdn_original(self):
        self.assertIsNone(page_url("https://isha.sadhguru.org/in/en","https://outside.example/in/en/page"))
        self.assertIsNone(page_url("https://isha.sadhguru.org/in/en","/in/hi/yoga"))
        self.assertEqual(page_url("https://isha.sadhguru.org/in/en","/en/blog/article/story#photo"),
                         "https://isha.sadhguru.org/en/blog/article/story")
        self.assertEqual(original_url("https://www.datocms-assets.com/46272/photo.jpg?w=400"),
                         "https://static.sadhguru.org/d/46272/photo.jpg")

    def test_article_extraction_and_description_search(self):
        url="https://isha.sadhguru.org/en/blog/article/workshop"
        body=b'''<html><head><title>Meditation workshop</title></head><body>
        <a href="/in/en/visit">Visit</a>
        <figure><img alt="People sitting on grass" src="small.jpg"
        srcset="https://static.sadhguru.org/d/46272/group.jpg?w=300 300w, https://static.sadhguru.org/d/46272/group.jpg?w=1400 1400w">
        <figcaption>Under the trees</figcaption></figure>
        <script type="application/json" id="__NEXT_DATA__">{"photo":{"alt":"Blue sky","url":"https://static.sadhguru.org/d/46272/sky.jpg"}}</script></body></html>'''
        links,rows=extract(body,url)
        self.assertIn("https://isha.sadhguru.org/in/en/visit",links)
        self.assertEqual(len(rows),2)
        with tempfile.TemporaryDirectory() as tmp:
            db=connect(Path(tmp)/"test.db")
            try:
                initialize(db);media_schema(db);save_rows(db,rows);sync_keys(db)
                answer=lookup(db,"a photo of people seated on grass","Article")
                self.assertEqual(len(answer["items"]),1)
                self.assertEqual(answer["items"][0]["url"],"https://static.sadhguru.org/d/46272/group.jpg")
                self.assertEqual(lookup(db,"' OR 1=1")["items"],[])
            finally:
                db.close()
