#!/usr/bin/env python3
"""用已裁好的手机 PNG 重建教程并排图；不改原图、不启动应用。

运行：.venv/bin/python scripts/compose_mobile_tutorials.py
需要 Pillow。手机图保留各自比例，统一实际画面高度；间隔 24 像素，
外缘 8 像素。说明留在 Markdown 图注，图片中不烧入说明文字。
"""
from pathlib import Path
import argparse
import hashlib
import json

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PAIRS = (
    ('ios-pair-login.png', ('ios-pair.png', 'ios-login.png')),
    ('mobile-upload-flow.png', ('mobile-upload-selected.png', 'mobile-upload-review.png')),
    ('mobile-pair-login.png', ('mobile-pair.png', 'mobile-login.png')),
)


def compose(directory, height=1260):
    directory = Path(directory)
    results = []
    for name, sources in PAIRS:
        pictures = []
        inputs = []
        for source in sources:
            path = directory / source
            with Image.open(path) as original:
                if not 600 <= original.width <= 800:
                    raise ValueError(f'{source} 必须先裁成宽 600–800 像素的手机图。')
                if original.height > original.width * (844 / 390) * 2 + 2:
                    raise ValueError(f'{source} 超过约两屏高，须先分段截图。')
                picture = original.convert('RGB')
                size = (round(picture.width * height / picture.height), height)
                pictures.append(picture.resize(size, Image.Resampling.LANCZOS))
                inputs.append({'图片': source, '尺寸': list(original.size),
                               'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        canvas = Image.new('RGB', (sum(p.width for p in pictures) + 40, height + 16), '#f1f5f9')
        x = 8
        for picture in pictures:
            canvas.paste(picture, (x, 8))
            x += picture.width + 24
        target = directory / name
        canvas.save(target, optimize=True)
        results.append({'并排图': name, '尺寸': list(canvas.size), '原图': inputs,
                        '画面等高': height, '间距': 24, '外缘': 8,
                        'sha256': hashlib.sha256(target.read_bytes()).hexdigest()})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--images', type=Path, default=ROOT / 'docs/tutorials/images')
    parser.add_argument('--manifest', type=Path, help='可选：把生成清单保存到指定路径')
    args = parser.parse_args()
    result = compose(args.images)
    data = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.manifest:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(data, encoding='utf-8')
    print(data, end='')


if __name__ == '__main__':
    main()
