"""按单一链接表打开教程；仅在用户点击时导航，不请求外站。"""
from contextlib import closing
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sqlite3
import struct
from urllib.parse import quote, unquote, urlencode, urlsplit, urlunsplit

from flask import abort, current_app, g, redirect, render_template, request, send_file, url_for
from markupsafe import Markup
import markdown
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
TUTORIAL_ROOT = ROOT / 'docs/tutorials'
SLUG = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9-]*\Z')
ANCHOR = re.compile(r'[a-z][a-z0-9-]*\Z')
REFERENCE_DOCS = {'packaging': 'PACKAGING.md', 'ai-providers': 'AI_PROVIDERS.md',
                  'cloud-sync': 'CLOUD_SYNC.md', 'remote-access': 'REMOTE_ACCESS.md',
                  'tutorial-links': 'TUTORIAL_LINKS.md', 'architecture': 'ARCHITECTURE.md'}


def load_links(root=None):
    root = Path(root or TUTORIAL_ROOT)
    data = json.loads((root / 'links.json').read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('教程链接表必须为对象。')
    for key, target in data.items():
        if not isinstance(key, str) or not isinstance(target, str) or target.count('#') != 1:
            raise ValueError('教程链接表的值必须为 教程文件名#稳定锚点。')
        slug, anchor = target.split('#')
        if not SLUG.fullmatch(slug) or not ANCHOR.fullmatch(anchor):
            raise ValueError('教程文件名或锚点不符合规则。')
    return data


def check_links(root=None):
    """检查真实教程文件及显式锚点；命令行和测试共用。"""
    root = Path(root or TUTORIAL_ROOT)
    problems = []
    links = load_links(root)
    for key, target in links.items():
        slug, anchor = target.split('#')
        path = root / (slug + '.md')
        if not path.is_file() or path.is_symlink():
            problems.append(f'{key}：教程文件不存在。')
            continue
        source = path.read_text(encoding='utf-8')
        explicit = re.findall(r'^<a id="([a-z][a-z0-9-]*)"></a>\s*$', source, re.M)
        if explicit.count(anchor) != 1:
            problems.append(f'{key}：显式锚点 {anchor} 缺失或重复。')
    return problems


def offline_only():
    path = current_app.config.get('DB_PATH')
    if path is None:
        return False
    with closing(sqlite3.connect(f'{Path(path).as_uri()}?mode=ro', uri=True)) as db:
        row = db.execute("SELECT value FROM settings WHERE key='tutorial_offline_only'").fetchone()
    return bool(row and row[0] == '1')


def tutorial_url(key, *, offline=False):
    """只生成链接；不探测网页，不读钥匙串，不调用浏览器或网络。"""
    slug, anchor = load_links()[key].split('#')
    import desktop_runtime
    brand = desktop_runtime.brand()
    base = str(brand.get('tutorial_base_url', '')).strip()
    parsed = urlsplit(base)
    if (not offline and not offline_only() and parsed.scheme == 'https' and parsed.netloc
            and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
            and not any(character.isspace() for character in base)):
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip('/') + '/' + quote(slug),
                           urlencode({'v': brand.get('version', '')}), anchor))
    return url_for('tutorial_page', slug=slug, _anchor=anchor)


def _local_link(value, image=False):
    """本地相对链接改为鉴权路由；不允许远程图片、脚本及路径越界。"""
    parsed = urlsplit(value)
    if image:
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
            return None
        path = Path(unquote(parsed.path))
        if len(path.parts) != 2 or path.parts[0] != 'images' or path.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp', '.gif'}:
            return None
        if path.name in {'', '.', '..'}:
            return None
        return url_for('tutorial_image', filename=path.name)
    if parsed.scheme or parsed.netloc:
        return value if parsed.scheme == 'https' and parsed.netloc and not parsed.username and not parsed.password else None
    if not parsed.path:
        return '#' + parsed.fragment if parsed.fragment and ANCHOR.fullmatch(parsed.fragment) else None
    name = unquote(parsed.path)
    reference = name.removeprefix('../')
    if name.startswith('../') and reference in REFERENCE_DOCS.values() and not parsed.fragment:
        slug = next(key for key, filename in REFERENCE_DOCS.items() if filename == reference)
        return url_for('tutorial_reference', slug=slug)
    if name in REFERENCE_DOCS.values() and not parsed.fragment:
        slug = next(key for key, filename in REFERENCE_DOCS.items() if filename == name)
        return url_for('tutorial_reference', slug=slug)
    if name == 'README.md':
        return url_for('tutorial_index')
    if '/' in name or not name.endswith('.md') or not SLUG.fullmatch(name[:-3]):
        return None
    if parsed.fragment and not ANCHOR.fullmatch(parsed.fragment):
        return None
    return url_for('tutorial_page', slug=name[:-3], _anchor=parsed.fragment or None)


class TutorialHTML(HTMLParser):
    """教程源也只允许静态排版、稳定锚点和经检查的链接。"""
    TAGS = {'h1','h2','h3','h4','h5','h6','p','ul','ol','li','strong','em','code','pre','blockquote',
            'table','thead','tbody','tr','th','td','hr','br','a','img',
            'div','span','figure','figcaption','kbd'}
    VOID = {'hr','br','img'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.suppressed = []

    def handle_starttag(self, tag, attrs):
        if tag in {'script','style','iframe','object'}:
            self.suppressed.append(tag)
            return
        if self.suppressed or tag not in self.TAGS:
            return
        values = dict(attrs)
        safe = []
        if tag in {'div', 'p', 'span'}:
            allowed = {'tutorial-callout', 'tutorial-callout--note', 'tutorial-callout--tip',
                       'tutorial-callout--warning', 'tutorial-summary', 'tutorial-callout-title',
                       'tutorial-callout-icon', 'tutorial-table-wrapper'}
            classes = [name for name in values.get('class', '').split() if name in allowed]
            if classes:
                safe.append(('class', ' '.join(classes)))
            if values.get('role') == 'note':
                safe.append(('role', 'note'))
            if values.get('aria-hidden') == 'true':
                safe.append(('aria-hidden', 'true'))
        if tag == 'a':
            if values.get('id') and ANCHOR.fullmatch(values['id']):
                safe.append(('id', values['id']))
            if values.get('href'):
                address = _local_link(values['href'])
                if address:
                    safe.append(('href', address))
                    if urlsplit(address).scheme:
                        safe.extend([('target','_blank'),('rel','noopener noreferrer')])
        elif tag == 'img':
            address = _local_link(values.get('src', ''), image=True)
            if not address:
                return
            safe.extend([('src', address), ('alt', values.get('alt', ''))])
            # 预留 PNG 的真实比例，防止浏览器已定位小节后被上方图片撑开。
            picture = TUTORIAL_ROOT / 'images' / Path(unquote(urlsplit(values.get('src', '')).path)).name
            if picture.is_file() and not picture.is_symlink() and picture.suffix.lower() == '.png':
                with picture.open('rb') as stream:
                    header = stream.read(24)
                if len(header) == 24 and header[:8] == b'\x89PNG\r\n\x1a\n' and header[12:16] == b'IHDR':
                    width, height = struct.unpack('>II', header[16:24])
                    if 0 < width <= 100000 and 0 < height <= 100000:
                        safe.extend([('width', str(width)), ('height', str(height))])
        elif tag == 'ol' and re.fullmatch(r'\d{1,6}', values.get('start', '')):
            safe.append(('start', values['start']))
        self.output.append('<' + tag + ''.join(f' {key}="{escape(value, quote=True)}"' for key, value in safe) + '>')

    def handle_endtag(self, tag):
        if self.suppressed:
            if tag == self.suppressed[-1]:
                self.suppressed.pop()
            return
        if tag in self.TAGS and tag not in self.VOID:
            self.output.append('</' + tag + '>')

    def handle_data(self, data):
        if not self.suppressed:
            self.output.append(escape(data))


class TutorialComponents(Treeprocessor):
    """Enhance semantic Markdown after parsing; no source HTML is trusted."""
    def run(self, root):
        for quote in list(root.iter('blockquote')):
            if not len(quote) or quote[0].tag != 'p':
                continue
            paragraph = quote[0]
            match = re.match(r'^\[!(NOTE|TIP|WARNING)\]\s*', paragraph.text or '')
            if not match:
                continue
            kind = match[1].lower()
            paragraph.text = (paragraph.text or '')[match.end():]
            summary = (paragraph.text or '').startswith('这篇做完')
            quote.tag = 'div'
            quote.set('class', 'tutorial-callout tutorial-callout--' + kind + (' tutorial-summary' if summary else ''))
            quote.set('role', 'note')
            title = ET.Element('p', {'class': 'tutorial-callout-title'})
            icon = ET.SubElement(title, 'span', {'class': 'tutorial-callout-icon', 'aria-hidden': 'true'})
            icon.text = {'note': 'ⓘ', 'tip': '◇', 'warning': '⚠'}[kind]
            icon.tail = ' ' + ('这篇能帮你做什么' if summary else {'note': '提示', 'tip': '隐私说明', 'warning': '注意'}[kind])
            quote.insert(0, title)
        for parent in list(root.iter()):
            for index, child in enumerate(list(parent)):
                if child.tag == 'table':
                    wrapper = ET.Element('div', {'class': 'tutorial-table-wrapper'})
                    parent.remove(child)
                    parent.insert(index, wrapper)
                    wrapper.append(child)
        # Figure captions use the author's existing alt text and preserve image order.
        for parent in list(root.iter()):
            for child in list(parent):
                if child.tag == 'p' and len(child) == 1 and child[0].tag == 'img' and not (child.text or '').strip() and not (child[0].tail or '').strip():
                    child.tag = 'figure'
                    image = child[0]
                    if image.get('alt'):
                        ET.SubElement(child, 'figcaption').text = image.get('alt')


class TutorialExtension(Extension):
    def extendMarkdown(self, md):
        md.treeprocessors.register(TutorialComponents(md), 'tutorial_components', 5)


def render_tutorial(source):
    # Old sources use GitHub's three-space list indent; Python Markdown requires four.
    lines = []
    fence = None
    for line in source.splitlines(keepends=True):
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            if fence is None:
                fence = marker[1][0]
            elif marker[1][0] == fence:
                fence = None
            lines.append(line)
        else:
            lines.append(re.sub(r'^   (?=\S)', '    ', line) if fence is None else line)
    source = ''.join(lines)
    cleaner = TutorialHTML()
    cleaner.feed(markdown.markdown(source, extensions=['tables', 'fenced_code', 'sane_lists', TutorialExtension()]))
    cleaner.close()
    return Markup(''.join(cleaner.output))


def register_tutorial_routes(application):
    application.jinja_env.globals['tutorial_url'] = tutorial_url

    def require_login():
        if not getattr(g, 'user', None):
            return redirect(url_for('login'), code=303)
        return None

    @application.get('/tutorials')
    def tutorial_index():
        response = require_login()
        if response is not None:
            return response
        pages = []
        for path in sorted(TUTORIAL_ROOT.glob('*.md')):
            if path.stem == 'README' or path.is_symlink():
                continue
            title = next((line[2:] for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('# ')), path.stem)
            pages.append({'slug': path.stem, 'title': title})
        return render_template('tutorial_index.html', pages=pages)

    @application.get('/tutorials/<slug>')
    def tutorial_page(slug):
        response = require_login()
        if response is not None:
            return response
        if not SLUG.fullmatch(slug) or slug == 'README':
            abort(404)
        path = TUTORIAL_ROOT / (slug + '.md')
        if not path.is_file() or path.is_symlink():
            abort(404)
        return render_template('tutorial_page.html', tutorial_content=render_tutorial(path.read_text(encoding='utf-8')))

    @application.get('/tutorials/reference/<slug>')
    def tutorial_reference(slug):
        response = require_login()
        if response is not None:
            return response
        filename = REFERENCE_DOCS.get(slug)
        if filename is None:
            abort(404)
        path = ROOT / 'docs' / filename
        if not path.is_file() or path.is_symlink():
            abort(404)
        return render_template('tutorial_page.html', tutorial_content=render_tutorial(path.read_text(encoding='utf-8')))

    @application.get('/tutorials/images/<path:filename>')
    def tutorial_image(filename):
        response = require_login()
        if response is not None:
            return response
        if Path(filename).name != filename or Path(filename).suffix.lower() not in {'.png','.jpg','.jpeg','.webp','.gif'}:
            abort(404)
        path = TUTORIAL_ROOT / 'images' / filename
        if path.is_symlink() or not path.is_file():
            abort(404)
        return send_file(path, conditional=True)
