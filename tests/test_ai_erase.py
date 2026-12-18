import base64
import io
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import cv2
import httpx
import numpy as np
from PIL import Image

import ai_erase
import framecraft_config
from eraser import erase_api
from imaging import encode_png


def stream(*events):
    body = b": keep-alive\n\n" + b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events)
    return httpx.Response(200, headers={"Content-Type": "text/event-stream; charset=utf-8"},
                          content=iter([body[:29], body[29:]]))


def image_chunk(color):
    picture = Image.new("RGB", (32, 32), color)
    buf = io.BytesIO()
    picture.save(buf, "PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    return {"choices": [{"delta": {"images": [{"image_url": {"url": url}}]}}]}


class GatewayTest(unittest.TestCase):
    def test_project_dotenv_and_hosted_environment(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {}, clear=True):
            config = Path(directory) / ".env"
            with mock.patch.object(framecraft_config, "ENV_FILE", config):
                self.assertIsNone(ai_erase.gateway())
                config.write_text("FRAMECRAFT_GATEWAY_URL=https://gateway.test/\n"
                                  "FRAMECRAFT_GATEWAY_API_KEY='literal-${NAME}#value'\n")
                self.assertEqual(ai_erase.gateway(), ("https://gateway.test", "literal-${NAME}#value"))
                os.environ["FRAMECRAFT_GATEWAY_API_KEY"] = "hosted-key"
                self.assertEqual(ai_erase.gateway(), ("https://gateway.test", "hosted-key"))
                config.unlink()
                self.assertIsNone(ai_erase.gateway())
                os.environ["FRAMECRAFT_GATEWAY_URL"] = "https://hosted.test"
                self.assertEqual(ai_erase.gateway(), ("https://hosted.test", "hosted-key"))
                os.environ["FRAMECRAFT_GATEWAY_URL"] = "http://hosted.test"
                self.assertIsNone(ai_erase.gateway())

    def test_524_retries_compact_and_uses_the_final_streamed_image(self):
        image = np.zeros((1200, 2200, 3), np.uint8)
        timeout = httpx.Response(524)
        response = stream(image_chunk("red"), image_chunk("blue"), {"choices": [{"finish_reason": "stop"}]})
        with mock.patch.object(ai_erase, "gateway", return_value=("https://gateway.test", "test")), \
             mock.patch.object(httpx, "stream", side_effect=[closing(timeout), closing(response)]) as send, \
             mock.patch.object(ai_erase.time, "sleep"):
            edited = ai_erase.ask_model(image, "Remove all the text from this image.")
        self.assertTrue((edited == (0, 0, 255)).all())
        self.assertEqual(send.call_count, 2)
        self.assertTrue(response.is_closed)
        for call in send.call_args_list:
            self.assertEqual(call.args, ("POST", "https://gateway.test/v1/chat/completions"))
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer test")
            self.assertIn("text/event-stream", call.kwargs["headers"]["Accept"])
            self.assertFalse(call.kwargs["follow_redirects"])
        requests = [call.kwargs["json"] for call in send.call_args_list]
        self.assertTrue(all(body["stream"] and body["model"] == "vertex_ai/" + ai_erase.MODEL for body in requests))
        self.assertEqual(requests[0]["image_config"]["image_size"], "2K")
        self.assertNotIn("image_size", requests[1]["image_config"])
        for body, width in zip(requests, (2048, 1280)):
            image_url, text = body["messages"][0]["content"]
            self.assertEqual(text["text"], "Remove all the text from this image.")
            with Image.open(io.BytesIO(base64.b64decode(image_url["image_url"]["url"].split(",")[1]))) as working:
                self.assertEqual(working.width, width)

    def test_access_failures_are_specific_private_and_not_retried(self):
        ray = "abcdef0123456789-BOM"
        blocked = json.dumps({"error_code": 1010, "detail": "private"}).encode()
        cases = [
            (httpx.Response(401, text="private"), "401.*API key"),
            (httpx.Response(403, headers={"cf-ray": ray}, text="private"), "403.*model permissions"),
            (httpx.Response(403, headers={"cf-ray": ray}, content=iter([blocked[:16], blocked[16:]])),
             "Cloudflare.*1010.*" + ray),
            (httpx.Response(403, headers={"cf-mitigated": "challenge", "cf-ray": "private"}, text="private"),
             "Cloudflare.*browser check"),
        ]
        for response, expected in cases:
            with self.subTest(expected=expected), mock.patch.object(httpx, "stream", return_value=closing(response)) as send, \
                    mock.patch.object(ai_erase, "gateway", return_value=("https://gateway.test", "private")), \
                    mock.patch.object(ai_erase.time, "sleep") as wait, self.assertLogs("framecraft.erase", "WARNING") as logs:
                with self.assertRaisesRegex(ai_erase.GatewayError, expected) as err:
                    ai_erase.ask_model(np.zeros((32, 32, 3), np.uint8), "private")
                self.assertEqual(err.exception.code, response.status_code)
                self.assertNotIn("private", str(err.exception) + "".join(logs.output))
                if response.status_code == 403:
                    self.assertNotIn("key", str(err.exception))
                send.assert_called_once()
                wait.assert_not_called()
                self.assertTrue(response.is_closed)

    def test_non_streaming_image_and_network_errors(self):
        message = image_chunk("blue")["choices"][0]["delta"]
        body = json.dumps({"choices": [{"message": message}]}).encode()
        response = httpx.Response(200, headers={"Content-Type": "application/json"}, content=iter([body]))
        with mock.patch.object(httpx, "stream", return_value=closing(response)):
            edited = ai_erase.fetch_edit("https://gateway.test", "test", {})
            self.assertTrue((edited == (0, 0, 255)).all())
        for cause, code in [(httpx.ReadTimeout("private"), 504), (httpx.ConnectError("private"), 502)]:
            with self.subTest(code=code), mock.patch.object(httpx, "stream", side_effect=cause):
                with self.assertRaises(ai_erase.GatewayError) as err:
                    ai_erase.fetch_edit("https://gateway.test", "test", {})
                self.assertEqual(err.exception.status, code)
                self.assertNotIn("private", str(err.exception))

    def test_incomplete_or_filtered_stream_never_pastes_a_preliminary_image(self):
        for ending, problem in [(None, "before the edit finished"), ("length", "output limit"), ("content_filter", "safety filter")]:
            part = [{"choices": [{"finish_reason": ending}]}] if ending else []
            with self.subTest(ending=ending), closing(stream(image_chunk("red"), *part)) as response:
                with self.assertRaisesRegex(ai_erase.ImageError, problem):
                    ai_erase.read_edit(response)


class PasteBackTest(unittest.TestCase):
    def test_automatic_render_and_export_remove_all_text_without_a_selection(self):
        rows, columns = np.indices((240, 420))
        clean = np.stack((50 + columns//6, 60 + rows//4, 75 + (rows+columns)//8), axis=2).astype(np.uint8)
        repaint = clean.copy()
        cv2.circle(clean, (360, 62), 25, (230, 170, 65), -1, cv2.LINE_AA)
        cv2.circle(repaint, (361, 63), 25, (230, 170, 65), -1, cv2.LINE_AA)
        image = cv2.cvtColor(clean, cv2.COLOR_RGB2RGBA)
        image[:10, :, 3] = 0
        image[10:20, :, 3] = 128
        cv2.putText(image, "TITLE", (20, 90), cv2.FONT_HERSHEY_SIMPLEX, 2, (250, 250, 250, 255), 5)
        cv2.putText(image, "2026", (260, 205), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (8, 8, 8, 255), 4)
        original = io.BytesIO()
        Image.fromarray(image).save(original, "PNG", icc_profile=b"source-profile")
        painted = cv2.resize(repaint + 4, (504, 288))
        with mock.patch.object(ai_erase, "ask_model", return_value=painted) as ask:
            result = erase_api("render", original.getvalue(), {"engine": "ai"}, base64.b64decode)
        ask.assert_called_once()
        source, prompt = ask.call_args.args
        np.testing.assert_array_equal(source, image[:, :, :3])
        self.assertEqual(prompt, ai_erase.AUTO_PROMPT)
        exported = erase_api("export", original.getvalue(), {"patches": result["patches"]}, base64.b64decode)
        with Image.open(io.BytesIO(base64.b64decode(exported["png"]))) as output:
            self.assertEqual(output.info["icc_profile"], b"source-profile")
            restored = np.asarray(output)
        np.testing.assert_array_equal(restored[:, :, 3], image[:, :, 3])
        np.testing.assert_array_equal(restored[:20], image[:20])
        np.testing.assert_array_equal(restored[125:140], image[125:140])
        np.testing.assert_array_equal(restored[:110, 310:], image[:110, 310:])
        lettering = np.any(image[:, :, :3] != clean, axis=2)
        np.testing.assert_allclose(restored[lettering, :3], clean[lettering], atol=3)

    def test_model_returning_only_a_slight_tint_produces_no_patches(self):
        image = np.full((64, 80, 4), 120, np.uint8)
        with mock.patch.object(ai_erase, "ask_model", return_value=image[:, :, :3] + 8):
            result = erase_api("render", encode_png(image), {"engine": "ai"}, base64.b64decode)
        self.assertEqual(result["patches"], [])
        self.assertIn("no visible text edits", result["methods"][0])

    def test_only_the_grown_letter_area_changes_and_follows_the_ai_picture(self):
        rng = np.random.default_rng(1)
        base = cv2.GaussianBlur(rng.integers(0, 255, (360, 640, 3), np.uint8), (0, 0), 3)
        image = np.dstack([base, np.full((360, 640), 255, np.uint8)])
        lettered = image.copy()
        cv2.putText(lettered, "TITLE", (180, 200), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255, 255), 12)
        mask = (np.abs(lettered.astype(int) - image.astype(int)).sum(axis=2) > 0).astype(np.uint8) * 255
        # The AI answers at its own size (like 1376x768 for 1280x720) with the letters gone.
        painted = cv2.resize(base, (688, 386), interpolation=cv2.INTER_CUBIC)
        with mock.patch.object(ai_erase, "ask_model", return_value=painted) as ask:
            output, written = ai_erase.ai_restore(lettered, mask, texts=["TITLE"])
        self.assertIn('"TITLE"', ask.call_args.args[1])
        self.assertTrue(written[mask > 0].all())
        untouched = written == 0
        self.assertTrue(untouched.any())
        self.assertTrue((output[untouched] == lettered[untouched]).all())
        letters = mask > 0
        self.assertLess(np.abs(output[letters, :3].astype(int) - base[letters].astype(int)).mean(), 12)


if __name__ == "__main__":
    unittest.main()


class LaneTest(unittest.TestCase):
    def test_edits_wait_their_turn_in_arrival_order_and_report_their_place(self):
        import threading
        lane = ai_erase.Lane(1)
        order, release = [], threading.Event()
        started = {name: threading.Event() for name in ("first", "second", "third")}

        def edit(name):
            with lane.turn(name):
                order.append(name)
                started[name].set()
                release.wait(5)

        workers = []
        for name in ("first", "second", "third"):
            workers.append(threading.Thread(target=edit, args=(name,)))
            workers[-1].start()
            if name == "first":
                self.assertTrue(started["first"].wait(1))
            else:
                for _ in range(200):
                    if lane.status(name):
                        break
                    threading.Event().wait(.005)
        self.assertEqual(lane.status("first"), {})
        self.assertEqual(lane.status("second"), {"ahead": 1})
        self.assertEqual(lane.status("third"), {"ahead": 2})
        lane.backing_off("first", True)
        self.assertEqual(lane.status("first"), {"retrying": True})
        release.set()
        for worker in workers:
            worker.join(5)
        self.assertEqual(order, ["first", "second", "third"])
        self.assertEqual((lane.waiting, lane.active, lane.retrying), ([], set(), set()))


class ExactSelectionTest(unittest.TestCase):
    def test_box_or_brush_selection_only_changes_the_marked_area(self):
        rng = np.random.default_rng(3)
        image = np.dstack([rng.integers(40, 200, (240, 360, 3), dtype=np.uint8), np.full((240, 360), 255, np.uint8)])
        mask = np.zeros((240, 360), np.uint8)
        mask[60:120, 80:220] = 255
        repainted = rng.integers(40, 200, (240, 360, 3), dtype=np.uint8)  # Gemini repainted the whole picture
        with mock.patch.object(ai_erase, "ask_model", return_value=repainted) as ask:
            output, written = ai_erase.ai_restore(image, mask, exact=True)
        self.assertEqual(ask.call_args.args[1], ai_erase.AUTO_PROMPT)
        edge = cv2.dilate(mask, ai_erase.ellipse(6))
        np.testing.assert_array_equal(output[edge == 0], image[edge == 0])
        self.assertTrue((written[mask > 0] > 0).all())
        self.assertGreater((output[70:110, 90:210, :3] != image[70:110, 90:210, :3]).any(axis=2).mean(), .95)

    def test_render_api_passes_exact_only_with_a_mask(self):
        image = np.full((40, 60, 4), 255, np.uint8)
        mask = np.zeros((40, 60), np.uint8)
        mask[10:20, 10:30] = 255
        payload = {"engine": "ai", "exact": True, "mask": base64.b64encode(encode_png(mask)).decode()}
        with mock.patch.object(ai_erase, "ai_restore", return_value=(image, mask)) as restore:
            erase_api("render", encode_png(image), payload, base64.b64decode)
            erase_api("render", encode_png(image), {"engine": "ai", "exact": True}, base64.b64decode)
        self.assertEqual([call.kwargs["exact"] for call in restore.call_args_list], [True, False])


class BlendQualityTest(unittest.TestCase):
    def test_automatic_ignores_scattered_specks_but_keeps_solid_text_shapes(self):
        mask = np.zeros((360, 640), np.uint8)
        mask[100:160, 200:420] = 255                      # a block of removed lettering
        rng = np.random.default_rng(1)
        ys, xs = rng.integers(0, 360, 1500), rng.integers(0, 640, 1500)
        mask[ys, xs] = 255                                # grain the model merely redrew
        kept = ai_erase.significant(mask)
        self.assertTrue((kept[100:160, 200:420] > 0).all())
        outside = kept.copy()
        outside[95:165, 195:425] = 0
        self.assertLess(int((outside > 0).sum()), 15)  # of 1500 specks; a few chain onto the block's edge

    def test_box_fill_meets_the_original_without_a_tone_step_and_gets_its_grain_back(self):
        rng = np.random.default_rng(2)
        base = np.full((300, 500, 3), 90, np.float32) + rng.normal(0, 9, (300, 500, 1))
        rgb = np.clip(base, 0, 255).astype(np.uint8)
        painted = np.full_like(rgb, 60)                  # darker and perfectly smooth, like a model fill
        mask = np.zeros((300, 500), np.uint8)
        mask[100:200, 150:350] = 255
        image = np.dstack([rgb, np.full((300, 500), 255, np.uint8)])
        with mock.patch.object(ai_erase, "ask_model", return_value=painted):
            output, _ = ai_erase.ai_restore(image, mask, exact=True)
        inside = output[110:190, 160:340, :3].astype(np.float32)
        self.assertLess(abs(inside.mean() - rgb.astype(np.float32).mean()), 6)
        self.assertGreater(inside[..., 0].std(), 5)
