"""Project input caps through mocked transport and the real Hermes classifier."""
import os
import sys
import unittest
from unittest.mock import patch

import httpx
import openai

from test_modes import ModesTest
from test_plugin import error_classifier
from agent.model_metadata import get_context_length_from_provider_error

Base = ModesTest
del ModesTest

BODY = {"error": {"code": "input-limit", "inputBytes": 140001, "capBytes": 131075,
                  "message": "untrusted upstream text 999999 with secret"}}
LINE = ("input is too long for this project: 140001 bytes, cap 131075. "
        "hermes will compress the chat; if it keeps happening start a new chat or turn off unused tools.")
PLAIN = ("input is too long for this project. hermes will compress the chat; "
         "if it keeps happening start a new chat or turn off unused tools.")


class InputLimitTests(Base):
    def response_error(self, body, model="qwen-4-35b-a3b"):
        seen = []
        def handle(req):
            seen.append(req)
            return httpx.Response(400, json=body)
        with self.assertRaises(openai.BadRequestError) as caught:
            self.sdk_client(handle).chat.completions.create(model=model, messages=[])
        self.assertEqual(len(seen), 1)
        return caught.exception

    def verdict(self, error, profile):
        with patch.object(sys.modules["providers"], "get_provider_profile", return_value=profile, create=True):
            return error_classifier.classify_api_error(error, provider="quotum", model="qwen-4-35b-a3b")

    def test_payg_transport_maps_input_limit_without_upstream_text(self):
        self.payg()
        error = self.response_error(BODY)
        self.assertEqual(error.body, {"code": "context_length_exceeded", "message": LINE})
        self.assertNotIn("untrusted", str(error))
        self.assertNotIn("secret", str(error))

    def test_plugin_classifies_raw_code_argument_and_transformed_body(self):
        self.payg()
        for kwargs in ({"body": BODY}, {"error_code": "input-limit", "body": BODY},
                       {"error_code": "input-limit"},
                       {"body": {"code": "context_length_exceeded", "message": LINE}}):
            with self.subTest(kwargs=kwargs):
                verdict = self.plugin.classify_error(status_code=400, **kwargs)
                self.assertEqual(verdict, {
                    "reason": "context_overflow", "retryable": True, "should_compress": True,
                    "should_rotate_credential": False, "should_fallback": False,
                    "error_context": {"message": LINE if kwargs.get("body") == BODY else PLAIN}})

    def test_real_hermes_classifies_transformed_response_with_and_without_hook(self):
        self.payg()
        error = self.response_error(BODY)
        for profile in (self.plugin.quotum, None):
            with self.subTest(profile=bool(profile)):
                verdict = self.verdict(error, profile)
                self.assertEqual(verdict.reason.value, "context_overflow")
                self.assertTrue(verdict.should_compress)
                self.assertTrue(verdict.retryable)
                if profile:
                    self.assertFalse(verdict.should_rotate_credential)
                    self.assertFalse(verdict.should_fallback)

    def test_real_hermes_parser_ignores_small_project_cap(self):
        self.payg()
        error = self.response_error(BODY)
        self.assertIsNone(get_context_length_from_provider_error(str(error), 200000))
        self.assertIsNone(get_context_length_from_provider_error(str(error), 16000))

    def test_catalog_context_bounds_hint_in_transport_and_classifier(self):
        for sponsored in (False, True):
            with self.subTest(sponsored=sponsored):
                if sponsored:
                    os.environ.pop("QUOTUM_PAYG_KEY", None)
                    os.environ["QUOTUM_SPONSORED_KEY"] = "qt_" + "a" * 64
                else:
                    self.payg()
                with patch.object(self.plugin, "_get_json", return_value={"data": [
                    {"id": "qwen-4-35b-a3b", "privacy": "private", "context_length": 65536}
                ]}):
                    self.plugin.quotum.fetch_models()
                for cap, hint in ((39936, None), (131075, None), (255996, None),
                                  (256000, 64000), (262144, 65536), (1048576, 65536)):
                    body = {"error": {"code": "input-limit", "inputBytes": cap + 1, "capBytes": cap}}
                    error = self.response_error(body)
                    raw = self.plugin.classify_error(status_code=400, body=body, model="qwen-4-35b-a3b")
                    self.assertTrue(raw["should_compress"])
                    self.assertEqual(raw["error_context"]["message"], error.body["message"])
                    self.assertEqual(get_context_length_from_provider_error(str(error), 200000), hint)

    def test_unknown_or_invalid_model_window_omits_hint(self):
        self.payg()
        body = {"inputBytes": 300000, "capBytes": 262144}
        for window in (None, True, False, -1, 1.5, "65536", 8192, 63999, 2 ** 53):
            with self.subTest(window=window):
                self.assertNotIn("maximum context length", self.plugin.payg.input_limit_message(
                    body, context_length=window))
        self.plugin._remember_context_lengths("payg", [{"id": "qwen-4-35b-a3b", "context_length": 65536}])
        self.plugin._remember_context_lengths("payg", [])
        self.assertNotIn("maximum context length", self.response_error({"error": {
            "code": "input-limit", **body}}).body["message"])

    def alias_catalog(self, rows):
        self.payg()
        self.json_routes({self.plugin.PAYG_BASE + "/models": {"data": rows}})
        return self.plugin.quotum.fetch_models()

    def window_hint(self, model):
        body = {"error": {"code": "input-limit", "inputBytes": 1048577, "capBytes": 1048576}}
        error = self.response_error(body, model=model)
        self.assertEqual(self.plugin.classify_error(status_code=400, body=body, model=model)["error_context"]["message"],
                         error.body["message"])
        return get_context_length_from_provider_error(str(error), 1000000)

    def test_stock_id_takes_window_and_output_of_its_alias(self):
        ids = self.alias_catalog([
            {"id": "officina-gemma-4-31b-uncensored", "alias_of": "officina-gemma-4-31b", "upstream": "officina",
             "context_length": 131072, "default_max_tokens": 16384, "max_tokens": 32768}])
        self.assertEqual(ids, ["officina-gemma-4-31b-uncensored"])
        for model in ("officina-gemma-4-31b-uncensored", "officina-gemma-4-31b"):
            with self.subTest(model=model):
                self.assertEqual(self.window_hint(model), 131072)
                self.assertEqual(self.plugin.quotum.get_max_tokens(model), 16384)

    def test_listed_stock_row_wins_and_aliases_of_one_stock_id_take_the_smaller(self):
        ids = self.alias_catalog([
            {"id": "officina-gemma-4-31b-uncensored", "alias_of": "officina-gemma-4-31b", "upstream": "officina",
             "context_length": 131072, "max_tokens": 16384},
            {"id": "officina-gemma-4-31b", "upstream": "officina", "context_length": 65536, "max_tokens": 4096},
            {"id": "officina-deepseek-v4-uncensored", "alias_of": "officina-deepseek-v4", "upstream": "officina",
             "context_length": 262144, "max_tokens": 32768},
            {"id": "officina-deepseek-v4-uncensored-fast", "alias_of": "officina-deepseek-v4", "upstream": "officina",
             "context_length": 98304, "max_tokens": 12288},
            {"id": "officina-qwen-4-fast-uncensored", "alias_of": "officina-qwen-4", "upstream": "officina",
             "context_length": 98304, "max_tokens": 12288},
            {"id": "officina-qwen-4-uncensored", "alias_of": "officina-qwen-4", "upstream": "officina",
             "context_length": 262144, "max_tokens": 32768},
            {"id": "officina-mistral-3-uncensored", "alias_of": "officina-mistral-3", "upstream": "officina",
             "context_length": 131072, "max_tokens": 16384},
            {"id": "officina-mistral-3", "upstream": "officina"}])
        self.assertNotIn("officina-deepseek-v4", ids)
        self.assertNotIn("officina-qwen-4", ids)
        for model, window, output in (("officina-gemma-4-31b", 65536, 4096),
                                      ("officina-gemma-4-31b-uncensored", 131072, 16384),
                                      ("officina-deepseek-v4", 98304, 12288),
                                      ("officina-deepseek-v4-uncensored", 262144, 32768),
                                      ("officina-qwen-4", 98304, 12288),
                                      ("officina-mistral-3", None, self.plugin.payg.OUTPUT_LIMIT)):
            with self.subTest(model=model):
                self.assertEqual(self.window_hint(model), window)
                self.assertEqual(self.plugin.quotum.get_max_tokens(model), output)

    def test_catalog_without_alias_of_keeps_unlisted_ids_unknown(self):
        ids = self.alias_catalog([
            {"id": "officina-gemma-4-31b-uncensored", "upstream": "officina", "context_length": 131072, "max_tokens": 16384}])
        self.assertEqual(ids, ["officina-gemma-4-31b-uncensored"])
        self.assertEqual(self.window_hint("officina-gemma-4-31b-uncensored"), 131072)
        self.assertEqual(self.plugin.quotum.get_max_tokens("officina-gemma-4-31b-uncensored"), 16384)
        self.assertIsNone(self.window_hint("officina-gemma-4-31b"))
        self.assertEqual(self.plugin.quotum.get_max_tokens("officina-gemma-4-31b"), self.plugin.payg.OUTPUT_LIMIT)

    def test_other_payg_400_remains_format_error(self):
        self.payg()
        error = self.response_error({"error": {"code": "request_invalid", "message": "bad request"}})
        self.assertEqual(error.body, {"code": "payg-error", "message": self.plugin.payg.error_message(400)})
        self.assertIsNone(self.plugin.classify_error(status_code=400, body=error.body))
        self.assertEqual(self.verdict(error, self.plugin.quotum).reason.value, "format_error")

    def test_invalid_byte_counts_never_enter_message(self):
        self.payg()
        for name in ("inputBytes", "capBytes"):
            for value in (None, True, False, -1, 1.5, "140001", "secret 123", {}, [], 2 ** 53):
                with self.subTest(name=name, value=value):
                    body = {"error": {**BODY["error"], name: value}}
                    error = self.response_error(body)
                    self.assertEqual(error.body["message"], PLAIN)
                    self.assertEqual(self.plugin.classify_error(status_code=400, body=body)["error_context"]["message"], PLAIN)
        for size, cap in ((0, 0), (2 ** 53 - 1, 2 ** 53 - 1), (5000, 4095)):
            message = self.plugin.payg.input_limit_message({"inputBytes": size, "capBytes": cap})
            self.assertIn(f": {size} bytes, cap {cap}.", message)
            self.assertNotIn("maximum context", message)

    def test_sponsored_input_limit_mapping_and_existing_413_recovery(self):
        os.environ["QUOTUM_SPONSORED_KEY"] = "qt_" + "a" * 64
        error = self.response_error(BODY)
        self.assertEqual(error.body, {"code": "context_length_exceeded", "message": LINE})
        verdict = self.verdict(error, self.plugin.quotum)
        self.assertEqual(verdict.reason.value, "context_overflow")
        self.assertTrue(verdict.should_compress)
        self.assertIsNone(self.plugin.classify_error(status_code=413, body={"code": "tester_input_limit"}))
        error = openai.APIStatusError("tester_input_limit", response=httpx.Response(
            413, request=httpx.Request("POST", self.plugin.payg.SPONSORED_BASE)), body={"code": "tester_input_limit"})
        self.assertTrue(self.verdict(error, self.plugin.quotum).should_compress)

    def test_seat_mode_does_not_claim_project_input_errors(self):
        self.assertIsNone(self.plugin.classify_error(status_code=400, body=BODY))

    def test_seat_officina_input_limit_compresses(self):
        seen = []
        def handle(req):
            seen.append(req)
            return httpx.Response(400, json=BODY)
        with self.assertRaises(openai.BadRequestError) as caught:
            self.sdk_client(handle).chat.completions.create(model="officina-inkling-2-mini", messages=[])
        self.assertEqual(seen[0].url.host, "api.quotum.org")
        error = caught.exception
        self.assertEqual(error.body, {"code": "context_length_exceeded", "message": LINE})
        self.assertNotIn("untrusted", str(error))
        verdict = self.verdict(error, self.plugin.quotum)
        self.assertEqual(verdict.reason.value, "context_overflow")
        self.assertTrue(verdict.should_compress)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(InputLimitTests(name) for name in sorted(InputLimitTests.__dict__) if name.startswith("test_"))
