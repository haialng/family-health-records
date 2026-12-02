"""教程测试仅用虚构临时配置，不联网、不读取真实档案。"""
import json
import re
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

import pytest
from flask import Flask, g
from jinja2 import DictLoader

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tutorials


@pytest.fixture
def tutorial_app(tmp_path):
    database = tmp_path / 'fictional.sqlite3'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE settings (key TEXT PRIMARY KEY,value TEXT)')
    application = Flask(__name__)
    application.config.update(TESTING=True, SECRET_KEY='fictional-tutorial-session', DB_PATH=database)
    application.jinja_loader = DictLoader({
        'tutorial_page.html': '这是随应用附带的教程，可能比网站上的旧 {{ tutorial_content }}',
        'tutorial_index.html': '{% for page in pages %}{{ page.title }}{% endfor %}',
    })

    @application.before_request
    def fictional_identity():
        from flask import request
        g.user = {'admin': False} if request.headers.get('X-Fictional-Login') == '1' else None

    @application.get('/login')
    def login():
        return '虚构登录'

    tutorials.register_tutorial_routes(application)
    return application


def test_all_link_targets_have_unique_explicit_anchors():
    assert len(tutorials.load_links()) >= 39
    assert tutorials.check_links() == []


def test_checker_rejects_missing_or_duplicate_anchor(tmp_path):
    (tmp_path/'links.json').write_text(json.dumps({'sample':'sample#stable-anchor'}))
    (tmp_path/'sample.md').write_text('# 没有显式锚点')
    assert '缺失或重复' in tutorials.check_links(tmp_path)[0]
    (tmp_path/'sample.md').write_text('<a id="stable-anchor"></a>\n<a id="stable-anchor"></a>\n# 重复')
    assert '缺失或重复' in tutorials.check_links(tmp_path)[0]


@pytest.mark.parametrize('target',['../outside#anchor','sample#中文','sample#two#anchors','sample'])
def test_checker_rejects_unsafe_link_table(tmp_path,target):
    (tmp_path/'links.json').write_text(json.dumps({'sample':target}))
    with pytest.raises(ValueError):
        tutorials.load_links(tmp_path)


def test_online_empty_and_offline_preference(tutorial_app):
    with tutorial_app.test_request_context():
        with patch('desktop_runtime.brand',return_value={'tutorial_base_url':'','version':'0.3.3'}):
            assert tutorials.tutorial_url('outside.cloudflare_token') == '/tutorials/08-phone-outside#api-token'
        with patch('desktop_runtime.brand',return_value={'tutorial_base_url':'https://tutorial.example/guide/','version':'0.3.3'}):
            assert tutorials.tutorial_url('outside.cloudflare_token') == 'https://tutorial.example/guide/08-phone-outside?v=0.3.3#api-token'
            assert tutorials.tutorial_url('outside.cloudflare_token',offline=True) == '/tutorials/08-phone-outside#api-token'
            with sqlite3.connect(tutorial_app.config['DB_PATH']) as db:
                db.execute("INSERT INTO settings VALUES ('tutorial_offline_only','1')")
            assert tutorials.tutorial_url('outside.cloudflare_token') == '/tutorials/08-phone-outside#api-token'


@pytest.mark.parametrize('base',['javascript:alert(1)','http://tutorial.example','https://name:secret@[::1]','https://tutorial.example?v=1','https://tutorial.example/#bad','https://tutorial.example/has space'])
def test_invalid_website_config_uses_offline(tutorial_app,base):
    with tutorial_app.test_request_context(),patch('desktop_runtime.brand',return_value={'tutorial_base_url':base}):
        assert tutorials.tutorial_url('ai.codex') == '/tutorials/05-ai#codex'


@pytest.mark.parametrize('path',['/tutorials','/tutorials/05-ai','/tutorials/images/ai-settings.png'])
def test_tutorial_and_image_require_login(tutorial_app,path):
    response=tutorial_app.test_client().get(path)
    assert response.status_code == 303
    assert response.location.endswith('/login')


def test_rendered_markdown_preserves_anchor_table_and_local_images(tutorial_app):
    response=tutorial_app.test_client().get('/tutorials/05-ai',headers={'X-Fictional-Login':'1'})
    text=response.get_data(as_text=True)
    assert response.status_code == 200
    assert '这是随应用附带的教程，可能比网站上的旧' in text
    assert '<a id="codex"></a>' in text
    assert '<table>' in text
    assert 'src="/tutorials/images/ai-settings.png"' in text
    assert '<h2>Codex' in text


def test_logged_in_family_can_read_images_and_index(tutorial_app):
    client=tutorial_app.test_client()
    headers={'X-Fictional-Login':'1'}
    response=client.get('/tutorials/images/ai-settings.png',headers=headers)
    assert response.status_code == 200
    assert response.data.startswith(b'\x89PNG')
    assert '设置中心' in client.get('/tutorials',headers=headers).get_data(as_text=True)


@pytest.mark.parametrize('path',['/tutorials/not-present','/tutorials/images/../links.json','/tutorials/images/%2e%2e%2flinks.json','/tutorials/images/ai-settings.png/extra','/tutorials/images/links.json'])
def test_paths_cannot_escape_tutorial_assets(tutorial_app,path):
    assert tutorial_app.test_client().get(path,headers={'X-Fictional-Login':'1'}).status_code == 404


def test_untrusted_html_and_remote_images_are_not_executable(tutorial_app):
    with tutorial_app.test_request_context():
        result=str(tutorials.render_tutorial('''<script>alert('bad')</script>
<a href="javascript:alert(1)" onclick="bad()">危险</a>
<img src="https://outside.example/pixel.png" onerror="bad()">
<a id="stable-anchor"></a>
[下一篇](06-backup-restore.md#restore)
![本地](images/ai-settings.png)
<iframe src="https://outside.example"></iframe>
'''))
    assert '<script' not in result and 'alert(' not in result
    assert 'javascript:' not in result and 'onclick' not in result and 'onerror' not in result
    assert '<iframe' not in result and 'outside.example' not in result
    assert '<a id="stable-anchor"></a>' in result
    assert 'href="/tutorials/06-backup-restore#restore"' in result
    assert 'src="/tutorials/images/ai-settings.png"' in result


def test_every_template_tutorial_key_is_declared():
    import re
    keys=tutorials.load_links()
    for path in (tutorials.ROOT/'templates').glob('*.html'):
        for key in re.findall(r"tutorial_url\(\s*['\"]([^'\"]+)['\"]\s*(?:\)|,)", path.read_text()):
            assert key in keys, f'{path.name}：未声明教程键 {key}'


def test_local_png_reserves_actual_dimensions(tutorial_app):
    import struct
    path=tutorials.TUTORIAL_ROOT/'images/ai-settings.png'
    width,height=struct.unpack('>II',path.read_bytes()[16:24])
    with tutorial_app.test_request_context():
        result=str(tutorials.render_tutorial('![虚构界面](images/ai-settings.png)'))
    assert f'width="{width}"' in result and f'height="{height}"' in result
    assert 'loading="lazy"' not in result


def test_known_reference_docs_are_authenticated_and_unknown_paths_refused(tutorial_app):
    client=tutorial_app.test_client()
    assert client.get('/tutorials/reference/packaging').status_code == 303
    response=client.get('/tutorials/reference/packaging',headers={'X-Fictional-Login':'1'})
    assert response.status_code == 200 and '打包与安装维护' in response.get_data(as_text=True)
    assert client.get('/tutorials/reference/not-allowed',headers={'X-Fictional-Login':'1'}).status_code == 404
    with tutorial_app.test_request_context():
        result=str(tutorials.render_tutorial('[打包说明](../PACKAGING.md) [越界](../../app.py)'))
    assert 'href="/tutorials/reference/packaging"' in result
    assert '../../app.py' not in result


@pytest.mark.parametrize('marker,title', [('NOTE','提示'),('TIP','隐私说明'),('WARNING','注意')])
def test_github_callout_markers_render_with_semantic_local_components(tutorial_app, marker, title):
    with tutorial_app.test_request_context():
        result = str(tutorials.render_tutorial(f'> [!{marker}]\n> 保留这句原文，**需要核对**。'))
    assert f'tutorial-callout--{marker.lower()}' in result
    assert 'role="note"' in result
    assert title in result
    assert f'[!{marker}]' not in result
    assert '<strong>需要核对</strong>' in result


def test_summary_and_step_image_preserve_structure_and_existing_caption(tutorial_app):
    source = '''> [!NOTE]
> 这篇做完：完成虚构设置，约 5 分钟。

1. 先做设置。

   ![虚构截图的原说明](images/ai-settings.png)

   看到设置已保存。

2. 继续核对。
'''
    with tutorial_app.test_request_context():
        result = str(tutorials.render_tutorial(source))
    assert 'tutorial-summary' in result
    assert '这篇能帮你做什么' in result
    assert '<figure><img' in result
    assert '<figcaption>虚构截图的原说明</figcaption>' in result
    assert result.count('<ol>') == 1
    assert result.index('<li>') < result.index('<figure>') < result.index('看到设置已保存') < result.index('</li>')


def test_kbd_allowed_but_untrusted_component_attributes_are_removed(tutorial_app):
    with tutorial_app.test_request_context():
        result = str(tutorials.render_tutorial('<kbd onclick="bad()">⌘</kbd>\n<div class="hostile" style="color:red" onclick="bad()">原文</div>'))
    assert '<kbd>⌘</kbd>' in result
    assert 'onclick' not in result and 'style=' not in result and 'class="hostile"' not in result


def test_legacy_list_indentation_does_not_rewrite_fenced_code(tutorial_app):
    with tutorial_app.test_request_context():
        result = str(tutorials.render_tutorial('```text\n   preserve these three spaces\n```'))
    assert '   preserve these three spaces' in result
    assert '    preserve these three spaces' not in result


def test_all_published_callouts_have_no_visible_raw_markers(tutorial_app):
    # Adjacent Markdown blockquotes need an explicit boundary in GitHub too.
    for page in tutorials.TUTORIAL_ROOT.glob('[0-9]*.md'):
        with tutorial_app.test_request_context():
            rendered = str(tutorials.render_tutorial(page.read_text(encoding='utf-8')))
        assert not re.search(r'\[!(NOTE|TIP|WARNING)\]', rendered), page.name
    with tutorial_app.test_request_context():
        rendered = str(tutorials.render_tutorial((tutorials.TUTORIAL_ROOT/'03-phone-at-home.md').read_text()))
    assert rendered.count('class="tutorial-callout ') == 3
    assert rendered.index('tutorial-summary') < rendered.index('tutorial-callout--tip')
