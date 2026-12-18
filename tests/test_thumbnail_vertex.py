import base64
import io
import json
import unittest
from unittest.mock import patch

import httpx
import numpy as np
from PIL import Image, ImageDraw

from imaging import ImageError
from thumbnail_tools import vertex


class VertexRedesignTests(unittest.TestCase):
    def setUp(self):
        self.source = Image.new('RGBA', (320, 160), '#182c33')
        draw = ImageDraw.Draw(self.source)
        draw.text((25, 25), 'Focus', font_size=38, fill='white')
        draw.ellipse((214, 10, 309, 156), fill='#cdab86')
        stream = io.BytesIO()
        self.source.save(stream, 'PNG')
        self.raw = stream.getvalue()
        self.line = dict(text='ध्यान', color='#ffffff', scale=1)
        self.block = dict(source='Focus', box=[100, 40, 500, 520], align='left', lines=[self.line])
        self.proposal = dict(protect=[[0, 600, 1000, 1000]], blocks=[self.block])

    def test_plan_review_and_offline_revision(self):
        with patch.object(vertex, 'headlines', side_effect=ImageError('No OCR')), \
                patch.object(vertex, 'ask', side_effect=[self.proposal, {'issue': 'Review spacing.'}]) as ask:
            result = vertex.redesign(self.raw, {'language': 'Hindi'})
            self.assertIn('Review spacing.', result['warnings'])
            self.assertEqual(result['font'], 'Vesper Libre')
            self.assertEqual(result['protectedChanges'], 0)
            self.assertEqual(result['outsideMask'], 0)
            original = np.asarray(self.source)
            output = np.asarray(Image.open(io.BytesIO(base64.b64decode(result['image']))))
            changed = np.any(output != original, axis=2)
            self.assertTrue(changed.any())
            changed[16:80, 13:166] = False
            self.assertFalse(changed.any())
            result['layout']['blocks'][0]['lines'][0]['text'] = 'एकाग्रता'
            revised = vertex.redesign(self.raw, {'language': 'Hindi', 'layout': result['layout']})
            self.assertNotEqual(result['image'], revised['image'])
            self.assertEqual(ask.call_count, 2)

    @staticmethod
    def headline(side):
        source = Image.new('RGB', (600, 240), 'black')
        draw = ImageDraw.Draw(source)
        start = {'left': 35, 'center': 190, 'right': 345}[side]
        for top, width in [(34, 150), (90, 220)]:
            x = start + {'left': 0, 'center': (220 - width) // 2, 'right': 220 - width}[side]
            # Two words with a 16 px gap, composed of narrow vertical strokes.
            for edge in (x, x + width // 2 + 8):
                for col in range(edge, edge + width // 2 - 8, 10):
                    draw.rectangle((col, top, min(col + 6, edge + width // 2 - 9), top + 37), fill='white')
        buf = io.BytesIO()
        source.save(buf, 'PNG')
        lines = [dict(text=text, color='#ffffff') for text in ('ध्यान योग', 'मन की शक्ति')]
        block = dict(box=vertex.normalized(start - 22, 14, 264, 139, *source.size), source='English', lines=lines)
        return buf.getvalue(), dict(protect=[[800, 0, 1000, 1000]], blocks=[block])

    def ink_rows(self, result):
        image = np.asarray(Image.open(io.BytesIO(base64.b64decode(result['image']))))
        ink = image[:, :, 0] > 0
        y = np.flatnonzero(ink.any(axis=1))
        rows = np.split(y, np.flatnonzero(np.diff(y) > 7) + 1)
        self.assertEqual(len(rows), 2)
        return [(r[0], r[-1] + 1, np.flatnonzero(ink[r].any(axis=0))) for r in rows]

    def test_automatic_uses_actual_ink_on_both_sides_and_center(self):
        for side in ('left', 'right', 'center'):
            raw, proposal = self.headline(side)
            if side != 'center':
                wrong = 'left' if side == 'right' else 'right'
                proposal['blocks'][0].update(align=wrong, gap=0, placement=dict(align=wrong, top=0))
            with self.subTest(side=side), patch.object(vertex, 'plan', return_value=proposal), \
                    patch.object(vertex, 'ask', return_value={'issue': ''}):
                result = vertex.redesign(raw, {'language': 'Hindi'})
                block = result['layout']['blocks'][0]
                ref = block['reference']
                self.assertEqual(ref, block['placement'])
                self.assertEqual(ref['align'], side)
                self.assertEqual((ref['top'], ref['height'], ref['lineGap'], ref['wordGap']), (34, 94, 18, 16))
                rows = self.ink_rows(result)
                self.assertEqual(rows[0][0], 34)
                self.assertEqual(rows[1][0] - rows[0][1], 18)
                self.assertLessEqual(rows[-1][1], 128)
                for _, _, xs in rows:
                    self.assertEqual(max(np.diff(xs)) - 1, 16)
                    if side == 'left':
                        self.assertEqual(xs[0], 35)
                    elif side == 'right':
                        self.assertEqual(599 - xs[-1], 35)
                    else:
                        self.assertLessEqual(abs(xs[0] + xs[-1] - 599), 1)

    def test_local_spacing_and_reset_do_not_move_cleanup_or_call_vertex(self):
        raw, layout = self.headline('right')
        with patch.object(vertex, 'ask') as ask:
            initial = vertex.redesign(raw, dict(language='Hindi', layout=layout))
            block = initial['layout']['blocks'][0]
            block['placement'].update(align='left', top=52, left=48, right=310, lineGap=12, wordGap=20, height=84)
            block['reference'] = {'left': 0}
            edited = vertex.redesign(raw, dict(language='Hindi', layout=initial['layout']))
            rows = self.ink_rows(edited)
            self.assertEqual(rows[0][0], 52)
            self.assertEqual(rows[1][0] - rows[0][1], 12)
            self.assertLessEqual(rows[1][1], 136)
            for _, _, xs in rows:
                self.assertEqual(xs[0], 48)
                self.assertLess(xs[-1], 290)
                self.assertEqual(max(np.diff(xs)) - 1, 20)
            block = edited['layout']['blocks'][0]
            self.assertEqual(block['reference']['align'], 'right')
            block['placement'] = block['reference']
            reset = vertex.redesign(raw, dict(language='Hindi', layout=edited['layout']))
            self.assertEqual(reset['image'], initial['image'])
            ask.assert_not_called()

    def test_invalid_placement_and_protected_destination_are_refused(self):
        raw, layout = self.headline('left')
        for change in [dict(align='justify'), dict(left=-1), dict(right=600), dict(height=0), dict(top=220),
                       dict(lineGap=True), dict(wordGap=1.5), dict(top=float('nan')), dict(lineGap=100),
                       dict(left=400, right=300), dict(wordGap=210), dict(top=196, height=40, lineGap=6)]:
            layout['blocks'][0]['placement'] = change
            with self.subTest(change=change), self.assertRaises(ImageError):
                vertex.redesign(raw, dict(language='Hindi', layout=layout))

    def test_untrusted_layout_cannot_select_a_file_or_face_index(self):
        self.proposal.update(font='/not-a-font', language='Tamil', index=1)
        self.line.update(index=6, weight=200)
        spec, editable = vertex.layout(self.proposal, 'Hindi', 320, 160)
        self.assertNotIn('font', spec)
        self.assertNotIn('font', editable)
        self.assertEqual(spec['language'], 'Hindi')
        self.assertEqual(set(spec['blocks'][0]['lines'][0]), {'text', 'scale', 'color'})

    def test_other_languages_use_noto(self):
        for language, text in [('Marathi', 'लक्ष'), ('Tamil', 'கவனம்'), ('Telugu', 'ధ్యానం'),
                               ('Bengali', 'ধ্যান'), ('Kannada', 'ಧ್ಯಾನ'), ('Malayalam', 'ധ്യാനം')]:
            with self.subTest(language=language):
                self.line['text'] = text
                result = vertex.redesign(self.raw, {'language': language, 'layout': self.proposal})
                self.assertIn('Noto', result['font'])

    def test_reject_unsafe_rectangles_scripts_and_styles(self):
        for update in [dict(protect=[]), dict(protect=[[0, 0, 1000, 1000]]),
                       dict(blocks=[self.block, self.block]), dict(blocks=[]),
                       dict(protect=[[0, 0, float('nan'), 900]]), dict(protect=[[0, 0, 10, 1001]])]:
            with self.subTest(update=update), self.assertRaises(ImageError):
                vertex.redesign(self.raw, dict(language='Hindi', layout={**self.proposal, **update}))
        for update in [dict(text='தமிழ்'), dict(text=''), dict(color='red'), dict(scale=float('inf'))]:
            self.block['lines'] = [{**self.line, **update}]
            with self.subTest(update=update), self.assertRaises(ImageError):
                vertex.layout(self.proposal, 'Hindi', 320, 160)

    def test_review_failure_keeps_draft(self):
        with patch.object(vertex, 'plan', return_value=self.proposal), patch.object(vertex, 'ask', side_effect=ImageError('Unavailable')):
            result = vertex.redesign(self.raw, {'language': 'Hindi'})
            self.assertTrue(result['image'])
            self.assertIn('review unavailable', ' '.join(result['warnings']))

    def test_provider_contract_and_errors(self):
        with patch.object(vertex, 'gateway', return_value=None), self.assertRaisesRegex(ImageError, 'Configure'):
            vertex.ask('test', self.source)
        with patch.object(vertex, 'gateway', return_value=('https://gateway.invalid', 'private')), \
                patch.object(vertex.httpx, 'post') as post:
            post.return_value = httpx.Response(200, request=httpx.Request('POST', 'https://gateway.invalid'),
                                               json={'choices': [{'message': {'content': json.dumps(self.proposal)}}]})
            self.assertEqual(vertex.ask('test', self.source), self.proposal)
            body = post.call_args.kwargs['json']
            self.assertEqual(body['model'], 'vertex_ai/' + vertex.model())
            self.assertNotIn('private', json.dumps(body))
            post.return_value = httpx.Response(403, json={'error_code': 1010, 'ray_id': 'abcdef0123456789', 'detail': 'private'})
            with self.assertRaisesRegex(ImageError, 'Cloudflare.*1010.*abcdef0123456789') as denied:
                vertex.ask('test', self.source)
            self.assertNotIn('private', str(denied.exception))
            for code in (401, 403, 429, 503, 200):
                post.return_value = httpx.Response(code, text='private', request=httpx.Request('POST', 'https://gateway.invalid'))
                with self.assertRaises(ImageError) as error:
                    vertex.ask('test', self.source)
                self.assertNotIn('private', str(error.exception))
