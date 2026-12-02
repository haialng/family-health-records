"""Build an offline, two-architecture macOS app. All downloads are build-time only."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tarfile
import urllib.request
import cloudflared as bundled_cloudflared
from installer_defaults import validate as validate_installer_defaults

ROOT = Path(__file__).resolve().parent.parent
BRAND = json.loads((ROOT / 'packaging/brand.json').read_text())
RUNTIME = json.loads((ROOT / 'packaging/python-runtime.json').read_text())
CACHE = ROOT / '.build/packaging'
DIST = ROOT / 'dist'

def run(*args):
    print('+', ' '.join(map(str,args)), flush=True)
    subprocess.run(list(map(str,args)), check=True)

def main():
    validate_installer_defaults(ROOT)
    CACHE.mkdir(parents=True, exist_ok=True)
    build_lock=(CACHE/'build.lock').open('a+')
    try: fcntl.flock(build_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: raise RuntimeError('已有打包任务在运行，请等待完成。')
    DIST.mkdir(exist_ok=True)
    bundle = DIST / (BRAND['app_name'] + '.app')
    if bundle.exists(): shutil.rmtree(bundle)
    resources = bundle / 'Contents/Resources'
    macos = bundle / 'Contents/MacOS'
    macos.mkdir(parents=True)
    resources.mkdir()
    for arch in ('arm64','x86_64'):
        details = RUNTIME[arch]
        name = f"cpython-{RUNTIME['version']}+{RUNTIME['release']}-{details['target']}-apple-darwin-install_only_stripped.tar.gz"
        archive = CACHE / name
        if not archive.exists():
            print('下载独立 Python:', arch, flush=True)
            url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{RUNTIME['release']}/{name}"
            run('/usr/bin/curl','--fail','--location','--proto','=https','--retry','2',url,'-o',archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != details['sha256']:
            raise ValueError('独立 Python SHA-256 校验失败；请删除缓存后重试')
        target = resources / ('python-' + arch)
        stage = CACHE / ('extract-' + arch)
        if stage.exists(): shutil.rmtree(stage)
        stage.mkdir()
        with tarfile.open(archive) as tar:
            # Archive bytes are pinned to upstream SHA-256 before extraction (Python 3.10 compatible).
            for member in tar.getmembers():
                if member.name.startswith('/') or '..' in Path(member.name).parts:
                    raise ValueError('Python archive contains unsafe paths')
            tar.extractall(stage)
        shutil.move(str(stage/'python'), target)
        shutil.rmtree(stage)
        # Download target wheels using developer Python, so Intel does not require Rosetta at build time.
        run(os.environ.get('BUILD_PYTHON', str(ROOT/'.venv/bin/python')), '-m','pip','install',
            '--only-binary=:all:', '--platform', f'macosx_11_0_{arch}', '--implementation','cp',
            '--python-version','3.13', '--abi','cp313', '--target', target/'lib/python3.13/site-packages',
            '-r',ROOT/'requirements.txt', '--upgrade')
        entrypoints=target/'lib/python3.13/site-packages/bin'
        if entrypoints.exists(): shutil.rmtree(entrypoints)
        for path in list(target.rglob('__pycache__')):
            shutil.rmtree(path)
        # Strip build-only entry points with absolute upstream shebangs; python3 is a relative link.
        for path in (target/'bin').iterdir():
            if path.name not in {'python3','python3.13'}:
                if path.is_dir(): shutil.rmtree(path)
                else: path.unlink()
    app = resources/'app'
    app.mkdir()
    for source in ROOT.glob('*.py'):
        if not source.name.startswith('test_'): shutil.copy2(source,app/source.name)
    for name in ('templates','static','ai_providers','docs'):
        shutil.copytree(ROOT/name,app/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    (app/'packaging').mkdir()
    shutil.copy2(ROOT/'packaging/brand.json', app/'packaging/brand.json')
    shutil.copy2(ROOT/'packaging/brand.json', resources/'brand.json')
    # Generated, reviewed SVG assets are committed; building never needs a browser.
    shutil.copy2(ROOT/'packaging/icons/AppIcon.icns', resources/'AppIcon.icns')
    (app/'.build').mkdir()
    for source,name in ((ROOT/'ocr.swift','health-ocr'),(ROOT/'packaging/Launcher.swift','FamilyHealthLauncher')):
        slices=[]
        for arch in ('arm64','x86_64'):
            output=CACHE/(name+'-'+arch)
            run('xcrun','swiftc','-O','-target',arch+'-apple-macosx13.0',source,'-o',output)
            slices.append(output)
        output = app/'.build'/name if name=='health-ocr' else macos/name
        run('lipo','-create',*slices,'-output',output)
    info = {'CFBundleName':BRAND['app_name'],'CFBundleDisplayName':BRAND['app_name'],
            'CFBundleIdentifier':BRAND['bundle_id'],'CFBundleExecutable':'FamilyHealthLauncher',
            'CFBundlePackageType':'APPL','CFBundleShortVersionString':BRAND['version'],
            'CFBundleVersion':BRAND['version'],'LSMinimumSystemVersion':'13.0',
            'CFBundleIconFile':'AppIcon.icns',
            'NSHighResolutionCapable':True,'NSLocalNetworkUsageDescription':'开启家里手机访问后，在同一 Wi-Fi 中提供档案配对和登录页面。','NSAppleEventsUsageDescription':'在默认浏览器中打开本机档案页面。'}
    (bundle/'Contents/Info.plist').write_bytes(plistlib.dumps(info))
    shutil.copy2(ROOT/'LICENSE', resources/'LICENSE')
    bundled_cloudflared.install(resources, CACHE, run)
    # Nested code first; outer signature last. Runtime has two thin trees, selected by launcher.
    for path in resources.rglob('*'):
        if path.is_file() and not path.is_symlink():
            with path.open('rb') as stream: magic=stream.read(4)
            if magic in (b'\xcf\xfa\xed\xfe',b'\xfe\xed\xfa\xcf',b'\xca\xfe\xba\xbe'):
                relative=path.relative_to(resources)
                if path.name=='python3.13' and path.parent.name=='bin':
                    runtime_arch=relative.parts[0].removeprefix('python-')
                    run('codesign','--force','--sign','-','--identifier',BRAND['bundle_id']+'.python.'+runtime_arch,path)
                elif path.name=='health-ocr':
                    run('codesign','--force','--sign','-','--identifier',BRAND['bundle_id']+'.ocr',path)
                else:
                    run('codesign','--force','--sign','-',path)
    run('codesign','--force','--sign','-',macos/'FamilyHealthLauncher')
    run('codesign','--force','--sign','-',bundle)
    run('codesign','--verify','--deep','--strict',bundle)
    zip_path = DIST/(BRAND['app_name']+'.zip')
    if zip_path.exists(): zip_path.unlink()
    run('ditto','-c','-k','--sequesterRsrc','--keepParent',bundle,zip_path)
    (Path(str(zip_path)+'.sha256')).write_text(hashlib.sha256(zip_path.read_bytes()).hexdigest()+'  '+zip_path.name+'\n')
    dmg_path=DIST/(BRAND['app_name']+'.dmg')
    if dmg_path.exists(): dmg_path.unlink()
    dmg_stage=CACHE/'dmg'
    if dmg_stage.exists(): shutil.rmtree(dmg_stage)
    dmg_stage.mkdir()
    run('ditto',bundle,dmg_stage/bundle.name)
    (dmg_stage/'Applications').symlink_to('/Applications')
    shutil.copy2(ROOT/'packaging/icons/AppIcon.icns', dmg_stage/'.VolumeIcon.icns')
    # hdiutil does not preserve the source folder's custom-icon flag on the volume
    # root. Set it on a private writable image before converting to read-only.
    writable_dmg=CACHE/'volume-icon-staging.dmg'
    run('hdiutil','create','-volname',BRAND['app_name'],'-srcfolder',dmg_stage,'-ov','-format','UDRW',writable_dmg)
    attached=subprocess.run(['hdiutil','attach','-nobrowse','-plist',str(writable_dmg)],
                            capture_output=True,check=True)
    mount=next(item['mount-point'] for item in plistlib.loads(attached.stdout)['system-entities'] if 'mount-point' in item)
    try:
        run('xcrun','SetFile','-a','C',mount)
    finally:
        run('hdiutil','detach',mount)
    run('hdiutil','convert',writable_dmg,'-format','UDZO','-o',dmg_path)
    writable_dmg.unlink()
    manifest={p.name:{'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in (zip_path,dmg_path)}
    entries={str(p.relative_to(bundle)):{'kind':'symlink','target':os.readlink(p)} if p.is_symlink() else {'kind':'file','sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(bundle.rglob('*')) if p.is_symlink() or p.is_file()}
    manifest[bundle.name]={'bytes':sum(p.stat().st_size for p in bundle.rglob('*') if p.is_file() and not p.is_symlink()),'sha256':hashlib.sha256(json.dumps(entries,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest(),'sha256_method':'canonical file SHA-256 and symlink-target manifest'}
    (DIST/'artifacts.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(manifest,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
