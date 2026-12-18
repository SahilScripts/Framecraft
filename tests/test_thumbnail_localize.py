import io
import unittest

import numpy as np
from PIL import Image, ImageDraw
from imaging import ImageError
from thumbnail_localize import group_headlines, localize, plan


class LocalizationTests(unittest.TestCase):
    def test_script_layout(self):
        for text in ("मराठी", "हिन्दी", "தமிழ்", "తెలుగు", "ಕನ್ನಡ", "മലയാളം", "বাংলা"):
            fonts, lines, shapes, gap, height = plan(text + '\n' + text, 300, 160, text)
            self.assertEqual(lines, [text, text])
            self.assertLessEqual(height, 160)
            self.assertEqual(height, sum(s.height for s in shapes) + gap)
            for font, shape in zip(fonts, shapes):
                self.assertTrue(0 < shape.width <= 300)
                ink = shape.layer(font, 'white').getchannel('A')
                self.assertEqual(ink.getbbox(), (0, 0, shape.width, shape.height))

    def test_rectangles_preserve_outside_and_validate_accent(self):
        source=Image.new("RGBA",(300,160),"#182c33")
        draw=ImageDraw.Draw(source)
        draw.text((25,24),"English",font_size=38,fill="white")
        stream=io.BytesIO();source.save(stream,format="PNG")
        r=dict(x=20,y=20,w=160,h=55,replacement="ध्यान",emphasis="ध्यान")
        png,report=localize(stream.getvalue(),[r])
        out=np.asarray(Image.open(io.BytesIO(png)));original=np.asarray(source)
        outside=np.ones(out.shape[:2],bool);outside[20:75,20:180]=False
        self.assertTrue(np.array_equal(out[outside],original[outside]))
        self.assertFalse(np.array_equal(out,original))
        self.assertEqual(report[0]["lines"],["ध्यान"])
        with self.assertRaisesRegex(ImageError,"accent phrase"):
            localize(stream.getvalue(),[{**r,"emphasis":"missing"}])

    def test_grouped_detection_preserves_other_column_and_logo(self):
        lines=[dict(x=x,y=y,w=w,h=h,text=t) for x,y,w,h,t in
               [(10,10,100,20,"Learn"),(10,39,120,20,"to meditate"),(182,14,65,18,"Part 2"),(12,130,50,16,"Brand")]]
        blocks=group_headlines(lines,300,180)
        self.assertEqual([b["text"] for b in blocks],["Learn to meditate","Part 2","Brand"])
        self.assertEqual([b['align'] for b in blocks], ['left', 'right', 'left'])

    def test_identical_words_keep_separate_accent_and_gap(self):
        fonts, _, shapes, _, _ = plan('ध्यान ध्यान', 450, 100, 'ध्यान', word_gap=23)
        layer = shapes[0].layer(fonts[0], '#ffffff', (255, 0, 0), (0, len('ध्यान')))
        rgba = np.asarray(layer)
        red = np.flatnonzero(((rgba[:, :, 1] == 0) & (rgba[:, :, 3] > 0)).any(0))
        white = np.flatnonzero(((rgba[:, :, 1] == 255) & (rgba[:, :, 3] > 0)).any(0))
        self.assertEqual(white.min() - red.max() - 1, 23)
        self.assertEqual(red.min(), 0)
        self.assertEqual(white.max(), layer.width - 1)
