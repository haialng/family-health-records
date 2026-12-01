"""官方归档校验、受限解包和第三方声明测试。"""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cloudflared_packaging', ROOT/'packaging/cloudflared.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def test_download_requires_matching_sha_before_install(tmp_path):
    target = tmp_path/'archive.tgz'
    def download(*args):
        Path(args[-1]).write_bytes(b'wrong archive')
    with pytest.raises(ValueError, match='SHA-256'):
        builder.checked_download('https://example.invalid/archive', target, '0'*64, download)
    assert not target.exists()
    assert not list(tmp_path.glob('*.download'))


def test_existing_cache_is_revalidated_without_network(tmp_path):
    target = tmp_path/'archive.tgz'
    target.write_bytes(b'changed cache')
    def unexpected(*args):
        pytest.fail('缓存存在时不应下载')
    with pytest.raises(ValueError, match='缓存 SHA-256'):
        builder.checked_download('https://example.invalid/archive', target, '0'*64, unexpected)


@pytest.mark.parametrize('kind', ['traversal', 'symlink', 'extra'])
def test_only_one_expected_regular_binary_may_be_extracted(tmp_path, kind):
    archive = tmp_path/'archive.tgz'
    with tarfile.open(archive, 'w:gz') as tar:
        member = tarfile.TarInfo('../outside' if kind == 'traversal' else 'cloudflared')
        member.size = 4
        if kind == 'symlink':
            member.type = tarfile.SYMTYPE
            member.linkname = '../outside'
        tar.addfile(member, None if kind == 'symlink' else io.BytesIO(b'test'))
        if kind == 'extra':
            tar.addfile(tarfile.TarInfo('extra'))
    with pytest.raises(ValueError, match='结构'):
        builder.extract_binary(archive, tmp_path/'binary')
    assert not (tmp_path/'binary').exists()
    assert not (tmp_path/'outside').exists()


def test_prepare_validates_both_archives_and_copies_official_license(tmp_path, monkeypatch):
    config = json.loads((ROOT/'packaging/cloudflared.json').read_text())
    stage = tmp_path/'cache'/('cloudflared-' + config['version'])
    stage.mkdir(parents=True)
    for arch in ('arm64', 'x86_64'):
        archive = stage/config[arch]['asset']
        with tarfile.open(archive, 'w:gz') as tar:
            item = tarfile.TarInfo('cloudflared')
            item.size = len(arch)
            tar.addfile(item, io.BytesIO(arch.encode()))
        config[arch]['sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
    license_path = stage/'LICENSE'
    license_path.write_text('虚构许可证测试正文')
    config['license_sha256'] = hashlib.sha256(license_path.read_bytes()).hexdigest()
    config_path = tmp_path/'config.json'
    config_path.write_text(json.dumps(config))
    calls = []
    def runner(*args):
        calls.append(tuple(map(str, args)))
        if '-create' in args:
            Path(args[-1]).write_bytes(b'virtual universal')
        assert args[0] != '/usr/bin/curl', '完整缓存不应联网'
    real_prepare = builder.prepare
    monkeypatch.setattr(builder, 'prepare', lambda cache, runner: real_prepare(cache, runner, config_path))
    resources = tmp_path/'Resources'; resources.mkdir()
    result = builder.install(resources, tmp_path/'cache', runner)
    assert result == resources/'bin/cloudflared'
    assert result.read_bytes() == b'virtual universal'
    assert result.stat().st_mode & 0o111
    assert (resources/'licenses/cloudflared-LICENSE').read_text() == '虚构许可证测试正文'
    notice = (resources/'THIRD_PARTY_NOTICES.md').read_text()
    assert 'Apache-2.0' in notice and config['release_url'] in notice
    assert len([call for call in calls if '-verify_arch' in call]) == 4
    assert any('--sign' in call for call in calls)
