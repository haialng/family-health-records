"""Check the owner-selected original icon without invoking rendering tools."""
import hashlib
import json
from pathlib import Path
from PIL import Image, ImageChops, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = ROOT / 'packaging/icons/original'


def test_original_reference_and_web_icon_remain_exact():
    reference = (ORIGINAL / 'reference-512.png').read_bytes()
    assert hashlib.sha1(reference).hexdigest() == 'abfd409df9250be51a29edf76234495a538a17be'
    assert (ROOT / 'static/app-icon-512.png').read_bytes() == reference
    for filename, size in [('app-icon-192.png', 192), ('app-icon-512.png', 512),
                           ('apple-touch-icon.png', 180), ('favicon-16.png', 16), ('favicon-32.png', 32)]:
        with Image.open(ROOT / 'static' / filename) as image:
            assert image.size == (size, size)
            assert image.convert('RGBA').getchannel('A').getextrema() == (255, 255)
            assert image.convert('RGB').getpixel((0, 0)) == (23, 90, 71)


def test_original_vector_difference_is_only_at_antialias_edges():
    with Image.open(ORIGINAL / 'reference-512.png') as image:
        reference = image.convert('RGB')
    with Image.open(ORIGINAL / 'web-rendered-512.png') as image:
        rendered = image.convert('RGB')
    foreground = reference.getchannel('R').point(lambda value: 255 if value > 132 else 0)
    boundary = ImageChops.subtract(foreground.filter(ImageFilter.MaxFilter(3)),
                                   foreground.filter(ImageFilter.MinFilter(3)))
    difference = ImageChops.difference(reference, rendered)
    changed = difference.getchannel('R').point(lambda value: 255 if value else 0)
    assert ImageChops.multiply(changed, ImageChops.invert(boundary)).getbbox() is None
    assert sum(value > 0 for value in changed.get_flattened_data()) < 512 * 512 * .01


def test_macos_selected_original_has_standard_entries_and_clear_margins():
    manifest = json.loads((ROOT / 'packaging/icons/manifest.json').read_text())
    assert manifest['selected'] == 'original'
    assert manifest['pending_final_selection'] is False
    assert (ROOT / 'packaging/icons/AppIcon.icns').read_bytes() == (ORIGINAL / 'AppIcon.icns').read_bytes()
    for size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            suffix = '@2x' if scale == 2 else ''
            path = ORIGINAL / 'AppIcon.iconset' / f'icon_{size}x{size}{suffix}.png'
            with Image.open(path) as image:
                assert image.size == (size * scale, size * scale)
                assert image.convert('RGBA').getpixel((0, 0))[3] == 0
    with Image.open(ORIGINAL / '1024.png') as image:
        assert image.getpixel((512, 100)) == (23, 90, 71, 255)
        assert image.getpixel((512, 99))[3] < 255
        assert image.getpixel((512, 924))[3] < 255
