#!/usr/bin/env python3
"""使用临时虚构家庭，重新生成真实页面截图并验收教程入口。

不访问真实资料，不写钥匙串，不调用 AI，不安装登录项。
服务子进程收到显式测试路径；结束时只清理本次自己的进程及目录。
"""
from pathlib import Path
from contextlib import ExitStack
import argparse
import hashlib
import json
import os
import signal
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from io import BytesIO

ROOT = Path(__file__).resolve().parents[1]


def fixture_environment(data_dir):
    """每个派生进程都显式绑定本次临时资料和禁止自动开浏览器的后台模式。"""
    data_dir = Path(data_dir).resolve()
    if not data_dir.parent.name.startswith('family-tutorial-') or data_dir.name != 'data':
        raise ValueError('截图进程只接受本次临时资料目录。')
    return dict(os.environ, FAMILY_HEALTH_DATA_DIR=str(data_dir), FAMILY_HEALTH_BACKGROUND='1')


def process_fixture_upload(directory):
    """只为本脚本创建的临时目录执行一条真实的上传识别任务。"""
    directory = Path(directory).resolve()
    if not directory.parent.name.startswith('family-tutorial-') or directory.name != 'data':
        raise ValueError('截图识别只接受本次临时目录。')
    worker_code = '''
import os, sys
from pathlib import Path
from contextlib import closing
if sys.argv[3] != '--background' or os.environ.get('FAMILY_HEALTH_BACKGROUND') != '1':
    raise RuntimeError('识别进程必须显式使用后台模式。')
if Path(os.environ['FAMILY_HEALTH_DATA_DIR']).resolve() != Path(sys.argv[2]).resolve():
    raise RuntimeError('识别进程的临时资料路径不一致。')
sys.path.insert(0,sys.argv[1])
import app, background_jobs as jobs
path=Path(sys.argv[2])/'family.sqlite3'
if not jobs.run_once(path,lambda job:app.process_upload_job(path,job)):
    raise RuntimeError('未发现虚构上传识别任务。')
with closing(app.open_db(path)) as db:
    row=db.execute('SELECT id FROM documents ORDER BY id DESC LIMIT 1').fetchone()
    if row is None: raise RuntimeError('虚构照片识别未生成档案。')
    print(row[0])
'''
    worker = subprocess.run([sys.executable, '-c', worker_code, str(ROOT), str(directory), '--background'],
                            env=fixture_environment(directory), capture_output=True, text=True, check=True, cwd=ROOT, timeout=60)
    return int(worker.stdout.strip())


def serve_fixture(directory, port, data_dir, background):
    sys.path.insert(0, str(ROOT))
    from unittest.mock import patch
    directory = Path(directory).resolve()
    data_dir = Path(data_dir).resolve()
    expected_environment = fixture_environment(data_dir)
    if data_dir != directory / 'data' or os.environ.get('FAMILY_HEALTH_DATA_DIR') != str(data_dir):
        raise ValueError('截图服务必须显式绑定本次临时资料目录。')
    if not background or os.environ.get('FAMILY_HEALTH_BACKGROUND') != expected_environment['FAMILY_HEALTH_BACKGROUND']:
        raise ValueError('截图服务必须显式使用后台模式。')
    # --background 表示只启动 HTTP、不自动打开浏览器；本测试服务没有浏览器启动代码。
    # 下方 run_background=False 另表示不启动定时任务，由虚构任务识别器按需执行。
    fixture_home = directory / 'fictional-home'
    # 生产发现逻辑只看到虚构目录，不访问当前用户云盘或已有登录项。
    (fixture_home / 'Library/Mobile Documents/com~apple~CloudDocs').mkdir(parents=True)
    (fixture_home / 'Library/CloudStorage/OneDrive-Fictional').mkdir(parents=True)
    with patch.object(Path, 'home', return_value=fixture_home):
        import app
        import backup
        import lan_access
        # 密钥只在本截图进程的内存中保存，不查询或写入用户钥匙串。
        keys = {}
        def load_key(data_dir):
            key = keys.get(str(Path(data_dir).resolve()))
            if key is None:
                raise ValueError('尚未启用备份，请先生成并保存恢复密钥。')
            return key
        def save_key(data_dir, key):
            keys[str(Path(data_dir).resolve())] = backup._key_bytes(key)
        with ExitStack() as stack:
            stack.enter_context(patch.object(backup, 'load_recovery_key', side_effect=load_key))
            stack.enter_context(patch.object(backup, 'save_recovery_key', side_effect=save_key))
            application = app.create_app(data_dir, run_background=False)
            lan_access.run_app(application, int(port))


def capture(args):
    from playwright.sync_api import sync_playwright
    from PIL import Image, ImageDraw, ImageFont
    font_path = next((font for font in [
        '/System/Library/Fonts/PingFang.ttc', '/System/Library/Fonts/STHeiti Medium.ttc',
        '/System/Library/Fonts/Supplemental/Arial Unicode.ttf',
    ] if Path(font).is_file()), None)
    if font_path is None:
        raise RuntimeError('缺少可用于中文图注的字体；没有生成替代或乱码图片。')
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    evidence = Path(args.evidence_dir).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    captures = []
    acceptance = {"全部跳过": [], "教程定位": [], "状态变化": [], "基础待办数量": [], "网格布局": []}
    with tempfile.TemporaryDirectory(prefix='family-tutorial-', dir='/tmp') as folder:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        log_path = evidence / 'tutorial-server.log'
        with log_path.open('w') as log:
            data_dir = Path(folder) / 'data'
            server_command = [sys.executable, str(Path(__file__).resolve()), '--serve', folder, str(port),
                              '--data-dir', str(data_dir), '--background']
            server = subprocess.Popen(server_command, env=fixture_environment(data_dir),
                                      cwd=ROOT, stdout=log, stderr=log, start_new_session=True)
            base = f'http://127.0.0.1:{port}'
            try:
                local_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                for _ in range(100):
                    if server.poll() is not None:
                        raise RuntimeError('截图实例提前退出，请查看 tutorial-server.log。')
                    try:
                        with local_http.open(base + '/setup', timeout=1) as response:
                            if response.status == 200:
                                break
                    except Exception:
                        time.sleep(0.1)
                else:
                    raise RuntimeError('临时实例未就绪。')
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(executable_path=args.browser, headless=True)
                    try:
                        context = browser.new_context(viewport={'width': 1200, 'height': 900}, locale='zh-CN', device_scale_factor=1)
                        # 拦截全部非本机请求，防止后续页面引入外部字体或图片。
                        context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                        page = context.new_page()
                        def shot(name, target=None, source=None, note='', viewport_only=None):
                            source = source or page
                            source.wait_for_load_state('networkidle')
                            item = target or source
                            path = output / (name + '.png')
                            # 备份结果同一个段落里有时间、校验结果和文件路径，只遮挡路径这一行。
                            source.evaluate("""() => {
                                const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
                                const nodes=[]; let node;
                                while(node=walker.nextNode()) if(node.textContent.includes('文件：') && /\\/(?:private\\/)?tmp\\//.test(node.textContent)) nodes.push(node);
                                for(const text of nodes) {
                                    if(text.parentElement.hasAttribute('data-tutorial-private-path')) continue;
                                    const span=document.createElement('span');span.setAttribute('data-tutorial-private-path','');
                                    text.parentNode.insertBefore(span,text);span.append(text);
                                }
                            }""")
                            # 截图先在内存中打码；不落地任何未遮挡的地址、二维码或恢复密钥。
                            masks = [source.locator(selector) for selector in [
                                '#recovery-key', '#device-invite-code', '[name=code]',
                                '#lan-access a[href^="http://"]', '#lan-access img', '#lan-access .alert.notice strong',
                                '#outside-access img', '#outside-access a[href^="https://"]',
                                '#outside-access [name=public_url]:not([value=""])', '#outside-access .alert.notice strong',
                                'code', '[data-tutorial-private-path]',
                                '[name=custom_path]', '[name=onedrive_root]',
                                '#outside-access p:has(code)', '#outside-access p:has-text("Tailscale：")',
                            ]]
                            narrow = source.viewport_size['width'] < 600
                            viewport_only = narrow if viewport_only is None else viewport_only
                            if narrow and not viewport_only:
                                page_height = source.evaluate('Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)')
                                if page_height > source.viewport_size['height'] * 2:
                                    raise RuntimeError(name + '超过两屏，须另截下半部分。')
                            raw = item.screenshot(mask=masks, mask_color='#cbd5e1',
                                                  **({'full_page': not viewport_only} if target is None else {}))
                            picture = Image.open(BytesIO(raw)).convert('RGB')
                            caption = note or ('浏览器窄屏演示，非 iOS 模拟器画面' if narrow else '虚构资料演示；灰色区域已遮挡')
                            if narrow:
                                # 手机图由390像素视口、2倍像素直接输出，不填画布、不烧说明条。
                                if picture.width != 780 or picture.height > 3376:
                                    raise RuntimeError(name + '的手机截图尺寸不符合390像素视口、2倍像素、两屏内要求。')
                                picture.save(path, optimize=True)
                            else:
                                if picture.width > 1200:
                                    picture = picture.resize((1200, round(picture.height * 1200 / picture.width)),
                                                             Image.Resampling.LANCZOS)
                                font = ImageFont.truetype(font_path, 20)
                                canvas = Image.new('RGB', (1200, picture.height + 54), '#f8fafc')
                                canvas.paste(picture, ((1200 - picture.width) // 2, 54))
                                ImageDraw.Draw(canvas).text((24, 15), caption, font=font, fill='#334155')
                                canvas.save(path, optimize=True)
                            with Image.open(path) as saved:
                                dimensions = saved.size
                            captures.append({'file':path.name, 'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                                             'bytes':path.stat().st_size, 'route':'/' + source.url.split('/', 3)[-1],
                                             '宽度':dimensions[0], '高度':dimensions[1], '遮挡后才写盘':True,
                                             '手机视口':source.viewport_size if narrow else None,
                                             '设备像素倍率':source.evaluate('window.devicePixelRatio'),
                                             '仅截视口':viewport_only, '图片内说明条':not narrow,
                                             '说明':caption})
                        def panel(title):
                            return page.locator('section.panel').filter(has=page.get_by_role('heading', name=title, exact=True)).first
                        page.goto(base + '/setup')
                        page.locator('[name=name]').fill('虚构管理员')
                        page.locator('[name=username]').fill('fictional-admin')
                        shot('setup-admin')
                        page.locator('[name=password]').fill('fictional-password-2026')
                        page.get_by_role('button', name='建立家庭档案').click()
                        page.wait_for_url('**/setup/family')
                        shot('setup-family')
                        page.locator('[name=name]').fill('虚构家人甲')
                        page.get_by_role('button', name='添加家人', exact=True).click()
                        shot('setup-family-added')
                        # 独立的添加演示结束后重置这条虚构记录，继续原来的全部跳过验收场景。
                        with sqlite3.connect(Path(folder) / 'data/family.sqlite3') as fixture_db:
                            fixture_db.execute("DELETE FROM members WHERE name='虚构家人甲' AND id NOT IN (SELECT member_id FROM accounts)")
                        page.reload()
                        page.locator('button[name=action][value=skip]').click()
                        acceptance['全部跳过'].append('family')
                        page.wait_for_url('**/setup/ai')
                        page.locator('[name=provider]').select_option('off')
                        shot('setup-ai')
                        page.locator('button[name=action][value=skip]').click()
                        acceptance['全部跳过'].append('ai')
                        page.wait_for_url('**/setup/storage')
                        shot('setup-storage')
                        shot('outside-setup', panel('手机在外面访问'))
                        page.locator('button[name=action][value=skip]').click()
                        acceptance['全部跳过'].append('storage')
                        page.wait_for_url('**/setup/complete')
                        if '基础设置' not in page.locator('body').inner_text():
                            raise RuntimeError('向导结束页未说明基础设置口径。')
                        shot('setup-complete')
                        page.get_by_role('link', name='进入家庭档案', exact=True).click()
                        if '基础设置' not in page.locator('#settings-reminder').inner_text() or '4' not in page.locator('#settings-reminder').inner_text():
                            raise RuntimeError('全部跳过后首页未显示4项基础设置提醒。')
                        shot('home-settings-reminder')
                        page.goto(base + '/settings-center')
                        def basic_count(stage, expected):
                            count = int(page.locator('#basic-settings-count').inner_text())
                            if count != expected:
                                raise RuntimeError('基础待办数量不正确：' + stage + '，实际=' + str(count))
                            acceptance['基础待办数量'].append({'阶段': stage, '数量': count, '预期': expected, '通过': True})
                        def check_grid(mode, source=None):
                            source = source or page
                            grids = source.locator('.settings-grid').evaluate_all("""(grids) => grids.map(grid => ({
                                cards: [...grid.querySelectorAll('[data-setting-key]')].map(card => {
                                    const rect = card.getBoundingClientRect();
                                    const heading = card.querySelector('h2, h3').getBoundingClientRect();
                                    return {key:card.dataset.settingKey, left:rect.left, top:rect.top, width:rect.width, height:rect.height,
                                        headingLeft:heading.left, textAlign:getComputedStyle(card).textAlign};
                                }),
                                columns:getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length
                            }))""")
                            flat = [card for grid in grids for card in grid['cards']]
                            if len(flat) != 16:
                                raise RuntimeError('设置卡片数应为16，实际=' + str(len(flat)))
                            if len(grids) != 3:
                                raise RuntimeError('设置中心应有基础、按需、工具三个网格。')
                            if any(abs(card['width'] - flat[0]['width']) > 1 for card in flat):
                                raise RuntimeError('设置卡片宽度不一致。')
                            if any(card['textAlign'] not in {'left','start'} for card in flat):
                                raise RuntimeError('卡片内容没有左对齐。')
                            for grid in grids:
                                cards = grid['cards']
                                expected_columns = 2 if mode == '桌面' else 1
                                if grid['columns'] != expected_columns:
                                    raise RuntimeError(mode + '网格列数不正确。')
                                lefts = sorted(set(round(card['left'], 1) for card in cards))
                                if len(lefts) != expected_columns:
                                    raise RuntimeError(mode + '卡片左边缘不齐。')
                                if mode == '桌面':
                                    for index in range(0, len(cards) - 1, 2):
                                        if abs(cards[index]['top'] - cards[index+1]['top']) > 1 or abs(cards[index]['height'] - cards[index+1]['height']) > 1:
                                            raise RuntimeError('桌面同排卡片未顶部对齐或等高。')
                                if any(abs((card['headingLeft'] - card['left']) - (cards[0]['headingLeft'] - cards[0]['left'])) > 1 for card in cards):
                                    raise RuntimeError('卡片文字左侧留白不一致。')
                            overflow = source.evaluate('document.documentElement.scrollWidth > window.innerWidth')
                            if overflow:
                                raise RuntimeError(mode + '页面出现水平溢出。')
                            acceptance['网格布局'].append({'视口': mode, '宽度': source.viewport_size['width'], '网格': grids, '横向溢出': overflow, '通过': True})
                        basic_count('全部跳过', 4)
                        check_grid('桌面')
                        shot('settings-center')
                        # 卡片本身的真实链接逐个进入；这里只读，不保存系统或外网开关。
                        card_links = page.locator('[data-setting-key]').evaluate_all("""cards => cards.map(card => ({
                            key:card.dataset.settingKey, href:card.querySelector('.actions a')?.getAttribute('href')
                        }))""")
                        for card in card_links:
                            if card['key'] == 'tutorials':
                                continue
                            page.goto(base + '/settings-center')
                            page.locator('[data-setting-key="' + card['key'] + '"] .actions a').first.click()
                            anchor = page.url.split('#', 1)[1] if '#' in page.url else ''
                            destination = page.locator('[id="' + anchor + '"]') if anchor else None
                            if destination is not None and destination.count():
                                # AI 标题的锚点位于卡片内部，取实际表单所在面板。
                                destination = destination.locator('xpath=ancestor-or-self::section[contains(@class,"panel")]').first
                            shot('card-' + card['key'], destination)
                            acceptance.setdefault('卡片目标页', []).append({'卡片':card['key'],'目标':card['href'],'通过':True})
                        page.goto(base + '/settings-center')
                        shot('tutorial-preference', page.locator('[data-setting-key="tutorials"]'))
                        settings_mobile = browser.new_context(viewport={'width':390,'height':844}, device_scale_factor=2,
                                                              storage_state=context.storage_state(), locale='zh-CN')
                        settings_mobile.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                        settings_phone = settings_mobile.new_page()
                        settings_phone.goto(base + '/settings-center')
                        settings_phone.wait_for_load_state('networkidle')
                        check_grid('手机', settings_phone)
                        shot('settings-center-mobile', source=settings_phone)
                        settings_mobile.close()
                        before = {}
                        for key in ['family', 'cloud']:
                            before[key] = page.locator('[data-setting-key="' + key + '"] .setting-status').inner_text()
                            expected_status = '未设置' if key == 'family' else '未开启'
                            if expected_status not in before[key]:
                                raise RuntimeError('全部跳过后设置状态不正确：' + key)
                        tutorial_links = page.get_by_role('link', name='查看教程', exact=True)
                        count = tutorial_links.count()
                        if count != 16:
                            raise RuntimeError('设置中心应有16个教程按钮。')
                        for index in range(count):
                            button = tutorial_links.nth(index)
                            href = button.get_attribute('href')
                            with page.expect_popup() as popup_info:
                                button.click()
                            tutorial = popup_info.value
                            tutorial.wait_for_load_state('networkidle')
                            anchor = tutorial.url.split('#', 1)[1] if '#' in tutorial.url else ''
                            if not anchor or not tutorial.locator('[id="' + anchor + '"]').count():
                                raise RuntimeError('离线教程小节不存在：' + str(href))
                            if '这是随应用附带的教程，可能比网站上的旧' not in tutorial.locator('body').inner_text():
                                raise RuntimeError('离线教程缺少版本提示。')
                            # 锚点紧靠标题；页面尾部不足一屏时也允许滚动已到底。
                            position = tutorial.locator('[id="' + anchor + '"]').evaluate('(node) => node.getBoundingClientRect().top')
                            if position < -2 or position > tutorial.viewport_size['height']:
                                tutorial.screenshot(path=str(evidence / 'tutorial-anchor-failure.png'), full_page=True)
                                raise RuntimeError('教程没有定位到指定小节：' + str(href) + '；位置=' + str(position))
                            acceptance['教程定位'].append({'链接': href, '锚点': anchor, '距视口顶部': position, '通过': True})
                            if index == 0:
                                shot('offline-tutorial', source=tutorial, viewport_only=True,
                                     note='离线教程；正文与图片均从本机应用读取')
                            tutorial.close()
                        # 两项均经生产表单保存，不调用第三方或系统服务。
                        page.goto(base + '/family')
                        page.locator('form.member-form [name=name]').fill('虚构家人甲')
                        shot('family-members')
                        page.locator('form.member-form button[type=submit]').click()
                        shot('family-members-added')
                        page.goto(base + '/settings-center')
                        basic_count('添加家人后', 3)
                        family_after = page.locator('[data-setting-key="family"] .setting-status').inner_text()
                        if '已设置' not in family_after:
                            raise RuntimeError('添加家人后设置中心状态未更新。')
                        acceptance['状态变化'].append({'设置项':'family','之前':before['family'],'之后':family_after})
                        page.goto(base + '/settings')
                        cloud = panel('云同步')
                        cloud.locator('[name=sync_provider]').select_option('custom')
                        cloud.locator('[name=custom_path]').fill(str(Path(folder).resolve() / 'fictional-cloud'))
                        cloud.get_by_role('button', name='保存云同步设置', exact=True).click()
                        page.goto(base + '/settings-center')
                        basic_count('开启云同步后', 3)
                        cloud_after = page.locator('[data-setting-key="cloud"] .setting-status').inner_text()
                        if '已设置' not in cloud_after:
                            raise RuntimeError('保存云同步后设置中心状态未更新。')
                        acceptance['状态变化'].append({'设置项':'cloud','之前':before['cloud'],'之后':cloud_after})
                        shot('settings-center-configured')
                        page.goto(base + '/settings')
                        shot('ai-settings', panel('AI 整理'))
                        shot('cloud-settings', panel('云同步'))
                        shot('backup-settings', panel('加密备份与恢复'))
                        shot('desktop-settings', panel('应用与更新'))
                        shot('outside-settings', panel('手机在外面访问'))
                        outside = panel('手机在外面访问')
                        outside.locator('[name=method]').select_option('manual')
                        shot('outside-manual', outside, note='选择手动方式的表单；尚未开启外网')
                        outside.locator('[name=method]').select_option('tailscale')
                        shot('outside-tailscale', outside, note='选择 Tailscale 的表单；尚未开启外网')
                        shot('power-settings', outside)
                        ai = panel('AI 整理')
                        for provider in ['deepseek', 'kimi', 'ollama']:
                            ai.locator('[name=provider]').select_option(provider)
                            shot('ai-local' if provider == 'ollama' else 'ai-' + provider, ai,
                                 note='仅展示选择后的表单；未保存密钥，未调用 AI')
                        for provider in ['codex','antigravity','codebuddy','lmstudio']:
                            option = ai.locator('option[value="' + provider + '"]')
                            if option.is_enabled():
                                ai.locator('[name=provider]').select_option(provider)
                                shot('ai-' + provider, ai, note='仅展示本机可选择的表单；未保存设置，未调用 AI')
                            else:
                                acceptance.setdefault('客户端选项', []).append({'方式':provider,'截图':'未强行启用不可用选项','界面原因':option.inner_text()})
                        page.goto(base + '/settings')
                        shot('cloud-configured', panel('云同步'))
                        cloud = panel('云同步')
                        cloud.locator('[name=sync_pdf]').check()
                        cloud.locator('[name=pdf_consent]').check()
                        shot('cloud-pdf', cloud, note='虚构云盘中的 PDF 选项；勾选同意后才保存')
                        cloud.get_by_role('button', name='保存云同步设置', exact=True).click()
                        # 用临时数据库种入「已保存」样例，仅渲染生产模板中的检查与配对控件。
                        # 不调用开启/检查动作，不启动隧道，不写钥匙串或登录项，也不伪造运行成功。
                        with sqlite3.connect(Path(folder) / 'data/family.sqlite3') as fixture_db:
                            previous_outside = fixture_db.execute("SELECT value FROM settings WHERE key='outside_config'").fetchone()
                            fixture_db.execute("INSERT OR REPLACE INTO settings VALUES ('outside_config',?)", (json.dumps({
                                'enabled':True,'method':'manual','public_url':'https://health.fictional.example',
                                'port':29001,'last_check':'','check_at':''}),))
                        page.goto(base + '/settings')
                        outside = panel('手机在外面访问')
                        outside.locator('[name=label]').fill('虚构家人甲的外网手机')
                        outside.get_by_role('button', name='生成外网一次性配对码', exact=True).click()
                        outside = panel('手机在外面访问')
                        if '当前：已开启 · cloudflared / 监听：未运行' not in outside.inner_text():
                            raise RuntimeError('外网展示样例必须明确显示连接程序未运行。')
                        shot('outside-ready', outside, note='临时虚构已保存页面；连接程序未运行，未连外网；地址和码已遮挡')
                        with sqlite3.connect(Path(folder) / 'data/family.sqlite3') as fixture_db:
                            if previous_outside:
                                fixture_db.execute("UPDATE settings SET value=? WHERE key='outside_config'", previous_outside)
                            else:
                                fixture_db.execute("DELETE FROM settings WHERE key='outside_config'")
                            fixture_db.execute("DELETE FROM remote_devices WHERE label='虚构家人甲的外网手机'")
                        acceptance['外网控件展示'] = {'仅种入临时虚构设置':True,'生产模板渲染':True,'连接程序运行':False,
                                                     '实际外网连通检查':False,'写入钥匙串或登录项':False,'生成临时配对码':True}
                        page.goto(base + '/settings')
                        # 通过生产表单开启本次临时局域网监听，二维码使用本次地址。
                        lan = panel('手机在家里访问')
                        lan.locator('[name=lan_enabled]').check()
                        lan.get_by_role('button', name='保存手机访问开关').click()
                        lan = panel('手机在家里访问')
                        if '当前没有可用的监听地址' in lan.inner_text() or not lan.locator('img').count():
                            raise RuntimeError('无私网地址，不能生成扫码界面；请在连接家庭网络时重试。')
                        shot('lan-settings', lan)
                        # 后续通过本次临时监听实际配对，记录手机宽度的 HTTP 上传页。
                        page.goto(base + '/restore')
                        shot('restore')
                        page.goto(base + '/family/admin')
                        account = page.locator('form').filter(has=page.locator('input[name=action][value=account]'))
                        if not account.count():
                            raise RuntimeError('未找到为家人开通账号的表单。')
                        # 账号表单所在的详情区域默认折叠。
                        details = account.locator('xpath=ancestor::details')
                        if details.get_attribute('open') is None:
                            details.locator('summary').click()
                        account.locator('[name=username]').fill('fictional-family')
                        account.locator('[name=password]').fill('fictional-family-2026')
                        shot('family-account-create')
                        account.get_by_role('button', name='开通账号', exact=True).click()
                        shot('family-account-ready')
                        page.locator('details').filter(has=page.get_by_text('修改登录名或密码', exact=True)).locator('summary').click()
                        shot('family-account-reset')
                        page.goto(base + '/settings')
                        lan = panel('手机在家里访问')
                        address = lan.locator('a[href^="http://"]').first.get_attribute('href')
                        lan.locator('[name=label]').fill('虚构家人甲的手机')
                        lan.get_by_role('button', name='生成一次性配对码').click()
                        code = panel('手机在家里访问').locator('strong').inner_text()
                        shot('lan-pairing-code', panel('手机在家里访问'), note='地址、二维码与临时配对码已遮挡；在自己的 Mac 查看')
                        mobile = browser.new_context(viewport={'width':390,'height':844}, is_mobile=True, has_touch=True, locale='zh-CN', device_scale_factor=2)
                        mobile.route('**/*', lambda route: route.continue_() if route.request.url.startswith(address.rstrip('/').rsplit('/remote-access',1)[0] + '/') else route.abort())
                        phone = mobile.new_page()
                        phone.goto(address)
                        shot('mobile-pair', source=phone)
                        phone.locator('[name=code]').fill(code)
                        phone.get_by_role('button').click()
                        shot('mobile-login', source=phone)
                        phone.locator('[name=username]').fill('fictional-family')
                        phone.locator('[name=password]').fill('fictional-family-2026')
                        phone.get_by_role('button', name='登录', exact=False).click()
                        phone.goto(address.split('/remote-access')[0].rstrip('/') + '/upload')
                        phone.wait_for_load_state('networkidle')
                        shot('mobile-upload', source=phone, viewport_only=True)
                        phone.get_by_label('虚构家人甲', exact=False).check()
                        # 图中没有真实报告；用本次临时生成的虚构图片演示选择文件。
                        fictional_report = Path(folder) / '虚构检查报告.png'
                        report = Image.new('RGB', (1000, 700), 'white')
                        report_draw = ImageDraw.Draw(report)
                        report_font = ImageFont.truetype(font_path, 34)
                        report_draw.multiline_text((60, 60), '虚构检查报告\n虚构家人甲\n虚构医院\n检查日期 2026-11-01\n本图片仅供教程演示', font=report_font, fill='black', spacing=24)
                        report.save(fictional_report)
                        phone.locator('#album-input').set_input_files(str(fictional_report))
                        shot('mobile-upload-selected', source=phone, viewport_only=False)
                        with phone.expect_response(lambda response: '/upload-batches/' in response.url and response.url.endswith('/finish')):
                            phone.get_by_role('button', name='上传并识别', exact=False).click()
                        mobile_document = process_fixture_upload(Path(folder) / 'data')
                        phone.wait_for_url('**/document/' + str(mobile_document), timeout=15000)
                        # 把家人选择滚到真实视口内，避免固定归档栏压住关键选项。
                        phone.locator('#review-form .member-picker').scroll_into_view_if_needed()
                        choice_bounds = phone.locator('#review-form .member-picker').bounding_box()
                        action_bounds = phone.locator('#review-form .review-actions').bounding_box()
                        if not choice_bounds or not action_bounds or choice_bounds['y'] < 0 or choice_bounds['y'] + choice_bounds['height'] > action_bounds['y']:
                            raise RuntimeError('核对页截图的家人选项被底栏遮住。')
                        shot('mobile-upload-review', source=phone, viewport_only=True, note='浏览器窄屏演示；虚构照片已真实提交并在本机识别')
                        acceptance['手机上传'] = {'真实提交':True,'本机原生识别':True,'进入核对页':True,'调用AI':False,
                                                 '浏览器':'Chrome 窄屏','iOS模拟器实测':False}
                        phone.goto(address.split('/remote-access')[0].rstrip('/') + '/upload')
                        mobile_tutorial = phone.get_by_role('link', name='添加到主屏幕 · 查看教程', exact=True)
                        with phone.expect_popup() as mobile_popup:
                            mobile_tutorial.click()
                        mobile_page = mobile_popup.value
                        mobile_page.wait_for_load_state('networkidle')
                        mobile_origin = address.split('/remote-access')[0].rstrip('/')
                        if not mobile_page.url.startswith(mobile_origin + '/tutorials/'):
                            raise RuntimeError('手机教程未使用当前局域网同源入口。')
                        mobile_anchor = mobile_page.url.split('#', 1)[1] if '#' in mobile_page.url else ''
                        mobile_target = mobile_page.locator('[id="' + mobile_anchor + '"]')
                        if not mobile_anchor or not mobile_target.count():
                            raise RuntimeError('手机离线教程缺少目标小节。')
                        mobile_position = mobile_target.evaluate('(node) => node.getBoundingClientRect().top')
                        if mobile_position < -2 or mobile_position > mobile_page.viewport_size['height']:
                            raise RuntimeError('手机教程没有定位到目标小节。')
                        acceptance['手机教程'] = {'已登录访问': True, '传输': 'LAN HTTP', '使用同源入口': True,
                            '锚点': mobile_anchor, '距视口顶部': mobile_position, '通过': True}
                        shot('mobile-offline-tutorial', source=mobile_page, viewport_only=True)
                        mobile_page.close()
                        # 全新未配对、未登录上下文不可读取教程内容。
                        anonymous = browser.new_context()
                        check = anonymous.request.get(mobile_origin + '/tutorials/03-phone-at-home', max_redirects=0)
                        acceptance['手机教程']['未配对访问状态'] = check.status
                        if check.status not in {302, 303, 401, 403}:
                            raise RuntimeError('未配对设备可读取离线教程。')
                        anonymous.close()
                        mobile.close()
                        # 通过真正的恢复密钥表单开启备份。截图进程将钥匙串替换为内存，
                        # 加密、校验、云盘副本和恢复校验仍走生产代码。
                        page.goto(base + '/settings')
                        panel('加密备份与恢复').get_by_role('button', name='保存恢复密钥并开启备份').click()
                        recovery_key = page.locator('#recovery-key').inner_text()
                        shot('recovery-key', note='恢复密钥已遮挡；公开图片不能用于恢复档案')
                        page.locator('[name=saved]').check()
                        page.get_by_role('button', name='继续，开启备份').click()
                        panel('加密备份与恢复').get_by_role('button', name='立即备份', exact=True).click()
                        if '解密校验：通过' not in panel('加密备份与恢复').inner_text():
                            raise RuntimeError('临时虚构档案的备份校验未通过。')
                        shot('backup-created', panel('加密备份与恢复'))
                        backups = list((Path(folder) / 'data').rglob('*.fhb'))
                        if not backups:
                            raise RuntimeError('未生成临时加密备份。')
                        page.goto(base + '/restore')
                        page.locator('[name=backup_file]').set_input_files(str(backups[0]))
                        page.locator('[name=recovery_key]').fill(recovery_key)
                        page.get_by_role('button', name='先校验备份').click()
                        if not page.get_by_role('heading', name='校验通过', exact=True).count():
                            raise RuntimeError('真实恢复校验页未显示通过。')
                        shot('restore-verified')
                        acceptance['加密备份'] = {'钥匙串替代':'仅内存','加密与校验':'生产代码','备份校验':True,'恢复前校验':True,'实际恢复覆盖':False}
                        # 云收件箱：在虚构同步目录放入演示图片，以真实扫描和识别生成核对页。
                        cloud_inbox = Path(folder) / 'fictional-cloud' / '收件箱' / '虚构家人甲'
                        cloud_inbox.mkdir(exist_ok=True)
                        # 与手机上传用不同的演示原图，避免重复照片直接跳到已有记录。
                        report_draw.text((60, 610), '云盘收件箱演示', font=report_font, fill='black')
                        report.save(cloud_inbox / '虚构云盘检查报告.png')
                        page.goto(base + '/settings')
                        for _ in range(2):
                            panel('加密备份与恢复').get_by_role('button', name='立即备份', exact=True).click()
                        document_id = process_fixture_upload(Path(folder) / 'data')
                        page.goto(base + '/document/' + str(document_id))
                        shot('cloud-inbox-review', note='临时虚构云收件箱导入后的真实核对页')
                        acceptance['云盘收件箱'] = {'虚构照片':True,'稳定扫描':2,'真实识别后核对页':True,'调用AI':False}
                        # 退出前通过生产开关关闭本次局域网监听。
                        page.goto(base + '/settings')
                        lan = panel('手机在家里访问')
                        lan.locator('[name=lan_enabled]').uncheck()
                        lan.get_by_role('button', name='保存手机访问开关').click()
                        context.close()
                    finally:
                        browser.close()
            finally:
                if server.poll() is None:
                    os.killpg(server.pid, signal.SIGTERM)
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(server.pid, signal.SIGKILL)
                        server.wait()
    manifest = {'fictional':True,'real_html':True,'headless_chrome':True,'ai_calls':0,'keychain_writes':0,
                'launchagent_writes':0,'fixture_removed':not Path(folder).exists(),'server_exit':server.returncode,
                'captures':captures,'验收':acceptance,
                '测试启动':{'命令':server_command, '临时资料目录':str(data_dir), 'background模式':True,
                            'background含义':'仅运行服务，禁止自动打开浏览器；截图由独立headless Chrome执行',
                            '定时后台任务':False, '识别进程':'显式临时资料环境及--background参数；按需执行虚构上传任务'}}
    screenshot_evidence = evidence / 'screenshots'
    screenshot_evidence.mkdir(exist_ok=True)
    for capture_item in captures:
        shutil.copyfile(output / capture_item['file'], screenshot_evidence / capture_item['file'])
    (evidence/'settings-tutorial-live-acceptance.json').write_text(json.dumps(acceptance,ensure_ascii=False,indent=2)+'\n')
    (evidence/'tutorial-captures.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(manifest,ensure_ascii=False,indent=2))


def main():
    if len(sys.argv)>1 and sys.argv[1]=='--serve':
        server_parser = argparse.ArgumentParser(description='临时虚构教程服务；后台运行，不自动打开浏览器')
        server_parser.add_argument('--serve', nargs=2, metavar=('临时根目录', '端口'), required=True)
        server_parser.add_argument('--data-dir', required=True)
        server_parser.add_argument('--background', action='store_true', required=True)
        server_args = server_parser.parse_args()
        serve_fixture(*server_args.serve, server_args.data_dir, server_args.background)
        return
    parser=argparse.ArgumentParser(description='用虚构资料重新生成真实界面教程截图')
    parser.add_argument('--background', action='store_true', required=True, help='后台采图，不自动打开浏览器')
    parser.add_argument('--output',default=str(ROOT/'docs/tutorials/images'))
    parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--browser',default='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    capture(parser.parse_args())


if __name__=='__main__':
    main()
