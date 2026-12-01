"""Native PDF rendering checks using fictional policy pages only.

Run with system Python (ReportLab + Pillow) and a separately compiled OCR binary:
  python3 tests/pdf-render-regression.py .build/health-ocr
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from PIL import Image, ImageChops
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.pdfgen.canvas import Canvas

BINARY = str(Path(sys.argv.pop(1)).resolve()) if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[1] / '.build/health-ocr')


class PDFRenderRegression(unittest.TestCase):
    timings = []

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='family-pdf-render-regression-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / 'pages'
        self.output.mkdir(mode=0o700)

    def pdf(self, name='policy.pdf', pages=None, encrypted=False):
        path = self.root / name
        options = {'encrypt': StandardEncryption('fictional-password')} if encrypted else {}
        canvas = Canvas(str(path), **options)
        for text, dimensions, rotation in pages or [
            ('FICTIONAL POLICY PAGE 1 / premium 1500.00', (595, 842), 0),
            ('FICTIONAL POLICY PAGE 2 / benefit 50000.00', (842, 595), 90),
            ('', (595, 842), 0),
        ]:
            canvas.setPageSize(dimensions)
            canvas.setPageRotation(rotation)
            if text:
                canvas.setFont('Helvetica', 18)
                canvas.drawString(36, 200, text)
            canvas.showPage()
        canvas.save()
        return path

    def render(self, path, count=120, output=None):
        started = time.perf_counter()
        result = subprocess.run([BINARY, '--pdf-render', str(path), str(output or self.output), str(count)],
                                capture_output=True, text=True, timeout=45)
        self.timings.append({'test': self.id().split('.')[-1], 'seconds': round(time.perf_counter() - started, 3)})
        return result

    def failure(self, result, marker):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertIn('pdf_error:' + marker, result.stderr)
        self.assertNotIn(str(self.root), result.stderr)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_ordered_native_text_bounded_white_jpegs_and_rotation(self):
        result = self.render(self.pdf())
        self.assertEqual(result.returncode, 0, result.stderr)
        pages = json.loads(result.stdout)
        self.assertEqual([page['file'] for page in pages], ['page-1.jpg', 'page-2.jpg', 'page-3.jpg'])
        self.assertIn('PAGE 1', pages[0]['text'])
        self.assertIn('1500.00', pages[0]['text'])
        self.assertIn('PAGE 2', pages[1]['text'])
        self.assertIn('50000.00', pages[1]['text'])
        self.assertEqual(pages[2]['text'], '')
        for index, page in enumerate(pages):
            path = self.output / page['file']
            with Image.open(path) as image:
                self.assertEqual(image.format, 'JPEG')
                self.assertEqual(max(image.size), 2400)
                self.assertLessEqual(image.width * image.height, 5_760_000)
                self.assertTrue(all(channel >= 245 for channel in image.getpixel((5, 5))))
                if index == 0:
                    self.assertLess(image.width, image.height)
                if index == 1:
                    self.assertGreater(image.width, image.height)
                if index < 2:
                    difference = ImageChops.difference(image.convert('RGB'), Image.new('RGB', image.size, 'white'))
                    self.assertIsNotNone(difference.getbbox(), 'Text page must contain actual rendered ink')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_maximum_120_pages_remain_ordered_and_bounded(self):
        source = self.pdf(pages=[('FICTIONAL POLICY PAGE ' + str(index), (595, 842), 0) for index in range(1, 121)])
        result = self.render(source, count=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        pages = json.loads(result.stdout)
        self.assertEqual([page['file'] for page in pages], ['page-' + str(index) + '.jpg' for index in range(1, 121)])
        self.assertEqual(len(list(self.output.iterdir())), 120)
        self.assertIn('PAGE 1', pages[0]['text'])
        self.assertIn('PAGE 120', pages[-1]['text'])
        for page in pages:
            with Image.open(self.output / page['file']) as image:
                self.assertEqual(max(image.size), 2400)

    def test_image_only_pdf_page_returns_empty_native_text_for_ocr_fallback(self):
        source = self.root / 'scan.png'
        image = Image.new('RGB', (600, 800), 'white')
        from PIL import ImageDraw
        ImageDraw.Draw(image).text((50, 100), 'SCANNED POLICY 12345', fill='black')
        image.save(source)
        path = self.root / 'image-policy.pdf'
        canvas = Canvas(str(path), pagesize=(600, 800))
        canvas.drawImage(str(source), 0, 0, width=600, height=800)
        canvas.showPage()
        canvas.save()
        result = self.render(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        pages = json.loads(result.stdout)
        self.assertEqual(pages[0]['text'], '')
        with Image.open(self.output / pages[0]['file']) as rendered:
            self.assertIsNotNone(ImageChops.difference(rendered.convert('RGB'), Image.new('RGB', rendered.size, 'white')).getbbox())

    def test_page_count_preflight_writes_no_partial_output(self):
        self.failure(self.render(self.pdf(), count=2), 'oversized')

    def test_encrypted_pdf_has_stable_failure(self):
        self.failure(self.render(self.pdf(encrypted=True)), 'encrypted')

    def test_invalid_limits(self):
        path = self.pdf()
        for count in (0, -1, 121, 'not-a-number'):
            with self.subTest(count=count):
                self.failure(self.render(path, count=count), 'limit')

    def test_corrupt_pdf_and_unsupported_source(self):
        corrupt = self.root / 'corrupt.pdf'
        corrupt.write_bytes(b'%PDF-1.7\nthis is not a PDF object tree\n%%EOF')
        self.failure(self.render(corrupt), 'unreadable')
        unsupported = self.root / 'renamed.pdf'
        unsupported.write_bytes(b'not a PDF')
        self.failure(self.render(unsupported), 'unsupported')

    def test_oversized_file_preflight(self):
        path = self.root / 'oversized.pdf'
        with path.open('wb') as output:
            output.write(b'%PDF-1.7\n')
            output.truncate(64 * 1024 * 1024 + 1)
        self.failure(self.render(path), 'oversized')

    def test_extreme_page_bounds_preflight(self):
        path = self.pdf(pages=[('FIRST NORMAL PAGE', (595, 842), 0), ('GIANT PAGE', (20000, 20000), 0)])
        self.failure(self.render(path), 'oversized')

    def test_existing_output_is_preserved(self):
        original = b'existing private file'
        existing = self.output / 'page-2.jpg'
        existing.write_bytes(original)
        result = self.render(self.pdf())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pdf_error:output', result.stderr)
        self.assertEqual(list(self.output.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), original)

    def test_missing_output_directory_has_stable_failure(self):
        self.failure(self.render(self.pdf(), output=self.root / 'missing'), 'output')

    def test_existing_image_ocr_and_thumbnail_modes(self):
        result = self.render(self.pdf(pages=[('POLICY TEST PREMIUM 1500.00', (595, 842), 0)]))
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.output / 'page-1.jpg'
        preview = self.root / 'preview.jpg'
        thumbnail = self.root / 'thumbnail.jpg'
        ocr = subprocess.run([BINARY, str(source), str(preview)], capture_output=True, text=True, timeout=45)
        self.assertEqual(ocr.returncode, 0, ocr.stderr)
        fields = json.loads(ocr.stdout)
        self.assertIn('1500.00', fields['text'])
        self.assertEqual(fields['ext'], 'jpg')
        self.assertIn('thumbnail', fields)
        self.assertTrue(preview.exists())
        thumb = subprocess.run([BINARY, '--thumbnail', str(source), str(thumbnail)], capture_output=True, text=True, timeout=15)
        self.assertEqual(thumb.returncode, 0, thumb.stderr)
        with Image.open(thumbnail) as image:
            self.assertLessEqual(max(image.size), 420)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PDFRenderRegression)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(json.dumps({'binary': BINARY, 'tests_run': result.testsRun,
                      'failures': [{'test': str(test), 'detail': detail} for test, detail in result.failures],
                      'errors': [{'test': str(test), 'detail': detail} for test, detail in result.errors],
                      'timings': PDFRenderRegression.timings,
                      'scope': 'Temporary fictional PDF and image fixtures, native renderer and existing OCR/thumbnail modes.'}, indent=2))
    raise SystemExit(not result.wasSuccessful())
