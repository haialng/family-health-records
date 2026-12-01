"""仅构建时下载官方 cloudflared；不探测系统安装或用户隧道目录。"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

CONFIG = Path(__file__).with_name('cloudflared.json')


def run(*args):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), check=True)


def checked_download(url, target, expected, runner=run):
    """每次检查缓存摘要；未校验的网络字节不能进入分发包。"""
    target = Path(target)
    if not target.exists():
        temporary = target.with_name(target.name + '.download')
        try:
            runner('/usr/bin/curl', '--fail', '--location', '--proto', '=https',
                   '--proto-redir', '=https', '--retry', '2', url, '-o', temporary)
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != expected:
                raise ValueError('cloudflared 官方下载 SHA-256 校验失败。')
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    if not target.is_file() or target.is_symlink() or hashlib.sha256(target.read_bytes()).hexdigest() != expected:
        raise ValueError('cloudflared 缓存 SHA-256 校验失败；请删除对应缓存后重试。')
    return target


def extract_binary(archive, target):
    """只取固定名称的普通文件，不展开其他条目或跟随链接。"""
    with tarfile.open(archive, 'r:gz') as tar:
        members = tar.getmembers()
        if len(members) != 1 or members[0].name != 'cloudflared' or not members[0].isfile():
            raise ValueError('cloudflared 官方归档结构不符合预期，已拒绝解压。')
        source = tar.extractfile(members[0])
        with source, Path(target).open('wb') as destination:
            shutil.copyfileobj(source, destination)
    Path(target).chmod(0o755)


def prepare(cache, runner=run, config_path=CONFIG):
    config = json.loads(Path(config_path).read_text())
    stage = Path(cache) / ('cloudflared-' + config['version'])
    stage.mkdir(parents=True, exist_ok=True)
    slices = []
    for arch in ('arm64', 'x86_64'):
        details = config[arch]
        url = f"https://github.com/cloudflare/cloudflared/releases/download/{config['version']}/{details['asset']}"
        archive = checked_download(url, stage/details['asset'], details['sha256'], runner)
        binary = stage/('cloudflared-' + arch)
        extract_binary(archive, binary)
        runner('/usr/bin/lipo', '-verify_arch', arch, binary)
        slices.append(binary)
    binary = stage/'cloudflared-universal'
    runner('/usr/bin/lipo', '-create', *slices, '-output', binary)
    binary.chmod(0o755)
    for arch in ('arm64', 'x86_64'):
        runner('/usr/bin/lipo', '-verify_arch', arch, binary)
    runner('/usr/bin/codesign', '--force', '--sign', '-', binary)
    runner('/usr/bin/codesign', '--verify', '--strict', binary)
    license_path = checked_download(config['license_url'], stage/'LICENSE', config['license_sha256'], runner)
    return binary, license_path, config


def install(resources, cache, runner=run):
    binary, license_path, config = prepare(cache, runner)
    resources = Path(resources)
    (resources/'bin').mkdir(exist_ok=True)
    shutil.copy2(binary, resources/'bin/cloudflared')
    (resources/'licenses').mkdir(exist_ok=True)
    shutil.copy2(license_path, resources/'licenses/cloudflared-LICENSE')
    (resources/'cloudflared-source.json').write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n')
    (resources/'THIRD_PARTY_NOTICES.md').write_text(
        '# 第三方软件声明\n\n'
        f"本应用内置 Cloudflare cloudflared {config['version']}。\n\n"
        '版权归 Cloudflare, Inc. 及其贡献者所有；许可证为 Apache-2.0。'
        '完整许可证见 licenses/cloudflared-LICENSE。\n\n'
        f"来源：{config['release_url']}\n\n"
        f"官方 SHA-256 来源：{config['checksum_source']} 的 assets[].digest。\n\n"
        '构建时对 darwin arm64、amd64 官方归档逐一校验固定 SHA-256，'
        '再用 lipo 合成双架构可执行文件并做 ad-hoc 签名。'
        '本应用只运行包内版本，不调用用户已安装的 cloudflared。\n', encoding='utf-8')
    return resources/'bin/cloudflared'
