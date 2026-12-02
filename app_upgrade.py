"""Offline upgrade snapshots and exact database rollback, before workers start."""
from contextlib import closing
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys

import backup
import diagnostics
from functools import wraps
from cloud_sync import assert_local_data_dir

STATE = '.upgrade-state.json'


def _state(data_dir):
    path = data_dir / STATE
    if path.is_symlink():
        raise ValueError('升级记录不能是符号链接。')
    if not path.exists():
        return {}
    state = json.loads(path.read_text())
    if not isinstance(state, dict) or state.get('format') != 1 or state.get('status') not in {'pending','migrated','committed','rolled_back','rollback_failed'}:
        raise ValueError('升级记录损坏，请保留旧应用并联系维护者。')
    return state


def logged_upgrade(action):
    """Only operation/result metadata; backups and database contents stay private."""
    def decorate(function):
        @wraps(function)
        def run(data_dir, *args, **kwargs):
            data_dir = assert_local_data_dir(data_dir)
            diagnostics.event(data_dir, 'upgrade_' + action, status='started', service='upgrade')
            try:
                result = function(data_dir, *args, **kwargs)
            except Exception as error:
                diagnostics.exception(data_dir, 'upgrade_' + action, error, status='error', service='upgrade')
                raise
            diagnostics.event(data_dir, 'upgrade_' + action, status='success', service='upgrade')
            return result
        return run
    return decorate


@logged_upgrade('prepare')
def prepare(data_dir):
    data_dir = assert_local_data_dir(data_dir)
    if not (data_dir / 'family.sqlite3').is_file():
        return {'status': 'fresh'}
    with backup.data_access(data_dir, exclusive=True):
        prior = _state(data_dir)
        if prior.get('status') in {'pending', 'migrated', 'rollback_failed'}:
            raise ValueError('上次升级尚未完成，请先完成或回退。')
        key = backup.load_recovery_key(data_dir)
        result = backup.backup_database(data_dir, password=key)
        folder = data_dir / 'upgrade'
        if folder.is_symlink():
            raise ValueError('升级备份目录不能是符号链接。')
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / 'before-upgrade.fhb'
        if target.is_symlink():
            raise ValueError('升级备份不能是符号链接。')
        # Pin a separate encrypted copy, outside daily retention.
        temporary = folder / 'before-upgrade.new'
        if temporary.exists() or temporary.is_symlink():
            raise ValueError('升级备份暂存文件已存在，请检查上次升级。')
        with temporary.open('xb') as output, (data_dir / 'backups' / result['file']).open('rb') as source:
            shutil.copyfileobj(source, output)
        temporary.chmod(0o600)
        backup.verify_backup(temporary, password=key, data_dir=data_dir)
        temporary.replace(target)
        state = {'format': 1, 'status': 'pending', 'backup': 'upgrade/before-upgrade.fhb',
                 'sha256': hashlib.sha256(target.read_bytes()).hexdigest(), 'counts': result['counts']}
        backup.write_json(data_dir / STATE, state)
        return {'status': 'pending', 'verified': True, 'backup': state['backup']}


@logged_upgrade('rollback')
def rollback(data_dir):
    data_dir = assert_local_data_dir(data_dir)
    with backup.data_access(data_dir, exclusive=True):
        state = _state(data_dir)
        if state.get('status') not in {'pending', 'migrated', 'rollback_failed'}:
            return {'status': state.get('status', 'none')}
        target = data_dir / 'upgrade/before-upgrade.fhb'
        if state.get('backup') != 'upgrade/before-upgrade.fhb' or target.is_symlink() or target.parent.is_symlink():
            raise ValueError('升级备份位置无效。')
        if hashlib.sha256(target.read_bytes()).hexdigest() != state['sha256']:
            raise ValueError('升级备份校验失败，保留现有数据和旧应用。')
        key = backup.load_recovery_key(data_dir)
        with backup.private_workspace(data_dir) as directory:
            restored = directory / 'upgrade-restore.sqlite3'
            with target.open('rb') as source:
                backup.decrypt_file(source, restored, key)
            with closing(sqlite3.connect(restored)) as source:
                counts = backup.check_database(source)
                if counts != state['counts']:
                    raise ValueError('升级备份记录数量不一致。')
                with closing(sqlite3.connect(data_dir / 'family.sqlite3')) as destination:
                    source.backup(destination)
                    backup.check_database(destination)
        state['status'] = 'rolled_back'
        backup.write_json(data_dir / STATE, state)
        return {'status': 'rolled_back', 'verified': True}


@logged_upgrade('migrate')
def migrate(data_dir, initializer=None):
    data_dir = assert_local_data_dir(data_dir)
    state = _state(data_dir)
    if state.get('status') == 'rollback_failed':
        raise RuntimeError('上次迁移恢复失败，请先恢复升级备份再启动。')
    if state.get('status') not in {'pending', 'migrated'}:
        return {'status': state.get('status', 'none')}
    if state['status'] == 'migrated':
        return {'status': 'migrated'}
    if initializer is None:
        from app import initialize
        initializer = initialize
    try:
        with backup.data_access(data_dir, exclusive=True):
            initializer(data_dir)
            with closing(sqlite3.connect(data_dir / 'family.sqlite3')) as db:
                backup.check_database(db)
            state['status'] = 'migrated'
            backup.write_json(data_dir / STATE, state)
        return {'status': 'migrated'}
    except Exception as error:
        try:
            rollback(data_dir)
        except Exception as failure:
            state['status'] = 'rollback_failed'
            backup.write_json(data_dir / STATE, state)
            raise RuntimeError('迁移失败且自动恢复未成功，请保留旧应用及升级备份。') from failure
        raise RuntimeError('数据库迁移失败，已恢复升级前数据，请启动旧版本。') from error


@logged_upgrade('commit')
def commit(data_dir):
    data_dir = assert_local_data_dir(data_dir)
    state = _state(data_dir)
    if state.get('status') == 'migrated':
        state['status'] = 'committed'
        backup.write_json(data_dir / STATE, state)
    return {'status': state.get('status', 'none')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'migrate', 'rollback', 'commit'))
    parser.add_argument('--data-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(globals()[args.action](args.data_dir), ensure_ascii=False))
    except Exception as error:
        # Never print a traceback or Keychain content in the installer.
        print('升级未完成：' + (str(error) if isinstance(error, (ValueError, RuntimeError)) else '无法读取备份或数据库，请检查权限。'), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
