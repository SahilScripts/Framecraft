import base64
import io
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageChops, ImageDraw, ImageStat

from photopea import available, chrome_path


WEB = Path(__file__).resolve().parents[1] / "web"


def serve_studio(route):
    url = urlsplit(route.request.url)
    if url.hostname != "framecraft.test":
        return route.abort()
    if url.path == "/api/status":
        return route.fulfill(json={})
    resource = WEB / (url.path.lstrip("/") or "index.html")
    if resource.is_file():
        return route.fulfill(path=resource)
    route.fulfill(status=404)


@unittest.skipUnless(available(), "Requires Playwright and Chrome")
class ProfileGridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        runtime = sync_playwright().start()
        cls.addClassCleanup(runtime.stop)
        cls.browser = runtime.chromium.launch(executable_path=chrome_path())
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        from playwright.sync_api import expect

        self.background = (40, 90, 140)
        self.top, self.bottom = (210, 60, 40), (235, 185, 45)
        picture = Image.new("RGB", (540, 960), self.background)
        draw = ImageDraw.Draw(picture)
        draw.rectangle((180, 0, 360, 80), fill=self.top)
        draw.rectangle((140, 880, 400, 959), fill=self.bottom)
        buffer = io.BytesIO()
        picture.save(buffer, "PNG")
        self.page = self.browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        self.addCleanup(self.page.close)
        self.page.route("**/*", serve_studio)
        self.page.goto("http://framecraft.test/")
        self.page.locator('#studio a[href="#profile-grid"]').click()
        self.page.locator("#pg-file").set_input_files({
            "name": "cover.png", "mimeType": "image/png", "buffer": buffer.getvalue(),
        })
        expect(self.page.locator("#pg-save")).to_be_enabled()
        self.grid = self.page.locator("#pg-grid")

    def assert_export(self, markers):
        with self.page.expect_download() as download:
            self.page.locator("#pg-save").click()
        self.assertEqual(download.value.suggested_filename, "cover-profile-grid.jpg")
        with Image.open(download.value.path()) as exported:
            self.assertEqual((exported.format, exported.size), ("JPEG", (1080, 1920)))
            for point, expected in markers:
                actual = exported.getpixel(point)
                self.assertLess(max(abs(first - second) for first, second in zip(actual, expected)), 8, point)
            crop = exported.crop((0, 240, 1080, 1680)).resize((540, 720), Image.Resampling.BILINEAR)
        data = self.grid.evaluate("canvas => canvas.toDataURL().split(',')[1]")
        with Image.open(io.BytesIO(base64.b64decode(data))) as preview:
            difference = ImageChops.difference(crop, preview.convert("RGB"))
            self.assertLess(max(ImageStat.Stat(difference).mean), 2)

    def test_original_fit_and_shifted_grid_are_baked_into_the_jpg(self):
        black = (0, 0, 0)
        self.assertTrue(self.grid.is_visible())
        self.assert_export([((2, 2), self.background), ((540, 30), self.top), ((540, 1900), self.bottom)])
        self.page.get_by_role("button", name="Fit whole image").click()
        self.assert_export([((540, 30), black), ((25, 960), black), ((540, 302), self.top), ((540, 1618), self.bottom)])
        self.page.get_by_role("button", name="Fill cover").click()
        self.grid.scroll_into_view_if_needed()
        bounds = self.grid.bounding_box()
        middle = bounds["y"] + bounds["height"] / 2
        self.page.mouse.move(bounds["x"] + bounds["width"] / 2, middle)
        self.page.mouse.down()
        self.page.mouse.move(bounds["x"] + bounds["width"] / 2, middle + bounds["height"] / 3)
        self.page.mouse.up()
        self.assertEqual(self.page.locator("#pg-vertical").input_value(), "240")
        self.page.get_by_role("button", name="Reel cover 9:16").click()
        self.assertTrue(self.page.locator("#pg-cover").is_visible())
        self.assert_export([((540, 30), black), ((540, 302), self.top), ((4, 246), self.background)])

    def test_pinch_anchors_under_fingers_and_continues_with_one_finger(self):
        self.grid.scroll_into_view_if_needed()
        bounds = self.grid.bounding_box()
        middle_x = bounds["x"] + bounds["width"] / 2
        middle_y = bounds["y"] + bounds["height"] / 2
        scale = 1080 / bounds["width"]
        session = self.page.context.new_cdp_session(self.page)

        def touch(kind, points):
            session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [
                {"id": identity, "x": middle_x + offset_x, "y": middle_y + offset_y}
                for identity, offset_x, offset_y in points
            ]})

        touch("touchStart", [(1, -25, 10)])
        touch("touchStart", [(1, -25, 10), (2, 55, 10)])
        touch("touchMove", [(1, -40, 10), (2, 80, 10)])
        self.assertAlmostEqual(float(self.page.locator("#pg-zoom").input_value()), 150, delta=.1)
        self.assertAlmostEqual(float(self.page.locator("#pg-horizontal").input_value()), -2.5 * scale, delta=2)
        self.assertAlmostEqual(float(self.page.locator("#pg-vertical").input_value()), -5 * scale, delta=2)
        touch("touchEnd", [(2, 80, 10)])
        touch("touchMove", [(1, -20, 15)])
        touch("touchEnd", [])
        self.assertAlmostEqual(float(self.page.locator("#pg-horizontal").input_value()), 17.5 * scale, delta=2)
        self.assertAlmostEqual(float(self.page.locator("#pg-vertical").input_value()), 0, delta=2)
        self.assertAlmostEqual(float(self.page.locator("#pg-zoom").input_value()), 150, delta=.1)
        self.assertFalse(self.page.locator(".pg-frame.is-adjusting").count())
        self.assert_export([((540, 960), self.background)])
