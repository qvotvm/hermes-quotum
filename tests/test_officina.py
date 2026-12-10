"""Officina uses the seat bearer through the gateway; all network is stubbed."""
import json
import unittest
from unittest.mock import patch
import httpx
import openai
import test_modes
SEAT_KEY = test_modes.SEAT_KEY

class OfficinaTest(unittest.TestCase):
    setUp = test_modes.ModesTest.setUp
    start = test_modes.ModesTest.start
    sdk_client = test_modes.ModesTest.sdk_client

    def test_officina_routes_seat_key_without_venice_metadata(self):
        seen = []
        def handle(request):
            seen.append(request)
            return httpx.Response(200, json={"id": "chat-test", "object": "chat.completion", "choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        client = self.sdk_client(handle)
        with patch.object(self.plugin, 'preflight', side_effect=AssertionError('seat preflight must stay local to Venice')), \
             patch.object(self.plugin.model_health, 'check', side_effect=AssertionError('no Venice health for Officina')):
            for model in ('officina-deepseek-v4-1-flash', 'officina-inkling-2-mini', 'officina-qwen4-35b', 'officina-gemma-4-31b'):
                client.chat.completions.create(model=model, messages=[{"role": "user", "content": "hi"}], extra_body={"venice_parameters": {"include_venice_system_prompt": False}})
        for request in seen:
            self.assertEqual(str(request.url), 'https://api.quotum.org/v1/chat/completions')
            self.assertEqual(request.headers['authorization'], 'Bearer ' + SEAT_KEY)
            self.assertNotIn('venice_parameters', json.loads(request.content))

    def test_quota_error_names_bucket_and_reset(self):
        def handle(request):
            return httpx.Response(402, json={"error": {"code": "seat-quota-exhausted", "bucket": "officina-inkling-2-mini", "reset": "2026-12-07T00:00:00Z"}})
        client = self.sdk_client(handle)
        with self.assertRaises(openai.APIStatusError) as raised:
            client.chat.completions.create(model='officina-inkling-2-mini', messages=[{"role": "user", "content": "hi"}])
        self.assertIn('officina-inkling-2-mini', str(raised.exception))
        self.assertIn('2026-12-07T00:00:00Z', str(raised.exception))

    def test_quota_error_without_reset_names_the_bell_not_midnight(self):
        for code in ('seat-quota-exhausted', 'paid-officina-starts-next-session'):
            client = self.sdk_client(lambda request, code=code: httpx.Response(402, json={"error": {"code": code, "bucket": "officina-qwen4-35b"}}))
            with self.assertRaises(openai.APIStatusError) as raised:
                client.chat.completions.create(model='officina-qwen4-35b', messages=[{"role": "user", "content": "hi"}])
            self.assertIn('20:00Z', str(raised.exception)); self.assertNotIn('00:00Z.', str(raised.exception).replace('20:00Z', ''))

    def test_paid_officina_error_names_keeper_reset(self):
        client = self.sdk_client(lambda request: httpx.Response(402, json={"error": {"code": "paid-officina-starts-next-session", "reset": "2026-12-10T20:00:00Z"}}))
        with self.assertRaises(openai.APIStatusError) as raised:
            client.chat.completions.create(model='officina-qwen4-35b', messages=[{"role": "user", "content": "hi"}])
        self.assertIn('2026-12-10T20:00:00Z', str(raised.exception))

    def _payg_officina(self, model):
        self.payg = test_modes.ModesTest.payg.__get__(self)
        self.payg()
        seen = []
        def handle(request):
            seen.append(request)
            return httpx.Response(200, json={"id": "chat-test", "object": "chat.completion", "choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        client = self.sdk_client(handle)
        client.chat.completions.create(model=model, messages=[{"role": "user", "content": "hi"}], extra_body={"venice_parameters": {"include_venice_system_prompt": False}})
        return seen

    def test_payg_mode_routes_officina_on_seat_key(self):
        with patch.object(self.plugin.model_health, 'check', side_effect=AssertionError('no Venice health for Officina')):
            seen = self._payg_officina('officina-qwen4-35b')
        self.assertEqual(str(seen[0].url), 'https://api.quotum.org/v1/chat/completions')
        self.assertEqual(seen[0].headers['authorization'], 'Bearer ' + SEAT_KEY)
        self.assertNotIn('venice_parameters', json.loads(seen[0].content))
        self.assertEqual(json.loads(seen[0].content)['model'], 'officina-qwen4-35b')

    def test_payg_mode_keeps_project_key_for_other_models(self):
        seen = self._payg_officina('openai-gpt-6-luna')
        self.assertEqual(str(seen[0].url), 'https://quotum.org/api/payg/v1/chat/completions')
        self.assertEqual(seen[0].headers['authorization'], 'Bearer ' + test_modes.PAYG_KEY)

    def test_payg_mode_without_seat_key_keeps_project_key(self):
        import os
        os.environ.pop('QUOTUM_SEAT_KEY')
        seen = self._payg_officina('officina-qwen4-35b')
        self.assertEqual(str(seen[0].url), 'https://quotum.org/api/payg/v1/chat/completions')
        self.assertEqual(seen[0].headers['authorization'], 'Bearer ' + test_modes.PAYG_KEY)


class ReasoningWireTest(unittest.TestCase):
    setUp = test_modes.ModesTest.setUp
    start = test_modes.ModesTest.start

    def test_reasoning_reaches_the_gateway_for_officina_and_payg_only(self):
        extras = self.plugin.quotum.build_api_kwargs_extras
        off, on = {"enabled": False}, {"enabled": True, "effort": "low"}
        self.assertEqual(extras(reasoning_config=off, model='officina-qwen4-35b'), ({"reasoning": {"enabled": False}}, {}))
        self.assertEqual(extras(reasoning_config=on, model='officina-qwen4-35b'), ({"reasoning": {"enabled": True, "effort": "low"}}, {}))
        self.assertEqual(extras(reasoning_config=off, model='venice-uncensored'), ({}, {}))
        self.assertEqual(extras(reasoning_config=None, model='officina-qwen4-35b'), ({}, {}))
        test_modes.ModesTest.payg(self)
        self.assertEqual(extras(reasoning_config=off, model='venice-uncensored'), ({"reasoning": {"enabled": False}}, {}))
