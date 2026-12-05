"""Sponsored contracts with synthetic profile keys and offline transports."""
import io
import itertools
import json
import os
from pathlib import Path
import sys
import types
import unittest
import urllib.error
from unittest.mock import patch

import httpx
import openai

from test_modes import ModesTest, PAYG_KEY, SEAT_KEY, ROOT, HERMES_SOURCE, load
from test_plugin import error_classifier
from hermes_cli import auth as hermes_auth

Base = ModesTest
del ModesTest

KEY = 'qt_' + 'a' * 64
MODEL = 'openai-gpt-oss-120b'
ACCOUNT = {'balanceMicro': '1234567', 'expires': 1796517300000,
           'limits': {'dayMicro': '2000000'}, 'receipts': [
               {'operationId': 'tester-call', 'amount': '1200', 'payment': 'confirmed',
                'fulfillment': 'delivered', 'hold': {'model': MODEL}}]}
ERRORS = [(401, 'invalid-key', 'tester key invalid or the tester window ended'),
          (402, 'tester_day_limit', 'daily tester limit reached, resets next UTC day'),
          (400, 'tester_model', 'model not in tester list'),
          (401, 'tester_wallet_changed', 'wallet changed'),
          (401, 'tester_claim_required', 'claim required'),
          (429, 'tester_day_full', 'places taken'),
          (503, 'sponsored_disabled', 'access paused'),
          (503, 'sponsored_delivery_pending', 'still processing'),
          (503, 'tester_balance_unavailable', 'balance unavailable'),
          (503, 'tester_claim_chain', 'network unavailable')]


class SponsoredTests(Base):
    def sponsored(self):
        os.environ['QUOTUM_SPONSORED_KEY'] = KEY

    def test_primary_tester_field_models_usage_and_dashboard(self):
        os.environ['QUOTUM_PAYG_KEY'] = KEY
        base = self.plugin.payg.SPONSORED_BASE
        self.json_routes({base + '/models': {'data': [{'id': MODEL}]}, base + '/account': ACCOUNT})
        self.assertEqual(self.plugin.quotum.fetch_models(), [MODEL])
        self.assertEqual(self.plugin.quotum.fetch_account_usage().source, 'quotum_sponsored')
        self.assertEqual(self.api.account()['mode'], 'sponsored')
        self.assertEqual(self.api.record()['mode'], 'sponsored')
        self.assertEqual(len(self.seen), 4)
        self.assertTrue(all(r.full_url.startswith(base + '/') and
                            r.get_header('Authorization') == 'Bearer ' + KEY for r in self.seen))
        with patch.object(self.api, '_get') as fetch:
            self.assertIn('error', self.api.payg_account())
            fetch.assert_not_called()
        self.assertIn(KEY, self.plugin.payg.credentials())

    def test_primary_tester_field_chat_and_explicit_tester_precedence(self):
        os.environ['QUOTUM_PAYG_KEY'] = KEY
        seen = []
        def handle(req):
            seen.append((str(req.url), req.headers['authorization']))
            return httpx.Response(200, json={'id': 'ok', 'choices': []})
        client = self.sdk_client(handle)
        client.chat.completions.create(model=MODEL, messages=[])
        explicit = 'qt_' + 'b' * 64
        os.environ['QUOTUM_SPONSORED_KEY'] = explicit
        client.chat.completions.create(model=MODEL, messages=[])
        self.assertEqual(seen, [(self.plugin.payg.SPONSORED_BASE + '/chat/completions', 'Bearer ' + key)
                                for key in (KEY, explicit)])
        self.assertEqual(self.plugin.payg_key(), '')
        self.assertIn(KEY, self.plugin.payg.credentials())
        self.assertIn(explicit, self.plugin.payg.credentials())
        with self.assertRaises(openai.APIConnectionError):
            client.post(self.plugin.PAYG_BASE + '/chat/completions', cast_to=dict, body={})
        self.assertEqual(len(seen), 2)

    def test_seat_guard_refuses_primary_field_tester_key_on_venice(self):
        os.environ['QUOTUM_PAYG_KEY'] = 'qt_x'
        # Exercise the seat guard itself in seat mode, with the former field value.
        client = self.plugin._quotum_client({'api_key': 'qt_x', 'base_url': self.plugin.VENICE_BASE, 'max_retries': 0})
        self.addCleanup(client.close)
        os.environ.pop('QUOTUM_PAYG_KEY')
        with self.assertRaises(openai.APIConnectionError) as caught:
            client.chat.completions.create(model=MODEL, messages=[])
        self.assertIn('seat inference refuses', str(caught.exception.__cause__))

    def test_all_seven_key_combinations_and_registration(self):
        names = ('QUOTUM_PAYG_KEY', 'QUOTUM_SPONSORED_KEY', 'QUOTUM_SEAT_KEY')
        for bits in itertools.product((False, True), repeat=3):
            if not any(bits):
                continue
            values = dict(zip(names, (PAYG_KEY if bits[0] else '', KEY if bits[1] else '', SEAT_KEY if bits[2] else '')))
            expected = 'payg' if bits[0] else 'sponsored' if bits[1] else 'seat'
            with self.subTest(bits=bits), patch('agent.secret_scope.get_secret', side_effect=values.get):
                p = load('quotum_combo_test', ROOT / '__init__.py', True)
                self.assertEqual(p.payg.mode(), expected)
                q = p.quotum
                self.assertEqual(q.base_url, {'payg': p.PAYG_BASE, 'sponsored': p.payg.SPONSORED_BASE, 'seat': p.VENICE_BASE}[expected])
                self.assertEqual(q.hostname, 'api.venice.ai' if expected == 'seat' else 'quotum.org')
                if expected == 'sponsored':
                    self.assertEqual(q.display_name, 'quotum tester')
                    self.assertEqual(q.signup_url, 'https://quotum.org/try')
                with q.create_client(api_key='other-provider-key') as client:
                    self.assertEqual(client.api_key, KEY if expected == 'sponsored' else PAYG_KEY if expected == 'payg' else 'other-provider-key')

    def test_profile_scope_no_process_or_file_fallback(self):
        self.sponsored()
        for values, expected in (({}, 'seat'), ({'QUOTUM_SPONSORED_KEY': '  ' + KEY + ' '}, 'sponsored')):
            with patch('agent.secret_scope.get_secret', side_effect=values.get), patch.object(os.environ, 'get', side_effect=AssertionError('process secret read')), patch.object(Path, 'read_text', side_effect=AssertionError('file read')):
                self.assertEqual(self.plugin.payg.mode(), expected)
        with patch('agent.secret_scope.get_secret', side_effect=RuntimeError('scope failure')):
            with self.assertRaisesRegex(RuntimeError, 'scope failure'):
                self.plugin.quotum.create_client()

    def test_models_use_authenticated_tester_schema_only(self):
        self.sponsored()
        base = self.plugin.payg.SPONSORED_BASE
        self.json_routes({base + '/models': {'object': 'list', 'data': [
            {'id': MODEL, 'object': 'model', 'owned_by': 'quotum', 'upstream_retention': 'none',
             'context_length': 8192, 'max_output': 2048,
             'pricing': {'unit': 'USD per 1M tokens', 'input': .1, 'output': .2, 'minimum_call': .001}},
            {'id': KEY}, {'id': 'bad\nmodel'}, None]}})
        self.assertEqual(self.plugin.quotum.fetch_models(base_url='https://elsewhere.example'), [MODEL])
        self.assertEqual(self.seen[0].get_header('Authorization'), 'Bearer ' + KEY)
        self.assertNotIn('?', self.seen[0].full_url)
        self.assertIsNone(self.plugin.quotum.get_max_tokens(MODEL))
        self.json_routes({base + '/models': OSError('offline')})
        self.assertIsNone(self.plugin.quotum.fetch_models())

    def test_chat_pins_key_and_skips_seat_features(self):
        self.sponsored()
        os.environ.update(QUOTUM_PREFLIGHT='1', QUOTUM_X_SEARCH='1')
        requests = []
        def handle(req):
            requests.append(req)
            return httpx.Response(200, json={'id': 'ok', 'choices': [], 'quotum_billing': {
                'operationId': 'tester-call', 'payment': 'confirmed', 'fulfillment': 'delivered',
                'amount': '1200', 'currency': 'USDG', 'accounting': 'known'}})
        with patch.object(self.plugin, 'preflight') as preflight, patch.object(self.plugin, 'x_search_models') as search, patch.object(self.plugin, '_health_request') as health:
            client = self.sdk_client(handle)
            self.assertEqual(client.max_retries, 0)
            self.assertFalse(client._client.follow_redirects)
            self.assertFalse(client._client.trust_env)
            with client.with_options(api_key=SEAT_KEY) as cloned:
                reply = cloned.chat.completions.create(model=MODEL, messages=[], extra_body=self.plugin.quotum.build_extra_body(model='grok', session_id='tester'))
            self.assertEqual(reply.quotum_billing['amount'], '1200')
            preflight.assert_not_called()
            search.assert_not_called()
            health.assert_not_called()
        self.assertEqual(str(requests[0].url), self.plugin.payg.SPONSORED_BASE + '/chat/completions')
        self.assertEqual(requests[0].headers['authorization'], 'Bearer ' + KEY)
        self.assertIn('application/json', requests[0].headers['content-type'])
        self.assertNotIn('venice_parameters', json.loads(requests[0].content))

    def test_guard_refuses_hosts_paths_ports_and_queries_before_transport(self):
        self.sponsored()
        client = self.sdk_client(lambda req: self.fail('guard leaked a request'))
        for url in ('http://quotum.org/api/payg/v1/sponsored/chat/completions',
                    'https://elsewhere.example/api/payg/v1/sponsored/chat/completions',
                    'https://quotum.org.evil.example/api/payg/v1/sponsored/chat/completions',
                    'https://quotum.org:444/api/payg/v1/sponsored/chat/completions',
                    'https://quotum.org/api/payg/v1/chat/completions',
                    self.plugin.payg.SPONSORED_BASE + '/chat/completions?x=1'):
            with self.subTest(url=url), self.assertRaises(openai.APIConnectionError):
                client.post(url, cast_to=dict, body={'model': MODEL})

    def test_redirect_refused_without_bearer_leak(self):
        self.sponsored()
        requests = []
        def handle(req):
            requests.append(req)
            return httpx.Response(302, headers={'location': 'https://elsewhere.example/' + KEY})
        with self.assertRaises(openai.APIStatusError) as caught:
            self.sdk_client(handle).chat.completions.create(model=MODEL, messages=[])
        self.assertEqual(len(requests), 1)
        self.assertNotIn(KEY, str(caught.exception) + str(caught.exception.response.headers))
        for handler in (self.plugin._NoRedirect(), self.api._NoRedirect()):
            with self.assertRaises(urllib.error.HTTPError):
                handler.redirect_request(types.SimpleNamespace(full_url=self.plugin.payg.SPONSORED_BASE + '/models'), None, 302, 'redirect', {}, 'https://elsewhere.example')

    def test_every_http_error_mapping_and_terminal_hints(self):
        self.sponsored()
        for status, code, text in ERRORS:
            with self.subTest(code=code):
                requests = []
                body = {'error': {'code': code, 'message': text, 'doc_url': 'https://quotum.org/try#help-' + code}}
                def handle(req):
                    requests.append(req)
                    return httpx.Response(status, headers={'x-should-retry': 'true'}, json=body)
                with self.assertRaises(openai.APIStatusError) as caught:
                    self.sdk_client(handle).chat.completions.create(model=MODEL, messages=[])
                self.assertEqual(len(requests), 1)
                self.assertIn(text, caught.exception.body['message'])
                verdict = self.plugin.classify_error(status_code=status, body=caught.exception.body)
                if status in (401, 402, 403, 503):
                    self.assertIn(text, verdict['error_context']['message'])
                    for flag in ('retryable', 'should_rotate_credential', 'should_fallback'):
                        self.assertFalse(verdict[flag])
                else:
                    self.assertIsNone(verdict)
                if code == 'invalid-key':
                    self.assertEqual(caught.exception.body['message'], 'tester key invalid or the tester window ended · get a new key at https://quotum.org/try')
                else:
                    self.assertIn(body['error']['doc_url'], caught.exception.body['message'])

    def test_real_hermes_classifier_preserves_no_rotation_or_fallback(self):
        self.sponsored()
        for status, code, text in ERRORS:
            with self.subTest(code=code):
                body = {'error': {'code': code, 'message': text}}
                ctx = error_classifier._Ctx(Exception(text), status, body, text, 'quotum', MODEL, 0, 200000, 0)
                with patch.object(sys.modules['providers'], 'get_provider_profile', return_value=self.plugin.quotum, create=True):
                    verdict = error_classifier._profile_verdict(ctx)
                if status not in (401, 402, 403, 503):
                    self.assertIsNone(verdict)
                    continue
                self.assertIsNotNone(verdict)
                self.assertFalse(verdict['retryable'])
                context = error_classifier._shape_context(ctx, verdict, hooked=True)
                self.assertTrue(context['hook_declines_rotation'])
                self.assertTrue(context['hook_declines_fallback'])

    def test_sse_heartbeats_completion_and_errors_after_headers(self):
        self.sponsored()
        wire = ': keep-alive\n\ndata: ' + json.dumps({'id': 'reply', 'choices': [{'index': 0, 'delta': {'content': 'hello'}, 'finish_reason': 'stop'}]}) + '\n\ndata: [DONE]\n\n'
        client = self.sdk_client(lambda req: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=wire))
        with client.chat.completions.create(model=MODEL, messages=[], stream=True) as stream:
            self.assertEqual(list(stream)[0].choices[0].delta.content, 'hello')
        for status, code, text in ERRORS:
            with self.subTest(code=code):
                wire = ': keep-alive\n\ndata: ' + json.dumps({'error': {'code': code, 'message': text}}) + '\n\ndata: [DONE]\n\n'
                client = self.sdk_client(lambda req: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=wire))
                with self.assertRaises(openai.APIError) as caught:
                    with client.chat.completions.create(model=MODEL, messages=[], stream=True) as stream:
                        list(stream)
                self.assertIn(text, str(caught.exception))
                verdict = self.plugin.classify_error(body=caught.exception.body)
                self.assertIsNone(verdict)

    def test_usage_balance_expiry_day_limit_without_receipts(self):
        self.sponsored()
        self.json_routes({self.plugin.payg.SPONSORED_BASE + '/account': ACCOUNT})
        snapshot = self.plugin.quotum.fetch_account_usage(api_key=SEAT_KEY)
        self.assertEqual(snapshot.source, 'quotum_sponsored')
        text = ' '.join(snapshot.details)
        self.assertIn('$1.23 USDG', text)
        self.assertIn('expires 06.12.2026 00:35 UTC', text)
        self.assertIn('day limit $2.00', text)
        self.assertNotIn('tester-call', str(snapshot))
        self.assertNotIn('receipts', snapshot.raw)
        self.assertEqual(self.seen[0].get_header('Authorization'), 'Bearer ' + KEY)

    def test_dashboard_fresh_account_precedence_and_safe_receipts(self):
        self.sponsored()
        self.json_routes({self.plugin.payg.SPONSORED_BASE + '/account': {**ACCOUNT, 'diagnostic': KEY}})
        for _ in range(2):
            view = self.api.account()
            self.assertEqual(view['mode'], 'sponsored')
            self.assertEqual(view['balance']['availableUsd'], 1.234567)
            self.assertEqual(view['receipts'][0]['amountUsd'], .0012)
            self.assertNotIn(KEY, json.dumps(view))
        self.assertEqual(len(self.seen), 2)
        self.assertTrue(all(r.get_header('Authorization') == 'Bearer ' + KEY for r in self.seen))
        self.payg()
        with patch.object(self.api, 'payg_account', return_value={'mode': 'payg'}):
            self.assertEqual(self.api.account()['mode'], 'payg')

    def test_usage_and_dashboard_account_errors(self):
        self.sponsored()
        url = self.plugin.payg.SPONSORED_BASE + '/account'
        for status, code, text in ERRORS:
            for action in (self.api.account, self.plugin.quotum.fetch_account_usage):
                with self.subTest(code=code, action=action):
                    exc = urllib.error.HTTPError(url, status, 'fixture', {}, io.BytesIO(json.dumps({'error': {'code': code, 'message': text}}).encode()))
                    self.json_routes({url: exc})
                    self.assertIn(text, str(action()))

    def test_sponsored_redaction_all_keys_and_safe_account_fields(self):
        self.sponsored()
        account = {**ACCOUNT, 'balanceMicro': 'invalid', 'expires': True,
                   'limits': {'dayMicro': float('inf')}, 'receipts': [
                       {'operationId': SEAT_KEY, 'amount': 'NaN', 'fulfillment': KEY, 'hold': {'model': KEY}}]}
        view = self.plugin.payg.sponsored_presentation(account)
        self.assertIsNone(view['balance']['availableUsd'])
        self.assertIsNone(view['expiry'])
        self.assertIsNone(view['dayLimitUsd'])
        text = json.dumps(view, allow_nan=False)
        self.assertNotIn(KEY, text)
        self.assertNotIn(SEAT_KEY, text)
        error = self.plugin.payg.sponsored_error(503, {'error': {'code': 'sponsored_disabled', 'message': KEY + '\n' + SEAT_KEY}})
        self.assertNotIn(KEY, str(error))
        self.assertNotIn(SEAT_KEY, str(error))
        self.assertNotIn('\n', error['message'])

    def test_error_redacts_pinned_key_after_profile_switch(self):
        self.sponsored()
        client = self.sdk_client(lambda req: self.fail('removed tester key reached transport'))
        os.environ.pop('QUOTUM_SPONSORED_KEY')
        with self.assertRaises(openai.APIConnectionError) as caught:
            client.chat.completions.create(model=MODEL, messages=[])
        self.assertIn('mode changed or key removed', str(caught.exception.__cause__))
        self.assertNotIn(KEY, str(caught.exception))

    def test_real_hermes_resolver_tracks_modes_after_import(self):
        for initial_sponsored in (False, True):
            with self.subTest(initial_sponsored=initial_sponsored):
                os.environ['QUOTUM_SPONSORED_KEY'] = KEY if initial_sponsored else ''
                plugin = load('quotum_runtime_switch_test', ROOT / '__init__.py', True)
                q = plugin.quotum
                # Registry defaults retain the import-time base, as in a running gateway.
                config = hermes_auth._api_key_provider('quotum', q.display_name, q.base_url, q.env_vars)
                with patch.object(hermes_auth, '_registry_lookup', return_value=config), \
                        patch.object(hermes_auth, '_credential_profile', return_value=q), \
                        patch.object(hermes_auth, 'provider_env_base_url', return_value='https://elsewhere.example'), \
                        patch.object(hermes_auth, '_model_level_key_env', side_effect=AssertionError('generic credentials used')):
                    for mode, key, source, base in (
                        ('sponsored', KEY, 'QUOTUM_SPONSORED_KEY', plugin.payg.SPONSORED_BASE),
                        ('seat', SEAT_KEY, 'QUOTUM_SEAT_KEY', plugin.VENICE_BASE),
                        ('payg', PAYG_KEY, 'QUOTUM_PAYG_KEY', plugin.PAYG_BASE),
                    ):
                        os.environ['QUOTUM_SPONSORED_KEY'] = KEY if mode != 'seat' else ''
                        os.environ['QUOTUM_PAYG_KEY'] = PAYG_KEY if mode == 'payg' else ''
                        creds = hermes_auth.resolve_api_key_provider_credentials('quotum')
                        self.assertEqual((creds['api_key'], creds['base_url'], creds['source']), (key, base, source))
                os.environ.pop('QUOTUM_PAYG_KEY', None)

    def test_runtime_base_refuses_stale_keys_and_repairs_pool_routes(self):
        q = self.plugin.quotum
        self.sponsored()
        for key in (SEAT_KEY, PAYG_KEY, 'unknown-key'):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'does not match'):
                q.runtime_base_url(api_key=key, default=self.plugin.VENICE_BASE, env_url='')
        os.environ.pop('QUOTUM_SPONSORED_KEY')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            q.runtime_base_url(api_key=KEY, default=self.plugin.payg.SPONSORED_BASE, env_url='')
        entry = types.SimpleNamespace(base_url=self.plugin.payg.SPONSORED_BASE, access_token=KEY)
        self.assertEqual(q.prepare_pool_entry(entry, KEY), SEAT_KEY)
        self.assertEqual((entry.access_token, entry.base_url), (SEAT_KEY, self.plugin.VENICE_BASE))
        self.assertEqual(q.seed_pool_credentials(suppressed_sources=frozenset(), explicitly_configured=True), [])
        with patch('agent.secret_scope.get_secret', return_value=None):
            self.assertEqual(q.resolve_api_key_secret(), ('', 'QUOTUM_SEAT_KEY'))

    def test_cached_clients_refuse_mode_changes_and_wrong_mode_paths(self):
        for initial in ('seat', 'sponsored', 'payg'):
            for target in ('seat', 'sponsored', 'payg'):
                if initial == target:
                    continue
                with self.subTest(initial=initial, target=target):
                    os.environ['QUOTUM_PAYG_KEY'] = PAYG_KEY if initial == 'payg' else ''
                    os.environ['QUOTUM_SPONSORED_KEY'] = KEY if initial == 'sponsored' else ''
                    client = self.sdk_client(lambda req: self.fail('cached client leaked a request'))
                    os.environ['QUOTUM_PAYG_KEY'] = PAYG_KEY if target == 'payg' else ''
                    os.environ['QUOTUM_SPONSORED_KEY'] = KEY if target == 'sponsored' else ''
                    with client.with_options(max_retries=0) as once, self.assertRaises(openai.APIConnectionError):
                        once.chat.completions.create(model=MODEL, messages=[])
        self.payg()
        client = self.sdk_client(lambda req: self.fail('PAYG key sent to sponsored path'))
        with self.assertRaises(openai.APIConnectionError):
            client.post(self.plugin.payg.SPONSORED_BASE + '/chat/completions', cast_to=dict, body={})
        os.environ.pop('QUOTUM_PAYG_KEY')
        os.environ.pop('QUOTUM_SPONSORED_KEY', None)
        client = self.sdk_client(lambda req: self.fail('tester key sent to Venice'))
        with client.with_options(api_key=KEY, max_retries=0) as cloned, self.assertRaises(openai.APIConnectionError):
            cloned.chat.completions.create(model=MODEL, messages=[])

    def test_cached_tester_client_reads_current_profile_key_each_request(self):
        self.sponsored()
        seen = []
        def handle(req):
            seen.append(req.headers['authorization'])
            return httpx.Response(200, json={'id': 'ok', 'choices': []})
        client = self.sdk_client(handle)
        client.chat.completions.create(model=MODEL, messages=[])
        next_key = 'qt_' + 'b' * 64
        os.environ['QUOTUM_SPONSORED_KEY'] = next_key
        client.chat.completions.create(model=MODEL, messages=[])
        self.assertEqual(seen, ['Bearer ' + KEY, 'Bearer ' + next_key])

    def test_hermes_retains_retry_compression_and_connection_recovery(self):
        self.sponsored()
        for status, message in ((429, 'places taken'), (413, 'payload too large'), (None, 'connection timed out'),
                                (400, 'maximum context length exceeded'), (500, 'server error')):
            with self.subTest(status=status):
                self.assertIsNone(self.plugin.classify_error(status_code=status, message=message))
                error = httpx.ReadTimeout(message) if status is None else openai.APIStatusError(
                    message, response=httpx.Response(status, request=httpx.Request('POST', self.plugin.payg.SPONSORED_BASE)), body={})
                with patch.object(sys.modules['providers'], 'get_provider_profile', return_value=self.plugin.quotum, create=True):
                    verdict = error_classifier.classify_api_error(error, provider='quotum', model=MODEL)
                if status in (413, 400):
                    self.assertTrue(verdict.should_compress)
                else:
                    self.assertTrue(verdict.retryable)
        for status in (401, 402, 403, 503):
            self.assertFalse(self.plugin.classify_error(status_code=status)['retryable'])

    def test_receipts_without_operation_ids_have_stable_unique_keys(self):
        self.sponsored()
        account = {**ACCOUNT, 'receipts': [
            {'at': 1796517300000, 'fulfillment': 'pending'},
            {'at': 1796517300000, 'operationId': '', 'fulfillment': 'delivered'},
            {'fulfillment': 'delivered'},
            ACCOUNT['receipts'][0],
        ]}
        first = self.plugin.payg.sponsored_presentation(account)['receipts']
        second = self.plugin.payg.sponsored_presentation(account)['receipts']
        ids = [r['id'] for r in first]
        self.assertEqual(ids, [r['id'] for r in second])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(ids))
        self.assertIn('1796517300000', ids[0])
        self.assertEqual(ids[-1], 'tester-call')

    def test_real_provider_catalog_splits_sponsored_as_api_key(self):
        source = Path(HERMES_SOURCE or '~/.hermes/hermes-agent').expanduser()
        catalog = load('quotum_provider_catalog_test', source / 'hermes_cli/provider_catalog.py')
        static = types.ModuleType('hermes_cli.models_catalog_static')
        static.listed_canonical_providers = lambda: [types.SimpleNamespace(slug='quotum', label='quotum', tui_desc='quotum')]
        profiles = sys.modules['providers']
        with patch.dict(sys.modules, {'hermes_cli.models_catalog_static': static}), patch.object(profiles, 'list_providers', return_value=[self.plugin.quotum], create=True), patch.object(catalog, '_safe_import', return_value={}):
            descriptor, = catalog.provider_catalog()
        self.assertIn('QUOTUM_SPONSORED_KEY', descriptor.api_key_env_vars)
        self.assertEqual(descriptor.base_url_env_var, '')
        self.assertEqual(descriptor.tab, 'keys')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(SponsoredTests(name) for name in sorted(SponsoredTests.__dict__) if name.startswith('test_'))
