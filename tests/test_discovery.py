"""The repo as Hermes installs it: the root is a model provider without tools, usage/ is the quotum-usage plugin."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def probe():
    sys.path.insert(0, os.environ['HERMES_SOURCE'])
    home = Path(os.environ['HERMES_HOME'])
    plugins = home / 'plugins'
    shutil.copytree(ROOT, plugins / 'quotum', ignore=shutil.ignore_patterns('.git', '__pycache__'))
    shutil.copytree(ROOT / 'usage', plugins / 'quotum-usage', ignore=shutil.ignore_patterns('__pycache__'))
    (home / 'config.yaml').write_text('plugins:\n  enabled:\n    - quotum\n    - quotum-usage\n')
    bundled = home.parent / 'bundled'
    bundled.mkdir()
    with patch('socket.socket.connect', side_effect=AssertionError('network forbidden')), \
            patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('network forbidden')):
        from hermes_cli import plugins as hermes_plugins
        from hermes_cli.plugins_discovery import scan_directory
        from tools.registry import registry
        calls = []
        register = registry.register
        def counted(*args, **kwargs):
            calls.append(kwargs.get('name', args[0] if args else None))
            return register(*args, **kwargs)
        out = {'scan': sorted([m.key or m.name, m.name, m.kind, m.version, list(m.provides_tools)]
                              for m in scan_directory(plugins, 'user'))}
        with patch.object(hermes_plugins, 'get_bundled_plugins_dir', lambda: bundled), \
                patch.object(registry, 'register', counted):
            manager = hermes_plugins.PluginManager()
            manager.discover_and_load()
            out['loaded'] = {key: {'tools': list(p.tools_registered), 'module': p.module is not None, 'error': p.error}
                             for key, p in manager._plugins.items()}
            entry = registry.get_entry('quotum_usage', scope=manager.scope_key)
            out['toolset'] = entry.toolset if entry else None
            import providers
            profile = providers.get_provider_profile('quotum')
            out['provider'] = [profile.name if profile else None, providers.provider_source('quotum')]
            out['register_calls'] = calls.count('quotum_usage')
    print(json.dumps(out))


class DiscoveryTests(unittest.TestCase):
    def test_root_is_a_provider_and_usage_is_one_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            home.mkdir()
            env = {'PATH': os.environ.get('PATH', ''), 'HERMES_HOME': str(home), 'HOME': str(Path(tmp) / 'os-home'),
                   'HERMES_SOURCE': str(Path(os.environ.get('HERMES_SOURCE', '~/.hermes/hermes-agent')).expanduser()),
                   'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--probe'],
                                    env=env, cwd=tmp, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out['scan'], [['quotum', 'quotum', 'model-provider', '0.5.3', []],
                                       ['quotum-usage', 'quotum-usage', 'standalone', '0.5.3', ['quotum_usage']]])
        self.assertEqual(out['loaded']['quotum'], {'tools': [], 'module': False, 'error': None})
        self.assertEqual(out['loaded']['quotum-usage'], {'tools': ['quotum_usage'], 'module': True, 'error': None})
        self.assertEqual(out['toolset'], 'quotum')
        self.assertEqual(out['provider'], ['quotum', 'user'])
        self.assertEqual(out['register_calls'], 1)


if __name__ == '__main__':
    if sys.argv[1:] == ['--probe']:
        probe()
    else:
        unittest.main()
