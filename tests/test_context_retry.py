"""Hermes reads the model window from the catalog, and a planned-restart 503 is retried."""
import unittest
from unittest.mock import patch

import test_modes


class ContextRetryTests(unittest.TestCase):
    setUp, start, payg = test_modes.ModesTest.setUp, test_modes.ModesTest.start, test_modes.ModesTest.payg

    def test_profile_reports_catalog_context_not_a_name_guess(self):
        self.payg()
        self.plugin._MODEL_CONTEXT.clear(); self.plugin._CONTEXT_READ.clear()
        rows = {"data": [{"id": "officina-inkling-2-mini", "context_length": 262144}, {"id": "officina-gemma-4-31b", "context_length": 65536}]}
        with patch.object(self.plugin, "_get_json", return_value=rows) as get:
            profile = self.plugin.QuotumProfile.__new__(self.plugin.QuotumProfile)
            self.assertEqual(profile.get_model_context_length("officina-inkling-2-mini"), 262144)
            self.assertEqual(profile.get_model_context_length("officina-gemma-4-31b"), 65536)
            self.assertEqual(get.call_count, 1)
            self.assertIsNone(profile.get_model_context_length("not-in-catalog"))
            self.assertIsNone(profile.get_model_context_length("not-in-catalog"))
            self.assertEqual(get.call_count, 1)

    def test_catalog_outage_is_not_cached(self):
        self.payg()
        self.plugin._MODEL_CONTEXT.clear(); self.plugin._CONTEXT_READ.clear()
        profile = self.plugin.QuotumProfile.__new__(self.plugin.QuotumProfile)
        with patch.object(self.plugin, "_get_json", side_effect=OSError("down")):
            self.assertIsNone(profile.get_model_context_length("officina-inkling-2-mini"))
        with patch.object(self.plugin, "_get_json", return_value={"data": [{"id": "officina-inkling-2-mini", "context_length": 262144}]}):
            self.assertEqual(profile.get_model_context_length("officina-inkling-2-mini"), 262144)

    def test_planned_restart_503_is_retryable_on_a_payg_key(self):
        self.payg()
        r = self.plugin.classify_error(status_code=503, body={"error": {"code": "paused-soft", "message": "planned restart"}})
        self.assertTrue(r["retryable"]); self.assertEqual(r["reason"], "server_error")
        self.assertFalse(self.plugin.classify_error(status_code=503, body={"error": {"code": "intake_halted"}})["retryable"])
        self.assertFalse(self.plugin.classify_error(status_code=503, body={"error": {"code": "paused-hard"}})["retryable"])
        for code in ("reconciliation-required", "model-unavailable"):
            self.assertFalse(self.plugin.classify_error(status_code=503, body={"error": {"code": code}})["retryable"])
        self.assertFalse(self.plugin.classify_error(status_code=402, body={"error": {"code": "insufficient_credit"}})["retryable"])


if __name__ == "__main__":
    unittest.main()
