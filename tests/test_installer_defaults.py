"""独立脚本发布地址一致性，以及无界面启动的隔离约束。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('installer_defaults', ROOT/'packaging/installer_defaults.py')
defaults = importlib.util.module_from_spec(spec)
spec.loader.exec_module(defaults)


def test_published_installer_defaults_match_brand():
    config = json.loads((ROOT/'packaging/brand.json').read_text())
    assert config['release_zip_name'] == 'family-health-records-macos.zip'
    assert defaults.validate(ROOT)['release_zip_url'].endswith('/'+config['release_zip_name'])
    assert defaults.validate(ROOT)['release_sha256_url'].endswith('.zip.sha256')


@pytest.mark.parametrize('key', list(defaults.DEFAULTS))
def test_build_validation_rejects_changed_brand(tmp_path, key):
    (tmp_path/'packaging').mkdir()
    brand = json.loads((ROOT/'packaging/brand.json').read_text())
    brand[key] += '.changed'
    (tmp_path/'packaging/brand.json').write_text(json.dumps(brand))
    (tmp_path/'install.sh').write_bytes((ROOT/'install.sh').read_bytes())
    with pytest.raises(ValueError, match='不一致'):
        defaults.validate(tmp_path)


def test_background_install_requires_explicit_data_directory(tmp_path):
    env = {**os.environ, 'INSTALL_BACKGROUND': '1', 'FAMILY_HEALTH_DATA_DIR': '',
           'INSTALL_ROOT': str(tmp_path/'Applications')}
    result = subprocess.run(['bash'], input=(ROOT/'install.sh').read_text(),
                            cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert 'background 模式必须明确指定' in result.stderr
    assert not (tmp_path/'Applications').exists()
