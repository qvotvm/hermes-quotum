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


if __name__ == "__main__":
    unittest.main()
