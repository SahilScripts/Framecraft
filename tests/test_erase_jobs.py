import base64
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import server
from ai_erase import GatewayError
from erase_jobs import EraseJobs, TTL
from photopea import available, chrome_path


class EraseJobTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        listener = server.StudioServer(("127.0.0.1", 0), server.App)
        self.addCleanup(listener.server_close)
        listener.public_host = None
        listener.media_root = Path(temporary.name)
        self.jobs = listener.erase_jobs = EraseJobs(listener.media_root / "jobs")
        thread = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": .03}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{listener.server_port}", trust_env=False)
        self.addCleanup(self.client.close)
        self.key = "abc12345" * 4
        self.path = "/api/erase/job/" + self.key
        self.headers = {"Prefer": "respond-async", "Idempotency-Key": self.key}
        self.body = {"image": base64.b64encode(b"source").decode(), "engine": "ai", "filename": "cover.png"}

    def submit(self, body=None):
        return self.client.post("/api/erase/render", headers=self.headers, json=body or self.body)

    @unittest.skipUnless(available(), "Requires Playwright and Chrome")
    def test_browser_previews_uploads_and_only_starts_ai_on_click(self):
        from playwright.sync_api import expect, sync_playwright

        finish = threading.Event()

        def work(*args):
            if not finish.wait(10):
                raise TimeoutError
            return {"patches": [], "methods": ["Text removed with AI"], "warnings": []}

        with sync_playwright() as driver, patch.object(server, "ai_gateway", return_value=True), \
                patch.object(server, "erase_api", side_effect=work) as render:
            browser = driver.chromium.launch(executable_path=chrome_path())
            page = browser.new_page(reduced_motion="no-preference")
            page.route("https://**/*", lambda route: route.abort())
            page.add_init_script("localStorage.setItem('er-mode', 'ai')")
            page.goto(str(self.client.base_url).rstrip("/") + "/#erase")
            modes = page.get_by_role("group", name="Removal method").get_by_role("button")
            expect(modes).to_have_text(["Traditional", "AI"])
            expect(modes.first).to_have_attribute("aria-pressed", "true")
            status = page.locator("#er-message")
            run = page.locator("#er-run")
            sample = (Path(__file__).parent / "fixtures" / "astronaut.jpg").read_bytes()

            page.locator("#er-sample").click()
            expect(run).to_be_enabled()
            modes.last.click()
            expect(run).to_have_text("Remove Text")
            page.locator("#er-files").set_input_files([
                {"name": name, "mimeType": "image/jpeg", "buffer": sample} for name in ("one.jpg", "two.jpg")
            ])
            expect(status).to_contain_text("one.jpg")
            page.locator("#er-queue").select_option(label="two.jpg")
            expect(status).to_contain_text("two.jpg")
            expect(run).to_be_enabled()
            self.assertEqual(page.locator("#er-message.loading").count(), 0)
            render.assert_not_called()

            try:
                with page.expect_response(lambda r: r.url.endswith("/api/erase/render") and r.status == 202):
                    run.click()
                expect(run).to_be_disabled()
                expect(status).to_contain_text("Gemini is removing text from two.jpg")
                animation = "el => getComputedStyle(el, '::before').animationName"
                self.assertEqual(status.evaluate(animation), "er-spin")
                page.emulate_media(reduced_motion="reduce")
                self.assertEqual(status.evaluate(animation), "none")
            finally:
                finish.set()
            expect(status).to_have_text("Text removed with AI")
            expect(page.locator("#er-save")).to_be_enabled()
            self.assertEqual(page.locator("#er-message.loading").count(), 0)
            render.assert_called_once()
            self.assertEqual(render.call_args.args[2]["filename"], "two.jpg")

            render.side_effect = GatewayError(524)
            run.click()
            expect(page.locator("#er-message.error")).to_contain_text("524")
            expect(run).to_be_enabled()
            self.assertEqual(page.locator("#er-message.loading").count(), 0)
            page.goto(str(self.client.base_url).rstrip("/") + "/#studio")
            page.locator('#studio a[href="#erase"]').click()
            expect(modes.first).to_have_attribute("aria-pressed", "true")
            self.assertEqual(render.call_count, 2)
            browser.close()

    def test_detached_render_is_idempotent_and_result_survives_a_lost_poll(self):
        entered, finish = threading.Event(), threading.Event()
        result = {"patches": [], "methods": ["test"], "warnings": []}

        def work(*args):
            entered.set()
            if not finish.wait(5):
                raise TimeoutError
            return result

        with patch.object(server, "erase_api", side_effect=work) as render:
            try:
                first = self.submit()
                self.assertEqual((first.status_code, first.json()["job"]), (202, self.key))
                self.assertTrue(entered.wait(1))
                self.assertEqual(self.client.get(self.path).status_code, 202)
                self.assertEqual(self.submit().status_code, 202)
                self.assertEqual(self.submit({**self.body, "image": "bmV3"}).status_code, 409)
            finally:
                finish.set()
            for _ in range(100):
                received = self.client.get(self.path)
                if received.status_code != 202:
                    break
            self.assertEqual((received.status_code, received.json()), (200, result))
            self.assertEqual(self.client.get(self.path).json(), result)
            self.assertEqual(render.call_count, 1)
            with patch("erase_jobs.time.monotonic", return_value=self.jobs.jobs[self.key].finished + TTL + 2):
                self.jobs.expire()
            self.assertEqual(self.client.get(self.path).status_code, 404)
            self.assertFalse((self.jobs.directory / self.key).exists())

    def test_upstream_timeout_has_a_reference_and_distinct_http_status(self):
        with patch.object(server, "erase_api", side_effect=GatewayError(524)), self.assertLogs("framecraft.erase", "INFO") as events:
            self.assertEqual(self.submit().status_code, 202)
            for _ in range(100):
                received = self.client.get(self.path)
                if received.status_code != 202:
                    break
        self.assertEqual(received.status_code, 504)
        self.assertEqual(received.json()["job"], self.key)
        self.assertEqual(received.json()["state"], "failed")
        self.assertIn("524", received.json()["error"])
        self.assertIn("cover.png", "\n".join(events.output))
        self.assertIn("524", "\n".join(events.output))


class QueueLimitTest(unittest.TestCase):
    def test_full_queue_refuses_new_edits_and_polls_show_queue_place(self):
        import erase_jobs
        with tempfile.TemporaryDirectory() as directory:
            hold = threading.Event()
            jobs = EraseJobs(Path(directory) / "jobs", lambda key: {"ahead": 3})
            try:
                for index in range(erase_jobs.MAX_PENDING):
                    jobs.start(f"{index:032x}", b"s", "a.png", lambda: hold.wait(5) and {}, lambda: None)
                self.assertEqual(jobs.read(f"{0:032x}"), ({"job": f"{0:032x}", "state": "working", "ahead": 3}, 202))
                with self.assertRaises(erase_jobs.QueueFull) as refused:
                    jobs.start("f" * 32, b"s", "a.png", dict, lambda: None)
                self.assertEqual(refused.exception.status, 503)
            finally:
                hold.set()
