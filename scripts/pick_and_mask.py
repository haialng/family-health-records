#!/usr/bin/env python3
"""按经过人工核对的JSON清单选图、裁剪、纯色打码；默认只预检。

坐标均为原始图片像素，矩形格式[x,y,宽,高]；先在原图打码再裁剪。
只接受本任务C类约定文件名；不修改教程、links.json或锚点。
"""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path

from PIL import Image, ImageDraw

COLOR = '#cbd5e1'
ROOT = Path(__file__).resolve().parents[1]
FIELDS = {'邮箱', '账户ID', '域名', '令牌', 'IP', '头像'}
ALLOWED = {
    'deepseek-api-key-console.png', 'kimi-api-key-console.png',
    'cloudflare-account-ready.png', 'dnshe-free-domain-search.png',
    'dnshe-free-domain-confirm.png', 'dnshe-domain-expiry.png',
    'digitalplat-free-domain-confirm.png', 'digitalplat-domain-expiry.png',
    'cloudflare-add-domain.png', 'cloudflare-domain-plan.png',
    'cloudflare-assigned-nameservers.png', 'domain-nameservers-save.png',
    'cloudflare-domain-active.png', 'cloudflare-create-api-token.png',
    'cloudflare-token-name.png', 'cloudflare-token-permissions.png',
    'cloudflare-token-scope.png', 'cloudflare-token-created.png',
    'cloudflare-manual-tunnel.png', 'cloudflare-manual-token.png',
    'cloudflare-published-route.png', 'cloudflare-route-service.png',
}


def no_symlinks(path: Path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError('输入、输出路径及父目录均不得含符号链接。')


def rectangle(value, size, label):
    if (not isinstance(value, list) or len(value) != 4 or
            any(type(n) is not int for n in value)):
        raise ValueError(label + '必须为四个整数[x,y,宽,高]。')
    x, y, w, h = value
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x+w > size[0] or y+h > size[1]:
        raise ValueError(label + '越过原图边界或面积为空。')
    return x, y, x+w, y+h


def prepare(manifest: dict, raw_dir: Path, output_dir: Path):
    no_symlinks(raw_dir)
    no_symlinks(output_dir)
    if raw_dir.name != 'browser-raw' or not raw_dir.is_dir():
        raise ValueError('原始目录必须是已存在的browser-raw。')
    if output_dir != (ROOT/'docs/tutorials/images').absolute():
        raise ValueError('输出固定为本仓库docs/tutorials/images。')
    if manifest.get('version') != 1 or not isinstance(manifest.get('items'), list) or not manifest['items']:
        raise ValueError('清单必须包含version=1和非空items数组。')
    outputs = set()
    prepared = []
    for item in manifest['items']:
        if not isinstance(item, dict):
            raise ValueError('清单项目必须为对象。')
        source, output = item.get('source'), item.get('output')
        if not isinstance(source, str) or Path(source).name != source or not source.endswith('.png'):
            raise ValueError('source必须是browser-raw中单个PNG文件名，禁止路径跳转。')
        if output not in ALLOWED or output in outputs:
            raise ValueError('output不在C类待补文件名清单中或同名重复。')
        outputs.add(output)
        if item.get('reviewed') is not True or set(item.get('reviewed_fields', [])) != FIELDS:
            raise ValueError('每张图需人工复核邮箱、账户ID、域名、令牌、IP、头像并将reviewed设为true。')
        source_path = raw_dir/source
        no_symlinks(source_path)
        data = source_path.read_bytes()
        with Image.open(BytesIO(data)) as original:
            if original.format != 'PNG':
                raise ValueError('输入文件实际格式必须为PNG。')
            original.load()
            picture = original.convert('RGB')
        crop = rectangle(item.get('crop'), picture.size, '裁剪区域')
        masks = item.get('masks')
        if not isinstance(masks, list):
            raise ValueError('masks必须是数组。')
        if not masks and not (item.get('no_personal_information') is True and isinstance(item.get('reason'), str) and item['reason'].strip()):
            raise ValueError('无打码区域时，必须明确无个人信息并填写人工核对理由。')
        draw = ImageDraw.Draw(picture)
        for mask in masks:
            x1,y1,x2,y2 = rectangle(mask, picture.size, '打码区域')
            draw.rectangle((x1,y1,x2-1,y2-1), fill=COLOR)
        picture = picture.crop(crop)
        # 不缩放：避免插值在打码边缘产生中间色；不保留PNG元数据。
        buffer = BytesIO()
        picture.save(buffer, 'PNG', optimize=True)
        rendered = buffer.getvalue()
        target = output_dir/output
        no_symlinks(target)
        prepared.append((target, rendered, {'来源': source, '输出': output,
            '原图sha256': hashlib.sha256(data).hexdigest(), '输出sha256': hashlib.sha256(rendered).hexdigest(),
            '尺寸': list(picture.size), '纯色打码区域数': len(masks), '已核对字段': sorted(FIELDS)}))
    return prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path, help='按pick-and-mask.example.json填写的人工复核清单')
    parser.add_argument('--raw-dir', type=Path, required=True, help='本次记录下的browser-raw目录')
    parser.add_argument('--write', action='store_true', help='实际输出；不加本项仅预检')
    parser.add_argument('--replace', action='store_true', help='明确允许替换已有同名教程图')
    args = parser.parse_args()
    try:
        raw_dir = args.raw_dir.absolute()
        no_symlinks(args.manifest.absolute())
        manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
        output = (ROOT/'docs/tutorials/images').absolute()
        prepared = prepare(manifest, raw_dir, output)
        if not args.replace and any(p.exists() for p,_,_ in prepared):
            raise ValueError('已有同名图片；如确需替换，核对后显式使用--replace。')
        if args.write:
            # 所有项目先全部验证，再写入。排他创建保护无replace时的并发同名文件。
            for path, data, _ in prepared:
                if args.replace:
                    fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW, 0o644)
                else:
                    fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o644)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(data)
        print(json.dumps({'模式': '已写入' if args.write else '仅预检，未写入',
                          '图片': [entry for _,_,entry in prepared]}, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(1, '清单处理失败：' + str(exc) + '\n')


if __name__ == '__main__':
    main()
