import unittest
from unittest.mock import Mock
import maintenance


class RemoteConfigurationTests(unittest.TestCase):
    def test_disabled_by_default_never_probes_services(self):
        probe, managed, restart = Mock(), Mock(), Mock()
        result = maintenance.watchdog({}, probe=probe, managed=managed, restart=restart)
        self.assertEqual(result['status'], 'disabled')
        for callback in (probe, managed, restart):
            callback.assert_not_called()

    def test_only_explicit_configuration_is_used(self):
        config = dict(enabled=True, public_url='https://example.invalid/remote-access',
                      tunnel_name='example-tunnel', backend_label='example.backend',
                      tunnel_label='example.tunnel', maintenance_label='example.maintenance',
                      local_url='http://127.0.0.1:19091/remote-access')
        probe = Mock(return_value={'ok': True})
        managed = Mock(return_value=True)
        result = maintenance.watchdog({}, config=config, probe=probe, managed=managed, restart=Mock())
        self.assertEqual(result['status'], 'healthy')
        self.assertEqual([call.args[0] for call in managed.call_args_list], ['example.backend', 'example.tunnel'])
        self.assertEqual([call.args[0] for call in probe.call_args_list], [config['public_url'], config['local_url']])

    def test_incomplete_or_unsafe_configuration_stays_disabled(self):
        for patch in ({'public_url': 'http://example.invalid'}, {'tunnel_name': ''},
                      {'backend_label': '../service'}, {'local_url': 'http://example.invalid'}):
            config = dict(enabled=True, public_url='https://example.invalid', tunnel_name='demo',
                          backend_label='demo.backend', tunnel_label='demo.tunnel', maintenance_label='demo.maint')
            config.update(patch)
            self.assertFalse(maintenance.valid_remote_config(config))
