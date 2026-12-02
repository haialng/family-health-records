"""Open the official CLI's manual login in Terminal after a local admin click.

The generated launcher contains only public executable/configuration paths. It
never contains keys, reads credentials, or submits a login action for the user.
"""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


def open_terminal(prepared, directory):
    if sys.platform != 'darwin':
        raise ValueError('此登录按钮需要 macOS 终端；请按教程在专用目录中手动登录。')
    directory = Path(directory).absolute()
    if any(p.is_symlink() for p in (directory, *directory.parents)):
        raise ValueError('登录启动目录不能是符号链接。')
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    env = prepared['env']
    allowed = {'HOME', 'CODEBUDDY_CONFIG_DIR', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR',
               'CODEBUDDY_INTERNET_ENVIRONMENT', 'CODEBUDDY_DISABLE_PARENT_MEMORY',
               'CODEBUDDY_API_KEY_HELPER_DISABLED', 'CODEBUDDY_DISABLE_CUSTOM_MODELS_FILE',
               'CODEBUDDY_DISABLE_PLUGIN_INSTALLS', 'CODEBUDDY_SKIP_BUILTIN_MARKETPLACE'}
    if set(env) - allowed or not prepared.get('argv'):
        raise ValueError('登录环境包含不允许的配置。')
    command = ['/usr/bin/env', '-i', *(f'{k}={v}' for k,v in sorted(env.items())), *prepared['argv']]
    script = '#!/bin/sh\n' + 'cd ' + shlex.quote(str(prepared['cwd'])) + ' || exit 1\n'
    script += "printf '%s\\n' '先退出 WorkBuddy 桌面版。终端询问是否信任文件夹时选第 1 项，再输入 /login 并自行完成浏览器登录。终端里看到登录成功才算完成，再回到家庭健康档案测试连接。'\n"
    script += shlex.join(command) + '\n'
    script += "printf '%s\\n' '登录进程已结束，可以关闭此终端窗口。'\n"
    fd, filename = tempfile.mkstemp(prefix='codebuddy-login-', suffix='.command', dir=directory)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(script)
    Path(filename).chmod(0o700)
    try:
        result = subprocess.run(['/usr/bin/open', '-a', 'Terminal', filename],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=10, check=False)
        if result.returncode:
            raise ValueError('未能打开终端，请按教程在专用目录中手动登录。')
    except (OSError, subprocess.SubprocessError) as exc:
        Path(filename).unlink(missing_ok=True)
        raise ValueError('未能打开终端，请按教程在专用目录中手动登录。') from exc
    return filename
