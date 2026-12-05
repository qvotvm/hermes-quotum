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
