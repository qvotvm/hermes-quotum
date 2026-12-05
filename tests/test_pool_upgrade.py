"""Saved 0.4.0 pool rows through the real Hermes runtime resolver, offline."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SEAT = 'fixture-seat-key'
TESTER = 'qt_' + 'a' * 64
PAYG = 'fixture-project-key'
VENICE = 'https://api.venice.ai/api/v1'
SPONSORED = 'https://quotum.org/api/payg/v1/sponsored'
PAYG_BASE = 'https://quotum.org/api/payg/v1'


def probe(mode):
    sys.path.insert(0, os.environ['HERMES_SOURCE'])
    home = Path(os.environ['HERMES_HOME'])
    values = {'QUOTUM_MODEL_HEALTH': 'off'}
    if mode in ('seat', 'sponsored', 'payg', 'alias-seat'):
        values['QUOTUM_SEAT_KEY'] = SEAT
    if mode in ('sponsored', 'payg'):
        values['QUOTUM_SPONSORED_KEY'] = TESTER
    if mode == 'payg':
        values['QUOTUM_PAYG_KEY'] = PAYG
    if mode.startswith('alias'):
        values['QUOTUM_PAYG_KEY'] = 'qt_x'
    if mode == 'alias-explicit':
        values['QUOTUM_SPONSORED_KEY'] = TESTER
    (home / '.env').write_text(''.join(f'{k}={v}\n' for k, v in values.items()))
    (home / 'config.yaml').write_text('model:\n  provider: quotum\n  default: kimi-k3\n')
    saved_alias = mode == 'alias-pool'
    (home / 'auth.json').write_text(json.dumps({'version': 1, 'credential_pool': {'quotum': [
        {'id': 'saved-seat', 'source': 'env:QUOTUM_PAYG_KEY' if saved_alias else 'env:QUOTUM_SEAT_KEY', 'auth_type': 'api_key',
         'priority': 0, 'access_token': 'qt_x' if saved_alias else SEAT, 'base_url': VENICE, 'label': 'QUOTUM_SEAT_KEY'}]}}))
    if mode in ('alias', 'alias-explicit', 'alias-seat'):
        (home / 'auth.json').unlink()
    with patch('socket.socket.connect', side_effect=AssertionError('network forbidden')), \
            patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('network forbidden')):
        from hermes_cli.env_loader import load_hermes_dotenv
        load_hermes_dotenv(hermes_home=home)
        spec = importlib.util.spec_from_file_location('quotum_upgrade_probe', ROOT / '__init__.py',
                                                     submodule_search_locations=[str(ROOT)])
        plugin = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = plugin
        spec.loader.exec_module(plugin)
        from hermes_cli.runtime_provider import resolve_runtime_provider
        if mode == 'none':
            with unittest.TestCase().assertRaisesRegex(ValueError, 'no active quotum key'):
                resolve_runtime_provider(requested='quotum', target_model='kimi-k3')
            return
        runtime = resolve_runtime_provider(requested='quotum', target_model='kimi-k3')
        expected = {'seat': (SEAT, VENICE), 'sponsored': (TESTER, SPONSORED), 'payg': (PAYG, PAYG_BASE),
                    'alias': ('qt_x', SPONSORED), 'alias-pool': ('qt_x', SPONSORED),
                    'alias-seat': ('qt_x', SPONSORED), 'alias-explicit': (TESTER, SPONSORED)}[mode]
        check = unittest.TestCase()
        check.assertEqual((runtime['api_key'], runtime['base_url']), expected)
        check.assertEqual(plugin.payg.mode(), 'sponsored' if mode.startswith('alias') else mode)
        if mode.startswith('alias'):
            check.assertEqual(plugin.payg_key(), '')
            check.assertEqual(plugin.quotum.resolve_api_key_secret(),
                              (expected[0], 'QUOTUM_SPONSORED_KEY' if mode == 'alias-explicit' else 'QUOTUM_PAYG_KEY'))
        if mode in ('alias', 'alias-explicit', 'alias-seat'):
            check.assertEqual(runtime['source'], 'QUOTUM_SPONSORED_KEY' if mode == 'alias-explicit' else 'QUOTUM_PAYG_KEY')
        else:
            check.assertEqual(runtime['source'], 'env:QUOTUM_PAYG_KEY' if saved_alias else 'env:QUOTUM_SEAT_KEY')
            check.assertIsNotNone(runtime['credential_pool'])


class PoolUpgradeTests(unittest.TestCase):
    def run_probe(self, mode):
        with tempfile.TemporaryDirectory() as home:
            env = {'PATH': os.environ.get('PATH', ''), 'HERMES_HOME': home,
                   'HERMES_SOURCE': str(Path(os.environ.get('HERMES_SOURCE', '~/.hermes/hermes-agent')).expanduser()),
                   'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--probe', mode],
                                    env=env, cwd=home, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_saved_seat_row_with_active_seat(self):
        self.run_probe('seat')

    def test_saved_seat_row_with_tester_added(self):
        self.run_probe('sponsored')

    def test_saved_seat_row_with_payg_active(self):
        self.run_probe('payg')

    def test_saved_seat_row_without_active_keys(self):
        self.run_probe('none')

    def test_tester_in_primary_field_without_pool(self):
        self.run_probe('alias')

    def test_explicit_tester_wins_over_primary_tester(self):
        self.run_probe('alias-explicit')

    def test_saved_primary_tester_pool_row(self):
        self.run_probe('alias-pool')

    def test_primary_tester_wins_over_seat(self):
        self.run_probe('alias-seat')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--probe':
        probe(sys.argv[2])
    else:
        unittest.main()
