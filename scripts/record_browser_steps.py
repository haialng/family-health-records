#!/usr/bin/env python3
"""只观察户主操作的独立 Chrome；不点击、不输入、不提交，不复用日常配置。

依赖：playwright、Pillow。令牌/密钥/登录页保守整页遮挡，原始像素只在内存中。
"""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageChops, ImageStat

COLOR = '#cbd5e1'
ALLOWED_HOSTS = ('cloudflare.com', 'dnshe.com', 'digitalplat.org', 'deepseek.com', 'moonshot.cn', 'moonshot.ai')
SENSITIVE = re.compile(r'(?:token|secret|api[\s_/-]*keys?|access[\s_-]*keys?|authorization|bearer|令牌|密钥|口令|恢复码|验证码)', re.I)


def private_directory(path: Path) -> Path:
    """拒绝符号链接；只创建专用目录，不更改现有父目录权限。"""
    path = path.absolute()
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError('专用记录目录及其父目录不能是符号链接。')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def write_new(path: Path, data: bytes) -> None:
    """原子排他创建，不覆盖已有文件或跟随符号链接。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)


def trusted_url(url: str, local_test: bool = False) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        if local_test and host in ('127.0.0.1', 'localhost'):
            return parsed.scheme == 'http'
        return parsed.scheme == 'https' and any(host == h or host.endswith('.' + h) for h in ALLOWED_HOSTS)
    except ValueError:
        return False


def inspect_page(page, local_test: bool = False) -> tuple[bool, str]:
    """只读检查所有框架；不记录URL、文本、输入值或标题。检测异常即遮挡。"""
    try:
        for frame in page.frames:
            url = frame.url
            if url not in ('about:blank', 'about:srcdoc') and not trusted_url(url, local_test):
                return True, '非清单网站或外部登录页'
            if SENSITIVE.search(unquote(url)):
                return True, '敏感页面地址'
            state = frame.evaluate('''() => ({
                text: document.body ? document.body.innerText : '',
                password: !!document.querySelector('input[type="password"]'),
                controls: [...document.querySelectorAll('input,textarea')].map(e =>
                    [e.name,e.id,e.placeholder,e.autocomplete].join(' ')).join(' ')
            })''')
            if state['password']:
                return True, '密码登录页'
            if SENSITIVE.search(state['text'] + '\n' + state['controls']):
                return True, '页面或框架含密钥令牌提示'
        return False, '普通后台页面，仍需人工逐项打码'
    except Exception:
        return True, '读取状态异常，保守遮挡'


def safe_screenshot(page, latched: bool = False, local_test: bool = False) -> tuple[bytes, bool, str]:
    """截图前后双检；任一检查敏感/变更/失败则整页纯色。敏感状态由调用方锁定。"""
    url_before = page.url
    before, reason_before = inspect_page(page, local_test)
    # 不传path，不启用视频、HAR、trace；任何未经处理的截图都不落盘。
    raw = page.screenshot(full_page=False, timeout=10000, animations='allow')
    after, reason_after = inspect_page(page, local_test)
    redacted = latched or before or after or page.url != url_before
    reason = ('本标签此前已出现敏感页，持续遮挡' if latched else
              reason_before if before else reason_after if after else
              '截图期间页面跳转，保守遮挡' if page.url != url_before else reason_after)
    with Image.open(BytesIO(raw)) as source:
        picture = Image.new('RGB', source.size, COLOR) if redacted else source.convert('RGB')
        output = BytesIO()
        picture.save(output, 'PNG', optimize=True)
    return output.getvalue(), redacted, reason


def changed(previous: bytes | None, current: bytes, threshold: float) -> bool:
    if previous is None:
        return True
    with Image.open(BytesIO(previous)) as a, Image.open(BytesIO(current)) as b:
        if a.size != b.size:
            return True
        delta = ImageChops.difference(a.convert('RGB').resize((96, 64)), b.convert('RGB').resize((96, 64)))
        return sum(ImageStat.Stat(delta).mean) / (3 * 255) >= threshold


def record(args) -> dict:
    from playwright.sync_api import sync_playwright
    requested = Path(args.record_dir).absolute()
    if requested.name != '2026-11-30-教程补图' or requested.parent.name != '执行记录':
        raise ValueError('只接受执行记录/2026-11-30-教程补图专用目录，拒绝其他配置路径。')
    root = private_directory(requested)
    raw_dir = private_directory(root / 'browser-raw')
    profile_root = private_directory(root / 'browser-profiles')
    profile = Path(tempfile.mkdtemp(prefix='仅本次录制-', dir=profile_root))
    run_id = time.strftime('%Y%m%d-%H%M%S') + '-' + os.urandom(3).hex()
    entries = []
    summary = {'运行编号': run_id, '模式': '有界面Chrome，仅观察', '截图目录': 'browser-raw',
               '临时配置已删除': False, '截图': entries, '说明': '敏感标签锁定整页遮挡；普通图仍含个人信息，不能直接分发。'}
    context = None
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(profile), channel='chrome', headless=False, locale='zh-CN',
                viewport={'width': 1440, 'height': 1000},
                accept_downloads=False,
                args=['--no-first-run', '--disable-sync', '--disable-save-password-bubble'])
            state = {}
            def attach(page):
                if page in state:
                    return
                state[page] = {'编号': len(state) + 1, '跳转': True, '上次': 0.0, '图片': None, '敏感': False}
                def navigated(frame):
                    if frame == page.main_frame:
                        state[page]['跳转'] = True
                page.on('framenavigated', navigated)
            context.on('page', attach)
            for page in context.pages:
                attach(page)
            print('录制窗口已打开。请自行输入网站地址并操作；脚本不打开网站、不登录、不点击。', flush=True)
            print('完成后关闭本次 Chrome 的全部标签页；临时登录配置自动删除。原始截图请勿分享。', flush=True)
            started = time.monotonic()
            while context.pages:
                now = time.monotonic()
                for page in list(context.pages):
                    attach(page)
                    item = state[page]
                    if page.url in ('about:blank', 'chrome://newtab/'):
                        continue
                    due = now - item['上次'] >= args.interval
                    if not item['跳转'] and not due:
                        continue
                    navigation = item['跳转']
                    item['跳转'] = False
                    item['上次'] = now
                    try:
                        png, redacted, reason = safe_screenshot(page, item['敏感'])
                        item['敏感'] = item['敏感'] or redacted
                        if navigation or changed(item['图片'], png, args.threshold):
                            name = f'{run_id}-{len(entries)+1:05d}-标签{item["编号"]}.png'
                            write_new(raw_dir / name, png)
                            entries.append({'文件': name, '标签': item['编号'], '触发': '页面跳转或新标签' if navigation else '页面明显变化',
                                            '经过秒数': round(now-started, 2), '整页遮挡': redacted, '遮挡说明': reason,
                                            'sha256': hashlib.sha256(png).hexdigest()})
                            item['图片'] = png
                            print(f'已保存第 {len(entries)} 张；' + ('整页遮挡' if redacted else '待人工打码'), flush=True)
                    except Exception:
                        if not page.is_closed():
                            # 不将异常原文/URL/账户ID泄露到日志。
                            print('当前页面暂时无法截图，稍后重试；未保存未处理图片。', flush=True)
                if context.pages:
                    # Playwright的事件必须泵送；只等待，不操作页面。
                    try:
                        context.pages[0].wait_for_timeout(200)
                    except Exception:
                        if context.pages:
                            raise
    except KeyboardInterrupt:
        summary['结束原因'] = '终端中断'
    except Exception:
        summary['结束原因'] = '浏览器启动或运行异常；未绕过登录或系统限制'
        raise
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        shutil.rmtree(profile)
        summary['临时配置已删除'] = not profile.exists()
        write_new(root / f'browser-session-{run_id}.json', (json.dumps(summary, ensure_ascii=False, indent=2)+'\n').encode())
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record-dir', required=True, help='本次执行记录目录；不得填日常Chrome配置路径')
    parser.add_argument('--interval', type=float, default=3.0, help='变化检查间隔秒数，至少1秒')
    parser.add_argument('--threshold', type=float, default=.012, help='明显变化阈值，0到1')
    args = parser.parse_args()
    if args.interval < 1 or not 0 < args.threshold < 1:
        parser.error('间隔必须至少1秒；变化阈值必须在0到1之间。')
    try:
        record(args)
    except Exception:
        parser.exit(1, '录制未正常完成；请检查依赖、Chrome安装及专用目录权限。未尝试绕过。\n')


if __name__ == '__main__':
    main()
