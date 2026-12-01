"""构建时核对独立安装脚本与品牌配置，防止发布地址漂移。"""
import json
from pathlib import Path
import re
from urllib.parse import unquote


DEFAULTS = {
    'repository_url': 'DEFAULT_REPOSITORY_URL',
    'release_zip_url': 'DEFAULT_RELEASE_ZIP_URL',
    'release_sha256_url': 'DEFAULT_RELEASE_SHA256_URL',
    'bundle_id': 'DEFAULT_BUNDLE_ID',
}


def validate(root=None):
    root = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    brand = json.loads((root/'packaging/brand.json').read_text())
    script = (root/'install.sh').read_text()
    for key, variable in DEFAULTS.items():
        values = re.findall(r"^" + variable + r"='([^'\n]+)'$", script, re.MULTILINE)
        if values != [brand.get(key)]:
            raise ValueError('安装脚本默认值与品牌配置不一致：' + key)
    prefix = brand['repository_url'] + '/releases/latest/download/'
    zip_url = brand['release_zip_url']
    if not zip_url.startswith(prefix) or unquote(zip_url[len(prefix):]) != brand.get('release_zip_name', brand['app_name']+'.zip'):
        raise ValueError('安装包地址必须指向本仓库 latest 的固定 ZIP 文件名。')
    if brand['release_sha256_url'] != zip_url + '.sha256':
        raise ValueError('SHA-256 地址必须指向同一发布包的 .zip.sha256 文件。')
    return {key: brand[key] for key in DEFAULTS}


if __name__ == '__main__':
    validate()
    print('独立安装脚本与品牌配置一致。')
