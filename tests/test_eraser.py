"""Run with python -m unittest discover -s tests. Face fixture is a crop of NASA's
public-domain Eileen Collins portrait distributed as skimage.data.astronaut."""
import io
from contextlib import nullcontext
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from eraser import candidates, erase_api, glyph_mask, restore
from imaging import detect_text, encode_png

ROOT = Path(__file__).resolve().parents[1]


def example(kind):
    if kind == "face":
        base = Image.open(ROOT/"tests/fixtures/astronaut.jpg").convert("RGB")
        rgb = np.array(base)
        origin = (40, 96)
        scale = 1.25
    else:
        asset = "sample-paper.webp" if kind == "light" else "sample-alpine.webp"
        rgb = np.asarray(Image.open(ROOT/"web/assets"/asset).resize((540, 304))).copy()
        if kind == "light":
            rgb = (rgb*.32 + 165).astype(np.uint8)
        else:
            rgb = (cv2.bilateralFilter(rgb, 7, 50, 50)*.47).astype(np.uint8)
        origin = (105, 118)
        scale = 1.3
    clean = cv2.cvtColor(rgb, cv2.COLOR_RGB2RGBA)
    image = clean.copy()
    text = "STUDIO"
    def draw(offset, color):
        cv2.putText(image, text, (origin[0]+offset[0],origin[1]+offset[1]), cv2.FONT_HERSHEY_DUPLEX,
                    scale, color, 2, cv2.LINE_AA)
    if kind == "face":
        cv2.putText(image, text, origin, cv2.FONT_HERSHEY_DUPLEX, scale, (16, 16, 16, 255), 5, cv2.LINE_AA)
    if kind == "shadow":
        draw((4, 4), (0, 0, 0, 255))
    draw((0, 0), (7, 8, 9, 255) if kind == "light" else (246, 241, 226, 255))
    y, x = np.where(np.any(image != clean, axis=2))
    box = dict(x=int(x.min()), y=int(y.min()), w=int(np.ptp(x)+1),
               h=int(np.ptp(y)+1))
    return image, clean, box


class EraserTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("tesseract"), "OCR executable required")
    def test_four_backgrounds(self):
        for kind in ("painting", "light", "shadow", "face"):
            with self.subTest(kind=kind):
                image, clean, box = example(kind)
                x, y, glyphs = glyph_mask(image, box)
                mask = np.zeros(image.shape[:2], np.uint8)
                mask[y:y+glyphs.shape[0], x:x+glyphs.shape[1]] = glyphs
                self.assertLess(np.mean(glyphs > 0), .92)
                source = image[y:y+glyphs.shape[0], x:x+glyphs.shape[1]]
                self.assertIn("STUDIO", " ".join(r["text"] for r in detect_text(encode_png(source), "eng", "word")).upper())
                output, methods, warnings = restore(image, mask, "auto")
                self.assertTrue(np.array_equal(output[mask==0], image[mask==0]))
                self.assertFalse(warnings, warnings)
                cleaned = output[y:y+glyphs.shape[0], x:x+glyphs.shape[1]]
                self.assertEqual(detect_text(encode_png(cleaned), "eng", "word", min_confidence=65), [])
                ink = np.any(image != clean,axis=2)
                def error(a):
                    return abs(a[ink,:3].astype(float)-clean[ink,:3]).mean()
                self.assertLess(error(output), error(image)*.55)
    def test_uniform_region_is_empty(self):
        image = np.full((100,140,4), 230, np.uint8)
        self.assertFalse(glyph_mask(image,dict(x=0,y=0,w=100,h=60))[2].any())
    def test_png_export_preserves_transparent_values_and_profile(self):
        image, _, box = example("light")
        image[:30,:,3]=0
        mask = np.zeros(image.shape[:2], np.uint8)
        mask[80:117,120:150] = 255
        original=io.BytesIO()
        Image.fromarray(image).save(original,"PNG",icc_profile=b"test-profile")
        import base64
        with patch("eraser.detect_text",return_value=[]):
            reply=erase_api("render",original.getvalue(),{"mask":encode_png(mask),"engine":"local"},lambda v:v)
        exported=erase_api("export",original.getvalue(),{"patches":reply["patches"]},base64.b64decode)
        with Image.open(io.BytesIO(base64.b64decode(exported["png"]))) as output:
            self.assertEqual(output.info["icc_profile"], b"test-profile")
            self.assertTrue(np.array_equal(np.asarray(output)[mask==0],image[mask==0]))
    def test_retry_stays_within_reviewed_area(self):
        image, _, box = example("light")
        mask=np.zeros(image.shape[:2],np.uint8)
        mask[90:125,108:185]=255
        mask[103:110,135:148]=0
        with patch("eraser.detect_text",return_value=[dict(x=18,y=18,w=30,h=10)]) as ocr:
            out, _, warnings=restore(image,mask,"local")
        self.assertEqual(ocr.call_count,2)
        self.assertTrue(warnings)
        np.testing.assert_array_equal(out[mask==0],image[mask==0])

    def test_photopea_uses_full_reviewed_mask_and_discards_other_edits(self):
        image, _, _ = example("light")
        mask = np.zeros(image.shape[:2], np.uint8)
        mask[60:89, 70:141] = 255
        mask[64:80, 81:125] = 0  # protected brush stroke
        def fill(crop, selected):
            self.assertEqual(np.count_nonzero(selected), np.count_nonzero(mask))
            return np.full_like(crop, 19)
        with patch("eraser.photopea_session", return_value=nullcontext(fill)) as session, \
                patch("eraser.detect_text", return_value=[]):
            output, methods, warnings = restore(image, mask, "photopea")
        session.assert_called_once()
        self.assertEqual(methods, ["Photopea Content-Aware Fill"])
        self.assertFalse(warnings)
        np.testing.assert_array_equal(output[mask == 0], image[mask == 0])
        self.assertTrue(np.all(output[mask > 0] == 19))

    def test_model_tiles_and_composition(self):
        # Exercise model routing and native-resolution tiling without downloading weights.
        image = np.random.default_rng(32).integers(0, 255, (96, 2410, 4), dtype=np.uint8)
        image[:, :, 3] = 255
        mask = np.zeros(image.shape[:2], np.uint8)
        mask[40:54, 41:2350] = 255
        def fake_model(rgb, stencil, method, prompt):
            self.assertLessEqual(max(rgb.shape[:2]), 2048)
            self.assertEqual(rgb.shape[:2], stencil.shape)
            self.assertEqual(method, "LaMa")
            return np.full_like(rgb, 80)
        with patch("eraser.lama_path", return_value="test-model"), patch("eraser.diffusion_path", return_value=None), \
                patch("eraser.model_fill", side_effect=fake_model) as model, patch("eraser.detect_text", return_value=[]):
            result, methods, _ = restore(image, mask, "auto")
        self.assertGreaterEqual(model.call_count, 2)
        self.assertEqual(methods, ["LaMa"])
        np.testing.assert_array_equal(result[mask == 0], image[mask == 0])

    def test_filled_grain_on_noisy_poster(self):
        from eraser import highpass
        rng = np.random.default_rng(12)
        image = rng.normal(110, 14, (160, 220, 4)).clip(0, 255).astype(np.uint8)
        image[:, :, 3] = 255
        mask = np.zeros(image.shape[:2], np.uint8)
        mask[62:89, 70:130] = 255
        image[64:87,72:128,:3] = 244
        with patch("eraser.detect_text", return_value=[]):
            output, _, _ = restore(image, mask, "local")
        hp = highpass(output[:, :, :3])
        inside = hp[67:84,76:124].std(axis=(0,1))
        surrounding = hp[32:55,70:130].std(axis=(0,1))
        self.assertTrue(np.all(inside >= .7*surrounding), (inside, surrounding))
