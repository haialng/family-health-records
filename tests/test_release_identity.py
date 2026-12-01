"""正式 Bundle ID 更改不改变已有档案与钥匙串标识。"""
import hashlib
import os
from unittest.mock import patch

import ai_providers
import backup
import desktop_runtime
import remote_runtime


def test_bundle_identity_preserves_data_and_keychain_names(tmp_path, monkeypatch):
    monkeypatch.delenv('FAMILY_HEALTH_DATA_DIR', raising=False)
    with patch('pathlib.Path.home', return_value=tmp_path):
        data = desktop_runtime.data_path()
        assert data == tmp_path / 'Library/Application Support/FamilyHealthRecords'
        digest = hashlib.sha256(os.fsencode(str(data.resolve()))).hexdigest()
        current = desktop_runtime.brand()
        assert current['bundle_id'] == 'io.github.haialng.familyhealthrecords'
        assert current['version'] == '0.4.1'
        for identity in ('io.github.placeholder.familyhealthrecords', current['bundle_id']):
            with patch('desktop_runtime.brand', return_value={**current, 'bundle_id': identity}):
                assert desktop_runtime.data_path() == data
                assert backup.KEYCHAIN_SERVICE == 'FamilyHealthRecords.encrypted-backup'
                assert backup.keychain_account(data) == digest
                assert ai_providers.KEYCHAIN_SERVICE == 'family-health-records.ai'
                assert remote_runtime.key_account(data, 'api') == 'family-remote-' + digest[:24] + '-api'
                assert remote_runtime.key_account(data, 'tunnel') == 'family-remote-' + digest[:24] + '-tunnel'
