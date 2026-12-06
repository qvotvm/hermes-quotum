"""Seat 402s name the real keeper code instead of a balance top-up."""
import unittest

import test_modes


class Seat402Tests(unittest.TestCase):
    setUp, start, payg = test_modes.ModesTest.setUp, test_modes.ModesTest.start, test_modes.ModesTest.payg

    def test_picker_name_is_quotum_in_every_mode(self):
        self.assertEqual(self.plugin.quotum.display_name, "quotum")

    def test_seat_codes_keep_their_meaning(self):
        self.payg()
        exhausted = {"error": {"code": "seat-quota-exhausted", "bucket": "officina-qwen4-35b", "reset": "2026-12-07T00:00:00Z"}}
        line = self.plugin.payg.error_message(402, exhausted)
        self.assertIn("seat-quota-exhausted", line); self.assertIn("officina-qwen4-35b", line); self.assertIn("2026-12-07T00:00:00Z", line); self.assertNotIn("top up", line)
        self.assertEqual(self.plugin.payg.public_error_code(402, exhausted), "seat-quota-exhausted")
        paid = {"error": {"code": "paid-officina-starts-next-session"}}
        self.assertIn("paid-officina-starts-next-session", self.plugin.payg.error_message(402, paid))
        self.assertEqual(self.plugin.payg.public_error_code(402, paid), "paid-officina-starts-next-session")
        self.assertIn("top up", self.plugin.payg.error_message(402, {"error": {"code": "insufficient_credit"}}))
        self.assertEqual(self.plugin.payg.public_error_code(402, {"error": {"code": "insufficient_credit"}}), "insufficient_balance")
        down = {"error": {"code": "model-unavailable"}}
        self.assertIn("model-unavailable", self.plugin.payg.error_message(503, down))
        self.assertEqual(self.plugin.payg.public_error_code(503, down), "model-unavailable")


    def test_seat_quota_402_is_a_limit_not_billing(self):
        exhausted = {"error": {"code": "seat-quota-exhausted", "bucket": "officina-deepseek", "reset": "2026-12-07T00:00:00Z"}}
        for body, kwargs in ((exhausted, {}), (None, {"error_code": "paid-officina-starts-next-session"})):
            for mode in ("seat", "payg"):
                if mode == "payg":
                    self.payg()
                verdict = self.plugin.classify_error(status_code=402, body=body, **kwargs)
                self.assertEqual(verdict["reason"], "rate_limit")
                self.assertFalse(verdict["should_fallback"])
                self.assertNotIn("top up", verdict["error_context"]["message"])
        self.assertIn("2026-12-07T00:00:00Z", self.plugin.classify_error(status_code=402, body=exhausted)["error_context"]["message"])
        paid = {"error": {"code": "paid-officina-starts-next-session", "bucket": "officina-deepseek", "reset": "2026-12-07T00:00:00Z", "reset_at": "2026-12-07T00:00:00Z"}}
        line = self.plugin.classify_error(status_code=402, body=paid)["error_context"]["message"]
        self.assertIn("officina-deepseek", line); self.assertIn("2026-12-07T00:00:00Z", line)
        self.assertEqual(self.plugin.classify_error(status_code=402, body={"error": {"code": "insufficient_credit"}})["reason"], "billing")

if __name__ == "__main__":
    unittest.main()
