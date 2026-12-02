#!/usr/bin/env python3
"""Generate the selected original heart icon and optional proposals, offline.

Run with the developer environment that already supplies Pillow and Playwright:
  .venv/bin/python scripts/generate_icons.py
  .venv/bin/python scripts/generate_icons.py --variant B --evidence-dir /tmp/icon-review
No image generation service, downloaded artwork or font files are used.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / 'packaging/icons'
VARIANTS = {'original': 'Original heart / selected by owner', 'A': 'Home archive', 'B': 'Heart at home', 'C': 'Family health book'}
SIZES = (16, 32, 64, 128, 256, 512, 1024)


def svg(variant, small=False):
    defs = '''<defs>
      <linearGradient id="jade" x1="0" y1="0" x2=".8" y2="1"><stop stop-color="#46bb9b"/><stop offset="1" stop-color="#087b67"/></linearGradient>
      <linearGradient id="paper" x1="0" y1="0" x2=".7" y2="1"><stop stop-color="#fffef8"/><stop offset="1" stop-color="#e4eee4"/></linearGradient>
      <linearGradient id="heart" x1="0" y1="0" x2=".7" y2="1"><stop stop-color="#f77c79"/><stop offset="1" stop-color="#d64c5b"/></linearGradient>
      <linearGradient id="glaze" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#fff" stop-opacity=".26"/><stop offset=".6" stop-color="#fff" stop-opacity="0"/></linearGradient>
      <filter id="shadow" x="-.3" y="-.3" width="1.6" height="1.7"><feDropShadow dx="0" dy="14" stdDeviation="17" flood-color="#064c40" flood-opacity=".18"/></filter>
    </defs>'''
    # 80 px optical inset, legacy macOS ICNS artwork includes its rounded silhouette.
    background = '<rect x="80" y="80" width="864" height="864" rx="192" fill="url(#jade)"/><rect x="84" y="84" width="856" height="856" rx="188" fill="url(#glaze)" stroke="#fff" stroke-opacity=".28" stroke-width="3"/>'
    heart = 'M512 705 C485 685 359 597 350 520 C338 422 447 392 512 463 C577 392 686 422 674 520 C665 597 539 685 512 705 Z'
    if variant == 'A':
        # An archival folder, roof-shaped tab and a single strong health symbol.
        artwork = '''<g filter="url(#shadow)">
          <path d="M260 331 Q260 287 304 287 H437 L483 327 H720 Q764 327 764 371 V724 Q764 769 719 769 H305 Q260 769 260 724 Z" fill="#075f53" opacity=".5"/>
          <path d="M280 378 Q280 348 312 348 H712 Q744 348 744 380 V703 Q744 735 712 735 H312 Q280 735 280 703 Z" fill="url(#paper)"/>
          <path d="M441 348 V305 L512 247 L583 305 V348" fill="#fffdf6" stroke="#fffdf6" stroke-width="22" stroke-linejoin="round"/>
          <path d="M482 348 V303 H542 V348" fill="#15947b"/>
          <path d="M250 432 Q250 404 280 404 H744 Q774 404 774 434 L749 733 Q746 769 708 769 H316 Q278 769 275 733 Z" fill="url(#paper)"/>
          <path d="M512 683 C484 663 384 594 377 535 C366 456 457 433 512 492 C567 433 658 456 647 535 C640 594 540 663 512 683 Z" fill="url(#jade)"/>
        </g>'''
        if not small:
            artwork += '<path d="M428 558 H468 L492 522 L523 600 L549 558 H597" fill="none" stroke="#fffdf6" stroke-width="17" stroke-linecap="round" stroke-linejoin="round"/>'
    elif variant == 'B':
        artwork = '''<g filter="url(#shadow)">
          <path d="M244 477 L512 257 L780 477" fill="none" stroke="#fffdf6" stroke-width="65" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M292 479 V716 Q292 765 340 765 H684 Q732 765 732 716 V479 L512 302 Z" fill="url(#paper)"/>
          <path d="M512 693 C486 674 392 605 385 550 C374 475 461 448 512 504 C563 448 650 475 639 550 C632 605 538 674 512 693 Z" fill="url(#heart)"/>
        </g>'''
        if not small:
            artwork += '<path d="M425 566 H463 L489 533 L519 607 L545 566 H598" fill="none" stroke="#fff9f0" stroke-width="16" stroke-linecap="round" stroke-linejoin="round"/>'
    else:
        background = '<rect x="80" y="80" width="864" height="864" rx="192" fill="url(#paper)"/><rect x="84" y="84" width="856" height="856" rx="188" fill="url(#glaze)" stroke="#a7cbbd" stroke-opacity=".5" stroke-width="3"/>'
        artwork = '''<g filter="url(#shadow)">
          <rect x="290" y="265" width="454" height="514" rx="57" fill="#a9c6b5"/>
          <rect x="280" y="245" width="454" height="514" rx="55" fill="#f5f6e9"/>
          <path d="M335 245 H686 Q734 245 734 293 V695 H335 Q280 695 280 747 V300 Q280 245 335 245 Z" fill="url(#jade)"/>
          <path d="M343 247 V696" stroke="#075e51" stroke-opacity=".5" stroke-width="12"/>
          <path d="M541 603 C515 584 427 521 421 469 C411 398 492 375 541 428 C590 375 671 398 661 469 C655 521 567 584 541 603 Z" fill="#fffdf3"/>
          <path d="M280 746 Q280 695 335 695 H734 V744 H335 Q310 744 310 759" fill="#fbfcf3"/>
        </g>'''
        if not small:
            artwork += '<path d="M469 480 H505 L526 449 L550 516 L572 480 H615" fill="none" stroke="#158b73" stroke-width="15" stroke-linecap="round" stroke-linejoin="round"/><path d="M613 245 V337 L642 318 L671 337 V245" fill="#f49183"/>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">{defs}{background}{artwork}</svg>\n'


def original_paths():
    """Recover vector outlines from the known original antialias coverages."""
    im = Image.open(ICONS / 'original/reference-512.png').convert('RGB')
    if im.size != (512, 512):
        raise ValueError('The original reference must remain 512 x 512.')
    coverage = [[max(0, min(1, (im.getpixel((x, y))[0] - 23) / 219))
                 for x in range(512)] for y in range(512)]
    segments = []
    for y in range(511):
        for x in range(511):
            values = [coverage[y][x], coverage[y][x + 1],
                      coverage[y + 1][x + 1], coverage[y + 1][x]]
            coordinates = [(x + .5, y + .5), (x + 1.5, y + .5),
                           (x + 1.5, y + 1.5), (x + .5, y + 1.5)]
            edges = []
            for i, j in ((0, 1), (1, 2), (2, 3), (3, 0)):
                value, other = values[i], values[j]
                if (value >= .5) != (other >= .5):
                    fraction = (.5 - value) / (other - value)
                    a, b = coordinates[i], coordinates[j]
                    edges.append(tuple(round(a[k] + fraction * (b[k] - a[k]), 6)
                                       for k in (0, 1)))
            if len(edges) == 2:
                segments.append(tuple(edges))
            elif edges:
                raise ValueError('Ambiguous reference outline; do not guess geometry.')
    adjacent = {}
    for a, b in segments:
        adjacent.setdefault(a, []).append(b)
        adjacent.setdefault(b, []).append(a)
    loops = []
    while adjacent:
        start = next(iter(adjacent))
        loop, previous, current = [start], None, start
        while True:
            neighbors = adjacent.pop(current)
            following = next(point for point in neighbors if point != previous)
            if following == start:
                break
            loop.append(following)
            previous, current = current, following
        loops.append(loop)

    def distance(point, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        if not (dx or dy):
            return math.dist(point, a)
        fraction = max(0, min(1, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy)))
        return math.dist(point, (a[0] + fraction * dx, a[1] + fraction * dy))

    def simplify(points, tolerance=.32):
        if len(points) < 3:
            return points
        index, greatest = max(enumerate((distance(point, points[0], points[-1])
                                        for point in points[1:-1]), 1), key=lambda item: item[1])
        if greatest <= tolerance:
            return [points[0], points[-1]]
        return simplify(points[:index + 1], tolerance)[:-1] + simplify(points[index:], tolerance)

    paths = []
    for loop in loops:
        # Split opposite the first point to simplify a closed contour safely.
        split = max(range(len(loop)), key=lambda index: math.dist(loop[0], loop[index]))
        points = simplify(loop[:split + 1])[:-1] + simplify(loop[split:] + [loop[0]])[:-1]
        path = f'M{points[0][0]:.4f} {points[0][1]:.4f}'
        path += ''.join(f'L{point[0]:.4f} {point[1]:.4f}' for point in points[1:])
        paths.append(path + 'Z')
    return ' '.join(paths)


def original_svg(macos=False):
    """Trace the owner's original edges; alter only the macOS outer container.

    Marching squares interpolates the original four antialias coverages at .5.
    Douglas-Peucker tolerance is .32 of an original 512px pixel. Straight segments
    preserve the original geometry, including the ECG corners, within that bound.
    """
    path = original_paths()
    artwork = f'<rect width="512" height="512" fill="#175a47"/><path fill="#f2fff7" fill-rule="evenodd" d="{path}"/>'
    if not macos:
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">{artwork}</svg>\n'
    # Traditional .icns uses a transparent 100px inset and a baked subtle shadow.
    # The heart, ECG, original colors and proportions remain unchanged.
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">
<defs><filter id="shadow" x="-.15" y="-.15" width="1.3" height="1.35"><feDropShadow dx="0" dy="9" stdDeviation="9" flood-color="#000" flood-opacity=".17"/></filter>
<clipPath id="container"><rect x="100" y="100" width="824" height="824" rx="184"/></clipPath></defs>
<rect x="100" y="100" width="824" height="824" rx="184" fill="#175a47" filter="url(#shadow)"/>
<g clip-path="url(#container)"><g transform="translate(100 100) scale(1.609375)">{artwork}</g></g></svg>\n'''

def comparison(evidence, selected):
    # Exact physical pixel sizes; 16/32px icons are never enlarged.
    variants = [selected] if selected == 'original' else ['A', 'B', 'C']
    widths = (160, 160, 190, 548)
    canvas = Image.new('RGB', (1110, 65 + len(variants) * 595), '#f0f3f0')
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    draw.text((28, 18), 'Original heart icon / owner selected / exact pixel sizes' if selected == 'original' else 'Alternative icon proposals / exact pixel sizes', font=font, fill='#193c32')
    for row, variant in enumerate(variants):
        y = 65 + row * 595
        draw.rounded_rectangle((18, y, 1090, y + 574), radius=18, fill='white')
        draw.text((38, y + 20), f'{variant}  {VARIANTS[variant]}', font=font, fill='#193c32')
        x = 38
        for size, width in zip((16, 32, 128, 512), widths):
            draw.text((x, y + 47), f'{size} x {size}', font=font, fill='#56655f')
            picture = Image.open(ICONS/variant/f'{size}.png').convert('RGBA')
            canvas.paste(picture, (x + (width - size)//2, y + 70 + (512-size)//2), picture)
            x += width
    canvas.save(evidence/'size-comparison.png')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--variant', choices=VARIANTS, default='original')
    parser.add_argument('--evidence-dir', type=Path, default=ICONS/'previews')
    parser.add_argument('--chrome', default='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    args = parser.parse_args()
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chrome, headless=True)
        page = browser.new_page(viewport={'width':1024, 'height':1024}, device_scale_factor=1)
        for variant in ([args.variant] if args.variant == 'original' else ('A', 'B', 'C')):
            folder = ICONS/variant
            folder.mkdir(parents=True, exist_ok=True)
            for small in (False, True):
                source = folder/('small.svg' if small else 'source.svg')
                source.write_text(original_svg(macos=True) if variant == 'original' else svg(variant, small), encoding='utf-8')
                page.goto(source.as_uri())
                page.locator('svg').screenshot(path=str(folder/('small-master.png' if small else '1024.png')), omit_background=True)
            master = Image.open(folder/'1024.png').convert('RGBA')
            small_master = Image.open(folder/'small-master.png').convert('RGBA')
            for size in SIZES:
                if size != 1024:
                    image = small_master if size <= 32 else master
                    image.resize((size,size), Image.Resampling.LANCZOS).save(folder/f'{size}.png')
            iconset = folder/'AppIcon.iconset'
            iconset.mkdir(exist_ok=True)
            for size in (16,32,128,256,512):
                for scale in (1,2):
                    suffix = '@2x' if scale==2 else ''
                    shutil.copy2(folder/f'{size*scale}.png', iconset/f'icon_{size}x{size}{suffix}.png')
            subprocess.run(['/usr/bin/iconutil','-c','icns',str(iconset),'-o',str(folder/'AppIcon.icns')],check=True)
            # small master is a rendering intermediate, never shipped in the app.
            (folder/'small-master.png').unlink()
        if args.variant == 'original':
            web_source = ICONS/'original/web.svg'
            web_source.write_text(original_svg(), encoding='utf-8')
            page.set_viewport_size({'width':512, 'height':512})
            page.goto(web_source.as_uri())
            page.locator('svg').screenshot(path=str(ICONS/'original/web-rendered-512.png'), omit_background=True)
        browser.close()
    chosen = ICONS/args.variant
    shutil.copy2(chosen/'AppIcon.icns', ICONS/'AppIcon.icns')
    shutil.copy2(chosen/'source.svg', ICONS/'selected.svg')
    master = Image.open(chosen/'1024.png').convert('RGBA')
    for filename,size in [('app-icon-192.png',192),('app-icon-512.png',512),('apple-touch-icon.png',180),('favicon-32.png',32),('favicon-16.png',16)]:
        if args.variant == 'original':
            # Preserve the exact existing mobile icon. Its square background lets
            # iOS apply its own mask; no macOS padding/shadow goes into web icons.
            original = Image.open(chosen/'reference-512.png').convert('RGB')
            if size == 512:
                shutil.copy2(chosen/'reference-512.png', ROOT/'static'/filename)
            else:
                original.resize((size,size),Image.Resampling.LANCZOS).save(ROOT/'static'/filename)
        else:
            source = Image.open(chosen/f'{size}.png') if size in SIZES else master.resize((size,size),Image.Resampling.LANCZOS)
            source.save(ROOT/'static'/filename)
    Image.open(ROOT/'static/favicon-32.png').save(ROOT/'static/favicon.ico',format='ICO',sizes=[(16,16),(32,32)])
    comparison(args.evidence_dir, args.variant)
    manifest = {'selected':args.variant,'pending_final_selection':args.variant != 'original','renderer':'Chromium SVG + Pillow Lanczos; offline',
                'icons':{str(path.relative_to(ROOT)):{'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
                         for path in sorted(ICONS.rglob('*')) if path.is_file() and path.suffix in {'.svg','.png','.icns'} and 'previews' not in path.parts}}
    (ICONS/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    (args.evidence_dir/'generation.json').write_text(json.dumps(manifest,indent=2)+'\n')
    final = args.variant == "original"
    print(f"Generated icon assets; selected {args.variant}; owner selection final: {final}.")


if __name__=='__main__':
    main()
